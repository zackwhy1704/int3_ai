# M5 phase 0 end-to-end (local stack, synthetic data)

Proves the forwarding path on the loopback local-mode stack (`deploy/hermes/docker-compose.yml`, profile
`local-mode`): a normal forwarded fact becomes a proposal, the scope owner approves it in the int3 app's
Review tab, and Hermes cites it; a forward holding an NRIC is quarantined with **zero model calls**; a
spoofed forward is dropped. No real mailbox: the forwards are `.eml` files in a directory mailbox.
Results of the 2026-12-04 run: `docs/M5_PHASE0_E2E.md`.

Prerequisites: `deploy/hermes/.env` with `ANTHROPIC_API_KEY` (the brain's extraction model; synthetic data
only), the stack up with `--profile local-mode`, tenant `brindlewood` in local mode.

```powershell
$dc = 'docker compose --env-file deploy/hermes/.env -f deploy/hermes/docker-compose.yml --profile local-mode'
# 1. the forwarding source (prints its address tag: treat it as a routing secret)
& $dc run --rm -T init python -m app.launcher.admin ingest-add-source --tenant brindlewood --id ops-forward --scope operations
$env:M5_TAG = (& $dc run --rm -T -v "$PWD/deploy/hermes/e2e/m5:/e2e:ro" -e PYTHONPATH=/app init python /e2e/m5_tag.py)
# 2. pass 1: NRIC + spoofed forwards -> expect {"mail_quarantined": 1, "mail_dropped": 1}, "llm_calls": 0
python -I deploy/hermes/e2e/m5/m5_mail.py <mail-dir> nric
python -I deploy/hermes/e2e/m5/m5_mail.py <mail-dir> spoof
& $dc run --rm -T -v "<mail-dir>:/mail" -v "$PWD/deploy/hermes/e2e/m5:/e2e:ro" -e PYTHONPATH=/app `
    -e INGEST_TRUSTED_AUTHSERV_ID=mx.int3-test.example -e INGEST_FORWARD_DOMAIN=in.int3-test.example brain python /e2e/m5_worker.py
# 3. pass 2: the normal fact -> expect {"mail_pending": 1, "item_proposed": 1}, "llm_calls": 1
python -I deploy/hermes/e2e/m5/m5_mail.py <mail-dir> normal
#    (same worker command)
# 4. state: items, proposals, audit (no email text printed)
& $dc run --rm -T -v "$PWD/deploy/hermes/e2e/m5:/e2e:ro" -e PYTHONPATH=/app init python /e2e/m5_state.py
# 5. owner approves in the int3 app (Review tab), then ask Hermes; the answer cites the new claim
```

`m5_worker.py` wraps `app.llm.structured`, the only model call path, so `llm_calls` is a direct count.
