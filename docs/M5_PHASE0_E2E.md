# M5 phase 0: end-to-end run, 2026-12-04

Local loopback stack (`hermes-local`, `deploy/hermes/docker-compose.yml --profile local-mode`) built from
`f81c587` + the E2E scripts. Synthetic tenant `brindlewood`, synthetic emails, no real mailbox (directory
fake), no VM. Model: Claude Sonnet 5.5 through the brain (`ANTHROPIC_MODEL`), synthetic data only.
Procedure and scripts: `deploy/hermes/e2e/m5/`.

## Setup

```
tenant brindlewood: launch mode local -> local
source ops-forward: forwarded email -> scope operations (Operations), cap 20/day, proposer src-ops-forward
```

## Pass 1: an NRIC forward and a spoofed forward

```
{"counts": {"mail_quarantined": 1, "mail_dropped": 1}, "llm_calls": 0}
```

- NRIC forward (a valid-checksum S-series number, synthetic): **quarantined by the rules, no text kept,
  zero model calls**.
- Spoofed forward ("dock closes at 2pm"): our server's Authentication-Results said dkim=fail; a forged
  "dkim=pass" from another server lower in the headers was ignored. **Dropped, nothing stored.**

## Pass 2: a normal forward

The first attempt found no model key in the stack (`error Unavailable`, the item stayed `pending`); after
the key was added to `deploy/hermes/.env` and the brain restarted:

```
{"counts": {"item_proposed": 1}, "llm_calls": 1}
```

## State after both passes (no email text printed)

```
items:
  #1 quarantined reason=national_id by=priya text_held=False hash=bf50816c
  #2 proposed    reason=None by=priya text_held=True hash=79c094b9
proposals from src-ops-forward:
  02827f64-… pending [Email: forwarded by Priya N.] leeds dock — closing time (weekdays, from monday): 6pm
claims total: 60
audit (source ops-forward or dropped):
  bf50816c quarantined national_id                    <- no 'extracted' row: never sent to the model
  None     dropped     dkim_fail
  79c094b9 accepted
  79c094b9 error       Unavailable                    <- no key yet
  79c094b9 extracted   tokens=1463/100                <- the one model call
  79c094b9 proposed
```

## The owner approves in the int3 app (Review tab, test launcher driven through its own page)

```
signed in as: Ada L. | Brindlewood Supply Co.
nav Review shown: True | badge: 1
cards: 1
  leeds dock — closing time (weekdays, from monday): 6pm
  Proposed by Email: forwarded · Email: forwarded by Priya N. · 04/12/2026, 5:18:01 pm
  ---------- Forwarded message --------- From: Warehouse <warehouse@brindlewood.example> Hi all, from Monday
  the Leeds dock closes at 6pm on weekdays. Please book collections before then.
  [Approve] [Edit…] [Reject]
=== after Approve: Approved: it is now company knowledge.
badge now: (none) | cards left: 0
```

Afterwards: the proposal is `approved`, `decided_by=ada`, claims total 61 (claim 61 is the approved fact).

## Hermes cites it

Test Hermes (from source, isolated home), launched by the test launcher in local mode (setup check passed,
brain token issued):

```
Q: When does the Leeds dock close on weekdays? Check the company brain and cite your source.
Int3 Brain · search brain  Leeds dock closing time weekdays  0.5s
Int3 Brain · validate citations  0.1s
Hermes: The Leeds dock closes at 6pm on weekdays, starting from Monday. [claim:61] That source is an operations
workflow item dated 2026-12-04, from a forwarded email.
A separate company-wide entry, from Priya N. on 2026-11-24, also gives 6pm for Fridays. [claim:60]
```

## Not shown here

- The Windows notification: the badge poll that raised it ran at sign-in; it was not screenshotted.
- The test tenant allows `personal_login` credentials because the test Hermes signs in with a Claude Code
  login; a partner tenant keeps the default.
