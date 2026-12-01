#!/bin/sh
# Install WebDAQ from this unpacked release, or upgrade the one that is there.
#
#   sudo ./install.sh                  the service, on this computer only (port 5001)
#   sudo ./install.sh --lan            reachable from other computers
#   sudo ./install.sh --port 8080 --experiments /data/experiments
#
#   --prefix DIR        where the program goes              (default /opt/webdaq)
#   --data DIR          accounts and settings (WEBDAQ_HOME) (default /var/lib/webdaq)
#   --experiments DIR   where experiments are made          (default <data>/experiments)
#   --port N            the port of the pages               (default 5001)
#   --lan               listen on every address, not only on this computer
#   --user NAME         the account the server runs as; created if missing (default webdaq)
#   --no-self-update    the program folder stays root's: updates are installed
#                       with this script, not from the page
#   --no-start          register the service, do not start it
#   --no-service        only put the files in place (needs no root with a --prefix of yours)
#
# The same command with a newer release upgrades: the server is stopped
# cleanly, the new version put next to the old one, the service started.
# Accounts, settings and experiments are not touched; an upgrade keeps the
# choices of the installation unless they are given again.
#
# What it does, and no more: copies this folder to <prefix>/versions/<version>,
# creates the account, writes <prefix>/webdaq.json and /etc/systemd/system/webdaq.service,
# links /usr/local/bin/webdaq. Nothing is downloaded. Remove it with
# <prefix>/current/uninstall.sh.
set -eu

here=$(dirname "$(readlink -f "$0")")
prefix=""; data=""; experiments=""; port=""; lan=""; user=""
service=1; extra=""

need() { [ $# -ge 2 ] || { echo "$1 needs a value." >&2; exit 2; }; }
while [ $# -gt 0 ]; do
    case "$1" in
        --prefix) need "$@"; prefix="$2"; shift ;;
        --data) need "$@"; data="$2"; shift ;;
        --experiments) need "$@"; experiments="$2"; shift ;;
        --port) need "$@"; port="$2"; shift ;;
        --user) need "$@"; user="$2"; shift ;;
        --lan) lan="yes" ;;
        --local) lan="no" ;;
        --no-self-update|--no-start) extra="$extra $1" ;;
        --no-service) service=0; extra="$extra $1" ;;
        -h|--help) sed -n '2,27p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "Unknown option: $1  (see ./install.sh --help)" >&2; exit 2 ;;
    esac
    shift
done

say() { printf '  %s %s\n' "$1" "$2"; }
fail() { say x "$1" >&2; exit 1; }

[ -f "$here/MANIFEST.json" ] && [ -f "$here/VERSION" ] || \
    fail "Run this from the unpacked release: MANIFEST.json and VERSION are not next to it."
python="$here/python/bin/python3"
"$python" -c 'import sys' 2>/dev/null || \
    fail "The Python of this release does not run here: it is built for $(sed -n 's/.*"platform": *"\([^"]*\)".*/\1/p' "$here/MANIFEST.json") and needs glibc 2.28 or later (this is $(uname -m), $(getconf GNU_LIBC_VERSION 2>/dev/null || echo 'an unknown C library'))."
version=$(cat "$here/VERSION")
prefix=${prefix:-/opt/webdaq}

if [ "$service" = 1 ] && [ "$(id -u)" != 0 ]; then
    fail "Installing the service needs root: run  sudo ./install.sh  (or --no-service --prefix <a folder of yours> to only unpack)."
fi
case "$port" in ''|*[!0-9]*) [ -z "$port" ] || fail "The port is a number." ;; esac

# An upgrade keeps what the installation was told, unless it is said again.
kept() {
    [ -f "$prefix/webdaq.json" ] || return 0
    "$python" -c '
import json, sys
try:
    value = json.load(open(sys.argv[1], encoding="utf-8-sig")).get(sys.argv[2])
except (OSError, ValueError, AttributeError):
    value = None
print("" if value is None else value)' "$prefix/webdaq.json" "$1"
}
upgrade=0
if [ -f "$prefix/webdaq.json" ]; then
    upgrade=1
    data=${data:-$(kept home)}
    experiments=${experiments:-$(kept experiments)}
    port=${port:-$(kept port)}
    user=${user:-$(kept user)}
    if [ -z "$lan" ]; then
        [ "$(kept host)" = "0.0.0.0" ] && lan="yes" || lan="no"
    fi
fi
data=${data:-/var/lib/webdaq}
experiments=${experiments:-$data/experiments}
port=${port:-5001}
[ "$lan" = "yes" ] && extra="$extra --lan"
if [ "$(id -u)" = 0 ]; then
    user=${user:-webdaq}
else
    user=${user:-$(id -un)}
fi

echo "WebDAQ $version -> $prefix"

# The account the server runs as: no login, no password.
if [ "$(id -u)" = 0 ] && ! id "$user" >/dev/null 2>&1; then
    nologin=$(command -v nologin || echo /usr/sbin/nologin)
    useradd --system --user-group --home-dir "$data" --no-create-home --shell "$nologin" "$user" \
        || fail "The account $user could not be created."
    say + "Account $user created (no login)"
    # Serial instruments (a picoammeter on USB) belong to this group on most systems.
    if getent group dialout >/dev/null 2>&1; then
        usermod -a -G dialout "$user" 2>/dev/null || true
    fi
fi

# The files: next to the versions that are there, under a name of their own
# only when complete. The version that runs is never written over.
target="$prefix/versions/$version"
mkdir -p "$prefix/versions"
current=""
[ -L "$prefix/current" ] && current=$(basename "$(readlink -f "$prefix/current")")
if [ "$current" = "$version" ]; then
    say - "Version $version is the one in use: its files are left, the installation is configured again"
else
    rm -rf "$target.new" "$target"
    # Not cp -a: on SELinux systems that would carry the labels of the folder
    # this was unpacked in, and systemd may not start what is labelled as a
    # user's own file.
    cp -R -P --preserve=mode,timestamps,links "$here" "$target.new"
    mv "$target.new" "$target"
    chmod 755 "$prefix" "$prefix/versions" "$target"
    if command -v restorecon >/dev/null 2>&1; then
        restorecon -R "$prefix" >/dev/null 2>&1 || true
    fi
    say + "Files copied"
fi

# Everything else is the same on every system (scripts/webdaq_installed.py).
result=0
# shellcheck disable=SC2086
"$target/python/bin/python3" -X utf8 "$target/scripts/standalone.py" installed \
    --root "$prefix" --version "$version" --kind linux-package \
    --home "$data" --experiments "$experiments" --port "$port" --user "$user" $extra || result=$?

if [ "$(id -u)" = 0 ] && [ -d /usr/local/bin ]; then
    ln -sfn "$prefix/bin/webdaq" /usr/local/bin/webdaq
    say · "The command:  webdaq   (service start|stop|status, users, backup, update, caen build)"
else
    say · "The command:  $prefix/bin/webdaq"
fi
if [ "$upgrade" = 0 ]; then
    say · "CAEN boards need CAEN's libraries, which no release may contain: see Help, Installation, \"CAEN boards\"."
fi
exit $result
