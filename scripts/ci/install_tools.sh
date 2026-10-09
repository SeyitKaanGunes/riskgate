#!/bin/sh
# Install pinned, checksum-verified CI tools on Linux (amd64 or arm64).
#
#   sh scripts/ci/install_tools.sh cosign crane syft duo
#
# Tools go to $RISKGATE_TOOLS_DIR (default /usr/local/bin). Downloads use curl, wget or python3, whichever
# the image has. To upgrade a tool, change its version and both checksums together (they come from the
# release's checksum file or, for the Duo CLI, the package registry's file_sha256).
set -eu

# cosign stays on v2: v3 stores signatures as OCI 1.1 referrers, which the GitLab container registry does
# not fully support. Sign and verify with the same major version.
COSIGN_VERSION=v2.6.5
COSIGN_SHA256_AMD64=c3b4f5410e608af03a5eb0aaac84a4313d8da131248e08ff1759ac70c79d1644
COSIGN_SHA256_ARM64=426193b4c5da4d4d643e822f48fe0cc8a476ca1782a272704831f5a0cef716d7

CRANE_VERSION=v0.22.1
CRANE_SHA256_AMD64=0ab7a1d6932a213aed964ce97666c3077fe691c8606413674a8b3e0b9ec4cda0
CRANE_SHA256_ARM64=898c0cff975f898a33e8c4580bdafb0e7c02c7faa33374e946762f97c4ab7110

SYFT_VERSION=1.52.0
SYFT_SHA256_AMD64=caeedb81fb0491615f1ebd1761e4145d41ee86dd2cc7bf80669f9f5ad9d6133d
SYFT_SHA256_ARM64=c46d5e4c28e12aa4c5becfaa343ef1c7f89045b6b895f2c21d471c62db09c706

DUO_VERSION=9.27.0
DUO_SHA256_AMD64=6d0751fb504eff630bc1a774713f906ed48c070bd29bc749ebd97b54529259df
DUO_SHA256_ARM64=e7a5c3a2938dbb15866ffc1265fe6a9107e2481b6051a5e525f75dcea5ff687e

TOOLS_DIR=${RISKGATE_TOOLS_DIR:-/usr/local/bin}

fail() {
  printf 'install_tools: %s\n' "$*" >&2
  exit 1
}

detect_arch() {
  case "$(uname -m)" in
    x86_64 | amd64) echo amd64 ;;
    aarch64 | arm64) echo arm64 ;;
    *) fail "unsupported CPU architecture: $(uname -m)" ;;
  esac
}

# pick AMD64_VALUE ARM64_VALUE
pick() {
  if [ "$ARCH" = amd64 ]; then echo "$1"; else echo "$2"; fi
}

# fetch URL DEST
fetch() {
  if command -v curl > /dev/null 2>&1; then
    curl --fail --silent --show-error --location --retry 3 --output "$2" "$1"
  elif command -v wget > /dev/null 2>&1; then
    wget -q -O "$2" "$1"
  elif command -v python3 > /dev/null 2>&1; then
    python3 -c 'import sys, urllib.request; urllib.request.urlretrieve(sys.argv[1], sys.argv[2])' "$1" "$2"
  else
    fail "need curl, wget or python3 to download $1"
  fi
}

# verify FILE SHA256
verify() {
  actual=$(sha256sum "$1" | cut -d ' ' -f 1)
  [ "$actual" = "$2" ] || fail "checksum mismatch for $1: expected $2, got $actual"
}

# install_binary NAME URL SHA256 [ARCHIVE_MEMBER]: download and verify, then install the file itself or,
# for a .tar.gz, the named member.
install_binary() {
  work=$(mktemp -d)
  fetch "$2" "$work/download"
  verify "$work/download" "$3"
  binary="$work/download"
  if [ -n "${4:-}" ]; then
    tar -xzf "$work/download" -C "$work" "$4"
    binary="$work/$4"
  fi
  mkdir -p "$TOOLS_DIR"
  cp "$binary" "$TOOLS_DIR/$1"
  chmod 0755 "$TOOLS_DIR/$1"
  rm -rf "$work"
  printf 'install_tools: installed %s -> %s/%s\n' "$1" "$TOOLS_DIR" "$1" >&2
}

install_cosign() {
  install_binary cosign \
    "https://github.com/sigstore/cosign/releases/download/$COSIGN_VERSION/cosign-linux-$ARCH" \
    "$(pick "$COSIGN_SHA256_AMD64" "$COSIGN_SHA256_ARM64")"
}

install_crane() {
  install_binary crane \
    "https://github.com/google/go-containerregistry/releases/download/$CRANE_VERSION/go-containerregistry_Linux_$(pick x86_64 arm64).tar.gz" \
    "$(pick "$CRANE_SHA256_AMD64" "$CRANE_SHA256_ARM64")" crane
}

install_syft() {
  install_binary syft \
    "https://github.com/anchore/syft/releases/download/v$SYFT_VERSION/syft_${SYFT_VERSION}_linux_$ARCH.tar.gz" \
    "$(pick "$SYFT_SHA256_AMD64" "$SYFT_SHA256_ARM64")" syft
}

install_duo() {
  install_binary duo \
    "https://gitlab.com/api/v4/projects/46519181/packages/generic/duo-cli/$DUO_VERSION/duo-linux-$(pick x64 arm64)" \
    "$(pick "$DUO_SHA256_AMD64" "$DUO_SHA256_ARM64")"
}

[ "$#" -gt 0 ] || fail "usage: install_tools.sh cosign|crane|syft|duo ..."
[ "$(uname -s)" = Linux ] || fail "Linux only (found $(uname -s))"
ARCH=$(detect_arch)
for tool in "$@"; do
  case "$tool" in
    cosign) install_cosign ;;
    crane) install_crane ;;
    syft) install_syft ;;
    duo) install_duo ;;
    *) fail "unknown tool: $tool (known: cosign crane syft duo)" ;;
  esac
done
