"""Daily download volume limit, to stay below YouTube's bot check.

YouTube flags an IP address that downloads too much. On the reference deployment the "confirm
you're not a bot" check came after 949 videos / 215 GB and after 664 videos / 268 GB in 24 hours.
The default limits are 3/4 of the lowest of those (664 videos, 215 GB), rounded down: 498 videos
and 161 GB in any rolling 24 hours. When either limit is reached, new downloads wait until enough of the last
24 hours has rolled out of the window; running downloads finish.

Only files DownTube fetched from YouTube count: imports ("Download myself", the import folder) do
not touch YouTube from this server.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from downtube.models import DownloadJob, JobStatus, MediaFile
from downtube.schemas import SettingsOut

WINDOW = timedelta(hours=24)
DEFAULT_VIDEO_LIMIT = 498  # 3/4 of 664
DEFAULT_GB_LIMIT = 161  # 3/4 of 215 GB
GB = 1_000_000_000


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _naive_utc(dt: datetime) -> datetime:
    return _aware(dt).astimezone(UTC).replace(tzinfo=None)


@dataclass(frozen=True)
class Usage:
    videos: int
    bytes: int


def _fetched(s: Session, since: datetime) -> list[tuple[datetime, int]]:
    """(finished_at, size) of the downloads from YouTube that finished after ``since``, oldest first."""
    imported = func.coalesce(func.json_extract(DownloadJob.selection, "$.imported"), 0)
    rows = s.execute(
        select(DownloadJob.finished_at, func.coalesce(MediaFile.size_bytes, DownloadJob.bytes_total, 0))
        .outerjoin(MediaFile, MediaFile.id == DownloadJob.media_file_id)
        .where(
            DownloadJob.status == JobStatus.completed,
            DownloadJob.finished_at > _naive_utc(since),
            imported == 0,
        )
        .order_by(DownloadJob.finished_at)
    ).all()
    return [(_aware(t), int(b or 0)) for t, b in rows if t is not None]


def usage(s: Session, now: datetime, hours: int = 24) -> Usage:
    rows = _fetched(s, _aware(now) - timedelta(hours=hours))
    return Usage(videos=len(rows), bytes=sum(b for _, b in rows))


def limited_until(s: Session, st: SettingsOut, now: datetime) -> datetime | None:
    """When downloads may start again, or ``None`` while both limits leave room."""
    video_limit = st.daily_video_limit
    byte_limit = st.daily_gb_limit * GB if st.daily_gb_limit else None
    if not video_limit and not byte_limit:
        return None
    now = _aware(now)
    rows = _fetched(s, now - WINDOW)
    count, total = len(rows), sum(b for _, b in rows)
    if (not video_limit or count < video_limit) and (not byte_limit or total < byte_limit):
        return None
    # Drop the oldest downloads until both limits leave room again; the last one dropped decides.
    for t, b in rows:
        count -= 1
        total -= b
        if (not video_limit or count < video_limit) and (not byte_limit or total < byte_limit):
            return t + WINDOW
    return now + WINDOW  # unreachable: an empty window is always below a positive limit
