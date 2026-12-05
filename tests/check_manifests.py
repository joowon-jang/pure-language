#!/usr/bin/env python3
"""Check the plugin manifests: every JSON file parses, plugin.yaml parses (needs PyYAML;
without it only its version and language choices are read), all manifests carry the
same version, and the default_language choices are exactly the engine's language codes.

    python tests/check_manifests.py
"""
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from engine import core as E  # noqa: E402

JSON_FILES = [
    "package.json", "openclaw.plugin.json", ".claude-plugin/plugin.json",
    ".claude-plugin/marketplace.json", ".codex-plugin/plugin.json",
    ".agents/plugins/marketplace.json", "hooks/hooks.json", "hooks/codex-hooks.json",
    "engine/data/tables.json",
]
VERSIONED = ["package.json", "openclaw.plugin.json", ".claude-plugin/plugin.json", ".codex-plugin/plugin.json"]


def main():
    errors = []
    data = {}
    for rel in JSON_FILES:
        path = os.path.join(ROOT, rel)
        if not os.path.exists(path):
            continue
        try:
            with open(path, encoding="utf-8") as fh:
                data[rel] = json.load(fh)
        except ValueError as exc:
            errors.append("%s: %s" % (rel, exc))

    with open(os.path.join(ROOT, "plugin.yaml"), encoding="utf-8") as fh:
        yaml_text = fh.read()
    try:
        import yaml
    except ImportError:
        yaml = None
        print("PyYAML is not installed: plugin.yaml is read but not fully parsed")
    if yaml:
        try:
            manifest = yaml.safe_load(yaml_text)
            yaml_version = str(manifest["version"])
            yaml_codes = manifest["config_schema"]["default_language"]["choices"]
        except Exception as exc:  # any parse or shape error is a broken manifest
            errors.append("plugin.yaml: %s" % exc)
            yaml_version, yaml_codes = None, None
    else:
        m = re.search(r'^version:\s*"?([^"\s]+)"?\s*$', yaml_text, re.M)
        yaml_version = m.group(1) if m else None
        m = re.search(r"default_language:\s*\n(?:\s+\w+:.*\n)*?\s+choices:\s*\[([^\]]*)\]", yaml_text)
        yaml_codes = re.findall(r'"([^"]+)"', m.group(1)) if m else None

    versions = {rel: data[rel].get("version") for rel in VERSIONED if rel in data}
    versions["plugin.yaml"] = yaml_version
    if len(set(versions.values())) != 1:
        errors.append("versions differ: %s" % ", ".join("%s=%s" % kv for kv in sorted(versions.items())))

    codes = sorted(E.LANG_NAMES)
    if yaml_codes is None:
        errors.append("plugin.yaml: default_language choices not found")
    elif sorted(yaml_codes) != codes:
        errors.append("plugin.yaml: default_language choices differ from the engine's languages: %s"
                      % sorted(set(yaml_codes) ^ set(codes)))
    oc = data.get("openclaw.plugin.json", {})
    enum = (oc.get("configSchema", {}).get("properties", {}).get("default_language", {}).get("enum"))
    if enum is None:
        errors.append("openclaw.plugin.json: default_language enum not found")
    elif sorted(enum) != codes:
        errors.append("openclaw.plugin.json: default_language enum differs from the engine's languages: %s"
                      % sorted(set(enum) ^ set(codes)))

    for e in errors:
        print("FAIL", e)
    if not errors:
        print("manifests OK (%d JSON files, version %s, %d languages)" % (len(data), yaml_version, len(codes)))
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
