# Docker Hub's official images via AWS ECR Public: some registry mirrors do not carry them.
FROM public.ecr.aws/docker/library/python:3.12-slim

# Node for stdio MCP servers (npx) and commands the agent runs in its workspace.
COPY --from=public.ecr.aws/docker/library/node:22-slim /usr/local/bin/node /usr/local/bin/node
COPY --from=public.ecr.aws/docker/library/node:22-slim /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
 && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx

COPY --from=ghcr.io/astral-sh/uv:0.13.12 /uv /usr/local/bin/uv

ENV UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/app/.venv PATH="/app/.venv/bin:$PATH"

WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
RUN uv sync --frozen --no-dev

# sessions.db is a path relative to the working directory, so /data holds it and LG_ROOT.
RUN useradd --create-home --uid 10001 app && mkdir /data && chown app /data
USER app
WORKDIR /data
ENV LG_ROOT=/data/agent-data
VOLUME /data

EXPOSE 8000
CMD ["lgagent", "serve", "--host", "0.0.0.0", "--port", "8000"]
