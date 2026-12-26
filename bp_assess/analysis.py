"""Inspect the actual ALSA stream, without splicing across device restarts."""

from dataclasses import dataclass
import json

import numpy as np

from .fixtures import signed24

PCM = {"S16_LE": "<i2", "S32_LE": "<i4", "FLOAT_LE": "<f4", "FLOAT64_LE": "<f8"}
WIDTH = {name: np.dtype(dtype).itemsize for name, dtype in PCM.items()}
WIDTH.update(S24_LE=4, S24_3LE=3, DSD_U8=1, DSD_U16_LE=2, DSD_U16_BE=2, DSD_U32_LE=4, DSD_U32_BE=4)


@dataclass
class Capture:
    rate: int
    format: str
    raw: bytes
    dropped: int = 0
    xrun: int = 0

    @classmethod
    def load(cls, path):
        with path.open("rb") as f:
            header = json.loads(f.read(256))
            data = f.read()
        if header["version"] != 1 or header["channels"] != 2:
            raise ValueError(f"{path}: expected a v1 stereo capture")
        fmt = header["format"]
        if fmt not in WIDTH or not 8000 <= header["rate"] <= 3072000:
            raise ValueError(f"{path}: unsupported ALSA format or rate")
        if len(data) != header["frames"] * 2 * WIDTH[fmt]:
            raise ValueError(f"{path}: incomplete or oversized capture")
        return cls(header["rate"], fmt, data, header["dropped"], header["xrun"])

    def pcm(self):
        if self.format in ("S24_LE", "S24_3LE"):
            return signed24(self.raw, WIDTH[self.format])
        if self.format not in PCM:
            raise ValueError(f"expected PCM, got {self.format}")
        a = np.frombuffer(self.raw, PCM[self.format]).reshape(-1, 2)
        if a.dtype.kind == "i":
            return a / 2 ** (a.itemsize * 8 - 1)
        if not np.isfinite(a).all() or np.any(np.abs(a) > 16):
            raise ValueError("invalid floating-point audio")
        return a.astype(float, copy=False)

    def dsd(self):
        """Return interleaved chronological MSB-first bytes and DSD bit rate."""
        width = WIDTH[self.format]
        a = np.frombuffer(self.raw, np.uint8).reshape(-1, 2, width)
        if self.format.startswith("DSD_"):
            if self.format.endswith("_LE"):
                a = a[:, :, ::-1]
            bits = 8 * width
        elif self.format in ("S24_LE", "S24_3LE", "S32_LE"):
            # S32 DoP payload is left justified. S24_LE's top byte is padding.
            start = int(self.format == "S32_LE")
            marker = a[:, :, start + 2]
            if not len(a) or marker[0, 0] not in (5, 250):
                raise ValueError("expected native DSD or DoP, got PCM without a DoP marker")
            expected = np.where(np.arange(len(a)) % 2, marker[0, 0] ^ 255, marker[0, 0])
            bad = np.flatnonzero(np.any(marker != expected[:, None], axis=1))
            if len(bad):
                raise ValueError(f"DoP marker discontinuity at frame {bad[0]}")
            a = a[:, :, start : start + 2][:, :, ::-1]
            bits = 16
        else:
            raise ValueError(f"expected DSD or DoP, got {self.format}")
        return a.transpose(0, 2, 1).reshape(-1, 2), self.rate * bits

    def info(self):
        return dict(
            rate=self.rate,
            format=self.format,
            frames=len(self.raw) // (2 * WIDTH[self.format]),
            dropped=self.dropped,
            xrun=bool(self.xrun),
        )


def difference(expected, actual, dsd=False):
    """Time of first mismatch, including a missing or extra tail."""
    n = min(len(expected), len(actual))
    mismatch = np.any(expected[:n] != actual[:n], axis=1)
    if mismatch.any():
        at = int(mismatch.argmax())
        if dsd:
            xor = int(np.bitwise_or.reduce(expected[at] ^ actual[at]))
            return at * 8 + 8 - xor.bit_length()
        return at
    if len(expected) != len(actual):
        return n * (8 if dsd else 1)
    return None


def delay(x, y, search):
    """Positive lag means y is late. Refine the correlation peak by fitting
    the residual phase slope through DC, weighted by cross-spectral power.
    """
    win = np.hanning(len(x))
    x = (x - x.mean()) * win
    y = (y - y.mean()) * win
    norm = np.sqrt(np.sum(x * x) * np.sum(y * y))
    if norm < 1e-12:
        raise ValueError("no signal in timing window")
    n = 1 << (2 * len(x) - 1).bit_length()
    cross = np.fft.rfft(y, n) * np.conj(np.fft.rfft(x, n))
    corr = np.fft.irfft(cross, n)
    lags = np.arange(-search, search + 1)
    lag = int(lags[corr[lags].argmax()])
    omega = 2 * np.pi * np.fft.rfftfreq(n)
    phase = np.angle(cross * np.exp(1j * omega * lag))
    weight = np.abs(cross)
    delta = np.sum(weight * omega * phase) / np.sum(weight * omega**2)
    estimate = float(lag - delta)
    return (0.0 if abs(estimate) < 1e-12 else estimate), float(corr[lag] / norm)


def source_check(source, rate, reference, output_rate, dsd):
    # An unrelated or silent AB recording must not validate another copy
    # of itself. Check approximate content, allowing a common filter delay.
    if dsd:
        counts = np.array([i.bit_count() for i in range(256)])
        source = counts[source].reshape(-1, 8, 2).sum(axis=1) / 32 - 1
        rate //= 64
    results = []
    for t in (1, 2.5, 4):
        ii = np.arange(rate) + int(rate * t)
        sample = ii * output_rate / rate
        lo = sample.astype(int)
        weight = (sample - lo)[:, None]
        ref = (1 - weight) * reference[lo] + weight * reference[lo + 1]
        results.append([delay(source[ii, ch], ref[:, ch], rate // 20)[1] for ch in range(2)])
    return min(min(row) for row in results)


def converted_metrics(source, case, ref, pair, rate):
    similarity = source_check(source, case.rate, ref, rate, case.name == "dsf")
    join = round(case.split * rate / case.rate)
    span = min(rate // 2, 65536)
    guard = rate // 100
    windows = (slice(join - guard - span, join - guard), slice(join + guard, join + guard + span))
    channels = []
    for ch in range(2):
        (before, cb), (after, ca) = (delay(ref[w, ch], pair[w, ch], span // 10) for w in windows)
        channels.append(
            dict(before=before, after=after, shift=after - before, correlation=min(cb, ca))
        )
    # Also compare every frame, including the join itself. A local dropout
    # that recovers its timing is invisible to the phase estimates alone.
    n = min(len(ref), len(pair))
    residual = np.abs(ref[:n] - pair[:n])
    peak = int(residual.argmax() // 2)
    return dict(
        source_correlation=similarity,
        join_frame=join,
        delay_frames=channels,
        peak_error=float(residual.max()),
        peak_frame=peak,
        rms_error=float(np.sqrt(np.mean(residual**2))),
        join_peak=float(residual[join - guard : join + guard].max()),
    )


def assess(case, source, whole, pair, converted=None):
    errors = []
    dsd = case.name == "dsf"
    report = dict(
        case=case.name,
        source_rate=case.rate,
        source_bits=case.bits,
        whole=whole.info(),
        pair=pair.info(),
        errors=errors,
        expected_rate=converted or case.rate,
        bit_perfect=None if converted else False,
        gapless=False,
    )
    for name, cap in (("whole", whole), ("pair", pair)):
        if cap.xrun or cap.dropped:
            errors.append(f"{name}: underrun or unplayed frames")
    if (whole.rate, whole.format) != (pair.rate, pair.format):
        errors.append("ALSA settings changed between runs")
    try:
        if dsd and not converted:
            ref, r1 = whole.dsd()
            seq, r2 = pair.dsd()
            report["dsd_bit_rates"] = [r1, r2]
        else:
            ref, seq = whole.pcm(), pair.pcm()
            r1, r2 = whole.rate, pair.rate
        expected = converted or case.rate
        if (r1, r2) != (expected, expected):
            errors.append(f"expected {expected} Hz, got {r1} and {r2} Hz")
        if converted:
            if r1 != expected or r2 != expected:
                return report
            nominal = round(case.frames * converted / case.rate)
            report["whole_extra_frames"] = len(ref) - nominal
            report["pair_minus_whole_frames"] = len(seq) - len(ref)
            if len(ref) != len(seq):
                errors.append(f"frame count changed from {len(ref)} to {len(seq)}")
            # Converters can pad or shorten both passes on drain. Limit
            # this allowance to half the outer guard, never between runs.
            if any(abs(len(y) - nominal) > converted // 20 for y in (ref, seq)):
                errors.append("converted duration outside expected range")
                return report
            metrics = converted_metrics(source, case, ref, seq, converted)
            report.update(metrics)
            if metrics["source_correlation"] < 0.75:
                errors.append("continuous reference does not resemble the source")
            for i, channel in enumerate(metrics["delay_frames"]):
                if (
                    max(abs(channel[k]) for k in ("before", "after", "shift")) > 0.02
                    or channel["correlation"] < 0.999
                ):
                    errors.append(f"channel {i + 1}: timing or waveform changed")
            if metrics["peak_error"] > 0.00025 or metrics["rms_error"] > 0.00005:
                errors.append(
                    f"waveform changed (largest difference at frame {metrics['peak_frame']})"
                )
            report["gapless"] = not errors
        else:
            report["first_difference"] = diffs = {
                "whole_vs_source": difference(source, ref, dsd),
                "pair_vs_source": difference(source, seq, dsd),
                "pair_vs_whole": difference(ref, seq, dsd),
            }
            report["bit_perfect"] = (
                not errors and diffs["whole_vs_source"] is None and diffs["pair_vs_source"] is None
            )
            report["gapless"] = (
                not errors
                and len(ref) == len(source)
                and diffs["pair_vs_whole"] is None
                and bool(np.any(ref != ref[0]))
            )
            for k, at in diffs.items():
                if at is not None:
                    errors.append(f"{k}: first difference at {'bit' if dsd else 'frame'} {at}")
    except ValueError as exc:
        errors.append(str(exc))
    return report
