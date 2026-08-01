"""Tests for the ESP32-CAM ingest service.

We never actually invoke ffmpeg: the :class:`CamIngestServer` accepts an
``ffmpeg_factory`` callable so we plug in a fake subprocess that exposes
stdin we can inspect.
"""

from __future__ import annotations

import asyncio
import textwrap
from pathlib import Path

import pytest

from ppl_counter.cam_ingest import CamIngestServer, IngestError, _parse_headers


# ---------------------------------------------------------------------------
# Header parser unit tests
# ---------------------------------------------------------------------------
def test_parse_headers_crlf() -> None:
    raw = b"Hi peuplc-cam-ingest/1\r\nMac aabbccddeeff\r\nToken sekret\r\nVersion 0.1.0\r\n"
    h = _parse_headers(raw)
    assert h["mac"] == "aabbccddeeff"
    assert h["token"] == "sekret"
    assert h["version"] == "0.1.0"
    assert h["_greeting"].lower().startswith("hi ")


def test_parse_headers_lf_only() -> None:
    raw = b"Hi cam\nMac aabbccddeeff\nToken sekret\n"
    h = _parse_headers(raw)
    assert h["mac"] == "aabbccddeeff"
    assert h["token"] == "sekret"


def test_parse_headers_rejects_missing_greeting() -> None:
    with pytest.raises(IngestError) as ei:
        _parse_headers(b"Mac aabbccddeeff\n")
    assert ei.value.code == "bad_greeting"


def test_parse_headers_rejects_malformed_line() -> None:
    with pytest.raises(IngestError) as ei:
        _parse_headers(b"Hi cam\nBareword\n")
    assert ei.value.code == "bad_header"


# ---------------------------------------------------------------------------
# Fakes for the async server tests
# ---------------------------------------------------------------------------
class _FakeFFmpegProcess:
    """Minimal stand-in for ``asyncio.subprocess.Process``.

    Exposes a writable, drainable ``stdin`` whose bytes are accumulated in
    :attr:`captured` so the test can assert what the server pumped through.
    """

    def __init__(self) -> None:
        self.captured = bytearray()
        self.returncode: int | None = None
        self.stdin = self._Stdin(self.captured)
        self.terminated = False
        self.killed = False

    class _Stdin:
        def __init__(self, sink: bytearray) -> None:
            self._sink = sink
            self._closed = False

        def write(self, data: bytes) -> None:
            if self._closed:
                raise BrokenPipeError
            self._sink.extend(data)

        async def drain(self) -> None:
            return None

        def is_closing(self) -> bool:
            return self._closed

        def close(self) -> None:
            self._closed = True

    def terminate(self) -> None:
        self.terminated = True
        self.returncode = 0

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9

    async def wait(self) -> int:
        if self.returncode is None:
            self.returncode = 0
        return self.returncode


@pytest.fixture
def cfg_path(tmp_path: Path) -> Path:
    p = tmp_path / "streams.yaml"
    p.write_text(
        textwrap.dedent(
            """
            db_path: /tmp/x.db
            streams:
              entrance1:
                line: [0, 0, 100, 100]
                source_mac: "aabbccddeeff"
              entrance2:
                line: [0, 0, 100, 100]
            """
        ),
        encoding="utf-8",
    )
    return p


async def _connect(server: CamIngestServer, port: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    return await asyncio.open_connection("127.0.0.1", port)


async def _read_line(reader: asyncio.StreamReader, timeout: float = 2.0) -> bytes:
    return await asyncio.wait_for(reader.readline(), timeout=timeout)


# ---------------------------------------------------------------------------
# End-to-end async tests
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_happy_path_pumps_bytes_to_ffmpeg(
    cfg_path: Path, unused_tcp_port: int
) -> None:
    fake_procs: list[_FakeFFmpegProcess] = []

    async def fake_factory(stream_name: str) -> _FakeFFmpegProcess:
        assert stream_name == "entrance1"
        p = _FakeFFmpegProcess()
        fake_procs.append(p)
        return p  # type: ignore[return-value]

    server = CamIngestServer(
        config_path=cfg_path,
        mediamtx_publish_url="rtsp://test:8554",
        ingest_token="sekret",
        listen_host="127.0.0.1",
        listen_port=unused_tcp_port,
        ffmpeg_factory=fake_factory,  # type: ignore[arg-type]
    )
    serve_task = asyncio.create_task(server.serve())
    try:
        # Give the server a tick to bind.
        await asyncio.sleep(0.05)

        reader, writer = await _connect(server, unused_tcp_port)
        writer.write(
            b"Hi peuplc-cam-ingest/1\r\n"
            b"Mac aabbccddeeff\r\n"
            b"Token sekret\r\n"
            b"Version 0.1.0\r\n"
            b"\r\n"
        )
        # Send a payload IMMEDIATELY (no flush in between) so we also exercise
        # the "leftover bytes after header" code path.
        payload = b"\xff\xd8FAKE-JPEG-1\xff\xd9\xff\xd8FAKE-JPEG-2\xff\xd9"
        writer.write(payload)
        await writer.drain()

        reply = await _read_line(reader)
        assert reply.startswith(b"OK"), reply
        assert b"stream=entrance1" in reply
        # The handshake reply carries the cam's capture config (CameraParams
        # defaults: VGA / 10 fps / quality 12) so the firmware can pull it.
        assert b"framesize=VGA" in reply
        assert b"fps=10" in reply
        assert b"quality=12" in reply

        # Give the pump loop a moment to forward bytes to ffmpeg's stdin.
        for _ in range(20):
            if fake_procs and bytes(fake_procs[0].captured) == payload:
                break
            await asyncio.sleep(0.02)

        assert fake_procs, "ffmpeg_factory was never called"
        assert bytes(fake_procs[0].captured) == payload

        writer.close()
        await writer.wait_closed()

        # ffmpeg should be torn down on disconnect.
        for _ in range(20):
            if fake_procs[0].terminated:
                break
            await asyncio.sleep(0.02)
        assert fake_procs[0].terminated
    finally:
        server.stop()
        await asyncio.wait_for(serve_task, timeout=2.0)


@pytest.mark.asyncio
async def test_bad_token_is_rejected(
    cfg_path: Path, unused_tcp_port: int
) -> None:
    spawned: list[_FakeFFmpegProcess] = []

    async def fake_factory(name: str) -> _FakeFFmpegProcess:
        p = _FakeFFmpegProcess()
        spawned.append(p)
        return p  # type: ignore[return-value]

    server = CamIngestServer(
        config_path=cfg_path,
        mediamtx_publish_url="rtsp://test:8554",
        ingest_token="sekret",
        listen_host="127.0.0.1",
        listen_port=unused_tcp_port,
        ffmpeg_factory=fake_factory,  # type: ignore[arg-type]
    )
    serve_task = asyncio.create_task(server.serve())
    try:
        await asyncio.sleep(0.05)
        reader, writer = await _connect(server, unused_tcp_port)
        writer.write(
            b"Hi cam\r\nMac aabbccddeeff\r\nToken WRONG\r\n\r\n"
        )
        await writer.drain()
        reply = await _read_line(reader)
        assert reply.startswith(b"ERR auth"), reply
        assert not spawned, "ffmpeg must NOT be spawned for unauth clients"
    finally:
        writer.close()
        await writer.wait_closed()
        server.stop()
        await asyncio.wait_for(serve_task, timeout=2.0)


@pytest.mark.asyncio
async def test_unknown_mac_is_rejected_with_helpful_msg(
    cfg_path: Path, unused_tcp_port: int
) -> None:
    spawned: list[_FakeFFmpegProcess] = []

    async def fake_factory(name: str) -> _FakeFFmpegProcess:
        p = _FakeFFmpegProcess()
        spawned.append(p)
        return p  # type: ignore[return-value]

    server = CamIngestServer(
        config_path=cfg_path,
        mediamtx_publish_url="rtsp://test:8554",
        ingest_token="sekret",
        listen_host="127.0.0.1",
        listen_port=unused_tcp_port,
        ffmpeg_factory=fake_factory,  # type: ignore[arg-type]
    )
    serve_task = asyncio.create_task(server.serve())
    try:
        await asyncio.sleep(0.05)
        reader, writer = await _connect(server, unused_tcp_port)
        writer.write(
            b"Hi cam\r\nMac 010203040506\r\nToken sekret\r\n\r\n"
        )
        await writer.drain()
        reply = await _read_line(reader)
        assert reply.startswith(b"ERR unknown_mac"), reply
        # Server should include the offending MAC so the operator knows
        # what to add to streams.yaml.
        assert b"010203040506" in reply
        assert not spawned
    finally:
        writer.close()
        await writer.wait_closed()
        server.stop()
        await asyncio.wait_for(serve_task, timeout=2.0)


@pytest.mark.asyncio
async def test_handshake_timeout(
    cfg_path: Path, unused_tcp_port: int, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A client that connects but never sends headers is dropped."""
    import ppl_counter.cam_ingest as ci_mod

    monkeypatch.setattr(ci_mod, "_HANDSHAKE_TIMEOUT_S", 0.2)

    server = CamIngestServer(
        config_path=cfg_path,
        mediamtx_publish_url="rtsp://test:8554",
        ingest_token="sekret",
        listen_host="127.0.0.1",
        listen_port=unused_tcp_port,
    )
    serve_task = asyncio.create_task(server.serve())
    try:
        await asyncio.sleep(0.05)
        reader, writer = await _connect(server, unused_tcp_port)
        # Don't send anything. Server should hang up within ~_HANDSHAKE_TIMEOUT_S.
        data = await asyncio.wait_for(reader.read(256), timeout=1.5)
        # The server tries to send an ERR line; if the connection was
        # already dropped we'll just see EOF. Both are acceptable.
        assert data == b"" or data.startswith(b"ERR")
    finally:
        writer.close()
        await writer.wait_closed()
        server.stop()
        await asyncio.wait_for(serve_task, timeout=2.0)
