#!/usr/bin/env python3
"""DownTube local fetch: download videos DownTube could not get, with your own YouTube account.

DownTube creates this script on its Downloads page for the videos you selected. It runs on your
computer, where you are signed in to YouTube in a browser:

1. it checks that yt-dlp, ffmpeg and a JavaScript runtime are installed;
2. it asks DownTube which of the selected videos still need a file;
3. for each one it runs yt-dlp, which reads your browser's YouTube cookies on this computer
   (they are never sent to DownTube), and uploads the finished file to DownTube, which checks it
   and moves it into the archive;
4. it ends with a summary. Run it again to pick up where it stopped: finished videos are skipped
   and files already downloaded are uploaded without downloading them again.

Usage:   python3 downtube-fetch.py            (Windows: py downtube-fetch.py)
Options: python3 downtube-fetch.py --help

The token below lets this script list the selected downloads and upload files for them, nothing
else. It expires (see EXPIRES) and you can revoke it on the Downloads page. Do not share this file.

Needs Python 3.9 or later and nothing outside the standard library.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import shutil
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

# ---- filled in by DownTube when you download this script (environment variables override) ----
SERVER = ""
TOKEN = ""
EXPIRES = ""
BROWSER = "firefox"
KEYRING = "auto"
JS_RUNTIME = "deno"
# ----------------------------------------------------------------------------------------------

SCRIPT_VERSION = 3
BROWSERS = ("chrome", "chromium", "firefox", "edge", "brave", "opera", "vivaldi", "safari")
KEYRINGS = ("auto", "gnomekeyring", "kwallet6", "kwallet5", "basictext")
JS_RUNTIMES = ("deno", "node", "bun")
MEDIA_SUFFIXES = (".mp4", ".mkv", ".webm", ".m4v", ".mov")
DOWNLOAD_ATTEMPTS = 3
UPLOAD_ATTEMPTS = 4
BACKOFF_S = (10, 30, 90)
STREAK_LIMIT = 3  # stop after this many sign-in or unexplained failures in a row
STDERR_KEEP = 200

YTDLP_INSTALL = 'https://github.com/yt-dlp/yt-dlp#installation  (with pip: python3 -m pip install -U "yt-dlp[default]")'
FFMPEG_INSTALL = "https://ffmpeg.org/download.html  (ffmpeg and ffprobe must be on your PATH)"
DENO_INSTALL = "https://deno.com  (or install Node.js and run this script with --js-runtime node)"


# --------------------------------------------------------------------------- errors


class Fatal(Exception):  # noqa: N818 - reads better at the call sites
    """A problem that would make every remaining video fail too: stop the batch."""

    def __init__(self, code: str, message: str, hint: str = "") -> None:
        super().__init__(message)
        self.code, self.message, self.hint = code, message, hint


class VideoFailed(Exception):  # noqa: N818
    """This video failed. ``transient`` failures are retried; the rest are reported and skipped."""

    def __init__(self, code: str, message: str, hint: str = "", transient: bool = False) -> None:
        super().__init__(message)
        self.code, self.message, self.hint, self.transient = code, message, hint, transient


# --------------------------------------------------------------------------- yt-dlp error classification

# (code, kind, patterns, hint). kind: fatal | auth | permanent | transient. First match wins.
_RULES: list[tuple[str, str, tuple[str, ...], str]] = [
    (
        "cookies_not_found",
        "fatal",
        ("could not find", "cookies database"),
        "yt-dlp found no cookie store for that browser. Pick the browser you are signed in to YouTube "
        "with (--browser), for example chromium rather than chrome.",
    ),
    (
        "cookies_locked",
        "fatal",
        ("could not copy", "cookie database"),
        "The browser is holding its cookie database open. Close the browser completely and run this again.",
    ),
    (
        "cookies_decrypt",
        "fatal",
        ("decrypt",),
        "yt-dlp could not decrypt the browser's cookies. On Linux choose the keyring with --keyring "
        "(gnomekeyring on GNOME and most desktops, kwallet6 or kwallet5 on KDE); on Debian/Ubuntu also "
        "install python3-secretstorage. On Windows, Chrome and Edge cookies usually cannot be read: "
        "sign in to YouTube in Firefox and use --browser firefox.",
    ),
    (
        "bot_check",
        "fatal",
        ("not a bot",),
        "YouTube asked this connection to prove it is not a bot. Wait a few hours before running this "
        "again; open YouTube in the browser and play a video to refresh your session.",
    ),
    (
        "rate_limited",
        "fatal",
        ("http error 429", "too many requests", "try again later"),
        "YouTube is rate-limiting this account or connection. Wait a few hours, then run this again.",
    ),
    (
        "js_runtime",
        "fatal",
        ("javascript runtime", "js runtime", "jsc runtime"),
        f"yt-dlp needs a JavaScript runtime for YouTube. Install Deno: {DENO_INSTALL}",
    ),
    (
        "ffmpeg_missing",
        "fatal",
        ("ffmpeg not found", "ffmpeg is not installed", "ffprobe and ffmpeg not found"),
        f"Install ffmpeg: {FFMPEG_INSTALL}",
    ),
    (
        "age_restricted",
        "auth",
        ("confirm your age", "age-restricted", "inappropriate for some users"),
        "YouTube still wants a signed-in, age-verified account. Check that you are signed in to YouTube "
        "in the browser this script reads (--browser) and that this video plays there.",
    ),
    (
        "members_only",
        "permanent",
        ("join this channel", "members-only", "members only"),
        "This video is for channel members; your account is not a member.",
    ),
    (
        "private",
        "permanent",
        ("private video",),
        "This video is private.",
    ),
    (
        "login_required",
        "auth",
        ("sign in", "login required", "--cookies"),
        "YouTube wants a signed-in account. Check that you are signed in to YouTube in the browser this "
        "script reads (--browser).",
    ),
    (
        "geo_restricted",
        "permanent",
        ("not made this video available in your country", "geo restrict", "in your country"),
        "This video is blocked in your country.",
    ),
    (
        "not_yet_available",
        "permanent",
        ("premieres in", "live event will begin", "this live event"),
        "This video is not out yet. Run the script again after it premieres.",
    ),
    (
        "unavailable",
        "permanent",
        ("video unavailable", "has been removed", "has been terminated", "no longer available", "does not exist"),
        "YouTube no longer offers this video.",
    ),
    (
        "format_unavailable",
        "permanent",
        ("requested format is not available",),
        "yt-dlp found no downloadable format. Update yt-dlp (yt-dlp -U, or pip install -U yt-dlp) and try again.",
    ),
    (
        "network",
        "transient",
        (
            "timed out",
            "connection reset",
            "connection aborted",
            "remote end closed",
            "incompleteread",
            "incomplete read",
            "temporary failure in name resolution",
            "getaddrinfo failed",
            "network is unreachable",
            "unable to download webpage",
            "http error 5",
            "eof occurred",
        ),
        "A network problem; it is retried automatically.",
    ),
]


JS_CHALLENGE_PATTERNS = ("challenge solving failed", "challenge solver script", "only images are available")
JS_CHALLENGE_HINT = (
    "yt-dlp could not solve YouTube's JavaScript challenge, so only thumbnails were offered. Install yt-dlp "
    'with its challenge solver: python3 -m pip install -U "yt-dlp[default]" (Windows: py -m pip install -U '
    '"yt-dlp[default]"), or use the official yt-dlp executable and run yt-dlp -U. You also need Deno or Node.js.'
)
PARTIAL_DECRYPT_HINT = (
    "Most cookies were read but some, probably the YouTube sign-in, could not be decrypted (often cookies "
    "saved before the browser's key changed). Sign out of YouTube and back in, close the browser and run "
    "this again; or use the DownTube sign-in window instead: run this script with --signin."
)


def _evidence(stderr: str, needle: str) -> str:
    """The first output line containing ``needle`` (case-insensitive), for quoting in messages."""
    for ln in stderr.splitlines():
        if needle in ln.lower().replace("’", "'"):
            return ln.strip()[:400]
    return last_error_line(stderr)


def classify(stderr: str) -> tuple[str, str, str, str]:
    """Return (code, kind, hint, evidence line) for yt-dlp's error output.

    Cookie and JavaScript-challenge problems are looked for in the whole output (they are often only
    WARNING lines before a misleading error); everything else only in ``ERROR:`` lines when there are any.
    """
    full = stderr.lower().replace("’", "'")
    errors = [ln for ln in full.splitlines() if ln.lstrip().startswith("error")]
    text = "\n".join(errors) if errors else full
    crash = re.search(r'error solving n challenge request using "(\w+)" provider', full)
    if crash:
        hint = (
            f"yt-dlp's JavaScript challenge solver crashed under {crash[1]}. Install Deno, yt-dlp's default "
            "runtime (https://deno.com), and update yt-dlp (yt-dlp -U, or pip install -U \"yt-dlp[default]\"); "
            "then run this again. Both fixed this in testing."
        )
        return "js_challenge", "fatal", hint, _evidence(stderr, "error solving n challenge")
    for pat in JS_CHALLENGE_PATTERNS:
        if pat in full:
            return "js_challenge", "fatal", JS_CHALLENGE_HINT, _evidence(stderr, pat)
    if re.search(r"extracted 0 cookies from", full):
        return (
            "cookies_empty",
            "fatal",
            "The browser profile yt-dlp read has no cookies. Sign in to YouTube in that browser, or use the "
            "DownTube sign-in window (--signin).",
            _evidence(stderr, "extracted 0 cookies"),
        )
    for code, kind, patterns, hint in _RULES:
        if code in ("cookies_not_found", "cookies_locked"):
            if all(p in full for p in patterns):
                return code, kind, hint, _evidence(stderr, patterns[0])
        elif code == "cookies_decrypt":
            if "decrypt" in full and "cookie" in full:
                m = re.search(r"extracted (\d+) cookies from \S+ \((\d+) could not be decrypted\)", full)
                if m and int(m[1]) > int(m[2]):
                    return code, kind, PARTIAL_DECRYPT_HINT, _evidence(stderr, "could not be decrypted")
                return code, kind, hint, _evidence(stderr, "decrypt")
        else:
            for p in patterns:
                if p in text:
                    return code, kind, hint, _evidence(stderr, p) if kind == "fatal" else last_error_line(stderr)
    return (
        "ytdlp_error",
        "unknown",
        "yt-dlp failed for an unrecognised reason; see the output above.",
        last_error_line(stderr),
    )


def warning_lines(stderr: str, limit: int = 5) -> list[str]:
    return [ln.strip()[:300] for ln in stderr.splitlines() if ln.lstrip().upper().startswith("WARNING")][-limit:]


def last_error_line(stderr: str) -> str:
    lines = [ln.strip() for ln in stderr.splitlines() if ln.strip()]
    errors = [ln for ln in lines if ln.upper().startswith("ERROR")]
    pick = (errors or lines or ["yt-dlp failed without output"])[-1]
    return pick[:400]


# --------------------------------------------------------------------------- output


class Log:
    def __init__(self, path: Path | None) -> None:
        self.path = path

    def __call__(self, msg: str = "") -> None:
        self.file(msg)  # first: the log must not depend on the console still being there
        try:
            print(msg, flush=True)
        except (OSError, ValueError):
            pass

    def file(self, msg: str) -> None:
        if self.path is None:
            return
        try:
            with open(self.path, "a", encoding="utf-8") as fh:
                fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {msg}\n")
        except OSError:
            pass


# --------------------------------------------------------------------------- DownTube API


class Api:
    def __init__(self, server: str, token: str, timeout: float = 60.0) -> None:
        self.server = server.rstrip("/")
        self.token = token
        self.timeout = timeout

    def request(
        self, method: str, path: str, *, body: Any = None, query: dict[str, str] | None = None, timeout: float = 0
    ) -> tuple[int, Any]:
        """Send a request; return (status, parsed JSON or None). Network failures raise OSError."""
        url = f"{self.server}/api{path}"
        if query:
            url += "?" + urllib.parse.urlencode(query)
        headers = {"Authorization": f"Bearer {self.token}", "Accept": "application/json"}
        data: Any = None
        if isinstance(body, (dict, list)):
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        elif body is not None:  # (file object, size)
            data, size = body
            headers["Content-Type"] = "application/octet-stream"
            headers["Content-Length"] = str(size)
        req = urllib.request.Request(url, data=data, headers=headers, method=method)  # noqa: S310 - http(s) only
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:  # noqa: S310
                return resp.status, _json(resp.read())
        except urllib.error.HTTPError as e:
            return e.code, _json(e.read())

    def batch(self) -> dict[str, Any]:
        status, data = self._checked("GET", "/local-fetch/batch")
        return data  # type: ignore[no-any-return]

    def report(self, job_id: int, outcome: str, code: str, message: str) -> None:
        """Tell DownTube how a video went (shown on the Downloads page). Best effort."""
        try:
            self.request(
                "POST",
                f"/local-fetch/jobs/{job_id}/result",
                body={"outcome": outcome, "code": code[:64], "message": message[:500]},
                timeout=20,
            )
        except (OSError, ValueError):
            pass

    def _checked(self, method: str, path: str) -> tuple[int, Any]:
        try:
            status, data = self.request(method, path)
        except ssl.SSLError as e:
            raise Fatal("tls", f"secure connection to {self.server} failed: {e}", _tls_hint()) from e
        except urllib.error.URLError as e:
            if isinstance(e.reason, ssl.SSLError):
                raise Fatal("tls", f"secure connection to {self.server} failed: {e.reason}", _tls_hint()) from e
            raise Fatal(
                "server_unreachable",
                f"cannot reach DownTube at {self.server}: {e.reason}",
                "Run this on a computer that can open DownTube in its browser (same network or VPN).",
            ) from e
        except OSError as e:
            raise Fatal("server_unreachable", f"cannot reach DownTube at {self.server}: {e}") from e
        if status in (401, 403):
            raise Fatal(*_auth_problem(status, data))
        if status >= 400:
            raise Fatal("server_error", f"DownTube answered {status}: {_message(data)}")
        return status, data


def _json(raw: bytes) -> Any:
    try:
        return json.loads(raw.decode("utf-8")) if raw else None
    except (ValueError, UnicodeDecodeError):
        return None


def _error_code(data: Any) -> str:
    if isinstance(data, dict) and isinstance(data.get("error"), dict):
        return str(data["error"].get("code") or "")
    return ""


def _message(data: Any) -> str:
    if isinstance(data, dict) and isinstance(data.get("error"), dict):
        return str(data["error"].get("message") or data["error"].get("code") or "")
    return str(data)[:300] if data else "no details"


def _auth_problem(status: int, data: Any) -> tuple[str, str, str]:
    code = _error_code(data) or "unauthenticated"
    if code == "token_expired":
        return code, "this script's access has expired", "Create a new script on DownTube's Downloads page."
    if status == 401:
        return (
            code,
            "DownTube no longer accepts this script (revoked or replaced)",
            "Create a new script on DownTube's Downloads page.",
        )
    return code, f"DownTube refused this script: {_message(data)}", ""


def _tls_hint() -> str:
    if sys.platform == "darwin":
        return (
            "On macOS with Python from python.org, run 'Install Certificates.command' in the Python "
            "folder under Applications, then try again."
        )
    return "Check that this computer trusts DownTube's HTTPS certificate (open DownTube in a browser here)."


class _Progress:
    """File wrapper that prints upload progress."""

    def __init__(self, fh: Any, size: int) -> None:
        self.fh, self.size, self.sent, self.shown = fh, size, 0, -1

    def read(self, n: int = -1) -> bytes:
        chunk: bytes = self.fh.read(n)
        self.sent += len(chunk)
        pct = int(self.sent * 100 / self.size) if self.size else 100
        if pct != self.shown and (pct // 10 != self.shown // 10 or pct == 100):
            self.shown = pct
            print(f"\r    uploading… {pct:3d}%", end="" if pct < 100 else "\n", flush=True)
        return chunk


# --------------------------------------------------------------------------- sign-in window (Chromium, DevTools)

# The sign-in window is a separate browser profile that only this script uses. You sign in to
# YouTube there once (--signin). On each run the script starts that profile in the background and
# asks the browser itself for its cookies over the DevTools protocol, so no keyring or cookie
# decryption is involved. The cookies go into a temporary cookies.txt for yt-dlp and are deleted
# when the run ends. The sign-in window is a plain browser window (no remote control), which is
# what Google's sign-in expects.

SIGNIN_DIR = "signin-profile"
SIGNIN_EXPIRED_HINT = (
    "Run this script with --signin, sign in to YouTube in the window (check an age-restricted video "
    "plays), close the window, and run this again."
)
SIGNIN_TIMEOUT_S = 15 * 60
LAUNCH_TIMEOUT_S = 30
COOKIE_DOMAINS = ("youtube.com", "google.com")
# A live Google session on youtube.com has first-party session cookies. After Google revokes a session
# only the third-party (__Secure-3P...) ones may be left, which yt-dlp cannot sign in with, so one
# cookie from EACH group is required.
LOGIN_COOKIE_GROUPS = (("SID", "__Secure-1PSID"), ("SAPISID", "__Secure-1PAPISID"))


def chromium_candidates() -> list[str]:
    """Chromium-based browsers to try, in order, for this platform."""
    if sys.platform == "win32":
        roots = [os.environ.get(v, "") for v in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
        rel = (
            r"Google\Chrome\Application\chrome.exe",
            r"Microsoft\Edge\Application\msedge.exe",
            r"Chromium\Application\chrome.exe",
            r"BraveSoftware\Brave-Browser\Application\brave.exe",
        )
        return [str(Path(r) / p) for p in rel for r in roots if r]
    if sys.platform == "darwin":
        return [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
            "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
        ]
    names = ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable", "microsoft-edge", "brave-browser")
    return [p for p in (shutil.which(n) for n in names) if p]


def find_chromium(override: str | None = None) -> str:
    if override:
        if Path(override).is_file() or shutil.which(override):
            return shutil.which(override) or override
        raise Fatal("browser_missing", f"browser not found: {override}")
    for c in chromium_candidates():
        if Path(c).is_file():
            return c
    raise Fatal(
        "browser_missing",
        "no Chrome, Chromium, Edge or Brave found for the sign-in window",
        "Install one of them, or give its path with --browser-path. (Firefox cannot be used for the sign-in window.)",
    )


def _profile_flags() -> list[str]:
    """Flags used for BOTH the visible and the background launch, so they store cookies the same way.

    A background (headless) browser does not use the desktop keyring; without these flags it could
    not decrypt cookies the visible window saved.
    """
    if sys.platform.startswith("linux"):
        return ["--password-store=basic"]
    if sys.platform == "darwin":
        return ["--use-mock-keychain"]
    return []


def _base_args(exe: str, profile: Path) -> list[str]:
    return [exe, f"--user-data-dir={profile}", "--no-first-run", "--no-default-browser-check", *_profile_flags()]


class WebSocket:
    """A minimal RFC 6455 client: text frames, fragmentation, ping/pong. Enough for DevTools."""

    def __init__(self, url: str, timeout: float = 30.0) -> None:
        import base64
        import hashlib
        import socket

        u = urllib.parse.urlsplit(url)
        if u.scheme != "ws" or u.hostname not in ("127.0.0.1", "localhost"):
            raise ValueError(f"refusing websocket URL {url!r}")
        self.sock = socket.create_connection((u.hostname, u.port or 80), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        path = u.path + (f"?{u.query}" if u.query else "")
        self.sock.sendall(
            (
                f"GET {path} HTTP/1.1\r\nHost: {u.hostname}:{u.port}\r\nUpgrade: websocket\r\n"
                f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
            ).encode()
        )
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("websocket handshake: connection closed")
            head += chunk
        head, _, self._buf = head.partition(b"\r\n\r\n")
        lines = head.decode("latin-1").split("\r\n")
        if " 101 " not in lines[0] + " ":
            raise ConnectionError(f"websocket handshake refused: {lines[0]}")
        accept = base64.b64encode(
            hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()  # noqa: S324 - RFC 6455
        ).decode()
        if not any(
            ln.lower().startswith("sec-websocket-accept:") and ln.split(":", 1)[1].strip() == accept for ln in lines
        ):
            raise ConnectionError("websocket handshake: bad Sec-WebSocket-Accept")

    def _read(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self.sock.recv(max(65536, n - len(self._buf)))
            if not chunk:
                raise ConnectionError("websocket closed")
            self._buf += chunk
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        header = bytearray([0x80 | opcode])
        n = len(payload)
        if n < 126:
            header.append(0x80 | n)
        elif n < 1 << 16:
            header += bytes([0x80 | 126]) + n.to_bytes(2, "big")
        else:
            header += bytes([0x80 | 127]) + n.to_bytes(8, "big")
        mask = os.urandom(4)
        self.sock.sendall(bytes(header) + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))

    def send(self, text: str) -> None:
        self._send_frame(0x1, text.encode("utf-8"))

    def recv(self) -> str:
        parts: list[bytes] = []
        while True:
            b0, b1 = self._read(2)
            opcode, n = b0 & 0x0F, b1 & 0x7F
            if n == 126:
                n = int.from_bytes(self._read(2), "big")
            elif n == 127:
                n = int.from_bytes(self._read(8), "big")
            mask = self._read(4) if b1 & 0x80 else b""
            data = self._read(n)
            if mask:
                data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
            if opcode == 0x8:
                raise ConnectionError("websocket closed by the browser")
            if opcode == 0x9:
                self._send_frame(0xA, data)
                continue
            if opcode in (0x1, 0x2, 0x0):
                parts.append(data)
                if b0 & 0x80:
                    return b"".join(parts).decode("utf-8")

    def close(self) -> None:
        try:
            self._send_frame(0x8, b"")
        except OSError:
            pass
        self.sock.close()


class DevTools:
    """Browser-level DevTools session."""

    def __init__(self, ws_url: str) -> None:
        self.ws = WebSocket(ws_url)
        self.next_id = 0

    def call(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        self.next_id += 1
        my_id = self.next_id
        self.ws.send(json.dumps({"id": my_id, "method": method, "params": params or {}}))
        while True:
            msg = json.loads(self.ws.recv())
            if msg.get("id") == my_id:
                if "error" in msg:
                    raise ConnectionError(f"DevTools {method}: {msg['error'].get('message')}")
                return msg.get("result") or {}

    def close(self) -> None:
        self.ws.close()


def _wait_devtools(profile: Path, proc: subprocess.Popen[Any], timeout: float) -> str:
    """The browser writes its DevTools port to <profile>/DevToolsActivePort once it is listening."""
    port_file = profile / "DevToolsActivePort"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise Fatal(
                "signin_window_open",
                "the browser exited at once (is the DownTube sign-in window still open?)",
                "Close the DownTube sign-in window, then run this again.",
            )
        try:
            port, path = port_file.read_text(encoding="utf-8").split("\n")[:2]
            if port.strip().isdigit() and path.strip():
                return f"ws://127.0.0.1:{port.strip()}{path.strip()}"
        except (OSError, ValueError):
            pass
        time.sleep(0.2)
    raise Fatal("browser_timeout", f"the browser did not start within {int(timeout)} s")


def _stop(proc: subprocess.Popen[Any]) -> None:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


def read_profile_cookies(exe: str, profile: Path, url: str = "about:blank") -> list[dict[str, Any]]:
    """Start the profile in the background on a blank page and return its cookies.

    Never open YouTube here: YouTube rotates account cookies on open YouTube pages, and opening the
    session in a headless browser right after signing in is the likely reason a real session was
    revoked in testing (2026-12-08).
    """
    if not (profile / "Default").is_dir():
        raise Fatal(
            "signin_missing", "the DownTube sign-in window has not been set up", "Run this script with --signin first."
        )
    (profile / "DevToolsActivePort").unlink(missing_ok=True)
    args = [
        *_base_args(exe, profile),
        "--headless=new",
        "--remote-debugging-port=0",
        "--remote-debugging-address=127.0.0.1",
        url,
    ]
    proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        dt = DevTools(_wait_devtools(profile, proc, LAUNCH_TIMEOUT_S))
        try:
            cookies: list[dict[str, Any]] = dt.call("Storage.getCookies").get("cookies", [])
            try:
                dt.call("Browser.close")
            except (ConnectionError, OSError):
                pass
        finally:
            dt.close()
    finally:
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            _stop(proc)
    return cookies


def _ours(domain: str) -> bool:
    d = domain.lstrip(".").lower()
    return any(d == x or d.endswith("." + x) for x in COOKIE_DOMAINS)


def missing_login_cookies(cookies: list[dict[str, Any]]) -> list[str]:
    """Which first-party YouTube session cookies are missing ("A or B" per group); empty when signed in."""
    names = {c.get("name") for c in cookies if "youtube.com" in str(c.get("domain", "")).lower()}
    return [" or ".join(group) for group in LOGIN_COOKIE_GROUPS if not names.intersection(group)]


def signed_in(cookies: list[dict[str, Any]]) -> bool:
    return not missing_login_cookies(cookies)


def write_cookies_txt(cookies: list[dict[str, Any]], path: Path) -> int:
    """Write YouTube/Google cookies in the Netscape format yt-dlp reads (owner-only file). Returns the count."""
    lines = ["# Netscape HTTP Cookie File", "# Written by downtube-fetch for one run; deleted afterwards.", ""]
    n = 0
    for c in cookies:
        domain = str(c.get("domain", ""))
        if not _ours(domain) or not c.get("name"):
            continue
        expires = c.get("expires", -1)
        expiry = int(expires) if isinstance(expires, (int, float)) and expires > 0 else 0
        fields = [
            domain,
            "TRUE" if domain.startswith(".") else "FALSE",
            str(c.get("path") or "/"),
            "TRUE" if c.get("secure") else "FALSE",
            str(expiry),
            str(c["name"]),
            str(c.get("value", "")),
        ]
        if any("\t" in f or "\n" in f for f in fields):
            continue
        lines.append("\t".join(fields))
        n += 1
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(lines) + "\n")
    return n


def run_signin(exe: str, profile: Path, log: Log, timeout: float = SIGNIN_TIMEOUT_S) -> None:
    """Open the sign-in window, wait until it is closed, then check the session took."""
    profile.mkdir(parents=True, exist_ok=True)
    log(f"Opening the DownTube sign-in window ({Path(exe).name}, profile {profile}).")
    log("Sign in to YouTube there, check that an age-restricted video plays, then CLOSE THAT WINDOW.")
    started = time.monotonic()
    proc = subprocess.Popen(
        [*_base_args(exe, profile), "https://www.youtube.com/"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        _stop(proc)
        raise Fatal(
            "signin_timeout", f"the sign-in window was open for more than {int(timeout // 60)} minutes"
        ) from None
    if time.monotonic() - started < 3:
        raise Fatal(
            "signin_window_open",
            "the browser closed at once (a DownTube sign-in window may already be open)",
            "Finish in the window that is already open and close it, then run --signin again.",
        )
    missing = missing_login_cookies(read_profile_cookies(exe, profile))
    if missing:
        raise Fatal(
            "signin_not_done",
            f"the sign-in window is not signed in to YouTube (missing: {', '.join(missing)})",
            "Run --signin again and sign in on youtube.com (top right) before closing the window.",
        )
    log("Signed in. Run the script without --signin to fetch the videos.")


# --------------------------------------------------------------------------- local tools


def find_ytdlp() -> list[str]:
    exe = shutil.which("yt-dlp")
    if exe:
        return [exe]
    try:
        r = subprocess.run(
            [sys.executable, "-m", "yt_dlp", "--version"], capture_output=True, text=True, timeout=60, check=False
        )
        if r.returncode == 0:
            return [sys.executable, "-m", "yt_dlp"]
    except (OSError, subprocess.SubprocessError):
        pass
    raise Fatal("ytdlp_missing", "yt-dlp is not installed (or not on your PATH)", f"Install it: {YTDLP_INSTALL}")


def ytdlp_version(cmd: list[str]) -> str:
    try:
        r = subprocess.run([*cmd, "--version"], capture_output=True, text=True, timeout=60, check=False)
    except (OSError, subprocess.SubprocessError) as e:
        raise Fatal("ytdlp_broken", f"yt-dlp does not start: {e}", f"Reinstall it: {YTDLP_INSTALL}") from e
    if r.returncode != 0:
        raise Fatal(
            "ytdlp_broken", f"yt-dlp does not start: {last_error_line(r.stderr)}", f"Reinstall it: {YTDLP_INSTALL}"
        )
    return r.stdout.strip()


def version_age_days(version: str) -> int | None:
    """yt-dlp versions are dates (2026.11.23); return how old this one is."""
    m = re.match(r"(\d{4})\.(\d{1,2})\.(\d{1,2})", version)
    if not m:
        return None
    try:
        then = time.mktime((int(m[1]), int(m[2]), int(m[3]), 0, 0, 0, 0, 0, -1))
    except (OverflowError, ValueError):
        return None
    return int((time.time() - then) // 86400)


def pick_js_runtime(wanted: str) -> str:
    if shutil.which(wanted):
        return wanted
    for other in JS_RUNTIMES:
        if shutil.which(other):
            return other
    raise Fatal(
        "js_runtime",
        "no JavaScript runtime found (yt-dlp needs one for YouTube)",
        f"Install Deno: {DENO_INSTALL}",
    )


def check_ffmpeg() -> None:
    missing = [t for t in ("ffmpeg", "ffprobe") if not shutil.which(t)]
    if missing:
        raise Fatal(
            "ffmpeg_missing", f"{' and '.join(missing)} not found on your PATH", f"Install ffmpeg: {FFMPEG_INSTALL}"
        )


def find_media(folder: Path, video_id: str) -> Path | None:
    """A finished download for ``video_id`` in ``folder`` (not a partial or an unmerged stream)."""
    tag = f"[{video_id}]"
    best: Path | None = None
    for p in folder.iterdir() if folder.is_dir() else []:
        if not p.is_file() or tag not in p.name or p.suffix.lower() not in MEDIA_SUFFIXES:
            continue
        if re.search(r"\.f\d+[\w-]*\.\w+$", p.name) or ".temp." in p.name:  # unmerged stream / mid-merge
            continue
        if best is None or p.stat().st_mtime > best.stat().st_mtime:
            best = p
    return best


def cookies_arg(browser: str, keyring: str) -> str:
    if keyring != "auto" and browser not in ("firefox", "safari"):
        return f"{browser}+{keyring}"
    return browser


def ytdlp_command(base: list[str], video_id: str, cap: int, opts: argparse.Namespace, folder: Path) -> list[str]:
    """The same quality rules DownTube uses: original streams up to the cap, MP4, metadata embedded."""
    cookie_args = getattr(opts, "cookie_args", None) or [
        "--cookies-from-browser",
        cookies_arg(opts.browser, opts.keyring),
    ]
    cmd = [*base, *cookie_args]
    if opts.js_runtime != "deno":
        cmd += ["--js-runtimes", opts.js_runtime]
    return cmd + [
        "-S", f"res:{cap}",
        "-f", "bv*+ba[acodec^=mp4a]/bv*+ba/b",
        "--merge-output-format", "mp4",
        "--embed-metadata", "--no-embed-chapters", "--no-embed-info-json",
        "--no-playlist", "--newline", "--continue", "--no-overwrites",
        "--retries", "10", "--fragment-retries", "10",
        "-P", str(folder),
        "-o", "%(title).150B [%(id)s].%(ext)s",
        f"https://www.youtube.com/watch?v={video_id}",
    ]  # fmt: skip


def run_ytdlp(cmd: list[str]) -> tuple[int, str]:
    """Run yt-dlp with its progress on the console; return (exit code, captured error output)."""
    proc = subprocess.Popen(
        cmd, stdout=None, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", bufsize=1
    )
    kept: list[str] = []

    def pump() -> None:
        assert proc.stderr is not None
        for line in proc.stderr:
            sys.stderr.write(line)
            kept.append(line)
            if len(kept) > STDERR_KEEP:
                del kept[0]

    t = threading.Thread(target=pump, daemon=True)
    t.start()
    try:
        code = proc.wait()
    except KeyboardInterrupt:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        raise
    t.join(timeout=5)
    return code, "".join(kept)


# --------------------------------------------------------------------------- one video


class Runner:
    def __init__(self, api: Api, ytdlp: list[str], opts: argparse.Namespace, folder: Path, log: Log) -> None:
        self.api, self.ytdlp, self.opts, self.folder, self.log = api, ytdlp, opts, folder, log
        self.sleep = time.sleep  # replaced in tests

    def download(self, job: dict[str, Any]) -> Path:
        vid = job["video_id"]
        existing = find_media(self.folder, vid)
        if existing is not None:
            self.log(f"    using the file downloaded earlier: {existing.name}")
            return existing
        cmd = ytdlp_command(self.ytdlp, vid, int(job["max_height"]), self.opts, self.folder)
        for attempt in range(1, DOWNLOAD_ATTEMPTS + 1):
            code, err = run_ytdlp(cmd)
            found = find_media(self.folder, vid)
            if code == 0 and found is not None:
                return found
            if code == 0:
                err += "\nERROR: yt-dlp finished but no video file was found"
            kind_code, kind, hint, message = classify(err)
            for w in warning_lines(err):
                self.log.file(f"    yt-dlp {w}")
            if (
                kind_code in ("age_restricted", "login_required")
                and getattr(self.opts, "cookie_source", "") == "signin"
            ):
                hint = SIGNIN_EXPIRED_HINT
            if kind == "fatal":
                raise Fatal(kind_code, message, hint)
            retry = kind in ("transient", "unknown") and attempt < DOWNLOAD_ATTEMPTS
            if not retry:
                raise VideoFailed(kind_code, message, hint, transient=kind in ("transient", "unknown"))
            wait = BACKOFF_S[min(attempt - 1, len(BACKOFF_S) - 1)]
            self.log(f"    {kind_code}: {message}; retrying in {wait}s (attempt {attempt + 1}/{DOWNLOAD_ATTEMPTS})")
            self.sleep(wait)
        raise AssertionError("unreachable")

    def upload(self, job: dict[str, Any], path: Path) -> str:
        """Upload ``path``; return "uploaded" or "already_archived". Raises VideoFailed / Fatal."""
        size = path.stat().st_size
        for attempt in range(1, UPLOAD_ATTEMPTS + 1):
            try:
                with open(path, "rb") as fh:
                    status, data = self.api.request(
                        "PUT",
                        f"/local-fetch/jobs/{job['job_id']}/file",
                        body=(_Progress(fh, size), size),
                        query={"filename": path.name},
                        timeout=900,
                    )
            except OSError as e:  # includes URLError, timeouts and connection resets
                status, data = 0, {"error": {"code": "network", "message": str(e)}}
            code = _error_code(data)
            if status == 200:
                return "uploaded"
            if status == 409 and code == "already_archived":
                return "already_archived"
            if status in (401, 403):
                raise Fatal(*_auth_problem(status, data))
            if status == 507:
                raise Fatal(
                    "disk_space",
                    f"DownTube's archive is full: {_message(data)}",
                    "Free space on the server, then run this again.",
                )
            if status == 413:
                raise VideoFailed(
                    "too_big_for_proxy",
                    "a proxy in front of DownTube refused a file this large",
                    f"Copy {path} into DownTube's import folder instead (shown on the Downloads page).",
                )
            if status in (404, 422) or (400 <= status < 500 and code not in ("upload_aborted", "job_running")):
                raise VideoFailed(
                    code or f"http_{status}",
                    f"DownTube did not accept the file: {_message(data)}",
                    f"The file is kept at {path}.",
                )
            if attempt == UPLOAD_ATTEMPTS:
                raise VideoFailed(
                    code or f"http_{status}", f"upload failed: {_message(data)}", f"The file is kept at {path}.", True
                )
            wait = BACKOFF_S[min(attempt - 1, len(BACKOFF_S) - 1)]
            self.log(f"    upload failed ({_message(data)}); retrying in {wait}s")
            self.sleep(wait)
        raise AssertionError("unreachable")


# --------------------------------------------------------------------------- batch


def describe(job: dict[str, Any]) -> str:
    title = job.get("title") or job["video_id"]
    channel = job.get("channel_title")
    return f"{title} ({channel}) [{job['video_id']}]" if channel else f"{title} [{job['video_id']}]"


def new_results() -> dict[str, list[Any]]:
    return {"uploaded": [], "already": [], "failed": [], "not_tried": []}


def run_batch(
    api: Api, runner: Runner, jobs: list[dict[str, Any]], log: Log, pause_s: float, res: dict[str, list[Any]]
) -> None:
    """Fetch and upload each job, filling ``res`` as it goes (so a Fatal stop still has the results)."""
    auth_streak = unknown_streak = format_streak = 0
    for i, job in enumerate(jobs, 1):
        log(f"[{i}/{len(jobs)}] {describe(job)}")
        try:
            path = runner.download(job)
            outcome = runner.upload(job, path)
        except KeyboardInterrupt:
            res["not_tried"] = jobs[i - 1 :]
            raise
        except VideoFailed as e:
            log(f"    FAILED {e.code}: {e.message}")
            if e.hint:
                log(f"    → {e.hint}")
            res["failed"].append((job, e))
            api.report(job["job_id"], "failed", e.code, e.message)
            auth_streak = auth_streak + 1 if e.code in ("age_restricted", "login_required") else 0
            unknown_streak = unknown_streak + 1 if e.transient else 0
            format_streak = format_streak + 1 if e.code == "format_unavailable" else 0
            if auth_streak >= STREAK_LIMIT:
                res["not_tried"] = jobs[i:]
                if getattr(runner.opts, "cookie_source", "") == "signin":
                    advice = SIGNIN_EXPIRED_HINT
                else:
                    advice = (
                        "yt-dlp is probably not reading a signed-in YouTube session. Open YouTube in the browser "
                        f"you chose ({runner.opts.browser}), check you are signed in and the videos play, close "
                        "the browser, and run this again; or use the DownTube sign-in window (--signin)."
                    )
                raise Fatal(
                    "signin_not_working", f"{auth_streak} videos in a row still needed a signed-in account", advice
                ) from e
            if format_streak >= STREAK_LIMIT:
                res["not_tried"] = jobs[i:]
                raise Fatal(
                    "no_formats",
                    f"{format_streak} videos in a row had no downloadable format",
                    "This is almost always yt-dlp, not the videos. " + JS_CHALLENGE_HINT,
                ) from e
            if unknown_streak >= STREAK_LIMIT:
                res["not_tried"] = jobs[i:]
                raise Fatal(
                    "repeated_failures",
                    f"{unknown_streak} videos in a row failed for network or unknown reasons",
                    "Check your internet connection and update yt-dlp (yt-dlp -U), then run this again.",
                ) from e
        except Fatal:
            res["not_tried"] = jobs[i - 1 :]
            raise
        else:
            auth_streak = unknown_streak = format_streak = 0
            if outcome == "uploaded":
                log("    uploaded and archived")
                res["uploaded"].append(job)
            else:
                log("    already in the archive")
                res["already"].append(job)
            if not runner.opts.keep_files:
                try:
                    path.unlink()
                except OSError:
                    pass
        if i < len(jobs) and pause_s > 0:
            runner.sleep(pause_s * random.uniform(0.7, 1.3))  # noqa: S311 - pacing, not security


def summary(res: dict[str, list[Any]], log: Log, fatal: Fatal | None, folder: Path) -> int:
    log("")
    log("=" * 70)
    log(f"Uploaded: {len(res['uploaded'])}   Already archived: {len(res['already'])}   "
        f"Failed: {len(res['failed'])}   Not tried: {len(res['not_tried'])}")  # fmt: skip
    for job, e in res["failed"]:
        log(f"  FAILED  {describe(job)}")
        log(f"          {e.code}: {e.message}")
        if e.hint:
            log(f"          → {e.hint}")
    if res["not_tried"]:
        log("  Not tried (run the script again after fixing the problem below):")
        for job in res["not_tried"]:
            log(f"          {describe(job)}")
    if fatal is not None:
        log("")
        log(f"STOPPED: {fatal.message}")
        if fatal.hint:
            log(f"→ {fatal.hint}")
    log(f"Log: {folder / 'downtube-fetch.log'}")
    if fatal is not None:
        return 2
    return 1 if res["failed"] else 0


# --------------------------------------------------------------------------- main


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="downtube-fetch",
        description="Download the videos you selected in DownTube with your own YouTube account and upload them.",
    )
    p.add_argument(
        "--signin",
        action="store_true",
        help="open the DownTube sign-in window (Chrome/Chromium/Edge/Brave) to sign in to YouTube, then exit",
    )
    p.add_argument("--browser-path", metavar="PATH", help="the Chromium-based browser to use for the sign-in window")
    p.add_argument("--cookies", type=Path, metavar="FILE", help="use this cookies.txt file instead of a browser")
    p.add_argument(
        "--browser",
        choices=BROWSERS,
        default=None,
        help=f"read cookies from this browser instead of the sign-in window (default without one: {BROWSER})",
    )
    p.add_argument("--keyring", choices=KEYRINGS, default=KEYRING, help="Linux keyring for Chromium-based browsers")
    p.add_argument(
        "--js-runtime", choices=JS_RUNTIMES, default=JS_RUNTIME, help=f"JavaScript runtime (default {JS_RUNTIME})"
    )
    p.add_argument(
        "--dir", type=Path, default=None, help="working folder (default: downtube-fetch next to this script)"
    )
    p.add_argument("--keep-files", action="store_true", help="keep the downloaded files after uploading")
    p.add_argument("--only", action="append", metavar="VIDEO_ID", help="only this video (repeatable)")
    p.add_argument("--pause", type=float, default=8.0, help="seconds to wait between videos (default 8)")
    p.add_argument("--list", action="store_true", help="show the selected videos and exit")
    p.add_argument("--no-wait", action="store_true", help="do not wait for Enter before closing (Windows)")
    return p.parse_args(argv)


def main(argv: list[str] | None = None, api: Api | None = None) -> int:
    if sys.version_info < (3, 9):  # noqa: UP036 - this file runs on the user's Python, not DownTube's
        print("This script needs Python 3.9 or later.")
        return 2
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")  # type: ignore[union-attr]
        except (AttributeError, ValueError):
            pass
    opts = parse_args(argv)
    if opts.signin:
        return signin_main(opts)
    server = os.environ.get("DOWNTUBE_SERVER") or SERVER
    token = os.environ.get("DOWNTUBE_TOKEN") or TOKEN
    if api is None:
        if not server or not token:
            print("This copy has no DownTube address or token. Download the script from DownTube's Downloads page.")
            return 2
        api = Api(server, token)
    folder = work_folder(opts)
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        print(f"Cannot create the working folder {folder}: {e}")
        return 2
    log = Log(folder / "downtube-fetch.log")
    log.file(f"---- run started (script v{SCRIPT_VERSION}, Python {sys.version.split()[0]}, {sys.platform})")
    profile = folder / SIGNIN_DIR
    res = new_results()
    fatal: Fatal | None = None
    run_cookies = folder / ".cookies-this-run.txt"
    try:
        log(f"DownTube: {api.server}" + (f"   (access expires {EXPIRES})" if EXPIRES else ""))
        batch = api.batch()
        jobs = [j for j in batch.get("jobs", []) if not j.get("done")]
        if opts.only:
            jobs = [j for j in jobs if j["video_id"] in set(opts.only)]
        done = len(batch.get("jobs", [])) - len([j for j in batch.get("jobs", []) if not j.get("done")])
        log(f"{len(jobs)} video(s) to fetch" + (f", {done} already archived" if done else ""))
        if opts.list:
            for j in jobs:
                log(f"  {describe(j)}  (up to {j['max_height']}p, DownTube's error: {j.get('error_code') or '—'})")
            return 0
        if not jobs:
            log("Nothing to do.")
            return 0
        ytdlp = find_ytdlp()
        version = ytdlp_version(ytdlp)
        age = version_age_days(version)
        log(f"yt-dlp {version}" + (f" ({age} days old)" if age is not None else ""))
        if age is not None and age > 30:
            log("  ! yt-dlp is old; YouTube changes often. Update it (yt-dlp -U, or pip install -U yt-dlp).")
        check_ffmpeg()
        js = pick_js_runtime(opts.js_runtime)
        if js != opts.js_runtime:
            log(f"  {opts.js_runtime} not found; using {js}")
            opts.js_runtime = js
        log(f"Cookies: {choose_cookies(opts, profile, run_cookies)}   Working folder: {folder}")
        log("")
        run_batch(api, Runner(api, ytdlp, opts, folder, log), jobs, log, opts.pause, res)
    except Fatal as e:
        fatal = e
    except KeyboardInterrupt:
        log("\nInterrupted.")
        fatal = Fatal("interrupted", "interrupted by you", "Run the script again to continue.")
    finally:
        try:
            run_cookies.unlink()
        except OSError:
            pass
    return summary(res, log, fatal, folder)


def work_folder(opts: argparse.Namespace) -> Path:
    return (opts.dir or Path(__file__).resolve().parent / "downtube-fetch").resolve()


def signin_main(opts: argparse.Namespace) -> int:
    """--signin: needs no DownTube address or token."""
    folder = work_folder(opts)
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        print(f"Cannot create the working folder {folder}: {e}")
        return 2
    log = Log(folder / "downtube-fetch.log")
    log.file(f"---- sign-in (script v{SCRIPT_VERSION}, Python {sys.version.split()[0]}, {sys.platform})")
    try:
        run_signin(find_chromium(opts.browser_path), folder / SIGNIN_DIR, log)
        return 0
    except Fatal as e:
        log(f"STOPPED: {e.message}" + (f"\n→ {e.hint}" if e.hint else ""))
        return 2


def choose_cookies(opts: argparse.Namespace, profile: Path, run_cookies: Path) -> str:
    """Pick the cookie source (file > explicit --browser > sign-in window > default browser) and set it up."""
    if opts.cookies:
        if not opts.cookies.is_file():
            raise Fatal("cookies_file_missing", f"cookies file not found: {opts.cookies}")
        opts.cookie_source, opts.cookie_args = "file", ["--cookies", str(opts.cookies)]
        return f"file {opts.cookies}"
    if opts.browser is None and (profile / "Default").is_dir():
        cookies = read_profile_cookies(find_chromium(opts.browser_path), profile)
        missing = missing_login_cookies(cookies)
        if missing:
            raise Fatal(
                "signin_expired",
                f"the DownTube sign-in window is no longer signed in to YouTube (missing: {', '.join(missing)})",
                SIGNIN_EXPIRED_HINT,
            )
        n = write_cookies_txt(cookies, run_cookies)
        opts.cookie_source, opts.cookie_args = "signin", ["--cookies", str(run_cookies)]
        return f"DownTube sign-in window ({n} YouTube/Google cookies, used for this run only)"
    opts.browser = opts.browser or BROWSER
    opts.cookie_source, opts.cookie_args = "browser", None
    return f"browser {cookies_arg(opts.browser, opts.keyring)}"


def _wait_on_windows(argv: list[str]) -> None:
    """Keep a double-clicked console window open so the summary can be read."""
    if os.name == "nt" and "--no-wait" not in argv and sys.stdin is not None and sys.stdin.isatty():
        try:
            input("\nPress Enter to close.")
        except (EOFError, KeyboardInterrupt):
            pass


if __name__ == "__main__":
    rc = main()
    _wait_on_windows(sys.argv[1:])
    sys.exit(rc)
