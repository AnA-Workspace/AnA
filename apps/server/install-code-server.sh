#!/bin/sh
# Image build only. An optional prefix permits isolated artifact smoke checks.
set -eu

version=4.100.0
arch=$(dpkg --print-architecture)
# SHA-256 pins of the official v4.100.0 GitHub release assets fetched over HTTPS.
# The release has no publisher checksum asset or API digest; see the evidence in
# docs/workspace-development.md before changing either version or checksum.
case "$arch" in
    amd64) sha256=08ed2779d7b4abe87c74f732c5e9e15f05650e3ddcaff4ac2868afd55b767908 ;;
    arm64) sha256=cb91eaf6f830afdbcb004c4434dda10e0a7b564372000afe5b043cf15b82dd4d ;;
    *) echo "Unsupported code-server architecture: $arch (expected amd64 or arm64)" >&2; exit 1 ;;
esac

prefix=${1:-/usr/local}
staging=$(mktemp -d)
trap 'rm -rf "$staging"' EXIT
archive="code-server-$version-linux-$arch.tar.gz"
curl -fsSL --proto '=https' --tlsv1.2 --retry 3 --connect-timeout 15 --max-time 300 \
    "https://github.com/coder/code-server/releases/download/v$version/$archive" \
    -o "$staging/$archive"
echo "$sha256  $staging/$archive" | sha256sum -c -
tar -xzf "$staging/$archive" -C "$staging" --no-same-owner
# Scope browser state before publishing the verified standalone installation.
python3 "$(dirname "$0")/patch-code-server-storage.py" "$staging/code-server-$version-linux-$arch"
# Ship the first-party integration as a built-in workspace extension.
cp -R "$(dirname "$0")/editor-context-extension" \
    "$staging/code-server-$version-linux-$arch/lib/vscode/extensions/ana-editor-context"
mkdir -p "$prefix/lib" "$prefix/bin"
mv "$staging/code-server-$version-linux-$arch" "$prefix/lib/code-server-$version"
ln -s "$prefix/lib/code-server-$version/bin/code-server" "$prefix/bin/code-server"
# Avoid writing HOME-level config during the image build.
printf '{}\n' > "$staging/config.yaml"
"$prefix/bin/code-server" --config "$staging/config.yaml" --version
