"""FastAPI dependencies: authentication, CSRF, role, admin and acknowledgement gates.

Roles: accounts on the allowlist are *members* (``admin`` when also an administrator) and use
the whole app. Any other Google account that signed in is a *viewer* and may only use the Shared
section (``shared_viewer``); every other endpoint depends on ``current_user``, which refuses viewers.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from fastapi import Depends, Request
from sqlalchemy import delete
from sqlalchemy.orm import Session

from downtube import app_config
from downtube.auth.sessions import COOKIE_NAME
from downtube.db import read_session, write_session
from downtube.main import ApiError
from downtube.models import User, UserStatus, WebSession
from downtube.schemas import RoleT
from downtube.security.crypto import constant_time_equals, sha256_hex
from downtube.settings_service import get_value

MUTATING = {"POST", "PUT", "PATCH", "DELETE"}


def request_db() -> Iterator[Session]:
    """Read-only request session. Writes go through ``db.write_session()`` (RLock held for one call only)."""
    with read_session() as s:
        yield s


@dataclass
class AuthContext:
    user: User
    session: WebSession
    role: RoleT = "member"


def role_of(user: User, s: Session | None = None) -> RoleT:
    if app_config.is_allowed(user.email, s):
        return "admin" if user.is_admin else "member"
    return "viewer"


def viewer_signup(s: Session) -> str:
    return str(get_value(s, "viewer_signup"))


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _release(db: Session) -> None:
    """Give the request's read connection back to the pool before opening a write session.

    Holding it while waiting for a second connection lets a burst of requests use up the whole pool
    and block each other until the pool timeout. Loaded objects stay usable (``expire_on_commit=False``);
    the session takes a connection again when it is next used.
    """
    db.commit()


def auth_context(request: Request, db: Session = Depends(request_db)) -> AuthContext:
    """Authenticate the session cookie; enforce CSRF on mutating methods."""
    raw = request.cookies.get(COOKIE_NAME)
    if not raw:
        raise ApiError(401, "unauthenticated", "authentication required")
    sess = db.get(WebSession, sha256_hex(raw))
    now = datetime.now(UTC)
    if sess is None or _aware(sess.expires_at) < now:
        raise ApiError(401, "unauthenticated", "session missing or expired")
    user = db.get(User, sess.user_id)
    if user is None:
        raise ApiError(401, "unauthenticated", "session missing or expired")
    role = role_of(user, db)
    if role == "viewer" and (viewer_signup(db) == "off" or user.status == UserStatus.blocked):
        # Not on the allowlist (any more) and viewers are not admitted: revoke immediately.
        _release(db)
        with write_session() as w:
            w.execute(delete(WebSession).where(WebSession.user_id == user.id))
        raise ApiError(401, "unauthenticated", "account is no longer allowed")
    if request.method in MUTATING:
        sent = request.headers.get("x-csrf-token", "")
        if not sent or not constant_time_equals(sent, sess.csrf_token):
            raise ApiError(403, "csrf_failed", "missing or invalid CSRF token")
    if now - _aware(sess.last_seen_at) > timedelta(minutes=5):  # throttled: avoid a write on every request
        _release(db)
        with write_session() as w:
            row = w.get(WebSession, sess.id_hash)
            if row is not None:
                row.last_seen_at = now
            u = w.get(User, user.id)
            if u is not None:
                u.last_seen_at = now
    return AuthContext(user=user, session=sess, role=role)


def current_user(ctx: AuthContext = Depends(auth_context)) -> User:
    """A member (allowlisted account). Viewers are refused: they only have the Shared section."""
    if ctx.role == "viewer":
        raise ApiError(403, "viewer_only", "this account can only open the Shared section")
    return ctx.user


def shared_viewer(ctx: AuthContext = Depends(auth_context)) -> User:
    """Anyone allowed to browse shared videos: members and approved viewers."""
    if ctx.role == "viewer" and ctx.user.status != UserStatus.active:
        raise ApiError(403, "pending_approval", "an administrator has not approved this account yet")
    return ctx.user


def require_admin(ctx: AuthContext = Depends(auth_context), user: User = Depends(current_user)) -> User:
    if ctx.role != "admin":
        raise ApiError(403, "forbidden", "administrator access required")
    return user


def ensure_acknowledged(user: User) -> None:
    if user.acknowledged_terms_at is None:
        raise ApiError(
            403,
            "acknowledgement_required",
            "you must acknowledge the rights and responsibility notice before archiving",
        )


def require_acknowledged(user: User = Depends(current_user)) -> User:
    ensure_acknowledged(user)
    return user
