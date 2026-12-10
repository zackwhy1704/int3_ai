"""Operator commands for the launcher. Run with Postgres superuser credentials (tools/init
container), never from the API process.

    python -m app.launcher.admin invite --tenant brindlewood --user priya [--ttl-hours 72]
    python -m app.launcher.admin revoke-user --tenant brindlewood --user priya
    python -m app.launcher.admin deactivate-user --tenant brindlewood --user priya
    python -m app.launcher.admin record-build --platform windows --package-version <observed> --release v0.22.6
    python -m app.launcher.admin cancel-tenant --tenant brindlewood
    python -m app.launcher.admin reinstate-tenant --tenant brindlewood
    python -m app.launcher.admin unrecorded-versions [--days 7]
    python -m app.launcher.admin unvalidated-searches [--days 7] [--tenant brindlewood]
    python -m app.launcher.admin purge-memories [--days 30] [--tenant brindlewood]
    python -m app.launcher.admin set-launch-mode --tenant brindlewood --mode local|hosted
    python -m app.launcher.admin set-credential-sources --tenant brindlewood api_key,local_endpoint,hermes_oauth
    python -m app.launcher.admin ingest-add-source --tenant brindlewood --id ops-forward --scope operations [--cap 20]
    python -m app.launcher.admin ingest-sources [--tenant brindlewood]
    python -m app.launcher.admin ingest-expire
    python -m app.launcher.admin ingest-stats --tenant brindlewood [--days 7]
    python -m app.launcher.admin set-signin-methods --tenant brindlewood invite,email_code
    python -m app.launcher.admin set-email-domains --tenant brindlewood brindlewood.example
    python -m app.launcher.admin add-user --tenant brindlewood --email new.person@brindlewood.example --name "New Person" [--id newp] [--scopes company-wide,operations] [--admin]
    python -m app.launcher.admin signin-unlock --email someone@brindlewood.example
    python -m app.launcher.admin signin-stats --tenant brindlewood [--days 7]

M5 ingestion (docs/M5_M365_INGEST_DESIGN.md). `ingest-add-source` creates a forwarding source that feeds one
scope: a random address tag (the int3 forwarding address is <mailbox>+<tag>@<domain>) and the source's
placeholder proposer (an inactive tenant user that cannot sign in, M5-D3). `ingest-expire` applies the
retention (item text after INGEST_TEXT_DAYS, metadata after INGEST_META_DAYS, audit after INGEST_AUDIT_DAYS);
run it daily with purge-memories. `ingest-stats` prints, for pilot tuning, counts by outcome and by quarantine
category / drop reason over the last N days (from the audit, which holds no content). `cancel-tenant` also
revokes the tenant's sources, withdraws pending proposals that came from items and deletes every ingested
item at once.

`invite` prints a single-use invite LINK (<server>/invite#<code>) to deliver out of band (e.g.
WhatsApp). It expires after --ttl-hours (at most LAUNCHER_INVITE_MAX_HOURS). `revoke-user` ends unused invites and
every launcher device of that user (offboarding, lost laptop when they cannot do it themselves).
`deactivate-user` is the leaver path (M6-D9): it signs out every device and ends unused invites, then marks the
user inactive, so they cannot sign in again by any method and nothing keeps refreshing.
`record-build` records an OBSERVED official Hermes Desktop package version (the launcher shows it;
MSIX versions cannot be derived from the tag) against a release in hermes_compat, so the launcher
reports that build with the release's state instead of "untested".
`cancel-tenant` ends the company's access at once (every launcher device revoked, outstanding invites
expired; sign-in, refresh, launcher and brain tokens of a cancelled tenant are refused) and starts the
memory retention clock. `reinstate-tenant` undoes the cancellation only: devices stay signed out, old
invites stay expired, and purged memories stay gone. `purge-memories` deletes the
memories of every tenant cancelled more than MEMORY_RETENTION_DAYS (default 30) ago and audits it;
run it daily (e.g. a systemd timer on the VM). Both print counts only, never content.
`set-launch-mode` switches a company between hosted Hermes (a container per user on the VM) and local
mode (Hermes on each user's PC, docs/LOCAL_MODE_DESIGN.md); switching to hosted ends local brain tokens
at once (tokens.resolve_brain). `set-credential-sources` sets which kinds of AI model credential the
company's local Hermes may use (local_policy.CREDENTIAL_SOURCES). Both refuse to run until the control
database is at the current version (`python -m app.tenants.admin migrate`).

M6 sign-in (docs/M6_SIGNIN_DESIGN.md). `set-signin-methods` sets how the company's people may sign in to the
launcher (invite, email_code; microsoft later). Every tenant starts invite only (the schema default, for
tenants that existed before M6 too); email codes are on only after `set-signin-methods ... invite,email_code`.
Taking `invite` away also expires the tenant's unused invites in
the same transaction; signed-in devices stay signed in. `signin-unlock` lifts an email's sign-in lockout (3 dead
codes in 24 h); it is audited. `add-user` (M6-D3) adds a person who can then sign in with their work email:
the tenant user (active), their memberships (default: the company-wide brains) and the email identity. The
email's domain must be one of the tenant's `set-email-domains` list. `signin-stats` prints counts only (events by method, devices by method); sent
far above verified means the company's mail filter is probably holding the codes.
"""

import argparse
import collections
import getpass
import os
import re
import secrets
from urllib.parse import urlsplit

from .. import config, migrations
from ..db import control_conn
from ..ingest import store as ingest_store
from ..tenants.admin import admin_conn, admin_tenant_conn
from . import brain_auth, local_policy, memory, signin, tokens


def _require_secure(url: str) -> str:
    """No plain-http fallback: http is accepted for loopback only (local stack / tests)."""
    parts = urlsplit(url)
    if parts.scheme == "https" or (
        parts.scheme == "http" and parts.hostname in ("127.0.0.1", "localhost", "::1")
    ):
        return url
    raise SystemExit(f"refusing a non-https server URL: {url}")


def _require_control_current(control) -> None:
    at = migrations.current(control)
    if at < migrations.CONTROL_VERSION:
        raise SystemExit(f"the control database is at v{at}; this code needs v{migrations.CONTROL_VERSION}."
                         " Run `python -m app.tenants.admin migrate` first.")


def _tenant(control, tenant_id: str) -> dict:
    row = control.execute("SELECT id, launch_mode, cancelled_at, allowed_credential_sources, signin_methods,"
                          " email_domains"
                          " FROM tenants"
                          " WHERE id = %s", (tenant_id,)).fetchone()
    if row is None:
        raise SystemExit(f"no tenant {tenant_id}")
    return row


def _sources(text: str) -> list[str]:
    """Comma-separated credential sources -> a validated list in the canonical order."""
    given = [s.strip() for s in text.split(",") if s.strip()]
    if not given:
        raise SystemExit("give at least one credential source, e.g. api_key,local_endpoint,hermes_oauth")
    unknown = sorted(set(given) - set(local_policy.CREDENTIAL_SOURCES))
    if unknown:
        raise SystemExit(f"unknown credential source(s): {', '.join(unknown)}."
                         f" Known: {', '.join(local_policy.CREDENTIAL_SOURCES)}")
    return [s for s in local_policy.CREDENTIAL_SOURCES if s in given]


_LABEL = re.compile(r"[a-z][a-z0-9_:]{0,39}")
_BROKEN_DOWN = ("quarantined", "sensitive", "dropped", "error")


def _label(action: str, detail: str | None) -> str:
    """The category of one audit row, never its content: quarantine / model-sensitive categories and drop
    reasons are fixed labels; an error is reduced to its exception class. Anything else is 'other'."""
    if not detail:
        return "-"
    if action == "error":
        detail = detail.rsplit(": ", 1)[-1]
        return detail if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]{0,59}", detail) else "other"
    return detail if _LABEL.fullmatch(detail) else "other"


_DOMAIN_RE = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
_EMAIL_RE = re.compile(r"^[a-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@([a-z0-9.-]+)$")


def _add_user(control, a) -> None:
    """M6-D3: one person who can sign in with their work email. Tenant user + memberships first (one tenant
    transaction), then the identity; if the identity cannot be written the tenant user is removed again."""
    t = _tenant(control, a.tenant)
    if t["cancelled_at"] is not None:
        raise SystemExit(f"tenant {a.tenant} is cancelled")
    email = a.email.strip().lower()
    m = _EMAIL_RE.match(email)
    if not m:
        raise SystemExit("that is not an email address")
    if m.group(1) not in t["email_domains"]:
        raise SystemExit(f"{m.group(1)} is not one of tenant {a.tenant}'s email domains"
                         f" ({','.join(t['email_domains']) or 'none set: use set-email-domains'})")
    if control.execute("SELECT 1 FROM identities WHERE email = %s", (email,)).fetchone():
        raise SystemExit("that email already belongs to a user")
    user_id = a.id or re.sub(r"[^a-z0-9_-]", "-", email.split("@")[0])[:40].strip("-")
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,39}", user_id):
        raise SystemExit(f"bad user id {user_id!r}: use --id")
    with admin_tenant_conn(a.tenant, vector=False) as tc:
        with tc.transaction():
            if tc.execute("SELECT 1 FROM users WHERE id = %s", (user_id,)).fetchone():
                raise SystemExit(f"user id {user_id} is taken in {a.tenant}: use --id")
            if a.scopes:
                scopes = [x.strip() for x in a.scopes.split(",") if x.strip()]
                known = {r["id"] for r in tc.execute("SELECT id FROM scopes WHERE id = ANY(%s)", (scopes,))}
                if set(scopes) - known:
                    raise SystemExit(f"no such scope(s): {', '.join(sorted(set(scopes) - known))}")
            else:
                scopes = [r["id"] for r in tc.execute("SELECT id FROM scopes WHERE kind = 'everyone' ORDER BY id")]
            tc.execute("INSERT INTO users (id, name, title, email, is_admin) VALUES (%s, %s, %s, %s, %s)",
                       (user_id, a.name, a.title, email, a.admin))
            for sc in scopes:
                tc.execute("INSERT INTO memberships (user_id, scope_id) VALUES (%s, %s)", (user_id, sc))
        try:
            control.execute("INSERT INTO identities (email, tenant_id, user_id) VALUES (%s, %s, %s)",
                            (email, a.tenant, user_id))
        except Exception:
            with tc.transaction():
                tc.execute("DELETE FROM memberships WHERE user_id = %s", (user_id,))
                tc.execute("DELETE FROM users WHERE id = %s", (user_id,))
            raise
    print(f"added {user_id}@{a.tenant}{' (admin)' if a.admin else ''}, member of {len(scopes)} scope(s);"
          f" they can sign in to the launcher with their work email"
          f"{'' if 'email_code' in t['signin_methods'] else ' once email_code is in set-signin-methods'}")


def _signin_stats(control, tenant_id: str, days: int) -> list[str]:
    """M6: sign-in counts for one tenant over the last `days` days, from signin_audit (no email, code or
    challenge id is stored). Events before the email is known to be a user's (start, per-IP limits) and the
    lockouts carry no tenant: they are shown separately, for all tenants. "sent" much higher than "verified"
    means the company's mail filter is likely eating the codes."""
    rows = control.execute(
        "SELECT tenant_id IS NULL AS global, method, event, coalesce(detail, '') AS detail, count(*) AS n"
        " FROM signin_audit WHERE at > now() - make_interval(days => %s) AND (tenant_id = %s OR tenant_id IS NULL)"
        " GROUP BY 1, 2, 3, 4 ORDER BY 1, 2, 3, 4", (days, tenant_id)).fetchall()
    devices = control.execute(
        "SELECT method, count(*) AS n FROM launcher_devices WHERE tenant_id = %s AND revoked_at IS NULL"
        " GROUP BY method ORDER BY method", (tenant_id,)).fetchall()
    out = [f"sign-in for tenant {tenant_id}, last {days} day(s) (counts only):"]

    def section(rs):
        for r in rs:
            # detail is a limit name for rate_limited; free text (an SMTP error type, an operator) otherwise
            label = f" ({r['detail']})" if r["event"] == "rate_limited" and r["detail"] else ""
            out.append(f"  {r['method']} {r['event']}{label}: {r['n']}")
    mine = [r for r in rows if not r["global"]]
    section(mine)
    if not mine:
        out.append("  (nothing)")
    out.append("  signed-in devices now, by method: "
               + (", ".join(f"{d['method']} {d['n']}" for d in devices) or "none"))
    other = [r for r in rows if r["global"]]
    if other:
        out.append("  not attributable to a tenant (all tenants):")
        section(other)
    return out


def _ingest_stats(control, tenant_id: str, days: int) -> list[str]:
    """Counts by outcome and by category for one tenant's sources over the last `days` days. Rows with no
    tenant (a forward to an unknown address, a given-up message) cannot be attributed and are counted
    separately for all tenants."""
    rows = control.execute(
        "SELECT action, detail, count, input_tokens, output_tokens, tenant_id FROM ingest_audit"
        " WHERE at > now() - make_interval(days => %s) AND (tenant_id = %s OR tenant_id IS NULL)"
        " AND action <> 'expired'", (days, tenant_id)).fetchall()
    by_action: collections.Counter = collections.Counter()
    by_label: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    unattributed: collections.Counter = collections.Counter()
    tokens = [0, 0]
    for r in rows:
        if r["tenant_id"] is None:
            unattributed[f"{r['action']} {_label(r['action'], r['detail'])}"] += r["count"]
            continue
        by_action[r["action"]] += r["count"]
        if r["action"] in _BROKEN_DOWN:
            by_label[r["action"]][_label(r["action"], r["detail"])] += r["count"]
        tokens[0] += r["input_tokens"] or 0
        tokens[1] += r["output_tokens"] or 0
    out = [f"ingestion for tenant {tenant_id}, last {days} day(s) (counts only):"]
    for action, n in sorted(by_action.items()):
        out.append(f"  {action}: {n}")
        for label, m in sorted(by_label.get(action, {}).items()):
            out.append(f"      {label}: {m}")
    if not by_action:
        out.append("  (nothing)")
    out.append(f"  model tokens: {tokens[0]} in, {tokens[1]} out")
    if unattributed:
        out.append("  not attributable to a tenant (all tenants):")
        for k, n in sorted(unattributed.items()):
            out.append(f"      {k}: {n}")
    return out


# `microsoft` is M6 phase C; not settable until it exists.
SIGNIN_SETTABLE = ("invite", "email_code")


def _signin_methods(text: str) -> list[str]:
    got = [m.strip() for m in text.split(",") if m.strip()]
    bad = [m for m in got if m not in SIGNIN_SETTABLE]
    if bad or not got:
        raise SystemExit(f"sign-in methods must be a non-empty subset of {','.join(SIGNIN_SETTABLE)}")
    return [m for m in SIGNIN_SETTABLE if m in got]


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="python -m app.launcher.admin")
    sub = ap.add_subparsers(dest="cmd", required=True)
    inv = sub.add_parser("invite")
    inv.add_argument("--tenant", required=True)
    inv.add_argument("--user", required=True)
    inv.add_argument("--ttl-hours", type=float, default=72.0)
    # The invite is delivered as a LINK: <server>/invite#<code>. The launcher takes the server from
    # the link's origin and the code from the fragment (a fragment is never sent in an HTTP request,
    # so a browser or proxy that sees the link never logs the code).
    inv.add_argument("--server-url", default=os.environ.get("LAUNCHER_PUBLIC_URL", "http://127.0.0.1:8100"))
    ssm = sub.add_parser("set-signin-methods")
    ssm.add_argument("--tenant", required=True)
    ssm.add_argument("methods", help="comma-separated: " + ",".join(SIGNIN_SETTABLE))
    sul = sub.add_parser("signin-unlock")
    sul.add_argument("--email", required=True)
    dea = sub.add_parser("deactivate-user")
    dea.add_argument("--tenant", required=True)
    dea.add_argument("--user", required=True)
    rev = sub.add_parser("revoke-user")
    rev.add_argument("--tenant", required=True)
    rev.add_argument("--user", required=True)
    rb = sub.add_parser("record-build")
    rb.add_argument("--platform", required=True, choices=["windows", "macos"])
    rb.add_argument("--package-version", required=True)
    rb.add_argument("--release", required=True)
    ct = sub.add_parser("cancel-tenant")
    ct.add_argument("--tenant", required=True)
    rt = sub.add_parser("reinstate-tenant")
    rt.add_argument("--tenant", required=True)
    uv = sub.add_parser("unrecorded-versions")
    uv.add_argument("--days", type=int, default=7)
    us = sub.add_parser("unvalidated-searches")
    us.add_argument("--days", type=int, default=7)
    us.add_argument("--tenant", default=None)
    pm = sub.add_parser("purge-memories")
    pm.add_argument("--days", type=int, default=None)
    pm.add_argument("--tenant", default=None, help="only this (cancelled) tenant; required for --days below"
                    " MEMORY_RETENTION_DAYS")
    lm = sub.add_parser("set-launch-mode")
    lm.add_argument("--tenant", required=True)
    lm.add_argument("--mode", required=True, choices=["local", "hosted"])
    cs = sub.add_parser("set-credential-sources")
    cs.add_argument("--tenant", required=True)
    cs.add_argument("sources", help="comma-separated: " + ",".join(local_policy.CREDENTIAL_SOURCES))
    ias = sub.add_parser("ingest-add-source")
    ias.add_argument("--tenant", required=True)
    ias.add_argument("--id", required=True, help="lowercase letters, digits, hyphens")
    ias.add_argument("--scope", required=True)
    ias.add_argument("--cap", type=int, default=config.INGEST_DAILY_CAP)
    ils = sub.add_parser("ingest-sources")
    ils.add_argument("--tenant", default=None)
    sub.add_parser("ingest-expire")
    ist = sub.add_parser("ingest-stats")
    ist.add_argument("--tenant", required=True)
    ist.add_argument("--days", type=int, default=7)
    sed = sub.add_parser("set-email-domains")
    sed.add_argument("--tenant", required=True)
    sed.add_argument("domains", help="comma-separated, e.g. example.com,example.co.uk")
    adu = sub.add_parser("add-user")
    adu.add_argument("--tenant", required=True)
    adu.add_argument("--email", required=True)
    adu.add_argument("--name", required=True)
    adu.add_argument("--id", help="user id (default: from the email's local part)")
    adu.add_argument("--title", default="")
    adu.add_argument("--scopes", help="comma-separated scope ids (default: every company-wide scope)")
    adu.add_argument("--admin", action="store_true")
    sst = sub.add_parser("signin-stats")
    sst.add_argument("--tenant", required=True)
    sst.add_argument("--days", type=int, default=7)
    a = ap.parse_args(argv)

    if a.cmd == "ingest-expire":
        # The brain's own roles (int3-ingest-expire.timer runs this in the brain container): no admin secret.
        with control_conn() as control:
            tids = [r["id"] for r in control.execute("SELECT DISTINCT tenant_id AS id FROM ingest_sources")]
        out = ingest_store.expire(tids)
        print(f"ingest retention: {out['text_expired']} item text(s) expired, {out['meta_deleted']} old item"
              f" record(s) deleted, {out['audit_deleted']} audit row(s) deleted")
        # M6 sign-in retention rides on the same daily timer: challenges after a day, audit after SIGNIN_AUDIT_DAYS.
        with control_conn() as control:
            n = control.execute("SELECT expire_signin(%s) AS n", (config.SIGNIN_AUDIT_DAYS,)).fetchone()["n"]
        print(f"sign-in retention: {n} audit row(s) deleted")
        return

    if a.cmd == "purge-memories":
        try:
            done = memory.purge_cancelled(a.days, a.tenant)
        except ValueError as e:
            raise SystemExit(str(e)) from None
        for tenant_id, n in done:
            print(f"purged {n} memor{'y' if n == 1 else 'ies'} of cancelled tenant {tenant_id}")
        print(f"{len(done)} cancelled tenant(s) past retention")
        return

    with admin_conn(config.CONTROL_DB) as control:
        if a.cmd == "invite":
            server_url = _require_secure(a.server_url)
            try:
                code = tokens.mint_invite(
                    control, a.tenant, a.user, a.ttl_hours, f"operator:{getpass.getuser()}"
                )
            except ValueError as e:
                raise SystemExit(str(e)) from None
            print(f"single-use launcher invite for {a.user}@{a.tenant}"
                  f" (expires in {min(a.ttl_hours, config.LAUNCHER_INVITE_MAX_HOURS):g}h):")
            print(f"  {server_url.rstrip('/')}/invite#{code}")
        elif a.cmd == "record-build":
            if not all(part.isdigit() for part in a.package_version.split(".")):
                raise SystemExit("package version must be dotted digits, e.g. 2026.7300.1.0")
            known = control.execute(
                "SELECT state, local_state FROM hermes_compat WHERE release = %s", (a.release,)
            ).fetchone()
            if known is None:
                raise SystemExit(f"release {a.release} is not in hermes_compat")
            control.execute(
                "INSERT INTO hermes_desktop_builds (platform, package_version, release)"
                " VALUES (%s, %s, %s) ON CONFLICT (platform, package_version)"
                " DO UPDATE SET release = EXCLUDED.release",
                (a.platform, a.package_version, a.release),
            )
            print(f"recorded {a.platform} Hermes Desktop {a.package_version} = {a.release}"
                  f" (launcher will report: hosted {known['state']}, local {known['local_state']})")
        elif a.cmd == "set-launch-mode":
            _require_control_current(control)
            t = _tenant(control, a.tenant)
            if a.mode == "local" and t["cancelled_at"] is not None:
                raise SystemExit(f"tenant {a.tenant} is cancelled; it cannot be switched to local mode")
            control.execute("UPDATE tenants SET launch_mode = %s WHERE id = %s", (a.mode, a.tenant))
            backends = control.execute("SELECT count(*) AS n FROM user_backends WHERE tenant_id = %s",
                                       (a.tenant,)).fetchone()["n"]
            print(f"tenant {a.tenant}: launch mode {t['launch_mode']} -> {a.mode}")
            if a.mode == "local" and backends:
                print(f"  note: {backends} hosted per-user backend(s) still exist; local mode does not use"
                      " them (remove them separately if the company will not switch back)")
            if a.mode == "hosted" and t["launch_mode"] == "local":
                print("  local-mode brain tokens of this tenant stop working at once")
        elif a.cmd == "set-signin-methods":
            _require_control_current(control)
            t = _tenant(control, a.tenant)
            new = _signin_methods(a.methods)
            with control.transaction():
                control.execute("UPDATE tenants SET signin_methods = %s WHERE id = %s", (new, a.tenant))
                expired = 0
                if "invite" not in new:
                    expired = control.execute(
                        "UPDATE launcher_invites SET expires_at = now() WHERE tenant_id = %s AND used_at IS NULL"
                        " AND expires_at > now()", (a.tenant,)).rowcount
            print(f"tenant {a.tenant}: sign-in methods {','.join(t['signin_methods'])} -> {','.join(new)}")
            if "invite" not in new:
                print(f"  invites refused from now on; {expired} unused invite(s) expired; signed-in devices stay")
        elif a.cmd == "signin-unlock":
            _require_control_current(control)
            was = signin.unlock(control, a.email, f"operator:{getpass.getuser()}")
            print("sign-in lockout lifted" if was else "no active lockout for that email (recorded anyway)")
        elif a.cmd == "set-credential-sources":
            _require_control_current(control)
            t = _tenant(control, a.tenant)
            new = _sources(a.sources)
            control.execute("UPDATE tenants SET allowed_credential_sources = %s WHERE id = %s", (new, a.tenant))
            print(f"tenant {a.tenant}: credential sources {','.join(t['allowed_credential_sources'])}"
                  f" -> {','.join(new)}")
            if "personal_login" in new:
                print("  note: personal_login lets Hermes use an employee's own Claude Code / ChatGPT login")
            print("  takes effect at each user's next launch (the launcher reports, the server checks)")
        elif a.cmd == "cancel-tenant":
            row = control.execute(
                "UPDATE tenants SET cancelled_at = coalesce(cancelled_at, now()) WHERE id = %s"
                " RETURNING cancelled_at", (a.tenant,)).fetchone()
            if row is None:
                raise SystemExit(f"no tenant {a.tenant}")
            devices = control.execute(
                "SELECT id FROM launcher_devices WHERE tenant_id = %s AND revoked_at IS NULL", (a.tenant,)
            ).fetchall()
            for d in devices:
                tokens.revoke_device(control, d["id"])
            # Invites not yet used are expired too, so reinstating the tenant later revives none of them.
            invites = control.execute(
                "UPDATE launcher_invites SET expires_at = now() WHERE tenant_id = %s AND used_at IS NULL"
                " AND expires_at > now()", (a.tenant,)).rowcount
            ingest = ingest_store.purge_tenant(admin_tenant_conn, control, a.tenant)
            print(f"tenant {a.tenant} cancelled at {row['cancelled_at'].isoformat()}; revoked"
                  f" {len(devices)} launcher device(s) and {invites} outstanding invite(s);"
                  f" memories purge after {config.MEMORY_RETENTION_DAYS} days")
            print(f"  ingestion: {ingest['sources_revoked']} source(s) revoked, {ingest['proposals_withdrawn']}"
                  f" pending proposal(s) withdrawn, {ingest['items_deleted']} item(s) deleted")
        elif a.cmd == "ingest-add-source":
            _require_control_current(control)
            t = _tenant(control, a.tenant)
            if t["cancelled_at"] is not None:
                raise SystemExit(f"tenant {a.tenant} is cancelled")
            if a.cap < 1:
                raise SystemExit("--cap must be at least 1")
            proposer = f"src-{a.id}"
            with admin_tenant_conn(a.tenant, vector=False) as tc:
                scope = tc.execute("SELECT name FROM scopes WHERE id = %s", (a.scope,)).fetchone()
                if scope is None:
                    raise SystemExit(f"no scope {a.scope} in tenant {a.tenant}")
                tag = secrets.token_hex(12)
                try:
                    control.execute(
                        "INSERT INTO ingest_sources (id, tenant_id, kind, scope_id, label, address_tag,"
                        " proposer_user_id, daily_cap) VALUES (%s, %s, 'forward', %s, 'Email: forwarded', %s, %s, %s)",
                        (a.id, a.tenant, a.scope, tag, proposer, a.cap))
                except Exception as e:  # duplicate id or a bad id pattern
                    raise SystemExit(f"cannot add source {a.id}: {str(e).splitlines()[0]}") from None
                # The placeholder proposer: an inactive user with no identity row, so nobody can sign in as it.
                tc.execute(
                    "INSERT INTO users (id, name, title, email, active) VALUES (%s, 'Email: forwarded',"
                    " 'int3 ingestion source', %s, false) ON CONFLICT (id) DO NOTHING",
                    (proposer, f"{proposer}@ingest.invalid"))
            print(f"source {a.id}: forwarded email -> scope {a.scope} ({scope['name']}), cap {a.cap}/day,"
                  f" proposer {proposer}")
            print(f"  address tag: {tag} (forwarding address: <ingest mailbox>+{tag}@<mail domain>)")
        elif a.cmd == "ingest-sources":
            _require_control_current(control)
            rows = control.execute(
                "SELECT id, tenant_id, kind, scope_id, daily_cap, state FROM ingest_sources"
                " WHERE %s::text IS NULL OR tenant_id = %s ORDER BY tenant_id, id", (a.tenant, a.tenant)).fetchall()
            for r in rows:
                print(f"{r['tenant_id']}/{r['id']}: {r['kind']} -> {r['scope_id']}, cap {r['daily_cap']}/day, {r['state']}")
            print(f"{len(rows)} source(s)")
        elif a.cmd == "ingest-stats":
            _require_control_current(control)
            _tenant(control, a.tenant)
            if a.days < 1:
                raise SystemExit("--days must be at least 1")
            for line in _ingest_stats(control, a.tenant, a.days):
                print(line)
        elif a.cmd == "set-email-domains":
            _require_control_current(control)
            t = _tenant(control, a.tenant)
            domains = sorted({d.strip().lower() for d in a.domains.split(",") if d.strip()})
            bad = [d for d in domains if not _DOMAIN_RE.match(d)]
            if bad or not domains:
                raise SystemExit(f"not a domain: {', '.join(bad) or '(none given)'}")
            control.execute("UPDATE tenants SET email_domains = %s WHERE id = %s", (domains, a.tenant))
            print(f"tenant {a.tenant}: email domains {','.join(t['email_domains']) or '(none)'} -> {','.join(domains)}")
        elif a.cmd == "add-user":
            _require_control_current(control)
            _add_user(control, a)
        elif a.cmd == "signin-stats":
            _require_control_current(control)
            _tenant(control, a.tenant)
            if a.days < 1:
                raise SystemExit("--days must be at least 1")
            for line in _signin_stats(control, a.tenant, a.days):
                print(line)
        elif a.cmd == "unrecorded-versions":
            # Hermes packages local-mode launchers reported lately that record-build has not mapped to a
            # release in hermes_compat (the Store auto-updates; each one needs testing, then record-build).
            rows = control.execute(
                "SELECT p.package_version, max(p.hermes_version) AS cli, count(*) AS devices,"
                " count(DISTINCT d.tenant_id) AS tenants, max(p.reported_at) AS last_seen"
                " FROM launcher_posture p JOIN launcher_devices d ON d.id = p.device_id"
                " WHERE p.reported_at > now() - make_interval(days => %s) AND p.package_version <> ''"
                " AND NOT EXISTS (SELECT 1 FROM hermes_desktop_builds b JOIN hermes_compat c ON c.release = b.release"
                "  WHERE b.package_version = p.package_version)"
                " GROUP BY p.package_version ORDER BY max(p.reported_at) DESC", (a.days,)).fetchall()
            for r in rows:
                print(f"{r['package_version']}  ({r['cli'] or 'no CLI version'}): {r['devices']} device(s),"
                      f" {r['tenants']} tenant(s), last seen {r['last_seen']:%Y-%m-%d %H:%M}Z")
            print(f"{len(rows)} unrecorded Hermes version(s) in the last {a.days} days"
                  + (": test each, then record-build" if rows else ""))
        elif a.cmd == "unvalidated-searches":
            # Local mode: brain searches whose answer was never checked with validate_citations (counts only).
            rows = control.execute(brain_auth.UNVALIDATED_SQL, (a.days, a.tenant, a.tenant)).fetchall()
            for r in rows:
                print(f"{r['tenant_id']}/{r['user_id']}: {r['unvalidated']} of {r['searches']} search(es) unvalidated")
            print(f"{sum(r['unvalidated'] for r in rows)} unvalidated of {sum(r['searches'] for r in rows)}"
                  f" local-mode search(es) in the last {a.days} days")
        elif a.cmd == "reinstate-tenant":
            t = _tenant(control, a.tenant)
            if t["cancelled_at"] is None:
                raise SystemExit(f"tenant {a.tenant} is not cancelled")
            purged = control.execute(
                "SELECT coalesce(sum(count), 0) AS n FROM memory_audit WHERE tenant_id = %s"
                " AND action = 'purge' AND at >= %s", (a.tenant, t["cancelled_at"])).fetchone()["n"]
            control.execute("UPDATE tenants SET cancelled_at = NULL WHERE id = %s", (a.tenant,))
            print(f"tenant {a.tenant} reinstated (cancelled since {t['cancelled_at'].isoformat()});"
                  f" {purged} memor{'y was' if purged == 1 else 'ies were'} purged meanwhile")
            print("  every launcher device stays signed out and old invites stay expired: invite each user again")
        else:  # revoke-user, deactivate-user
            if a.cmd == "deactivate-user":
                _tenant(control, a.tenant)
                with admin_tenant_conn(a.tenant, vector=False) as t:
                    if t.execute("SELECT 1 FROM users WHERE id = %s", (a.user,)).fetchone() is None:
                        raise SystemExit(f"no user {a.user} in tenant {a.tenant}")
            # One control transaction: every device and unused invite ends together. The users row is in the
            # tenant database (no cross-database transaction), so it is marked inactive AFTER this commits: a
            # failure in between leaves the user signed out everywhere, never the other way round.
            with control.transaction():
                devices = control.execute(
                    "SELECT id FROM launcher_devices WHERE tenant_id = %s AND user_id = %s"
                    " AND revoked_at IS NULL",
                    (a.tenant, a.user),
                ).fetchall()
                for d in devices:
                    tokens.revoke_device(control, d["id"])
                # an unused invite must not outlive the revocation
                invites = control.execute(
                    "UPDATE launcher_invites SET expires_at = now() WHERE tenant_id = %s AND user_id = %s"
                    " AND used_at IS NULL AND expires_at > now()", (a.tenant, a.user)).rowcount
            print(f"revoked {len(devices)} launcher device(s) and {invites} unused invite(s) for {a.user}@{a.tenant}")
            if a.cmd == "deactivate-user":
                with admin_tenant_conn(a.tenant, vector=False) as t:
                    t.execute("UPDATE users SET active = false WHERE id = %s", (a.user,))
                print(f"{a.user}@{a.tenant} deactivated: no sign-in by any method, no refresh, no data access")


if __name__ == "__main__":
    main()
