#!/bin/bash
# Runs the inventory push using laptop/config.env. Scheduled once an hour by cron (macOS/Linux)
# or Task Scheduler (Windows, see the README).
cd "$(dirname "$0")" || exit 1
set -a
. ./config.env
set +a
exec /usr/bin/env python3 push_inventory.py
