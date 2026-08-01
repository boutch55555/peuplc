# MediaMTX configuration for the peuplc people counter.
#
# We ingest streams from phones (Larix Broadcaster) over SRT — chosen for its
# robustness over flaky cellular links — and republish them locally over RTSP
# so that our Python workers can consume them with OpenCV.
#
# Phones publish to:
#   srt://<server>:8890?streamid=publish:entrance1:<token>
# Workers read from:
#   rtsp://mediamtx:8554/entrance1   (from inside the docker network)
#   rtsp://127.0.0.1:8554/entrance1  (from the host)

###############################################################################
# Global
###############################################################################
logLevel: info
logDestinations: [stdout]
readTimeout: 10s
writeTimeout: 10s
writeQueueSize: 2048

###############################################################################
# Authentication
#
# Tokens are loaded from environment variables so the YAML can stay in git.
# Set them in a .env file next to docker-compose.yml. See README.
###############################################################################
authMethod: internal
authInternalUsers:
  - user: publisher
    pass: __PUBLISH_TOKEN__
    ips: []
    permissions:
      - action: publish
  - user: any
    pass: ""
    ips: ["127.0.0.1", "::1", "172.16.0.0/12", "192.168.0.0/16", "10.0.0.0/8"]
    permissions:
      - action: read
      - action: api
      - action: metrics
      - action: pprof

###############################################################################
# Ingest protocols
###############################################################################

# RTSP (also used as the canonical read protocol for workers).
rtsp: yes
rtspAddress: :8554
protocols: [udp, tcp]

# RTMP — common in cheap apps. Kept available for fallback / older devices.
rtmp: yes
rtmpAddress: :1935

# SRT — preferred for phones on cellular: handles packet loss with retransmission.
srt: yes
srtAddress: :8890

# WebRTC + HLS — handy for browser monitoring of raw streams during setup.
webrtc: yes
webrtcAddress: :8889
hls: yes
hlsAddress: :8888
hlsAlwaysRemux: yes
hlsSegmentDuration: 2s
hlsSegmentCount: 5

# Built-in JSON API + Prometheus metrics for the dashboard.
api: yes
apiAddress: :9997
metrics: yes
metricsAddress: :9998

###############################################################################
# Paths
#
# A single regex path matches every ``entranceN`` (N = 1..100), so adding
# entrances from the dashboard ("active entrances" field) needs no mediamtx
# change. The regex is anchored + digit-only so unrelated path names still
# get a clear "no such path" error.
###############################################################################
pathDefaults:
  source: publisher
  # Allow a re-publish to take over without an explicit close (handy when a
  # phone reconnects after a brief network blip).
  overridePublisher: yes
  # Optional recording. Disabled by default to save disk; flip per-path.
  record: no
  recordPath: /recordings/%path/%Y-%m-%d_%H-%M-%S-%f
  recordFormat: fmp4
  recordSegmentDuration: 1h
  recordDeleteAfter: 72h

paths:
  "~^entrance[0-9]+$":
