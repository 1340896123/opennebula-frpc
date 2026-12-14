#!/bin/sh
set -eu
case "${1:-}" in
    frpc|frps) executable="$1";;
    *) echo 'Usage: install-frp.sh frpc|frps' >&2; exit 2;;
esac
version=0.72.1
case "$(uname -m)" in
    x86_64) arch=amd64; hash=2cd1ea94ad059d457d52a74a5346fa7807ed196187405e834f5547df20ee4394;;
    aarch64|arm64) arch=arm64; hash=3e871c34999cc25a20078fe3ccd3e58c6bdd339abe7a07320c5431cb08f0ce2d;;
    *) echo 'Supported: Linux amd64/arm64' >&2; exit 2;;
esac
base="frp_${version}_linux_${arch}"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
curl -fsSL "https://github.com/fatedier/frp/releases/download/v$version/$base.tar.gz" -o "$tmp/frp.tgz"
echo "$hash  $tmp/frp.tgz" | sha256sum -c -
tar -C "$tmp" -xzf "$tmp/frp.tgz" "$base/$executable"
dest="${PREFIX:-/usr/local}/bin"
mkdir -p "$dest"
install -m 0755 "$tmp/$base/$executable" "$dest/$executable"
"$dest/$executable" --version
