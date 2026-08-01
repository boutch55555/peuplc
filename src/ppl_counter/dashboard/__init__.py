"""Live web dashboard for the people counter.

A small FastAPI app that reads the shared SQLite DB written by all workers and
exposes:

* ``GET /``                   — single-page UI
* ``GET /api/streams``        — snapshot of all stream statuses
* ``GET /api/events``         — recent crossings (newest first)
* ``GET /api/health``         — liveness probe
* ``GET /sse/feed``           — Server-Sent Events: status snapshots every
                                  ~1 s, plus new crossings as they happen.

The dashboard is read-only on the DB. Calibration writes will come in
milestone 6.
"""

from .app import create_app

__all__ = ["create_app"]
