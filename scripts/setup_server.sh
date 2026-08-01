#!/usr/bin/env bash
# One-shot bootstrap of the deploy target on the remote server.
#
# What it does:
#   * Creates /opt/peuplc.git as a bare git repo we push to.
#   * Creates /opt/peuplc as the checked-out worktree.
#   * Installs a post-receive hook that updates the worktree on every push.
#
# Run this ONCE per server (idempotent: safe to re-run).
#
# Usage:
#   ./scripts/setup_server.sh user@host
#
# Override the remote paths with REPO_DIR and WORK_DIR when /opt is not
# appropriate for your server.

set -euo pipefail

REMOTE="${1:-${REMOTE_HOST:-}}"
REPO_DIR="${REPO_DIR:-/opt/peuplc.git}"
WORK_DIR="${WORK_DIR:-/opt/peuplc}"

if [[ -z "${REMOTE}" ]]; then
    echo "usage: $0 user@host" >&2
    echo "       or set REMOTE_HOST=user@host" >&2
    exit 2
fi

echo ">> Bootstrapping ${REMOTE}: ${REPO_DIR} (bare) + ${WORK_DIR} (worktree)"

ssh "${REMOTE}" bash -s <<EOF
set -euo pipefail

mkdir -p "${REPO_DIR}" "${WORK_DIR}"

if [ ! -d "${REPO_DIR}/refs" ]; then
    git init --bare --initial-branch=main "${REPO_DIR}"
fi

cat > "${REPO_DIR}/hooks/post-receive" <<'HOOK'
#!/usr/bin/env bash
set -euo pipefail
WORK_DIR="${WORK_DIR}"
GIT_DIR="${REPO_DIR}"
while read -r oldrev newrev refname; do
    branch="\${refname#refs/heads/}"
    if [ "\${branch}" = "main" ]; then
        echo ">> Updating \${WORK_DIR} to \${newrev:0:12}"
        git --work-tree="\${WORK_DIR}" --git-dir="\${GIT_DIR}" checkout -f main
    fi
done
HOOK
chmod +x "${REPO_DIR}/hooks/post-receive"

echo "OK: bare=${REPO_DIR}, worktree=${WORK_DIR}"
EOF

# Wire up the local remote.
REMOTE_URL="${REMOTE}:${REPO_DIR}"
if git remote | grep -q '^server$'; then
    git remote set-url server "${REMOTE_URL}"
else
    git remote add server "${REMOTE_URL}"
fi
echo ">> Local remote 'server' -> ${REMOTE_URL}"
echo ">> Now run: git push server main"
