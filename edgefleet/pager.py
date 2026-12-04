"""Pager stub: receives Alertmanager webhooks and prints who gets paged.

Stands in for PagerDuty/Opsgenie (software on-call) and a ticket queue for
the Installations team (hardware). The path tells us which receiver fired.
"""

import json
import logging
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

log = logging.getLogger("pager")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        team = self.path.strip("/") or "unknown"
        for alert in body.get("alerts", []):
            labels = alert.get("labels", {})
            log.warning(
                "[%s] %s %s device=%s site=%s :: %s",
                team.upper(), alert.get("status", "").upper(), labels.get("alertname"),
                labels.get("device_id", "-"), labels.get("site", "-"),
                alert.get("annotations", {}).get("summary", ""),
            )
        self.send_response(200)
        self.end_headers()


def main() -> None:
    logging.basicConfig(level="INFO", format="%(asctime)s %(message)s")
    ThreadingHTTPServer(("0.0.0.0", 9095), Handler).serve_forever()


if __name__ == "__main__":
    main()
