# The official Music Assistant server image with the Smart Fades folder of the upstream
# pull request branch in place of its own (scripts/fetch-code.sh puts it in .build/).
# The Cloudflare worker image is built FROM this, with the branch's own
# Dockerfile.smart-fades-worker; ha-app/Dockerfile does the same swap for the Pi.
ARG SERVER_IMAGE
FROM ${SERVER_IMAGE}
ENV SITE=/app/venv/lib/python3.14/site-packages
RUN rm -rf ${SITE}/music_assistant/providers/smart_fades
COPY smart_fades ${SITE}/music_assistant/providers/smart_fades
COPY smart_fades.en.json /tmp/smart_fades.en.json
# replace the image's Smart Fades texts with the branch's
RUN /app/venv/bin/python -c "import json; p='${SITE}/music_assistant/translations/en.json'; d={k: v for k, v in json.load(open(p)).items() if not k.startswith('provider.smart_fades.')}; d.update(json.load(open('/tmp/smart_fades.en.json'))); json.dump(dict(sorted(d.items())), open(p, 'w'), indent=2, ensure_ascii=False)" \
    && rm /tmp/smart_fades.en.json
