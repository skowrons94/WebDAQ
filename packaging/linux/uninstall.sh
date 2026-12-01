#!/bin/sh
# Remove WebDAQ from this computer: the service, the command and the program
# folder. The data stays unless --purge is given, and then only the
# installation's own directory (accounts, settings) goes — never the
# experiments.
#
#   sudo /opt/webdaq/current/uninstall.sh [--purge] [--prefix /opt/webdaq]
set -eu

prefix=""
purge=""
while [ $# -gt 0 ]; do
    case "$1" in
        --purge) purge="--purge" ;;
        --prefix) prefix="$2"; shift ;;
        --prefix=*) prefix="${1#--prefix=}" ;;
        -h|--help) sed -n '2,8p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "Unknown option: $1" >&2; exit 2 ;;
    esac
    shift
done

here=$(dirname "$(readlink -f "$0")")
if [ -z "$prefix" ]; then
    # <prefix>/versions/<version>/uninstall.sh
    prefix=$(dirname "$(dirname "$here")")
fi
if [ ! -f "$prefix/webdaq.json" ] || [ ! -d "$prefix/versions" ]; then
    echo "$prefix is not an installation of WebDAQ (no webdaq.json)." >&2
    exit 1
fi

# Not from inside what is about to be deleted.
cd /
"$here/python/bin/python3" -X utf8 "$here/scripts/standalone.py" uninstall --root "$prefix" $purge || \
    echo "  ! The service could not be removed cleanly; continuing." >&2

# In one block: the shell must have read all of it before this file is deleted.
{
    if [ -L /usr/local/bin/webdaq ] && [ "$(readlink /usr/local/bin/webdaq)" = "$prefix/bin/webdaq" ]; then
        rm -f /usr/local/bin/webdaq
    fi
    rm -rf "$prefix"
    echo "  + WebDAQ removed from $prefix."
    exit 0
}
