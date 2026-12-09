"""0.7.0: sharing (video → channel → global default), the Shared section, viewers, user management."""

from __future__ import annotations

from helpers import _reset_in_memory_state, login  # noqa: F401
from sqlalchemy import select
from test_api import seed_channel
from test_manage import archived

from downtube.db import read_session, write_session
from downtube.models import AuditEvent, DiscoverySource, Setting, User, UserStatus, WebSession


def set_setting(key, value):
    with write_session() as s:
        row = s.get(Setting, key)
        if row is None:
            s.add(Setting(key=key, value=value))
        else:
            row.value = value


def shared_ids(client, h, **params):
    r = client.get("/api/shared", headers=h, params=params)
    assert r.status_code == 200, r.text
    return sorted(i["video_id"] for i in r.json()["items"])


def test_inheritance_video_channel_default(client, env):
    owner = login(client)
    viewer = login(client, "viewer@example.com", with_account=False)
    seed_channel(owner.user_id, "UCa")
    archived(env, owner, "vidaaaaaaa1", DiscoverySource.subscription)
    archived(env, owner, "vidaaaaaaa2", DiscoverySource.subscription)
    assert client.get("/api/auth/me", headers=viewer).json()["role"] == "viewer"
    assert shared_ids(client, viewer) == []  # default: nothing shared

    # sharing the subscription shares every video that inherits
    r = client.put("/api/subscriptions/UCa/sharing", headers=owner, json={"shared": True})
    assert r.status_code == 200 and r.json()["shared"] is True and r.json()["shared_effective"] is True
    assert shared_ids(client, viewer) == ["vidaaaaaaa1", "vidaaaaaaa2"]

    # a video can be removed explicitly and keeps that choice
    r = client.put("/api/library/vidaaaaaaa2/sharing", headers=owner, json={"shared": False})
    assert r.status_code == 200
    assert shared_ids(client, viewer) == ["vidaaaaaaa1"]
    items = {i["video_id"]: i for i in client.get("/api/library", headers=owner).json()["items"]}
    assert items["vidaaaaaaa1"]["shared"] is True and items["vidaaaaaaa1"]["shared_origin"] == "channel"
    assert items["vidaaaaaaa2"]["shared"] is False and items["vidaaaaaaa2"]["shared_override"] is False
    assert items["vidaaaaaaa2"]["shared_origin"] == "video"
    lib = client.get("/api/library", headers=owner, params={"shared": "true"}).json()["items"]
    assert [i["video_id"] for i in lib] == ["vidaaaaaaa1"]

    # channel back to the global default (off): only explicit choices remain
    client.put("/api/subscriptions/UCa/sharing", headers=owner, json={"shared": None})
    client.put("/api/library/vidaaaaaaa2/sharing", headers=owner, json={"shared": True})
    assert shared_ids(client, viewer) == ["vidaaaaaaa2"]

    # global default on: inheriting videos are shared
    set_setting("share_by_default", True)
    assert shared_ids(client, viewer) == ["vidaaaaaaa1", "vidaaaaaaa2"]
    assert client.get("/api/subscriptions", headers=owner).json()["items"][0]["shared_effective"] is True
    with read_session() as s:
        assert s.scalar(select(AuditEvent).where(AuditEvent.action == "library.sharing")) is not None


def test_shared_listing_hides_paths_and_filters(client, env):
    owner = login(client)
    viewer = login(client, "viewer@example.com", with_account=False)
    archived(env, owner, "vidbbbbbbb1")
    set_setting("share_by_default", True)
    body = client.get("/api/shared", headers=viewer).json()
    item = body["items"][0]
    assert body["total"] == 1 and "rel_path" not in item and "sources" not in item
    assert item["thumbnail_url"] == "/api/shared/vidbbbbbbb1/thumbnail"
    assert client.get("/api/shared", headers=viewer, params={"q": "nomatch"}).json()["total"] == 0
    ch = client.get("/api/shared/channels", headers=viewer).json()
    assert ch == [{"channel_id": "UCa", "title": "UCa", "count": 1}]
    r = client.get("/api/shared/vidbbbbbbb1/stream", headers=viewer)
    assert r.status_code == 200 and r.content == b"video"
    assert client.get("/api/shared/vidbbbbbbb1/thumbnail", headers=viewer).status_code == 200
    # unshared → gone, also for direct stream URLs
    client.put("/api/library/vidbbbbbbb1/sharing", headers=owner, json={"shared": False})
    assert client.get("/api/shared/vidbbbbbbb1/stream", headers=viewer).status_code == 404


def test_viewers_are_refused_everywhere_else(client, env):
    owner = login(client)
    viewer = login(client, "viewer@example.com", with_account=False)
    archived(env, owner, "vidccccccc1")
    for method, path in [
        ("get", "/api/library"),
        ("get", "/api/library/vidccccccc1/stream"),
        ("get", "/api/dashboard"),
        ("get", "/api/subscriptions"),
        ("get", "/api/downloads"),
        ("get", "/api/settings"),
        ("get", "/api/users"),
        ("put", "/api/library/vidccccccc1/sharing"),
        ("get", "/api/docs"),
    ]:
        kw = {"json": {"shared": True}} if method == "put" else {}
        r = getattr(client, method)(path, headers=viewer, **kw)
        assert r.status_code == 403, (path, r.status_code)
    # a member that does not have the video cannot change its sharing
    other = login(client, "second@example.com", admin=False)
    assert client.put("/api/library/vidccccccc1/sharing", headers=other, json={"shared": True}).status_code == 404


def test_user_management(client):
    admin = login(client)
    member = login(client, "second@example.com", admin=False)
    viewer = login(client, "viewer@example.com", with_account=False)
    assert client.get("/api/users", headers=member).status_code == 403  # members are not admins

    users = {u["email"]: u for u in client.get("/api/users", headers=admin).json()}
    assert users["owner@example.com"]["role"] == "admin"
    assert users["second@example.com"]["role"] == "member"
    assert users["viewer@example.com"]["role"] == "viewer" and users["viewer@example.com"]["active_sessions"] == 1

    # members are managed through the allowlist, not here
    r = client.put(f"/api/users/{member.user_id}/status", headers=admin, json={"status": "blocked"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "member_account"

    # blocking ends the viewer's sessions
    r = client.put(f"/api/users/{viewer.user_id}/status", headers=admin, json={"status": "blocked"})
    assert r.status_code == 200 and r.json()["status"] == "blocked" and r.json()["active_sessions"] == 0
    assert client.get("/api/auth/me", headers=viewer).status_code == 401

    acts = client.get("/api/users/activity", headers=admin).json()
    assert acts[0]["action"] == "user.status" and acts[0]["email"] == "viewer@example.com"
    assert "active → blocked" in acts[0]["note"]

    r = client.delete(f"/api/users/{viewer.user_id}", headers=admin)
    assert r.status_code == 204
    with read_session() as s:
        assert s.get(User, viewer.user_id) is None
        assert s.scalar(select(WebSession).where(WebSession.user_id == viewer.user_id)) is None


def test_pending_viewer_approval(client):
    admin = login(client)
    viewer = login(client, "viewer@example.com", with_account=False)
    with write_session() as s:
        s.get(User, viewer.user_id).status = UserStatus.pending
    me = client.get("/api/auth/me", headers=viewer).json()
    assert me["role"] == "viewer" and me["status"] == "pending"
    assert client.get("/api/shared", headers=viewer).status_code == 403
    users = client.get("/api/users", headers=admin).json()
    assert users[0]["email"] == "viewer@example.com"  # pending accounts are listed first
    assert client.get("/api/users/summary", headers=admin).json() == {"pending": 1}
    assert client.get("/api/users/summary", headers=viewer).status_code == 403
    client.put(f"/api/users/{viewer.user_id}/status", headers=admin, json={"status": "active"})
    assert client.get("/api/shared", headers=viewer).status_code == 200
    assert client.get("/api/users/summary", headers=admin).json() == {"pending": 0}
    assert client.get("/api/users/activity", headers=admin).json()[0]["note"] == "approved by owner@example.com"


def test_rejecting_a_sign_up_blocks_it(client):
    admin = login(client)
    viewer = login(client, "viewer@example.com", with_account=False)
    with write_session() as s:
        s.get(User, viewer.user_id).status = UserStatus.pending
    r = client.put(f"/api/users/{viewer.user_id}/status", headers=admin, json={"status": "blocked"})
    assert r.json()["status"] == "blocked"
    assert client.get("/api/auth/me", headers=viewer).status_code == 401  # signed out
    assert client.get("/api/users/activity", headers=admin).json()[0]["note"] == "rejected by owner@example.com"


def test_default_is_approval(client):
    admin = login(client)
    assert client.get("/api/settings", headers=admin).json()["viewer_signup"] == "approval"


def test_settings_validate_viewer_signup(client):
    admin = login(client)
    r = client.put("/api/settings", headers=admin, json={"viewer_signup": "approval", "share_by_default": True})
    assert r.status_code == 200
    assert r.json()["viewer_signup"] == "approval" and r.json()["share_by_default"] is True
    assert client.put("/api/settings", headers=admin, json={"viewer_signup": "everyone"}).status_code == 422


# --------------------------------------------------------------------------- permanent deletion


def test_purge_video_removes_files_and_every_record(client, env):
    import respx

    from downtube.models import DownloadJob, JobStatus, MediaFile, Video, VideoExclusion, VideoSource

    admin = login(client)
    member = login(client, "second@example.com", admin=False)
    f = archived(env, admin, "vidpurge0001")
    with write_session() as s:
        s.add(VideoSource(user_id=member.user_id, video_id="vidpurge0001", source=DiscoverySource.manual))
        s.add(VideoExclusion(user_id=member.user_id, video_id="vidpurge0001"))
        s.add(DownloadJob(video_id="vidpurge0001", user_id=admin.user_id, status=JobStatus.completed))
    assert client.post("/api/library/vidpurge0001/purge", headers=member).status_code == 403  # admins only
    with respx.mock(assert_all_called=False):  # remove_like defaults to false: YouTube is not called
        r = client.post("/api/library/vidpurge0001/purge", headers=admin)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["records"] == {"jobs": 1, "media_files": 1, "sources": 2, "exclusions": 1, "tags": 0}
    assert len(body["deleted_files"]) == 3 and not f.exists() and not f.with_suffix(".nfo").exists()
    assert "still liked" in body["warnings"][0]
    with read_session() as s:
        for model in (VideoSource, VideoExclusion, DownloadJob, MediaFile):
            assert s.scalar(select(model).where(model.video_id == "vidpurge0001")) is None
        assert s.get(Video, "vidpurge0001") is None
        assert s.scalar(select(AuditEvent).where(AuditEvent.action == "library.purge")) is not None
    assert client.post("/api/library/vidpurge0001/purge", headers=admin).status_code == 404


def test_purge_refuses_a_running_download(client, env):
    from downtube.models import DownloadJob, JobStatus

    admin = login(client)
    archived(env, admin, "vidpurge0002")
    with write_session() as s:
        s.add(DownloadJob(video_id="vidpurge0002", user_id=admin.user_id, status=JobStatus.running))
    r = client.post("/api/library/vidpurge0002/purge", headers=admin)
    assert r.status_code == 409 and r.json()["error"]["code"] == "job_running"


def test_delete_member_revokes_token_and_forces_new_registration(client, env):
    import respx

    from downtube.models import GoogleAccount, Subscription

    admin = login(client)
    member = login(client, "second@example.com", admin=False)
    seed_channel(member.user_id, "UCm")
    archived(env, member, "vidmember001")
    client.get("/api/auth/me", headers=member)
    with write_session() as s:
        audit_row = AuditEvent(user_id=member.user_id, action="login", ip="1.2.3.4", detail={"email": member.email})
        s.add(audit_row)
    assert client.delete(f"/api/users/{admin.user_id}", headers=admin).status_code == 409  # never yourself
    with respx.mock(assert_all_called=False) as r:
        revoke = r.post("https://oauth2.googleapis.com/revoke").respond(200)
        assert client.delete(f"/api/users/{member.user_id}", headers=admin).status_code == 204
    assert revoke.called
    assert client.get("/api/auth/me", headers=member).status_code == 401
    with read_session() as s:
        assert s.get(User, member.user_id) is None
        assert s.scalar(select(GoogleAccount).where(GoogleAccount.user_id == member.user_id)) is None
        assert s.scalar(select(Subscription).where(Subscription.user_id == member.user_id)) is None
        assert s.scalar(select(AuditEvent).where(AuditEvent.ip == "1.2.3.4")) is None  # their sign-in log is gone
        ev = s.scalar(select(AuditEvent).where(AuditEvent.action == "user.delete"))
        assert ev.detail["member"] is True and ev.detail["google_token_revoked"] is True
    assert (env["archive"] / "Alpha").exists()  # archived files are never deleted


def test_deleted_viewer_signs_up_again_as_a_new_request(client):
    admin = login(client)
    viewer = login(client, "viewer@example.com", with_account=False)
    assert client.delete(f"/api/users/{viewer.user_id}", headers=admin).status_code == 204
    with read_session() as s:
        assert s.scalar(select(User).where(User.email == "viewer@example.com")) is None
