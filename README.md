# peuplc — multi-entrance people counter

`peuplc` counts people entering and leaving a venue in real time using multiple
cameras. Android phones or ESP32-CAM devices publish streams to MediaMTX; Python
workers detect and track crossings, store events in SQLite, and feed a FastAPI
dashboard.

```text
[Phones / ESP32-CAM] -> [MediaMTX] -> [Python workers] -> [SQLite]
                                                |             |
                                                +--> [live dashboard]
```

The project is in **alpha**: the pipeline, dashboard, and provisioning tools
work, but accuracy depends heavily on camera placement and must be validated at
each site before operational use.

## Features

- bidirectional counting across a virtual line;
- motion, YOLO, or hybrid motion + YOLO detection;
- dynamic supervision of multiple streams and configuration reloads;
- SQLite persistence, diagnostics, and live public/admin dashboards;
- entrance calibration and tuning from the dashboard;
- SRT/RTSP ingestion through MediaMTX;
- Android fleet provisioning through ADB;
- secret-free ESP32-CAM firmware flashable from a browser.

## Requirements

- Python 3.10 through 3.12;
- [uv](https://docs.astral.sh/uv/) for the Python environment;
- Docker with the Compose plugin for the complete stack;
- an NVIDIA GPU and `nvidia-container-toolkit` for production YOLO inference.
  The `motion` method runs on CPU.

## Local setup

```bash
git clone <repository-url>
cd peuplc
uv sync --locked
uv run peuplc info
```

This installs everything required for `motion` mode. To enable YOLO on CPU,
install the corresponding extra. On an NVIDIA server, the `gpu` extra includes
YOLO and CUDA builds of PyTorch:

```bash
uv sync --locked --extra yolo
uv sync --locked --extra gpu
```

To test with a video:

```bash
# Place a video in data/input/ first.
uv run peuplc pick-line data/input/test.mp4

uv run peuplc count data/input/test.mp4 \
  --method motion \
  --line 100,540,1820,540 \
  --output data/output/test-annotated.mp4 \
  --csv data/output/test-events.csv \
  --label-a entry --label-b exit
```

YOLO mode downloads `yolo11n.pt` on first use:

```bash
uv run peuplc count data/input/test.mp4 \
  --method yolo \
  --line 100,540,1820,540 \
  --imgsz 1280 --conf 0.25 \
  --output data/output/test-yolo.mp4
```

### Choosing a method

| Method | Strengths | Limitations |
|---|---|---|
| `motion` | fast on CPU; effective with a fixed camera | may merge groups; reacts to any motion |
| `yolo` | separates people more effectively; filters other objects | more expensive; less reliable from a top-down view without adaptation |
| `hybrid` | reserves YOLO for ambiguous blobs | requires configuration and dependencies from both methods |

Run `uv run peuplc count --help` for detailed options. With a fixed
camera, start with `motion`, calibrate the line and areas, then evaluate
`hybrid` if groups are undercounted. Motion mode enables adaptive low-light
correction (`motion.low_light_mode: auto`) by default and rejects global
exposure jumps. Watershed splitting for merged groups is experimental and
disabled by default. These settings are available in the advanced calibration
panel and in YAML.

## Docker stack

Prepare the two local files, both ignored by Git:

```bash
cp .env.example .env
cp config/streams.yaml.example config/streams.yaml
```

At minimum, replace the sample token and set an administrator password:

```bash
openssl rand -hex 24
# Copy the value to MEDIAMTX_PUBLISH_TOKEN in .env.
# Also set PEUPLC_ADMIN_PASSWORD for every exposed deployment.
```

Start the stack:

```bash
docker compose build
docker compose up -d
docker compose ps
docker compose exec workers peuplc streams status \
  --config /config/streams.yaml
```

The dashboard is available at `http://localhost:8080`. `/` displays public
counters, while `/admin` provides operational controls.

Optional profiles:

```bash
# Replay a local video through MediaMTX.
docker compose --profile demo up -d simpub

# Accept ESP32-CAM connections.
docker compose --profile cam-ingest up -d

# Monitor and restart Larix through ADB.
docker compose --profile watchdog up -d
```

The `workers` service watches `config/streams.yaml` and applies additions,
removals, and calibration changes without a manual restart.

## Configuration and hardware

- Copy [`config/streams.yaml.example`](config/streams.yaml.example) to
  `config/streams.yaml` to define streams, sites, and counting lines.
- Copy [`config/phones.yaml.example`](config/phones.yaml.example) to
  `config/phones.yaml` to manage an Android fleet.
- See [`docs/phone-setup.md`](docs/phone-setup.md) for Larix and ADB setup.
- See [`docs/esp32-cam-setup.md`](docs/esp32-cam-setup.md) for firmware, Web
  Serial flashing, and the `cam-ingest` service.
- Read [`firmware/esp32-cam/README.md`](firmware/esp32-cam/README.md) before
  modifying or debugging the firmware.

Never commit the real versions of these files: they may contain secrets or
describe a production network.

## Deployment

The provided scripts use a bare Git repository on a Linux server:

```bash
./scripts/setup_server.sh deploy@example.org
REMOTE_HOST=deploy@example.org ./scripts/deploy.sh
```

Remote paths default to `/opt/peuplc.git` and `/opt/peuplc`. Override them with
`REPO_DIR` and `WORK_DIR`. The deployment script pushes the current branch to
`main` on the `server` remote and asks for confirmation when the local branch is
not `main`.

## Quality

```bash
uv run ruff check .
uv run mypy src
uv run pytest
uv build
```

The suite currently contains 221 tests. Some open local sockets; a coding-agent
sandbox may therefore require permission even though the tests do not access
the Internet.

## Repository layout

```text
peuplc/
├── src/ppl_counter/          # CLI, detection, workers, database, and dashboard
├── tests/                    # pytest suite
├── config/                   # secret-free configuration examples
├── mediamtx/                 # MediaMTX template
├── firmware/esp32-cam/       # firmware and containerized PlatformIO build
├── android-companion/        # minimal Android launcher for Larix
├── docs/                     # hardware guides
├── scripts/                  # server bootstrap and deployment
├── Dockerfile
└── docker-compose.yml
```

## Contributing and security

See [CONTRIBUTING.md](CONTRIBUTING.md) for the development environment and
review expectations, and [CHANGELOG.md](CHANGELOG.md) for version history.
Report vulnerabilities according to [SECURITY.md](SECURITY.md), never in a
public issue containing exploitable details.

## License

Distributed under the MIT License. See [LICENSE](LICENSE).

The `yolo` and `hybrid` modes use the optional
[Ultralytics](https://github.com/ultralytics/ultralytics) dependency, which is
distributed under AGPL-3.0 with an Enterprise licensing option. Ensure your
distribution and deployment comply with one of those licenses. The `motion`
mode does not load Ultralytics.
