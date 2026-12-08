"""Batch "download with my account": create and revoke scripts (session), and the script's own API (token).

Page endpoints use the normal session cookie + CSRF. Script endpoints authenticate with
``Authorization: Bearer dtf_…`` only; the token is limited to the jobs chosen when it was created
and can only read that batch, upload files for it and report results.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy import delete, select

from downtube.api.imports import receive_upload
from downtube.api.views import user_video_ids
from downtube.auth.audit import audit
from downtube.auth.deps import ensure_acknowledged, require_acknowledged, role_of
from downtube.config import get_config
from downtube.db import read_session, write_session
from downtube.downloads import jobs, local_fetch
from downtube.main import ApiError
from downtube.models import DownloadJob, JobStatus, ScriptToken, User
from downtube.schemas import (
    JobOut,
    LocalBatchJob,
    LocalBatchOut,
    LocalResultIn,
    LocalRunItem,
    LocalRunOut,
    LocalScriptOut,
    LocalScriptRequest,
)
from downtube.security.crypto import sha256_hex

log = logging.getLogger("downtube.api")
router = APIRouter(tags=["local-fetch"])

KEEP_EXPIRED = timedelta(days=30)  # expired scripts stay listed this long, then they are removed
TOUCH_EVERY = timedelta(seconds=60)


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


# --------------------------------------------------------------------------- page (session)


@router.post("/local-fetch/scripts", response_model=LocalScriptOut)
def create_script(body: LocalScriptRequest, user: User = Depends(require_acknowledged)) -> LocalScriptOut:
    ids = list(dict.fromkeys(body.job_ids))
    now = datetime.now(UTC)
    with write_session() as w:
        rows = {
            j.id: j
            for j in w.scalars(
                select(DownloadJob).where(DownloadJob.id.in_(ids), DownloadJob.video_id.in_(user_video_ids(user.id)))
            )
        }
        missing = [i for i in ids if i not in rows]
        if missing:
            raise ApiError(404, "not_found", f"download {missing[0]} not found", {"job_ids": missing})
        wrong = [i for i in ids if not local_fetch.selectable(rows[i].status.value)]
        if wrong:
            raise ApiError(
                409,
                "not_selectable",
                "only failed, cancelled, unsupported or skipped downloads can be fetched with your account",
                {"job_ids": wrong},
            )
        w.execute(
            delete(ScriptToken).where(ScriptToken.user_id == user.id, ScriptToken.expires_at < now - KEEP_EXPIRED)
        )
        raw, digest = local_fetch.new_token()
        expires = now + timedelta(hours=body.expires_hours)
        tok = ScriptToken(token_hash=digest, user_id=user.id, job_ids=ids, results={}, expires_at=expires)
        w.add(tok)
        w.flush()
        audit(w, "local_fetch.create", user.id, {"script_id": tok.id, "jobs": len(ids), "hours": body.expires_hours})
        script_id = tok.id
    script = local_fetch.render_script(
        server=get_config().base_url,
        token=raw,
        expires_at=expires,
        browser=body.browser,
        keyring=body.keyring,
        js_runtime=body.js_runtime,
    )
    log.info("user %s created local-fetch script %s for %d downloads", user.id, script_id, len(ids))
    return LocalScriptOut(id=script_id, filename=local_fetch.SCRIPT_FILENAME, expires_at=expires, script=script)


def _run_out(tok: ScriptToken, jobs_by_id: dict[int, DownloadJob], now: datetime) -> LocalRunOut:
    items = []
    for jid in tok.job_ids:
        job = jobs_by_id.get(jid)
        r = (tok.results or {}).get(str(jid))
        if r is not None and r.get("outcome") != "uploaded" and job is not None and job.status == JobStatus.completed:
            r = None  # completed some other way since the script reported a failure
        if r is not None:
            items.append(
                LocalRunItem(
                    job_id=jid,
                    video_id=job.video_id if job else None,
                    title=(job.video.title if job and job.video else None),
                    outcome=r.get("outcome", "failed"),
                    code=r.get("code"),
                    message=r.get("message"),
                    at=r.get("at"),
                )
            )
        else:
            done = job is not None and job.status == JobStatus.completed
            items.append(
                LocalRunItem(
                    job_id=jid,
                    video_id=job.video_id if job else None,
                    title=(job.video.title if job and job.video else None),
                    outcome="archived" if done else "pending",
                )
            )
    return LocalRunOut(
        id=tok.id,
        created_at=tok.created_at,
        expires_at=tok.expires_at,
        last_used_at=tok.last_used_at,
        expired=_aware(tok.expires_at) < now,
        items=items,
    )


@router.get("/local-fetch/scripts", response_model=list[LocalRunOut])
def list_scripts(user: User = Depends(require_acknowledged)) -> list[LocalRunOut]:
    now = datetime.now(UTC)
    with read_session() as s:
        toks = s.scalars(
            select(ScriptToken)
            .where(ScriptToken.user_id == user.id, ScriptToken.expires_at >= now - KEEP_EXPIRED)
            .order_by(ScriptToken.id.desc())
        ).all()
        ids = {jid for t in toks for jid in t.job_ids}
        by_id = {j.id: j for j in s.scalars(select(DownloadJob).where(DownloadJob.id.in_(ids)))} if ids else {}
        return [_run_out(t, by_id, now) for t in toks]


@router.delete("/local-fetch/scripts/{script_id}", status_code=204)
def revoke_script(script_id: int, user: User = Depends(require_acknowledged)) -> Response:
    with write_session() as w:
        tok = w.get(ScriptToken, script_id)
        if tok is None or tok.user_id != user.id:
            raise ApiError(404, "not_found", "script not found")
        w.delete(tok)
        audit(w, "local_fetch.revoke", user.id, {"script_id": script_id})
    return Response(status_code=204)


# --------------------------------------------------------------------------- script (bearer token)


@dataclass
class ScriptAuth:
    token_id: int
    user: User
    job_ids: list[int]
    expires_at: datetime


def script_auth(request: Request) -> ScriptAuth:
    header = request.headers.get("authorization", "")
    scheme, _, raw = header.partition(" ")
    raw = raw.strip()
    if scheme.lower() != "bearer" or not raw.startswith(local_fetch.TOKEN_PREFIX):
        raise ApiError(401, "unauthenticated", "a script token is required")
    now = datetime.now(UTC)
    with read_session() as s:
        tok = s.scalar(select(ScriptToken).where(ScriptToken.token_hash == sha256_hex(raw)))
        if tok is None:
            raise ApiError(401, "unauthenticated", "unknown or revoked script token")
        if _aware(tok.expires_at) < now:
            raise ApiError(401, "token_expired", "this script's access has expired")
        user = s.get(User, tok.user_id)
        if user is None:
            raise ApiError(401, "unauthenticated", "unknown or revoked script token")
        if role_of(user, s) == "viewer":
            raise ApiError(403, "viewer_only", "this account can only open the Shared section")
        ensure_acknowledged(user)
        auth = ScriptAuth(tok.id, user, list(tok.job_ids), _aware(tok.expires_at))
        touch = tok.last_used_at is None or now - _aware(tok.last_used_at) > TOUCH_EVERY
    if touch:
        with write_session() as w:
            row = w.get(ScriptToken, auth.token_id)
            if row is not None:
                row.last_used_at = now
    return auth


def _record(token_id: int, job_id: int, outcome: str, code: str | None, message: str | None) -> None:
    with write_session() as w:
        tok = w.get(ScriptToken, token_id)
        if tok is None:
            return
        results = dict(tok.results or {})
        results[str(job_id)] = {
            "outcome": outcome,
            "code": code,
            "message": (message or "")[:500] or None,
            "at": datetime.now(UTC).isoformat(),
        }
        tok.results = results


def _scoped_job(auth: ScriptAuth, job_id: int) -> str:
    """The video id of ``job_id`` if this token covers it and the user still owns it."""
    if job_id not in auth.job_ids:
        raise ApiError(404, "not_found", "this script does not cover that download")
    with read_session() as s:
        video_id = s.scalar(
            select(DownloadJob.video_id).where(
                DownloadJob.id == job_id, DownloadJob.video_id.in_(user_video_ids(auth.user.id))
            )
        )
    if video_id is None:
        raise ApiError(404, "not_found", "download not found")
    return video_id


@router.get("/local-fetch/batch", response_model=LocalBatchOut)
def batch(auth: ScriptAuth = Depends(script_auth)) -> LocalBatchOut:
    with read_session() as s:
        rows = {
            j.id: j
            for j in s.scalars(
                select(DownloadJob).where(
                    DownloadJob.id.in_(auth.job_ids), DownloadJob.video_id.in_(user_video_ids(auth.user.id))
                )
            )
        }
        out = []
        for jid in auth.job_ids:  # keep the order chosen on the page
            j = rows.get(jid)
            if j is None:
                continue  # deleted since the script was created
            v = j.video
            out.append(
                LocalBatchJob(
                    job_id=j.id,
                    video_id=j.video_id,
                    title=v.title if v else None,
                    channel_title=v.channel_title if v else None,
                    max_height=j.max_height,
                    duration_s=v.duration_s if v else None,
                    status=j.status.value,  # type: ignore[arg-type]
                    error_code=j.error_code,
                    done=j.status == JobStatus.completed or jobs.current_media(s, j.video_id) is not None,
                )
            )
    return LocalBatchOut(expires_at=auth.expires_at, jobs=out)


@router.put("/local-fetch/jobs/{job_id}/file", response_model=JobOut)
async def upload_file(
    job_id: int,
    request: Request,
    filename: str | None = Query(None, max_length=500),
    auth: ScriptAuth = Depends(script_auth),
) -> JobOut:
    video_id = _scoped_job(auth, job_id)
    try:
        out = await receive_upload(job_id, video_id, request, filename, auth.user, origin="script")
    except ApiError as e:
        _record(auth.token_id, job_id, "failed", e.code, str(e.detail))
        raise
    _record(auth.token_id, job_id, "uploaded", None, None)
    return out


@router.post("/local-fetch/jobs/{job_id}/result", status_code=204)
def report_result(job_id: int, body: LocalResultIn, auth: ScriptAuth = Depends(script_auth)) -> Response:
    _scoped_job(auth, job_id)
    _record(auth.token_id, job_id, body.outcome, body.code, body.message)
    return Response(status_code=204)
