# Contributing to peuplc

Thank you for contributing. The project combines a Python application,
ESP32-CAM firmware, and a small Android application. Contributions should stay
focused and include checks appropriate for the component being changed.

## Python environment

The project supports Python 3.10 through 3.12 and uses
[uv](https://docs.astral.sh/uv/).

```bash
uv sync --locked
uv run ruff check .
uv run mypy src
uv run pytest
uv build
```

The standard test suite does not require Ultralytics. Use
`uv sync --locked --extra yolo` only when developing or testing YOLO paths with
a real model.

Run `uv lock --check` after changing `pyproject.toml`. When dependencies are
changed intentionally, run `uv lock` instead and commit `pyproject.toml` and
`uv.lock` together.

## Docker and hardware

Validate the Compose configuration with a placeholder token:

```bash
MEDIAMTX_PUBLISH_TOKEN=test-token docker compose config --quiet
```

Android and ESP32 builds are containerized:

```bash
./android-companion/build.sh
./firmware/esp32-cam/build.sh
```

These builds download large images and toolchains. State in the pull request
when they could not be run. Tests that require a camera, phone, GPU, or RTSP
stream should be documented as reproducible manual tests.

## Pull requests

- Explain the problem and expected behavior.
- Add or update tests when behavior changes.
- Never commit `.env`, `config/streams.yaml`, `config/phones.yaml`, ingestion
  tokens, videos, SQLite databases, or model weights.
- Keep examples generic: the repository must not contain production addresses,
  identities, or network topology.
- Update the README or guides when a user-visible command or configuration
  changes.

For vulnerabilities, follow [SECURITY.md](SECURITY.md) instead of opening a
public issue.
