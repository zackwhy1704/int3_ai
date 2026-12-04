"""Where forwarded emails are read from (docs/M5_M365_INGEST_DESIGN.md §7). A pluggable interface: the real
mailbox (a Microsoft 365 Business Basic mailbox on the company domain, decided M5-D2, bought later) gets an
IMAP or Graph adapter with the same two methods; until then a directory of .eml files stands in for it.

    fetch()      the raw RFC 5322 messages waiting, oldest first, each with a mailbox-local id
    ack(id)      mark one handled (the directory fake moves it to done/), whatever the outcome
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Protocol


@dataclass(frozen=True)
class RawMessage:
    uid: str
    data: bytes


class Mailbox(Protocol):
    def fetch(self) -> Iterable[RawMessage]: ...
    def ack(self, uid: str) -> None: ...


class DirectoryMailbox:
    """The local fake: `<root>/new/*.eml` waiting, moved to `<root>/done/` once handled. Used by the tests and
    the local E2E; never pointed at real mail."""

    def __init__(self, root: str | os.PathLike):
        self.root = Path(root)
        (self.root / "new").mkdir(parents=True, exist_ok=True)
        (self.root / "done").mkdir(parents=True, exist_ok=True)

    def fetch(self) -> list[RawMessage]:
        files = sorted((self.root / "new").glob("*.eml"), key=lambda p: (p.stat().st_mtime, p.name))
        return [RawMessage(uid=p.name, data=p.read_bytes()) for p in files]

    def ack(self, uid: str) -> None:
        if "/" in uid or "\\" in uid or uid.startswith("."):
            raise ValueError("bad message uid")
        src = self.root / "new" / uid
        if src.exists():
            src.replace(self.root / "done" / uid)


def from_config(spec: str) -> Mailbox:
    """INGEST_MAILBOX: `dir:<path>` (the local fake). Real adapters are added when the mailbox exists."""
    kind, _, arg = spec.partition(":")
    if kind == "dir" and arg:
        return DirectoryMailbox(arg)
    raise ValueError(f"unsupported INGEST_MAILBOX {kind!r} (only dir:<path> until the real mailbox exists)")
