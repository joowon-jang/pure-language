"""Settings shared by all adapters. A user file overrides the defaults; nothing is
required. Unknown keys are ignored."""

import json
import os

from .core import normalize_language

DEFAULTS = {
    "default_language": "en",   # ISO 639-1 code (en, ko, ja, zh, ...) used when a message is too short to detect and no earlier turn exists
    "rewrite": True,            # Hermes: rewrite unfixable lines with the user's model
    "hold_stream": False,       # Hermes: hide streaming, show only the cleaned answer
    "timeout": 15,              # Hermes: seconds for the rewrite call (host stops hooks at 30)
    "max_lines": 20,            # Hermes: most lines per rewrite call
    "stop_action": "rewrite",   # Claude Code / Codex: "rewrite" asks the model to restate leaked
                                #   sentences, "off" only injects the guard
    "stop_min_hits": 1,         # Claude Code / Codex / OpenClaw: distinct leaked words before asking
                                #   for a correction (an extra turn); a wrong-language reply always does
    "local_fix": "fallback",    # "fallback": the model rewrites every leaking line, word tables and
                                #   Hanja readings only when it cannot; "first": rules first (cheaper)
    "rewrite_model": "",        # Claude Code: model that rewrites leaked lines before they are shown,
                                #   through the user's own `claude` (alias or full name); empty = haiku
    "tool_reminder": True,      # Hermes: add the one-line rule after each tool result, where progress
                                #   notes start drifting into the tool output's language
    "mark": False,              # put ⚠ after a leak neither the model nor the rules could fix
                                #   (default: leave it as written)
    "log": False,               # write hit snippets (not whole answers) to a local log file
    "artifact_check": "off",    # "off" | "log" | "warn": check edited files for mixed scripts
}


def _int(val, default):
    if isinstance(val, bool):
        return default
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


def load(paths, inline=None):
    """Merge the JSON files in ``paths``, inline settings, and ``PURE_LANGUAGE_CONFIG`` over DEFAULTS."""
    cfg = dict(DEFAULTS)

    def merge_file(path):
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return
        if isinstance(data, dict):
            cfg.update({k: v for k, v in data.items() if k in DEFAULTS})

    for path in list(paths):
        merge_file(path)
    if isinstance(inline, dict):
        cfg.update({k: v for k, v in inline.items() if k in DEFAULTS and v is not None})
    env = os.environ.get("PURE_LANGUAGE_CONFIG")
    if env:
        merge_file(env)

    cfg["timeout"] = max(5, min(20, _int(cfg["timeout"], DEFAULTS["timeout"])))
    cfg["max_lines"] = max(1, _int(cfg["max_lines"], DEFAULTS["max_lines"]))
    cfg["stop_min_hits"] = max(1, _int(cfg["stop_min_hits"], DEFAULTS["stop_min_hits"]))
    if cfg["stop_action"] not in ("rewrite", "off"):
        cfg["stop_action"] = "rewrite"
    if cfg["local_fix"] not in ("fallback", "first"):
        cfg["local_fix"] = "fallback"
    if cfg["artifact_check"] not in ("off", "log", "warn"):
        cfg["artifact_check"] = "off"
    cfg["rewrite_model"] = cfg["rewrite_model"].strip() if isinstance(cfg["rewrite_model"], str) else ""
    cfg["default_language"] = normalize_language(cfg["default_language"])
    for k in ("rewrite", "hold_stream", "tool_reminder", "mark", "log"):
        if not isinstance(cfg[k], bool):
            cfg[k] = DEFAULTS[k]
    return cfg
