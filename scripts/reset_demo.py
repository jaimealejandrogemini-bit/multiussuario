"""Restore ZODB to a clean state for the demo: dev-002 UP, ticket closed."""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.db import close_db, init_db, with_retry


def main() -> int:
    init_db(os.environ.get("ZODB_PATH", "data/Data.fs"))

    def _restore(conn):
        root = conn.root()
        dev = root["devices"].get("dev-002")
        if dev is not None:
            dev.status = "up"
        for svc in root["services"].values():
            if svc.device_id == "dev-002":
                svc.status = "up"
        # Close any open ticket on dev-002.
        for t in root["tickets"].values():
            if t.device_id == "dev-002" and t.status != "closed":
                t.status = "closed"
                t.notes.append("[reset_demo] cerrado para preparar demo")

    with_retry(_restore)
    print("OK: dev-002 restaurado a UP, tickets cerrados.")
    close_db()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
