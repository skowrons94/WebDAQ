#!/bin/sh
# WebDAQ, where this release was unpacked: the same commands as
# scripts/standalone.py, with the Python that came in the archive.
#
#   ./webdaq serve ~/experiments/test --demo     try it without hardware
#   ./webdaq users add <name>
#   sudo ./install.sh                            install it as a service
here=$(dirname "$(readlink -f "$0")")
exec "$here/python/bin/python3" -X utf8 "$here/scripts/standalone.py" "$@"
