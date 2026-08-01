FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONPATH=/app/backend

WORKDIR /app

# Dependencies first so source edits do not invalidate the layer.
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY backend/ ./backend/
COPY web/ ./web/
COPY pyproject.toml README.md LICENSE ./

# The database lives on a volume; the app itself is read-only.
RUN mkdir -p /app/data && useradd --create-home --uid 10001 aether \
    && chown -R aether:aether /app/data
USER aether

ENV AETHER_DB_PATH=/app/data/aether.db \
    AETHER_WEB_ROOT=/app/web \
    AETHER_TWIN_MODEL=/app/web/data/twin_model.json \
    AETHER_API_HOST=0.0.0.0

EXPOSE 8000
VOLUME ["/app/data"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4).status==200 else 1)"

CMD ["python", "-m", "aether.cli", "serve", "--host", "0.0.0.0"]
