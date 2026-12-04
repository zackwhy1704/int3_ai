"""M5 phase 0, the forwarding source (docs/M5_M365_INGEST_DESIGN.md §7), against a LOCAL FAKE mailbox (a
directory of .eml files); no real mailbox exists yet. Synthetic emails only. Run: scripts/run-tests.sh backend

Invariants proven here:
  - accepted only when OUR receiving server's Authentication-Results says dkim=pass and spf=pass with the
    DKIM domain aligned to From, and the From is an active user of the source's tenant; everything else is
    dropped with a reason and nothing stored
  - a sender's own forged "dkim=pass" (another authserv-id, or below our server's header) does not count;
    with no trusted server configured nothing is accepted
  - unknown or revoked forwarding addresses are dropped
  - the worker reads the mailbox, acks every message, and proposes from the accepted ones; an NRIC email
    is quarantined with zero model calls
"""

from __future__ import annotations

from email.message import EmailMessage

import pytest

from app import config, llm
from app.db import control_conn, tenant_conn
from app.ingest import forward, mailbox, worker

from .test_ingest_core import SOURCE, TENANT, source  # noqa: F401  (fixture)
from .test_ingest_proposals import DOCK, FakeModel, claim

OURS = "mx.int3-test.example"
DOMAIN = "in.int3-test.example"


@pytest.fixture(autouse=True)
def trusted(monkeypatch):
    monkeypatch.setattr(config, "INGEST_TRUSTED_AUTHSERV_ID", OURS)
    monkeypatch.setattr(config, "INGEST_FORWARD_DOMAIN", DOMAIN)


@pytest.fixture()
def model(monkeypatch):
    fake = FakeModel()
    monkeypatch.setattr(llm, "structured", fake)
    return fake


def ok_auth(domain="brindlewood.example", server=OURS):
    return f"{server}; dkim=pass (signature ok) header.d={domain} header.s=s1; spf=pass smtp.mailfrom={domain}"


def mail(src, *, sender="priya@brindlewood.example", body=DOCK, auth=None, n=1, tag=None, html=False) -> bytes:
    m = EmailMessage()
    m["From"] = f"Priya N. <{sender}>"
    m["To"] = f"int3 ingest <ingest+{tag or src['address_tag']}@{DOMAIN}>"
    m["Subject"] = "Fwd: Leeds dock hours"
    m["Message-ID"] = f"<fwd{n}@brindlewood.example>"
    m["Date"] = "Fri, 04 Dec 2026 09:00:00 +0800"
    for h in (auth if auth is not None else [ok_auth()]):
        m["Authentication-Results"] = h
    if html:
        m.set_content(f"<html><body><p>{body}</p><blockquote>&gt; old reply</blockquote></body></html>", subtype="html")
    else:
        m.set_content(f"---------- Forwarded message ---------\nFrom: Ops <ops@brindlewood.example>\n\n{body}\n"
                      "> an older quoted reply\n-- \nPriya N. | Head of Operations")
    return m.as_bytes()


def _items() -> list[dict]:
    with tenant_conn(TENANT) as t:
        return t.execute("SELECT * FROM ingest_items ORDER BY id").fetchall()


def _dropped() -> list[str]:
    with control_conn() as c:
        return [r["detail"] for r in c.execute(
            "SELECT detail FROM ingest_audit WHERE action = 'dropped' AND (source_id = %s OR source_id IS NULL)"
            " AND at > now() - interval '1 minute' ORDER BY id", (SOURCE,)).fetchall()]


def test_a_vouched_forward_from_a_tenant_user_becomes_an_item(source):
    r = forward.handle(mail(source))
    assert r["status"] == "pending", r
    (item,) = _items()
    assert item["forwarded_by"] == "priya" and item["subject"] == "Fwd: Leeds dock hours"
    assert DOCK in item["text"] and "older quoted reply" not in item["text"] and "Head of Operations" not in item["text"]


def test_an_html_only_forward_is_read_as_text(source):
    assert forward.handle(mail(source, html=True, n=2))["status"] == "pending"
    (item,) = _items()
    assert DOCK in item["text"] and "<p>" not in item["text"]


@pytest.mark.parametrize("auth, reason", [
    ([f"{OURS}; dkim=fail header.d=brindlewood.example; spf=pass"], "dkim_fail"),
    ([f"{OURS}; dkim=pass header.d=brindlewood.example; spf=softfail"], "spf_fail"),
    ([f"{OURS}; dkim=pass header.d=evil.example; spf=pass"], "dkim_not_aligned"),
    ([f"{OURS}; dkim=pass; spf=pass"], "dkim_not_aligned"),              # no signing domain given
    ([ok_auth(server="mx.attacker.example")], "not_vouched"),            # someone else's verdict
    ([], "not_vouched"),
    # our server's header (topmost) says fail; a forged one claiming our id, lower down, says pass
    ([f"{OURS}; dkim=fail header.d=brindlewood.example; spf=fail", ok_auth()], "dkim_fail"),
])
def test_a_spoofed_or_unvouched_forward_is_dropped(source, auth, reason):
    r = forward.handle(mail(source, auth=auth))
    assert r == {"status": "dropped", "reason": reason}
    assert _items() == []
    assert _dropped()[-1] == reason


def test_with_no_trusted_server_nothing_is_accepted(source, monkeypatch):
    monkeypatch.setattr(config, "INGEST_TRUSTED_AUTHSERV_ID", "")
    assert forward.handle(mail(source))["reason"] == "no_trusted_server"
    assert _items() == []


@pytest.mark.parametrize("sender, reason", [
    ("stranger@brindlewood.example", "not_a_tenant_user"),       # right domain, not a user
    ("alex@hollowmere.example", "not_a_tenant_user"),            # a user of ANOTHER tenant
    (f"src-{SOURCE}@ingest.invalid", "not_a_tenant_user"),       # the inactive placeholder itself
])
def test_a_sender_who_is_not_an_active_tenant_user_is_dropped(source, sender, reason):
    domain = sender.rsplit("@", 1)[1]
    r = forward.handle(mail(source, sender=sender, auth=[ok_auth(domain)]))
    assert r == {"status": "dropped", "reason": reason}
    assert _items() == []


def test_unknown_and_revoked_addresses_are_dropped(source):
    assert forward.handle(mail(source, tag="0" * 24))["reason"] == "unknown_address"
    from app.tenants.admin import admin_conn
    with admin_conn(config.CONTROL_DB) as c:
        c.execute("UPDATE ingest_sources SET state = 'revoked' WHERE id = %s", (SOURCE,))
    assert forward.handle(mail(source))["reason"] == "source_revoked"
    assert _items() == []


def test_the_worker_reads_the_fake_mailbox_and_proposes(source, model, tmp_path):
    box = mailbox.DirectoryMailbox(tmp_path)
    (tmp_path / "new" / "1.eml").write_bytes(mail(source, n=11))
    (tmp_path / "new" / "2.eml").write_bytes(mail(source, n=12, body="Her NRIC is S1234567D, please file it."))
    (tmp_path / "new" / "3.eml").write_bytes(mail(source, n=13, auth=[f"{OURS}; dkim=fail; spf=fail"]))
    model.claims = [claim("leeds dock", "weekday closing time", "6pm", "the Leeds dock closes at 6pm on weekdays")]
    counts = worker.run_once(box)
    assert counts == {"mail_pending": 1, "mail_quarantined": 1, "mail_dropped": 1, "item_proposed": 1}
    assert model.calls == 1  # only the clean forward reached the model; the NRIC one never did
    assert sorted(p.name for p in (tmp_path / "done").iterdir()) == ["1.eml", "2.eml", "3.eml"]
    assert list((tmp_path / "new").iterdir()) == []
    with tenant_conn(TENANT) as t:
        assert t.execute("SELECT count(*) AS n FROM proposals WHERE proposer_user_id = %s AND status = 'pending'",
                         (f"src-{SOURCE}",)).fetchone()["n"] == 1


def test_the_fake_mailbox_refuses_path_tricks(tmp_path):
    box = mailbox.DirectoryMailbox(tmp_path)
    for bad in ("../x.eml", "a/b.eml", ".hidden"):
        with pytest.raises(ValueError):
            box.ack(bad)
    with pytest.raises(ValueError):
        mailbox.from_config("imap:somewhere")


# ── a message whose handling raised is retried, not lost (audit of 6769253, item 2) ───────────


class _ForcedDbError:
    """Replaces forward.ingest_conn: the tenant DB is 'down' for the first `times` calls."""

    def __init__(self, times: int):
        self.left = times

    def __call__(self, tenant_id):
        import psycopg
        if self.left > 0:
            self.left -= 1
            raise psycopg.OperationalError("forced: tenant database unavailable")
        from app.db import ingest_conn
        return ingest_conn(tenant_id)


def _failures() -> list[dict]:
    with control_conn() as c:
        return c.execute("SELECT attempts, last_error FROM ingest_mail_failures").fetchall()


@pytest.fixture()
def no_failures():
    from app.tenants.admin import admin_conn
    yield
    with admin_conn(config.CONTROL_DB) as c:
        c.execute("DELETE FROM ingest_mail_failures")
        c.execute("DELETE FROM ingest_audit WHERE action = 'error' AND detail LIKE 'gave up%%'")


def test_a_db_error_keeps_the_message_and_the_next_run_handles_it(source, model, tmp_path, monkeypatch, no_failures):
    box = mailbox.DirectoryMailbox(tmp_path)
    (tmp_path / "new" / "1.eml").write_bytes(mail(source, n=21))
    model.claims = [claim("leeds dock", "weekday closing time", "6pm", "the Leeds dock closes at 6pm on weekdays")]
    monkeypatch.setattr(forward, "ingest_conn", _ForcedDbError(times=1))
    assert worker.run_once(box) == {"mail_retry_later": 1}
    assert [p.name for p in (tmp_path / "new").iterdir()] == ["1.eml"]   # not acked: still waiting
    assert list((tmp_path / "done").iterdir()) == []
    assert _failures() == [{"attempts": 1, "last_error": "OperationalError"}]
    assert _items() == []
    # the database is back: the same message is handled, acked, and its failure record cleared
    assert worker.run_once(box) == {"mail_pending": 1, "item_proposed": 1}
    assert [p.name for p in (tmp_path / "done").iterdir()] == ["1.eml"]
    assert _failures() == []
    assert len(_items()) == 1


def test_a_message_that_keeps_failing_is_given_up_after_the_limit_and_audited(source, tmp_path, monkeypatch,
                                                                                no_failures, capsys):
    monkeypatch.setattr(config, "INGEST_MAX_ATTEMPTS", 5)
    box = mailbox.DirectoryMailbox(tmp_path)
    (tmp_path / "new" / "1.eml").write_bytes(mail(source, n=22))
    monkeypatch.setattr(forward, "ingest_conn", _ForcedDbError(times=99))
    before = worker.given_up(24)
    for attempt in range(1, 5):
        assert worker.run_once(box) == {"mail_retry_later": 1}, attempt
        assert (tmp_path / "new" / "1.eml").exists()
    assert worker.run_once(box) == {"mail_given_up": 1}
    assert not (tmp_path / "new" / "1.eml").exists() and (tmp_path / "done" / "1.eml").exists()
    assert _failures() == []
    with control_conn() as c:
        row = c.execute("SELECT detail FROM ingest_audit WHERE action = 'error' ORDER BY id DESC LIMIT 1").fetchone()
    assert row["detail"] == "gave up after 5 attempts: OperationalError"
    # monitoring reads this count (publish-backup-metrics.sh: worker --given-up-hours 24, a bare number)
    assert worker.given_up(24) == before + 1
    capsys.readouterr()
    worker.main(["--given-up-hours", "24"])
    assert capsys.readouterr().out == f"{before + 1}\n"


def test_with_no_mailbox_configured_the_worker_still_proposes_from_pending_items(source, model):
    from app.ingest import store as st
    model.claims = [claim("leeds dock", "weekday closing time", "6pm", "the Leeds dock closes at 6pm on weekdays")]
    st.accept(source, external_id="<nobox@x>", body=DOCK)
    assert worker.run_once(None) == {"item_proposed": 1}
