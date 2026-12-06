"""/api/shared/* — the Shared section: archived videos that are shared, for members and viewers.

Nothing here is scoped to the signed-in user: every shared video is visible to everyone who may
open the Shared section. Responses never include archive paths or who archived a video.
"""

from __future__ import annotations

import logging
import os
from typing import Literal

from fastapi import APIRouter, Depends
from fastapi.responses import FileResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from downtube.api.library import MEDIA_TYPES, _thumb_path, media_path
from downtube.api.views import PageParams
from downtube.auth.deps import request_db, shared_viewer
from downtube.main import ApiError
from downtube.models import Channel, MediaFile, User, Video
from downtube.schemas import LibraryChannelOut, Page, SharedVideoOut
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


@router.get("", response_model=Page[SharedVideoOut])
def shared_videos(
    q: str | None = None,
    channel_id: str | None = None,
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
