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
| Grafana | http://localhost:3000 |
| Loki | http://localhost:3100/ready |

Stop everything with `docker compose down`.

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
| TBD | Data, observability and ML (Sentinel, Oracle) |
| TBD | LLM agents (Investigator, Planner, ops-mcp, verifier) |
| Mohammed Amine BELLAR | Repo, CI, contracts, guardrail, actuator, API and UI |

## Contributions

### Mohammed Amine BELLAR (Repo, quality and security)

**Development environment**
- Set up Ubuntu on WSL2 with Docker Engine and Docker Compose, `uv`, Python 3.12 and Git.
- Configured WSL resources (`.wslconfig`) to run the observability stack and the test environment.
- Set up GitHub CLI authentication for the team workflow.

**Repository and quality**
- Created the project structure under `src/opssentinel/` (one package per agent/component), plus `config/`, `deploy/`, `tests/` and `docs/`.
- Added dependency management with `uv` (pinned versions via `pyproject.toml` and `uv.lock`).
- Added `.gitignore` and `.env.example` so that no secret is ever committed.
- Set up the CI pipeline with GitHub Actions (`ruff` lint and `pytest` on every push and pull request).
- Added a smoke test and fixed the lint issues reported by Ruff.
- Wrote the README with setup instructions, project structure and team workflow (branches, pull requests, commit conventions).

**Data contracts** (`src/opssentinel/contracts/`)
- Defined the Pydantic contracts exchanged between agents: `Incident`, `RiskAlert`, `Evidence`, `Diagnosis`, `VerificationResult`, `ActionProposal`, `ActionResult`.
- Contracts are immutable, reject unknown fields and require evidence for every claim and every proposed action.
- Added automated tests (`tests/test_contracts.py`), including a JSON round-trip test.

**Guardrail and allowed actions** (`src/opssentinel/guardrail/`, `config/allowed_actions.yaml`)
- Defined the list of allowed actions in a YAML configuration file, with allowed targets, typed and bounded parameters, a rate limit per hour and a command template.
- Implemented the guardrail that rejects any action not in the list, any unsafe target or parameter (shell injection), any out-of-range value and any request above the hourly limit.
- Implemented the dry-run: the exact command that would be executed is produced as an argument list, never as a shell string.
- Added automated tests (`tests/test_guardrail.py`).

**Next**
- Actuator (the only component allowed to execute approved actions) and recovery check.
- FastAPI backend with approve/reject endpoints and the web interface.
- Incident report generation (BF-11).
- Evaluation of the human-validation and execution loop.