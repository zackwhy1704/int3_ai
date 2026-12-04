"""The ingestion worker (phase 0): read the forwarding mailbox, turn each forward into an item (or drop it),
then propose from every pending item of every active source.

    python -m app.ingest.worker --once                 # one pass, then exit (a timer runs it)
    INGEST_MAILBOX=dir:/path python -m app.ingest.worker --once

Runs with the brain's runtime environment (app_control + the tenants' ingest roles), never as an operator.
Prints counts only.
"""

from __future__ import annotations

import argparse
import collections
import time

from .. import config
from ..db import control_conn
from . import forward, mailbox, pipeline


def run_once(box: mailbox.Mailbox) -> dict:
    counts: collections.Counter = collections.Counter()
    for m in box.fetch():
        try:
            r = forward.handle(m.data)
            counts[f"mail_{r['status']}"] += 1
        except Exception as e:  # one bad message must not stop the rest; it is acked and audited as an error
            counts[f"mail_error_{type(e).__name__}"] += 1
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
    a = ap.parse_args(argv)
    box = mailbox.from_config(config.INGEST_MAILBOX)
    while True:
        print(run_once(box), flush=True)
        if a.once:
            return
        time.sleep(a.interval)


if __name__ == "__main__":
    main()
