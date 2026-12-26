#!/bin/sh
# Exercise the installed CLI, plugin and optional shim outside the checkout.
set -eu
player=$(realpath build/play)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
cd "$tmp"
unset PYTHONPATH
test "$(command -v bp-assess)" = /usr/bin/bp-assess
bp-assess setup
bp-assess generate
test -s fixtures/flac/whole/BP-flac-AB.flac
test -s fixtures/dsf/whole/BP-dsf-AB.dsf
export ALSA_CONFIG_PATH="$tmp/session/alsa.conf"
/usr/bin/python3 - "$player" <<'PY'
import os
from pathlib import Path
import subprocess
import sys
import wave

env = dict(os.environ, CHECK_EXCLUSIVE="1",
           LD_PRELOAD="/usr/lib/bp-assess/build/libbp_exclusive.so")
for group in ("whole", "pair"):
    samples = bytearray()
    for path in sorted(Path("fixtures/wav", group).glob("*.wav")):
        with wave.open(str(path), "rb") as wav:
            samples.extend(wav.readframes(wav.getnframes()))
    subprocess.run([sys.argv[1], "S16_LE", "44100", "mmap"],
                   input=samples, env=env, check=True, timeout=20)
PY
bp-assess check wav session/captures/*.bpa
