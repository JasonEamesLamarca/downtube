"""0.8.1: the fetch script's sign-in window, cookie sources and fixes from real failed runs."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import socket
import stat
import sys
import threading
from pathlib import Path

import pytest

from downtube.downloads import local_fetch_script as script

# Real output from the two failed runs (2026-12-08), trimmed to the lines that matter.
PC_OUTPUT = "\n".join(
    [
        "WARNING: [youtube] [jsc] Remote components challenge solver script (deno) and NPM package (deno) "
        "were skipped. These may be required to solve JS challenges.",
        "WARNING: [youtube] t9doq0Xi6wI: n challenge solving failed: Some formats may be missing. Ensure you "
        "have a supported JavaScript runtime and challenge solver script distribution installed.",
        "WARNING: Only images are available for download. use --list-formats to see them",
        "ERROR: [youtube] t9doq0Xi6wI: Requested format is not available. Use --list-formats for a list of "
        "available formats",
    ]
)
LINUX_OUTPUT = """\
Extracting cookies from chromium
WARNING: failed to decrypt cookie (AES-CBC) because UTF-8 decoding failed. Possibly the key is wrong?
Extracted 869 cookies from chromium (258 could not be decrypted)
[youtube] t9doq0Xi6wI: This video is age-restricted; some formats may be missing without authentication.
ERROR: [youtube] t9doq0Xi6wI: Sign in to confirm your age. This video may be inappropriate for some users.
"""


# --------------------------------------------------------------------------- classification of the real runs


def test_pc_run_is_a_js_challenge_problem_and_quotes_the_cause():
    code, kind, hint, evidence = script.classify(PC_OUTPUT)
    assert (code, kind) == ("js_challenge", "fatal")
    assert "n challenge solving failed" in evidence
    assert "yt-dlp[default]" in hint


def test_linux_run_is_a_partial_decryption_with_sign_in_advice():
    code, kind, hint, evidence = script.classify(LINUX_OUTPUT)
    assert (code, kind) == ("cookies_decrypt", "fatal")
    assert "258 could not be decrypted" in evidence
    assert "--signin" in hint and "keyring" not in hint


def test_full_decryption_failure_keeps_keyring_advice():
    out = "WARNING: cannot decrypt v11 cookies: no key found\nERROR: [youtube] x: Sign in to confirm your age"
    code, _, hint, evidence = script.classify(out)
    assert code == "cookies_decrypt" and "keyring" in hint and "cannot decrypt v11" in evidence


def test_warning_lines_are_kept_for_the_log():
    assert len(script.warning_lines(PC_OUTPUT)) == 3
    assert script.warning_lines("nothing") == []


# --------------------------------------------------------------------------- websocket client


class FakeDevToolsServer:
    """A tiny websocket server speaking just enough DevTools to test the client."""

    def __init__(self, behaviour: str = "ok") -> None:
        self.behaviour = behaviour
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(1)
        self.port = self.srv.getsockname()[1]
        self.received: list[dict] = []
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _frame(self, opcode: int, payload: bytes, fin: bool = True) -> bytes:
        n = len(payload)
        head = bytes([(0x80 if fin else 0) | opcode])
        if n < 126:
            head += bytes([n])
        elif n < 1 << 16:
            head += bytes([126]) + n.to_bytes(2, "big")
        else:
            head += bytes([127]) + n.to_bytes(8, "big")
        return head + payload

    def _read_frame(self, conn: socket.socket) -> tuple[int, bytes]:
        def need(k: int) -> bytes:
            out = b""
            while len(out) < k:
                chunk = conn.recv(k - len(out))
                if not chunk:
                    raise ConnectionError
                out += chunk
            return out

        b0, b1 = need(2)
        assert b1 & 0x80, "client frames must be masked"
        n = b1 & 0x7F
        if n == 126:
            n = int.from_bytes(need(2), "big")
        elif n == 127:
            n = int.from_bytes(need(8), "big")
        mask = need(4)
        data = bytes(b ^ mask[i % 4] for i, b in enumerate(need(n)))
        return b0 & 0x0F, data

    def _serve(self) -> None:
        conn, _ = self.srv.accept()
        req = b""
        while b"\r\n\r\n" not in req:
            req += conn.recv(4096)
        key = next(
            ln.split(":", 1)[1].strip()
            for ln in req.decode().split("\r\n")
            if ln.lower().startswith("sec-websocket-key")
        )
        accept = base64.b64encode(
            hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()
        ).decode()
        if self.behaviour == "refuse":
            conn.sendall(b"HTTP/1.1 403 Forbidden\r\n\r\n")
            conn.close()
            return
        if self.behaviour == "bad_accept":
            accept = "wrong"
        conn.sendall(
            (
                "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
            ).encode()
        )
        try:
            while True:
                op, data = self._read_frame(conn)
                if op == 0x8:
                    break
                if op == 0xA:
                    continue
                msg = json.loads(data)
                self.received.append(msg)
                if self.behaviour == "close_mid_call":
                    conn.sendall(self._frame(0x8, b""))
                    break
                # an unrelated event first, then a ping, then the reply split into two fragments
                conn.sendall(self._frame(0x1, json.dumps({"method": "Target.targetCreated", "params": {}}).encode()))
                conn.sendall(self._frame(0x9, b"hi"))
                big = [{"name": f"c{i}", "value": "x" * 300, "domain": ".youtube.com"} for i in range(400)]
                body = json.dumps({"id": msg["id"], "result": {"cookies": big, "echo": msg["params"]}}).encode()
                conn.sendall(self._frame(0x1, body[:1000], fin=False) + self._frame(0x0, body[1000:]))
        except ConnectionError:
            pass
        finally:
            conn.close()


def test_devtools_client_handles_events_pings_fragments_and_large_messages():
    srv = FakeDevToolsServer()
    dt = script.DevTools(f"ws://127.0.0.1:{srv.port}/devtools/browser/x")
    big_params = {"blob": "é" * 70000}  # forces a 64-bit length frame from the client
    res = dt.call("Storage.getCookies", big_params)
    assert len(res["cookies"]) == 400 and res["echo"] == big_params  # reply > 64 KiB, fragmented
    res2 = dt.call("Browser.version")
    assert len(res2["cookies"]) == 400
    dt.close()
    assert [m["id"] for m in srv.received] == [1, 2]


@pytest.mark.parametrize("behaviour", ["refuse", "bad_accept"])
def test_websocket_handshake_failures_raise(behaviour):
    srv = FakeDevToolsServer(behaviour)
    with pytest.raises(ConnectionError):
        script.WebSocket(f"ws://127.0.0.1:{srv.port}/x", timeout=5)


def test_websocket_closed_by_browser_raises():
    srv = FakeDevToolsServer("close_mid_call")
    dt = script.DevTools(f"ws://127.0.0.1:{srv.port}/x")
    with pytest.raises(ConnectionError):
        dt.call("Storage.getCookies")


def test_websocket_refuses_non_local_urls():
    for url in ("ws://example.com:9222/x", "wss://127.0.0.1:9222/x", "http://127.0.0.1/x"):
        with pytest.raises(ValueError):
            script.WebSocket(url)


# --------------------------------------------------------------------------- cookies


def cookie(name, domain=".youtube.com", value="v", **kw):
    return {"name": name, "domain": domain, "value": value, "path": "/", "secure": True, "expires": 2000000000.5, **kw}


# The cookie names left in the real sign-in profile after Google revoked the session (2026-12-08).
REVOKED = [
    ("PREF", ".youtube.com"),
    ("VISITOR_PRIVACY_METADATA", ".youtube.com"),
    ("__Secure-1PSIDTS", ".youtube.com"),
    ("__Secure-3PAPISID", ".youtube.com"),
    ("__Secure-3PSID", ".youtube.com"),
    ("__Secure-3PSIDCC", ".youtube.com"),
    ("__Secure-3PSIDTS", ".youtube.com"),
    ("__Secure-YEC", ".youtube.com"),
    ("__Secure-ENID", ".google.com"),
    ("ACCOUNT_CHOOSER", "accounts.google.com"),
    ("__Host-GAPS", "accounts.google.com"),
]


def test_a_revoked_session_is_not_signed_in():
    left = [cookie(n, domain=d) for n, d in REVOKED]
    assert not script.signed_in(left)
    assert script.missing_login_cookies(left) == ["SID or __Secure-1PSID", "SAPISID or __Secure-1PAPISID"]


def test_signed_in_needs_first_party_session_cookies_on_youtube():
    google_only = [cookie("YSC"), cookie("SAPISID", domain=".google.com"), cookie("SID", domain=".google.com")]
    assert not script.signed_in(google_only)
    assert not script.signed_in([cookie("SAPISID")])  # half a session
    assert script.signed_in([cookie("__Secure-1PSID"), cookie("SAPISID")])
    assert script.signed_in([cookie("SID"), cookie("__Secure-1PAPISID")])


def test_cookies_txt_keeps_only_youtube_and_google_and_is_private(tmp_path):
    cookies = [
        cookie("SAPISID"),
        cookie("SID", domain=".google.com"),
        cookie("HSID", domain="accounts.google.com", expires=-1),
        cookie("tracker", domain=".doubleclick.net"),
        cookie("evil", domain=".notyoutube.com"),
        cookie("bad", value="a\tb"),
    ]
    out = tmp_path / "c.txt"
    assert script.write_cookies_txt(cookies, out) == 3
    lines = out.read_text().splitlines()
    assert lines[0] == "# Netscape HTTP Cookie File"
    rows = [ln.split("\t") for ln in lines if ln and not ln.startswith("#")]
    assert [r[5] for r in rows] == ["SAPISID", "SID", "HSID"]
    assert rows[0] == [".youtube.com", "TRUE", "/", "TRUE", "2000000000", "SAPISID", "v"]
    assert rows[2][1] == "FALSE" and rows[2][4] == "0"  # host-only, session cookie
    if os.name != "nt":
        assert stat.S_IMODE(out.stat().st_mode) == 0o600


def opts(*argv):
    return script.parse_args(list(argv))


def test_cookie_source_file_then_browser_then_signin_window(tmp_path, monkeypatch):
    profile = tmp_path / "signin-profile"
    run = tmp_path / ".run.txt"
    f = tmp_path / "mine.txt"
    f.write_text("# Netscape HTTP Cookie File\n")
    o = opts("--cookies", str(f))
    assert script.choose_cookies(o, profile, run).startswith("file") and o.cookie_args == ["--cookies", str(f)]
    with pytest.raises(script.Fatal) as e:
        script.choose_cookies(opts("--cookies", str(tmp_path / "missing.txt")), profile, run)
    assert e.value.code == "cookies_file_missing"
    # no sign-in window: the default browser
    o = opts()
    assert script.choose_cookies(o, profile, run) == f"browser {script.BROWSER}" and o.cookie_args is None
    # a sign-in window exists: used unless --browser is given
    (profile / "Default").mkdir(parents=True)
    monkeypatch.setattr(script, "find_chromium", lambda override=None: "chromium")
    monkeypatch.setattr(
        script, "read_profile_cookies", lambda exe, prof: [cookie("SAPISID"), cookie("SID"), cookie("YSC")]
    )
    o = opts()
    assert "sign-in window (3" in script.choose_cookies(o, profile, run)
    assert o.cookie_source == "signin" and o.cookie_args == ["--cookies", str(run)] and run.exists()
    o = opts("--browser", "chromium")
    assert script.choose_cookies(o, profile, run) == "browser chromium"
    # signed out since: stop with the --signin advice
    monkeypatch.setattr(script, "read_profile_cookies", lambda exe, prof: [cookie("YSC")])
    with pytest.raises(script.Fatal) as e:
        script.choose_cookies(opts(), profile, run)
    assert e.value.code == "signin_expired" and "--signin" in e.value.hint and "missing: SID" in e.value.message


def test_ytdlp_command_uses_the_chosen_cookie_source(tmp_path):
    o = opts()
    o.cookie_args = ["--cookies", "/x/c.txt"]
    cmd = script.ytdlp_command(["yt-dlp"], "vid00000001", 1080, o, tmp_path)
    assert cmd[1:3] == ["--cookies", "/x/c.txt"] and "--cookies-from-browser" not in cmd
    o = opts("--browser", "chromium", "--keyring", "gnomekeyring")
    cmd = script.ytdlp_command(["yt-dlp"], "vid00000001", 1080, o, tmp_path)
    assert cmd[1:3] == ["--cookies-from-browser", "chromium+gnomekeyring"]


# --------------------------------------------------------------------------- sign-in flow


class FakeProc:
    def __init__(self, wait_s=0.0, code=0):
        self.wait_s, self.returncode = wait_s, code

    def wait(self, timeout=None):
        if timeout is not None and self.wait_s > timeout:
            raise script.subprocess.TimeoutExpired("browser", timeout)
        return self.returncode

    def poll(self):
        return self.returncode

    def terminate(self):
        pass

    def kill(self):
        pass


def fake_clock(monkeypatch, elapsed):
    ticks = iter([0.0, elapsed])
    monkeypatch.setattr(script.time, "monotonic", lambda: next(ticks))


def test_signin_success(tmp_path, monkeypatch):
    launched = []
    monkeypatch.setattr(script.subprocess, "Popen", lambda args, **kw: launched.append(args) or FakeProc())
    monkeypatch.setattr(script, "read_profile_cookies", lambda exe, prof: [cookie("SAPISID"), cookie("__Secure-1PSID")])
    fake_clock(monkeypatch, 60)
    script.run_signin("chromium", tmp_path / "p", script.Log(None))
    args = launched[0]
    assert f"--user-data-dir={tmp_path / 'p'}" in args and args[-1] == "https://www.youtube.com/"
    assert not any(a.startswith("--remote-debugging") or a.startswith("--headless") for a in args)  # a plain window


def test_signin_window_closed_without_signing_in(tmp_path, monkeypatch):
    monkeypatch.setattr(script.subprocess, "Popen", lambda args, **kw: FakeProc())
    monkeypatch.setattr(script, "read_profile_cookies", lambda exe, prof: [cookie("YSC")])
    fake_clock(monkeypatch, 60)
    with pytest.raises(script.Fatal) as e:
        script.run_signin("chromium", tmp_path / "p", script.Log(None))
    assert e.value.code == "signin_not_done"


def test_signin_browser_returns_at_once_means_a_window_is_already_open(tmp_path, monkeypatch):
    monkeypatch.setattr(script.subprocess, "Popen", lambda args, **kw: FakeProc())
    fake_clock(monkeypatch, 0.5)
    with pytest.raises(script.Fatal) as e:
        script.run_signin("chromium", tmp_path / "p", script.Log(None))
    assert e.value.code == "signin_window_open"


def test_signin_times_out(tmp_path, monkeypatch):
    monkeypatch.setattr(script.subprocess, "Popen", lambda args, **kw: FakeProc(wait_s=10_000))
    with pytest.raises(script.Fatal) as e:
        script.run_signin("chromium", tmp_path / "p", script.Log(None), timeout=5)
    assert e.value.code == "signin_timeout"


def test_reading_an_unset_profile_says_run_signin(tmp_path):
    with pytest.raises(script.Fatal) as e:
        script.read_profile_cookies("chromium", tmp_path / "nope")
    assert e.value.code == "signin_missing"


def test_find_chromium_override_and_missing(tmp_path, monkeypatch):
    exe = tmp_path / "chrome"
    exe.write_text("")
    assert script.find_chromium(str(exe)) == str(exe)
    with pytest.raises(script.Fatal):
        script.find_chromium(str(tmp_path / "nope"))
    monkeypatch.setattr(script, "chromium_candidates", lambda: [])
    with pytest.raises(script.Fatal) as e:
        script.find_chromium()
    assert e.value.code == "browser_missing"


def test_both_launches_share_cookie_storage_flags(monkeypatch):
    for plat, flag in (("linux", "--password-store=basic"), ("darwin", "--use-mock-keychain")):
        monkeypatch.setattr(script.sys, "platform", plat)
        assert flag in script._base_args("x", Path("/p"))


# --------------------------------------------------------------------------- batch: new early stops


class StubApi:
    server = "http://test"

    def __init__(self):
        self.reports = []

    def report(self, job_id, outcome, code, message):
        self.reports.append((job_id, code))


def runner_with(tmp_path, outputs, *argv):
    o = opts(*argv)
    o.cookie_source = "browser"
    log = script.Log(tmp_path / "log.txt")
    r = script.Runner(StubApi(), ["yt-dlp"], o, tmp_path, log)
    r.sleep = lambda s: None
    seq = iter(outputs)
    return r, log, (lambda cmd: next(seq))


JOBS = [{"job_id": i, "video_id": f"vid0000000{i}", "max_height": 1080, "title": f"T{i}"} for i in range(1, 6)]


def test_three_format_failures_in_a_row_stop_the_batch(tmp_path, monkeypatch):
    fmt = (1, "ERROR: [youtube] x: Requested format is not available")
    r, log, run = runner_with(tmp_path, [fmt] * 5)
    monkeypatch.setattr(script, "run_ytdlp", run)
    res = script.new_results()
    with pytest.raises(script.Fatal) as e:
        script.run_batch(r.api, r, JOBS, log, 0, res)
    assert e.value.code == "no_formats" and len(res["failed"]) == 3 and len(res["not_tried"]) == 2


def test_js_challenge_stops_at_the_first_video_and_logs_warnings(tmp_path, monkeypatch):
    r, log, run = runner_with(tmp_path, [(1, PC_OUTPUT)])
    monkeypatch.setattr(script, "run_ytdlp", run)
    res = script.new_results()
    with pytest.raises(script.Fatal) as e:
        script.run_batch(r.api, r, JOBS, log, 0, res)
    assert e.value.code == "js_challenge" and "n challenge solving failed" in e.value.message
    assert len(res["not_tried"]) == 5
    assert "yt-dlp WARNING: Only images are available" in (tmp_path / "log.txt").read_text()


def test_interrupt_lists_the_videos_not_tried(tmp_path, monkeypatch):
    outputs = iter([(0, "")])

    def run(cmd):
        vid = cmd[-1].rsplit("=", 1)[1]
        try:
            code, err = next(outputs)
        except StopIteration:
            raise KeyboardInterrupt from None
        (tmp_path / f"T [{vid}].mp4").write_bytes(b"v")
        return code, err

    r, log, _ = runner_with(tmp_path, [])
    monkeypatch.setattr(script, "run_ytdlp", run)
    r.upload = lambda job, path: "uploaded"
    res = script.new_results()
    with pytest.raises(KeyboardInterrupt):
        script.run_batch(r.api, r, JOBS, log, 0, res)
    assert len(res["uploaded"]) == 1 and [j["job_id"] for j in res["not_tried"]] == [2, 3, 4, 5]


def test_sign_in_failures_with_the_signin_window_advise_signin(tmp_path, monkeypatch):
    age = (1, "ERROR: [youtube] x: Sign in to confirm your age")
    r, log, run = runner_with(tmp_path, [age] * 5)
    r.opts.cookie_source = "signin"
    monkeypatch.setattr(script, "run_ytdlp", run)
    with pytest.raises(script.Fatal) as e:
        script.run_batch(r.api, r, JOBS, log, 0, script.new_results())
    assert e.value.code == "signin_not_working" and "--signin" in e.value.hint


# --------------------------------------------------------------------------- the real browser (local only)


@pytest.mark.integration
@pytest.mark.skipif(not sys.platform.startswith("linux") or not shutil.which("chromium"), reason="needs Chromium")
def test_real_chromium_profile_cookies_survive_a_relaunch(tmp_path):
    """Visible-style launch writes a cookie; the background launch the script uses reads it back."""
    exe = script.find_chromium()
    profile = tmp_path / "p"
    profile.mkdir()
    proc = script.subprocess.Popen(
        [*script._base_args(exe, profile), "--headless=new", "--remote-debugging-port=0", "about:blank"],
        stdout=script.subprocess.DEVNULL,
        stderr=script.subprocess.DEVNULL,
    )
    dt = script.DevTools(script._wait_devtools(profile, proc, 30))
    base = {"value": "test", "domain": ".youtube.com", "path": "/", "secure": True, "expires": 4000000000}
    dt.call("Storage.setCookies", {"cookies": [{**base, "name": "SAPISID"}, {**base, "name": "SID"}]})
    dt.call("Browser.close")
    dt.close()
    proc.wait(15)
    got = script.read_profile_cookies(exe, profile)  # default: about:blank, never YouTube
    assert script.signed_in(got)
    assert any(c["name"] == "SAPISID" and c["value"] == "test" for c in got)


def test_log_file_is_written_even_when_the_console_is_gone(tmp_path, monkeypatch):
    def broken_print(*a, **kw):
        raise BrokenPipeError

    monkeypatch.setattr("builtins.print", broken_print)
    log = script.Log(tmp_path / "l.txt")
    log("STOPPED: something")
    assert "STOPPED: something" in (tmp_path / "l.txt").read_text()


def test_background_read_never_opens_youtube(tmp_path, monkeypatch):
    (tmp_path / "p" / "Default").mkdir(parents=True)
    launched = []

    def popen(args, **kw):
        launched.append(args)
        raise script.Fatal("stop", "stop")

    monkeypatch.setattr(script.subprocess, "Popen", popen)
    with pytest.raises(script.Fatal):
        script.read_profile_cookies("chromium", tmp_path / "p")
    assert launched[0][-1] == "about:blank" and not any("youtube" in a for a in launched[0])


def test_signin_needs_no_server_or_token(tmp_path, monkeypatch):
    monkeypatch.delenv("DOWNTUBE_SERVER", raising=False)
    monkeypatch.delenv("DOWNTUBE_TOKEN", raising=False)
    called = []
    monkeypatch.setattr(script, "find_chromium", lambda override=None: "chromium")
    monkeypatch.setattr(script, "run_signin", lambda exe, prof, log: called.append(prof))
    assert script.main(["--signin", "--dir", str(tmp_path)]) == 0
    assert called == [tmp_path.resolve() / "signin-profile"]


# Real output from the laptop run with Node (2026-12-08), trimmed.
NODE_CRASH = "\n".join(
    [
        "[youtube] [jsc:node] Solving JS challenges using node",
        'WARNING: [youtube] [jsc] Error solving n challenge request using "node" provider: Error running node '
        "process (returncode: 1): <anonymous_script>:4254",
        "TypeError: a.addOnDisposeCallback is not a function",
        "WARNING: [youtube] t9doq0Xi6wI: n challenge solving failed: Some formats may be missing.",
        "WARNING: Only images are available for download. use --list-formats to see them",
        "ERROR: [youtube] t9doq0Xi6wI: Requested format is not available.",
    ]
)


def test_solver_crash_advises_deno_and_update():
    code, kind, hint, evidence = script.classify(NODE_CRASH)
    assert (code, kind) == ("js_challenge", "fatal")
    assert "crashed under node" in hint and "Deno" in hint and "yt-dlp -U" in hint
    assert 'using "node" provider' in evidence


def test_upload_progress_prints_100_once(capsys):
    import io

    data = io.BytesIO(b"x" * 1000)
    p = script._Progress(data, 1000)
    while p.read(300):
        pass
    p.read(300)  # extra reads at the end, as http.client does
    assert capsys.readouterr().out.count("100%") == 1
