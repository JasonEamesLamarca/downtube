"""A burst of signed-in requests after a pause must not exhaust the database connection pool."""

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime, timedelta

from helpers import _reset_in_memory_state, login  # noqa: F401
from sqlalchemy import select, update

from downtube.db import get_engine, read_session, write_session
from downtube.models import WebSession

BURST = 40  # more than the pool holds (5 + 10 overflow), as a page of thumbnails produces


def test_burst_after_idle_does_not_exhaust_the_pool(client):  # type: ignore[no-untyped-def]
    h = login(client, "owner@example.com")
    stale = datetime.now(UTC) - timedelta(minutes=10)  # older than the 5-minute last-seen throttle
    with write_session() as s:
        s.execute(update(WebSession).values(last_seen_at=stale))
    get_engine().pool._timeout = 3  # type: ignore[attr-defined]  # fail fast instead of after 30 s

    results: list[object] = []
    gate = threading.Barrier(BURST)

    def hit() -> None:
        gate.wait()
        try:
            results.append(client.get("/api/auth/me", headers=h).status_code)
        except Exception as e:  # noqa: BLE001 - the pool timeout surfaces as an exception in the test client
            results.append(type(e).__name__)

    threads = [threading.Thread(target=hit) for _ in range(BURST)]
    started = time.monotonic()
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert results == [200] * BURST
    assert time.monotonic() - started < 3
    with read_session() as s:
        seen = s.scalars(select(WebSession.last_seen_at)).one()
    assert seen.replace(tzinfo=UTC) > stale + timedelta(minutes=9)  # last seen was still recorded
