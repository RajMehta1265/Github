#!/usr/bin/env python3
"""Validate variables/*.yml with the same rules as the Ignosis GitHub PR bot.

Rules: size cap, no anchors/aliases/tags, string keys, finite numbers, same meaning
under YAML 1.1 and 1.2, JSON Schema, canonical formatting.

Usage:
  python scripts/validate_variables.py --schema schema/variables.schema.json variables/
  python scripts/validate_variables.py --fix --schema schema/variables.schema.json variables/
"""
import argparse
import json
import sys
from io import StringIO
from pathlib import Path

import yaml as yaml11  # PyYAML
from jsonschema import Draft202012Validator
from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap
from ruamel.yaml.representer import RoundTripRepresenter
from ruamel.yaml.tokens import AliasToken, AnchorToken, TagToken

MAX_BYTES = 65_536


class _Representer(RoundTripRepresenter):
    """Write 1e-07 as 1.0e-07: without the dot, YAML 1.1 reads it as a string."""


def _represent_float(representer, value: float):
    text = repr(value)
    if "e" in text and "." not in text:
        text = text.replace("e", ".0e")
    return representer.represent_scalar("tag:yaml.org,2002:float", text)


_Representer.add_representer(float, _represent_float)


def make_yaml() -> YAML:
    """Keep identical to app/yaml_patch.py::make_yaml (a contract test checks both)."""
    y = YAML(typ="rt")
    y.preserve_quotes = True
    y.allow_duplicate_keys = False
    y.max_depth = 20
    y.indent(mapping=2, sequence=4, offset=2)
    y.width = 4096
    return y


def typed(value):
    """Make True, 1 and "1" compare as different values."""
    if isinstance(value, dict):
        return {(type(k).__name__, str(k)): typed(v) for k, v in value.items()}
    if isinstance(value, list):
        return [typed(v) for v in value]
    return (type(value).__name__, value)


def has_non_string_key(value) -> bool:
    if isinstance(value, dict):
        return any(not isinstance(k, str) or has_non_string_key(v) for k, v in value.items())
    return isinstance(value, list) and any(map(has_non_string_key, value))


def check_file(path: Path, validator: Draft202012Validator, fix: bool) -> list[str]:
    raw = path.read_text(encoding="utf-8")
    if len(raw.encode("utf-8")) > MAX_BYTES:
        return [f"{path}: larger than 64 KB"]

    y = make_yaml()
    try:
        for tok in y.scan(raw):
            if isinstance(tok, (AliasToken, AnchorToken)):
                return [f"{path}: YAML anchors and aliases are forbidden"]
            if isinstance(tok, TagToken):
                return [f"{path}: YAML tags are forbidden"]
        doc = y.load(raw)
    except Exception as exc:  # syntax errors, duplicate keys, depth limit
        return [f"{path}: invalid YAML: {exc}"]

    if not isinstance(doc, CommentedMap):
        return [f"{path}: root must be a mapping"]
    if has_non_string_key(doc):
        return [f"{path}: all mapping keys must be strings"]

    try:
        plain = json.loads(json.dumps(doc, allow_nan=False))
    except (TypeError, ValueError) as exc:
        return [f"{path}: unsupported value (quote dates; NaN/infinity are not allowed): {exc}"]

    try:
        if typed(yaml11.safe_load(raw)) != typed(plain):
            return [f"{path}: a value reads differently under YAML 1.1 (quote it)"]
    except (yaml11.YAMLError, ValueError) as exc:
        return [f"{path}: not readable by YAML 1.1 parsers: {exc}"]

    errors = [
        f"{path}: /{'/'.join(map(str, e.absolute_path))}: {e.message}"
        for e in sorted(validator.iter_errors(plain), key=lambda e: str(list(e.absolute_path)))
    ]

    buf = StringIO()
    writer = make_yaml()
    writer.Representer = _Representer
    writer.dump(doc, buf)
    if buf.getvalue() != raw:
        if fix and not errors and typed(yaml11.safe_load(buf.getvalue())) != typed(plain):
            errors.append(f"{path}: --fix would change a value (too many digits?); edit it by hand")
        elif fix and not errors:
            path.write_text(buf.getvalue(), encoding="utf-8")
        else:
            errors.append(f"{path}: not in canonical format (run with --fix)")
    return errors


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--schema", required=True)
    ap.add_argument("--fix", action="store_true", help="rewrite files into canonical format")
    ap.add_argument("paths", nargs="+")
    args = ap.parse_args()

    schema = json.loads(Path(args.schema).read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema)

    files: list[Path] = []
    for p in map(Path, args.paths):
        files += [p] if p.is_file() else sorted([*p.rglob("*.yml"), *p.rglob("*.yaml")])
    if not files:
        print("No variable files found", file=sys.stderr)
        return 1

    errors = [e for f in files for e in check_file(f, validator, args.fix)]
    for e in errors:
        print(e, file=sys.stderr)
    print(f"Checked {len(files)} file(s), {len(errors)} problem(s)")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
