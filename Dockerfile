# syntax=docker/dockerfile:1.7
# Job Radar container image: FastAPI app + Tectonic (LaTeX -> PDF). Runs as a non-root user.
#   docker build -t job-radar .
#   docker compose up            (app + Postgres; see docker-compose.yml)

ARG PYTHON_VERSION=3.12

# ---------- build: install Python dependencies into a virtualenv ----------
FROM python:${PYTHON_VERSION}-slim AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN python -m venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH
COPY requirements.txt .
RUN pip install -r requirements.txt uvicorn==0.57.0

# ---------- tectonic: pinned official release, checksum-verified ----------
FROM debian:bookworm-slim AS tectonic
ARG TARGETARCH
ARG TECTONIC=0.17.0
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates && rm -rf /var/lib/apt/lists/*
RUN set -eu; \
    case "${TARGETARCH:-amd64}" in \
      amd64) T=x86_64-unknown-linux-musl;  SHA=8533d07f9ccbd7a65824b9e0459041bca34af1eb33daba48f59215593753a3b7 ;; \
      arm64) T=aarch64-unknown-linux-musl; SHA=b10954a95404f3ab2328d2fa59a5ebab8e657f893fab096f98be8db7c0c979b8 ;; \
      *) echo "unsupported arch ${TARGETARCH}"; exit 1 ;; \
    esac; \
    curl -fsSL "https://github.com/tectonic-typesetting/tectonic/releases/download/tectonic%40${TECTONIC}/tectonic-${TECTONIC}-${T}.tar.gz" -o /t.tgz; \
    echo "${SHA}  /t.tgz" | sha256sum -c -; \
    tar -xzf /t.tgz -C /usr/local/bin tectonic

# ---------- runtime ----------
FROM python:${PYTHON_VERSION}-slim
LABEL org.opencontainers.image.title="job-radar" \
      org.opencontainers.image.description="Job search radar and resume tailoring (FastAPI)"
ENV PATH=/opt/venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    XDG_CACHE_HOME=/home/app/.cache
RUN apt-get update && apt-get install -y --no-install-recommends fontconfig ca-certificates && rm -rf /var/lib/apt/lists/* \
 && useradd --create-home --uid 10001 app
COPY --from=build /opt/venv /opt/venv
COPY --from=tectonic /usr/local/bin/tectonic /usr/local/bin/tectonic
WORKDIR /app
COPY --chown=app:app app ./app
COPY --chown=app:app web ./web
USER app
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4).status == 200 else 1)"
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]
