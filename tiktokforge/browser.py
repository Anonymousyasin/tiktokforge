"""Playwright context factory and stealth layer.

One browser process, one context per lane. Every context gets its own UA,
viewport, timezone, locale and a document-start script that removes the usual
automation tells. The script is injected before any page script runs.
"""

from __future__ import annotations

import asyncio
import os
import random
from dataclasses import dataclass

from playwright.async_api import Browser, BrowserContext, Page, Playwright, async_playwright

from . import log

UA_POOL = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/129.0.0.0 Safari/537.36",
]

VIEWPORTS = [(1280, 800), (1366, 768), (1440, 900), (1536, 864), (1920, 1080)]

LAUNCH_ARGS = [
    "--disable-blink-features=AutomationControlled",
    "--disable-features=IsolateOrigins,site-per-process,AutomationControlled",
    "--no-sandbox",
    "--disable-dev-shm-usage",
    "--disable-gpu",
    "--use-gl=swiftshader",
    "--enable-webgl",
    "--lang=en-US",
    "--no-first-run",
    "--no-default-browser-check",
]

STEALTH_JS = r"""
(() => {
  const seed = %SEED%;
  const rand = (() => { let s = seed >>> 0; return () => { s = (s * 1664525 + 1013904223) >>> 0; return s / 4294967296; }; })();

  const patch = (obj, prop, value) => {
    try {
      Object.defineProperty(obj, prop, { get: () => value, configurable: true });
    } catch (e) {}
  };

  // webdriver
  try { delete Object.getPrototypeOf(navigator).webdriver; } catch (e) {}
  patch(navigator, "webdriver", false);

  // chrome runtime shell
  if (!window.chrome) window.chrome = {};
  if (!window.chrome.runtime) window.chrome.runtime = {};
  if (!window.chrome.runtime.connect) window.chrome.runtime.connect = function () { return { onMessage: { addListener() {} }, postMessage() {}, disconnect() {} }; };
  if (!window.chrome.runtime.sendMessage) window.chrome.runtime.sendMessage = function () {};
  if (!window.chrome.app) window.chrome.app = { isInstalled: false, InstallState: { DISABLED: "disabled" }, RunningState: { RUNNING: "running" } };

  // plugins / mimeTypes
  const pluginData = [
    { name: "PDF Viewer", filename: "internal-pdf-viewer", desc: "Portable Document Format" },
    { name: "Chrome PDF Viewer", filename: "internal-pdf-viewer", desc: "Portable Document Format" },
    { name: "Chromium PDF Viewer", filename: "internal-pdf-viewer", desc: "Portable Document Format" },
  ];
  const fakePlugins = pluginData.map((p) => ({ ...p, length: 1 }));
  patch(navigator, "plugins", fakePlugins);
  patch(navigator, "mimeTypes", [{ type: "application/pdf", suffixes: "pdf", description: "Portable Document Format" }]);

  // languages
  patch(navigator, "languages", ["en-US", "en"]);

  // hardware
  patch(navigator, "hardwareConcurrency", 8);
  patch(navigator, "deviceMemory", 8);
  patch(navigator, "maxTouchPoints", 0);
  patch(navigator, "platform", "Win32");

  // permissions
  const originalQuery = window.navigator.permissions && window.navigator.permissions.query;
  if (originalQuery) {
    window.navigator.permissions.query = (parameters) =>
      parameters && parameters.name === "notifications"
        ? Promise.resolve({ state: Notification.permission, onchange: null })
        : originalQuery.call(window.navigator.permissions, parameters);
  }

  // WebGL vendor/renderer
  const glGet = WebGLRenderingContext.prototype.getParameter;
  WebGLRenderingContext.prototype.getParameter = function (p) {
    if (p === 37445) return "Intel Inc.";
    if (p === 37446) return "Intel Iris OpenGL Engine";
    return glGet.call(this, p);
  };
  if (window.WebGL2RenderingContext) {
    const gl2Get = WebGL2RenderingContext.prototype.getParameter;
    WebGL2RenderingContext.prototype.getParameter = function (p) {
      if (p === 37445) return "Intel Inc.";
      if (p === 37446) return "Intel Iris OpenGL Engine";
      return gl2Get.call(this, p);
    };
  }

  // canvas noise, deterministic per context
  const toDataURL = HTMLCanvasElement.prototype.toDataURL;
  HTMLCanvasElement.prototype.toDataURL = function (...args) {
    try {
      const ctx = this.getContext("2d");
      if (ctx && this.width > 0 && this.height > 0) {
        const image = ctx.getImageData(0, 0, this.width, this.height);
        for (let i = 0; i < image.data.length; i += 4 * 97) {
          image.data[i] = (image.data[i] + Math.floor(rand() * 3)) & 255;
        }
        ctx.putImageData(image, 0, 0);
      }
    } catch (e) {}
    return toDataURL.apply(this, args);
  };
  const toBlob = HTMLCanvasElement.prototype.toBlob;
  HTMLCanvasElement.prototype.toBlob = function (...args) {
    try {
      const ctx = this.getContext("2d");
      if (ctx) {
        const image = ctx.getImageData(0, 0, this.width, this.height);
        for (let i = 0; i < image.data.length; i += 4 * 89) {
          image.data[i] = (image.data[i] + Math.floor(rand() * 3)) & 255;
        }
        ctx.putImageData(image, 0, 0);
      }
    } catch (e) {}
    return toBlob.apply(this, args);
  };

  // audio fingerprint noise
  if (window.AudioBuffer) {
    const getChannel = AudioBuffer.prototype.getChannelData;
    AudioBuffer.prototype.getChannelData = function (...args) {
      const data = getChannel.apply(this, args);
      for (let i = 0; i < data.length; i += 1000) data[i] += (rand() - 0.5) * 1e-6;
      return data;
    };
  }

  // UA client hints
  if (navigator.userAgentData) {
    try {
      Object.defineProperty(navigator.userAgentData, "brands", {
        get: () => [
          { brand: "Chromium", version: "131" },
          { brand: "Google Chrome", version: "131" },
          { brand: "Not_A Brand", version: "24" },
        ],
      });
      Object.defineProperty(navigator.userAgentData, "mobile", { get: () => false });
      Object.defineProperty(navigator.userAgentData, "platform", { get: () => "Windows" });
    } catch (e) {}
  }

  // iframe contentWindow
  const desc = Object.getOwnPropertyDescriptor(HTMLIFrameElement.prototype, "contentWindow");
  if (desc && desc.get) {
    Object.defineProperty(HTMLIFrameElement.prototype, "contentWindow", {
      get: function () {
        const win = desc.get.call(this);
        try { if (win) win.navigator.webdriver = false; } catch (e) {}
        return win;
      },
    });
  }

  // native toString masking
  const nativeToString = Function.prototype.toString;
  const patched = new WeakSet();
  Function.prototype.toString = function () {
    if (patched.has(this)) return "function () { [native code] }";
    return nativeToString.call(this);
  };
  patched.add(Function.prototype.toString);
})();
"""


@dataclass
class LaneContext:
    context: BrowserContext
    page: Page


def headless_default() -> bool:
    return not bool(os.environ.get("DISPLAY")) and not bool(os.environ.get("WAYLAND_DISPLAY"))


class BrowserPool:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self._playwright: Playwright | None = None
        self._browser: Browser | None = None
        self._lock = asyncio.Lock()

    async def start(self) -> None:
        self._playwright = await async_playwright().start()
        headless = self.cfg["browser"].get("headless")
        if headless is None:
            headless = headless_default()
        slow_mo = int(self.cfg["browser"].get("slow_mo") or 0)
        self._browser = await self._playwright.chromium.launch(
            headless=headless,
            args=LAUNCH_ARGS,
            slow_mo=slow_mo,
        )
        log.say(f"browser up · headless={headless}")

    async def stop(self) -> None:
        if self._browser:
            await self._browser.close()
        if self._playwright:
            await self._playwright.stop()

    async def new_lane(self, proxy: dict | None = None) -> LaneContext:
        assert self._browser is not None
        width, height = random.choice(VIEWPORTS)
        ua = random.choice(UA_POOL)
        seed = random.randint(1, 2**31 - 1)
        options = dict(
            user_agent=ua,
            viewport={"width": width, "height": height},
            locale=self.cfg["browser"].get("locale", "en-US"),
            timezone_id=self.cfg["browser"].get("timezone", "America/New_York"),
            device_scale_factor=1,
            is_mobile=False,
            has_touch=False,
            java_script_enabled=True,
            color_scheme="light",
            permissions=[],
        )
        if proxy:
            options["proxy"] = proxy
        context = await self._browser.new_context(**options)
        await context.add_init_script(STEALTH_JS.replace("%SEED%", str(seed)))
        page = await context.new_page()
        page.set_default_timeout(20_000)
        page.set_default_navigation_timeout(45_000)
        return LaneContext(context, page)


def load_proxies(path: str) -> list[dict]:
    """Read `host:port[:user:pass]` or `http://...` lines into Playwright proxy dicts."""
    proxies: list[dict] = []
    if not path:
        return proxies
    try:
        with open(path, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if "://" in line:
                    proxies.append({"server": line})
                    continue
                parts = line.split(":")
                if len(parts) == 2:
                    proxies.append({"server": f"http://{parts[0]}:{parts[1]}"})
                elif len(parts) >= 4:
                    proxies.append(
                        {
                            "server": f"http://{parts[0]}:{parts[1]}",
                            "username": parts[2],
                            "password": ":".join(parts[3:]),
                        }
                    )
    except OSError:
        return []
    return proxies
