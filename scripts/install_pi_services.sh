#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

echo "install_pi_services.sh is kept for compatibility."
echo "Delegating to setup_raspberry_pi.sh."

exec bash "$SCRIPT_DIR/setup_raspberry_pi.sh" "$@"
