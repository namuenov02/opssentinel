# ---- build stage: install locked dependencies ----
FROM python:3.12-slim AS builder
COPY --from=ghcr.io/astral-sh/uv:0.13.13 /uv /usr/local/bin/uv
ENV UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

# ---- runtime stage ----
# One image for the API and the actuator; each Compose service picks its command.
FROM python:3.12-slim
# Docker CLI only (static binary): the actuator calls `docker restart ...`.
# It is useless without the Docker socket, which only the actuator service receives (docker-compose.real.yml).
COPY --from=docker:27-cli /usr/local/bin/docker /usr/local/bin/docker

RUN useradd --create-home --uid 10001 app \
 && mkdir /data \
 && chown app:app /data
WORKDIR /app
COPY --from=builder /app/.venv /app/.venv
COPY src ./src
COPY config ./config

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONPATH=/app/src \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    OPSSENTINEL_DB=/data/opssentinel.db

USER app
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=3s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health')"

# One worker only: the guardrail's hourly counters and the login limiter live in memory.
CMD ["uvicorn", "opssentinel.api.app:app", "--host", "0.0.0.0", "--port", "8000"]