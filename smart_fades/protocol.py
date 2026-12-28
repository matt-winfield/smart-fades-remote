"""
Wire protocol shared by the Smart Fades plugin and its remote analysis worker.

This module must stay light: it is imported on hosts that never load torch.
"""

from __future__ import annotations

import ast
import functools
from pathlib import Path
from typing import Final

# Bump the major version for any change an older peer cannot handle; bump the minor
# version for additions an older peer can safely ignore.
PROTOCOL_VERSION: Final = "1.0"

INFO_PATH: Final = "/v1/info"
ANALYZE_PATH: Final = "/v1/analyze"

HEADER_PROTOCOL: Final = "X-SFR-Protocol"
HEADER_ANALYSIS_VERSION: Final = "X-SFR-Analysis-Version"
HEADER_SAMPLE_RATE: Final = "X-SFR-Sample-Rate"
HEADER_ITEM: Final = "X-SFR-Item"

AUDIO_CONTENT_TYPE: Final = "audio/flac"


def protocol_major(version: str) -> int | None:
    """
    Return the major part of a protocol version, or None when it is malformed.

    :param version: A "major.minor" protocol version.
    """
    head = str(version).split(".", 1)[0]
    return int(head) if head.isdigit() else None


def protocol_compatible(theirs: str) -> bool:
    """
    Return whether a peer speaking protocol ``theirs`` can talk to this one.

    :param theirs: The peer's "major.minor" protocol version.
    """
    ours = protocol_major(PROTOCOL_VERSION)
    return ours is not None and protocol_major(theirs) == ours


@functools.cache
def upstream_analysis_version() -> int:
    """
    Return the analysis_version the bundled Smart Fades analysis code produces.

    Read from provider.py's source rather than imported, so the plugin learns it without
    importing torch, and so an upstream bump is picked up without editing this repo.
    """
    source = (Path(__file__).parent / "provider.py").read_text(encoding="utf-8")
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ClassDef) and node.name == "SmartFadesProvider":
            for statement in node.body:
                if (
                    isinstance(statement, ast.Assign)
                    and any(
                        isinstance(target, ast.Name) and target.id == "analysis_version"
                        for target in statement.targets
                    )
                    and isinstance(statement.value, ast.Constant)
                    and isinstance(statement.value.value, int)
                ):
                    return statement.value.value
    msg = "Could not find SmartFadesProvider.analysis_version in provider.py"
    raise RuntimeError(msg)
