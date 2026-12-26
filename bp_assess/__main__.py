import argparse
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys

from .analysis import Capture, WIDTH, assess
from .device import BUILD, Interrupted, record, setup
from .fixtures import CASES, generate, read_source
from .kalinka import Queue, local_id


def rate(value):
    hz = int(value)
    if not 8000 <= hz <= 768000:
        raise argparse.ArgumentTypeError("output PCM rate must be 8000 to 768000 Hz")
    return hz


def parser():
    cli = argparse.ArgumentParser(
        prog="bp-assess", description="Test playback at a virtual ALSA output"
    )
    sub = cli.add_subparsers(dest="command", required=True)
    gen = sub.add_parser("generate", help="write all nine test files")
    gen.add_argument("--zip", type=Path, help="also make a portable fixture pack")
    device = sub.add_parser(
        "setup", help="write an isolated ALSA config and print environment settings"
    )
    device.add_argument(
        "--resample", type=rate, metavar="HZ", help="put an ALSA plug converter ahead of the sink"
    )
    device.add_argument("--format", choices=sorted(WIDTH), help="limit sink to one format")
    run = sub.add_parser("run", help="play and assess via Kalinka, a command or manual control")
    mode = run.add_mutually_exclusive_group()
    mode.add_argument(
        "--kalinka",
        metavar="URL",
        default="http://127.0.0.1:8000",
        help="Core base URL (default http://127.0.0.1:8000)",
    )
    mode.add_argument("--manual", action="store_true", help="prompt for each playback")
    mode.add_argument(
        "--player", metavar="COMMAND", help="invoke COMMAND with one or two filenames appended"
    )
    run.add_argument(
        "--exclusive", action="store_true", help="preload the DSD test shim for --player"
    )
    run.add_argument("--timeout", type=int, default=45, help="seconds per automatic playback")
    run.add_argument("--ids", nargs=3, metavar=("AB", "A", "B"), help="explicit Kalinka track IDs")
    check = sub.add_parser("check", help="analyse saved .bpa recordings")
    for p in (gen, run, check):
        p.add_argument("--fixtures", type=Path, default=Path("fixtures"))
    for p in (device, run):
        p.add_argument("--session", type=Path, default=Path("session"))
    for p in (run, check):
        p.add_argument("case", choices=list(CASES) + (["all"] if p == run else []))
        p.add_argument(
            "--converted",
            type=rate,
            metavar="HZ",
            help="compare converted PCM timing at this output rate, skip bit-perfect claims",
        )
        p.add_argument(
            "--json", action="store_true", help="write machine-readable results to stdout"
        )
    check.add_argument("whole", type=Path)
    check.add_argument("pair", type=Path)
    return cli


def collect(args, case):
    files = [args.fixtures.resolve() / name for name in case.files]
    queue = None
    if not (args.manual or args.player):
        queue = Queue(args.kalinka, args.timeout)
        ids = args.ids or [local_id(f) for f in files]
        queue.verify_tracks(ids)

    def play(section):
        selected = files[section]
        print("Play in one run:", *selected, sep="\n  ", file=sys.stderr)
        if args.manual:
            input_after_playback()
        elif args.player:
            env = dict(os.environ, ALSA_CONFIG_PATH=str(args.session.resolve() / "alsa.conf"))
            if args.exclusive:
                env["LD_PRELOAD"] = str(BUILD / "libbp_exclusive.so")
            subprocess.run(
                [*shlex.split(args.player), *selected],
                env=env,
                check=True,
                stdout=sys.stderr,
                timeout=args.timeout,
            )
        else:
            queue.play(ids[section])

    paths = []
    for section in (slice(0, 1), slice(1, 3)):
        path = record(args.session, lambda: play(section))
        print(f"Captured {path}", file=sys.stderr)
        paths.append(path)
    return paths


def input_after_playback():
    print("Start playback now. After it stops, press Enter.", file=sys.stderr)
    input()


def run_case(args, case):
    source = read_source(args.fixtures, case)
    if args.command == "check":
        paths = [args.whole, args.pair]
        if paths[0].samefile(paths[1]):
            raise ValueError("supply two distinct recordings")
    else:
        try:
            paths = collect(args, case)
        except Interrupted as exc:
            return dict(case=case.name, gapless=False, bit_perfect=None, errors=[str(exc)])
    result = assess(case, source, *(Capture.load(path) for path in paths), args.converted)
    result["recordings"] = list(map(str, paths))
    return result


def display(result):
    def verdict(ok):
        return "n/a" if ok is None else "PASS" if ok else "FAIL"

    print(
        f"{result['case'].upper()}  bit-perfect {verdict(result['bit_perfect'])}"
        f"  gapless {verdict(result['gapless'])}"
    )
    if "whole" in result:
        print(f"  Source {result['source_rate']} Hz, {result['source_bits']} bit")
        for name in ("whole", "pair"):
            info = result[name]
            print(f"  {name:5} {info['rate']} Hz {info['format']}  {info['frames']} frames")
    if "dsd_bit_rates" in result:
        print("  DSD bits/s per channel", *result["dsd_bit_rates"])
    if "delay_frames" in result:
        print(f"  Reference length relative to nominal {result['whole_extra_frames']:+d} frames")
        for ch, d in enumerate(result["delay_frames"], 1):
            print(
                f"  Ch {ch} delay before {d['before']:+.5f}, after {d['after']:+.5f}, "
                f"change {d['shift']:+.5f} frames"
            )
        print(
            f"  Peak error {result['peak_error']:.3g}, join peak {result['join_peak']:.3g}, "
            f"RMS {result['rms_error']:.3g}"
        )
    for error in result["errors"]:
        print(f"  {error}")


def main(argv=None):
    cli = parser()
    args = cli.parse_args(argv)
    try:
        if args.command == "generate":
            generate(args.fixtures, args.zip)
            print(f"Generated WAV, FLAC and DSF under {args.fixtures}")
            return 0
        if args.command == "setup":
            setup(args.session, args.resample, args.format)
            return 0
        if args.command == "run":
            if args.ids and (args.case == "all" or args.manual or args.player):
                cli.error("--ids needs a single Kalinka case")
            if args.exclusive and not args.player:
                cli.error(
                    "--exclusive is for --player. Set LD_PRELOAD on the Kalinka renderer itself"
                )
            if args.player is not None and not shlex.split(args.player):
                cli.error("--player needs an executable")
            if args.timeout <= 0:
                cli.error("--timeout must be positive")
        cases = CASES.values() if args.case == "all" else [CASES[args.case]]
        results = []
        for case in cases:
            result = run_case(args, case)
            results.append(result)
            if not args.json:
                display(result)
        if args.json:
            print(json.dumps(results, indent=2, allow_nan=False))
        return int(any(r["errors"] or not r["gapless"] for r in results))
    except (
        OSError,
        ValueError,
        RuntimeError,
        KeyError,
        TypeError,
        EOFError,
        subprocess.SubprocessError,
    ) as exc:
        print(f"bp-assess: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
