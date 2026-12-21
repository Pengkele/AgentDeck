"""Loopback-only, ephemeral TLS peer for the iOS simulator's URLSession tests."""

import hashlib
import http.server
import json
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile


class Peer(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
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
        server.socket = tls.wrap_socket(server.socket, server_side=True)
        output.write_text(
            json.dumps({"origin": f"https://127.0.0.1:{server.server_port}", "pin": pin}),
            encoding="utf-8",
        )
        server.serve_forever()


if __name__ == "__main__":
    main(Path(sys.argv[1]))
