# Smart Fades analysis worker. Build from the repo root:
#   docker build -f worker/Dockerfile -t smart-fades-worker .
# The base is the official Music Assistant image of the version the plugin targets, so the
# worker analyzes with exactly the code (and models) a local install would run.
# The worker needs rebuilding only when a release changes the Smart Fades analysis files or
# analysis_version (see scripts/upstream_check.py); it stays compatible with later Music
# Assistant versions otherwise, so this can lag behind the version the Pi app runs.
ARG MA_VERSION=2.11.1
FROM ghcr.io/music-assistant/server:${MA_VERSION}

ENV SITE=/app/venv/lib/python3.14/site-packages \
    TORCH_HOME=/opt/torch-cache \
    PORT=8080

# our Smart Fades folder (upstream provider.py unchanged, plus the remote backend files)
RUN rm -rf ${SITE}/music_assistant/providers/smart_fades
COPY smart_fades ${SITE}/music_assistant/providers/smart_fades
COPY worker/server.py /worker/server.py

# fetch the Beat This! checkpoint now, so a cold start never downloads it
RUN /app/venv/bin/python -c "from beat_this.inference import Spect2Frames; Spect2Frames(checkpoint_path='small0', device='cpu')" \
    && /app/venv/bin/python -c "import music_assistant.providers.smart_fades.protocol as p; print('analysis_version', p.upstream_analysis_version())"

EXPOSE 8080
WORKDIR /worker
ENTRYPOINT ["/usr/bin/tini", "-s", "--", "/app/venv/bin/python", "/worker/server.py"]
