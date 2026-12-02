"""Local mode M3 (docs/LOCAL_MODE_DESIGN.md §3.4, L4): a model served on the user's own PC (Ollama etc.).
Real Postgres for the route tests, run in the tools container: scripts/run-tests.sh backend

Invariants proven here:
  - the policy tells the launcher to pin every Hermes side task to the local model, sets no fallback
    model for everyone, and never lets Hermes borrow a personal login while the model is local
  - with a local model, posture refuses any cloud credential Hermes could fall back to (an API key, a
    sign-in, a saved credential, an adoptable personal login), an unpinned side task and a fallback
    model, even when the company allows those credential kinds for cloud models
  - a launcher that does not report these fields is refused for a local model (fail closed), while its
    cloud-model reports still pass
  - adding a cloud key after launch makes the brain refuse at the next report
"""

from __future__ import annotations

import pytest

from app import config
from app.db import control_conn
from app.launcher import admin, brain_auth, local_policy
from app.tenants.admin import admin_conn

from .test_launcher import _bearer, _sign_in
from .test_launcher_local import _report, good_report, local_tenant  # noqa: F401  (fixture)

ALL_SOURCES = list(local_policy.CREDENTIAL_SOURCES)


def local_report(**change) -> dict:
    """What the M3 launcher reports for a well set-up Ollama model."""
    return {**good_report(), "model_provider": "custom", "credential_sources": ["local_endpoint"],
            "model_local": True, "aux_routes": {t: "local" for t in local_policy.AUX_TASKS},
            "fallback_providers_count": 0, "cloud_credentials": [],
            "network_fetches": dict(local_policy.LOCAL_MODEL_FETCHES), **change}


def _verdict(report: dict, allowed=local_policy.DEFAULT_ALLOWED_SOURCES) -> tuple[bool, list[str]]:
    return local_policy.evaluate(report, config.LOCAL_MCP_URL, allowed)


def test_policy_pins_side_tasks_for_a_local_model_and_sets_no_fallback(client, local_tenant):
    access = _sign_in(client, "priya")["access_token"]
    body = client.get("/launcher/local/policy", headers=_bearer(access)).json()
    assert body["config"]["fallback_providers"] == []
    lm = body["local_model"]
    assert lm["aux_tasks"] == list(local_policy.AUX_TASKS)
    assert {"vision", "compression", "background_review", "title_generation"} <= set(lm["aux_tasks"])
    assert lm["config"] == {"auth.adopt_external_logins": False, "model_catalog.enabled": False,
                            "plugins.auto_update_check_hours": 0, "updates.check": False}


def test_a_well_set_up_local_model_passes():
    assert _verdict(local_report()) == (True, [])
    # ...even for a company that allows every credential kind for cloud models
    assert _verdict(local_report(), ALL_SOURCES) == (True, [])


@pytest.mark.parametrize("change, needle", [
    ({"cloud_credentials": ["Hermes .env ANTHROPIC_API_KEY"]}, "ANTHROPIC_API_KEY"),
    ({"cloud_credentials": ["Hermes saved credential anthropic"]}, "cloud AI credentials"),
    ({"cloud_credentials": ["Hermes sign-in nous"]}, "Hermes sign-in nous"),
    ({"cloud_credentials": ["environment variable OPENROUTER_API_KEY"]}, "OPENROUTER_API_KEY"),
    ({"cloud_credentials": ["Claude Code login"]}, "Claude Code login"),
    ({"adopt_external_logins": True}, "borrow a Claude Code or ChatGPT login"),
    ({"aux_routes": {**{t: "local" for t in local_policy.AUX_TASKS}, "vision": "inherit"}}, "side tasks"),
    ({"aux_routes": {**{t: "local" for t in local_policy.AUX_TASKS}, "compression": "other"}}, "compression"),
    ({"aux_routes": {}}, "side tasks"),
    ({"fallback_providers_count": 1}, "fallback AI model"),
    ({"fallback_providers_count": None}, "fallback AI model"),
    ({"network_fetches": {**local_policy.LOCAL_MODEL_FETCHES, "model_catalog": True}}, "model_catalog"),
    ({"network_fetches": {**local_policy.LOCAL_MODEL_FETCHES, "plugin_update_check_hours": 24}}, "plugin_update_check_hours"),
    ({"network_fetches": {**local_policy.LOCAL_MODEL_FETCHES, "update_check": None}}, "update_check"),
])
def test_a_local_model_is_refused_while_anything_could_reach_a_cloud_model(change, needle):
    for allowed in (local_policy.DEFAULT_ALLOWED_SOURCES, ALL_SOURCES):
        ok, reasons = _verdict(local_report(**change), allowed)
        assert not ok and any(needle in r for r in reasons), (change, allowed, reasons)


def test_an_older_launcher_is_refused_for_a_local_model_only():
    old_local = {**good_report(), "model_provider": "custom", "credential_sources": ["local_endpoint"]}
    ok, reasons = _verdict(old_local)
    assert not ok and reasons == [local_policy.LOCAL_MODEL_OLD_LAUNCHER]
    for missing in ("cloud_credentials", "aux_routes", "fallback_providers_count", "network_fetches"):
        report = local_report()
        del report[missing]
        assert _verdict(report) == (False, [local_policy.LOCAL_MODEL_OLD_LAUNCHER]), missing
    # an older launcher with a cloud model is judged as before
    assert _verdict(good_report()) == (True, [])


def test_a_cloud_model_keeps_its_own_rules():
    cloud = {**good_report(), "model_local": False, "aux_routes": {}, "fallback_providers_count": 0,
             "cloud_credentials": ["Hermes .env ANTHROPIC_API_KEY"]}
    assert _verdict(cloud) == (True, [])  # a cloud key is the point of a cloud model
    ok, reasons = _verdict({**cloud, "fallback_providers_count": 2})
    assert not ok and any("fallback AI model" in r for r in reasons)


def _search_audit(retrieval_id: str) -> dict:
    """The search row, and whether its answer was validated (a validate_citations row for the retrieval)."""
    with control_conn() as c:
        row = c.execute("SELECT validated AS needs, claim_ids FROM brain_audit WHERE tool = 'search_brain'"
                        " AND retrieval_id = %s::uuid", (retrieval_id,)).fetchone()
        done = c.execute("SELECT count(*) AS n FROM brain_audit WHERE tool = 'validate_citations' AND validated"
                         " AND retrieval_id = %s::uuid", (retrieval_id,)).fetchone()["n"]
    return {"needs": row["needs"], "claim_ids": row["claim_ids"], "validated": done > 0}


def _launch(client, report: dict) -> tuple[str, str]:
    access = _sign_in(client, "priya")["access_token"]
    assert _report(client, access, report)["ok"]
    r = client.post("/launcher/local/launch", headers=_bearer(access))
    assert r.status_code == 200, r.text
    return access, r.json()["brain_token"]


def test_a_search_is_unvalidated_until_validate_citations_follows(client, local_tenant, capsys):
    _, brain = _launch(client, local_report())
    r = client.post("/v1/search", json={"query": "same-day dispatch cut-off"}, headers=_bearer(brain)).json()
    assert r["results"] and r["next_step"] == brain_auth.VALIDATE_NEXT  # a model on this PC is told
    row = _search_audit(r["retrieval_id"])
    assert row["needs"] is False and row["claim_ids"] and row["validated"] is False
    cited = [r["results"][0]["claimId"]]
    v = client.post("/v1/validate", json={"retrieval_id": r["retrieval_id"], "claim_ids": cited},
                    headers=_bearer(brain)).json()
    assert v["valid"] == cited
    assert _search_audit(r["retrieval_id"])["validated"] is True
    # a second search that is never validated stays marked
    r2 = client.post("/v1/search", json={"query": "returns window"}, headers=_bearer(brain)).json()
    assert _search_audit(r2["retrieval_id"])["validated"] is False
    # the operator report pairs them: at least r2 is unvalidated for priya
    with control_conn() as c:
        rows = {(x["tenant_id"], x["user_id"]): x for x in
                c.execute(brain_auth.UNVALIDATED_SQL, (1, "brindlewood", "brindlewood")).fetchall()}
    assert rows[("brindlewood", "priya")]["unvalidated"] >= 1


def test_a_cloud_model_gets_no_next_step_but_the_same_audit(client, local_tenant):
    _, brain = _launch(client, {**good_report(), "model_local": False, "aux_routes": {},
                                "fallback_providers_count": 0, "cloud_credentials": ["Hermes .env ANTHROPIC_API_KEY"]})
    r = client.post("/v1/search", json={"query": "same-day dispatch cut-off"}, headers=_bearer(brain)).json()
    assert r["next_step"] is None
    assert _search_audit(r["retrieval_id"])["validated"] is False


def test_unrecorded_versions_lists_what_launchers_report_until_recorded(client, local_tenant, capsys):
    access = _sign_in(client, "priya")["access_token"]
    r = client.post("/launcher/local/posture", json={"hermes_version": "Hermes Agent v9.9.9",
                                                     "package_version": "2099.1.2.0", "report": local_report()},
                    headers=_bearer(access))
    assert r.status_code == 200
    admin.main(["unrecorded-versions"])
    out = capsys.readouterr().out
    assert "2099.1.2.0  (Hermes Agent v9.9.9): 1 device(s), 1 tenant(s)" in out
    admin.main(["record-build", "--platform", "windows", "--package-version", "2099.1.2.0", "--release", "v0.23.5"])
    capsys.readouterr()
    try:
        admin.main(["unrecorded-versions"])
        assert "2099.1.2.0" not in capsys.readouterr().out
    finally:
        with admin_conn(config.CONTROL_DB) as c:
            c.execute("DELETE FROM hermes_desktop_builds WHERE package_version = '2099.1.2.0'")
    bad = client.post("/launcher/local/posture", json={"package_version": "2099 x; drop", "report": local_report()},
                      headers=_bearer(access))
    assert bad.status_code == 422


def test_adding_a_cloud_key_after_launch_stops_the_brain(client, local_tenant):
    session = _sign_in(client, "priya")
    access = session["access_token"]
    assert _report(client, access, local_report())["ok"]
    r = client.post("/launcher/local/launch", headers=_bearer(access))
    assert r.status_code == 200, r.text
    brain = r.json()["brain_token"]
    assert client.post("/v1/search", json={"query": "holidays"}, headers=_bearer(brain)).status_code == 200
    # the user adds a cloud key in Hermes; the launcher's 15 s watcher reports it
    verdict = _report(client, access, local_report(cloud_credentials=["Hermes .env OPENAI_API_KEY"]))
    assert not verdict["ok"] and any("OPENAI_API_KEY" in x for x in verdict["reasons"])
    r = client.post("/v1/search", json={"query": "holidays"}, headers=_bearer(brain))
    assert r.status_code == 403 and "OPENAI_API_KEY" in r.json()["detail"]
    # removing it again and reporting brings the brain back
    assert _report(client, access, local_report())["ok"]
    assert client.post("/v1/search", json={"query": "holidays"}, headers=_bearer(brain)).status_code == 200
