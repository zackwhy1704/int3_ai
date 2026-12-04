"""Quarantine rules (docs/M5_M365_INGEST_DESIGN.md §3.3, layer 1): run on our server BEFORE any model call.
An item that matches is quarantined: no model call, no proposal, and its text is never stored.

Rules first, model second: these catch what they can recognise; the extraction model sees only what
passes them, and its own flag (layer 2) is the second net, not a guarantee.

`check(text)` returns the first matching category, or None. Categories (never the matched text):
  national_id     Singapore NRIC/FIN: S/T/F/G with a valid checksum; M-series flagged on the pattern alone
  payment_card    13-19 digit card numbers passing the Luhn check
  credential      "password: ...", PINs/OTPs, private-key blocks, well-known API token formats
  pay             salary/bonus/payslip/CPF words together with an amount of money
  hr_medical      disciplinary, termination, resignation, medical/sick leave, diagnosis, pregnancy, ...
  bulk_personal   many e-mail addresses or phone numbers in one item (a list of people)
"""

from __future__ import annotations

import re

# --- national id -----------------------------------------------------------------------------------
_NRIC = re.compile(r"\b([STFGM])(\d{7})([A-Z])\b", re.IGNORECASE)
_WEIGHTS = (2, 7, 6, 5, 4, 3, 2)
_ST_LETTERS = "JZIHGFEDCBA"
_FG_LETTERS = "XWUTRQPNMLK"


def nric_valid(prefix: str, digits: str, check: str) -> bool:
    """The published NRIC/FIN checksum for the S, T, F and G series. M-series FINs (from 2022) use a
    different table we have not verified, so `national_ids` flags every M-pattern without a checksum."""
    prefix, check = prefix.upper(), check.upper()
    total = sum(int(d) * w for d, w in zip(digits, _WEIGHTS)) + (4 if prefix in "TG" else 0)
    letters = _ST_LETTERS if prefix in "ST" else _FG_LETTERS
    return letters[total % 11] == check


def national_ids(text: str) -> bool:
    for m in _NRIC.finditer(text):
        prefix, digits, check = m.groups()
        if prefix.upper() == "M" or nric_valid(prefix, digits, check):
            return True
    return False


# --- payment cards ---------------------------------------------------------------------------------
_CARD = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")


def luhn_valid(number: str) -> bool:
    digits = [int(c) for c in number]
    total = 0
    for i, d in enumerate(reversed(digits)):
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def payment_cards(text: str) -> bool:
    for m in _CARD.finditer(text):
        n = re.sub(r"[ -]", "", m.group(0))
        if 13 <= len(n) <= 19 and len(set(n)) > 1 and luhn_valid(n):
            return True
    return False


# --- credentials -----------------------------------------------------------------------------------
_CREDENTIAL = re.compile(
    r"(?i)\b(?:pass(?:word|wd|code)|pwd|otp|one[- ]time (?:password|code)|pin(?: code)?)\s*(?:is|:|=)\s*\S+"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----"
    r"|\bAKIA[0-9A-Z]{16}\b"
    r"|\bgh[pousr]_[A-Za-z0-9]{30,}\b"
    r"|\bxox[abpr]-[A-Za-z0-9-]{10,}"
    r"|\bsk-ant-[A-Za-z0-9_-]{20,}"
    r"|\bsk-[A-Za-z0-9]{32,}\b"
    r"|\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"
)

# --- pay -------------------------------------------------------------------------------------------
_PAY_WORD = re.compile(
    r"(?i)\b(?:salary|salaries|bonus(?:es)?|increment|pay ?slips?|cpf|compensation|remuneration|wages?)\b")
_MONEY = re.compile(r"(?i)(?:S\$|SGD|US\$|USD|\$)\s?\d[\d,]*(?:\.\d+)?|\b\d[\d,]*(?:\.\d+)?\s?(?:SGD|USD|dollars)\b")

# --- HR / medical ----------------------------------------------------------------------------------
_HR = re.compile(
    r"(?i)\b(?:disciplinary|termination|terminated|dismiss(?:al|ed)|resign(?:ation|ed|s)?|retrench(?:ment|ed)?"
    r"|warning letter|performance review|grievance|medical (?:certificate|leave|condition|report)|sick leave"
    r"|hospitali[sz](?:ed|ation)|diagnos(?:is|ed)|pregnan(?:t|cy)|maternity leave)\b")
_MC = re.compile(r"\bMC\b")  # Singapore "medical certificate"; uppercase only

# --- bulk personal data ----------------------------------------------------------------------------
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_PHONE = re.compile(r"(?<!\d)(?:\+65[ -]?)?[689]\d{3}[ -]?\d{4}(?!\d)")
BULK_THRESHOLD = 10


def check(text: str) -> str | None:
    """The first sensitive category `text` falls into, or None. Order: the most clearly sensitive first."""
    if not text:
        return None
    if national_ids(text):
        return "national_id"
    if payment_cards(text):
        return "payment_card"
    if _CREDENTIAL.search(text):
        return "credential"
    if _PAY_WORD.search(text) and _MONEY.search(text):
        return "pay"
    if _HR.search(text) or _MC.search(text):
        return "hr_medical"
    if len(set(_EMAIL.findall(text))) > BULK_THRESHOLD or len(set(_PHONE.findall(text))) > BULK_THRESHOLD:
        return "bulk_personal"
    return None
