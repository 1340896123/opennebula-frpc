#!/bin/sh
# Rebuild from the pinned upstream tree. Run as an ordinary build user.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
target="${1:-$here/build-7.4.1}"
git clone --single-branch --depth 1 -b release-7.4.1 https://github.com/OpenNebula/one.git "$target"
cd "$target"
test "$(git rev-parse HEAD)" = 108d8922c2073b0950281bc3f8ed86782e527fff
git apply --check "$here/7.4.1.patch"
git apply "$here/7.4.1.patch"
cd src/fireedge
npm ci --ignore-scripts --legacy-peer-deps --no-audit --no-fund
NODE_OPTIONS=--openssl-legacy-provider NODE_ENV=production npm run build:rm
python3 "$here/assemble.py" ../.. "$here/rebuilt"
