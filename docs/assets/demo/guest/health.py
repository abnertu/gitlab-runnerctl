"""Answer 200 to each HTTPS GET on the loopback address of the demo guest."""

import http.server
import ssl
import sys


class Handler(http.server.BaseHTTPRequestHandler):
    """The health endpoint that `gitlab.health_url` names."""

    def do_GET(self) -> None:
        """Answer 200 with a short body."""
        body = b"ok\n"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        """Keep the journal of the guest empty."""


server = http.server.HTTPServer(("127.0.0.1", 443), Handler)
context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
context.load_cert_chain(sys.argv[1], sys.argv[2])
server.socket = context.wrap_socket(server.socket, server_side=True)
server.serve_forever()
