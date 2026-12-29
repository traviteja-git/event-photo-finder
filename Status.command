#!/usr/bin/env bash
# Double-click me on a Mac.
cd "$(dirname "$0")"
GUI=1 ./photos.sh status
echo; read -r -p "Press Return to close this window."
