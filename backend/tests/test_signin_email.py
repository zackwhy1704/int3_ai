"""M6 launcher sign-in by email one-time code (app/launcher/signin.py, docs/M6_SIGNIN_DESIGN.md §2, §7).

Most tests capture the outgoing mail with a recording sender; the send runs on the dedicated sender thread,
so the start() helper waits for its queue to empty (signin.SENDER.drain). test_a_code_really_sent_through_smtp
_signs_in reads the mail from the local fake (Mailpit) instead.
Synthetic fixture users only.
"""

from __future__ import annotations

import hashlib
import logging
import re

import pytest

from app import config, mail
from app.launcher import admin, signin, tokens
from app.tenants.admin import admin_conn, admin_tenant_conn

from .test_mail import mailpit_messages_to, mailpit_text

START, VERIFY = "/launcher/auth/email/start", "/launcher/auth/email/verify"
UNKNOWN = "nobody-here@brindlewood.example"


class Outbox:
    def __init__(self):
        self.sent: list[tuple[str, str]] = []

    def send(self, to, subject, text, html):
        self.sent.append((to, re.search(r"\b(\d{6})\b", text).group(1)))

    def codes_to(self, to):
        return [c for t, c in self.sent if t == to]


def _control():
    return admin_conn(config.CONTROL_DB)


def email_of(user: str, tenant: str = "brindlewood") -> str:
    with _control() as c:
        return c.execute("SELECT email FROM identities WHERE tenant_id = %s AND user_id = %s",
                         (tenant, user)).fetchone()["email"]


@pytest.fixture
def outbox(client, monkeypatch):
    """A clean slate: no challenges or audit, the fixture users' devices signed out, email codes turned on for
    the two fixture tenants (the default is invite only); mail recorded instead of sent."""
    with _control() as c:
        c.execute("DELETE FROM signin_challenges")
        c.execute("DELETE FROM signin_audit")
        c.execute("UPDATE launcher_devices SET revoked_at = now() WHERE tenant_id = 'brindlewood'"
                  " AND revoked_at IS NULL")
        c.execute("UPDATE tenants SET signin_methods = '{invite,email_code}', cancelled_at = NULL"
                  " WHERE id IN ('brindlewood', 'hollowmere')")
    box = Outbox()
    monkeypatch.setattr(mail, "mailer", lambda: box)
    monkeypatch.setattr(config, "SIGNIN_SEND_RETRY_SECONDS", (0, 0, 0))
    yield box
    with _control() as c:  # back to the schema default: invite only
        c.execute("UPDATE tenants SET signin_methods = '{invite}', cancelled_at = NULL"
                  " WHERE id IN ('brindlewood', 'hollowmere')")
    with admin_tenant_conn("brindlewood", vector=False) as t:
        t.execute("UPDATE users SET active = true WHERE id IN ('ada', 'marcus', 'priya')")


def start(client, email):
    r = client.post(START, json={"email": email, "label": "pc", "platform": "windows"})
    assert signin.SENDER.drain(30), "the sign-in sender did not finish"
    return r


def verify(client, challenge, code, label="test pc"):
    return client.post(VERIFY, json={"challenge": challenge, "code": code, "label": label, "platform": "windows"})


def _age_challenges(email, seconds):
    """Move this email's challenges back in time (to pass the 60 s gap without waiting)."""
    with _control() as c:
        c.execute("UPDATE signin_challenges SET created_at = created_at - make_interval(secs => %s)"
                  " WHERE email_key = %s", (seconds, signin.email_key(email)))


def _events(email=None):
    with _control() as c:
        if email is None:
            rows = c.execute("SELECT event FROM signin_audit ORDER BY id").fetchall()
        else:
            rows = c.execute("SELECT event FROM signin_audit WHERE email_key = %s ORDER BY id",
                             (signin.email_key(email),)).fetchall()
    return [r["event"] for r in rows]


# ── the happy path ──────────────────────────────────────────────────────────


def test_known_email_code_signs_in_and_the_device_is_an_ordinary_one(client, outbox):
    email = email_of("ada")
    r = start(client, email)
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"challenge", "expires_in", "resend_after"}
    assert body["expires_in"] == 600 and body["resend_after"] == 60
    [code] = outbox.codes_to(email)
    v = verify(client, body["challenge"], code)
    assert v.status_code == 200, v.text
    pair = v.json()
    assert {"device_id", "access_token", "refresh_token"} <= set(pair)
    auth = {"Authorization": f"Bearer {pair['access_token']}"}
    assert client.get("/launcher/me", headers=auth).json()["user"]["id"] == "ada"
    devices = client.get("/launcher/devices", headers=auth).json()
    assert [d["current"] for d in devices if d["id"] == pair["device_id"]] == [True]
    with _control() as c:
        assert c.execute("SELECT method FROM launcher_devices WHERE id = %s",
                         (pair["device_id"],)).fetchone()["method"] == "email_code"
    assert _events(email) == ["start", "sent", "verified"]
    assert client.post("/launcher/auth/revoke", headers=auth).status_code == 200
    assert client.get("/launcher/me", headers=auth).status_code == 401


def test_a_code_really_sent_through_smtp_signs_in(client, outbox, monkeypatch):
    """The real SMTP sender to the local fake (Mailpit): the code is read back from Mailpit's API."""
    monkeypatch.setattr(mail, "mailer", _real_mailer)
    email = email_of("marcus")
    before = {m["ID"] for m in mailpit_messages_to(email)}
    challenge = start(client, email).json()["challenge"]
    new = [m for m in mailpit_messages_to(email) if m["ID"] not in before]
    assert len(new) == 1 and new[0]["Subject"] == "Your int3 sign-in code"
    code = re.search(r"\b(\d{6})\b", mailpit_text(new[0]["ID"])).group(1)
    assert verify(client, challenge, code).status_code == 200


def _real_mailer():
    return mail.SmtpMailer(config.MAIL_SMTP_HOST, config.MAIL_SMTP_PORT, config.MAIL_SMTP_USER,
                           config.MAIL_SMTP_PASSWORD, config.MAIL_FROM, config.MAIL_SMTP_TLS)


# ── never revealing whether an email exists ─────────────────────────────────


def _shape(r):
    b = r.json()
    return r.status_code, tuple(sorted(b)), b.get("expires_in"), b.get("resend_after"), len(b.get("challenge", "")), \
        r.headers.get("content-type"), len(r.content)


def test_start_answers_every_email_the_same_and_sends_only_to_a_live_user(client, outbox):
    known = email_of("ada")
    inactive = email_of("marcus")
    with admin_tenant_conn("brindlewood", vector=False) as t:
        t.execute("UPDATE users SET active = false WHERE id = 'marcus'")
    cancelled = email_of("alex", "hollowmere")
    off = email_of("priya")
    with _control() as c:
        c.execute("UPDATE tenants SET cancelled_at = now() WHERE id = 'hollowmere'")
    shapes = {}
    for label, email in (("known", known), ("unknown", UNKNOWN), ("inactive", inactive),
                         ("cancelled", cancelled), ("garbage", "not an email at all")):
        shapes[label] = _shape(start(client, email))
    with _control() as c:  # a tenant with email codes off: priya's
        c.execute("UPDATE tenants SET signin_methods = '{invite}' WHERE id = 'brindlewood'")
    shapes["codes_off"] = _shape(start(client, off))
    assert len(set(shapes.values())) == 1, shapes
    assert [to for to, _ in outbox.sent] == [known]


def test_verify_on_an_unknown_emails_challenge_matches_a_real_wrong_code(client, outbox):
    real = start(client, email_of("ada")).json()["challenge"]
    ghost = start(client, UNKNOWN).json()["challenge"]
    for n in (4, 3):
        a, b = verify(client, real, "000000"), verify(client, ghost, "000000")
        assert a.status_code == b.status_code == 401
        assert a.json() == b.json() == {"error": "code_wrong_or_expired", "attempts_left": n}


# ── codes ───────────────────────────────────────────────────────────────────


def test_five_wrong_codes_kill_the_challenge_even_for_the_right_code_after(client, outbox):
    email = email_of("ada")
    challenge = start(client, email).json()["challenge"]
    [code] = outbox.codes_to(email)
    wrong = "111111" if code != "111111" else "222222"
    assert [verify(client, challenge, wrong).json()["attempts_left"] for _ in range(5)] == [4, 3, 2, 1, 0]
    r = verify(client, challenge, code)
    assert r.status_code == 401 and r.json() == {"error": "code_wrong_or_expired", "attempts_left": 0}
    assert _events(email).count("dead") == 1


def test_an_expired_code_is_refused(client, outbox):
    email = email_of("ada")
    challenge = start(client, email).json()["challenge"]
    with _control() as c:
        c.execute("UPDATE signin_challenges SET expires_at = now() - interval '1 second' WHERE id = %s", (challenge,))
    assert verify(client, challenge, outbox.codes_to(email)[0]).status_code == 401


def test_a_code_works_once(client, outbox):
    email = email_of("ada")
    challenge = start(client, email).json()["challenge"]
    code = outbox.codes_to(email)[0]
    assert verify(client, challenge, code).status_code == 200
    r = verify(client, challenge, code)
    assert r.status_code == 401 and r.json()["attempts_left"] == 0


def test_only_the_newest_code_of_an_email_works(client, outbox):
    email = email_of("ada")
    first = start(client, email).json()["challenge"]
    _age_challenges(email, 61)
    second = start(client, email).json()["challenge"]
    old, new = outbox.codes_to(email)
    assert verify(client, first, old).status_code == 401
    assert verify(client, second, new).status_code == 200


def test_a_code_is_bound_to_its_own_challenge(client, outbox):
    """ada's (right) code presented on marcus's live challenge is refused; marcus's own code still works."""
    a = start(client, email_of("ada")).json()["challenge"]
    m = start(client, email_of("marcus")).json()["challenge"]
    ada_code = outbox.codes_to(email_of("ada"))[0]
    marcus_code = outbox.codes_to(email_of("marcus"))[0]
    if ada_code == marcus_code:
        pytest.skip("the two random codes collided (1 in 10^6)")
    r = verify(client, m, ada_code)
    assert r.status_code == 401 and r.json()["attempts_left"] == 4
    assert verify(client, m, marcus_code).status_code == 200
    assert verify(client, a, ada_code).status_code == 200


def test_codes_are_stored_as_a_keyed_mac_not_a_plain_hash(client, outbox):
    email = email_of("ada")
    challenge = start(client, email).json()["challenge"]
    code = outbox.codes_to(email)[0]
    with _control() as c:
        row = c.execute("SELECT * FROM signin_challenges WHERE id = %s", (challenge,)).fetchone()
    plain = {hashlib.sha256(v.encode()).hexdigest() for v in (code, challenge + code, f"{challenge}:{code}")}
    assert row["code_mac"] not in plain and code not in str(row.values())
    assert email not in str(row.values()) and row["email_key"] != hashlib.sha256(email.encode()).hexdigest()


# ── limits and lockout ──────────────────────────────────────────────────────


def test_per_email_send_limits_answer_the_same_but_send_nothing(client, outbox, monkeypatch):
    email = email_of("ada")
    first = start(client, email)
    again = start(client, email)  # inside 60 s
    assert _shape(first) == _shape(again)
    assert len(outbox.codes_to(email)) == 1
    assert verify(client, first.json()["challenge"], outbox.codes_to(email)[0]).status_code == 200, \
        "a limited resend must not kill the code already sent"
    monkeypatch.setattr(config, "SIGNIN_EMAIL_GAP_SECONDS", 0)
    for _ in range(6):
        start(client, email)
    assert len(outbox.codes_to(email)) == config.SIGNIN_EMAIL_PER_HOUR
    with _control() as c:
        details = [r["detail"] for r in c.execute("SELECT detail FROM signin_audit WHERE event = 'rate_limited'")]
    assert "email_gap" in details and "email_hour" in details


def test_per_ip_limits_are_429(client, outbox, monkeypatch):
    monkeypatch.setattr(config, "SIGNIN_IP_START_PER_HOUR", 3)
    monkeypatch.setattr(config, "SIGNIN_IP_VERIFY_PER_HOUR", 2)
    codes = [start(client, UNKNOWN).status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429]
    assert start(client, UNKNOWN).json() == {"error": "rate_limited"}
    with _control() as c:
        challenge = str(c.execute("SELECT id FROM signin_challenges LIMIT 1").fetchone()["id"])
    assert [verify(client, challenge, "000000").status_code for _ in range(3)] == [401, 401, 429]


def test_the_global_circuit_breaker_stops_sending(client, outbox, monkeypatch, caplog):
    monkeypatch.setattr(config, "SIGNIN_GLOBAL_SEND_PER_HOUR", 1)
    start(client, email_of("ada"))
    with caplog.at_level(logging.ERROR, logger="launcher.signin"):
        r = start(client, email_of("marcus"))
    assert r.status_code == 200 and [to for to, _ in outbox.sent] == [email_of("ada")]
    assert "circuit breaker open" in caplog.text


def _kill_one(client, outbox, email):
    challenge = start(client, email).json()["challenge"]
    _age_challenges(email, 3600 * 3)  # past the gap and the hourly limit
    for _ in range(5):
        verify(client, challenge, "999999" if outbox.codes_to(email)[-1] != "999999" else "888888")


def test_three_dead_codes_lock_new_sign_ins_silently_until_unlocked(client, outbox, caplog, capsys):
    email = email_of("ada")
    with caplog.at_level(logging.ERROR, logger="launcher.signin"):
        for _ in range(3):
            _kill_one(client, outbox, email)
    assert _events(email).count("locked") == 1 and "sign-in lockout" in caplog.text
    sent = len(outbox.sent)
    r = start(client, email)
    assert r.status_code == 200 and len(outbox.sent) == sent  # same answer, nothing sent
    admin.main(["signin-unlock", "--email", email])
    assert "lockout lifted" in capsys.readouterr().out
    challenge = start(client, email).json()["challenge"]
    assert len(outbox.sent) == sent + 1
    assert verify(client, challenge, outbox.codes_to(email)[-1]).status_code == 200


def test_alarm_counts_for_monitoring_lockouts_breaker_and_a_full_queue(client, outbox, monkeypatch, capsys):
    """The numbers publish-backup-metrics.sh sends as the signin_lockouts_1h / signin_breaker_1h gauges
    (ops.sh signin-alert): `python -m app.launcher.signin --alarms-hours 1` prints '<lockouts> <breaker>'."""
    def printed():
        signin.main(["--alarms-hours", "1"])
        return capsys.readouterr().out.strip()

    assert signin.alarms(1) == {"lockouts": 0, "breaker": 0} and printed() == "0 0"
    for _ in range(3):
        _kill_one(client, outbox, email_of("ada"))
    assert signin.alarms(1) == {"lockouts": 1, "breaker": 0}

    monkeypatch.setattr(config, "SIGNIN_GLOBAL_SEND_PER_HOUR", 0)  # breaker open: nothing goes out
    start(client, email_of("marcus"))
    assert signin.alarms(1)["breaker"] == 1

    # the sender queue is full: the same 200 (every email alike), counted as held back
    monkeypatch.setattr(signin.SENDER, "submit", lambda job: False)
    full = [start(client, e) for e in (email_of("priya"), UNKNOWN)]
    assert [r.status_code for r in full] == [200, 200]
    assert _shape(full[0]) == _shape(full[1])
    assert printed() == "1 3"
    with _control() as c:  # an audit row with no email, tenant or user
        rows = c.execute("SELECT email_key, tenant_id, user_id FROM signin_audit WHERE detail = 'queue_full'"
                         ).fetchall()
    assert len(rows) == 2 and all(r["email_key"] is None and r["tenant_id"] is None for r in rows)
    with _control() as c:  # an hour later the gauges drop back to 0 and the alert closes
        c.execute("UPDATE signin_audit SET at = at - interval '61 minutes'")
    assert printed() == "0 0"


def test_the_device_cap_refuses_a_sixth_device(client, outbox, monkeypatch):
    monkeypatch.setattr(config, "SIGNIN_MAX_DEVICES", 1)
    email = email_of("ada")
    assert verify(client, start(client, email).json()["challenge"], outbox.codes_to(email)[-1]).status_code == 200
    _age_challenges(email, 61)
    r = verify(client, start(client, email).json()["challenge"], outbox.codes_to(email)[-1])
    assert r.status_code == 409 and r.json()["error"] == "too_many_devices"


# ── leavers, gating ─────────────────────────────────────────────────────────


def test_a_deactivated_user_gets_no_code_and_an_issued_code_stops_working(client, outbox):
    email = email_of("ada")
    challenge = start(client, email).json()["challenge"]
    code = outbox.codes_to(email)[0]
    with admin_tenant_conn("brindlewood", vector=False) as t:
        t.execute("UPDATE users SET active = false WHERE id = 'ada'")
    r = verify(client, challenge, code)
    assert r.status_code == 401 and r.json() == {"error": "code_wrong_or_expired", "attempts_left": 4}
    _age_challenges(email, 61)
    start(client, email)
    assert len(outbox.codes_to(email)) == 1


def test_turning_invites_off_refuses_and_expires_them_but_keeps_devices(client, outbox, capsys):
    with _control() as c:
        unused = tokens.mint_invite(c, "brindlewood", "priya", 1, "test")
        used = tokens.mint_invite(c, "brindlewood", "priya", 1, "test")
    pair = client.post("/launcher/auth/invite", json={"invite": used, "label": "pc", "platform": "windows"}).json()
    admin.main(["set-signin-methods", "--tenant", "brindlewood", "email_code"])
    assert "unused invite(s) expired" in capsys.readouterr().out
    with _control() as c:
        assert c.execute("SELECT count(*) AS n FROM launcher_invites WHERE tenant_id = 'brindlewood'"
                         " AND used_at IS NULL AND expires_at > now()").fetchone()["n"] == 0
    with _control() as c:
        fresh = tokens.mint_invite(c, "brindlewood", "priya", 1, "test")
    for code in (unused, fresh):
        r = client.post("/launcher/auth/invite", json={"invite": code, "label": "pc", "platform": "windows"})
        assert r.status_code == 401
    me = client.get("/launcher/me", headers={"Authorization": f"Bearer {pair['access_token']}"})
    assert me.status_code == 200
    with pytest.raises(SystemExit):
        admin.main(["set-signin-methods", "--tenant", "brindlewood", "microsoft"])


def test_deactivate_user_ends_an_email_code_device_and_refuses_new_codes(client, outbox, capsys):
    email = email_of("ada")
    pair = verify(client, start(client, email).json()["challenge"], outbox.codes_to(email)[0]).json()
    admin.main(["deactivate-user", "--tenant", "brindlewood", "--user", "ada"])
    assert "revoked 1 launcher device(s)" in capsys.readouterr().out
    assert client.get("/launcher/me", headers={"Authorization": f"Bearer {pair['access_token']}"}).status_code == 401
    assert client.post("/launcher/auth/refresh", json={"refresh_token": pair["refresh_token"]}).status_code == 401
    _age_challenges(email, 61)
    challenge = start(client, email).json()["challenge"]
    assert len(outbox.codes_to(email)) == 1  # nothing new sent
    assert verify(client, challenge, "123456").json() == {"error": "code_wrong_or_expired", "attempts_left": 4}


# ── logs and audit ──────────────────────────────────────────────────────────


def test_no_email_code_or_challenge_id_in_logs_or_audit(client, outbox, caplog):
    email = email_of("ada")
    with caplog.at_level(logging.DEBUG):
        a = start(client, email).json()["challenge"]
        g = start(client, UNKNOWN).json()["challenge"]
        code = outbox.codes_to(email)[0]
        verify(client, g, "123456")
        verify(client, a, code)
    text = caplog.text + " ".join(str(r.args) for r in caplog.records)
    for secret in (email, UNKNOWN, code, a, g):
        assert secret not in text
    with _control() as c:
        rows = c.execute("SELECT * FROM signin_audit").fetchall()
    dump = str(rows)
    assert rows and "@" not in dump and code not in dump and a not in dump and g not in dump


# ── M6-D12: the client address comes only from a trusted edge ───────────────


def test_per_ip_buckets_use_the_edge_header_only_from_a_trusted_peer(client, outbox, monkeypatch):
    from app.launcher import routes
    monkeypatch.setattr(config, "SIGNIN_IP_START_PER_HOUR", 1)

    def go(ip):
        return client.post(START, json={"email": UNKNOWN}, headers={"X-Int3-Client-IP": ip}).status_code

    # not trusted (no edge configured): the header is ignored, everyone shares one bucket
    assert [go("198.51.100.1"), go("198.51.100.2")] == [200, 429]
    with _control() as c:
        c.execute("DELETE FROM signin_challenges")
    monkeypatch.setattr(routes, "_trusted_peers", lambda: {"testclient"})  # TestClient's peer address
    assert [go("198.51.100.1"), go("198.51.100.2"), go("198.51.100.1")] == [200, 200, 429]
    with _control() as c:
        c.execute("DELETE FROM signin_challenges")
    assert [go("not-an-ip"), go("also bad")] == [200, 429]  # malformed = the shared bucket


def test_an_unknown_peer_name_is_not_trusted(monkeypatch):
    from app.launcher import routes
    monkeypatch.setattr(config, "SIGNIN_TRUSTED_PEERS", "no-such-edge.invalid, ")
    assert routes._trusted_peers() == set()


# ── signin-stats ────────────────────────────────────────────────────────────


def test_signin_stats_prints_counts_only(client, outbox, capsys, monkeypatch):
    email = email_of("ada")
    good = start(client, email).json()["challenge"]
    assert verify(client, good, outbox.codes_to(email)[0]).status_code == 200
    start(client, email)  # inside 60 s: rate_limited (email_gap)
    ghost = start(client, UNKNOWN).json()["challenge"]
    verify(client, ghost, "000000")
    capsys.readouterr()
    admin.main(["signin-stats", "--tenant", "brindlewood", "--days", "1"])
    out = capsys.readouterr().out
    assert "sign-in for tenant brindlewood, last 1 day(s) (counts only):" in out
    for line in ("email_code sent: 1", "email_code verified: 1", "email_code rate_limited (email_gap): 1",
                 "signed-in devices now, by method: email_code 1", "not attributable to a tenant (all tenants):",
                 "email_code start: 3", "email_code wrong_code: 1"):
        assert line in out, line
    assert "@" not in out and outbox.codes_to(email)[0] not in out and good not in out and ghost not in out
    with pytest.raises(SystemExit):
        admin.main(["signin-stats", "--tenant", "no_such_tenant"])


# ── add-user (M6-D3) ────────────────────────────────────────────────────────


def test_add_user_enforces_the_tenants_domains_and_the_new_person_can_sign_in(client, outbox, capsys):
    new = "new.starter@brindlewood.example"
    try:
        with pytest.raises(SystemExit, match="none set"):
            admin.main(["add-user", "--tenant", "brindlewood", "--email", new, "--name", "New Starter"])
        admin.main(["set-email-domains", "--tenant", "brindlewood", "brindlewood.example"])
        for bad in ("someone@gmail.example", "new.starter@brindlewood.example.evil", "not-an-email"):
            with pytest.raises(SystemExit):
                admin.main(["add-user", "--tenant", "brindlewood", "--email", bad, "--name", "X"])
        with pytest.raises(SystemExit, match="already belongs"):
            admin.main(["add-user", "--tenant", "brindlewood", "--email", email_of("ada"), "--name", "X"])
        with pytest.raises(SystemExit, match="no such scope"):
            admin.main(["add-user", "--tenant", "brindlewood", "--email", new, "--name", "X", "--scopes", "nope"])
        admin.main(["add-user", "--tenant", "brindlewood", "--email", "New.Starter@Brindlewood.example",
                    "--name", "New Starter"])
        assert "added new-starter@brindlewood, member of 1 scope(s)" in capsys.readouterr().out
        challenge = start(client, new).json()["challenge"]
        pair = verify(client, challenge, outbox.codes_to(new)[0]).json()
        me = client.get("/launcher/me", headers={"Authorization": f"Bearer {pair['access_token']}"}).json()
        assert me["user"]["id"] == "new-starter" and [b["id"] for b in me["brains"]] == ["company-wide"]
    finally:
        with _control() as c:
            c.execute("DELETE FROM identities WHERE email = %s", (new,))
            c.execute("UPDATE tenants SET email_domains = '{}' WHERE id = 'brindlewood'")
        with admin_tenant_conn("brindlewood", vector=False) as t:
            t.execute("DELETE FROM memberships WHERE user_id = 'new-starter'")
            t.execute("DELETE FROM users WHERE id = 'new-starter'")


# ── the server-wide "email sign-in available" flag (the launcher's first screen) ─────────────────────────

AVAILABLE = "/launcher/auth/email/available"


def _available(client):
    signin.forget_available()
    r = client.get(AVAILABLE)
    assert r.status_code == 200
    assert "public" in r.headers["cache-control"] and "max-age" in r.headers["cache-control"]
    assert set(r.json()) == {"email_signin_available"}, "the flag and nothing else: no tenant, user or email"
    return r.json()["email_signin_available"]


def test_email_signin_is_available_only_when_mail_is_configured_and_sending(client, outbox, monkeypatch):
    monkeypatch.setattr(config, "MAIL_SMTP_HOST", "mail.example")
    monkeypatch.setattr(config, "MAIL_FROM", "int3 <signin@example.com>")
    assert _available(client) is True, "configured, nothing sent yet: available"
    for host, sender in (("", "int3 <signin@example.com>"), ("mail.example", "")):
        monkeypatch.setattr(config, "MAIL_SMTP_HOST", host)
        monkeypatch.setattr(config, "MAIL_FROM", sender)
        assert _available(client) is False, "MAIL_* missing: not available"
    monkeypatch.setattr(config, "MAIL_SMTP_HOST", "mail.example")
    monkeypatch.setattr(config, "MAIL_FROM", "int3 <signin@example.com>")
    with _control() as c:
        signin.audit(c, "send_failed", detail="refused")
    assert _available(client) is False, "the latest send failed"
    with _control() as c:
        signin.audit(c, "sent")
    assert _available(client) is True, "a later send went out"
    for detail in ("breaker", "queue_full"):
        with _control() as c:
            signin.audit(c, "rate_limited", detail=detail)
        assert _available(client) is False, f"the sender is held back ({detail})"
    with _control() as c:
        signin.audit(c, "rate_limited", detail="email_hour")  # one email's own limit says nothing about mail
        c.execute("UPDATE signin_audit SET at = at - interval '16 minutes'")
    assert _available(client) is True, "old failures are forgotten, so the flag comes back by itself"
    monkeypatch.setattr(signin.SENDER, "pending", lambda: config.SIGNIN_SEND_QUEUE_MAX)
    assert _available(client) is False, "a full send queue"


def test_email_available_is_cached_and_needs_no_sign_in(client, outbox, monkeypatch):
    monkeypatch.setattr(config, "MAIL_SMTP_HOST", "mail.example")
    monkeypatch.setattr(config, "MAIL_FROM", "int3 <signin@example.com>")
    assert _available(client) is True
    with _control() as c:
        signin.audit(c, "send_failed", detail="refused")
    assert client.get(AVAILABLE).json()["email_signin_available"] is True, "cached for a while"
    signin.forget_available()
    assert client.get(AVAILABLE).json()["email_signin_available"] is False
