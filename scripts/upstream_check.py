#!/usr/bin/env python3
"""
Check what Music Assistant releases change for this repo, without running them.

For each release, compared with the release before it, it reports:
- which upstream Smart Fades files changed (re-copied as they are, except __init__.py,
  which this repo rewrote and so needs merging by hand),
- the Smart Fades analysis_version (a change needs the worker rebuilt with that release
  before analyses match),
- every Music Assistant function, class and constant this repo's code relies on, by
  name and parameters, flagging any that changed or went missing,
- the Python version of the image, which worker/Dockerfile and ha-app/Dockerfile name.

Usage:
  scripts/upstream_check.py --repo PATH_TO_MA_SERVER_CLONE [--from 2.9.0] [--to 2.11.3]
  scripts/upstream_check.py --repo PATH --base 2.11.1 --to 2.11.3   # one jump, for an upgrade

The clone needs its release tags (git clone --filter=blob:none
https://github.com/music-assistant/server.git). Only reads it.
"""

from __future__ import annotations

import argparse
import ast
import re
import subprocess
import sys
from dataclasses import dataclass, field

SMART_FADES = "music_assistant/providers/smart_fades"
# this repo's own versions of these upstream files: a change upstream needs merging by hand
REWRITTEN = {"__init__.py"}


@dataclass(frozen=True)
class Symbol:
    """Something of Music Assistant's that this repo's code uses."""

    label: str  # what to call it in the report
    where: str  # path prefix it lives under
    name: str  # function, class or constant name
    owner: str | None = None  # class it belongs to (a mixin of it counts too)
    used_by: str = ""


SYMBOLS: tuple[Symbol, ...] = (
    # the base class the plugin's facade subclasses and drives (facade.py)
    *(
        Symbol(f"AudioAnalysisProvider.{m}", "music_assistant/models", m, "AudioAnalysisProvider", "facade")
        for m in (
            "__init__",
            "handle_async_init",
            "start_analysis",
            "process_pcm_chunk",
            "finalize",
            "cancel",
            "abort",
            "running_loudness",
            "report_stream_metadata",
            "unload_idle_models",
            "has_unloadable_models",
            "_start_analysis",
            "_finalize",
            "unload",
            "get_config_entries",
        )
    ),
    Symbol("ACCUMULATING_ANALYSIS_MAX_DURATION_SECONDS", "music_assistant/models",
           "ACCUMULATING_ANALYSIS_MAX_DURATION_SECONDS", used_by="facade"),
    Symbol("AudioAnalysisData", "music_assistant/models", "AudioAnalysisData", used_by="facade"),
    # helpers (backends.py, facade.py)
    Symbol("import_module_in_thread", "music_assistant/helpers", "import_module_in_thread", used_by="backends"),
    Symbol("verify_system_meets_requirements", "music_assistant/helpers",
           "verify_system_meets_requirements", used_by="backends"),
    Symbol("system_meets_requirements", "music_assistant/helpers", "system_meets_requirements", used_by="facade"),
    Symbol("config.get_raw_provider_config_value", "music_assistant/controllers",
           "get_raw_provider_config_value", used_by="facade"),
    Symbol("config.decrypt_string", "music_assistant/controllers", "decrypt_string", used_by="facade"),
    # the upstream provider, which the local backend and the worker run as it is
    *(
        Symbol(f"SmartFadesProvider.{m}", SMART_FADES, m, "SmartFadesProvider", "backends, worker")
        for m in ("__init__", "handle_async_init", "_start_analysis", "process_pcm_chunk", "_finalize", "cancel")
    ),
    # look-ahead (lookahead.py)
    Symbol("player_queues.all", "music_assistant/controllers/player_queues", "all", "PlayerQueuesController", "lookahead"),
    Symbol("player_queues.get_next_item", "music_assistant/controllers/player_queues", "get_next_item",
           "PlayerQueuesController", "lookahead"),
    Symbol("player_queues.get_playback_protocol", "music_assistant/controllers/player_queues",
           "get_playback_protocol", "PlayerQueuesController", "lookahead"),
    Symbol("player_queues.prepare_next_audio_buffer", "music_assistant/controllers/player_queues",
           "prepare_next_audio_buffer", "PlayerQueuesController", "lookahead"),
    Symbol("streams.get_crossfade_mode", "music_assistant/controllers/streams", "get_crossfade_mode",
           "StreamsController", "lookahead"),
    Symbol("audio_analysis.get_audio_analysis_version", "music_assistant/controllers/streams",
           "get_audio_analysis_version", "AudioAnalysisController", "lookahead"),
    Symbol("AudioBuffer.is_valid", "music_assistant/controllers/streams", "is_valid", "AudioBuffer", "lookahead"),
)


@dataclass
class Release:
    """What one release looks like to this repo."""

    tag: str
    date: str
    smart_fades: dict[str, str] = field(default_factory=dict)  # file -> blob id
    analysis_version: int | None = None
    symbols: dict[str, str | None] = field(default_factory=dict)  # label -> signature or None
    controller_attrs: frozenset[str] = frozenset()  # what the provider uses of the analysis controller
    python: str | None = None


def main() -> int:
    """Run the check and print the report."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo", required=True, help="clone of music-assistant/server, with tags")
    parser.add_argument("--from", dest="start", default="2.9.0", help="first release to check")
    parser.add_argument("--to", dest="end", default=None, help="last release to check (default: newest)")
    parser.add_argument("--base", default=None, help="compare only this release with --to")
    args = parser.parse_args()

    tags = _release_tags(args.repo)
    if args.base:
        tags = [args.base, args.end or tags[-1]]
    else:
        start = tags.index(args.start)
        end = tags.index(args.end) + 1 if args.end else len(tags)
        tags = tags[start:end]

    releases = [_load(args.repo, tag) for tag in tags]
    counts = {"nothing": 0, "copy": 0, "merge": 0, "worker": 0, "code": 0}
    print(f"Baseline {releases[0].tag} ({releases[0].date}): analysis_version {releases[0].analysis_version}, "
          f"Python {releases[0].python}")
    missing = [label for label, sig in releases[0].symbols.items() if sig is None]
    if missing:
        print(f"  not in this release at all: {', '.join(missing)}")
    for previous, current in zip(releases, releases[1:]):
        work = _compare(args.repo, previous, current)
        for kind in work:
            counts[kind] += 1
        if not work:
            counts["nothing"] += 1
    print()
    print(f"{len(releases) - 1} release steps checked:")
    print(f"  {counts['nothing']} needed nothing but the version bump")
    print(f"  {counts['copy']} changed upstream Smart Fades files that are re-copied as they are")
    print(f"  {counts['merge']} changed __init__.py, which this repo rewrote (merge by hand)")
    print(f"  {counts['worker']} changed the analysis_version (rebuild the worker with that release)")
    print(f"  {counts['code']} changed something this repo's code calls (check and adapt)")
    return 0


def _compare(repo: str, previous: Release, current: Release) -> set[str]:
    work: set[str] = set()
    lines: list[str] = []
    changed = sorted(
        f for f in set(previous.smart_fades) | set(current.smart_fades)
        if previous.smart_fades.get(f) != current.smart_fades.get(f)
    )
    if changed:
        rewritten = [f for f in changed if f in REWRITTEN]
        copied = [f for f in changed if f not in REWRITTEN]
        if copied:
            work.add("copy")
            lines.append(f"  Smart Fades files to re-copy: {', '.join(copied)}")
        if rewritten:
            work.add("merge")
            lines.append(f"  Smart Fades files to merge by hand: {', '.join(rewritten)}")
    if previous.analysis_version != current.analysis_version:
        work.add("worker")
        lines.append(f"  analysis_version {previous.analysis_version} -> {current.analysis_version}")
    for label, signature in current.symbols.items():
        before = previous.symbols.get(label)
        if before == signature:
            continue
        work.add("code")
        if signature is None:
            lines.append(f"  GONE: {label}")
        elif before is None:
            lines.append(f"  new: {label}{signature}")
        else:
            lines.append(f"  changed: {label}{before} -> {signature}")
    if previous.controller_attrs != current.controller_attrs:
        work.add("code")
        added = sorted(current.controller_attrs - previous.controller_attrs)
        gone = sorted(previous.controller_attrs - current.controller_attrs)
        lines.append(f"  provider uses of the analysis controller (worker stub): +{added} -{gone}")
    if previous.python != current.python:
        work.add("code")
        lines.append(f"  image Python {previous.python} -> {current.python} (Dockerfile SITE paths)")
    summary = ", ".join(sorted(work)) if work else "nothing"
    print(f"{current.tag} ({current.date}): {summary}")
    for line in lines:
        print(line)
    return work


def _load(repo: str, tag: str) -> Release:
    release = Release(tag=tag, date=_git(repo, "log", "-1", "--format=%ad", "--date=short", tag).strip())
    listing = _git(repo, "ls-tree", "-r", tag, "--", SMART_FADES + "/")
    for line in listing.splitlines():
        meta, path = line.split("\t", 1)
        rel = path[len(SMART_FADES) + 1 :]
        if "/__pycache__/" in rel:
            continue
        release.smart_fades[rel] = meta.split()[2]
    if (provider := _show(repo, tag, f"{SMART_FADES}/provider.py")) is not None:
        release.analysis_version = _class_constant(provider, "SmartFadesProvider", "analysis_version")
        release.controller_attrs = frozenset(re.findall(r"audio_analysis\.([A-Za-z_]+)", provider))
    files = _python_files(repo, tag)
    for symbol in SYMBOLS:
        release.symbols[symbol.label] = _signature(repo, tag, files, symbol)
    release.python = _python_version(repo, tag)
    return release


def _signature(repo: str, tag: str, files: list[str], symbol: Symbol) -> str | None:
    """Return the symbol's parameters (or a marker for a class or constant), None if absent."""
    pattern = re.compile(rf"(def|class)\s+{re.escape(symbol.name)}\b|^{re.escape(symbol.name)}\s*[:=]", re.M)
    for path in files:
        if not path.startswith(symbol.where):
            continue
        source = _show(repo, tag, path)
        if source is None or not pattern.search(source):
            continue
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if symbol.owner is None:
                if isinstance(node, ast.ClassDef) and node.name == symbol.name:
                    return " (class)"
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == symbol.name:
                    return _params(node)
                if isinstance(node, (ast.Assign, ast.AnnAssign)) and symbol.name in _targets(node):
                    return " (constant)"
            elif isinstance(node, ast.ClassDef) and (
                node.name == symbol.owner or node.name.endswith("Mixin") or node.name.startswith("_")
            ):
                for item in node.body:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name == symbol.name:
                        return _params(item)
    return None


def _params(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    args = node.args
    names = [a.arg for a in args.posonlyargs + args.args]
    names += [f"*{args.vararg.arg}"] if args.vararg else (["*"] if args.kwonlyargs else [])
    names += [a.arg for a in args.kwonlyargs]
    names += [f"**{args.kwarg.arg}"] if args.kwarg else []
    prefix = "async " if isinstance(node, ast.AsyncFunctionDef) else ""
    return f"({prefix}{', '.join(names)})"


def _targets(node: ast.Assign | ast.AnnAssign) -> list[str]:
    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
    return [t.id for t in targets if isinstance(t, ast.Name)]


def _class_constant(source: str, class_name: str, attr: str) -> int | None:
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            for item in node.body:
                value = None
                if isinstance(item, ast.Assign) and attr in _targets(item):
                    value = item.value
                elif isinstance(item, ast.AnnAssign) and attr in _targets(item):
                    value = item.value
                if isinstance(value, ast.Constant) and isinstance(value.value, int):
                    return value.value
    return None


def _python_version(repo: str, tag: str) -> str | None:
    for path, pattern in (("Dockerfile", r"python:?(3\.\d+)"), ("Dockerfile.base", r"python:?(3\.\d+)"),
                          ("pyproject.toml", r'requires-python\s*=\s*"[>=~]*\s*(3\.\d+)')):
        if (text := _show(repo, tag, path)) and (match := re.search(pattern, text)):
            return match.group(1)
    return None


def _release_tags(repo: str) -> list[str]:
    tags = _git(repo, "tag", "--sort=creatordate").split()
    return [t for t in tags if re.fullmatch(r"\d+\.\d+\.\d+", t)]


def _python_files(repo: str, tag: str) -> list[str]:
    return [p for p in _git(repo, "ls-tree", "-r", "--name-only", tag, "--", "music_assistant").split()
            if p.endswith(".py")]


_CACHE: dict[tuple[str, str], str | None] = {}


def _show(repo: str, tag: str, path: str) -> str | None:
    key = (tag, path)
    if key not in _CACHE:
        result = subprocess.run(["git", "-C", repo, "show", f"{tag}:{path}"], capture_output=True, text=True)
        _CACHE[key] = result.stdout if result.returncode == 0 else None
    return _CACHE[key]


def _git(repo: str, *args: str) -> str:
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, check=True).stdout


if __name__ == "__main__":
    sys.exit(main())
