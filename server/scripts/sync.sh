#!/usr/bin/env bash
#
# An EXAMPLE of copying an experiment's working directory to another computer
# with rsync (a file server, an analysis machine). WebDAQ does not call it;
# run it by hand or from cron, and adapt it to your laboratory.
#
#   sync.sh <working directory> <destination>
#   sync.sh /data/experiments/2026-12C  daq@fileserver.example.org:archive/2026-12C/
#
# The same two can be given as WEBDAQ_SYNC_SOURCE and WEBDAQ_SYNC_DEST.
# Anything after them is passed to rsync (for instance --dry-run, or
# --exclude 'data/*/RAW' to leave the raw files where they are).
#
# Nothing is deleted at the destination. Files of a run that is being written
# are copied as they are at that moment; run it again after the run to have
# them whole. For the records alone (database, settings, logbook) a backup is
# the better tool: Settings, Backups, or `standalone.py backup create`.
set -eu

SOURCE="${1:-${WEBDAQ_SYNC_SOURCE:-}}"
DEST="${2:-${WEBDAQ_SYNC_DEST:-}}"
if [ -z "$SOURCE" ] || [ -z "$DEST" ]; then
    echo "Usage: sync.sh <working directory> <user@host:path> [rsync options]" >&2
    exit 2
fi
[ -d "$SOURCE" ] || { echo "Not a directory: $SOURCE" >&2; exit 1; }
command -v rsync >/dev/null 2>&1 || { echo "rsync is not installed." >&2; exit 1; }
[ $# -ge 2 ] && shift 2 || shift $#

# The trailing slash copies the directory's contents, not the directory.
exec rsync -az --partial --info=stats1 "$@" -- "${SOURCE%/}/" "$DEST"
