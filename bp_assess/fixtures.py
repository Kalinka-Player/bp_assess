"""Stereo probes. Cut one signal at a deliberately non-round time."""

from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import struct
import subprocess
import wave
import zipfile

import numpy as np


@dataclass(frozen=True)
class Case:
    name: str
    rate: int
    bits: int
    offset: int

    @property
    def split(self):
        return 3 * self.rate + self.offset

    @property
    def frames(self):
        return 6 * self.rate

    @property
    def files(self):
        base = Path(self.name)
        return (
            base / "whole" / f"BP-{self.name}-AB.{self.name}",
            base / "pair" / f"01-BP-{self.name}-A.{self.name}",
            base / "pair" / f"02-BP-{self.name}-B.{self.name}",
        )


CASES = {
    c.name: c
    for c in (
        Case("wav", 44100, 16, 37),
        Case("flac", 48000, 24, 47),
        Case("dsf", 2822400, 1, 96),
    )
}


def probe(rate):
    # Different sweeps and band-limited noise give each channel and each
    # short interval a distinct signature. Leave the join fully active.
    t = np.arange(6 * rate) / rate
    rng = np.random.default_rng(73195)
    y = (
        np.column_stack(
            [
                np.sin(2 * np.pi * (470 * t + 380 * t**2)),
                np.sin(2 * np.pi * (5100 * t - 360 * t**2)),
            ]
        )
        * 0.13
    )
    for channel in range(2):
        noise = rng.uniform(-1, 1, len(t))
        y[:, channel] += 0.13 * np.convolve(noise, [0.25, 0.5, 0.25], "same")
    y[: rate // 10] = 0
    y[-rate // 10 :] = 0
    return y


def dsd_bytes():
    # Integrate pulse density in chunks to bound peak RAM on small boards.
    # The difference of adjacent rounded integrals is a single bit.
    y = probe(44100)
    out = np.empty((len(y) * 8, 2), dtype=np.uint8)
    phase = np.zeros(2)
    for start in range(0, len(y), 4096):
        frames = y[start : start + 4096]
        density = np.repeat((frames + 1) * 0.5, 64, axis=0)
        total = np.cumsum(density, axis=0) + phase
        bits = np.diff(np.floor(total), axis=0, prepend=[[0, 0]])
        phase = total[-1] % 1
        out[start * 8 : (start + len(frames)) * 8] = np.packbits(
            bits.astype(np.uint8), axis=0, bitorder="big"
        )
    return out


def encode_dsf(path, case, data):
    # Canonical bytes are in time order, first sample in bit 7. DSF with
    # bits-per-sample=1 stores bit 0 first and 4096-byte planes per channel.
    padded = np.pad(data, ((0, -len(data) % 4096), (0, 0)))
    payload = REVERSE[padded].reshape(-1, 4096, 2).transpose(0, 2, 1).tobytes()
    header = struct.pack("<4sQQQ", b"DSD ", 28, 92 + len(payload), 0)
    header += struct.pack(
        "<4sQ6IQII", b"fmt ", 52, 1, 0, 2, 2, case.rate, 1, len(data) * 8, 4096, 0
    )
    header += struct.pack("<4sQ", b"data", 12 + len(payload))
    path.write_bytes(header + payload)


REVERSE = np.array([int(f"{x:08b}"[::-1], 2) for x in range(256)], dtype=np.uint8)


def encode(path, case, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    if case.name == "dsf":
        encode_dsf(path, case, data)
    elif case.name == "wav":
        with wave.open(str(path), "wb") as f:
            f.setparams((2, 2, case.rate, 0, "NONE", "uncompressed"))
            f.writeframes(data.astype("<i2").tobytes())
    else:
        raw = data.astype("<i4").view(np.uint8).reshape(-1, 4)[:, :3].tobytes()
        subprocess.run(
            [
                "flac",
                "-s",
                "--verify",
                "--no-padding",
                "--force-raw-format",
                "--endian=little",
                "--sign=signed",
                "--channels=2",
                "--bps=24",
                f"--sample-rate={case.rate}",
                "-f",
                "-o",
                str(path),
                "-",
            ],
            input=raw,
            check=True,
        )


def generate(root, archive=None):
    manifest = {}
    for case in CASES.values():
        if case.name == "dsf":
            data, cut = dsd_bytes(), case.split // 8
        else:
            data = np.rint(probe(case.rate) * 2 ** (case.bits - 1)).astype(np.int32)
            cut = case.split
        for rel, frames in zip(case.files, (data, data[:cut], data[cut:])):
            encode(root / rel, case, frames)
            manifest[str(rel)] = sha256((root / rel).read_bytes()).hexdigest()
    (root / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    (root / "PLAYBACK.txt").write_text(
        "Use the bp_assess virtual output. Test signals only.\n"
        "For each format play the file in whole/ alone and let playback stop.\n"
        "Then queue both files in pair/ (01 and 02) in order and play once.\n"
        "Disable shuffle, repeat, automatic continuation, fades and gain changes.\n"
        "Keep the same output settings for both runs.\n"
    )
    if archive:
        archive.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as z:
            for rel in [*manifest, "manifest.json", "PLAYBACK.txt"]:
                z.write(root / rel, "fixtures/" + rel)


def read_source(root, case):
    """Verify on-disk inputs and read the unsplit payload independently."""
    manifest = json.loads((root / "manifest.json").read_text())
    for rel in case.files:
        if sha256((root / rel).read_bytes()).hexdigest() != manifest.get(str(rel)):
            raise ValueError(f"fixture checksum mismatch: {rel}")
    path = root / case.files[0]
    if case.name == "dsf":
        planes = np.frombuffer(path.read_bytes(), np.uint8, offset=92).reshape(-1, 2, 4096)
        return REVERSE[planes.transpose(0, 2, 1).reshape(-1, 2)[: case.frames // 8]]
    if case.name == "wav":
        with wave.open(str(path), "rb") as f:
            raw = f.readframes(f.getnframes())
        return np.frombuffer(raw, "<i2").reshape(-1, 2).astype(float) / 32768
    raw = subprocess.run(
        ["flac", "-sdc", "--force-raw-format", "--endian=little", "--sign=signed", str(path)],
        stdout=subprocess.PIPE,
        check=True,
    ).stdout
    return signed24(raw, 3)


def signed24(raw, width):
    b = np.frombuffer(raw, np.uint8).reshape(-1, width).astype(np.int32)
    n = b[:, 0] | (b[:, 1] << 8) | (b[:, 2] << 16)
    return ((n ^ 0x800000) - 0x800000).reshape(-1, 2) / 8388608
