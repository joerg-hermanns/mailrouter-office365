FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app \
    TZ=Europe/Berlin \
    MAILROUTER_WEB_PORT=8080

RUN apt-get update && apt-get install -y --no-install-recommends tzdata && rm -rf /var/lib/apt/lists/* \
 && useradd --uid 1000 --create-home --shell /usr/sbin/nologin mailrouter

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY mailrouter ./mailrouter
# build date, shown at start and in the footer (the layer is rebuilt whenever the code changes)
RUN date -u +%Y-%m-%dT%H:%M:%SZ > /app/mailrouter/BUILD_DATE
COPY tools ./tools
COPY config.example.yaml rules.xlsx ./defaults/
COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN chmod +x /usr/local/bin/docker-entrypoint.sh

# config.yaml, rules.json, settings.json, state DB and log live in the volume /data
VOLUME ["/data"]
WORKDIR /data
EXPOSE 8080

HEALTHCHECK --interval=60s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/healthz' % os.environ.get('MAILROUTER_WEB_PORT','8080'), timeout=4)" || exit 1

ENTRYPOINT ["docker-entrypoint.sh"]
CMD ["python", "-m", "mailrouter", "-c", "/data/config.yaml", "serve"]
