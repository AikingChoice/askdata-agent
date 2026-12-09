FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PORT=8000

WORKDIR /app

COPY pyproject.toml ./
COPY app ./app
COPY data ./data
COPY scripts ./scripts

RUN pip install --no-cache-dir . \
    && addgroup --system --gid 10001 askdata \
    && adduser --system --uid 10001 --ingroup askdata --home /app askdata \
    && chmod +x scripts/entrypoint.sh \
    && mkdir -p data/backups \
    && chown -R askdata:askdata /app

USER 10001

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=3)"

ENTRYPOINT ["sh", "scripts/entrypoint.sh"]
