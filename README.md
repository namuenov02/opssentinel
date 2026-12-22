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
config/           Configuration files (allowed actions, runbooks, data sources)
deploy/           Docker Compose files (observability stack, test environment)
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
| Abderhman AMMAR EL IDRISSI | LLM agents (Investigator, Planner, ops-mcp, verifier) |
| Mohammed Amine BELLAR | Repo, CI, contracts, guardrail, actuator, API and UI |

## Contributions

### Mohammed Amine BELLAR (Repo, quality and security)

**Development environment**
- Set up Ubuntu on WSL2 with Docker Engine and Docker Compose, `uv`, Python 3.12 and Git.
- Configured WSL resources (`.wslconfig`) to run the observability stack and the test environment.
- Set up GitHub CLI authentication for the team workflow.
- Dockerfile and Docker Compose for one-command startup: multi-stage image, non-root user, healthcheck, localhost-only port, dry-run by default; real execution only through a separate override file.
- Persistence in SQLite (proposals, decisions, results, audit journal, incidents, alerts, evidence, diagnoses), with a Docker volume. An action is saved as `executing` before it runs, so a crash can never lead to a second execution.
- Hourly execution limits are rebuilt from the stored results at startup, so restarting the API cannot reset a safety limit (an execution interrupted by a crash counts as having run).
- Evaluation of the validation and execution loop: 27 replayable scenarios with a results table; it found and fixed a guardrail flaw (a target ending in a newline was accepted).
- Generic test configuration (WordPress + MySQL): test stack, allowed actions and recovery checks as configuration only, plus a test that no service name is hard-coded in the source.

**Repository and quality**
- Created the project structure under `src/opssentinel/` (one package per agent/component), plus `config/`, `deploy/`, `tests/` and `docs/`.
- Added dependency management with `uv` (pinned versions via `pyproject.toml` and `uv.lock`).
- Added `.gitignore` and `.env.example` so that no secret is ever committed.
- Set up the CI pipeline with GitHub Actions (`ruff` lint and `pytest` on every push and pull request).
- Wrote the README with setup instructions, project structure and team workflow (branches, pull requests, commit conventions).

**Data contracts** (`src/opssentinel/contracts/`)
- Defined the Pydantic contracts exchanged between agents: `Incident`, `RiskAlert`, `Evidence`, `Diagnosis`, `VerificationResult`, `ActionProposal`, `ActionResult`.
- Contracts are immutable, reject unknown fields and require evidence for every claim and every proposed action.
- Automated tests in `tests/test_contracts.py`.

**Guardrail and allowed actions** (`src/opssentinel/guardrail/`, `config/allowed_actions.yaml`)
- Allowed actions defined in a YAML file: allowed targets, typed and bounded parameters, hourly rate limit, command template.
- The guardrail rejects any action not in the list, unsafe targets or parameters (shell injection), out-of-range values and requests above the hourly limit.
- Dry-run: the exact command that would run is produced as an argument list, never as a shell string.
- Automated tests in `tests/test_guardrail.py`.

**Approval API** (`src/opssentinel/api/`)
- FastAPI backend to submit, list, approve and reject action proposals (BF-09).
- Each submission goes through the guardrail; approval re-checks it so a stale proposal can't slip through.
- Audit log of every submission, block, approval and rejection (traceability).
- Automated tests in `tests/test_api.py`.
- `POST /proposals/{id}/execute` runs only approved proposals, once, and stores the `ActionResult` (statuses `executed` / `failed`).
- Web interface (BF-12): one page with tabs for proposals, incidents, alerts, diagnoses (with expandable evidence) and the audit log, with approve / reject / execute buttons.
- Endpoints for the other agents to push incidents, alerts, evidence and diagnoses; a diagnosis is refused if it cites evidence that doesn't exist.
- Incident report (BF-11): `GET /incidents/{id}/report` builds a Markdown report (timeline, diagnosis with its evidence, actions, approval and recovery result) by code from recorded data only, with escaped untrusted text; viewable and downloadable from the Incidents tab.
- Verifier verdict (`POST /diagnoses/{incident_id}/verification`): stored once per diagnosis, shown in the Diagnoses tab and in the incident report, with the claims the verifier rejected.

**Actuator** (`src/opssentinel/actuator/`)
- The only component allowed to execute commands (BF-10): it re-runs the guardrail before every execution and counts every attempt against the hourly limit.
- Dry-run by default (`ACTUATOR_DRY_RUN=true`); commands run with `shell=False`, with a timeout and truncated output.
- Produces the `ActionResult` and runs a pluggable recovery check, whose failure never hides the action result.
- Automated tests in `tests/test_actuator.py`.
- Recovery check (BF-10): after a real execution, the actuator asks Prometheus whether the service is healthy again and requires several consecutive healthy answers. The PromQL query per action lives in `config/recovery_checks.yaml`; it is skipped in dry-run.

### Abderrahman AMMAR EL IDRISSI (Detection, forecasting and LLM agents)

**Sentinel, version 2** (`src/opssentinel/sentinel/`)
- Anomaly detection with a robust z-score and Isolation Forest, log templating with Drain3, and root-cause ranking with PageRank (BF-02, BF-03).
- Modules: `detectors.py`, `logs.py`, `rca.py` and `scan.py`.

**Oracle, version 2** (`src/opssentinel/oracle/`)
- Forecasting with LightGBM and an uncertainty interval (BF-04).
- Modules: `forecasting.py` and `scan.py`.

**Data adapters** (`src/opssentinel/adapters/`)
- Adapters for Prometheus (metrics), Loki (logs) and the Docker API, so the agents read real data.

**ops-mcp server and tools** (`src/opssentinel/mcp_server/`, `src/opssentinel/agents/toolbox.py`)
- The tool server used by the agents, and the toolbox that also lets the verifier replay a cited evidence.

**LLM agents** (`src/opssentinel/agents/`, `investigator/`, `planner/`)
- Investigator and Planner built on a ReAct loop (`react.py`), with their prompts.
- LLM access in `llm.py` (Groq when `GROQ_API_KEY` is set), evidence handling in `evidence.py`, rules in `rules.py`.
- `api_client.py` sends incidents, alerts, evidence, diagnoses and proposals to the team API.

**Verifier** (`src/opssentinel/verifier/`)
- Replays each evidence cited by a diagnosis, keeps the confirmed claims and gives the Investigator feedback on the rejected ones (BF-07).

**Supervisor** (`src/opssentinel/supervisor/`)
- LangGraph graph: investigate, verify, publish, then submit a proposal. If the verification fails, the diagnosis goes back to the Investigator up to a configured limit, then the case is escalated to a human.
- Routing is done by code, not by the LLM.

**Configuration and runbooks**
- `src/opssentinel/config.py` and `config/opssentinel.yaml`: agent limits, paths and data sources come from configuration, not from code.
- Five runbooks in `config/runbooks/`: container crash, disk full, error rate, latency and network, memory leak.

**End-to-end demo** (`src/opssentinel/demo/`, `scripts/demo_cerveaux.py`)
- A simulated lab (fake Prometheus, Loki and Docker served over HTTP) and a scripted LLM, so the whole chain runs without network or API key.
- An `--injection` mode that feeds poisoned logs to test prompt-injection resistance.

**Tests**
- `tests/test_brains_agents.py`, `test_brains_docker_api.py`, `test_brains_mcp.py`, `test_brains_oracle.py` and `test_brains_sentinel.py`.

### Aymane KAFIF (Observability, first Sentinel and Oracle, demo)

**Observability stack** (`deploy/observability/`)
- Docker Compose stack with Prometheus and cAdvisor, collecting the machine and container metrics (BF-01).

**Oracle, version 1** (`src/opssentinel/oracle/forecast.py`)
- Predicts when memory will reach a threshold with a linear regression and returns the result as a `RiskAlert` (BF-04).
- Removed a hard-coded service name, to respect the genericity rule.
- Automated tests in `tests/test_oracle.py`.

**Sentinel, version 1** (`src/opssentinel/sentinel/detector.py`)
- First anomaly detector, returning an `Incident` (BF-02).
- Automated tests in `tests/test_sentinel.py`.

**Demo script** (`scripts/envoyer_demo.py`)
- Sends an alert and an incident produced by Sentinel and Oracle to the team API.

**Oracle on real metrics** (`scripts/oracle_reel.py`)
- Reads the memory of a container from Prometheus over the last 10 minutes and gives it to Oracle, which predicts when a threshold will be reached.

**Real dataset** (`data/donnees_reelles.csv`, `scripts/charge_reelle.sh`, `scripts/exporter_donnees.py`, `scripts/analyse_reelle.py`)
- Real metrics (CPU, memory, network) of the WordPress and MySQL test stack, every 15 seconds: 146 rows, 6 columns, with 4 labelled phases (calm, traffic spike, database outage, return to calm).
- The analysis applies Sentinel's robust z-score (and, for information, the Isolation Forest). The traffic spike and the effect of the outage on the website are detected. One false alarm remains: MySQL memory stays high after the load.
