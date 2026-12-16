#!/usr/bin/env python3
"""Run once from the existing AI Engine cron, not a WSGI process."""
import os
import resource
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# These are process limits, not claims about measured EXON usage.
resource.setrlimit(resource.RLIMIT_CPU, (45, 50))
resource.setrlimit(resource.RLIMIT_AS, (768 * 1024 * 1024, 768 * 1024 * 1024))
resource.setrlimit(resource.RLIMIT_FSIZE, (32 * 1024 * 1024, 32 * 1024 * 1024))
try:
    os.nice(10)
except OSError:
    pass

from app.media_queue import Busy, worker_once

if __name__ == "__main__":
    try:
        print(worker_once())
    except Busy:
        print("busy")
