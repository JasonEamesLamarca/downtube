"""/api/shared/* — the Shared section: archived videos that are shared, for members and viewers.

Nothing here is scoped to the signed-in user: every shared video is visible to everyone who may
open the Shared section. Responses never include archive paths or who archived a video.
Administrators can also change a shared video's sharing and tags, and delete it, from here.
"""

from __future__ import annotations

import logging
import os
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from downtube import tags as tagging
from downtube.api.library import MEDIA_TYPES, _remove_files, _thumb_path, media_path, tag_counts, update_tags
from downtube.api.views import PageParams
from downtube.auth.audit import audit
from downtube.auth.deps import request_db, require_admin, shared_viewer
from downtube.auth.ratelimit import client_ip
from downtube.db import read_session, write_session
from downtube.downloads import jobs
from downtube.main import ApiError
from downtube.models import (
    ACTIVE_JOB_STATUSES,
    Channel,
    DownloadJob,
    JobStatus,
    MediaFile,
    User,
    Video,
    VideoExclusion,
    VideoSource,
)
from downtube.schemas import (
    DeleteVideoResult,
    LibraryChannelOut,
    Page,
    SharedVideoOut,
    SharingUpdate,
    TagOut,
    TagsOut,
    TagsUpdate,
)
from downtube.sharing import share_default, shared_expr
from downtube.storage import paths

log = logging.getLogger("downtube.api")
router = APIRouter(prefix="/shared", tags=["shared"])


def _shared_base(db: Session):  # type: ignore[no-untyped-def]
    return (
        select(MediaFile, Video)
        .join(Video, Video.id == MediaFile.video_id)
        .outerjoin(Channel, Channel.id == Video.channel_id)
        .where(MediaFile.is_current.is_(True), shared_expr(share_default(db)).is_(True))
    )


def _shared_file(db: Session, video_id: str) -> MediaFile:
    row = db.execute(_shared_base(db).where(MediaFile.video_id == video_id)).first()
    if row is None:
        raise ApiError(404, "not_found", "this video is not shared")
    return row[0]


@router.get("/channels", response_model=list[LibraryChannelOut])
def shared_channels(_: User = Depends(shared_viewer), db: Session = Depends(request_db)) -> list[LibraryChannelOut]:
    title = func.coalesce(func.max(Channel.title), func.max(Video.channel_title), Video.channel_id)
    rows = db.execute(
        select(Video.channel_id, title, func.count(MediaFile.id))
        .join(MediaFile, MediaFile.video_id == Video.id)
        .outerjoin(Channel, Channel.id == Video.channel_id)
        .where(
            MediaFile.is_current.is_(True),
            shared_expr(share_default(db)).is_(True),
            Video.channel_id.is_not(None),
        )
        .group_by(Video.channel_id)
    ).all()
    out = [LibraryChannelOut(channel_id=cid, title=t or cid, count=n) for cid, t, n in rows]
    return sorted(out, key=lambda c: (c.title.casefold(), c.channel_id))


@router.get("/tags", response_model=list[TagOut])
def shared_tags(_: User = Depends(shared_viewer), db: Session = Depends(request_db)) -> list[TagOut]:
    """Tags on shared videos (for the tag filter)."""
    return tag_counts(db, [shared_expr(share_default(db)).is_(True)])


@router.get("", response_model=Page[SharedVideoOut])
def shared_videos(
    q: str | None = None,
    channel_id: str | None = None,
    tag: str | None = None,
    sort: Literal["published", "downloaded", "title", "duration"] = "published",
    order: Literal["asc", "desc"] = "desc",
    pp: PageParams = Depends(),
    _: User = Depends(shared_viewer),
    db: Session = Depends(request_db),
) -> Page[SharedVideoOut]:
    base = _shared_base(db)
    if q:
        esc = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        base = base.where(
            Video.title.ilike(f"%{esc}%", escape="\\") | Video.channel_title.ilike(f"%{esc}%", escape="\\")
        )
    if channel_id:
        base = base.where(Video.channel_id == channel_id)
    if tag:
        base = base.where(tagging.has_tag(tag))
    key = {
        "published": Video.published_at,
        "downloaded": MediaFile.created_at,
        "title": func.lower(Video.title),
        "duration": MediaFile.duration_s,
    }[sort]
    total = db.scalar(select(func.count()).select_from(base.subquery())) or 0
    rows = db.execute(
        base.order_by(key.is_(None), key.desc() if order == "desc" else key.asc(), MediaFile.id)
        .offset(pp.offset)
        .limit(pp.page_size)
    ).all()
    tag_map = tagging.tags_for(db, [v.id for _, v in rows])
    items = [
        SharedVideoOut(
            video_id=v.id,
            title=v.title,
            description=v.description,
            channel_id=v.channel_id,
            channel_title=v.channel_title,
            thumbnail_url=f"/api/shared/{v.id}/thumbnail" if _thumb_path(mf) else v.thumbnail_url,
            url=v.url,
            container=mf.container,
            width=mf.width,
            height=mf.height,
            fps=mf.fps,
            vcodec=mf.vcodec,
            acodec=mf.acodec,
            duration_s=mf.duration_s,
            size_bytes=mf.size_bytes,
            is_hdr=mf.is_hdr,
            created_at=mf.created_at,
            published_at=v.published_at,
            tags=tag_map[v.id],
        )
        for mf, v in rows
    ]
    return Page[SharedVideoOut](items=items, total=total, page=pp.page, page_size=pp.page_size)


@router.get("/{video_id}/stream")
def shared_stream(video_id: str, _: User = Depends(shared_viewer), db: Session = Depends(request_db)) -> FileResponse:
    mf = _shared_file(db, video_id)
    try:
        path = media_path(mf)
    except paths.StorageError as e:
        log.warning("refusing to stream %s: %s", video_id, e)
        raise ApiError(404, "not_found", "file is not available") from e
    if not path.is_file() or not os.access(path, os.R_OK):
        raise ApiError(404, "file_missing", "the archived file is missing on disk")
    return FileResponse(path, media_type=MEDIA_TYPES.get(mf.container, "application/octet-stream"))


@router.get("/{video_id}/thumbnail")
def shared_thumbnail(
    video_id: str, _: User = Depends(shared_viewer), db: Session = Depends(request_db)
) -> FileResponse:
    thumb = _thumb_path(_shared_file(db, video_id))
    if thumb is None:
        raise ApiError(404, "not_found", "no local thumbnail")
    return FileResponse(thumb, media_type="image/jpeg")


# --------------------------------------------------------------------------- administrators


def _archived_or_404(db: Session, video_id: str) -> MediaFile:
    mf = db.scalar(select(MediaFile).where(MediaFile.video_id == video_id, MediaFile.is_current.is_(True)))
    if mf is None:
        raise ApiError(404, "not_found", "no archived file for this video")
    return mf


@router.put("/{video_id}/sharing", response_model=SharingUpdate)
def admin_set_sharing(
    video_id: str, body: SharingUpdate, request: Request, admin: User = Depends(require_admin)
) -> SharingUpdate:
    """Administrators: share or unshare any archived video (``null`` = inherit channel / default)."""
    with write_session() as w:
        _archived_or_404(w, video_id)
        video = w.get(Video, video_id)
        assert video is not None
        video.shared = body.shared
        audit(w, "shared.sharing", admin.id, {"video_id": video_id, "shared": body.shared}, client_ip(request))
    return body


@router.put("/{video_id}/tags", response_model=TagsOut)
def admin_set_tags(video_id: str, body: TagsUpdate, request: Request, admin: User = Depends(require_admin)) -> TagsOut:
    """Administrators: replace the tags of any archived video."""
    with read_session() as s:
        _archived_or_404(s, video_id)
    return update_tags(video_id, body, admin, request, "shared.tags")


@router.post("/{video_id}/delete", response_model=DeleteVideoResult)
def admin_delete(video_id: str, request: Request, admin: User = Depends(require_admin)) -> DeleteVideoResult:
    """Administrators: delete an archived video's files and keep it out of the archive.

    Every user who has the video gets an exclusion, so no sync downloads it again (a manual
    download request lifts it for that user). Likes on YouTube are not touched. To also forget
    the video entirely, use ``POST /api/library/{video_id}/purge``.
    """
    with read_session() as s:
        root = _archived_or_404(s, video_id).root_path
        if s.scalar(
            select(DownloadJob.id).where(DownloadJob.video_id == video_id, DownloadJob.status == JobStatus.running)
        ):
            raise ApiError(409, "job_running", "a download for this video is running; cancel it in Downloads first")
    with write_session() as w:
        rows = list(w.scalars(select(MediaFile).where(MediaFile.video_id == video_id)))
        deleted, warnings = _remove_files(rows, root)
        now = datetime.now(UTC)
        for mf in rows:
            if mf.is_current or (mf.superseded_action or "").startswith("kept:"):
                mf.is_current = False
                mf.superseded_at = mf.superseded_at or now
                mf.superseded_action = "deleted_by_admin"
        for job in w.scalars(
            select(DownloadJob).where(DownloadJob.video_id == video_id, DownloadJob.status.in_(ACTIVE_JOB_STATUSES))
        ):
            jobs.cancel_job(w, job)
        users = set(w.scalars(select(VideoSource.user_id).where(VideoSource.video_id == video_id)))
        for uid in users:
            if w.get(VideoExclusion, (uid, video_id)) is None:
                w.add(VideoExclusion(user_id=uid, video_id=video_id, reason="deleted_by_admin"))
        audit(
            w,
            "shared.delete",
            admin.id,
            {"video_id": video_id, "files": len(deleted), "users_excluded": len(users)},
            client_ip(request),
        )
    log.info("admin %s deleted shared video %s (%d files)", admin.id, video_id, len(deleted))
    return DeleteVideoResult(
        video_id=video_id, deleted_files=deleted, like_removed=False, excluded=True, warnings=warnings
    )
