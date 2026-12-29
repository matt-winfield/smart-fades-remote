ARG BUILD_FROM=ghcr.io/music-assistant/server:2.11.3
FROM ${BUILD_FROM}

# Swap in the pull request branch's Smart Fades folder, as server/Dockerfile does for the
# worker (scripts/deploy-ha-app.sh copies it here).
ENV SITE=/app/venv/lib/python3.14/site-packages
RUN rm -rf ${SITE}/music_assistant/providers/smart_fades
COPY smart_fades ${SITE}/music_assistant/providers/smart_fades
COPY smart_fades.en.json /tmp/smart_fades.en.json
# replace the image's Smart Fades texts with the branch's
RUN /app/venv/bin/python -c "import json; p='${SITE}/music_assistant/translations/en.json'; d={k: v for k, v in json.load(open(p)).items() if not k.startswith('provider.smart_fades.')}; d.update(json.load(open('/tmp/smart_fades.en.json'))); json.dump(dict(sorted(d.items())), open(p, 'w'), indent=2, ensure_ascii=False)" \
    && rm /tmp/smart_fades.en.json
COPY sfr-entrypoint.sh /usr/local/bin/sfr-entrypoint.sh
RUN chmod +x /usr/local/bin/sfr-entrypoint.sh

ENTRYPOINT ["/usr/bin/tini", "-s", "--", "/usr/local/bin/sfr-entrypoint.sh", "--data-dir", "/data", "--cache-dir", "/data/.cache"]
