"""Wires BrowserTools into executor ToolSpecs and the policy context."""

from __future__ import annotations

from agent.browser import BrowserTools, valid_ack, valid_page
from harness.executor import ToolSpec


def click_took_effect(args: dict, before: str | None, after: str) -> bool | None:
    """Decide whether an ambiguous click already happened, by comparing the page
    text from before the first attempt with the page now.

    True  -> it happened; do not click again
    False -> it did not happen; safe to retry
    None  -> cannot tell; stop and let the planner re-read the page
    """
    if before is None:
        return None
    appear = str(args.get("expect_text", "")).strip()
    gone = str(args.get("expect_gone_text", "")).strip()
    if appear:
        # count, not presence: the text may already be on the page before the click
        return after.count(appear) > before.count(appear)
    if gone:
        if gone not in before:
            return None  # expectation doesn't fit the page we started from
        return after.count(gone) < before.count(gone)
    return None


def build_toolspecs(browser: BrowserTools) -> dict[str, ToolSpec]:
    def verify_click(args: dict, before) -> bool | None:
        return click_took_effect(args, before, browser.page_text())

    return {
        "goto": ToolSpec("goto", browser.goto, validate=valid_ack),
        "read_page": ToolSpec("read_page", browser.read_page, validate=valid_page),
        "click": ToolSpec("click", browser.click, side_effect=True, validate=valid_ack,
                          snapshot=lambda args: browser.page_text(), verify=verify_click),
        "fill": ToolSpec("fill", browser.fill, validate=valid_ack),
    }


def make_context_fn(browser: BrowserTools):
    """Policy context comes from the browser, not from the model's arguments."""

    def context(tool: str, args: dict) -> dict:
        ctx = {"current_url": browser.current_url()}
        if tool == "click":
            ctx["element_label"] = browser.element_label(args.get("element_id"))
            ctx["element_target"] = browser.element_target(args.get("element_id"))
        return ctx

    return context
