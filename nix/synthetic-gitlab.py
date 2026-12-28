"""A synthetic GitLab for the VM test: it answers the health check and gives out endless jobs.

Arguments: certificate, key, log file. The log has one line for each job state that a Runner sends.
"""

from __future__ import annotations

import http.server
import itertools
import json
import ssl
import sys
from typing import Any

JOB_NUMBERS = itertools.count(1)


def job(number: int) -> dict[str, Any]:
    """The answer to a job request: a script that never ends."""
    script = ["while :; do sleep 1; done"]

    return {
        "id": number,
        "token": f"synthetic-job-{number}",
        "job_info": {"id": number, "name": "endless", "stage": "test", "project_id": 1},
        "git_info": {
            "repo_url": "https://localhost:8443/project.git",
            "ref": "main",
            "sha": "0" * 40,
            "before_sha": "0" * 40,
            "ref_type": "branch",
        },
        "runner_info": {"timeout": 3600},
        "variables": [{"key": "GIT_STRATEGY", "value": "none", "public": True}],
        "steps": [{"name": "script", "script": script, "timeout": 3600, "when": "on_success"}],
        "image": {"name": "docker.io/library/job:1"},
    }


class Handler(http.server.BaseHTTPRequestHandler):
    """The endpoints that a Runner calls. It checks no token."""

    protocol_version = "HTTP/1.1"

    def answer(self, status: int, body: bytes = b"", **headers: str) -> None:
        """Send `body`. An underscore in a header name stands for a hyphen."""
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name.replace("_", "-"), value)

        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def payload(self) -> bytes:
        """The request body. An unread body would corrupt the next request."""
        return self.rfile.read(int(self.headers.get("Content-Length") or 0))

    def do_GET(self) -> None:
        """Answer the health check."""
        self.answer(200 if self.path == "/health" else 404)

    def do_POST(self) -> None:
        """Give out a new job, or accept a registration check."""
        self.payload()
        body = job(next(JOB_NUMBERS)) if self.path.endswith("/jobs/request") else {}
        self.answer(201, json.dumps(body).encode(), Content_Type="application/json")

    def do_PUT(self) -> None:
        """Log the state of a job."""
        update = json.loads(self.payload())
        number = self.path.rsplit("/", 1)[-1]
        with open(sys.argv[3], "a") as log:
            print(number, update["state"], update.get("failure_reason") or "-", file=log)

        self.answer(200)

    def do_PATCH(self) -> None:
        """Accept a part of the job log."""
        self.payload()
        end = self.headers["Content-Range"].split("-")[-1]
        self.answer(202, Range=f"0-{end}", Job_Status="running")

    def log_message(self, format: str, *args: object) -> None:
        """Keep the journal of the VM short."""


server = http.server.ThreadingHTTPServer(("127.0.0.1", 8443), Handler)
context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
context.load_cert_chain(sys.argv[1], sys.argv[2])
server.socket = context.wrap_socket(server.socket, server_side=True)
server.serve_forever()
