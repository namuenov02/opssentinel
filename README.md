# OpsSentinel

Multi-agent system for detecting, diagnosing and anticipating incidents in containerized applications.
PFA EMSI 2026-2027.

> Rule: OpsSentinel never executes an action by itself. Every action must be in `allowed_actions.yaml` and approved by a human.

## Prerequisites

Everyone works inside **Ubuntu on WSL2** with:

- Docker + Docker Compose
- Git and a GitHub account (with access to this repo)
- Python 3.12 and [uv](https://docs.astral.sh/uv/)

Quick check:

```bash
docker --version && docker compose version
uv --version
git --version
```

## Getting started

```bash
git clone https://github.com/namuenov02/opssentinel.git
cd opssentinel
uv sync
cp .env.example .env     # then fill in your own keys
uv run pytest
uv run ruff check .
```

If the tests and the lint pass, your setup is ready.

## Environment variables

Copy `.env.example` to `.env` and fill it in. **Never commit `.env`**, it is in `.gitignore`.

| Variable | Description |
|---|---|
| `GROQ_API_KEY` | Your personal key from https://console.groq.com |
| `LLM_PROVIDER` | `groq` or `ollama` |
| `LLM_MODEL` | Model name (e.g. `openai/gpt-oss-20b` on Groq, `qwen3` on Ollama) |
| `OLLAMA_BASE_URL` | `http://localhost:11434/v1` |
| `ACTUATOR_DRY_RUN` | `true` (default): commands are only simulated. Set to `false` to really execute approved actions, on a test stack only |
| `PROMETHEUS_URL` | Prometheus used by the recovery check (default `http://localhost:9090`) |
| `OPSSENTINEL_DB` | SQLite file holding proposals, the audit log and agent outputs (default: in memory, lost on restart). The Docker image sets it to `/data/opssentinel.db` on a volume |

## Project structure

```
src/opssentinel/
  contracts/      Pydantic data contracts (Incident, RiskAlert, Evidence, ...)
  sentinel/       ML anomaly detection and root cause ranking
  oracle/         Forecasting and time-to-saturation
  supervisor/     Deterministic routing (Incident -> Investigator, RiskAlert -> Planner)
  investigator/   LLM agent (ReAct) that builds a Diagnosis
  planner/        LLM agent (ReAct) that builds an ActionProposal
  verifier/       Replays every cited evidence and validates the Diagnosis
  guardrail/      allowed_actions.yaml check, limits, dry-run
  actuator/       The only component allowed to execute approved actions
  api/            FastAPI backend and web interface
  mcp_server/     Read-only tools (ops-mcp)
  evaluation/     Validation-loop evaluation and model-selection studies on public data (NAB)
config/           Configuration files (allowed actions, runbooks, data sources)
deploy/           Docker Compose files (observability stack, test environment)
labs/             Scripted test campaigns (WordPress/MySQL genericity test)
docs/evaluation/  Evaluation report: model selection, figures and raw results
tests/            Automated tests
docs/             Documentation
```

## Team workflow

1. **Never push directly to `main`.** Work on a branch and open a Pull Request.
2. Branch names: `feat/<topic>`, `fix/<topic>`, `docs/<topic>`.
3. A PR needs a green CI and at least one review from a teammate.
4. Pull the latest `main` before starting new work.

```bash
git checkout main
git pull
git checkout -b feat/my-feature

# ... work ...

uv run pytest && uv run ruff check .
git add .
git commit -m "feat: short description"
git push -u origin feat/my-feature
```

Then open a Pull Request on GitHub.

Commit messages: `feat:`, `fix:`, `docs:`, `test:`, `refactor:`, `chore:`.

## Adding a dependency

Always use `uv` so that versions stay pinned for everyone, then commit `pyproject.toml` and `uv.lock`:

```bash
uv add <package>
uv add --dev <package>     # development only
```

After pulling changes from others, run `uv sync`.

## Running the observability stack

```bash
cd deploy/observability
docker compose up -d
docker compose ps
```

| Service | URL |
|---|---|
| Prometheus | http://localhost:9090 |
| cAdvisor | see the port published in `deploy/observability/docker-compose.yml` |
| Loki (logs, collected by Alloy) | http://localhost:3100/ready |

Set `LOKI_URL=http://localhost:3100` so that Sentinel reads the logs.

Stop everything with `docker compose down`.

## Running the API

```bash
uv run uvicorn opssentinel.api.app:app --reload
```

Open http://127.0.0.1:8000/docs for the interactive page (submit, approve and reject proposals).
Load demo data with `uv run python scripts/seed_demo.py`, then open http://127.0.0.1:8000.

| Endpoint | Description |
|---|---|
| `GET /health` | Health check |
| `POST /proposals` | Submit an `ActionProposal`; the guardrail returns it as `pending` (with its dry-run command) or `blocked` |
| `GET /proposals` | List proposals (`?status=pending`) |
| `GET /proposals/{id}` | One proposal with its guardrail result |
| `POST /proposals/{id}/approve` | Human approval (the guardrail is checked again) |
| `POST /proposals/{id}/reject` | Human rejection with a reason |
| `POST /proposals/{id}/execute` | Run an approved proposal through the actuator (dry-run unless `ACTUATOR_DRY_RUN=false`); stores the `ActionResult` |
| `GET /audit` | Log of every submission, block, approval and rejection |
| `GET /` or `/ui` | Web interface (proposals, incidents, alerts, diagnoses, audit) |
| `POST /incidents`, `GET /incidents` | Incidents produced by Sentinel |
| `POST /alerts`, `GET /alerts` | Risk alerts produced by Oracle |
| `POST /evidence`, `GET /evidence/{id}` | Evidence collected by ops-mcp |
| `POST /diagnoses`, `GET /diagnoses` | Diagnoses produced by the Investigator (cited evidence must exist) |
| `POST /diagnoses/{incident_id}/verification`, `GET ...` | Verdict of the verifier for a diagnosis (stored once; shown in the UI and in the report) |
| `GET /incidents/{id}/report` | Incident report in Markdown (summary, timeline, diagnosis, evidence, actions), built only from recorded data |

The API is local only (no authentication yet): keep it on `127.0.0.1`.

## Running with Docker

```bash
docker compose up -d --build
```

The API is available at http://127.0.0.1:8000 (localhost only, no authentication yet). Execution is dry-run by default.

Real execution, on a test stack only:

```bash
DOCKER_GID=$(stat -c '%g' /var/run/docker.sock) \
  docker compose -f docker-compose.yml -f docker-compose.real.yml up -d
```

This mounts the Docker socket into the API container, which gives it control of the host's Docker. The recovery check reads Prometheus from the host (`http://host.docker.internal:9090`), so start `deploy/observability` first.

## Running the demo of the agents

The demo runs the whole chain (Sentinel, Oracle, Investigator, verifier, Planner) on a simulated lab and sends the results to the API. Stop the Docker API first, because both use port 8000.

```bash
# terminal 1: API and web interface
OPSSENTINEL_DB=data/demo.db uv run uvicorn opssentinel.api.app:app --port 8000

# terminal 2: the demo
uv run python scripts/demo_cerveaux.py --llm scripted     # no network, no API key
uv run python scripts/demo_cerveaux.py                    # Groq if GROQ_API_KEY is set in .env
uv run python scripts/demo_cerveaux.py --injection        # security test with poisoned logs
```

Then open http://127.0.0.1:8000, enter your name, and approve or reject the proposals.

## Generic test: WordPress and MySQL

A stack that was not used during development. OpsSentinel is pointed at it with configuration files only.

```bash
cd deploy/generic-test && cp .env.example .env && docker compose up -d && cd ../..
docker compose -f docker-compose.yml -f docker-compose.wordpress.yml up -d --build
```

| File | Role |
|---|---|
| `deploy/generic-test/docker-compose.yml` | WordPress (`wp-web`, port 8082) and MySQL (`wp-db`) |
| `config/generic-wordpress/allowed_actions.yaml` | Allowed actions, each bound to its container |
| `config/generic-wordpress/recovery_checks.yaml` | PromQL recovery queries per action |

`tests/test_generic_config.py` checks the configuration and that no service name is hard-coded in `src/`.

## Evaluating the validation loop

```bash
uv run python -m opssentinel.evaluation --output docs/evaluation-loop.md
```

Replays 27 scenarios (legitimate use, attacks on the guardrail, workflow rules) on a fresh API and reports where each one ended and whether any unexpected command ran. The result is also checked by `tests/test_evaluation.py` in CI.

## Data and model selection

The models used by Sentinel and Oracle are **chosen on real, public, labelled data**, with a protocol
that never looks at the series it scores. Full report (in French): [`docs/evaluation/`](docs/evaluation/README.md).

**Dataset: NAB, the Numenta Anomaly Benchmark** ([numenta/NAB](https://github.com/numenta/NAB), MIT license).
We use the 20 series that look like what OpsSentinel monitors: 17 AWS CloudWatch metrics (EC2 CPU,
network and disk, ELB requests, RDS CPU) and 3 IT system failures with a known cause, with the anomaly
windows labelled by Numenta. The data is **not committed**: it is downloaded at a pinned commit and every
file is checked against its SHA-256 (`src/opssentinel/evaluation/nab_manifest.json`).

```bash
uv run python -m opssentinel.evaluation.nab                 # download + verify (data/external/nab, git-ignored)
uv run python -m opssentinel.evaluation.detection_study     # Sentinel: 5 anomaly detectors (~2 min)
uv run python -m opssentinel.evaluation.forecast_study      # Oracle: 7 forecasting models (~3 min)
uv run python -m opssentinel.evaluation.report              # figures for docs/evaluation/
```

| Study | Models compared | Metrics | Decision |
|---|---|---|---|
| Sentinel (anomaly detection) | z-score, robust z-score, Isolation Forest, One-Class SVM, LOF | recall, precision, F1, false alerts/day, detection delay, cost | `detection.method: zscore`, threshold 7.4 (leave-one-series-out) |
| Oracle (2-hour forecast) | persistence, same-time-yesterday, linear trend, Ridge, SVR, Random Forest, LightGBM | MASE, MAE, RMSE, interval coverage, cost | `forecast.model: ridge`, 15 calibration windows |

Accuracy is not used: anomalies are rare, so a model that never alerts would score about 99 %.

> Lavin, A. and Ahmad, S. (2015). *Evaluating Real-time Anomaly Detection Algorithms – the Numenta Anomaly Benchmark*. IEEE ICMLA.

## Useful commands

```bash
uv run pytest                 # run tests
uv run ruff check .           # lint
uv run ruff check . --fix     # auto-fix lint issues
docker compose logs -f <svc>  # follow a service's logs
docker stats                  # live resource usage
```

## Rules for everyone

- Hard-coded service names or app-specific rules are forbidden in the code: everything goes through configuration files.
- Agent tools are read-only. Only the `actuator` can act.
- Logs are untrusted data (prompt injection): never pass them to an LLM as instructions.
- Every function exchanging data between agents uses the Pydantic contracts in `contracts/`.
- No secrets in the repository.

## Team

| Member | Area |
|---|---|
| Ayman KAFIF | Data, observability and ML (Sentinel, Oracle) |
| Abderrahman AMMAR EL IDRISSI | LLM agents (Investigator, Planner, ops-mcp, verifier) |
| Mohammed Amine BELLAR | Repo, CI, contracts, guardrail, actuator, API and UI |
