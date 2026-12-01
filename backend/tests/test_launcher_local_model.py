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
from app.launcher import local_policy

from .test_launcher import _bearer, _sign_in
from .test_launcher_local import _report, good_report, local_tenant  # noqa: F401  (fixture)

ALL_SOURCES = list(local_policy.CREDENTIAL_SOURCES)


def local_report(**change) -> dict:
    """What the M3 launcher reports for a well set-up Ollama model."""
    return {**good_report(), "model_provider": "custom", "credential_sources": ["local_endpoint"],
            "model_local": True, "aux_routes": {t: "local" for t in local_policy.AUX_TASKS},
            "fallback_providers_count": 0, "cloud_credentials": [], **change}


def _verdict(report: dict, allowed=local_policy.DEFAULT_ALLOWED_SOURCES) -> tuple[bool, list[str]]:
    return local_policy.evaluate(report, config.LOCAL_MCP_URL, allowed)


def test_policy_pins_side_tasks_for_a_local_model_and_sets_no_fallback(client, local_tenant):
    access = _sign_in(client, "priya")["access_token"]
    body = client.get("/launcher/local/policy", headers=_bearer(access)).json()
    assert body["config"]["fallback_providers"] == []
    lm = body["local_model"]
    assert lm["aux_tasks"] == list(local_policy.AUX_TASKS)
    assert {"vision", "compression", "background_review", "title_generation"} <= set(lm["aux_tasks"])
    assert lm["config"] == {"auth.adopt_external_logins": False}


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
])
def test_a_local_model_is_refused_while_anything_could_reach_a_cloud_model(change, needle):
    for allowed in (local_policy.DEFAULT_ALLOWED_SOURCES, ALL_SOURCES):
        ok, reasons = _verdict(local_report(**change), allowed)
        assert not ok and any(needle in r for r in reasons), (change, allowed, reasons)


def test_an_older_launcher_is_refused_for_a_local_model_only():
    old_local = {**good_report(), "model_provider": "custom", "credential_sources": ["local_endpoint"]}
    ok, reasons = _verdict(old_local)
    assert not ok and reasons == [local_policy.LOCAL_MODEL_OLD_LAUNCHER]
    for missing in ("cloud_credentials", "aux_routes", "fallback_providers_count"):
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
