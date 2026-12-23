# Archiver and viewer for servers.
# Configure via WAB_MODE (viewer | archiver | archive), WAB_CONFIG, WAB_PORT, WAB_ARCHIVE_DIR,
# PUID, PGID, or pass an explicit command (e.g. wab-archiver ..., wab-viewer ...).
FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1

# adb: Android Debug Bridge for Wi-Fi / USB ADB workflows (wab-archiver --from-adb, wab-sweeper)
RUN apt-get update \
    && apt-get install -y --no-install-recommends adb \
    && rm -rf /var/lib/apt/lists/*

# tzdata: IANA timezones for --timezone (slim images ship none)
COPY . /src
RUN pip install --no-cache-dir /src tzdata \
    && rm -rf /src \
    && useradd --uid 1000 --create-home wab

COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN sed -i 's/\r$//' /usr/local/bin/docker-entrypoint.sh \
    && chmod +x /usr/local/bin/docker-entrypoint.sh

# Starts as root so docker-entrypoint.sh can drop privileges to PUID:PGID (default 1000:1000) via setpriv.
WORKDIR /home/wab
EXPOSE 5000
ENTRYPOINT ["docker-entrypoint.sh"]
