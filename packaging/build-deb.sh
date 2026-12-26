#!/bin/sh
# Build in Debian 13 so the shared objects use the target distribution's ABI.
set -eu
. /etc/os-release
if [ "$ID" != debian ] || [ "$VERSION_ID" != 13 ]; then
    echo "Use a Debian 13 (trixie) build environment" >&2
    exit 1
fi

version=${1:?Missing package version}
dpkg --validate-version "$version"
arch=$(dpkg --print-architecture)
case "$arch" in
    amd64|arm64) ;;
    *) echo "Unsupported architecture $arch" >&2; exit 1 ;;
esac

stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
root="$stage/bp-assess"
app="$root/usr/lib/bp-assess"
install -d "$root/DEBIAN" "$root/usr/bin" "$app/build" "$app/bp_assess"
install -m 644 bp_assess/*.py "$app/bp_assess/"
install -m 644 build/libasound_module_pcm_bpassess.so build/libbp_exclusive.so "$app/build/"
strip --strip-unneeded "$app"/build/*.so

# Resolve imports relative to the real script. Use the distro interpreter
# even when the caller has activated a venv without the Debian dependencies.
sed '1c#!/usr/bin/python3 -B' bp-assess > "$app/bp-assess"
chmod 755 "$app/bp-assess"
ln -s ../lib/bp-assess/bp-assess "$root/usr/bin/bp-assess"
install -Dm644 README.md "$root/usr/share/doc/bp-assess/README.md"

cat > "$root/DEBIAN/control" <<CONTROL
Package: bp-assess
Version: $version
Architecture: $arch
Section: sound
Priority: optional
Maintainer: Kalinka Player <madenvel@users.noreply.github.com>
Homepage: https://github.com/Kalinka-Player/bp_assess
Depends: libc6 (>= 2.34), libasound2t64, libasound2-data, python3 (>= 3.10), python3-numpy, flac
Installed-Size: $(du -sk "$root/usr" | cut -f1)
Description: Check bit-perfect and gapless playback at a virtual ALSA output
 Generate stereo WAV, FLAC and DSD probes, collect playback from a clocked
 ALSA sink and compare consecutive tracks with a continuous reference.
 Includes manual playback, Kalinka queue control and converted PCM analysis.
CONTROL
mkdir -p dist
dpkg-deb --root-owner-group --build "$root" "dist/bp-assess-debian13-$arch.deb"
