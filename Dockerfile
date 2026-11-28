FROM python:3.12-slim

ARG INSTALL_DBT=true
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH"

RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
COPY src ./src
RUN if [ "$INSTALL_DBT" = "true" ]; then uv sync --locked --no-dev --extra dbt; else uv sync --locked --no-dev; fi
COPY config ./config

# non-root user; agents can only write to /app/workspace
RUN useradd -m -u 1000 agent && mkdir -p /app/workspace && chown -R agent /app/workspace
USER agent
EXPOSE 8000
CMD ["de-team", "web", "--host", "0.0.0.0", "--port", "8000"]
