"""One ingestion worker pass inside the brain container, counting every model call it makes.
Prints the worker's counts and the number of llm.structured calls (the only model call path, app/llm.py)."""
import json

from app import llm

calls = {"n": 0}
_real = llm.structured


def _counted(*a, **k):
    calls["n"] += 1
    return _real(*a, **k)


llm.structured = _counted

from app.ingest import mailbox, worker  # noqa: E402  (after the counter is in place)

counts = worker.run_once(mailbox.DirectoryMailbox("/mail"))
print(json.dumps({"counts": counts, "llm_calls": calls["n"]}))
