#!/bin/sh
# Fortnite Crew local app - run on macOS/Linux.
cd "$(dirname "$0")" || exit 1
python3 -m pip install --quiet requests
python3 local_app.py
