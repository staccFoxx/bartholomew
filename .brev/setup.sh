#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
chmod +x "$REPO_ROOT/brev_nim_node/brev_setup.sh"
exec "$REPO_ROOT/brev_nim_node/brev_setup.sh"
