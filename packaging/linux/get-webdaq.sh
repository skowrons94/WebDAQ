#!/bin/sh
# Download a release of WebDAQ for this computer, check it, and install it.
#
#   sh get-webdaq.sh                    the latest release
#   sh get-webdaq.sh v6.1.0             that version
#   sh get-webdaq.sh v6.1.0 --lan --port 8080      options of install.sh after the version
#
# Read it before running it; it is short. It downloads two files from the
# release page — the archive for this kind of computer and SHA256SUMS —
# compares the archive with its checksum, unpacks it in a temporary folder and
# runs the install.sh that is inside with sudo. Nothing is piped into a shell.
#
# The checksum says the archive is the file the release page lists. Who
# published the page is said by GitHub's build attestation, which can be
# checked before installing:   gh attestation verify <archive> --repo <owner>/<repository>
set -eu

repository=${WEBDAQ_REPOSITORY:-skowrons94/WebDAQ}
# For a mirror inside the laboratory: a folder that holds the same files.
base=${WEBDAQ_RELEASE_URL:-https://github.com/$repository/releases}

version=""
case "${1:-}" in
    -h|--help) sed -n '2,16p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    v[0-9]*|[0-9]*) version="$1"; shift ;;
esac

fail() { echo "  x $1" >&2; exit 1; }
command -v curl >/dev/null 2>&1 || fail "curl is needed to download the release."
command -v sha256sum >/dev/null 2>&1 || fail "sha256sum is needed to check the download."

case "$(uname -m)" in
    x86_64|amd64) machine=x86_64 ;;
    aarch64|arm64) machine=aarch64 ;;
    *) fail "No release is built for $(uname -m)." ;;
esac

if [ -z "$version" ]; then
    # The address /releases/latest leads to is .../releases/tag/<version>.
    version=$(curl -fsSIL -o /dev/null -w '%{url_effective}' "$base/latest" | sed 's|.*/tag/||')
    case "$version" in v[0-9]*|[0-9]*) ;; *) fail "The latest release could not be found at $base/latest. Name the version: sh get-webdaq.sh v6.1.0" ;; esac
fi

archive="webdaq-$version-linux-$machine.tar.gz"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT INT TERM
cd "$work"

echo "Downloading $archive"
curl -fL --progress-bar -o "$archive" "$base/download/$version/$archive" \
    || fail "$archive could not be downloaded from $base/download/$version/ (is there a release $version with a file for this computer?)"
curl -fsSL -o SHA256SUMS "$base/download/$version/SHA256SUMS" \
    || fail "SHA256SUMS of release $version could not be downloaded: nothing was installed."

grep -F "  $archive" SHA256SUMS > SHA256SUMS.this || grep -F " *$archive" SHA256SUMS > SHA256SUMS.this \
    || fail "SHA256SUMS of release $version does not list $archive: nothing was installed."
sha256sum -c SHA256SUMS.this >/dev/null 2>&1 \
    || fail "The checksum of $archive does not match SHA256SUMS: the download is damaged or is not the published file. Nothing was installed."
echo "  + Checksum verified ($(cut -c1-64 SHA256SUMS.this))"

tar -xzf "$archive"
[ -x "webdaq-$version/install.sh" ] || fail "The archive does not hold webdaq-$version/install.sh."
if [ "$(id -u)" = 0 ]; then
    "./webdaq-$version/install.sh" "$@"
else
    sudo "./webdaq-$version/install.sh" "$@"
fi
