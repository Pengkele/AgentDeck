"""Loopback-only, ephemeral TLS peer for the iOS simulator's URLSession tests."""

import base64
import hashlib
import http.server
import json
from pathlib import Path
import secrets
import ssl
import subprocess
import sys
import tempfile


# Synthetic v1 phone and message IDs from RemoteRelayTests. A precomputed
# Windows answer keeps this loopback peer independent of Python packages.
DEVICE = "550e8400-e29b-41d4-a716-446655440000"
TOKEN = "a" * 43
MESSAGE = "12345678-abcd-4321-8765-123456789abc"
ROUTE = "7255a4201c3058f09bd91e45b080365eebeb7c308b922f3e6f43f64cd4823654"
ANSWER = (
    "W6ulQ1GL+JF5p8Coz8SNkGzQiRkE3uTQ/VuI3IZCI2oW88r1dOi8TkyCRm56dA2K89FWjOFdGBEmXq1QZaIveTg+zCsHT+KX"
    "LbiiveQHRNZtFMzpzv/MfI0w+/dJVEtunRsAPc4GlZdAdFExWyqQtLDb0oqfo9Cy70wT+qYDWSxa3NM3x91ZgdVg4UEU/e88"
    "EyyOb9Ale8NDonzMrQ0EplKhtI5+SkYk356AF5NaBpIdNcCtJ8WgzhS7Vd4ePtm0w6MLa8hdAsrlFtjahP0TEXvM7iuj4Mf0"
    "28zI14S5ZLJsanxO9HDbfBYaEPbjKGnFt1PCebowLxLrPUclhqqZrIvdpGYFrv8Dj2plvFwyiihkYvjIHXGX1w=="
)


class Peer(http.server.BaseHTTPRequestHandler):
    def _reply(self, status, value=None):
        data = json.dumps(value or {}).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Set-Cookie", "unwanted=fixture; Path=/; Secure")
        self.end_headers()
        self.wfile.write(data)

    def _authorized(self):
        # get_all checks both loss and duplicate/comma-joined headers on wire.
        return (self.headers.get_all("OAI-Sites-Authorization") == ["Bearer " + self.server.access]
                and "Authorization" not in self.headers and "Cookie" not in self.headers)

    def _payload(self):
        length = int(self.headers.get("Content-Length", 0))
        if not 0 < length <= 8192 or self.headers.get_content_type() != "application/json":
            raise ValueError
        data = self.rfile.read(length)
        if TOKEN.encode() in data or self.server.access.encode() in data:
            raise ValueError
        value = json.loads(data)
        if not isinstance(value, dict):
            raise ValueError
        return value

    def do_PUT(self):
        if self.path != "/v1/remote":
            return self._reply(404)
        if (self.headers.get_all("Authorization") != ["Bearer " + TOKEN]
                or "OAI-Sites-Authorization" in self.headers or "Cookie" in self.headers):
            return self._reply(401)
        try:
            if self._payload() != {"access": "automatic"}:
                raise ValueError
        except ValueError:
            return self._reply(400)
        return self._reply(200, {"enabled": True, "access": self.server.access})

    def do_POST(self):
        try:
            body = self._payload()
            if self.path == "/v1/pair":
                if ("OAI-Sites-Authorization" in self.headers or "Authorization" in self.headers
                        or body != {"code": "simulator-pair", "clientName": "iPhone"}):
                    return self._reply(401)
                return self._reply(200, {"deviceId": DEVICE, "token": TOKEN})
            if not self._authorized():
                return self._reply(401)
            if self.path == "/v1/send":
                if (set(body) != {"route", "id", "box"} or body["id"] != MESSAGE or body["route"] != ROUTE
                        or len(base64.b64decode(body["box"], validate=True)) < 28):
                    return self._reply(400)
                self.server.pending = True
                return self._reply(200, {"ok": True})
            if self.path == "/v1/result":
                if body != {"route": ROUTE, "id": MESSAGE} or not self.server.pending:
                    return self._reply(410)
                self.server.pending = False
                return self._reply(200, {"box": ANSWER})
        except (ValueError, TypeError):
            return self._reply(400)
        return self._reply(404)

    def do_GET(self):
        if self.path == "/health":
            if "Authorization" in self.headers or "Cookie" in self.headers:
                return self._reply(400)
            if not self._authorized():
                return self._reply(401)
            return self._reply(200, {"service": "AgentX", "version": 1})
        if self.path == "/v1/redirect":
            self.send_response(302)
            self.send_header("Location", "/v1/state")
        elif self.headers.get("Authorization") != "Bearer simulator-test":
            self.send_response(401)
        else:
            self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"test":true}')


def main(output):
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    with tempfile.TemporaryDirectory() as tmp:
        config = Path(tmp, "openssl.cnf")
        config.write_text(
            "[req]\nprompt=no\ndistinguished_name=dn\nx509_extensions=extensions\n"
            "[dn]\nCN=localhost\n[extensions]\nsubjectAltName=IP:127.0.0.1\n",
            encoding="ascii",
        )
        key, cert = Path(tmp, "key.pem"), Path(tmp, "cert.pem")
        subprocess.run(
            [
                "openssl", "req", "-newkey", "rsa:2048", "-nodes", "-x509",
                "-config", str(config), "-sha256", "-days", "1",
                "-out", str(cert), "-keyout", str(key),
            ],
            check=True,
        )
        tls.load_cert_chain(cert, key)
        pin = hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert.read_text("ascii"))).hexdigest()
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Peer) as server:
        server.access = "TeSt_7-" + secrets.token_urlsafe(27)
        server.pending = False
        server.socket = tls.wrap_socket(server.socket, server_side=True)
        pending = output.with_suffix(".tmp")
        pending.write_text(
            json.dumps({"origin": f"https://127.0.0.1:{server.server_port}", "pin": pin}),
            encoding="utf-8",
        )
        pending.replace(output)
        print("Simulator TLS fixture ready", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main(Path(sys.argv[1]))
