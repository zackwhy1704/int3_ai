"""M6 audit of 3314c59, item 2: sign-in mail never holds a request worker thread.

The route only queues the job; one dedicated thread per brain process (app/launcher/sender.py) sends, and a
failed send is retried by re-queueing with a due time, not by sleeping. The last test serves the real app
with uvicorn and measures /launcher/me while 50 starts are queued behind a mail server that hangs and then
fails. Synthetic fixture users only.
"""

from __future__ import annotations

import socket
import math
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
import uvicorn

from app import config, mail
from app.launcher import signin, tokens
from app.launcher.sender import Sender

from .test_signin_email import START, _control, email_of, outbox  # noqa: F401  (outbox is a fixture)


# ── the sender on its own ───────────────────────────────────────────────────


def test_a_retry_waits_without_blocking_other_jobs():
    log: list[tuple[str, float]] = []
    t0 = time.monotonic()

    def work(job):
        log.append((job, time.monotonic() - t0))
        if job == "a":
            return 0.5, "a-retry"  # fail once; retry in 0.5 s
        return None

    s = Sender(work, maxsize=10, name="test-sender")
    assert s.submit("a") and s.submit("b")
    assert s.drain(5)
    assert [j for j, _ in log] == ["a", "b", "a-retry"]
    assert log[1][1] < 0.3  # b ran at once, not after a's pause
    assert log[2][1] >= 0.5  # the retry waited for its due time


def test_a_full_queue_refuses_without_blocking(caplog):
    gate = threading.Event()
    s = Sender(lambda job: gate.wait(5) and None, maxsize=2, name="test-sender")
    assert s.submit(1) and s.submit(2)
    t = time.monotonic()
    assert s.submit(3) is False
    assert time.monotonic() - t < 0.1
    assert "sign-in send queue full" in caplog.text
    gate.set()
    assert s.drain(5)


def test_a_failing_mailer_is_retried_on_the_sender_thread_then_audited(client, outbox, monkeypatch):
    threads: list[str] = []

    class Failing:
        def send(self, *a):
            threads.append(threading.current_thread().name)
            raise mail.MailError("smtp send failed: ConnectionRefusedError")

    monkeypatch.setattr(mail, "mailer", lambda: Failing())
    monkeypatch.setattr(config, "SIGNIN_SEND_RETRY_SECONDS", (0.05, 0.05, 0.05))
    email = email_of("ada")
    t = time.monotonic()
    r = client.post(START, json={"email": email, "label": "pc", "platform": "windows"})
    took = time.monotonic() - t
    assert r.status_code == 200 and took < 1.0
    assert signin.SENDER.drain(10)
    assert threads == ["int3-signin-sender"] * 4  # first try + 3 retries, none on a request thread
    with _control() as c:
        events = [r["event"] for r in c.execute("SELECT event FROM signin_audit ORDER BY id")]
    assert events == ["start", "send_failed"]


# ── 50 starts with a hanging mail server do not slow /launcher/me ───────────


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def live_server():
    from app.main import app
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    deadline = time.monotonic() + 20
    while not server.started:
        assert time.monotonic() < deadline, "uvicorn did not start"
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    th.join(10)


def _p95(xs: list[float]) -> float:
    xs = sorted(xs)
    return xs[max(math.ceil(0.95 * len(xs)) - 1, 0)]


@pytest.fixture
def fifty_users():
    """50 synthetic active users of brindlewood (distinct emails: each start really queues a send; one email
    would retire its own earlier codes and send once)."""
    from app.tenants.admin import admin_tenant_conn
    ids = [f"p95u{i:02d}" for i in range(50)]
    emails = [f"{u}@brindlewood.example" for u in ids]

    def clean():
        with _control() as c:
            c.execute("DELETE FROM identities WHERE tenant_id = 'brindlewood' AND user_id = ANY(%s)", (ids,))
        with admin_tenant_conn("brindlewood", vector=False) as t:
            t.execute("DELETE FROM users WHERE id = ANY(%s)", (ids,))

    clean()
    with admin_tenant_conn("brindlewood", vector=False) as t:
        for u, e in zip(ids, emails):
            t.execute("INSERT INTO users (id, name, title, email) VALUES (%s, %s, 'Tester', %s)", (u, u, e))
    with _control() as c:
        for u, e in zip(ids, emails):
            c.execute("INSERT INTO identities (email, tenant_id, user_id) VALUES (%s, 'brindlewood', %s)", (e, u))
    yield emails
    clean()


def test_fifty_starts_with_a_hanging_mailer_do_not_slow_me(live_server, outbox, fifty_users, monkeypatch):
    release, calls = threading.Event(), []

    class Hanging:  # an SMTP server that accepts the connection and then never answers, until released
        def send(self, *a):
            calls.append(threading.current_thread().name)
            release.wait(8)
            raise mail.MailError("smtp send failed: TimeoutError")

    monkeypatch.setattr(mail, "mailer", lambda: Hanging())
    monkeypatch.setattr(config, "SIGNIN_SEND_RETRY_SECONDS", (0.2, 0.2, 0.2))
    for name, value in (("SIGNIN_EMAIL_GAP_SECONDS", 0), ("SIGNIN_EMAIL_PER_HOUR", 1000),
                        ("SIGNIN_EMAIL_PER_DAY", 1000), ("SIGNIN_IP_START_PER_HOUR", 1000)):
        monkeypatch.setattr(config, name, value)
    with _control() as c:
        session = tokens.open_device_session(c, "brindlewood", "ada", "p95 probe", "windows", "invite")
    auth = {"Authorization": f"Bearer {session['access_token']}"}

    def me_times(n=40, budget=20.0) -> list[float]:
        out, t0 = [], time.monotonic()
        with httpx.Client(base_url=live_server, timeout=60) as h:
            for _ in range(n):
                if time.monotonic() - t0 > budget:  # a starved server: stop measuring, the p95 already shows it
                    break
                t = time.monotonic()
                assert h.get("/launcher/me", headers=auth).status_code == 200
                out.append(time.monotonic() - t)
        return out

    def one_start(email):
        with httpx.Client(base_url=live_server, timeout=60) as h:
            t = time.monotonic()
            r = h.post(START, json={"email": email, "label": "pc", "platform": "windows"})
            return r.status_code, time.monotonic() - t

    try:
        before = me_times()
        with ThreadPoolExecutor(50) as pool:
            starts = list(pool.map(one_start, fifty_users))
        during = me_times()
        still_waiting = signin.SENDER.pending()
        hanging_now = len(calls)
    finally:
        release.set()
    assert signin.SENDER.drain(60)
    report = (f"/launcher/me p95 before {_p95(before) * 1000:.1f} ms, during {_p95(during) * 1000:.1f} ms;"
              f" start p95 {_p95([t for _, t in starts]) * 1000:.1f} ms; sends begun during: {hanging_now};"
              f" sender jobs pending during: {still_waiting}; send threads: {sorted(set(calls))}")
    print(report)
    assert [s for s, _ in starts] == [200] * 50
    assert still_waiting > 0 or hanging_now >= 40, "the mail server was not hanging during the measurement: " + report
    assert _p95(during) < max(0.25, 3 * _p95(before)), report
    assert _p95([t for _, t in starts]) < 1.0, report
    assert set(calls) == {"int3-signin-sender"}, report  # every send on the dedicated thread
