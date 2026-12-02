#!/usr/bin/env bash
# Run the server test suite.
#
#   ./tests/run_tests.sh            all tests
#   ./tests/run_tests.sh stats      only modules whose name matches *stats*
#
# Runs in TEST_FLAG mode (simulated boards and picoammeter) from a scratch
# working directory, so a real setup's conf/ and data/ are never touched. The
# work is done by tests/run_tests.py, which is what to run where there is no
# bash (Windows):  python tests/run_tests.py

set -uo pipefail

SERVER_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$SERVER_DIR" || exit 1

if ! python -c "import flask" >/dev/null 2>&1; then
    echo "This interpreter has no Flask: $(command -v python || echo 'no python on PATH')" >&2
    echo "Activate the environment first:  conda activate ${WEBDAQ_CONDA_ENV:-${LUNA_CONDA_ENV:-webdaq}}" >&2
    echo "(or, without conda:  pip install -r requirements.txt)" >&2
    exit 1
fi

exec python tests/run_tests.py "$@"
