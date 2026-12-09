"""0.9.0: delete downloads in bulk, the account's own channel, admin actions in Shared, video tags."""

from __future__ import annotations

from helpers import _reset_in_memory_state, fake_yt, login  # noqa: F401
from sqlalchemy import select
from test_api import seed_video
from test_manage import archived
from test_sharing import set_setting, shared_ids

from downtube.db import read_session, write_session
from downtube.models import (
    AuditEvent,
    DiscoverySource,
    DownloadJob,
    JobStatus,
    MediaFile,
    Subscription,
    Tag,
    VideoExclusion,
    VideoSource,
    VideoTag,
)
from downtube.sync.subscriptions import sync_subscriptions


def job_id(vid: str) -> int:
    with read_session() as s:
        return s.scalar(select(DownloadJob.id).where(DownloadJob.video_id == vid))


# --------------------------------------------------------------------------- delete downloads


def test_delete_downloads_by_status_with_exclusion(client, env):
    h = login(client)
    statuses = {
        "vidfail0001": JobStatus.failed,
        "vidcanc0001": JobStatus.cancelled,
        "vidqueu0001": JobStatus.queued,
        "vidunsp0001": JobStatus.unsupported,
        "vidrunn0001": JobStatus.running,
        "viddone0001": JobStatus.completed,
    }
    for vid, st in statuses.items():
        seed_video(h.user_id, vid, DiscoverySource.subscription, job=st)
    ids = {v: job_id(v) for v in statuses}
    gone = ("vidfail0001", "vidcanc0001", "vidqueu0001", "vidunsp0001")
    r = client.post("/api/downloads/delete", headers=h, json={"job_ids": [*ids.values(), 99999]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert sorted(body["deleted"]) == sorted(ids[v] for v in gone)
    assert body["excluded"] == 4
    assert body["skipped"] == {
        str(ids["vidrunn0001"]): "running; cancel it first",
        str(ids["viddone0001"]): "completed downloads are kept",
        "99999": "not found",
    }
    with read_session() as s:
        left = {j.video_id for j in s.scalars(select(DownloadJob))}
        excluded = set(s.scalars(select(VideoExclusion.video_id).where(VideoExclusion.user_id == h.user_id)))
        assert s.scalar(select(AuditEvent).where(AuditEvent.action == "downloads.delete")) is not None
    assert left == {"vidrunn0001", "viddone0001"}
    assert excluded == {"vidfail0001", "vidcanc0001", "vidqueu0001", "vidunsp0001"}
    counts = client.get("/api/downloads/counts", headers=h).json()
    assert counts["failed"] == counts["queued"] == counts["cancelled"] == counts["unsupported"] == 0


def test_delete_downloads_without_exclusion_and_scoping(client, env):
    owner = login(client)
    other = login(client, "second@example.com", admin=False)
    seed_video(owner.user_id, "vidmine0001", job=JobStatus.failed)
    seed_video(owner.user_id, "vidboth0001", job=JobStatus.queued)
    with write_session() as s:  # the second user also wants this video
        s.add(VideoSource(user_id=other.user_id, video_id="vidboth0001", source=DiscoverySource.like))
    mine, both = job_id("vidmine0001"), job_id("vidboth0001")
    # someone who does not have the video cannot see or delete its download
    r = client.post("/api/downloads/delete", headers=other, json={"job_ids": [mine]})
    assert r.json() == {"deleted": [], "excluded": 0, "skipped": {str(mine): "not found"}}
    r = client.post("/api/downloads/delete", headers=owner, json={"job_ids": [mine, both], "exclude": False})
    assert r.json()["deleted"] == [mine] and r.json()["excluded"] == 0
    assert r.json()["skipped"] == {str(both): "another DownTube user also wants this video"}
    with read_session() as s:
        assert s.scalar(select(VideoExclusion)) is None
    for bad in ({"job_ids": []}, {}, {"job_ids": [both], "status": "queued"}, {"status": "running"}):
        assert client.post("/api/downloads/delete", headers=owner, json=bad).status_code == 422


def test_delete_all_downloads_with_a_status(client, env):
    h = login(client)
    for i in range(3):
        seed_video(h.user_id, f"vidallf000{i}", job=JobStatus.failed)
    seed_video(h.user_id, "vidallq0001", job=JobStatus.queued)
    r = client.post("/api/downloads/delete", headers=h, json={"status": "failed"})
    assert r.status_code == 200 and len(r.json()["deleted"]) == 3 and r.json()["excluded"] == 3
    with read_session() as s:
        assert [j.video_id for j in s.scalars(select(DownloadJob))] == ["vidallq0001"]


# --------------------------------------------------------------------------- own channel


def _no_retry_client(h):  # type: ignore[no-untyped-def]
    from downtube.youtube.client import YouTubeClient

    return YouTubeClient(h.account_id, sleep=lambda _: None, max_tries=1)


def test_own_channel_listed_and_cannot_be_unsubscribed(client, fake_yt):
    h = login(client)
    fake_yt.add_channel("UCmine", title="My Channel", video_count=7)
    fake_yt.add_subscription_page("UCa")
    run = sync_subscriptions(h.user_id, "manual")
    assert run.items_seen == 1  # subscriptions only
    items = {i["channel_id"]: i for i in client.get("/api/subscriptions", headers=h).json()["items"]}
    assert items["UCmine"]["own"] is True and items["UCmine"]["subscribed"] is True
    assert items["UCmine"]["title"] == "My Channel" and items["UCmine"]["video_count"] == 7
    assert items["UCa"]["own"] is False
    r = client.post("/api/subscriptions/UCmine/unsubscribe", headers=h)
    assert r.status_code == 409 and r.json()["error"]["code"] == "own_channel"
    # the own channel can get an archive rule like any subscription
    r = client.patch("/api/subscriptions/UCmine/rule", headers=h, json={"mode": "follow_new"})
    assert r.status_code == 200 and r.json()["rule"]["mode"] == "follow_new"

    # a failing "my channel" call does not fail the sync or drop the own channel
    import httpx

    fake_yt.fail_when = lambda path, q: (
        httpx.Response(500, json={"error": {"errors": [{"reason": "x"}], "message": "boom"}})
        if path == "channels" and q.get("mine") == "true"
        else None
    )
    run = sync_subscriptions(h.user_id, "manual", client=_no_retry_client(h))
    assert run.status.value == "ok", run.error
    with read_session() as s:
        sub = s.scalar(select(Subscription).where(Subscription.channel_id == "UCmine"))
        assert sub.own is True and sub.active is True
    fake_yt.fail_when = None

    # the account no longer has that channel: no longer own, no longer active
    fake_yt.my_channel = None
    sync_subscriptions(h.user_id, "manual")
    with read_session() as s:
        sub = s.scalar(select(Subscription).where(Subscription.channel_id == "UCmine"))
        assert sub.own is False and sub.active is False


# --------------------------------------------------------------------------- Shared: admin actions


def test_admin_can_unshare_and_delete_from_shared(client, env):
    owner = login(client, admin=False)  # first user, explicitly not an admin
    admin = login(client, "second@example.com", admin=True)
    viewer = login(client, "viewer@example.com", with_account=False)
    f = archived(env, owner, "vidshar0001")
    archived(env, owner, "vidshar0002")
    set_setting("share_by_default", True)
    assert shared_ids(client, viewer) == ["vidshar0001", "vidshar0002"]

    for h in (owner, viewer):  # only administrators
        assert client.put("/api/shared/vidshar0001/sharing", headers=h, json={"shared": False}).status_code == 403
        assert client.post("/api/shared/vidshar0001/delete", headers=h).status_code == 403
        assert client.put("/api/shared/vidshar0001/tags", headers=h, json={"tags": ["x"]}).status_code == 403

    # the admin does not have the video in their own library, but can manage it here
    r = client.put("/api/shared/vidshar0002/sharing", headers=admin, json={"shared": False})
    assert r.status_code == 200
    assert shared_ids(client, viewer) == ["vidshar0001"]

    r = client.post("/api/shared/vidshar0001/delete", headers=admin)
    assert r.status_code == 200 and r.json()["excluded"] is True
    assert not f.exists() and not f.with_suffix(".jpg").exists()
    assert shared_ids(client, viewer) == []
    with read_session() as s:
        assert s.get(VideoExclusion, (owner.user_id, "vidshar0001")) is not None
        assert s.scalar(select(MediaFile).where(MediaFile.video_id == "vidshar0001")).is_current is False
        assert s.scalar(select(AuditEvent).where(AuditEvent.action == "shared.delete")) is not None
    assert client.post("/api/shared/vidshar0001/delete", headers=admin).status_code == 404


# --------------------------------------------------------------------------- tags


def test_tags_in_library_and_shared(client, env):
    owner = login(client)
    member = login(client, "second@example.com", admin=False)
    viewer = login(client, "viewer@example.com", with_account=False)
    archived(env, owner, "vidtagg0001")
    archived(env, owner, "vidtagg0002")

    r = client.put("/api/library/vidtagg0001/tags", headers=owner, json={"tags": ["  Music ", "live   set", "music"]})
    assert r.status_code == 200 and r.json() == {"video_id": "vidtagg0001", "tags": ["live set", "Music"]}
    # an existing tag keeps its first spelling
    r = client.put("/api/library/vidtagg0002/tags", headers=owner, json={"tags": ["MUSIC"]})
    assert r.json()["tags"] == ["Music"]

    lib = client.get("/api/library", headers=owner, params={"tag": "music"}).json()
    assert sorted(i["video_id"] for i in lib["items"]) == ["vidtagg0001", "vidtagg0002"]
    lib = client.get("/api/library", headers=owner, params={"tag": "Live Set"}).json()
    assert [i["video_id"] for i in lib["items"]] == ["vidtagg0001"] and lib["items"][0]["tags"] == ["live set", "Music"]
    assert client.get("/api/library/tags", headers=owner).json() == [
        {"name": "live set", "count": 1},
        {"name": "Music", "count": 2},
    ]
    assert client.get("/api/tags", headers=owner).json()[1] == {"name": "Music", "count": 2}

    # who may tag: members only for videos in their library; viewers never
    assert client.put("/api/library/vidtagg0001/tags", headers=member, json={"tags": ["x"]}).status_code == 404
    assert client.put("/api/library/vidtagg0001/tags", headers=viewer, json={"tags": ["x"]}).status_code == 403
    assert client.get("/api/tags", headers=viewer).status_code == 403
    for bad in (["   "], ["x" * 51], ["a\x00b"], [f"t{i}" for i in range(21)]):
        assert client.put("/api/library/vidtagg0001/tags", headers=owner, json={"tags": bad}).status_code == 422

    # Shared: viewers see and filter by tags of shared videos only
    client.put("/api/library/vidtagg0001/sharing", headers=owner, json={"shared": True})
    assert client.get("/api/shared/tags", headers=viewer).json() == [
        {"name": "live set", "count": 1},
        {"name": "Music", "count": 1},
    ]
    assert shared_ids(client, viewer, tag="music") == ["vidtagg0001"]
    assert shared_ids(client, viewer, tag="nope") == []
    assert client.get("/api/shared", headers=viewer).json()["items"][0]["tags"] == ["live set", "Music"]
    r = client.put("/api/shared/vidtagg0001/tags", headers=owner, json={"tags": ["Concert"]})  # owner is admin
    assert r.status_code == 200 and r.json()["tags"] == ["Concert"]

    # removing the last use of a tag drops it; purging a video drops its tags
    client.put("/api/library/vidtagg0002/tags", headers=owner, json={"tags": []})
    with read_session() as s:
        assert sorted(s.scalars(select(Tag.name))) == ["Concert"]
    r = client.post("/api/library/vidtagg0001/purge", headers=owner, json={"remove_like": False})
    assert r.status_code == 200 and r.json()["records"]["tags"] == 1
    with read_session() as s:
        assert s.scalar(select(VideoTag)) is None and s.scalar(select(Tag)) is None
