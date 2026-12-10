"""Browser tools the agent uses, built on Playwright (sync API).

The agent never sees raw HTML. read_page returns the URL, title, visible text
and a numbered list of interactive elements; click and fill take an element
number from the most recent read. Numbers are re-assigned on every read, so a
stale number fails with ElementMissing and the planner re-reads the page.

All methods run on the executor's single worker thread (Playwright's sync API
is bound to the thread that started it), so the browser starts lazily there.
"""

from __future__ import annotations

import os
from typing import Any

from harness.errors import ElementMissing

TAG_SCRIPT = """
() => {
  const sel = 'a, button, input, textarea, select, [role=button]';
  const out = [];
  let i = 0;
  document.querySelectorAll('[data-sh-id]').forEach(e => e.removeAttribute('data-sh-id'));
  for (const el of document.querySelectorAll(sel)) {
    const r = el.getBoundingClientRect();
    if (r.width === 0 || r.height === 0) continue;
    i += 1;
    el.setAttribute('data-sh-id', String(i));
    const label = (el.innerText || el.value || el.placeholder || el.getAttribute('aria-label')
                   || el.name || '').trim().slice(0, 80);
    const target = (el.form ? (el.form.getAttribute('action') || '') : (el.getAttribute('href') || '')).slice(0, 120);
    out.push({id: i, tag: el.tagName.toLowerCase(), type: el.type || '', label, target});
  }
  return out;
}
"""


class BrowserTools:
    def __init__(self, headless: bool = True, nav_timeout_ms: int = 10_000, max_text: int = 3000):
        self.headless = headless
        self.nav_timeout_ms = nav_timeout_ms
        self.max_text = max_text
        self._pw = None
        self._browser = None
        self._page = None
        self.elements: dict[int, dict[str, Any]] = {}
        self._url = ""  # cached so other threads never touch Playwright objects

    # -- lifecycle (runs on the worker thread) -------------------------------------
    def _ensure(self):
        if self._page is None:
            from playwright.sync_api import sync_playwright

            self._pw = sync_playwright().start()
            # STEADYHAND_HEADLESS=0 shows the browser window (for demos); STEADYHAND_SLOW_MO adds ms per action
            show = os.environ.get("STEADYHAND_HEADLESS", "1") == "0"
            self._browser = self._pw.chromium.launch(headless=self.headless and not show,
                                                     slow_mo=int(os.environ.get("STEADYHAND_SLOW_MO", "0")))
            self._page = self._browser.new_page()
            self._page.set_default_timeout(self.nav_timeout_ms)
        return self._page

    def close(self) -> None:
        if self._browser:
            self._browser.close()
        if self._pw:
            self._pw.stop()
        self._page = self._browser = self._pw = None

    # -- tools -----------------------------------------------------------------------
    def goto(self, url: str) -> dict:
        page = self._ensure()
        page.goto(url)
        self.elements = {}
        self._url = page.url
        return {"ok": True, "url": page.url}

    def read_page(self) -> dict:
        page = self._ensure()
        elements = page.evaluate(TAG_SCRIPT)
        self.elements = {e["id"]: e for e in elements}
        text = page.inner_text("body")[: self.max_text]
        self._url = page.url
        return {"url": page.url, "title": page.title(), "text": text, "elements": elements}

    def _locate(self, element_id: int):
        page = self._ensure()
        loc = page.locator(f'[data-sh-id="{int(element_id)}"]')
        if int(element_id) not in self.elements or loc.count() == 0:
            raise ElementMissing(f"element {element_id} not found; read the page again")
        return loc.first

    def click(self, element_id: int, expect_text: str = "", expect_gone_text: str = "",
              label: str = "") -> dict:
        self._locate(element_id).click()
        page = self._ensure()
        page.wait_for_load_state()
        self.elements = {}  # ids are stale after any action
        self._url = page.url
        return {"ok": True, "url": page.url}

    def fill(self, element_id: int, text: str) -> dict:
        self._locate(element_id).fill(text)
        return {"ok": True}

    # -- support for the harness -------------------------------------------------------
    def page_text(self) -> str:
        return self._ensure().inner_text("body")

    def page_contains(self, text: str) -> bool:
        return bool(text) and text in self.page_text()

    def current_url(self) -> str:
        return self._url

    def _element(self, element_id: Any) -> dict:
        try:
            return self.elements.get(int(element_id), {})
        except (TypeError, ValueError):
            return {}

    def element_label(self, element_id: Any) -> str:
        return str(self._element(element_id).get("label", ""))

    def element_target(self, element_id: Any) -> str:
        """Form action or link target, e.g. /delete/3. Defined by the app, not the user."""
        return str(self._element(element_id).get("target", ""))


# -- validators used by the executor ----------------------------------------------------
def valid_page(result: Any) -> bool:
    return (isinstance(result, dict) and isinstance(result.get("url"), str)
            and isinstance(result.get("elements"), list) and isinstance(result.get("text"), str))


def valid_ack(result: Any) -> bool:
    return isinstance(result, dict) and result.get("ok") is True
