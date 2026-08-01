"""Shared on-disk ingest token persistence.

Both the dashboard and the cam-ingest service need to agree on a
pre-shared token that ESP32-CAMs present during the TCP handshake. To
spare the operator from manually generating one and pasting it into
``.env`` (and from accidentally committing it to ``streams.yaml``), the
dashboard generates a strong random token on first boot and writes it
to a single dedicated file. cam-ingest then reads it back. The file
lives in the same bind-mounted ``./config`` directory both services
already share, so no extra plumbing is required.

Precedence the call sites should honour:

1. An explicit value passed via CLI / env var (operator override).
2. The on-disk token file produced by ``ensure_token``.
3. The deprecated ``esp_defaults.ingest_token`` YAML field (only used
   as a one-shot migration source: if present, we copy it into the
   token file and clear it from YAML).

The file is written with ``0o600`` permissions so it's not world-
readable on a shared host even though Docker volumes are typically
``root:root`` already.
"""

from __future__ import annotations

import os
import secrets
import stat
from pathlib import Path

from loguru import logger

DEFAULT_TOKEN_PATH = Path("/config/ingest_token")
"""Where the dashboard / cam-ingest containers see the token file.

Both services bind-mount ``./config`` from the host, so anything we
write here is visible to both and survives ``docker compose down`` /
``up`` cycles.
"""

# 32 bytes -> ~43 url-safe characters. More than enough entropy (256 bits)
# without producing an unwieldy string in logs or the ESP serial CLI.
_TOKEN_BYTES = 32


def _generate() -> str:
    return secrets.token_urlsafe(_TOKEN_BYTES)


def read_token(path: Path = DEFAULT_TOKEN_PATH) -> str | None:
    """Return the token from ``path``, or None if the file is missing
    or empty. Stripped of trailing newlines so a token typed in by a
    human with a trailing ``\\n`` doesn't subtly mismatch.
    """
    try:
        raw = path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return None
    except OSError as e:
        logger.warning("ingest token: failed to read {}: {}", path, e)
        return None
    return raw or None


def write_token(token: str, path: Path = DEFAULT_TOKEN_PATH) -> None:
    """Atomically replace ``path`` with ``token``, ``0o600``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    # ``write_text`` doesn't accept a mode argument, so create the file
    # via ``os.open`` with the right perms first, then write through it.
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(token.strip() + "\n")
    except Exception:
        # Clean up the half-written tmp file so we don't leave a stale
        # empty token lying around if the disk is full or similar.
        tmp.unlink(missing_ok=True)
        raise
    os.replace(tmp, path)
    # On some hosts (older Docker, NFS) ``os.open`` perms get masked by
    # umask; nail them down explicitly.
    try:
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    except OSError as e:
        logger.warning("ingest token: chmod 0600 failed on {}: {}", path, e)


def ensure_token(
    path: Path = DEFAULT_TOKEN_PATH,
    *,
    seed: str | None = None,
) -> tuple[str, bool]:
    """Read the token from ``path``, generating one if absent.

    ``seed`` lets the caller migrate an existing token (e.g. one that
    used to live in ``streams.yaml`` or in an env var). When provided
    and the on-disk file is empty, we write ``seed`` instead of
    generating a fresh value, so existing ESPs already provisioned
    with that token keep working.

    Returns ``(token, created)`` where ``created`` is True if we just
    materialised the file (the caller may want to log it / surface it
    in a "first run" banner).
    """
    existing = read_token(path)
    if existing:
        return existing, False
    token = (seed.strip() if seed else "") or _generate()
    write_token(token, path)
    logger.info(
        "ingest token: {} a fresh token at {} ({} bytes)",
        "migrated" if seed else "generated",
        path,
        len(token),
    )
    return token, True


def rotate_token(path: Path = DEFAULT_TOKEN_PATH) -> str:
    """Generate a brand-new token, overwriting any existing one. The
    operator must then restart cam-ingest and re-provision their ESP
    fleet for the new value to take effect."""
    token = _generate()
    write_token(token, path)
    logger.warning(
        "ingest token: rotated at {}. cam-ingest must be restarted and "
        "every ESP32-CAM re-provisioned for the change to take effect.",
        path,
    )
    return token
