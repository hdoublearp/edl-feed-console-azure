#!/usr/bin/env python3
"""Local test server for the console. Not used in Azure.

  python3 dev_server.py [port]

Serves the same handler the Function App uses, against a directory instead of blob
storage (./.dev-store) and with a fixed test user in place of Entra sign-in.
"""
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "app"))
store = ROOT / ".dev-store"
os.environ.setdefault("EDL_LOCAL_DIR", str(store))
os.environ.setdefault("EDL_DEV_USER", "dev.user@example.edu")
os.environ.setdefault("EDL_DEV_ROLES", "EDL.Admin")      # EDL.Operator to see the console as an operator
os.environ.setdefault("EDL_SOURCES_ALLOW_LOCAL", "1")    # lets the aggregator import from this machine while testing
os.environ.setdefault("EDL_DEV_STORAGE_OWNER", "1")   # stands in for the Azure Owner check on the storage account
os.environ.setdefault("EDL_CONTAINER", "ioc")
os.environ.setdefault("EDL_LEDGER_CONTAINER", "edl-ledger")
os.environ.setdefault("EDL_BLOB_TEMP", "temporary.txt")
os.environ.setdefault("EDL_BLOB_PERM", "permanent.txt")
os.environ.setdefault("EDL_BLOB_ISOLATION_INBOUND", "isolationinbound.txt")
os.environ.setdefault("EDL_BLOB_ISOLATION_OUTBOUND", "isolationoutbound.txt")
os.environ.setdefault("EDL_BLOB_PERIMETER", "perimeter.txt")
os.environ.setdefault("EDL_BLOB_ISOLATION_APPEXCEPTION", "appexception.txt")
for name in ("temporary.txt", "permanent.txt"):  # these two must exist, as in Azure
    f = store / "ioc" / name
    f.parent.mkdir(parents=True, exist_ok=True)
    f.touch()

from edl import api  # noqa: E402


class Handler(BaseHTTPRequestHandler):
    def _serve(self):
        length = int(self.headers.get("Content-Length") or 0)
        status, headers, body = api.handle(self.command, self.path, dict(self.headers),
                                           self.rfile.read(length) if length else b"", self.client_address[0])
        self.send_response(status)
        for k, v in headers.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = _serve

    def log_message(self, fmt, *args):
        sys.stderr.write("%s %s\n" % (self.command, fmt % args))


def refresh_forever():
    """Stands in for the five-minute timer trigger, at a pace that suits trying things out."""
    while True:
        try:
            api.run_refresh()
        except Exception as e:
            sys.stderr.write(f"refresh failed: {e}\n")
        time.sleep(20)


if __name__ == "__main__":
    threading.Thread(target=refresh_forever, daemon=True).start()
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8766
    print(f"EDL console test server on http://localhost:{port} (store: {store})")
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
