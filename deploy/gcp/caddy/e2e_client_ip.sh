#!/usr/bin/env bash
# M6-D12 end to end with the REAL Caddy image the VM runs (deploy/gcp/caddy/compose.yml), no network exposure:
# render a Caddyfile (internal CA), run Caddy with an echo upstream in the same network namespace, send requests
# carrying a forged X-Int3-Client-IP and print what the upstream received.
#
#   deploy/gcp/caddy/e2e_client_ip.sh      (needs Docker and the tools image: scripts/run-tests.sh backend builds it)
#
# Pass: on the two sign-in routes the upstream sees the TCP peer (127.0.0.1 here), never the forged value; on
# any other route it sees no header at all.
set -euo pipefail
cd "$(dirname "$0")/../../.."
CADDY_IMAGE=$(sed -n 's/^ *image: *//p' deploy/gcp/caddy/compose.yml)
TOOLS_IMAGE=int3_ai-tools
dk() { MSYS_NO_PATHCONV=1 docker "$@"; }
work=$(mktemp -d)
name=int3-e2e-caddy-$$
trap 'dk rm -f "$name" "$name-echo" >/dev/null 2>&1 || true; rm -rf "$work"' EXIT

printf '0123456789abcdef\t8100\tlauncher\tlauncher-edge-local\n' > "$work/routes"
python deploy/gcp/caddy/render_caddy.py --routes "$work/routes" --base int3.test --issuer internal \
  --out "$work/Caddyfile"
dk run -d --name "$name" -v "$(cd "$work" && pwd -W 2>/dev/null || pwd)/Caddyfile:/etc/caddy/Caddyfile:ro" \
  "$CADDY_IMAGE" >/dev/null
dk run -d --name "$name-echo" --network "container:$name" --entrypoint python "$TOOLS_IMAGE" -c '
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _any(self):
        n = int(self.headers.get("content-length") or 0)
        if n: self.rfile.read(n)
        b = json.dumps({"x_int3_client_ip": self.headers.get("X-Int3-Client-IP")}).encode()
        self.send_response(200); self.send_header("content-length", str(len(b))); self.end_headers(); self.wfile.write(b)
    do_GET = do_POST = _any
HTTPServer(("127.0.0.1", 8100), H).serve_forever()' >/dev/null
sleep 3
dk run --rm --network "container:$name" --entrypoint python "$TOOLS_IMAGE" -c '
import http.client, json, ssl, time
ctx = ssl.create_default_context(); ctx.check_hostname = False; ctx.verify_mode = ssl.CERT_NONE
host = "0123456789abcdef.int3.test"
def call(method, path, forged):
    for _ in range(20):
        try:
            c = http.client.HTTPSConnection("127.0.0.1", 443, context=ctx, timeout=5)
            c.sock = ctx.wrap_socket(__import__("socket").create_connection(("127.0.0.1", 443)), server_hostname=host)
            h = {"Host": host, "content-type": "application/json"}
            if forged: h["X-Int3-Client-IP"] = forged
            c.request(method, path, body=b"{}" if method == "POST" else None, headers=h)
            r = c.getresponse(); return r.status, json.loads(r.read())
        except (ConnectionError, ssl.SSLError, OSError):
            time.sleep(0.5)
    raise SystemExit("caddy did not answer")
ok = True
for method, path, forged, want in [
    ("POST", "/launcher/auth/email/start", "203.0.113.66", "127.0.0.1"),
    ("POST", "/launcher/auth/email/verify", "203.0.113.66", "127.0.0.1"),
    ("POST", "/launcher/auth/email/start", None, "127.0.0.1"),
    ("POST", "/launcher/auth/invite", "203.0.113.66", None),
    ("GET", "/launcher/me", "203.0.113.66", None),
]:
    status, body = call(method, path, forged)
    got = body["x_int3_client_ip"]
    verdict = "ok" if (status, got) == (200, want) else "WRONG"
    ok &= verdict == "ok"
    print(f"{method:4} {path:28} client sent {forged!s:13} -> upstream got {got!s:10} ({verdict})")
print("PASS" if ok else "FAIL")
raise SystemExit(0 if ok else 1)'
