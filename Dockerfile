FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv
ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_LINK_MODE=copy \
    PYTHONUNBUFFERED=1 \
    PATH=/opt/venv/bin:$PATH
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --extra local --no-install-project
COPY src ./src
RUN uv sync --frozen --extra local
COPY . .
CMD ["sh", "-c", "uvicorn frontdesk.asgi:app --host 0.0.0.0 --port ${PORT:-8000}"]
