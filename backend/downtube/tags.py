"""Video tags (labels). Tags are global: one set of names, shared by the Library and the Shared section.

Names are trimmed, inner whitespace is collapsed, and they are unique regardless of case (the first
spelling is kept). A tag that no video uses any more is removed.
"""

from __future__ import annotations

import re
import unicodedata

from sqlalchemy import ColumnElement, delete, exists, func, select
from sqlalchemy.orm import Session

from downtube.models import Tag, Video, VideoTag

MAX_TAG_LEN = 50
MAX_TAGS_PER_VIDEO = 20


class TagError(ValueError):
    pass


def normalize(name: str) -> str:
    clean = re.sub(r"\s+", " ", name).strip()
    if not clean:
        raise TagError("a tag cannot be empty")
    if len(clean) > MAX_TAG_LEN:
        raise TagError(f"a tag can have at most {MAX_TAG_LEN} characters")
    if any(unicodedata.category(ch).startswith("C") for ch in clean):
        raise TagError("a tag cannot contain control characters")
    return clean


def key_of(name: str) -> str:
    return name.casefold()


def clean_list(names: list[str]) -> list[str]:
    """Normalised, de-duplicated (case-insensitively) names in the given order."""
    out: dict[str, str] = {}
    for raw in names:
        n = normalize(raw)
        out.setdefault(key_of(n), n)
    if len(out) > MAX_TAGS_PER_VIDEO:
        raise TagError(f"a video can have at most {MAX_TAGS_PER_VIDEO} tags")
    return list(out.values())


def tags_for(s: Session, video_ids: list[str]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {v: [] for v in video_ids}
    if not video_ids:
        return out
    for vid, name in s.execute(
        select(VideoTag.video_id, Tag.name)
        .join(Tag, Tag.id == VideoTag.tag_id)
        .where(VideoTag.video_id.in_(video_ids))
        .order_by(func.lower(Tag.name))
    ):
        out[vid].append(name)
    return out


def set_video_tags(s: Session, video_id: str, names: list[str], user_id: int | None) -> list[str]:
    """Replace the video's tags with ``names`` (creating tags as needed). Returns the stored names."""
    wanted = clean_list(names)
    keys = {key_of(n): n for n in wanted}
    existing = {t.name_key: t for t in s.scalars(select(Tag).where(Tag.name_key.in_(list(keys))))} if keys else {}
    for k, n in keys.items():
        if k not in existing:
            t = Tag(name=n, name_key=k)
            s.add(t)
            existing[k] = t
    s.flush()
    wanted_ids = {existing[k].id for k in keys}
    current = {vt.tag_id: vt for vt in s.scalars(select(VideoTag).where(VideoTag.video_id == video_id))}
    for tid, vt in current.items():
        if tid not in wanted_ids:
            s.delete(vt)
    for tid in wanted_ids - set(current):
        s.add(VideoTag(video_id=video_id, tag_id=tid, added_by=user_id))
    s.flush()
    drop_unused(s)
    return tags_for(s, [video_id])[video_id]


def drop_unused(s: Session) -> None:
    s.execute(delete(Tag).where(~exists().where(VideoTag.tag_id == Tag.id)))


def has_tag(name: str) -> ColumnElement[bool]:
    """SQL: the row's ``Video`` carries the tag ``name`` (case-insensitive)."""
    return exists().where(
        VideoTag.video_id == Video.id,
        VideoTag.tag_id == Tag.id,
        Tag.name_key == key_of(re.sub(r"\s+", " ", name).strip()),
    )
