"""TCP MJPEG ingest for ESP32-CAM publishers.

ESP32-CAMs can't natively push RTSP or RTMP, so the peuplc firmware speaks
a deliberately trivial line-oriented protocol over a long-lived TCP
socket. This service implements the server side: validate the handshake,
look up the stream name from the cam's MAC, then spawn one `ffmpeg`
subprocess that reads the raw MJPEG bytes on stdin and pushes a real
RTSP stream into mediamtx.

Wire protocol
-------------
Header (CRLF-terminated lines, then a blank line):

    Hi peuplc-cam-ingest/1
    Mac <12 hex chars>
    Token <pre-shared token>
    Version <fw-version>

Server reply (single LF-terminated line):

    OK stream=<name> framesize=<size> fps=<n> quality=<q>  # success, body follows
    ERR <reason>                                           # failure, conn closed

The ``framesize/fps/quality`` tokens are this cam's capture config (from its
stream's ``camera`` block in streams.yaml). The firmware applies them live
before streaming, so an operator retunes a physical cam from the dashboard
with no reflash. Legacy firmware that predates this just ignores the extra
tokens (it only checks the line starts with ``OK``).

Body: concatenated JPEG frames (MJPEG). JPEG SOI/EOI markers delimit the
frames; ffmpeg's `-f mjpeg` demuxer parses them out.

Why one ffmpeg per client (not a long-running pool)
---------------------------------------------------
* Trivial process lifecycle: client disconnects → kill ffmpeg → mediamtx
  drops the publisher → workers see "no publisher" → reconnect when the
  cam comes back. No state to clean up in this service.
* ffmpeg already handles the RTSP RECORD dance, RTP packetisation, and
  reconnection backoff to mediamtx — re-implementing any of that in
  Python is busy-work.
* Per-stream isolation: a corrupted feed from cam A can't poison cam B's
  ffmpeg.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import sys
import time
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from loguru import logger

from .config import Config

# Maximum bytes to read while parsing the header. Anything larger is a
# malformed / hostile client and we drop them.
_MAX_HEADER_BYTES = 4096

# How long to wait for the header before giving up.
_HANDSHAKE_TIMEOUT_S = 5.0


class IngestError(Exception):
    """Raised when a client connection should be rejected."""

    def __init__(self, code: str, msg: str) -> None:
        super().__init__(msg)
        self.code = code
        self.msg = msg


def _parse_headers(raw: bytes) -> dict[str, str]:
    """Parse the ESP's text header into a {lower-key: value} dict.

    Accepts both ``\r\n`` and ``\n`` line endings (the ESP uses CRLF but
    debugging via ``nc`` is easier when LF is tolerated).
    """
    text = raw.decode("ascii", errors="replace")
    headers: dict[str, str] = {}
    for i, line in enumerate(text.splitlines()):
        line = line.strip()
        if not line:
            continue
        if i == 0:
            # Greeting line, e.g. "Hi peuplc-cam-ingest/1". We accept any
            # greeting starting with "Hi" for forward-compat.
            if not line.lower().startswith("hi "):
                raise IngestError("bad_greeting", f"expected 'Hi ...', got {line!r}")
            headers["_greeting"] = line
            continue
        if " " not in line:
            raise IngestError("bad_header", f"malformed header line {line!r}")
        key, value = line.split(" ", 1)
        headers[key.lower()] = value.strip()
    return headers


async def _read_headers(reader: asyncio.StreamReader) -> dict[str, str]:
    """Read up to the blank-line terminator, then parse."""
    buf = bytearray()
    deadline = time.monotonic() + _HANDSHAKE_TIMEOUT_S
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise IngestError("timeout", "header read timed out")
        try:
            chunk = await asyncio.wait_for(reader.read(512), timeout=remaining)
        except asyncio.TimeoutError as e:
            raise IngestError("timeout", "header read timed out") from e
        if not chunk:
            raise IngestError("closed", "client closed before sending headers")
        buf.extend(chunk)
        if len(buf) > _MAX_HEADER_BYTES:
            raise IngestError("too_big", "header exceeded max size")
        if b"\r\n\r\n" in buf or b"\n\n" in buf:
            break
    # Split header bytes from any frame data that arrived in the same packet.
    for sep in (b"\r\n\r\n", b"\n\n"):
        idx = buf.find(sep)
        if idx >= 0:
            header_bytes = bytes(buf[:idx])
            leftover = bytes(buf[idx + len(sep):])
            headers = _parse_headers(header_bytes)
            if leftover:
                # Stash the post-header bytes so the body pump picks them up.
                headers["_leftover"] = leftover.hex()
            return headers
    raise IngestError("malformed", "no terminator found")


class CamIngestServer:
    """asyncio TCP server that turns ESP32-CAM MJPEG into mediamtx RTSP.

    The class is intentionally test-friendly: it doesn't construct its own
    `Config` (call sites pass a path that's re-read per connection so live
    edits via the dashboard propagate without a restart), and the ffmpeg
    command is built by an injectable factory so tests can swap it for a
    fake.
    """

    def __init__(
        self,
        config_path: Path,
        *,
        mediamtx_publish_url: str,
        ingest_token: str,
        listen_host: str = "0.0.0.0",
        listen_port: int = 9001,
        db_path: str | Path | None = None,
        ffmpeg_factory: Callable[[str], Awaitable[asyncio.subprocess.Process]] | None = None,
    ) -> None:
        self.config_path = Path(config_path)
        self.mediamtx_publish_url = mediamtx_publish_url.rstrip("/")
        self.ingest_token = ingest_token
        self.listen_host = listen_host
        self.listen_port = listen_port
        # When set, every connecting cam is UPSERTed into the esp_registry
        # table so the dashboard can offer a "seen cams" dropdown + list.
        # Left None in tests (no DB side effects).
        self.db_path = Path(db_path) if db_path is not None else None
        self._db: Any = None
        self._ffmpeg_factory = ffmpeg_factory or self._default_ffmpeg_factory
        self._stop_event = asyncio.Event()
        self._server: asyncio.base_events.Server | None = None
        # Track active sessions for graceful shutdown.
        self._sessions: set[asyncio.Task[None]] = set()

    # -- public API ---------------------------------------------------------
    async def serve(self) -> None:
        """Run until :meth:`stop` is called."""
        self._server = await asyncio.start_server(
            self._handle_client, self.listen_host, self.listen_port
        )
        addrs = ", ".join(str(s.getsockname()) for s in self._server.sockets)
        logger.info("cam-ingest listening on {}", addrs)
        try:
            async with self._server:
                await self._stop_event.wait()
        finally:
            for task in list(self._sessions):
                task.cancel()
            if self._sessions:
                await asyncio.gather(*self._sessions, return_exceptions=True)
            logger.info("cam-ingest stopped")

    def stop(self) -> None:
        self._stop_event.set()

    # -- internals ----------------------------------------------------------
    async def _handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._sessions.add(task)
        peer = writer.get_extra_info("peername")
        try:
            await self._handle_one(reader, writer, peer)
        except IngestError as exc:
            logger.warning("cam-ingest {} rejected: {} ({})", peer, exc.code, exc.msg)
            try:
                writer.write(f"ERR {exc.code} {exc.msg}\n".encode("ascii", errors="replace"))
                await writer.drain()
            except OSError:
                pass
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("cam-ingest {} crashed", peer)
        finally:
            try:
                writer.close()
                await writer.wait_closed()
            except OSError:
                pass
            if task is not None:
                self._sessions.discard(task)

    async def _handle_one(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        peer: object,
    ) -> None:
        headers = await _read_headers(reader)
        mac = headers.get("mac", "").strip().lower()
        token = headers.get("token", "")
        fw = headers.get("version", "?")
        leftover_hex = headers.pop("_leftover", "")

        if not mac:
            raise IngestError("no_mac", "missing Mac header")

        # Resolve the outcome up front so we can record the cam in the
        # registry whether it ends up accepted, unauthorised, or unmapped.
        peer_ip = None
        try:
            if isinstance(peer, (tuple, list)) and peer:
                peer_ip = f"{peer[0]}:{peer[1]}" if len(peer) > 1 else str(peer[0])
            elif peer is not None:
                peer_ip = str(peer)
        except Exception:
            peer_ip = None

        if token != self.ingest_token:
            await self._record_registration(
                mac, fw=fw, peer_ip=peer_ip, status="auth", stream=None
            )
            # Debug aid: log lengths + first/last 4 chars so the operator can
            # tell whether the cam is sending an *old* token, an *empty*
            # token, or a corrupted one — without leaking the secret to
            # anyone tailing logs.
            def _fingerprint(t: str) -> str:
                if not t:
                    return "<empty>"
                if len(t) <= 8:
                    return f"<len={len(t)}>"
                return f"{t[:4]}…{t[-4:]} (len={len(t)})"
            logger.warning(
                "cam-ingest {} token mismatch: got {} expected {}",
                peer, _fingerprint(token), _fingerprint(self.ingest_token),
            )
            raise IngestError("auth", "invalid token")

        cfg = self._load_config_or_error()
        stream_name = cfg.stream_for_mac(mac)
        if stream_name is None:
            await self._record_registration(
                mac, fw=fw, peer_ip=peer_ip, status="unknown_mac", stream=None
            )
            raise IngestError(
                "unknown_mac",
                f"no stream has source_mac={mac!r}; add it to streams.yaml",
            )

        await self._record_registration(
            mac, fw=fw, peer_ip=peer_ip, status="ok", stream=stream_name
        )
        logger.info(
            "cam-ingest {} -> mac={} fw={} -> stream={}",
            peer, mac, fw, stream_name,
        )

        # Tell the cam it can start streaming, and hand it its capture
        # config (framesize / fps / jpeg quality). The cam applies these on
        # its sensor before the first frame, so an operator can retune a
        # physical cam from the dashboard with no reflash. Older firmware
        # that predates this just ignores the extra key=value tokens (it
        # only checks the line starts with "OK"). The reply line is plain
        # ASCII so it survives any odd encoding the ESP might present.
        cam = cfg.streams[stream_name].camera
        reply = (
            f"OK stream={stream_name} framesize={cam.framesize} "
            f"fps={cam.target_fps} quality={cam.jpeg_quality}\n"
        )
        writer.write(reply.encode("ascii"))
        await writer.drain()

        proc = await self._ffmpeg_factory(stream_name)
        leftover = bytes.fromhex(leftover_hex) if leftover_hex else b""
        try:
            await self._pump(reader, proc, leftover, mac=mac, stream=stream_name)
        finally:
            # Belt-and-braces fd hygiene. asyncio's Process object keeps
            # the stdin pipe transport alive even after the child exits;
            # without closing it explicitly the kernel fds linger and
            # ~200 reconnects exhaust the default ``nofile`` limit
            # (``OSError: [Errno 24] Too many open files`` on the next
            # ``os.pipe()`` in subprocess fork). Closing here is
            # idempotent — _pump already closes on its own happy path.
            if proc.stdin is not None and not proc.stdin.is_closing():
                with contextlib.suppress(Exception):
                    proc.stdin.close()
            if proc.returncode is None:
                try:
                    proc.terminate()
                    try:
                        await asyncio.wait_for(proc.wait(), timeout=2.0)
                    except asyncio.TimeoutError:
                        proc.kill()
                        await proc.wait()
                except ProcessLookupError:
                    pass

    def _load_config_or_error(self) -> Config:
        try:
            return Config.from_yaml(self.config_path)
        except Exception as exc:
            raise IngestError(
                "bad_config", f"server config invalid: {exc}"
            ) from exc

    def _get_db(self) -> Any:
        """Lazily open the shared SQLite DB for registry writes.

        Returns None when no db_path was configured (tests) or the DB can't
        be opened — registration is a best-effort discovery aid and must
        never block a cam from streaming.
        """
        if self.db_path is None:
            return None
        if self._db is None:
            try:
                from .db import Database

                self._db = Database(self.db_path)
            except Exception as exc:  # pragma: no cover - defensive
                logger.warning("cam-ingest: registry DB unavailable: {}", exc)
                self.db_path = None  # don't retry every connection
                return None
        return self._db

    async def _record_registration(
        self,
        mac: str,
        *,
        fw: str | None,
        peer_ip: str | None,
        status: str,
        stream: str | None,
    ) -> None:
        """Best-effort UPSERT of a connecting cam into esp_registry.

        Runs the blocking sqlite write in a thread so it can't stall the
        event loop, and swallows all errors (never fails a connection).
        """
        db = self._get_db()
        if db is None:
            return
        try:
            await asyncio.to_thread(
                db.upsert_esp_registration,
                mac,
                fw=fw,
                peer_ip=peer_ip,
                last_status=status,
                last_stream=stream,
            )
        except Exception as exc:  # pragma: no cover - defensive
            logger.debug("cam-ingest: registry upsert failed for {}: {}", mac, exc)

    async def _pump(
        self,
        reader: asyncio.StreamReader,
        proc: asyncio.subprocess.Process,
        leftover: bytes,
        *,
        mac: str,
        stream: str,
    ) -> None:
        assert proc.stdin is not None
        if leftover:
            proc.stdin.write(leftover)
        total = len(leftover)
        last_log = time.monotonic()
        try:
            while True:
                chunk = await reader.read(16 * 1024)
                if not chunk:
                    logger.info(
                        "cam-ingest {} (stream={}): client EOF after {} bytes",
                        mac, stream, total,
                    )
                    return
                if proc.returncode is not None:
                    logger.warning(
                        "cam-ingest {} (stream={}): ffmpeg exited early (rc={})",
                        mac, stream, proc.returncode,
                    )
                    return
                proc.stdin.write(chunk)
                try:
                    await proc.stdin.drain()
                except (ConnectionResetError, BrokenPipeError):
                    logger.warning(
                        "cam-ingest {} (stream={}): ffmpeg stdin pipe broke",
                        mac, stream,
                    )
                    return
                total += len(chunk)
                now = time.monotonic()
                if now - last_log > 30:
                    last_log = now
                    logger.debug(
                        "cam-ingest {} (stream={}): {:.1f} MB pushed",
                        mac, stream, total / (1024 * 1024),
                    )
        finally:
            with contextlib.suppress(OSError):
                proc.stdin.close()

    async def _default_ffmpeg_factory(
        self, stream_name: str
    ) -> asyncio.subprocess.Process:
        """Spawn ffmpeg to push the MJPEG stream into mediamtx as RTSP.

        We pass through MJPEG as-is (``-c:v copy``); mediamtx 1.x speaks
        RTP/MJPEG and the worker's OpenCV stack handles it through the
        same ffmpeg backend already used for the phone streams.

        ``-use_wallclock_as_timestamps 1`` is critical: ffmpeg's MJPEG
        demuxer otherwise stamps every frame at the same nominal rate
        regardless of arrival time, which gives mediamtx the impression
        of a frozen clock and trips its readTimeout.
        """
        target = f"{self.mediamtx_publish_url.rstrip('/')}/{stream_name}"
        cmd = [
            "ffmpeg",
            "-hide_banner", "-loglevel", "warning",
            "-fflags", "nobuffer",
            "-use_wallclock_as_timestamps", "1",
            "-f", "mjpeg",
            "-i", "pipe:0",
            "-c:v", "copy",
            "-f", "rtsp",
            "-rtsp_transport", "tcp",
            target,
        ]
        logger.debug("spawning ffmpeg: {}", " ".join(cmd))
        return await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )


@asynccontextmanager
async def signal_aware_server(server: CamIngestServer):
    """Wire SIGINT/SIGTERM to a graceful stop."""
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        # Windows / non-unix can't install signal handlers — degrade silently.
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, server.stop)
    try:
        yield server
    finally:
        pass


async def run(
    config_path: Path,
    *,
    mediamtx_publish_url: str,
    ingest_token: str,
    listen_host: str = "0.0.0.0",
    listen_port: int = 9001,
    db_path: str | Path | None = None,
) -> None:
    """Entry point used by the CLI."""
    logger.remove()
    logger.add(
        sys.stderr,
        level=os.environ.get("PEUPLC_LOG_LEVEL", "INFO"),
        format=(
            "<green>{time:YYYY-MM-DD HH:mm:ss.SSS}</green> | "
            "<level>{level: <8}</level> | "
            "<cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> - "
            "<level>{message}</level>"
        ),
    )
    server = CamIngestServer(
        config_path=config_path,
        mediamtx_publish_url=mediamtx_publish_url,
        ingest_token=ingest_token,
        listen_host=listen_host,
        listen_port=listen_port,
        db_path=db_path,
    )
    async with signal_aware_server(server):
        await server.serve()
