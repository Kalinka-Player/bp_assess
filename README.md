# bp-assess

Test bit-perfect and gapless playback at a virtual stereo ALSA output on Linux
amd64 or arm64. The CLI drives Kalinka's queue, accepts manual playback, or
launches a player command. It keeps the captures so you can repeat the analysis.

[Download the nine test files](https://github.com/Kalinka-Player/bp_assess/releases/latest/download/bp-assess-fixtures.zip) (6.6 MiB).
Extract the ZIP on the player. Each format has a six-second **whole** file and
a **pair** cut from that exact signal. Play the whole file alone, let it stop,
then play 01 and 02 together in a single queue. The only silence guards are at
the two outer ends. Use the virtual output for these probes, especially DSD.

| Case | Stereo source | First track length per channel |
| --- | --- | --- |
| wav | PCM, 44,100 Hz, 16 bit | 132,337 frames |
| flac | PCM, 48,000 Hz, 24 bit | 144,047 frames |
| dsf | DSD64, 2,822,400 bit/s | 8,467,296 bits |

## Get started

### Debian 13 (Trixie)

Download the [amd64 package](https://github.com/Kalinka-Player/bp_assess/releases/latest/download/bp-assess-debian13-amd64.deb)
or [arm64 package](https://github.com/Kalinka-Player/bp_assess/releases/latest/download/bp-assess-debian13-arm64.deb).
These commands fetch the latest package for the current machine, verify its
checksum against the release and install it with its dependencies.

```sh
base=https://github.com/Kalinka-Player/bp_assess/releases/latest/download
deb="bp-assess-debian13-$(dpkg --print-architecture).deb"
curl -fLO "$base/$deb" &&
  curl -fL "$base/SHA256SUMS" | grep -F "  $deb" | sha256sum --check - &&
  sudo apt install "./$deb"
```

The package installs `/usr/bin/bp-assess` and private libraries under
`/usr/lib/bp-assess/build/`. Installing it leaves ALSA defaults and running
services unchanged. The CLI can generate the full test set locally.

### Other Linux installations

The [release page](https://github.com/Kalinka-Player/bp_assess/releases/latest)
also has tar archives for each architecture. Extract the archive and run
`./bp-assess` from that directory wherever the examples use `bp-assess`.
Install Python 3.10+, NumPy, the FLAC command and ALSA. For a source checkout
on Debian 13, build and test with these commands.

```sh
sudo apt install build-essential pkg-config libasound2-dev python3-numpy flac
make
make test
```

### Prepare the probes

Put the probes in a folder indexed by Kalinka. The following commands use
`/srv/kalinka/music` as an example. Choose a writable folder on your system.

```sh
bp-assess generate --fixtures /srv/kalinka/music/fixtures
bp-assess setup
```

You can instead extract the ZIP into the parent music folder. Keep its
`fixtures/manifest.json` beside the three format folders. The generator also
accepts `--zip probes.zip`. The CLI verifies the selected files before playback.

### Connect the renderer

`setup` writes `session/alsa.conf` with absolute paths and prints environment
settings. It adds the named output **bp_assess** without changing the system
default. Run setup again if you move the tool. Use the same `--session DIR` for
setup and run. Give the renderer read access to the config and libraries and
write access to the captures directory. Run the CLI as the renderer's user
because captures are private.

Start the **renderer** with the printed `ALSA_CONFIG_PATH`. For example, in
the same directory, use the following command if running it in the foreground.

```sh
ALSA_CONFIG_PATH="$PWD/session/alsa.conf" kalinka-renderer
```

For native DSD or DoP, Kalinka expects hardware access. The optional preload
library makes only handles opened by this test sink report hardware type to
the renderer. Use it only for this renderer process during the test. An output
marked exclusive this way says nothing about the capabilities of a real DAC.

```sh
ALSA_CONFIG_PATH="$PWD/session/alsa.conf" \
LD_PRELOAD=/usr/lib/bp-assess/build/libbp_exclusive.so kalinka-renderer
```

For tar and source builds use the library path printed by `./bp-assess setup`.

Select **bp_assess** in Kalinka's output settings, then set fixed volume,
turn off DSP, ReplayGain and transcoding, and choose Native DSD or DoP for a
direct DSF run. Leave shuffle, repeat and Keep playing off. Stop playback
before running. The CLI checks the selected output through the renderer API.

<details>
<summary>Using the packaged systemd renderer</summary>

The Debian service runs as `kalrndr` and protects home directories. With the
Debian package installed, use a dedicated writable session.

```sh
sudo -u kalrndr bp-assess setup --session /var/lib/kalinka-renderer/bp-test
sudo systemctl edit --drop-in=bp-assess.conf kalinka-renderer.service
```

On older systemd versions, create the named file under
`/etc/systemd/system/kalinka-renderer.service.d/` directly. Use these settings
in that drop-in. Omit the preload for PCM tests.

```ini
[Service]
Environment=ALSA_CONFIG_PATH=/var/lib/kalinka-renderer/bp-test/alsa.conf
Environment=LD_PRELOAD=/usr/lib/bp-assess/build/libbp_exclusive.so
```

```sh
sudo systemctl daemon-reload
sudo systemctl restart kalinka-renderer
# Select bp_assess and configure playback in Kalinka before running.
sudo -u kalrndr bp-assess run all --session /var/lib/kalinka-renderer/bp-test \
    --fixtures /srv/kalinka/music/fixtures
```

When finished, select the original output again and restore its volume and DSD
settings. Remove only the test drop-in, reload systemd and restart the renderer.

</details>

### Run with Kalinka

Wait for indexing, then run one case or all three. Each case takes about
12 seconds. The local Core at `http://127.0.0.1:8000` is the default.

```sh
bp-assess run all --fixtures /srv/kalinka/music/fixtures
bp-assess run wav --fixtures /srv/kalinka/music/fixtures --kalinka http://127.0.0.1:8000 --json
```

The client verifies the track IDs, appends the test entries, starts at the
first appended index and follows playback through `/queue/state`. It checks
the tail before removing each test entry. Existing entries stay in place.
The selected queue index and play history can change. Avoid concurrent queue
edits. The API has no atomic conditional removal. A change to the tail, a
connection loss or a partial add can leave test entries behind.

The default IDs follow Kalinka localfiles' first import of an absolute path.
For renamed files, network shares, different mount paths or another source,
pass `--ids WHOLE_ID A_ID B_ID` with a single case. Each must be a full
`kalinka:…:track:…` ID. Use the manual route with older Core versions that
lack these renderer or queue endpoints.

### Manual playback and other players

```sh
bp-assess run flac --manual
```

This example uses the default `./fixtures` directory. At each prompt, start
the listed file or queue on the configured output. Let playback finish and
press Enter. Keep both short tracks in the same playback session. Stopping
early discards pending frames and fails the test. Ctrl-C cancels the CLI.

To automate another player, use `--player 'command with arguments'`. The CLI
passes the session config to the child and appends one or two absolute file
paths as separate arguments. The command must select `bp_assess`, play the
files to completion in one stream and exit. No shell expansion is performed.
`--exclusive` adds the test preload for that child. Avoid players that pad
individual tracks to period boundaries in direct tests.

## Converted playback and phase

Use the same conversion settings for both passes. The continuous file supplies
a reference for the actual resampler, filters and format conversion on that
device. To exercise ALSA's plug converter, create a separate session, start the
renderer with its new config and select **bp_assess**. The example converts
44.1 kHz PCM to 48 kHz S32_LE. A direct-only player mode can prevent conversion.

```sh
bp-assess setup --session rate48 --resample 48000 --format S32_LE
# Restart the renderer with ALSA_CONFIG_PATH pointing to rate48/alsa.conf.
bp-assess run wav --session rate48 --converted 48000 --fixtures /srv/kalinka/music/fixtures
```

`--resample` inserts a converter. `--converted HZ` only selects analysis and
checks the expected sink rate. It also works for conversion inside the player.
For example, with the original direct session and Kalinka set to decode DSD to
176.4 kHz PCM, run `bp-assess run dsf --converted 176400`. For a depth-only
test, set the expected output rate equal to the source rate.

### How to read the result

- **Direct** checks the negotiated ALSA rate and compares every sample of
  each pass to the decoded source. PCM is compared at equal full-scale
  amplitude, including all significant low bits. Exact widening is allowed.
  For DSF, the tool undoes channel blocking and bit order, normalizes native
  U8/U16/U32 packing or verifies alternating DoP markers and extracts the
  payload. It multiplies the carrier rate by bits per frame for each channel.
  Gapless comparison checks the pair against the complete recording. The
  first differing PCM frame or DSD bit is zero-based.
- **Converted** reports bit-perfect as inapplicable. It requires matching
  formats, the requested output rate and exactly equal frame counts between
  passes. Up to 50 ms of common length deviation from nominal is reported and
  allowed for converter drain behavior. This is inside the probes' 100 ms
  outer guards. The whole recording must resemble the input in both channels
  before, across and after the join (minimum correlation 0.75).
- **Phase** is measured relative to the continuous pass. Each channel has a
  window before and after the join, up to 0.5 seconds or 65,536 frames each,
  leaving a 10 ms guard on each side. Cross-correlation estimates integer
  delay, then a weighted fit of cross-spectrum phase versus frequency refines
  it to a fraction of a frame. Positive means the pair runs late. Delay on
  each side and its change must each be within 0.02 output frames, with
  correlation at least 0.999. This tests extra timing shift at the transition.
  A filter's phase response common to both passes cancels.
- **Local glitches** can leave timing unchanged. The converter test also
  compares the entire waveform, without realigning either half. Limits are
  0.00025 peak and 0.00005 RMS relative to full scale, allowing small dither.
  The report includes peak error inside the join guard. Nonrepeatable DSP or
  stronger noise can fail this conservative comparison.
- **Continuity** requires a single uninterrupted capture per pass, with no
  detected underrun or discarded frames. This clocked ALSA plugin supports
  interleaved write and mmap playback. It measures the stream reaching the
  simulated device. It cannot verify a downstream USB link, real clock,
  analogue output or DAC.

Use `--json` for an array of reports. Exit 0 means pass, 1 means a failed
assessment, 2 means a setup, playback or input error and 130 means cancelled.
The CLI logs each capture path to stderr. To rerun an analysis, supply the
two distinct recordings in order.

```sh
bp-assess check wav WHOLE.bpa PAIR.bpa --converted 48000 --json
```

Captures have a 256-byte JSON header followed by raw interleaved frames. A
writer leaves a `.part` until stop or drain. A leftover partial blocks a new
run. Check that the player is idle before moving an abandoned partial aside.
Keep other audio away from the test output. It records all audio sent to it
while selected. Retain or delete finished recordings as needed.

## Optional offline Kalinka engine test

Developers with an already built Kalinka renderer can exercise its native
AudioPlayer directly without a server or library index. This optional C++23
adapter uses the renderer's static libraries and development dependencies.
Set `RENDERER_BUILD` if the libraries are outside its `build` folder.

```sh
make kalinka RENDERER=../KalinkaPlayer/packages/kalinka-renderer
./bp-assess generate
./bp-assess setup
./bp-assess run all --player 'build/kalinka-probe native' --exclusive
./bp-assess run dsf --player 'build/kalinka-probe dop' --exclusive
./bp-assess run dsf --player 'build/kalinka-probe pcm' --converted 176400
./bp-assess setup --session rate48 --resample 48000
./bp-assess run wav --player 'build/kalinka-probe disabled' --session rate48 --converted 48000
```

## Building packages and publishing releases

`make test` needs no Kalinka instance, sound card or network access.
`make package` creates a compressed archive. On a Debian 13 builder,
`make deb VERSION=0.1.0` creates a native package in `dist/`. Start from a
clean checkout when changing the architecture or distribution.

[GitHub Actions](https://github.com/Kalinka-Player/bp_assess/actions/workflows/linux.yml)
builds and tests in Debian 13 containers on native amd64 and arm64 runners.
Pull requests, pushes to `main` and manual runs on branches produce CI artifacts.
The workflow installs the package on each runner and tests the installed CLI
and shared libraries outside the source tree. Pushing a tag of the form
`vX.Y.Z` publishes version `X.Y.Z` to GitHub Releases after both jobs succeed.
Each release includes two Debian packages, two tar archives, the
[test ZIP from the repository](downloads/bp-assess-fixtures.zip) and `SHA256SUMS`.
