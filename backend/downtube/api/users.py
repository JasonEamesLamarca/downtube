"""/api/users/* — user management (administrators): who signed in, approve/block viewers,
delete any account permanently.

Membership comes from the allowlist (Settings → Google sign-in), so only viewers can be approved
or blocked here. Deleting works for every account except your own and forces a new registration.
"""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from downtube.auth import accounts
from downtube.auth.audit import audit
from downtube.auth.deps import request_db, require_admin, role_of
from downtube.auth.ratelimit import client_ip
from downtube.db import read_session, write_session
from downtube.main import ApiError
from downtube.models import AuditEvent, User, UserStatus, WebSession
from downtube.schemas import ActivityOut, UserOut, UsersSummary, UserStatusUpdate

router = APIRouter(prefix="/users", tags=["users"])

ACTIVITY_ACTIONS = ("login", "login.denied", "logout", "user.status", "user.delete")


def _user_out(s: Session, u: User, sessions: int) -> UserOut:
    return UserOut(
        id=u.id,
        email=u.email,
        display_name=u.display_name,
        picture_url=u.picture_url,
        role=role_of(u, s),
        status=u.status.value,  # type: ignore[arg-type]
        created_at=u.created_at,
        last_login_at=u.last_login_at,
        last_seen_at=u.last_seen_at,
        login_count=u.login_count or 0,
        active_sessions=sessions,
    )


def _other(s: Session, user_id: int, actor: User) -> User:
    u = s.get(User, user_id)
    if u is None:
        raise ApiError(404, "not_found", "user not found")
    if u.id == actor.id:
        raise ApiError(409, "cannot_change_self", "you cannot change your own account here")
    return u


def _viewer(s: Session, user_id: int, actor: User) -> User:
    u = _other(s, user_id, actor)
    if role_of(u, s) != "viewer":
        raise ApiError(
            409, "member_account", "this account is on the allowlist; manage it in Settings → Google sign-in"
        )
    return u


@router.get("", response_model=list[UserOut])
def list_users(_: User = Depends(require_admin), db: Session = Depends(request_db)) -> list[UserOut]:
    now = datetime.now(UTC)
    counts = dict(
        db.execute(
            select(WebSession.user_id, func.count()).where(WebSession.expires_at > now).group_by(WebSession.user_id)
        ).all()
    )
    users = db.scalars(select(User)).all()
    out = [_user_out(db, u, counts.get(u.id, 0)) for u in users]
    order = {"admin": 0, "member": 1, "viewer": 2}
    # pending first (they wait for a decision), then by role, then most recently seen
    out.sort(
        key=lambda u: (
            u.status != "pending",
            order[u.role],
            -(u.last_seen_at or u.last_login_at or u.created_at).timestamp(),
        )
    )
    return out


@router.get("/summary", response_model=UsersSummary)
def summary(_: User = Depends(require_admin), db: Session = Depends(request_db)) -> UsersSummary:
    """Cheap poll for the admin UI: how many sign-ups wait for approval."""
    n = db.scalar(select(func.count()).select_from(User).where(User.status == UserStatus.pending)) or 0
    return UsersSummary(pending=n)


@router.put("/{user_id}/status", response_model=UserOut)
def set_status(user_id: int, body: UserStatusUpdate, request: Request, admin: User = Depends(require_admin)) -> UserOut:
    """Approve or unblock (``active``), or reject/block (``blocked``) a viewer. Blocking ends their sessions.

    Rejecting a pending sign-up is blocking it: the person cannot sign in or sign up again until
    unblocked (deleting the account instead lets them request access again)."""
    with write_session() as w:
        u = _viewer(w, user_id, admin)
        before = u.status.value
        u.status = UserStatus(body.status)
        if u.status == UserStatus.blocked:
            w.execute(delete(WebSession).where(WebSession.user_id == u.id))
        audit(
            w,
            "user.status",
            admin.id,
            {"user_id": u.id, "email": u.email, "from": before, "to": u.status.value},
            client_ip(request),
        )
        w.flush()
        sessions = w.scalar(select(func.count()).select_from(WebSession).where(WebSession.user_id == u.id)) or 0
        return _user_out(w, u, sessions)


@router.delete("/{user_id}", status_code=204)
def delete_user(user_id: int, request: Request, admin: User = Depends(require_admin)) -> Response:
    """Delete an account permanently; the person has to register again to come back.

    Removes the user row, sessions and their own activity log (sign-ins with IP addresses). For a
    member the Google token is also revoked and their subscriptions, rules, likes and sync data are
    deleted (as with "Disconnect and delete my data"); archived files are never deleted. A viewer
    signs up again as a new request; a member still on the allowlist registers again as a member.
    Block a viewer instead to keep them out. Only the deletion itself stays in the log.
    """
    with read_session() as s:
        u = _other(s, user_id, admin)
        is_member, email = role_of(u, s) != "viewer", u.email
    revoked = False
    if is_member:
        revoked = bool(accounts.disconnect(user_id, revoke=True, delete_local_data=True)["revoked"])
    with write_session() as w:
        row = w.get(User, user_id)
        if row is not None:
            w.execute(delete(WebSession).where(WebSession.user_id == user_id))
            w.execute(delete(AuditEvent).where(AuditEvent.user_id == user_id))
            w.delete(row)
        audit(
            w,
            "user.delete",
            admin.id,
            {"user_id": user_id, "email": email, "member": is_member, "google_token_revoked": revoked},
            client_ip(request),
        )
    return Response(status_code=204)


@router.get("/activity", response_model=list[ActivityOut])
def activity(
    limit: int = Query(100, ge=1, le=1000),
    user_id: int | None = None,
    _: User = Depends(require_admin),
    db: Session = Depends(request_db),
) -> list[ActivityOut]:
    """Recent sign-ins, refused sign-ins, sign-outs and user-management actions (newest first)."""
    stmt = select(AuditEvent, User).outerjoin(User, User.id == AuditEvent.user_id)
    stmt = stmt.where(AuditEvent.action.in_(ACTIVITY_ACTIONS))
    if user_id is not None:
        stmt = stmt.where(AuditEvent.user_id == user_id)
    rows = db.execute(stmt.order_by(AuditEvent.ts.desc(), AuditEvent.id.desc()).limit(limit)).all()
    out = []
    for ev, u in rows:
        detail = ev.detail if isinstance(ev.detail, dict) else {}
        if ev.action.startswith("user."):  # an administrator acted on another account
            email, name, role = detail.get("email"), None, None
            note: str | None
            labels = {("pending", "active"): "approved", ("pending", "blocked"): "rejected"}
            pair = (detail.get("from"), detail.get("to"))
            if ev.action == "user.status":
                note = labels.get(pair, f"{pair[0]} → {pair[1]}")  # type: ignore[arg-type]
            else:
                note = "deleted"
            note += f" by {u.email}" if u else ""
        else:
            email = (u.email if u else None) or detail.get("email")
            name, role = (u.display_name, role_of(u, db)) if u else (None, None)
            note = detail.get("reason") if ev.action == "login.denied" else None
            if ev.action == "login" and detail.get("new_user"):
                note = "first sign-in" + (" (waiting for approval)" if detail.get("status") == "pending" else "")
        out.append(
            ActivityOut(
                id=ev.id,
                ts=ev.ts,
                action=ev.action,
                user_id=ev.user_id,
                email=email,
                display_name=name,
                role=role,
                ip=ev.ip,
                note=note,
            )
        )
    return out
