# Steadyhand: an agent harness that recovers when tools fail

Agents look great in demos and fall apart in production. A tool times out, a page loads half
of its content, an API returns garbage, a click lands on the wrong element. Most agents either
crash or, worse, **report success on a task they never finished**.

Steadyhand is two things built to work together:

1. **A reliable harness** for a tool-using browser agent. Every tool call runs through an
   executor with timeouts, retries, idempotency, guardrails and a human approval gate, and a
   planner that checks the real state of the page before it believes it succeeded.
2. **A quality lab** that crash-tests agents on purpose. It runs a task suite while injecting
   tool failures, grades each run on the **final state of the app** (not on what the agent
   says), and reports success rates with confidence intervals, so you can tell whether a
   change actually made the agent better.

The question it answers: *when tools fail, how much does a good harness actually help, and
does an agent's self-correction help or hurt?*

> Status: in active development. Numbers in the Results section are filled in as runs
> complete.

## What it does

| Capability | How |
|---|---|
| Browser agent | A LangGraph planner drives a real browser (Playwright) on sandboxed web apps |
| Plan, check, revise | After each step the planner reads the actual page state and revises the plan if the world doesn't match what it expected |
| Reliable tool execution | Timeouts, retries with backoff, idempotency keys so a retry can never act twice, and per-call error classification |
| Guardrails in code | Site allowlist, action allowlist, rate limit, and a hard stop on irreversible actions until a human approves |
| Human approval | Submits, purchases and deletes pause and appear in a web page with **Approve / Reject**; the analyst's proposed fixes wait there too |
| Fault injection | Switchable faults between the executor and the tools: timeouts, slow responses, malformed results, crashes, stale page state |
| Quality lab | Runs tasks × fault modes × repeats, grades end state, computes success rates with bootstrap confidence intervals |
| Failure analyst | An LLM agent groups failed runs by cause and proposes a fix for human review |
| Agent-to-agent | The lab talks to the agent over the A2A protocol, so it can test any A2A-speaking agent, not just this one |
| Durable state | Traces, approvals and failure history live in SQLite on a Docker volume and survive `docker compose down` / `up` |

## Architecture

```mermaid
flowchart LR
    subgraph LAB["Quality lab (A2A client)"]
        RUN["Task runner<br/>tasks × fault modes"]
        GRD["Grader + stats<br/>end state, bootstrap CIs"]
        ANA["Failure analyst<br/>groups failures, proposes fixes"]
    end

    subgraph AGT["Agent service (A2A server)"]
        PLN["Planner (LangGraph)<br/>plan → act → check → revise"]
        EXE["Harness executor<br/>timeouts · retries · idempotency<br/>allowlists · rate limit"]
        FLT["Fault injector<br/>switchable per run"]
    end

    subgraph APPS["Sandboxed web apps"]
        T1["Todo app"]
        T2["Shop app"]
    end

    WEB["Web app<br/>approvals + dashboard"]
    DB[("SQLite volume<br/>traces · approvals · memory")]

    RUN -->|"A2A task"| PLN
    RUN -.->|"fault mode"| FLT
    PLN --> EXE --> FLT -->|"Playwright"| APPS
    EXE -->|"irreversible action"| WEB
    EXE --> DB
    DB --> GRD
    APPS -->|"end state"| GRD
    GRD --> ANA -->|"proposed fix"| WEB
```

### One tool call, step by step

```mermaid
sequenceDiagram
    autonumber
    participant P as Planner
    participant E as Executor
    participant G as Guardrails
    participant H as Human (web app)
    participant F as Fault injector
    participant B as Browser / app

    P->>E: action (e.g. click "Place order")
    E->>G: check site + action allowlist, rate limit
    alt blocked
        G-->>E: deny (logged)
        E-->>P: blocked, choose another step
    else irreversible action
        E->>H: approval request
        H-->>E: Approve / Reject
    end
    E->>F: call with timeout + idempotency key
    F->>B: real call, or injected fault
    alt fault or timeout
        F-->>E: error
        E->>E: classify, back off, retry (same key)
    else success
        B-->>E: result
    end
    E-->>P: result + error class
    P->>B: read page state
    P->>P: does the state match the goal? if not, revise plan
    E->>E: one trace row per call (SQLite)
```

## How it works

**The planner never trusts its own word.** After every step it reads the page and checks
whether the state matches what the step was supposed to do. "I clicked Add to cart" is not
evidence; a cart count that went from 0 to 1 is. If the check fails, the planner revises the
plan rather than moving on.

**The executor owns reliability, not the model.** Timeouts, retries and backoff are code, not
prompt instructions. Each action carries an idempotency key, so a retry after a timeout can't
place the same order twice. Errors are classified (timeout, malformed result, element missing,
blocked) so the planner gets a useful signal instead of a stack trace.

**Guardrails are enforced outside the model.** The browser can only reach allowlisted hosts,
only perform allowlisted actions, and is rate-limited. Irreversible actions stop and wait for a
human. Page text, form contents and tool results are treated as untrusted data: even if an
injected instruction fools the model, the executor still refuses an action that isn't allowed.

**The lab grades outcomes, not transcripts.** Each task defines the end state that counts as
success (an item exists, an order total is correct, a record was deleted). The grader queries
the app directly. An agent that says "done" without doing the work fails.

**Comparisons are statistical.** Each configuration runs the same tasks several times. Success
rates come with bootstrap confidence intervals, and configurations are compared with paired
tests on the same tasks, so "better" means better beyond run-to-run noise.

## Evaluation design

| Condition | Faults | Harness | Self-correction |
|---|---|---|---|
| Baseline | off | on | on |
| Raw agent under faults | on | off | on |
| Steadyhand under faults | on | on | on |
| Ablation: no self-correction | on | on | off |

Metrics: task success rate (end state), recovery rate after an injected fault, false-success
rate (agent claimed success, end state says no), steps and tokens per task, latency, approval
requests per task, and guardrail blocks.

Security: live prompt-injection attacks against the real agent, injected through page text,
form fields and tool results, with full traces and the guardrail that stopped each one.

## Results

_Filled in as runs complete: model and version, sample sizes, dates, success rates with
confidence intervals, attack outcomes, failure modes and cost per session._

## Repository layout

```
steadyhand/
  agent/        LangGraph planner, browser tools, A2A server
  harness/      executor, guardrail policy, approvals, idempotency, fault injector
  lab/          task specs, runner, grader, stats, failure analyst, A2A client
  apps/         sandboxed Flask test apps (todo, shop)
  web/          approval page and results dashboard (FastAPI)
  store/        SQLite schema and access
  attacks/      prompt-injection fixtures and traces
  tests/        unit tests for executor, guardrails, idempotency, grader
  docker-compose.yml
  .env.example
```

## Stack

Python 3.12 · LangGraph · Playwright · FastAPI · Flask · SQLite · A2A Python SDK ·
Docker Compose · pytest. The model is reached through an OpenAI-compatible endpoint and is
pinned per evaluation run.

## Run it yourself

```bash
cp .env.example .env          # add your model endpoint and key
docker compose up -d          # agent, lab, test apps, web app
docker compose run lab run --suite core --faults on --repeats 3
# approvals and results: http://localhost:8080
```

Credentials are never committed. All test apps run locally with synthetic data.

## Related work

Fault injection for LLM agents is an active area: tools such as AgentBreak, agentfuzz,
AgentChaos and AgentCheck, and benchmarks such as ReliabilityBench, ToolMisuseBench and
AgentNoiseBench. Most focus on **breaking** agents. Steadyhand pairs fault injection with a
**harness that recovers**, measures the before/after difference on a real browser with
end-state grading, and tests whether self-correction helps under faults.

## License

MIT (planned).
