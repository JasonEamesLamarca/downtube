"""Batch "download with my account": tokens and the script the user runs on their own computer.

The user picks failed downloads on the Downloads page; DownTube issues a token scoped to those
jobs and renders ``local_fetch_script.py`` with the server address, the token and the user's
browser choices filled in. The script runs yt-dlp locally with the user's browser cookies (never
sent to DownTube) and uploads each file through the normal import checks.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from importlib import resources

from downtube.security.crypto import random_token, sha256_hex

TOKEN_PREFIX = "dtf_"  # noqa: S105 - a prefix, not a secret
SCRIPT_FILENAME = "downtube-fetch.py"
_SELECTABLE = ("failed", "cancelled", "unsupported", "skipped")


def new_token() -> tuple[str, str]:
    """Return (token, sha256 hex). Only the hash is stored."""
    raw = TOKEN_PREFIX + random_token(32)
    return raw, sha256_hex(raw)


def selectable(status: str) -> bool:
    return status in _SELECTABLE


def script_template() -> str:
    return resources.files("downtube.downloads").joinpath("local_fetch_script.py").read_text(encoding="utf-8")


def render_script(*, server: str, token: str, expires_at: datetime, browser: str, keyring: str, js_runtime: str) -> str:
    """Fill in the configuration block. Values are written as JSON strings (valid Python literals)."""
    values = {
        "SERVER": server.rstrip("/"),
        "TOKEN": token,
        "EXPIRES": expires_at.strftime("%Y-%m-%d %H:%M UTC"),
        "BROWSER": browser,
        "KEYRING": keyring,
        "JS_RUNTIME": js_runtime,
    }
    text = script_template()
    for name, value in values.items():
        line = f"{name} = {json.dumps(value)}"

        def literal(_m: re.Match[str], line: str = line) -> str:
            return line  # a function, so backslashes in the value are not read as regex escapes

        text, n = re.subn(rf'^{name} = "[^"\n]*"$', literal, text, count=1, flags=re.M)
        if n != 1:
            raise RuntimeError(f"script template has no {name} line")
    return text
