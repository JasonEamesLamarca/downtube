"""Which archived videos are shared (visible in the Shared section).

A video's effective sharing is, in order: the video's own choice (``Video.shared``), its channel's
choice (``Channel.shared``, set on the Subscriptions page), then the global ``share_by_default``
setting. ``None`` at a level means "inherit", so a video from a shared subscription is shared
until it is explicitly unshared, and unsharing the channel hides every video that still inherits.
"""

from __future__ import annotations

from sqlalchemy import ColumnElement, false, func, true
from sqlalchemy.orm import Session

from downtube.models import Channel, Video
from downtube.schemas import ShareOriginT
from downtube.settings_service import get_value


def share_default(s: Session) -> bool:
    return bool(get_value(s, "share_by_default"))


def shared_expr(default: bool) -> ColumnElement[bool]:
    """SQL for the effective flag. The query must outer-join ``Channel`` on ``Video.channel_id``."""
    return func.coalesce(Video.shared, Channel.shared, true() if default else false())


def effective(video_shared: bool | None, channel_shared: bool | None, default: bool) -> tuple[bool, ShareOriginT]:
    if video_shared is not None:
        return video_shared, "video"
    if channel_shared is not None:
        return channel_shared, "channel"
    return default, "default"
