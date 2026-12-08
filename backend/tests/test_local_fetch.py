"""0.8.0: batch "download with my account" — script tokens, the script API and the script itself."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from helpers import _reset_in_memory_state, login  # noqa: F401
from sqlalchemy import select
from test_api import seed_video
from test_import import fake_probe

from downtube.db import read_session, write_session
from downtube.downloads import importer
from downtube.downloads import local_fetch_script as script
from downtube.models import AuditEvent, DiscoverySource, DownloadJob, JobStatus, ScriptToken
from downtube.storage import paths


@pytest.fixture(autouse=True)
def _stubs(monkeypatch):
    importer.reset_state()
    monkeypatch.setattr(importer, "probe_file", fake_probe())
    monkeypatch.setattr(importer, "fetch_thumbnail", lambda url, dest: dest.write_bytes(b"jpg") or True)
    monkeypatch.setattr(paths, "has_space_for", lambda root, needed, min_free: True)


def failed(h, vid, code="age_restricted", status=JobStatus.failed):
    seed_video(h.user_id, vid, DiscoverySource.like, duration_s=300, job=status)
    with write_session() as s:
        job = s.scalar(select(DownloadJob).where(DownloadJob.video_id == vid))
        job.error_code, job.error_message = code, "Sign in to confirm your age"
        return job.id


def create(client, h, ids, **kw):
    return client.post("/api/local-fetch/scripts", json={"job_ids": ids, **kw}, headers=h)


def token_of(script_text: str) -> str:
    line = next(ln for ln in script_text.splitlines() if ln.startswith("TOKEN = "))
    return line.split('"')[1]


def bearer(tok: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {tok}"}


# --------------------------------------------------------------------------- page endpoints


def test_create_script_renders_config_and_stores_only_a_hash(client):
    h = login(client)
    a, b = failed(h, "age00000001"), failed(h, "age00000002")
    r = create(client, h, [a, b, a], browser="chrome", keyring="kwallet6", js_runtime="node", expires_hours=2)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["filename"] == "downtube-fetch.py"
    text = body["script"]
    compile(text, "downtube-fetch.py", "exec")  # still valid Python
    from downtube.config import get_config

    assert f'SERVER = "{get_config().base_url.rstrip("/")}"' in text
    assert 'BROWSER = "chrome"' in text and 'KEYRING = "kwallet6"' in text and 'JS_RUNTIME = "node"' in text
    tok = token_of(text)
    assert tok.startswith("dtf_") and len(tok) > 40
    with read_session() as s:
        row = s.scalar(select(ScriptToken))
        assert row.job_ids == [a, b]  # de-duplicated, order kept
        assert tok not in row.token_hash
        assert s.scalar(select(AuditEvent).where(AuditEvent.action == "local_fetch.create")) is not None


def test_create_script_checks_ownership_and_state(client):
    h = login(client)
    a = failed(h, "age00000001")
    done = failed(h, "age00000002", status=JobStatus.completed)
    other = login(client, "second@example.com")
    assert create(client, other, [a]).status_code == 404
    r = create(client, h, [a, done])
    assert r.status_code == 409 and r.json()["error"]["code"] == "not_selectable"
    assert create(client, h, []).status_code == 422
    # CSRF is still required on the page endpoint
    no_csrf = {"Cookie": h["Cookie"]}
    assert client.post("/api/local-fetch/scripts", json={"job_ids": [a]}, headers=no_csrf).status_code == 403


def test_list_and_revoke(client):
    h = login(client)
    a = failed(h, "age00000001")
    sid = create(client, h, [a]).json()["id"]
    runs = client.get("/api/local-fetch/scripts", headers=h).json()
    assert [r["id"] for r in runs] == [sid]
    assert runs[0]["items"][0]["outcome"] == "pending" and runs[0]["expired"] is False
    other = login(client, "second@example.com")
    assert client.delete(f"/api/local-fetch/scripts/{sid}", headers=other).status_code == 404
    assert client.delete(f"/api/local-fetch/scripts/{sid}", headers=h).status_code == 204
    assert client.get("/api/local-fetch/scripts", headers=h).json() == []


# --------------------------------------------------------------------------- script endpoints


def test_batch_requires_a_valid_token(client):
    h = login(client)
    a = failed(h, "age00000001")
    tok = token_of(create(client, h, [a]).json()["script"])
    assert client.get("/api/local-fetch/batch").status_code == 401
    assert client.get("/api/local-fetch/batch", headers={"Cookie": h["Cookie"]}).status_code == 401  # no sessions
    assert client.get("/api/local-fetch/batch", headers=bearer("dtf_wrong")).status_code == 401
    r = client.get("/api/local-fetch/batch", headers=bearer(tok))
    assert r.status_code == 200, r.text
    jobs = r.json()["jobs"]
    assert [(j["job_id"], j["video_id"], j["done"], j["error_code"]) for j in jobs] == [
        (a, "age00000001", False, "age_restricted")
    ]
    with write_session() as s:
        s.scalar(select(ScriptToken)).expires_at = datetime.now(UTC) - timedelta(minutes=1)
    r = client.get("/api/local-fetch/batch", headers=bearer(tok))
    assert r.status_code == 401 and r.json()["error"]["code"] == "token_expired"


def test_revoked_token_stops_working(client):
    h = login(client)
    a = failed(h, "age00000001")
    body = create(client, h, [a]).json()
    tok = token_of(body["script"])
    client.delete(f"/api/local-fetch/scripts/{body['id']}", headers=h)
    assert client.get("/api/local-fetch/batch", headers=bearer(tok)).status_code == 401


def test_upload_through_token_imports_and_records(client, env):
    h = login(client)
    a, b = failed(h, "age00000001"), failed(h, "age00000002")
    outside = failed(h, "age00000003")
    tok = token_of(create(client, h, [a, b]).json()["script"])
    put = lambda jid, vid, data=b"video": client.put(  # noqa: E731
        f"/api/local-fetch/jobs/{jid}/file", params={"filename": f"x [{vid}].mp4"}, content=data, headers=bearer(tok)
    )
    assert put(outside, "age00000003").status_code == 404  # not in this script's selection
    r = put(a, "age00000001")
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "completed" and r.json()["selection"]["origin"] == "script"
    r = put(b, "age00000002", b"junk")
    assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_file"
    r = client.post(
        f"/api/local-fetch/jobs/{b}/result", json={"outcome": "failed", "code": "age_restricted", "message": "m"},
        headers=bearer(tok),
    )  # fmt: skip
    assert r.status_code == 204
    items = {i["job_id"]: i for i in client.get("/api/local-fetch/scripts", headers=h).json()[0]["items"]}
    assert items[a]["outcome"] == "uploaded"
    assert items[b]["outcome"] == "failed" and items[b]["code"] == "age_restricted"
    batch = client.get("/api/local-fetch/batch", headers=bearer(tok)).json()["jobs"]
    assert [j["done"] for j in batch] == [True, False]
    # a second upload for an archived video is reported as such
    r = put(a, "age00000001")
    assert r.status_code == 409 and r.json()["error"]["code"] == "already_archived"


def test_token_of_a_viewer_or_unacknowledged_user_is_refused(client):
    h = login(client)
    a = failed(h, "age00000001")
    tok = token_of(create(client, h, [a]).json()["script"])
    from downtube.models import User

    with write_session() as s:
        s.get(User, h.user_id).acknowledged_terms_at = None
    r = client.get("/api/local-fetch/batch", headers=bearer(tok))
    assert r.status_code == 403 and r.json()["error"]["code"] == "acknowledgement_required"


# --------------------------------------------------------------------------- the script


@pytest.mark.parametrize(
    ("stderr", "code", "kind"),
    [
        ("ERROR: [youtube] x: Sign in to confirm your age. This video may be inappropriate", "age_restricted", "auth"),
        (
            "WARNING: cannot decrypt v11 cookies: no key found\nERROR: [youtube] x: Sign in to confirm your age",
            "cookies_decrypt",
            "fatal",
        ),
        ("ERROR: could not find chrome cookies database in /home/u/.config/chrome", "cookies_not_found", "fatal"),
        ("ERROR: Could not copy Chrome cookie database. See https://...", "cookies_locked", "fatal"),
        ("ERROR: [youtube] x: Sign in to confirm you’re not a bot. Use --cookies-from-browser", "bot_check", "fatal"),
        ("ERROR: [youtube] x: Video unavailable. This video has been removed", "unavailable", "permanent"),
        ("ERROR: [youtube] x: Private video. Sign in if you've been granted access", "private", "permanent"),
        ("ERROR: [youtube] x: Join this channel to get access to members-only content", "members_only", "permanent"),
        ("ERROR: Unable to download webpage: <urlopen error timed out>", "network", "transient"),
        ("ERROR: [youtube] x: Requested format is not available", "format_unavailable", "permanent"),
        ("ERROR: something new", "ytdlp_error", "unknown"),
        (
            "[Cookies] Extracted 0 cookies from firefox\nERROR: [youtube] x: Sign in to confirm your age",
            "cookies_empty",
            "fatal",
        ),
        ("ERROR: could not find safari cookies database", "cookies_not_found", "fatal"),
    ],
)
def test_classify(stderr, code, kind):
    assert script.classify(stderr)[:2] == (code, kind)


def test_find_media_ignores_partial_and_unmerged_files(tmp_path):
    partial = (
        "a [vid00000001].f137.mp4",
        "a [vid00000001].mp4.part",
        "a [vid00000001].temp.mp4",
        "b [other000001].mp4",
    )
    for name in partial:
        (tmp_path / name).write_bytes(b"x")
    assert script.find_media(tmp_path, "vid00000001") is None
    (tmp_path / "a [vid00000001].mp4").write_bytes(b"x")
    assert script.find_media(tmp_path, "vid00000001").name == "a [vid00000001].mp4"


class ClientApi(script.Api):
    """The script's API class, talking to the TestClient instead of the network."""

    def __init__(self, client, tok):
        super().__init__("http://testserver", tok)
        self.client = client

    def request(self, method, path, *, body=None, query=None, timeout=0):
        kw = {"headers": {"Authorization": f"Bearer {self.token}"}, "params": query}
        if isinstance(body, dict):
            kw["json"] = body
        elif body is not None:
            fh, size = body
            kw["content"] = fh.read(size + 1)
        r = self.client.request(method, f"/api{path}", **kw)
        return r.status_code, (r.json() if r.content else None)


@pytest.fixture
def tools(monkeypatch):
    """Stub the local tools; ``outcomes`` maps video id -> list of (exit code, stderr) per attempt."""
    state = SimpleNamespace(outcomes={}, calls=[])
    monkeypatch.setattr(script, "find_ytdlp", lambda: ["yt-dlp"])
    monkeypatch.setattr(script, "ytdlp_version", lambda cmd: "2026.11.23")
    monkeypatch.setattr(script, "check_ffmpeg", lambda: None)
    monkeypatch.setattr(script, "pick_js_runtime", lambda wanted: wanted)
    monkeypatch.setattr(script.time, "sleep", lambda s: None)

    def run(cmd):
        vid = cmd[-1].rsplit("=", 1)[1]
        folder = Path(cmd[cmd.index("-P") + 1])
        state.calls.append(vid)
        plan = state.outcomes.get(vid, [(0, "")])
        code, err = plan.pop(0) if len(plan) > 1 else plan[0]
        if code == 0:
            (folder / f"T [{vid}].mp4").write_bytes(b"video")
        return code, err

    monkeypatch.setattr(script, "run_ytdlp", run)
    return state


def run_script(client, tok, tmp_path, *extra):
    return script.main(["--dir", str(tmp_path / "work"), "--pause", "0", *extra], api=ClientApi(client, tok))


def test_script_end_to_end_uploads_and_retries(client, tmp_path, tools, capsys):
    h = login(client)
    a, b, c = failed(h, "age00000001"), failed(h, "age00000002"), failed(h, "age00000003")
    tok = token_of(create(client, h, [a, b, c]).json()["script"])
    tools.outcomes = {
        "age00000002": [(1, "ERROR: Unable to download webpage: timed out"), (0, "")],
        "age00000003": [(1, "ERROR: [youtube] x: Video unavailable")],
    }
    assert run_script(client, tok, tmp_path) == 1  # one video failed
    out = capsys.readouterr().out
    assert "Uploaded: 2" in out and "Failed: 1" in out and "unavailable" in out
    assert tools.calls == ["age00000001", "age00000002", "age00000002", "age00000003"]
    with read_session() as s:
        assert s.get(DownloadJob, a).status == JobStatus.completed
        assert s.get(DownloadJob, b).status == JobStatus.completed
        assert s.get(DownloadJob, c).status == JobStatus.failed
    assert list((tmp_path / "work").glob("*.mp4")) == []  # uploaded files are removed
    items = {i["job_id"]: i for i in client.get("/api/local-fetch/scripts", headers=h).json()[0]["items"]}
    assert items[c]["outcome"] == "failed" and items[c]["code"] == "unavailable"
    # a second run only retries what is left
    tools.calls.clear()
    tools.outcomes = {}
    assert run_script(client, tok, tmp_path) == 0
    assert tools.calls == ["age00000003"]


def test_script_stops_the_batch_on_a_cookie_problem(client, tmp_path, tools, capsys):
    h = login(client)
    ids = [failed(h, f"age0000000{i}") for i in range(1, 4)]
    tok = token_of(create(client, h, ids).json()["script"])
    tools.outcomes = {"age00000001": [(1, "ERROR: could not find firefox cookies database in /x")]}
    assert run_script(client, tok, tmp_path) == 2
    out = capsys.readouterr().out
    assert "STOPPED" in out and "Not tried: 3" in out
    assert tools.calls == ["age00000001"]


def test_script_stops_after_repeated_sign_in_failures(client, tmp_path, tools, capsys):
    h = login(client)
    ids = [failed(h, f"age0000000{i}") for i in range(1, 6)]
    tok = token_of(create(client, h, ids).json()["script"])
    age = [(1, "ERROR: [youtube] x: Sign in to confirm your age")]
    tools.outcomes = {f"age0000000{i}": list(age) for i in range(1, 6)}
    assert run_script(client, tok, tmp_path) == 2
    out = capsys.readouterr().out
    assert "Failed: 3" in out and "Not tried: 2" in out and "signed-in account" in out


def test_script_reuses_a_file_downloaded_earlier_and_keeps_rejected_files(client, tmp_path, tools, monkeypatch, capsys):
    h = login(client)
    a = failed(h, "age00000001")
    tok = token_of(create(client, h, [a]).json()["script"])
    work = tmp_path / "work"
    work.mkdir()
    (work / "Earlier [age00000001].mp4").write_bytes(b"video")
    monkeypatch.setattr(importer, "probe_file", fake_probe(duration=60.0))  # server rejects: wrong length
    assert run_script(client, tok, tmp_path) == 1
    assert tools.calls == []  # not downloaded again
    assert (work / "Earlier [age00000001].mp4").exists()  # kept for the user to inspect
    assert "duration_mismatch" in capsys.readouterr().out


def test_script_reports_expired_access(client, tmp_path, tools, capsys):
    h = login(client)
    a = failed(h, "age00000001")
    tok = token_of(create(client, h, [a]).json()["script"])
    with write_session() as s:
        s.scalar(select(ScriptToken)).expires_at = datetime.now(UTC) - timedelta(minutes=1)
    assert run_script(client, tok, tmp_path) == 2
    assert "expired" in capsys.readouterr().out


def test_rendered_script_has_no_placeholders_left(client):
    h = login(client)
    a = failed(h, "age00000001")
    text = create(client, h, [a]).json()["script"]
    assert 'TOKEN = ""' not in text and 'SERVER = ""' not in text
