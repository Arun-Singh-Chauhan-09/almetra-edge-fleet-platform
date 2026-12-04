"""Release artifact server (stands in for S3 + CloudFront in the lab).

Two features matter for edge devices:
- HTTP Range support, so an interrupted download resumes instead of restarting.
- Optional bandwidth throttle (THROTTLE_KBPS), so a lab download takes long
  enough to cut the network in the middle of it.
"""

from __future__ import annotations

import logging
import os
import re
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

log = logging.getLogger("artifact-server")
RANGE_RE = re.compile(r"bytes=(\d+)-$")


def make_handler(root: Path, throttle_kbps: int = 0, drop_after: int = 0):
    """drop_after > 0 cuts the first response after that many bytes (used in tests)."""
    state = {"dropped": False}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            log.info("%s %s", self.address_string(), fmt % args)

        def do_GET(self):
            name = self.path.lstrip("/")
            path = (root / name).resolve()
            if not str(path).startswith(str(root.resolve())) or not path.is_file():
                self.send_error(404)
                return
            size = path.stat().st_size
            start = 0
            match = RANGE_RE.match(self.headers.get("Range", ""))
            if match:
                start = int(match.group(1))
                if start >= size:
                    self.send_error(416)
                    return
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{size - 1}/{size}")
            else:
                self.send_response(200)
            self.send_header("Content-Length", str(size - start))
            self.send_header("X-Total-Length", str(size))
            self.send_header("Accept-Ranges", "bytes")
            self.end_headers()
            sent = 0
            with open(path, "rb") as fh:
                fh.seek(start)
                while True:
                    chunk = fh.read(16 * 1024)
                    if not chunk:
                        break
                    if drop_after and not state["dropped"] and sent + len(chunk) > drop_after:
                        state["dropped"] = True
                        self.wfile.write(chunk[: drop_after - sent])
                        self.wfile.flush()
                        self.close_connection = True
                        return  # simulate the uplink dying mid-transfer
                    try:
                        self.wfile.write(chunk)
                    except (BrokenPipeError, ConnectionResetError):
                        return
                    sent += len(chunk)
                    if throttle_kbps:
                        time.sleep(len(chunk) / (throttle_kbps * 1024))

    return Handler


def serve(root: Path, host: str = "0.0.0.0", port: int = 8000, throttle_kbps: int = 0, drop_after: int = 0):
    return ThreadingHTTPServer((host, port), make_handler(root, throttle_kbps, drop_after))


def main() -> None:
    logging.basicConfig(level="INFO", format="%(asctime)s %(levelname)s %(message)s")
    root = Path(os.environ.get("ARTIFACT_ROOT", "/artifacts"))
    throttle = int(os.environ.get("THROTTLE_KBPS", "0"))
    log.info("serving %s on :8000 (throttle %s KB/s)", root, throttle or "off")
    serve(root, throttle_kbps=throttle).serve_forever()


if __name__ == "__main__":
    main()
