FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --no-dev --no-install-project --frozen
COPY src ./src
RUN uv sync --no-dev --no-editable --frozen
RUN useradd --uid 10001 app
USER app
ENV PATH="/app/.venv/bin:$PATH" MCP_HOME=/tmp/ghidha-mcp
EXPOSE 8000
CMD ["ghidha-mcp", "serve", "--http"]
