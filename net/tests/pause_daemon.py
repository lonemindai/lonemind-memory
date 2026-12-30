"""Test-only wrapper: the real service, frozen just before a chosen SQL statement once the arm file exists."""
import os
import sys
import time
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import lmnetd  # noqa: E402
import store  # noqa: E402

real = store.connect


def connect(path):
    db = real(path)

    def trace(sql):
        arm = Path(os.environ["PAUSE_ARM"])
        if arm.exists() and sql.startswith(os.environ["PAUSE_AT"]):
            Path(os.environ["PAUSE_HIT"]).write_text(os.environ["PAUSE_AT"])
            time.sleep(60)

    db.set_trace_callback(trace)
    return db


store.connect = connect
sys.exit(lmnetd.main([]))
