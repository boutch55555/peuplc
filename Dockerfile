# Worker image: Ultralytics base (CUDA + torch + opencv + ultralytics already
# baked in) + the small Python deps our package needs. Image grows by ~50 MB
# on top of the ~5 GB Ultralytics base.

FROM ultralytics/ultralytics:8.4.109

# Extra apt deps:
#   * android-tools-adb — watchdog uses it to revive phones via ADB
#   * ffmpeg            — cam-ingest spawns it per ESP32-CAM connection to
#                          re-wrap the raw MJPEG stream as RTSP into mediamtx
# Both go in the shared worker image so we only build / push one tag.
RUN apt-get update \
    && apt-get install -y --no-install-recommends android-tools-adb ffmpeg \
    && rm -rf /var/lib/apt/lists/*

# Extra Python deps not present in the Ultralytics image. Pinned loosely; uv.lock
# is the source of truth for the development environment.
RUN pip install --no-cache-dir \
        typer>=0.12 \
        loguru>=0.7 \
        pydantic-settings>=2.14.2 \
        pyyaml>=6.0 \
        rich>=13.7 \
        fastapi>=0.141.1 \
        uvicorn[standard]>=0.30 \
        sse-starlette>=2.1 \
        jinja2>=3.1 \
        itsdangerous>=2.2 \
        python-multipart>=0.0.32 \
        starlette>=1.3.1 \
        httpx2>=2.7.0 \
    && rm -rf /root/.cache

# Install our package in editable-ish mode (no deps, since the base already
# has the heavy ones). Source is COPYed so that a rebuild without --no-cache
# picks up changes; in dev a bind-mount + PYTHONPATH works too.
COPY pyproject.toml README.md LICENSE /workspace/
COPY src/ /workspace/src/
WORKDIR /workspace
RUN pip install --no-cache-dir --no-deps -e . && rm -rf /root/.cache

ENV PYTHONPATH=/workspace/src
# Match Ultralytics image conventions; the entrypoint is bash to allow ad-hoc
# debugging via `docker compose run worker bash`.
ENTRYPOINT []
CMD ["peuplc", "--help"]
