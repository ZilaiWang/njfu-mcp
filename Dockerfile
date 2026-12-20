FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=CST-8 \
    NJFU_CONFIG_DIR=/data/njfu \
    NJFU_MCP_HOST=0.0.0.0 \
    NJFU_MCP_PORT=8765

WORKDIR /app

COPY pyproject.toml LICENSE README.md ./
COPY njfu_mcp ./njfu_mcp

RUN pip install --no-cache-dir . \
    && useradd --create-home --shell /usr/sbin/nologin njfu \
    && mkdir -p /data/njfu \
    && chown -R njfu:njfu /data/njfu \
    && chmod 0700 /data/njfu

USER njfu

VOLUME ["/data/njfu"]
EXPOSE 8765

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
    CMD python -c "import os, urllib.request; port = os.environ.get('NJFU_MCP_PORT', '8765'); urllib.request.urlopen(f'http://127.0.0.1:{port}/healthz', timeout=3)" || exit 1

ENTRYPOINT ["njfu-mcp"]
CMD ["--http"]
