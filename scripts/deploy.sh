#!/usr/bin/env bash
# Push the current branch to the server and restart Docker Compose.
#
# Requires `./scripts/setup_server.sh` to have been run once.

set -euo pipefail

REMOTE_HOST="${REMOTE_HOST:-}"
WORK_DIR="${WORK_DIR:-/opt/peuplc}"

if [[ -z "${REMOTE_HOST}" ]]; then
    echo "!! Set REMOTE_HOST=user@host before deploying." >&2
    exit 2
fi

BRANCH="$(git rev-parse --abbrev-ref HEAD)"
if [ "${BRANCH}" != "main" ]; then
    echo "!! You are on branch '${BRANCH}', not 'main'. Push anyway? [y/N]" >&2
    read -r ans
    [[ "${ans}" =~ ^[Yy]$ ]] || exit 1
fi

if ! git remote | grep -q '^server$'; then
    echo "!! Git remote 'server' not configured. Run ./scripts/setup_server.sh first." >&2
    exit 1
fi

echo ">> Pushing ${BRANCH} to server"
git push server "${BRANCH}:main"

echo ">> Bringing services up on ${REMOTE_HOST}"
ssh "${REMOTE_HOST}" bash <<EOF
set -euo pipefail
cd "${WORK_DIR}"
if [ ! -f .env ]; then
    echo "!! No ${WORK_DIR}/.env on server. Copy .env.example and fill it in first." >&2
    exit 1
fi
docker compose pull
docker compose up -d --remove-orphans
docker compose ps
EOF

echo ">> Done."
