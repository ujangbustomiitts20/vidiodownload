#!/bin/sh
set -eu
cd -- "$(dirname -- "$0")/.."
PYTHON_BUILD=${AMBIL_BUILD_PYTHON:-python3}
"$PYTHON_BUILD" -m venv .build-venv
.build-venv/bin/python -m pip install --upgrade pip
.build-venv/bin/python -m pip install -r requirements-deploy.txt
exec .build-venv/bin/python deploy/build_offline.py "$@"
