import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
import zipfile
import wave

from bp_assess.__main__ import main
from bp_assess.fixtures import CASES, read_source


class CliTests(unittest.TestCase):
    def test_shipped_pack_offline_check_and_exit_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with zipfile.ZipFile("downloads/bp-assess-fixtures.zip") as z:
                z.extractall(root)
            fixtures = root / "fixtures"
            for case in CASES.values():
                source = read_source(fixtures, case)
                self.assertEqual(len(source), case.frames // (8 if case.name == "dsf" else 1))
            case = CASES["wav"]
            with wave.open(str(fixtures / case.files[0]), "rb") as f:
                payload = f.readframes(f.getnframes())
            whole = root / "whole.bpa"
            pair = root / "pair.bpa"
            header = (
                json.dumps(
                    dict(
                        version=1,
                        rate=44100,
                        channels=2,
                        frames=case.frames,
                        format="S16_LE",
                        xrun=0,
                        dropped=0,
                    )
                )
                .encode()
                .ljust(256)
            )
            whole.write_bytes(header + payload)
            args = ["check", "wav", str(whole), str(pair), "--json", "--fixtures", str(fixtures)]
            for code, data in [(0, payload), (1, payload[:-1] + b"\x01")]:
                pair.write_bytes(header + data)
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    self.assertEqual(main(args), code)
                self.assertEqual(json.loads(buf.getvalue())[0]["bit_perfect"], code == 0)
            (fixtures / case.files[1]).write_bytes(b"damaged")
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(main(args), 2)
