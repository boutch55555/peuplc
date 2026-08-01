# Changelog

All notable changes to this project are documented in this file. The format is
based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this
project follows [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- automatic, adaptive low-light correction for motion detection;
- protection against full-frame false blobs caused by global exposure changes;
- luminance and foreground telemetry in diagnostics;
- experimental watershed splitting for merged groups, with a lossless fallback;
- ESP32-CAM firmware developer documentation.

### Changed

- global cost-based track association to reduce identity changes when people
  cross paths;
- diagnostic mask rendering no longer mutates MOG2 or the low-light EMA.

## [0.1.0] - 2026-07-31

### Added

- multi-stream counting using motion, YOLO, or a hybrid pipeline;
- supervised workers, SQLite persistence, and a FastAPI dashboard;
- calibration, diagnostics, and site management from the dashboard;
- MediaMTX ingestion for Android phones and ESP32-CAM devices;
- Android provisioning tools and ESP32-CAM firmware;
- tests, Python CI, and automated Android builds.

### Security

- optional authentication for administration surfaces;
- ingestion tokens generated on disk and excluded from Git;
- validation of post-login admin redirects.
