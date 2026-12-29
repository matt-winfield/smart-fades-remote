"""Constants shared by the Smart Fades provider, its remote analysis client and worker."""

from __future__ import annotations

from typing import Final

# Version of the analysis the provider produces (see AudioAnalysisProvider.analysis_version).
# Kept here, not in provider.py, so the remote client can read it without importing torch.
# v3: FireRed AED vocal activity
ANALYSIS_VERSION: Final = 3

# Settings: where the analysis runs, and whether it can right now.
CONF_ANALYZE_ON: Final = "analyze_on"
CONF_WORKER_URL: Final = "worker_url"
CONF_WORKER_TOKEN: Final = "worker_token"  # noqa: S105 - config key
ANALYZE_ON_LOCAL: Final = "local"
ANALYZE_ON_REMOTE: Final = "remote"
CONF_ANALYSIS_STATUS: Final = "analysis_status"
# Whether a remote worker gets the next queued track early (see lookahead.py).
CONF_LOOK_AHEAD: Final = "look_ahead"

# HTTP API of the remote analysis worker (see worker.py). The /v1 prefix is the protocol
# version: change it for any change an older client or worker cannot handle.
# The worker API version, reported in /v1/info (the path carries its major version).
WORKER_PROTOCOL: Final = "1.0"
WORKER_INFO_PATH: Final = "/v1/info"
WORKER_ANALYZE_PATH: Final = "/v1/analyze"
HEADER_ANALYSIS_VERSION: Final = "X-Smart-Fades-Analysis-Version"
HEADER_SAMPLE_RATE: Final = "X-Smart-Fades-Sample-Rate"
