ARG BUILD_FROM=ghcr.io/music-assistant/server:2.11.1
FROM ${BUILD_FROM}

ENV SITE=/app/venv/lib/python3.14/site-packages
RUN rm -rf ${SITE}/music_assistant/providers/smart_fades
COPY smart_fades ${SITE}/music_assistant/providers/smart_fades
COPY sfr-entrypoint.sh /usr/local/bin/sfr-entrypoint.sh
RUN chmod +x /usr/local/bin/sfr-entrypoint.sh

ENTRYPOINT ["/usr/bin/tini", "-s", "--", "/usr/local/bin/sfr-entrypoint.sh", "--data-dir", "/data", "--cache-dir", "/data/.cache"]
