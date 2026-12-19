"""Local captcha handling. No paid services.

TikTok's web signup serves a few challenge shapes. This module handles the two
that are solvable from pixels alone:

  slide  — puzzle piece into a gap. Gap found by edge template matching.
  rotate — inner disc angle found by rotational correlation.

Icon-grid / 3D challenges are not solvable locally; those return `unsupported`
and the lane hands off (manual mode) or backs off (auto mode).

Everything here is best-effort by nature: TikTok ships new challenge builds.
"""

from __future__ import annotations

import asyncio
import base64
import random
import re

import cv2
import numpy as np

FRAME_SELECTORS = [
    'iframe[src*="captcha"]',
    'iframe[src*="verify"]',
    'iframe[src*="rc-"]',
    'iframe[src*="challenge"]',
    'iframe#captcha-verify-image',
]

CONTAINER_SELECTORS = [
    "#captcha_container",
    'div[class*="captcha_verify"]',
    'div[class*="captcha-verify"]',
    'div[id*="captcha"]',
    'div[class*="secsdk-captcha"]',
    'div[id*="secsdk-captcha"]',
    'div[class*="captcha-shapes"]',
]

DATA_URL = re.compile(r"^data:image/[a-z+]+;base64,", re.I)


def _decode(src: str) -> np.ndarray | None:
    if not src or not DATA_URL.match(src):
        return None
    try:
        raw = base64.b64decode(src.split(",", 1)[1])
        buf = np.frombuffer(raw, dtype=np.uint8)
        img = cv2.imdecode(buf, cv2.IMREAD_UNCHANGED)
    except (ValueError, cv2.error):
        return None
    if img is None:
        return None
    if img.ndim == 2:
        img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGRA)
    elif img.shape[2] == 3:
        img = cv2.cvtColor(img, cv2.COLOR_BGR2BGRA)
    return img


def _alpha_crop(img: np.ndarray) -> np.ndarray:
    if img.shape[2] == 4:
        alpha = img[:, :, 3]
        ys, xs = np.where(alpha > 12)
        if len(xs) > 8 and len(ys) > 8:
            return img[ys.min() : ys.max() + 1, xs.min() : xs.max() + 1]
    return img


def _edges(img: np.ndarray) -> np.ndarray:
    gray = cv2.cvtColor(img, cv2.COLOR_BGRA2GRAY)
    gray = cv2.GaussianBlur(gray, (3, 3), 0)
    return cv2.Canny(gray, 60, 160)


def find_gap(background: np.ndarray, piece: np.ndarray) -> tuple[int, float] | None:
    """Return (gap_x_in_background_pixels, score). None when the match is noise."""
    bg = _edges(background)
    pc = _alpha_crop(piece)
    if pc.shape[0] < 12 or pc.shape[1] < 12:
        return None
    if pc.shape[0] != bg.shape[0]:
        scale = bg.shape[0] / pc.shape[0]
        pc = cv2.resize(pc, (max(8, int(pc.shape[1] * scale)), bg.shape[0]))
    pc = _edges(pc)
    if pc.shape[0] > bg.shape[0] or pc.shape[1] > bg.shape[1]:
        return None
    result = cv2.matchTemplate(bg, pc, cv2.TM_CCOEFF_NORMED)
    _, score, _, loc = cv2.minMaxLoc(result)
    if score < 0.18:
        return None
    return loc[0], float(score)


def best_rotation(outer: np.ndarray, inner: np.ndarray, step: int = 3) -> tuple[int, float]:
    """Best rotation of `inner` over `outer` by normalized correlation."""
    a = cv2.cvtColor(cv2.resize(outer, (160, 160)), cv2.COLOR_BGRA2GRAY).astype(np.float32)
    b = cv2.cvtColor(cv2.resize(inner, (160, 160)), cv2.COLOR_BGRA2GRAY).astype(np.float32)
    best_angle, best_score = 0, -2.0
    for angle in range(0, 360, step):
        matrix = cv2.getRotationMatrix2D((80, 80), angle, 1.0)
        rotated = cv2.warpAffine(b, matrix, (160, 160), borderMode=cv2.BORDER_REPLICATE)
        score = float(np.corrcoef(a.ravel(), rotated.ravel())[0, 1])
        if score > best_score:
            best_angle, best_score = angle, score
    return best_angle, best_score


def _norm_angle(angle: int) -> int:
    return ((angle + 180) % 360) - 180


class Solver:
    def __init__(self, page, cfg: dict, log_fn=None):
        self.page = page
        self.cfg = cfg
        self.log = log_fn or (lambda *a, **k: None)

    async def present(self) -> bool:
        for selector in FRAME_SELECTORS:
            element = await self.page.query_selector(selector)
            if element and await element.is_visible():
                return True
        for selector in CONTAINER_SELECTORS:
            element = await self.page.query_selector(selector)
            if element and await element.is_visible():
                return True
        return False

    async def _display_width(self, frame) -> float:
        best = 0.0
        for selector in ("img", "canvas"):
            locator = frame.locator(selector)
            count = min(await locator.count(), 6)
            for index in range(count):
                box = await locator.nth(index).bounding_box()
                if box and box["width"] > best:
                    best = box["width"]
        return best

    async def solve(self) -> str:
        """Returns solved | unsupported | failed | absent."""
        attempts = int(self.cfg["captcha"].get("max_attempts", 3))
        for attempt in range(attempts):
            target = await self._locate()
            if target is None:
                return "absent" if attempt == 0 else "solved"
            frame, iframe_box = target
            kind = await self._kind(frame)
            self.log(f"captcha · {kind} · attempt {attempt + 1}")
            if kind == "slide":
                ok = await self._solve_slide(frame, iframe_box)
            elif kind == "rotate":
                ok = await self._solve_rotate(frame, iframe_box)
            else:
                return "unsupported"
            if ok:
                await asyncio.sleep(random.uniform(1.2, 2.0))
                if not await self.present():
                    return "solved"
            await asyncio.sleep(random.uniform(0.8, 1.4))
        return "failed"

    async def _locate(self):
        for selector in FRAME_SELECTORS:
            element = await self.page.query_selector(selector)
            if element is None:
                continue
            box = await element.bounding_box()
            if not box:
                continue
            frame = self.page.frame_locator(selector)
            return frame, box
        return None

    async def _kind(self, frame) -> str:
        for selector in ('[class*="rotate"]', '[class*="spin"]'):
            if await frame.locator(selector).count():
                return "rotate"
        for selector in ('[class*="slider"]', '[class*="slide"]', '[class*="puzzle"]'):
            if await frame.locator(selector).count():
                return "slide"
        images = await self._images(frame)
        if len(images) >= 2:
            return "slide"
        return "unsupported"

    async def _images(self, frame) -> list[dict]:
        script = """
        () => {
          const out = [];
          const push = (src, w, h, cls) => {
            if (src && w > 80 && h > 40) out.push({ src, w, h, cls: String(cls || "") });
          };
          for (const img of document.querySelectorAll("img")) {
            push(img.currentSrc || img.src, img.naturalWidth || img.width, img.naturalHeight || img.height, img.className);
          }
          for (const c of document.querySelectorAll("canvas")) {
            try { push(c.toDataURL("image/png"), c.width, c.height, c.className); } catch (e) {}
          }
          return out.slice(0, 8);
        }
        """
        try:
            return await frame.locator("body").evaluate(script)
        except Exception:
            return []

    def _split_layers(self, images: list[dict]) -> tuple[np.ndarray, np.ndarray] | None:
        decoded = []
        for item in images:
            img = _decode(item.get("src", ""))
            if img is None:
                continue
            decoded.append((img, item))
        if len(decoded) < 2:
            return None

        def transparent_fraction(img: np.ndarray) -> float:
            if img.shape[2] < 4:
                return 0.0
            alpha = img[:, :, 3]
            return float((alpha < 12).mean())

        decoded.sort(key=lambda pair: pair[0].shape[0] * pair[0].shape[1], reverse=True)
        if transparent_fraction(decoded[0][0]) > 0.25:
            return decoded[1][0], decoded[0][0]
        return decoded[0][0], decoded[1][0]

    @staticmethod
    def _page_point(iframe_box: dict, box: dict) -> tuple[float, float]:
        """Element boxes may be frame-relative or page-relative depending on build."""
        x = box["x"] + box["width"] / 2
        y = box["y"] + box["height"] / 2
        inside = (
            iframe_box["x"] - 2 <= x <= iframe_box["x"] + iframe_box["width"] + 2
            and iframe_box["y"] - 2 <= y <= iframe_box["y"] + iframe_box["height"] + 2
        )
        if not inside:
            x += iframe_box["x"]
            y += iframe_box["y"]
        return x, y

    async def _slider_handle(self, frame):
        for selector in (
            '[class*="slider"] [class*="btn"]',
            '[class*="sliderBtn"]',
            '[class*="slider"] [class*="handle"]',
            '[class*="slide"] [class*="btn"]',
            '[class*="drag"]',
            '[role="slider"]',
        ):
            locator = frame.locator(selector).first
            if await locator.count():
                box = await locator.bounding_box()
                if box:
                    return box
        return None

    async def _track_width(self, frame) -> float:
        for selector in (
            '[class*="slider"]',
            '[class*="slide"]',
            '[class*="track"]',
        ):
            locator = frame.locator(selector).first
            if await locator.count():
                box = await locator.bounding_box()
                if box and box["width"] > 60:
                    return box["width"]
        return 0.0

    async def _solve_slide(self, frame, iframe_box: dict) -> bool:
        images = await self._images(frame)
        layers = self._split_layers(images)
        if layers is None:
            return False
        background, piece = layers
        gap = find_gap(background, piece)
        if gap is None:
            self.log("captcha · gap not found")
            return False
        gap_x, score = gap

        handle = await self._slider_handle(frame)
        if handle is None:
            return False
        track = await self._track_width(frame)
        display_width = await self._display_width(frame) or float(background.shape[1])
        if track <= 0:
            track = display_width - handle["width"]
        ratio = track / display_width
        distance = gap_x * ratio

        start_x, start_y = self._page_point(iframe_box, handle)
        self.log(f"captcha · gap {gap_x}px · drag {distance:.0f}px · score {score:.2f}")
        await self._drag(start_x, start_y, distance)
        return True

    async def _solve_rotate(self, frame, iframe_box: dict) -> bool:
        images = await self._images(frame)
        if len(images) < 2:
            return False
        decoded = [(_decode(i.get("src", "")), i) for i in images]
        decoded = [(img, meta) for img, meta in decoded if img is not None]
        if len(decoded) < 2:
            return False
        decoded.sort(key=lambda pair: pair[0].shape[0] * pair[0].shape[1], reverse=True)
        outer, inner = decoded[0][0], decoded[1][0]
        angle, score = best_rotation(outer, inner)
        if score < 0.05:
            return False
        delta = _norm_angle(angle)
        self.log(f"captcha · rotate {delta}° · score {score:.2f}")

        handle = await self._slider_handle(frame)
        if handle is None:
            return False
        ring_width = float(outer.shape[1])
        distance = (delta / 360.0) * ring_width * 0.9
        start_x, start_y = self._page_point(iframe_box, handle)
        await self._drag(start_x, start_y, distance)
        return True

    async def _drag(self, x: float, y: float, dx: float) -> None:
        await self.page.mouse.move(x, y)
        await asyncio.sleep(random.uniform(0.08, 0.2))
        await self.page.mouse.down()
        await asyncio.sleep(random.uniform(0.08, 0.16))
        steps = random.randint(30, 46)
        for i in range(1, steps + 1):
            t = i / steps
            eased = 1 - (1 - t) ** 2.3
            px = x + dx * eased + random.uniform(-1.1, 1.1)
            py = y + random.uniform(-0.9, 0.9)
            await self.page.mouse.move(px, py)
            await asyncio.sleep(random.uniform(0.011, 0.024))
        await asyncio.sleep(random.uniform(0.12, 0.26))
        await self.page.mouse.up()
        await asyncio.sleep(random.uniform(0.4, 0.8))
