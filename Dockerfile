# syntax=docker/dockerfile:1.7
ARG PYTHON_IMAGE=python:3.12-slim
ARG EMBEDDING_MODEL=BAAI/bge-small-en-v1.5

# ---------- deps: resolve and install dependencies with uv (target platform) ----------
FROM ${PYTHON_IMAGE} AS deps
COPY --from=ghcr.io/astral-sh/uv:0.12.10 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv
WORKDIR /src
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-project

# ---------- model: download embedding weights once, natively on the build host ----------
# Model files are architecture-independent, so this stage runs on $BUILDPLATFORM even when
# cross-building arm64 under QEMU — much faster multi-arch builds.
FROM --platform=$BUILDPLATFORM ${PYTHON_IMAGE} AS model
ARG EMBEDDING_MODEL
COPY --from=ghcr.io/astral-sh/uv:0.12.10 /uv /usr/local/bin/uv
RUN --mount=type=cache,target=/root/.cache/uv \
    uv venv /tmp/v && VIRTUAL_ENV=/tmp/v uv pip install fastembed==0.10.0
RUN /tmp/v/bin/python -c "from fastembed import TextEmbedding; TextEmbedding('${EMBEDDING_MODEL}', cache_dir='/opt/models')" \
 && chmod -R a+rX /opt/models

# ---------- runtime: slim, non-root, no build tooling ----------
FROM ${PYTHON_IMAGE} AS runtime
ARG GIT_SHA=dev
ARG EMBEDDING_MODEL
LABEL org.opencontainers.image.source="https://github.com/samiselim/docchat-production" \
      org.opencontainers.image.description="docchat: RAG document chat" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.revision="${GIT_SHA}"
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    GIT_SHA=${GIT_SHA} \
    EMBEDDING_MODEL=${EMBEDDING_MODEL} \
    EMBEDDING_CACHE_DIR=/opt/models \
    HF_HUB_OFFLINE=1
# Pull in Debian security fixes newer than the base image (Trivy gate fails on fixable HIGH/CRITICAL).
RUN apt-get update \
 && apt-get upgrade -y --no-install-recommends \
 && rm -rf /var/lib/apt/lists/*
RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid app --home-dir /app --shell /usr/sbin/nologin app
WORKDIR /app
COPY --from=deps /opt/venv /opt/venv
COPY --from=model /opt/models /opt/models
COPY --chown=app:app alembic.ini ./
COPY --chown=app:app migrations ./migrations
COPY --chown=app:app app ./app
USER 10001:10001
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=3s --start-period=30s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2).status == 200 else 1)"
# Single worker: the embedding model is loaded once per process (~150 MB) and the in-process rate
# limiter assumes one process. Scale with more replicas, not workers.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", \
     "--proxy-headers", "--forwarded-allow-ips=*", "--no-access-log", \
     "--timeout-graceful-shutdown", "20"]
