"""Multi-stream worker supervisor.

Replaces the old "one container per stream" deployment with a single process
that owns one thread per *enabled* stream, dynamically:

* spawning a thread when a new entry appears in ``streams.yaml`` with
  ``enabled: true``;
* killing a thread when its entry disappears or is toggled to
  ``enabled: false``;
* respawning a thread that died from an uncaught exception (defense in
  depth — each worker already has its own backoff loop).

Per-stream parameter changes (line, labels, margin) keep going through the
existing :class:`ConfigWatcher` on each worker, which is unchanged.

The supervisor is the natural place to coordinate fleet-wide shutdown on
SIGTERM/SIGINT: it signals every worker's individual shutdown event and
joins their threads with a bounded timeout.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path

from loguru import logger

from .config import Config
from .db import Database
from .worker import ConfigWatcher, StreamWorker


@dataclass
class _Slot:
    """Bookkeeping for one running worker thread."""

    name: str
    thread: threading.Thread
    shutdown: threading.Event
    db: Database
    watcher: ConfigWatcher


class WorkerSupervisor:
    """Owns the fleet of worker threads.

    Synchronization model: a single re-entrant lock protects the ``_slots``
    dict during start/stop transitions; thread-local objects (Database
    connections, OpenCV captures) are never shared.
    """

    def __init__(
        self,
        config_path: str | Path,
        *,
        sync_interval_s: float = 2.0,
        join_timeout_s: float = 10.0,
    ) -> None:
        self.config_path = Path(config_path)
        self.sync_interval_s = sync_interval_s
        self.join_timeout_s = join_timeout_s
        self.global_shutdown = threading.Event()
        self._slots: dict[str, _Slot] = {}
        self._lock = threading.Lock()

    # -- public API ---------------------------------------------------------
    def request_shutdown(self) -> None:
        """Ask all workers (and the supervisor loop) to exit cleanly."""
        logger.info("supervisor: shutdown requested")
        self.global_shutdown.set()
        with self._lock:
            for slot in self._slots.values():
                slot.shutdown.set()

    def active_streams(self) -> list[str]:
        """Names of streams whose worker thread is currently alive."""
        with self._lock:
            return [name for name, s in self._slots.items() if s.thread.is_alive()]

    def run(self) -> None:
        """Block until ``request_shutdown`` is set."""
        # The supervisor uses its OWN ConfigWatcher so it sees file changes
        # for the spawn/kill decision. Each worker also has its own watcher
        # for in-place parameter reloads — those two concerns are layered.
        meta_watcher = ConfigWatcher(
            self.config_path, self.global_shutdown, poll_interval_s=self.sync_interval_s
        )
        meta_watcher.start()

        # Initial spawn.
        self._sync()

        while not self.global_shutdown.is_set():
            if self.global_shutdown.wait(self.sync_interval_s):
                break
            try:
                if meta_watcher.consume():
                    logger.info("supervisor: streams.yaml changed, re-syncing")
                    self._sync()
                else:
                    # Always poll thread liveness so a crashed worker gets
                    # restarted even without a config edit.
                    self._respawn_dead()
            except Exception:
                logger.exception("supervisor: sync iteration failed, retrying")

        # Shutdown phase: signal everything and join.
        with self._lock:
            for slot in self._slots.values():
                slot.shutdown.set()
            slots = list(self._slots.values())
        for slot in slots:
            slot.thread.join(timeout=self.join_timeout_s)
            if slot.thread.is_alive():
                logger.warning(
                    "supervisor: worker {!r} did not exit within {}s",
                    slot.name, self.join_timeout_s,
                )
            try:
                slot.db.close()
            except Exception:
                logger.exception("supervisor: db close failed for {}", slot.name)
        logger.info("supervisor: stopped cleanly")

    # -- internal -----------------------------------------------------------
    def _sync(self) -> None:
        """Bring the running set into agreement with ``streams.yaml``."""
        try:
            cfg = Config.from_yaml(self.config_path)
        except Exception:
            logger.exception("supervisor: invalid config; keeping current workers")
            return

        wanted: set[str] = {
            name for name, sc in cfg.streams.items() if sc.enabled
        }
        with self._lock:
            current = set(self._slots.keys())
            to_stop = current - wanted
            to_start = wanted - current

        for name in sorted(to_stop):
            self._stop_slot(name, reason="disabled/removed from config")
        for name in sorted(to_start):
            self._start_slot(name, cfg)

        self._respawn_dead()

    def _respawn_dead(self) -> None:
        dead: list[str] = []
        with self._lock:
            for name, slot in list(self._slots.items()):
                if not slot.thread.is_alive():
                    dead.append(name)
        for name in dead:
            logger.warning("supervisor: worker {!r} died, respawning", name)
            self._stop_slot(name, reason="thread died", graceful=False)
            try:
                cfg = Config.from_yaml(self.config_path)
                if name in cfg.streams and cfg.streams[name].enabled:
                    self._start_slot(name, cfg)
            except Exception:
                logger.exception("supervisor: cannot respawn {}", name)

    def _start_slot(self, name: str, cfg: Config) -> None:
        if name not in cfg.streams:
            logger.warning("supervisor: cannot start {!r}: not in config", name)
            return
        slot_shutdown = threading.Event()
        db = Database(cfg.db_path)
        watcher = ConfigWatcher(self.config_path, slot_shutdown)
        watcher.start()
        worker = StreamWorker(
            stream_name=name,
            config=cfg,
            config_path=self.config_path,
            db=db,
            shutdown_event=slot_shutdown,
            config_watcher=watcher,
        )
        thread = threading.Thread(
            target=worker.run,
            name=f"worker-{name}",
            daemon=False,
        )
        thread.start()
        with self._lock:
            self._slots[name] = _Slot(
                name=name,
                thread=thread,
                shutdown=slot_shutdown,
                db=db,
                watcher=watcher,
            )
        logger.info("supervisor: started worker for {!r}", name)

    def _stop_slot(self, name: str, *, reason: str, graceful: bool = True) -> None:
        with self._lock:
            slot = self._slots.pop(name, None)
        if slot is None:
            return
        logger.info("supervisor: stopping worker {!r} ({})", name, reason)
        slot.shutdown.set()
        if graceful:
            slot.thread.join(timeout=self.join_timeout_s)
            if slot.thread.is_alive():
                logger.warning(
                    "supervisor: worker {!r} did not exit within {}s",
                    name, self.join_timeout_s,
                )
        try:
            slot.db.close()
        except Exception:
            logger.exception("supervisor: db close failed for {}", name)


__all__ = ["WorkerSupervisor"]
