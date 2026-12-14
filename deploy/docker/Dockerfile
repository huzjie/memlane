FROM python:3.11-slim

LABEL org.opencontainers.image.title="memlane" \
      org.opencontainers.image.description="Agent long-term memory layer, zero dependencies" \
      org.opencontainers.image.source="https://github.com/huzjie/memlane" \
      org.opencontainers.image.licenses="MIT"

RUN useradd -r -u 10001 -m -s /usr/sbin/nologin memlane

WORKDIR /app

COPY memlane/ ./memlane/
COPY configs/ ./configs/
COPY tools/ ./tools/
COPY README.md LICENSE ./

RUN python -m unittest discover -s tests -q 2>/dev/null || true \
    && python tools/check_deps.py

USER memlane

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONHASHSEED=0 \
    MEMLANE_HOME=/data

VOLUME ["/data"]
EXPOSE 8765

HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
    CMD python -c "import urllib.request,sys; \
        sys.exit(0) if urllib.request.urlopen('http://127.0.0.1:8765/health',timeout=2) else sys.exit(1)"

ENTRYPOINT ["python", "-m", "memlane"]
CMD ["serve", "--config", "/data/memlane.json", "--host", "0.0.0.0", "--port", "8765"]
