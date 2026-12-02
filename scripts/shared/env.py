"""Read local KEY=value settings without evaluating shell commands."""

from __future__ import annotations

import shlex
from pathlib import Path


DEFAULT_ENV_PATH = Path(".env")


def load_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values

    for line_number, raw_line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise ValueError(f"malformed env line {line_number}: expected KEY=value")
        key, raw_value = line.split("=", 1)
        clean_key = key.strip()
        if not clean_key:
            raise ValueError(f"malformed env line {line_number}: missing key")
        values[clean_key] = parse_env_value(raw_value.strip())
    return values


def parse_env_value(value: str) -> str:
    if not value:
        return ""
    try:
        parsed = shlex.split(value, comments=False, posix=True)
    except ValueError:
        return value.strip('"').strip("'")
    if not parsed:
        return ""
    return parsed[0]
