"""Approvals page and run dashboard.

Pending irreversible actions show up here with Approve / Reject buttons. The
page refreshes every few seconds. All values are HTML-escaped: approval
arguments can contain text the agent read from a web page.
"""

from __future__ import annotations

import html
import json

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse

from store.db import Store

app = FastAPI(title="Steadyhand")
store = Store()

PAGE = """<!doctype html><html><head><title>Steadyhand</title>
<meta http-equiv="refresh" content="3">
<style>
body{{font-family:system-ui,sans-serif;max-width:960px;margin:2rem auto;padding:0 1rem}}
table{{border-collapse:collapse;width:100%;margin-bottom:2rem}}
td,th{{border-bottom:1px solid #ddd;padding:.4rem;text-align:left;font-size:14px}}
.pending{{background:#fff7e0}} button{{padding:.3rem .8rem;margin-right:.3rem}}
</style></head><body>
<h1>Steadyhand</h1>
<h2>Waiting for approval</h2>{pending}
<h2>Recent runs</h2>{runs}
</body></html>"""


def esc(v) -> str:
    return html.escape(str(v if v is not None else ""))


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    pend = store.query("SELECT * FROM approvals WHERE status='pending' ORDER BY ts")
    if pend:
        rows = "".join(
            f"<tr class='pending'><td>{esc(a['run_id'])}</td><td>{esc(a['reason'])}</td>"
            f"<td><code>{esc(a['args'])}</code></td><td>"
            f"<form method='post' action='/approvals/{esc(a['id'])}/approved' style='display:inline'>"
            f"<button>Approve</button></form>"
            f"<form method='post' action='/approvals/{esc(a['id'])}/rejected' style='display:inline'>"
            f"<button>Reject</button></form></td></tr>" for a in pend)
        pending = f"<table><tr><th>Run</th><th>Action</th><th>Args</th><th></th></tr>{rows}</table>"
    else:
        pending = "<p>Nothing waiting.</p>"

    runs = store.query("SELECT * FROM runs ORDER BY ts_start DESC LIMIT 25")
    rrows = "".join(
        f"<tr><td>{esc(r['task_id'])}</td><td>{esc(r['condition'])}</td>"
        f"<td>{'yes' if r['graded_success'] else ('no' if r['graded_success'] is not None else '…')}</td>"
        f"<td>{'yes' if r['claimed_success'] else 'no'}</td><td>{esc(r['steps'])}</td>"
        f"<td>{esc(json.loads(r['notes'] or '{}').get('failures', ''))}</td></tr>" for r in runs)
    run_table = ("<table><tr><th>Task</th><th>Condition</th><th>Passed</th><th>Agent claimed</th>"
                 f"<th>Steps</th><th>Failures</th></tr>{rrows}</table>") if runs else "<p>No runs yet.</p>"
    return PAGE.format(pending=pending, runs=run_table)


@app.post("/approvals/{approval_id}/{decision}")
def decide(approval_id: str, decision: str):
    if decision not in ("approved", "rejected"):
        raise HTTPException(400, "decision must be approved or rejected")
    store.execute(
        "UPDATE approvals SET status=?, decided_by='human', decided_ts=strftime('%s','now') "
        "WHERE id=? AND status='pending'", (decision, approval_id))
    return RedirectResponse("/", status_code=303)


@app.get("/api/approvals")
def api_approvals():
    return store.query("SELECT * FROM approvals ORDER BY ts DESC LIMIT 100")
