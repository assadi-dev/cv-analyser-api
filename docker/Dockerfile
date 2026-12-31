# The API, as deployed with Dokploy. See "Deploying" in the README.
FROM python:3.12-slim

# Reads scanned CVs.
RUN apt-get update \
    && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-fra \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /usr/local/bin/uv

WORKDIR /app
ENV ENVIRONMENT=production \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_PYTHON_DOWNLOADS=never

# The dependencies alone first: this layer is reused until the lock file changes.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project --compile-bytecode
ENV PATH="/app/.venv/bin:$PATH"

COPY alembic.ini ./
COPY app ./app
COPY migrations ./migrations
COPY scripts ./scripts

# The CVs, without S3_BUCKET: mount a volume here, or they are lost at each deployment.
RUN useradd --system --uid 10001 app \
    && mkdir -p uploads logs \
    && chown app:app uploads logs
USER app

EXPOSE 8000

# One process: the limits on sign-in attempts are kept in memory.
# FORWARDED_ALLOW_IPS names the proxy whose X-Forwarded-For is believed.
CMD ["sh", "-c", "alembic upgrade head && exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers"]
