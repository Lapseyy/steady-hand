"""Wires BrowserTools into executor ToolSpecs and the policy context."""

from __future__ import annotations

from agent.browser import BrowserTools, valid_ack, valid_page
from harness.executor import ToolSpec


def build_toolspecs(browser: BrowserTools) -> dict[str, ToolSpec]:
    def verify_click(args: dict) -> bool:
        # After an ambiguous click failure: if the expected text is now on the page,
        # the click already took effect and must not be repeated.
        expect = str(args.get("expect_text", "")).strip()
        return bool(expect) and browser.page_contains(expect)

    return {
        "goto": ToolSpec("goto", browser.goto, validate=valid_ack),
        "read_page": ToolSpec("read_page", browser.read_page, validate=valid_page),
        "click": ToolSpec("click", browser.click, side_effect=True, validate=valid_ack, verify=verify_click),
        "fill": ToolSpec("fill", browser.fill, validate=valid_ack),
    }


def make_context_fn(browser: BrowserTools):
    """Policy context comes from the browser, not from the model's arguments."""

    def context(tool: str, args: dict) -> dict:
        ctx = {"current_url": browser.current_url()}
        if tool == "click":
            ctx["element_label"] = browser.element_label(args.get("element_id"))
        return ctx

    return context
