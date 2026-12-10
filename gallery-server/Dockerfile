# Pinned to an exact version. To pick up a newer Python or Debian security fix, change this tag
# (see https://hub.docker.com/_/python) and rebuild with: docker compose build --pull
FROM python:3.12.16-slim-trixie

LABEL org.opencontainers.image.title="Fotothiki gallery server" \
      org.opencontainers.image.description="Small server that hosts shared photo galleries for the Fotothiki desktop app." \
      org.opencontainers.image.licenses="GPL-3.0-or-later"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DATA_DIR=/data \
    PORT=8080

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && groupadd --gid 10001 gallery \
    && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin gallery

COPY gallery_server ./gallery_server
COPY entrypoint.sh /entrypoint.sh
RUN chmod 755 /entrypoint.sh

# No VOLUME line on purpose: the app's data folder is bind-mounted at /data.
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import os,urllib.request as u; u.urlopen('http://127.0.0.1:%s/healthz' % os.environ.get('PORT','8080'), timeout=4)"]

ENTRYPOINT ["/entrypoint.sh"]
