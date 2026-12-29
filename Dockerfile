FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    RESCUEMIND_MEMORY_DB=/data/memory.sqlite3

WORKDIR /app

COPY pyproject.toml README.md LICENSE ./
COPY rescuemind ./rescuemind

RUN pip install --no-cache-dir .
RUN useradd --create-home --uid 10001 rescuemind \
    && mkdir -p /data \
    && chown -R rescuemind:rescuemind /data /app

USER rescuemind

VOLUME ["/data"]
EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=4s --start-period=5s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/api/health', timeout=2)"]

# Binding inside a container is an explicit opt-in; publish it to loopback only
# (see compose.yaml). The dashboard itself has no authentication layer.
CMD ["rescuemind", "serve", "--host", "0.0.0.0", "--port", "8080"]
