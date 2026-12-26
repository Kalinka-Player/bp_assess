import contextlib
import io
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from bp_assess.analysis import Capture
from bp_assess.device import BUILD, Interrupted, record, setup


class DeviceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.configure()

    def configure(self, *args):
        with contextlib.redirect_stdout(io.StringIO()):
            setup(self.root, *args)

    def write(self, payload, mode="rw", fmt="S16_LE", hz=44100, exclusive=False):
        env = dict(os.environ, ALSA_CONFIG_PATH=str(self.root / "alsa.conf"))
        if exclusive:
            env.update(LD_PRELOAD=str(BUILD / "libbp_exclusive.so"), CHECK_EXCLUSIVE="1")
        subprocess.run(
            [BUILD / "play", fmt, str(hz), mode], input=payload, timeout=5, check=True, env=env
        )

    def send(self, *args, **kwargs):
        return Capture.load(record(self.root, lambda: self.write(*args, **kwargs)))

    def test_rw_and_mmap_cross_ring_and_stop_off_period(self):
        raw = os.urandom(4 * 13537)
        for mode in ("rw", "mmap"):
            cap = self.send(raw, mode, exclusive=True)
            self.assertEqual(cap.raw, raw)
            self.assertEqual((cap.rate, cap.format, cap.xrun, cap.dropped), (44100, "S16_LE", 0, 0))

    def test_native_dsd_and_packed_formats(self):
        for fmt, stride, rate in (
            ("DSD_U8", 2, 352800),
            ("DSD_U32_BE", 8, 88200),
            ("S24_3LE", 6, 48000),
        ):
            self.configure(None, fmt)
            raw = os.urandom(3521 * stride)
            cap = self.send(raw, "mmap", fmt, rate)
            self.assertEqual((cap.raw, cap.format, cap.rate), (raw, fmt, rate))

    def test_alsa_converter(self):
        self.configure(48000, "S32_LE")
        cap = self.send(os.urandom(4 * 13230), "mmap")
        self.assertEqual((cap.rate, cap.format), (48000, "S32_LE"))
        self.assertAlmostEqual(cap.info()["frames"], 14400, delta=1500)
        self.assertEqual(cap.xrun, 0)

    def test_discard_and_underrun(self):
        dropped = self.send(os.urandom(4 * 1024), "drop")
        self.assertEqual(dropped.dropped, 1024)
        self.assertFalse(dropped.raw)
        starved = self.send(os.urandom(4 * 4096), "xrun")
        self.assertTrue(starved.xrun)

    def test_reopen_and_stale_capture(self):
        def reopen():
            for _ in range(2):
                self.write(os.urandom(4 * 500))

        with self.assertRaises(Interrupted):
            record(self.root, reopen)
        (self.root / "captures" / "aborted.part").touch()
        with self.assertRaisesRegex(RuntimeError, "unfinished"):
            record(self.root, lambda: self.fail("should refuse to play"))

    def test_broken_capture(self):
        path = record(self.root, lambda: self.write(os.urandom(4 * 500)))
        path.write_bytes(path.read_bytes()[:-1])
        with self.assertRaisesRegex(ValueError, "incomplete"):
            Capture.load(path)
