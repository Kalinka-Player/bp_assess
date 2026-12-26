"""Per-process ALSA config and collection of one uninterrupted playback."""

from pathlib import Path
import shlex
import time

from .analysis import WIDTH

BUILD = Path(__file__).resolve().parent.parent / "build"


def setup(session, resample=None, fmt=None):
    session = session.resolve()
    sink = BUILD / "libasound_module_pcm_bpassess.so"
    shim = BUILD / "libbp_exclusive.so"
    if not sink.is_file() or not shim.is_file():
        raise RuntimeError("build the ALSA plugin with make first")
    if any(c in str(session) + str(BUILD) for c in '\n\r"\\'):
        raise ValueError("ALSA paths cannot contain quotes, backslashes or newlines")
    if resample and fmt and fmt.startswith("DSD"):
        raise ValueError("ALSA resampling needs a PCM format")
    if fmt and fmt not in WIDTH:
        raise ValueError("unsupported format")
    directory = session / "captures"
    directory.mkdir(exist_ok=True, parents=True)
    path = session / "alsa.conf"
    lines = ["</usr/share/alsa/alsa.conf>", f'pcm_type.bpassess {{ lib "{sink}" }}']
    hardware = "bp_raw" if resample else "bp_assess"
    hint = '    hint { show on description "bp_assess" }'
    lines += [f"pcm.{hardware} {{", "    type bpassess", f'    directory "{directory}"']
    if fmt:
        lines.append(f'    format "{fmt}"')
    if not resample:
        lines.append(hint)
    lines.append("}")
    if resample:
        lines += [
            "pcm.bp_assess {",
            "    type plug",
            hint,
            f'    slave {{ pcm "bp_raw" rate {resample} format {fmt or "S32_LE"} }}',
            "}",
        ]
    path.write_text("\n".join(lines) + "\n")
    print(f"export ALSA_CONFIG_PATH={shlex.quote(str(path))}")
    print("# Optional for direct DSD/DoP tests with Kalinka")
    print(f"export LD_PRELOAD={shlex.quote(str(shim))}")


class Interrupted(RuntimeError):
    """A playback split across runs is an assessment failure."""


def record(session, play):
    folder = session / "captures"
    if not folder.is_dir():
        raise RuntimeError("run setup first")
    if any(folder.glob("*.part")):
        raise RuntimeError(f"active or unfinished capture in {folder}")
    old = set(folder.glob("*.bpa"))
    play()
    end = time.monotonic() + 3
    while True:
        partial = list(folder.glob("*.part"))
        fresh = set(folder.glob("*.bpa")) - old
        if len(fresh) > 1:
            raise Interrupted(f"{len(fresh)} playback streams, expected one uninterrupted stream")
        if fresh and not partial:
            return fresh.pop()
        if time.monotonic() > end:
            raise RuntimeError(
                "no completed recording. Check renderer ALSA_CONFIG_PATH, "
                "bp_assess selection and capture directory permissions"
            )
        time.sleep(0.05)
