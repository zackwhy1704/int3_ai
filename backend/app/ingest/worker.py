"""The ingestion worker (phase 0): read the forwarding mailbox, turn each forward into an item (or drop it),
then propose from every pending item of every active source.

    python -m app.ingest.worker --once                 # one pass, then exit (a timer runs it)
    INGEST_MAILBOX=dir:/path python -m app.ingest.worker --once
    python -m app.ingest.worker --given-up-hours 24    # prints one number (monitoring: publish-backup-metrics.sh)

Runs with the brain's runtime environment (app_control + the tenants' ingest roles), never as an operator.
Prints counts only.
"""

from __future__ import annotations

import argparse
import collections
import hashlib
import time

from .. import config
from ..db import control_conn
from . import forward, mailbox, pipeline, store


def _uid_hash(uid: str) -> str:
    return hashlib.sha256(uid.encode()).hexdigest()


def _failed(uid: str, error: str) -> int:
    """Count one more failed attempt for this message; returns the attempts so far."""
    with control_conn() as c:
        return c.execute(
            "INSERT INTO ingest_mail_failures (uid_hash, attempts, last_error) VALUES (%s, 1, %s)"
            " ON CONFLICT (uid_hash) DO UPDATE SET attempts = ingest_mail_failures.attempts + 1,"
            " last_error = EXCLUDED.last_error, last_at = now() RETURNING attempts",
            (_uid_hash(uid), error)).fetchone()["attempts"]


def _clear(uid: str) -> None:
    with control_conn() as c:
        c.execute("DELETE FROM ingest_mail_failures WHERE uid_hash = %s", (_uid_hash(uid),))


def given_up(hours: int) -> int:
    """How many forwarded messages were given up after INGEST_MAX_ATTEMPTS in the last `hours` hours."""
    with control_conn() as c:
        return c.execute(
            "SELECT coalesce(sum(count), 0) AS n FROM ingest_audit WHERE action = 'error'"
            " AND detail LIKE 'gave up after %%' AND at > now() - make_interval(hours => %s)",
            (hours,)).fetchone()["n"]


def run_once(box: mailbox.Mailbox | None) -> dict:
    """Handle every waiting forward, then propose from pending items. A message is acked only once it was
    handled (accepted, quarantined or dropped). If handling RAISED (a database or network error), it is NOT
    acked: it stays in the mailbox for the next run, up to INGEST_MAX_ATTEMPTS attempts; after the last one
    it is acked and an 'error' audit row says it was given up. Nothing is lost silently."""
    counts: collections.Counter = collections.Counter()
    for m in (box.fetch() if box is not None else []):
        try:
            r = forward.handle(m.data)
        except Exception as e:  # noqa: BLE001: whatever went wrong, the message is kept for a retry
            err = type(e).__name__
            try:
                n = _failed(m.uid, err)
            except Exception:  # the control DB itself is down: keep the message, try again next run
                counts["mail_retry_later"] += 1
                continue
            if n >= config.INGEST_MAX_ATTEMPTS:
                box.ack(m.uid)
                _clear(m.uid)
                with control_conn() as c:
                    store.audit(c, tenant_id=None, source_id=None, action="error",
                                detail=f"gave up after {n} attempts: {err}")
                counts["mail_given_up"] += 1
            else:
                counts["mail_retry_later"] += 1
            continue
        counts[f"mail_{r['status']}"] += 1
        _clear(m.uid)
        box.ack(m.uid)
    with control_conn() as c:
        sources = c.execute("SELECT * FROM ingest_sources WHERE state = 'active' ORDER BY id").fetchall()
    for src in sources:
        for r in pipeline.process_pending(src):
            counts[f"item_{r['status']}"] += 1
    return dict(counts)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="python -m app.ingest.worker")
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--interval", type=int, default=600)
    ap.add_argument("--given-up-hours", type=int, default=None, help="print the given-up count and exit")
    a = ap.parse_args(argv)
    if a.given_up_hours is not None:
        print(given_up(a.given_up_hours))
        return
    box = mailbox.from_config(config.INGEST_MAILBOX) if config.INGEST_MAILBOX else None  # none yet: items only
    while True:
        print(run_once(box), flush=True)
        if a.once:
            return
        time.sleep(a.interval)


if __name__ == "__main__":
    main()
