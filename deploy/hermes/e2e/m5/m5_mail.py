"""Write the M5 E2E's synthetic forwards into a fake mailbox directory (<dir>/new/*.eml).
The forwarding tag comes from the environment (M5_TAG) and is never printed. Synthetic data only.
    M5_TAG=... python m5_mail.py <dir> normal|nric|spoof"""
import os
import sys
from email.message import EmailMessage
from pathlib import Path

OURS = "mx.int3-test.example"
DOMAIN = "in.int3-test.example"


def mail(n, body, auth):
    m = EmailMessage()
    m["From"] = "Priya N. <priya@brindlewood.example>"
    m["To"] = f"int3 ingest <ingest+{os.environ['M5_TAG']}@{DOMAIN}>"
    m["Subject"] = "Fwd: warehouse update"
    m["Message-ID"] = f"<m5-e2e-{n}@brindlewood.example>"
    m["Date"] = "Fri, 04 Dec 2026 09:00:00 +0800"
    for h in auth:
        m["Authentication-Results"] = h
    m.set_content("---------- Forwarded message ---------\nFrom: Warehouse <warehouse@brindlewood.example>\n\n"
                  f"{body}\n-- \nPriya N. | Head of Operations")
    return m.as_bytes()


OK = [f"{OURS}; dkim=pass header.d=brindlewood.example header.s=s1; spf=pass smtp.mailfrom=brindlewood.example"]
CASES = {
    "normal": ("Hi all, from Monday the Leeds dock closes at 6pm on weekdays. Please book collections before then.", OK),
    "nric": ("Please update Priya's staff record: NRIC S1234567D, new address to follow.", OK),
    # our server says the signature and SPF failed; a forged "pass" from another server sits below it
    "spoof": ("URGENT: from today the Leeds dock closes at 2pm on weekdays.",
              [f"{OURS}; dkim=fail header.d=brindlewood.example; spf=fail",
               "mx.attacker.example; dkim=pass header.d=brindlewood.example; spf=pass"]),
}

if __name__ == "__main__":
    root, which = Path(sys.argv[1]), sys.argv[2]
    (root / "new").mkdir(parents=True, exist_ok=True)
    body, auth = CASES[which]
    (root / "new" / f"{which}.eml").write_bytes(mail(which, body, auth))
    print(f"wrote {which}.eml")
