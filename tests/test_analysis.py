import json
from pathlib import Path
import subprocess
import tempfile
import unittest
import wave
import zipfile

import numpy as np

from bp_assess.analysis import Capture, assess, delay, difference
from bp_assess.fixtures import CASES, generate, read_source, signed24


class AudioTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name)
        generate(cls.root, cls.root / "pack.zip")
        cls.wav = CASES["wav"]
        cls.source = read_source(cls.root, cls.wav)
        cls.rate = 48000
        t = np.arange(6 * cls.rate) * cls.wav.rate / cls.rate
        cls.resampled = np.column_stack(
            [np.interp(t, np.arange(len(channel)), channel) for channel in cls.source.T]
        )

    def test_pack(self):
        with zipfile.ZipFile(self.root / "pack.zip") as z:
            self.assertIsNone(z.testzip())
            self.assertEqual(len(z.namelist()), 11)
        for case in CASES.values():
            for name in case.files:
                self.assertTrue((self.root / name).is_file())

    def test_wav_and_flac_cuts(self):
        for name in ("wav", "flac"):
            case = CASES[name]
            parts = []
            for rel in case.files[1:]:
                if name == "wav":
                    with wave.open(str(self.root / rel), "rb") as f:
                        self.assertEqual((f.getframerate(), f.getsampwidth()), (case.rate, 2))
                        raw = f.readframes(f.getnframes())
                        parts.append(np.frombuffer(raw, "<i2").reshape(-1, 2) / 32768)
                else:
                    raw = subprocess.check_output(
                        [
                            "flac",
                            "-sdc",
                            "--force-raw-format",
                            "--endian=little",
                            "--sign=signed",
                            str(self.root / rel),
                        ]
                    )
                    parts.append(signed24(raw, 3))
            self.assertEqual(len(parts[0]), case.split)
            np.testing.assert_array_equal(np.concatenate(parts), read_source(self.root, case))

    def test_dsf_cuts_and_transport_order(self):
        case = CASES["dsf"]
        source = read_source(self.root, case)
        parts = []
        for rel in case.files[1:]:
            blob = (self.root / rel).read_bytes()
            bits = int.from_bytes(blob[64:72], "little")
            data = np.frombuffer(blob, np.uint8, offset=92).reshape(-1, 2, 4096)
            octets = data.transpose(0, 2, 1).reshape(-1, 2)[: bits // 8]
            parts.append(np.packbits(np.unpackbits(octets, axis=0, bitorder="little"), axis=0))
        self.assertEqual(len(parts[0]) * 8, case.split)
        np.testing.assert_array_equal(source, np.concatenate(parts))
        for width, fmt in [
            (1, "DSD_U8"),
            (2, "DSD_U16_BE"),
            (2, "DSD_U16_LE"),
            (4, "DSD_U32_BE"),
            (4, "DSD_U32_LE"),
        ]:
            payload = source.reshape(-1, width, 2).transpose(0, 2, 1)
            if fmt.endswith("_LE"):
                payload = payload[:, :, ::-1]
            cap = Capture(case.rate // (8 * width), fmt, payload.tobytes())
            result = assess(case, source, cap, cap)
            self.assertTrue(result["bit_perfect"], result)
            self.assertTrue(result["gapless"], result)
            json.dumps(result)
        corrupt = source.copy()
        corrupt[case.split // 8, 1] ^= 0x20
        self.assertEqual(difference(source, corrupt, True), case.split + 2)

    def test_dop_markers_and_payload(self):
        data = bytes([0x23, 0x01, 5, 0x67, 0x45, 5, 0xAB, 0x89, 250, 0xEF, 0xCD, 250])
        for fmt in ("S24_3LE", "S24_LE", "S32_LE"):
            samples = [data[i : i + 3] for i in range(0, len(data), 3)]
            raw = b"".join(
                (s + b"\0" if fmt == "S24_LE" else b"\0" + s if fmt == "S32_LE" else s)
                for s in samples
            )
            payload, hz = Capture(176400, fmt, raw).dsd()
            self.assertEqual(hz, 2822400)
            self.assertEqual(payload.tobytes(), bytes.fromhex("0145236789cdabef"))
        with self.assertRaisesRegex(ValueError, "marker discontinuity"):
            Capture(176400, "S24_3LE", data[:-1] + b"\x05").dsd()

    def test_pcm_widening_and_a_changed_lsb(self):
        for name in ("wav", "flac"):
            case = CASES[name]
            x = read_source(self.root, case)
            raw = (x * 2**31).astype("<i4")
            ref = Capture(case.rate, "S32_LE", raw.tobytes())
            self.assertTrue(assess(case, x, ref, ref)["bit_perfect"])
            raw[case.split, 1] ^= 1
            pair = Capture(case.rate, "S32_LE", raw.tobytes())
            result = assess(case, x, ref, pair)
            self.assertFalse(result["gapless"])
            self.assertFalse(result["bit_perfect"])
            self.assertEqual(result["first_difference"]["pair_vs_whole"], case.split)
            same = assess(case, x, pair, pair)
            self.assertTrue(same["gapless"])
            self.assertFalse(same["bit_perfect"])

    def test_rate_length_and_clock_failures(self):
        data = self.source.astype("<f4").tobytes()
        ref = Capture(44100, "FLOAT_LE", data)
        for pair in (
            Capture(48000, "FLOAT_LE", data),
            Capture(44100, "FLOAT_LE", data[:-8]),
            Capture(44100, "FLOAT_LE", data, xrun=1),
            Capture(44100, "FLOAT_LE", data, dropped=17),
        ):
            result = assess(self.wav, self.source, ref, pair)
            self.assertFalse(result["bit_perfect"])
            self.assertFalse(result["gapless"])

    def compare(self, pair, ref=None, rate=48000):
        def cap(x):
            return Capture(48000, "FLOAT64_LE", x.astype("<f8").tobytes())

        return assess(
            self.wav, self.source, cap(self.resampled if ref is None else ref), cap(pair), rate
        )

    def test_converted_dither_and_common_padding(self):
        y = np.pad(self.resampled, ((0, 131), (0, 0)))
        dither = np.random.default_rng(8).uniform(-1 / 32768, 1 / 32768, y.shape)
        result = self.compare(y + dither, y)
        self.assertTrue(result["gapless"], result)
        self.assertIsNone(result["bit_perfect"])
        self.assertEqual(result["whole_extra_frames"], 131)
        self.assertFalse(self.compare(y[:-1], y)["gapless"])
        trimmed = self.resampled[:-120]
        self.assertTrue(self.compare(trimmed, trimmed)["gapless"])
        too_short = self.resampled[:-4000]
        self.assertFalse(self.compare(too_short, too_short)["gapless"])
        self.assertFalse(self.compare(y, y, 96000)["gapless"])

    def test_identical_silence_wrong_audio_and_invalid_float(self):
        for wrong in (
            np.zeros_like(self.resampled),
            self.resampled[:, ::-1],
            np.full_like(self.resampled, np.nan),
        ):
            result = self.compare(wrong, wrong)
            self.assertFalse(result["gapless"])
            self.assertTrue(result["errors"])

    def test_shift_in_one_channel_after_join(self):
        join = round(self.wav.split * self.rate / self.wav.rate)
        for shift in (-1, 1, 0.15):
            y = self.resampled.copy()
            x = y[join:, 1]
            freq = np.fft.rfftfreq(len(x))
            x[:] = np.fft.irfft(np.fft.rfft(x) * np.exp(-2j * np.pi * freq * shift), len(x))
            result = self.compare(y)
            self.assertFalse(result["gapless"])
            self.assertAlmostEqual(result["delay_frames"][1]["shift"], shift, delta=0.005)
            self.assertAlmostEqual(result["delay_frames"][0]["shift"], 0, delta=0.005)

    def test_short_glitch_and_insertion(self):
        y = self.resampled.copy()
        join = round(self.wav.split * self.rate / self.wav.rate)
        y[join] = 0
        result = self.compare(y)
        self.assertFalse(result["gapless"])
        self.assertGreater(result["join_peak"], 0.001)
        self.assertEqual(result["peak_frame"], join)
        result = self.compare(np.insert(self.resampled, join, 0, axis=0))
        self.assertFalse(result["gapless"])
        self.assertEqual(result["pair_minus_whole_frames"], 1)

    def test_fractional_estimator(self):
        x = np.random.default_rng(321).normal(size=4096)
        for d in (-4.3, -0.1, 0.05, 1, 5.25):
            response = np.exp(-2j * np.pi * d * np.fft.rfftfreq(len(x)))
            shifted = np.fft.irfft(np.fft.rfft(x) * response)
            self.assertAlmostEqual(delay(x, shifted, 100)[0], d, delta=0.002)
