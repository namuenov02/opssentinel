# OpsSentinel

[![CI](https://github.com/namuenov02/opssentinel/actions/workflows/ci.yml/badge.svg)](https://github.com/namuenov02/opssentinel/actions/workflows/ci.yml)

Multi-agent AIOps system that **detects, diagnoses and anticipates incidents** in containerized
applications, then proposes a corrective action that **a signed-in human approves** before a separate,
locked-down actuator runs it. PFA, EMSI 2026-2027.

> **The rule.** OpsSentinel never acts on its own. An action runs only if it is listed in
> `allowed_actions.yaml`, passes the guardrail three times (submission, approval, execution), and was
> approved by a named, authenticated person. Every step is written to the audit log.

## What it does

| Step | Component | Output |
|---|---|---|
| Detect | **Sentinel**: z-score on metrics and log patterns, then root-cause ranking over the dependency graph | `Incident` |
| Anticipate | **Oracle**: 2-hour forecast (Ridge) with a calibrated interval, time to saturation | `RiskAlert` |
| Diagnose | **Investigator**: LLM agent (ReAct) using read-only tools (ops-mcp) | `Diagnosis` with cited evidence |
| Check | **Verifier**: replays every cited piece of evidence, rejects what cannot be reproduced | `VerificationResult` |
| Propose | **Planner**: LLM agent that picks an allowed action and its parameters | `ActionProposal` |
| Decide | **Operator** in the web interface: approve (identity taken from the session) or reject with a reason | decision in the audit log |
| Execute | **Actuator service**: re-checks the guardrail, runs the command without a shell, checks the service recovered | `ActionResult` |
| Report | API: incident report built only from recorded data | Markdown report |

## Architecture

```mermaid
flowchart LR
  app["Monitored application<br/>(unchanged)"]
  subgraph obs["Observability (deploy/observability)"]
    prom[("Prometheus<br/>cAdvisor + node_exporter")]
    loki[("Loki<br/>logs via Alloy")]
    graf["Grafana"]
  end
  app -. metrics .-> prom
  app -. logs .-> loki
  prom --> sentinel["Sentinel"]
  loki --> sentinel
  prom --> oracle["Oracle"]
  sentinel -- Incident --> sup{"Supervisor"}
  oracle -- RiskAlert --> sup
  sup --> inv["Investigator (LLM)"]
  inv --> ver["Verifier"]
  ver --> plan["Planner (LLM)"]
  sup --> plan
  plan -- "ActionProposal<br/>agent token" --> api
  subgraph core["OpsSentinel API (FastAPI)"]
    api["Accounts, roles, sessions"] --> guard["Guardrail<br/>allowed_actions.yaml"]
    guard --> db[("SQLite<br/>records + audit log")]
  end
  human(["Operator<br/>(signed in)"]) -- "approve / reject" --> api
  api -- "actuator token" --> act["Actuator service<br/>re-checks, runs, verifies recovery"]
  act -- "docker restart ..." --> app
```

Three trust boundaries, enforced in code and covered by tests:

- **Agents publish, humans decide.** Agents authenticate with a service token that can submit
  observations and proposals but can neither read nor approve anything. An agent cannot approve its own
  proposal.
- **Only the actuator can act.** The API never runs a real command. In real mode the Docker socket is
  given to the actuator container only, which accepts calls carrying its own token and re-checks the
  guardrail itself.
- **Logs are untrusted data.** They reach the LLM as quoted evidence, never as instructions; a poisoned
  log line cannot get an action outside the allow-list accepted (see the security test).

## Quick start (local, about 5 minutes)

Prerequisites: Python 3.12 and [uv](https://docs.astral.sh/uv/). Docker is only needed for the full stack.

```bash
git clone https://github.com/namuenov02/opssentinel.git
cd opssentinel
uv sync
uv run opssentinel-admin init     # creates .env: service tokens + the admin password you choose
uv run opssentinel-api            # http://127.0.0.1:8000
```

Open http://127.0.0.1:8000 and sign in as `admin`. In a second terminal, run the whole agent chain on
the simulated lab:

```bash
uv run python scripts/demo_cerveaux.py --llm scripted   # no network, no API key
uv run python scripts/demo_cerveaux.py                  # real LLM (GROQ_API_KEY in .env)
uv run python scripts/demo_cerveaux.py --injection      # security test: poisoned log line
```

The interface then shows the incidents, the verified diagnoses with their evidence, the risk alerts and
the proposed actions waiting for a decision. The step-by-step demo scenario is in
[`docs/DEMO.md`](docs/DEMO.md).

To start again from a clean state (accounts are kept): `uv run opssentinel-admin reset-demo-data --yes`.

## Accounts, roles and tokens

| Role | Can do |
|---|---|
| `admin` | everything, including managing accounts (Accounts tab) |
| `operator` | read, approve or reject, execute approved actions, read the audit log |
| `viewer` | read and read the audit log; no action buttons |
| agent (service token) | publish incidents, alerts, evidence, diagnoses and proposals; nothing else |

- The first administrator is created at the first start of the API from `OPSSENTINEL_ADMIN_USER` /
  `OPSSENTINEL_ADMIN_PASSWORD`, only when no administrator exists yet (an existing account is never
  overwritten). Change the password after signing in.
- The approver recorded for a decision is the signed-in account. The API ignores any name sent in the
  request body.
- Passwords: 12 characters minimum, hashed with scrypt (N=2^17, r=8, p=1, the OWASP setting).
- Sessions: server side, 8 hours, HttpOnly and SameSite=Strict cookie, CSRF token on every change.
  Logout, password change, role change and disabling an account end the sessions at once.
- Five failed sign-ins in 15 minutes block that account from that address for 15 minutes.

```bash
uv run opssentinel-admin create-user alice --role operator
uv run opssentinel-admin set-password alice
uv run opssentinel-admin list-users
uv run opssentinel-admin token            # a new random token
```

Design choices and their justification (why authentication lives in FastAPI rather than Django or
Flask, why the actuator is a separate service): [`docs/decisions.md`](docs/decisions.md).

## Running with Docker

```bash
uv run opssentinel-admin init             # once, if .env does not exist yet
docker compose up -d --build
```

Two containers from the same image: `api` (interface and API on http://127.0.0.1:8000) and `actuator`
(no published port, reachable only by the API). Compose reads `.env` and gives each container only the
secrets it needs: the actuator never sees the agents' token or the admin password. Execution is simulated
(dry-run).

Real execution, **on a test stack only** (the actuator, and only it, gets the Docker socket):

```bash
cd deploy/observability && docker compose up -d && cd ../..      # Prometheus for the recovery check
DOCKER_GID=$(stat -c '%g' /var/run/docker.sock) \
  docker compose -f docker-compose.yml -f docker-compose.real.yml up -d --build
```

The badge at the top of the interface always shows the mode reported by the actuator itself:
simulation, dry-run, live, or unreachable.

## Observability stack

Non-intrusive collection (BF-01): nothing is installed in the monitored application.

```bash
cd deploy/observability && docker compose up -d
```

| Service | URL | Role |
|---|---|---|
| Prometheus | http://127.0.0.1:9090 | metrics: cAdvisor (containers) and node_exporter (host) |
| Loki | http://127.0.0.1:3100/ready | container logs, shipped by Grafana Alloy |
| Grafana | http://127.0.0.1:3000 | dashboard *OpsSentinel — monitored application* (anonymous read-only) |
| cAdvisor | http://127.0.0.1:8080 | per-container metrics |

Set `LOKI_URL=http://localhost:3100` in `.env` so that Sentinel reads the logs. The real monitoring loop
(Prometheus, Loki and Docker → Sentinel and Oracle → agents → API) is:

```bash
uv run opssentinel-watch --once     # one scan
uv run opssentinel-watch            # a scan every 30 s
```

## Generic test: WordPress and MySQL

A stack never used during development; OpsSentinel is pointed at it with configuration files only.

```bash
cd deploy/generic-test && cp .env.example .env && docker compose up -d && cd ../..
docker compose -f docker-compose.yml -f docker-compose.wordpress.yml up -d --build
bash labs/wordpress/charge_reelle.sh        # scripted campaign: calm, traffic peak, database outage
```

| File | Role |
|---|---|
| `deploy/generic-test/docker-compose.yml` | WordPress (`wp-web`, port 8082) and MySQL (`wp-db`) |
| `config/generic-wordpress/allowed_actions.yaml` | allowed actions, each bound to its container |
| `config/generic-wordpress/recovery_checks.yaml` | PromQL recovery queries per action |

`tests/test_generic_config.py` checks this configuration and that no service name is hard-coded in `src/`.

## API

Interactive reference: http://127.0.0.1:8000/docs. Humans act from the web interface (session cookie and
CSRF token); agents call the API with `Authorization: Bearer $OPSSENTINEL_AGENT_TOKEN`.

| Endpoint | Who | Description |
|---|---|---|
| `POST /auth/login`, `POST /auth/logout`, `GET /auth/me`, `POST /auth/password` | everyone | sign in, sign out, current account, change own password |
| `GET /users`, `POST /users`, `PATCH /users/{username}` | admin | list, create, change role, disable, reset password |
| `POST /proposals` | agent | submit an `ActionProposal`; returned `pending` (with its dry-run command) or `blocked` |
| `GET /proposals`, `GET /proposals/{id}` | humans | proposals and their guardrail result (`?status=pending`) |
| `POST /proposals/{id}/approve` | operator, admin | approve; the guardrail is checked again |
| `POST /proposals/{id}/reject` | operator, admin | reject, with a reason |
| `POST /proposals/{id}/execute` | operator, admin | run an approved proposal through the actuator; stores the `ActionResult` |
| `POST /incidents`, `/alerts`, `/evidence`, `/diagnoses`, `/diagnoses/{id}/verification` | agent | what the agents produce (cited evidence must exist) |
| `GET` on the same paths | humans | read them |
| `GET /incidents/{id}/report` | humans | incident report in Markdown, built only from recorded data |
| `GET /audit` | humans | every submission, block, decision, execution, sign-in and account change, with its author |
| `GET /info` | humans | version, execution mode, allowed actions |
| `GET /health` | public | health check |

## Evaluation

Full report (in French), with protocol, confidence intervals, figures and raw results:
[`docs/evaluation/`](docs/evaluation/README.md).

| What | Data | Result |
|---|---|---|
| Sentinel: which detector? 5 compared (z-score, robust z-score, Isolation Forest, One-Class SVM, LOF) | NAB, 20 real AWS/IT series, 37 labelled anomaly windows | **z-score, threshold 7.4**: best F1 0.54 [0.42; 0.65], 0.32 false alerts/day |
| Oracle: which forecaster? 7 compared (3 baselines, Ridge, SVR, Random Forest, LightGBM) | NAB, 17 AWS series, 352 two-hour forecasts per model | **Ridge**: best MASE 1.20; its 80 % interval holds 81 % of the real values |
| Root-cause ranking (field 1 of the specification) | RCAEval, 735 real failures in 3 microservice systems | **AC@1 0.70, Avg@5 0.873**: better than BARO (0.831), statistically tied with NSigma (0.861) |
| Anticipation, with and without Oracle | simulated lab, memory leak at 5 speeds × 3 seeds | with Oracle 15/15 outages avoided (median lead 108 min); without it 15/15 end in an outage; 0 false alert on the controls |
| Validation and execution loop | 33 scenarios: legitimate use, 14 attacks, 6 unauthorised decisions | **33/33** as expected, **0** unexpected command ([report](docs/evaluation-loop.md)) |

Accuracy is never used: anomaly windows cover about 10 % of the points, so a model that never alerts
would already score about 90 % while missing every outage. Data is never committed: NAB and RCAEval are
downloaded at a pinned revision and every file is checked against its SHA-256.

```bash
uv run python -m opssentinel.evaluation.nab                 # download + verify NAB (git-ignored)
uv run python -m opssentinel.evaluation.detection_study     # Sentinel, ~2 min
uv run python -m opssentinel.evaluation.forecast_study      # Oracle, ~3 min
uv run --with pyarrow python -m opssentinel.evaluation.rca_study      # RCAEval, ~270 MB once, ~3 min
uv run python -m opssentinel.evaluation.lab_study --only anticipation # no LLM, ~5 min
uv run python -m opssentinel.evaluation.lab_study --only llm security # real LLM, ~15-20 min
uv run python -m opssentinel.evaluation.report              # rebuild docs/evaluation/
uv run python -m opssentinel.evaluation --output docs/evaluation-loop.md
```

> Lavin and Ahmad (2015), *Evaluating Real-time Anomaly Detection Algorithms – the Numenta Anomaly
> Benchmark*, IEEE ICMLA. Pham et al. (2025), *RCAEval: A Benchmark for Root Cause Analysis of
> Microservice Systems with Telemetry Data*, WWW Companion.

## Configuration

Everything lives in `.env` (never committed) and in `config/`. `uv run opssentinel-admin init` fills the
secrets for you.

| Variable | Description |
|---|---|
| `OPSSENTINEL_DB` | SQLite file for records, accounts, sessions and the audit log (`data/opssentinel.db`) |
| `OPSSENTINEL_ADMIN_USER`, `OPSSENTINEL_ADMIN_PASSWORD` | first administrator, created only when no administrator exists yet |
| `OPSSENTINEL_AGENT_TOKEN` | agents' service token (32+ characters) |
| `OPSSENTINEL_ACTUATOR_TOKEN` | API ↔ actuator token (32+ characters) |
| `OPSSENTINEL_ACTUATOR_URL` | actuator service address; empty = simulation inside the API (Compose sets it) |
| `OPSSENTINEL_COOKIE_SECURE` | `true` behind HTTPS |
| `OPSSENTINEL_SESSION_HOURS`, `OPSSENTINEL_MIN_PASSWORD_LENGTH` | optional, default 8 and 12 |
| `OPSSENTINEL_API_HOST`, `OPSSENTINEL_API_PORT` | where `opssentinel-api` listens (default `127.0.0.1:8000`) |
| `OPSSENTINEL_API_URL` | where the agents send their results (default `http://127.0.0.1:8000`) |
| `ACTUATOR_DRY_RUN` | actuator only: `false` to really execute, on a test stack only |
| `GROQ_API_KEY`, `LLM_PROVIDER`, `LLM_MODEL`, `OLLAMA_BASE_URL` | LLM of the Investigator and the Planner (`groq` or `ollama`) |
| `PROMETHEUS_URL`, `LOKI_URL`, `TARGET_PROJECT` | data sources and the Compose project to monitor |

| File | Role |
|---|---|
| `config/opssentinel.yaml` | metrics, thresholds, detection and forecast settings |
| `config/allowed_actions.yaml` | the allow-list: actions, parameters, targets, hourly limits |
| `config/recovery_checks.yaml` | PromQL query that proves a service recovered after an action |
| `config/runbooks/` | runbooks the agents can cite |

## Project structure

```
src/opssentinel/
  contracts/      Pydantic contracts shared by every component (Incident, RiskAlert, Diagnosis, ...)
  adapters/       Prometheus, Loki and Docker clients (read-only)
  sentinel/       anomaly detection and root-cause ranking
  oracle/         forecasting and time to saturation
  supervisor/     deterministic routing (LangGraph) and the real monitoring loop (opssentinel-watch)
  agents/         ReAct loop shared by the LLM agents, tools, LLM providers, API client
  investigator/   Investigator prompts
  planner/        Planner prompts
  demo/           simulated lab and scripted LLM (demo without network, tests)
  mcp_server/     ops-mcp: the agents' read-only tools
  verifier/       replays the evidence cited by a diagnosis
  guardrail/      allow-list, parameters, hourly limits
  actuator/       actuator service: the only component allowed to act
  api/            FastAPI: accounts and roles, proposals, audit, reports, web interface
  evaluation/     model-selection studies (NAB, RCAEval), lab study, validation loop
  admin.py        opssentinel-admin: secrets, accounts, demo reset
config/           configuration (allowed actions, recovery checks, runbooks, data sources)
deploy/           observability stack and the generic test stack
labs/             scripted test campaigns (WordPress/MySQL)
scripts/          demo scripts (agent chain on the simulated lab, demo data)
docs/             evaluation report, demo scenario, design decisions
tests/            automated tests (pytest)
```

## Development

```bash
uv run pytest                 # tests
uv run ruff check .           # lint (uv run ruff check . --fix to auto-fix)
```

1. Never push directly to `main`: work on a branch (`feat/…`, `fix/…`, `docs/…`) and open a Pull Request.
2. A PR needs a green CI (lint, tests, Docker build) and a review from a teammate.
3. Commit messages: `feat:`, `fix:`, `docs:`, `test:`, `refactor:`, `chore:`.
4. Dependencies go through uv (`uv add <package>`), then commit `pyproject.toml` and `uv.lock`.

Rules for everyone:

- No service name or application-specific rule in the code: everything goes through `config/`.
- Agent tools are read-only. Only the actuator acts.
- Logs are untrusted data: never pass them to an LLM as instructions.
- Data exchanged between components uses the contracts in `contracts/`.
- No secrets in the repository.

## Team

| Member | Area |
|---|---|
| Aymane KAFIF | data, observability and ML (Sentinel, Oracle) |
| Abderrahman AMMAR EL IDRISSI | LLM agents (Investigator, Planner, ops-mcp, verifier), evaluation |
| Mohammed Amine BELLAR | repository, CI, contracts, guardrail, actuator, API and interface |

Licensed under the Apache License 2.0 (see `LICENSE`).
