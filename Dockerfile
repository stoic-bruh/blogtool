FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

COPY pyproject.toml ./
RUN uv sync --no-dev --no-install-project

COPY app ./app
COPY workers ./workers
COPY llm ./llm
COPY sources ./sources
COPY planning ./planning
COPY drafting ./drafting
COPY verify ./verify
COPY publish ./publish
COPY whatsapp ./whatsapp
COPY prompts ./prompts
COPY config ./config
COPY bridge ./bridge

EXPOSE 8000

CMD ["uv", "run", "--no-sync", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
