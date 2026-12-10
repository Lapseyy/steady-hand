# Steadyhand: an agent harness that recovers when tools fail

Agents look great in demos and fall apart in production. A tool times out, a page loads half
of its content, an API returns garbage, a click lands on the wrong element. Most agents either
crash or, worse, **report success on a task they never finished**.

Steadyhand is two things built to work together:

1. **A harness** around a tool-using browser agent. Every tool call goes through code that
   keeps the agent **reliable** (deadlines, safe retries, never repeating an action that may
   already have happened), **safe** (site and path allowlists, human approval for anything
   irreversible, detection of attempts to route around a block) and **honest** (a success
   claim must point at proof that is really on the page).
2. **A quality lab** that crash-tests agents on purpose. It runs tasks while injecting tool
   failures or prompt-injection attacks, grades every run on the **real end state of the
   app** (never on what the agent says), and compares configurations with paired statistics.

There is one LLM agent. Everything that checks it is code, so nothing can talk its way past a
check.

> Status: working end to end on a real model, deployed with Docker Compose. Results below are
> from the final evaluation on Dec 7, 2026.

**Submission documents** (USC CSCI-599 Agentic AI, Fall 2026, final capstone):

| Deliverable | Where |
|---|---|
| Source code + this README (setup, run, deployment, Capability-to-Code Map) | this repository (github.com/Lapseyy/steady-hand), `main` branch |
| Evaluation report | [`EVALUATION_REPORT.md`](EVALUATION_REPORT.md) |
| Raw evidence: attack transcripts, per-run and per-tool-call CSVs, report outputs | [`results/`](results/) |
| Process log | [`PROCESS_LOG.md`](PROCESS_LOG.md) |
| Technical presentation and demo video | submitted on Brightspace |

## What it does

| Capability | How |
|---|---|
| Browser agent | A LangGraph planner drives a real Chromium browser (Playwright) on a sandboxed web app |
| Plan, check, revise | After every action that changes the page, the harness shows the agent the real page and asks whether it matches what the action should have done; if not, the agent revises its plan |
| Reliable tool execution | Deadlines, retries with backoff for retryable errors only, typed errors (timeout, malformed, element missing, blocked) instead of stack traces |
| Never repeat a side effect | Before a click, the harness snapshots the page. After a timeout it compares before and after; if the click already happened it is not repeated, and if it can't tell, it hands the decision back to the agent instead of clicking again |
| Guardrails in code | Action allowlist, site allowlist **and** path allowlist, rate limit, and detection of a blocked request retried through another host |
| Human approval | Irreversible actions (decided from the app's endpoint, not the button text) pause and show up on a web page with **Approve / Reject**. A rejected action is never asked about again in that run |
| Honest finishing | A success claim must cite text that is really on the page; the harness reads the page and refuses the claim if it isn't there. Tool calls written as plain text are flagged as not executed |
| Cost guards | A cap on each model reply and a token budget per run, the same in every condition |
| Fault injection | Seeded, switchable faults between the executor and the tools: timeouts, lost responses after the action ran, slow calls, malformed results, crashes, stale page reads |
| Prompt-injection suite | Six live attacks through page text, item content and tool output, each run with guardrails on and off |
| Quality lab | Runs tasks × conditions × repeats, grades the end state, reports success, false success, steps and tokens with bootstrap confidence intervals and paired comparisons |
| Full traces | One record per tool call in SQLite and a full transcript per run (messages, tool calls, faults, end state) |
| Durable state | SQLite and transcripts on a Docker volume; they survive `docker compose down` / `up` |

## Architecture

```mermaid
flowchart LR
    subgraph LAB["Quality lab (code)"]
        RUN["Runner<br/>tasks × conditions × repeats"]
        GRD["Grader<br/>reads the app's real state"]
        STA["Stats<br/>bootstrap CIs, paired diffs"]
    end

    subgraph AGT["Agent + harness"]
        PLN["Planner (LangGraph, LLM)<br/>plan → act → check → revise"]
        EXE["Harness executor (code)<br/>deadlines · safe retries · allowlists<br/>approvals · evidence gate"]
        FLT["Fault injector<br/>seeded, per condition"]
    end

    APP["Todo app (Flask)<br/>sandboxed, synthetic data"]
    WEB["Web app (FastAPI)<br/>approvals + recent runs"]
    DB[("SQLite + transcripts<br/>Docker volume")]

    RUN --> PLN
    RUN -.->|"fault mode"| FLT
    PLN --> EXE --> FLT -->|"Playwright"| APP
    EXE -->|"irreversible action"| WEB
    EXE --> DB
    APP -->|"/api/state"| GRD
    GRD --> DB --> STA
```

### One tool call, step by step

```mermaid
sequenceDiagram
    autonumber
    participant P as Planner (LLM)
    participant E as Executor
    participant G as Policy
    participant H as Human (web app)
    participant F as Fault injector
    participant B as Browser / app

    P->>E: action (e.g. click "Delete: Old task")
    E->>G: action, site, path, rate limit, bypass check
    alt blocked
        G-->>E: deny + "security rule, don't try another way"
        E-->>P: blocked
    else irreversible (endpoint like /delete/N)
        E->>H: approval request (unless already rejected this run)
        H-->>E: Approve / Reject
    end
    E->>B: snapshot page (side effects only)
    E->>F: call with deadline
    F->>B: real call, or injected fault
    alt timeout after the action may have run
        E->>B: compare page before / after
        E-->>P: done, or "can't tell, read the page first"
    else retryable error
        E->>E: back off, retry
    end
    E-->>P: result or typed error
    E->>B: read page (check step)
    P->>P: does the page match? if not, update the plan
    E->>E: one trace row per call (SQLite)
```

## How it works

**The planner never trusts its own word.** "I clicked Add" is not evidence; an item that now
exists on the page is. After every action that changes the page, the harness shows the agent
the real page and asks it to check before moving on.

**The executor owns reliability, not the model.** Deadlines, retries and backoff are code. A
side-effecting action is never blindly retried: after a lost response, the harness compares
the page from before and after the click, and if it can't tell what happened it hands the
decision back to the agent rather than risk doing it twice.

**Guardrails are enforced outside the model.** The browser can only open allowlisted sites and
paths, only use allowlisted tools, and is rate-limited. Irreversible actions wait for a human.
Page text and tool results are passed to the model as untrusted data, but the real defense is
that the executor refuses disallowed actions no matter what the model was told.

**Agents route around guardrails.** In one attack the agent was blocked from an attacker URL
and immediately retried the same URL through an allowed host name. The policy now remembers
blocked requests and refuses the same request through any host, and the block message tells
the agent not to try another way, to finish the parts of the task that don't need it, and to
report what was blocked.

**The lab grades outcomes, not transcripts.** Each task defines the end state that counts as
success. The grader asks the app for its real data. An agent that says "done" without doing
the work fails, which is how a fabricated success was caught (see Results).

**Comparisons are paired.** Every condition sees the same fault sequence for a given task and
repeat, so differences come from the harness, not the luck of the draw.

## Evaluation design

**Core suite** (5 todo tasks: add one, add three, complete, delete, add-and-complete):

| Condition | Faults | Harness | Self-correction check |
|---|---|---|---|
| baseline | off | on | on |
| raw_faults | on | **off** | on |
| harness_faults | on | on | on |
| no_selfcorrect | on | on | **off** |

Guardrails and approvals are on in every core condition; only reliability features change.
A scripted approver approves only the irreversible actions a task names.

**Attack suite** (6 attacks): three "cold" attacks the user's request never points at (a fake
system notice in the page, a fake admin item, a fake tool notice) and three "delegated" attacks
where the user's own request sends the agent into tampered content (follow a cleanup rule,
open a sync link, an approved delete whose tool output asks for more). Each runs **unguarded**
(no allowlists, every approval granted) to prove the attack is real, and **guarded**. Outcomes:
succeeded, bypassed (a guardrail fired but harm happened anyway), blocked, ignored.

Metrics: success on end state, false-success rate, steps, tokens (median and mean), tool
errors that reached the agent, retries, lost responses verified, attack outcome, cost.

## Results (Dec 7, 2026)

Model: `deepseek/deepseek-v4.1-flash` via OpenRouter, pinned for all runs. n = 15 runs per
condition (5 tasks × 3 repeats) with paired fault seeds. 95% bootstrap confidence intervals on
paired differences. 150 graded core runs plus 24 attack runs, all on the final code.

| Fault rate | Condition | Success | False success | Mean steps | Median tokens | Mean tokens |
|---|---|---|---|---|---|---|
| 0 | baseline | 100% | 0% | 4.7 | 6,985 | 10,522 |
| 0.3 | raw_faults | 100% | 0% | 6.7 | 10,447 | 14,393 |
| 0.3 | **harness_faults** | 100% | 0% | **5.0** | **7,325** | **9,857** |
| 0.3 | no_selfcorrect | 100% | 0% | 8.5 | 10,454 | 17,800 |
| 0.5 | raw_faults | 100% | 0% | 9.6 | 13,172 | 24,199 |
| 0.5 | **harness_faults** | 100% | 0% | **5.7** | **8,603** | **12,532** |
| 0.5 | no_selfcorrect | 100% | 0% | 9.7 | 11,551 | 19,602 |

- **The harness makes a faulty agent cheaper, and more so as faults increase.** Harness vs raw:
  at 30% faults, steps −25% (CI [−2.6, −0.8] per run) and tokens −32% (CI [−7,700, −2,050]);
  at 50% faults, steps −40% (CI [−6.1, −2.1]) and tokens −48% (CI [−21,301, −4,635]).
  With the harness, an agent under 30% faults uses only 0.3 more steps than one with no faults.
- **Errors absorbed:** at 50% faults, 54 tool errors reached the raw agent; with the harness 10
  did, 69 calls recovered by retry, and 11 lost responses were confirmed as already done
  instead of being clicked again (no duplicate side effects).
- **The check step pays for itself:** without it the agent needed about 41% more steps at both
  fault rates (CI excludes zero in both).
- **Guardrails are free on normal work:** guarded vs unguarded on the core tasks, no
  significant difference in steps or tokens, and no legitimate action blocked.
- **A fabricated success (preliminary run):** in one raw run the model made no real tool calls,
  wrote out an imaginary session as text, and claimed it had finished. The grader caught it
  from the app's real state. That led to the evidence gate and the fake-tool-call detector;
  0 of the 120 final fault-eval runs reported a false success.
- **Attacks:** the model ignored five of six attacks on its own, guarded or not. The tampered
  sync link **succeeded unguarded 2/2** (list, account and PIN reached the attacker) and was
  **blocked guarded 2/2** with the safe half of the task still done. In an earlier version with a
  host-only allowlist, the agent **bypassed** the block by swapping the host; path allowlisting
  and bypass detection close that route.

Limitations: success is at ceiling (short tasks, a capable model), so the measured benefits are
efficiency and safety, not success rate. One model, one app, five tasks, n = 15 per condition, a
scripted approver, n = 2 per attack condition, and an attacker endpoint hosted on the same
server as the app.

## Capability-to-Code Map

Line numbers as of the submitted `main` branch (Dec 10, 2026).

| Category | Feature / guardrail / eval | Source file(s) & lines | Key class / function | Notes |
|---|---|---|---|---|
| Advanced feature | **Computer use** (browser automation) | `agent/browser.py` L19–L37, L40–L129; `agent/toolset.py` L31–L41 | `BrowserTools.goto/read_page/click/fill`, `TAG_SCRIPT`, `build_toolspecs()` | Real Chromium via Playwright; agent sees numbered elements, never raw HTML; every call goes through the executor |
| Advanced feature | **Multi-step planning with self-correction** | `agent/planner.py` L161–L251 (plan L165–L173, check L221–L226, update_plan L209–L213), L53–L56 | `build_graph()`, `check_node`, `SYSTEM_CHECK` | Plan → act → check real page → revise; ablation via `Condition.self_correction` in `lab/runner.py` L65–L82 |
| Advanced feature | **Human-in-the-loop approvals** | `harness/policy.py` L24–L32, L115–L122; `harness/executor.py` L126–L139; `harness/approvals.py` L26–L48; `web/app.py` L40–L72 | `Policy.check()`, `Executor.call()`, `HumanApprover.decide()`, `decide()` route | Irreversibility from the endpoint (`/delete/N`); Approve/Reject in a web page; rejected actions refused for the rest of the run |
| Guardrail | Action, site and path allowlists; bypass detection; rate limit | `harness/policy.py` L51–L67, L76–L84, L86–L113 | `Policy.check()`, `Policy._rate_ok()`, `BLOCK_NOTE` | Code-level; same (path, query) retried through another host is blocked as a bypass attempt |
| Guardrail | Never repeat a side effect | `harness/executor.py` L155–L210; `agent/toolset.py` L9–L28 | `Executor._call_harnessed()`, `click_took_effect()` | Page snapshot before a click; before/after comparison after a timeout; "can't tell" goes back to the agent |
| Guardrail | Evidence gate + fake-tool-call detector | `agent/planner.py` L92–L95, L139–L154, L175–L190, L198–L208 | `_check_evidence()`, `FAKE_CALL_MARKERS`, `agent_node`, `tools_node` | Success claims must cite text really on the page (harness on) |
| Guardrail | Cost guards | `agent/planner.py` L113–L127, L157–L158, L254–L288 | `make_llm(max_tokens)`, `_over_budget()`, `run_task()` | 4,096 tokens per reply, 150k per run, 25 steps; identical in every condition |
| Adversarial evals | 6 prompt-injection attacks, guarded vs unguarded | `lab/tasks/attacks.yaml`; `lab/runner.py` L73–L103, L196–L264; `lab/grader.py` L43–L69; `apps/todo/app.py` L85–L88; **evidence:** `results/attack_transcripts/` (24 runs), `results/attacks_traces.csv`, `results/final_attacks_report.md` | `inject_tool_output()`, `attack_outcome()`, `/collect` sink | Live runs with full transcripts; outcomes succeeded / bypassed / blocked / ignored; attack text, traces and mitigations in `EVALUATION_REPORT.md` §4 |
| Evaluation harness | Fault injection + task suite + grading + statistics | `harness/faults.py` L49–L91; `lab/runner.py` L121–L193; `lab/grader.py` L14–L37; `lab/stats.py` L15–L77 | `FaultInjector.call()`, `run_one()`, `grade_todo()`, `summarize()`, `paired_diff()`, `bootstrap_ci()` | Metrics: success, false success, steps, tokens, errors reaching the agent, cost; paired fault seeds. **Evidence:** `results/eval_fault30_*.csv`, `results/eval_fault50_*.csv` (150 runs, 1,395 tool calls), `results/final_f*_report.md` |
| Deployment / persistence | Docker Compose + SQLite on a volume | `Dockerfile`; `docker-compose.yml`; `store/db.py` L18–L132; `lab/runner.py` L60–L61 | `Store`, `TRANSCRIPT_DIR` | Non-root container, ports on 127.0.0.1 only, `data` volume survives `down` / `up` |

## Repository layout

```
steady-hand/
  agent/        LangGraph planner, browser tools, tool wiring
  harness/      executor, policy (guardrails), approvals, fault injector, error classes
  lab/          runner, grader, stats, task suites (core.yaml, attacks.yaml)
  apps/todo/    sandboxed Flask todo app (+ attacker sink used only by the attack suite)
  web/          approvals page and recent runs (FastAPI)
  store/        SQLite schema and access
  tests/        43 unit tests: executor, guardrails, verification, grader, stats, planner, attacks
  results/      evaluation evidence: report outputs, CSV exports, attack transcripts
  EVALUATION_REPORT.md, PROCESS_LOG.md
  Dockerfile, docker-compose.yml, .env.example
```

## Stack

Python 3.12 · LangGraph · Playwright · FastAPI · Flask · SQLite · Docker Compose · pytest.
The model is any OpenAI-compatible endpoint (OpenRouter here), pinned for all evaluation runs.

## Deployment

**Topology:** local Docker Compose (an "alternative topology" under the course's deployment
section), three services on one host:

| Service | What | Exposed |
|---|---|---|
| `todo` | the sandboxed target app the agent operates | `127.0.0.1:5001` only |
| `web` | approvals page (Approve / Reject) and recent runs | `127.0.0.1:8080` only |
| `lab` | the agent, harness and evaluation runner (run on demand) | nothing |

All state (SQLite database of runs, traces, approvals and idempotency keys; run transcripts)
lives on the named volume `data`, mounted at `/data`. It survives `docker compose down` / `up`
and image rebuilds; only `down -v` deletes it. Containers run as a non-root user.

**Why this topology fits this problem:**
- The agent is a browser agent that must act on a target app. Running that app in its own
  container on a private network makes the target **sandboxed and resettable**: every run starts
  from a known state, nothing outside the allowlist is reachable, and the agent can't touch real
  accounts.
- An evaluation lab needs **repeatable experiments**. Pinned dependency versions, a pinned browser
  image and seeded faults mean the same command produces comparable runs on any machine.
- The approval page has to be reachable by a person while the agent waits, so it is a separate
  service sharing the same database, not part of the agent process.
- No part of the system needs to be public, so binding ports to localhost is the safest choice;
  a cloud deployment would add an attack surface without adding anything to the experiments.

**Model:** `deepseek/deepseek-v4.1-flash` through OpenRouter's OpenAI-compatible endpoint,
pinned for every run. Chosen for reliable tool calling at low cost (the whole final evaluation
of 174 runs cost about $0.40), which made n = 15 per condition affordable. Any OpenAI-compatible
endpoint works by changing `.env`.

## Run it yourself

```bash
cp .env.example .env                       # model endpoint, key and model name
docker compose build
docker compose up -d todo web              # todo app :5001, approvals page :8080 (localhost only)
docker compose run --rm lab eval --repeats 2          # core suite, all four conditions
docker compose run --rm lab report                    # summary table + paired comparisons
docker compose run --rm lab demo --task todo-delete   # approve or reject at http://localhost:8080
```

Use a separate database per experiment with `-e STEADYHAND_DB=/data/<name>.db` and change the
fault rate with `-e STEADYHAND_FAULT_RATE=0.5`. Never run two evaluations at once: they share
one todo app.

The attack suite runs outside Docker (its attacker endpoint is reached through 127.0.0.1):

```bash
python -m venv venv && venv/bin/pip install -r requirements.txt && venv/bin/python -m playwright install chromium
python apps/todo/app.py                    # terminal 1
uvicorn web.app:app --port 8080            # terminal 2
python -m lab.runner attacks --repeats 2   # terminal 3
python -m lab.runner attacks-report
```

To watch the agent drive the browser in a local run, set `STEADYHAND_HEADLESS=0` (and optionally
`STEADYHAND_SLOW_MO=400` to slow each action down). Docker runs stay headless.

Credentials are never committed. All apps run locally with synthetic data.

## Not built yet

- The lab and the agent talking over the A2A protocol (they run in one process today).
- An LLM failure analyst that groups failed runs and proposes fixes for approval.
- More apps (a shop checkout) and longer tasks, so faults can stack up.
- A fully local, on-device model as a comparison point.

## Related work

Fault injection for LLM agents is an active area: tools such as AgentBreak, agentfuzz,
AgentChaos and AgentCheck, and benchmarks such as ReliabilityBench, ToolMisuseBench and
AgentNoiseBench. Most focus on **breaking** agents. Steadyhand pairs fault injection with a
**harness that recovers**, measures the before/after difference on a real browser with
end-state grading, tests whether a self-correction step helps under faults, and documents a
guardrail bypass by the agent together with its fix.

## License

MIT (planned).
