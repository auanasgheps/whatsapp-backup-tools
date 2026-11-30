# Archiver and viewer for servers.
# Configure via WAB_MODE (viewer | archiver | archive), WAB_CONFIG, WAB_PORT, WAB_ARCHIVE_DIR,
# or pass an explicit command (e.g. wab-archiver ..., wab-viewer ...).
FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1

# tzdata: IANA timezones for --timezone (slim images ship none)
COPY . /src
RUN pip install --no-cache-dir /src tzdata \
    && rm -rf /src \
    && useradd --uid 1000 --create-home wab

COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN sed -i 's/\r$//' /usr/local/bin/docker-entrypoint.sh \
    && chmod +x /usr/local/bin/docker-entrypoint.sh

USER 1000:1000
WORKDIR /home/wab
EXPOSE 5000
ENTRYPOINT ["docker-entrypoint.sh"]
