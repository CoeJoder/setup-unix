#!/usr/bin/env python3
# ==============================================================================
# Program: pitch_shift
#
# Description:
#   Transpose full songs (vocals and instruments) or adjust their playback tempo
#   using FFmpeg's Rubber Band filter. Pitch and tempo change independently.
#   Designed for learning songs by ear and playing along with a cover band.
#
# Usage:
#   pitch_shift [OPTIONS] INPUT
#
# Options:
#   -p, --pitch SEMITONES    Pitch adjustment in SEMITONES (default: 0).
#                            Fractions are valid: -0.25 = -25 cents.
#   -t, --tempo FACTOR      Playback speed multiplier (default: 1.0).
#   -o, --output FILE       Explicit output file (default: auto-generated).
#       --pitch-quality M   quality (default), speed, or consistency.
#       --formant M         preserved (default) or shifted.
#   -f, --force             Replace an existing output after successful encoding.
#   -n, --dry-run           Preview the FFmpeg operation without encoding.
#   -h, --help              Show help.
#       --version           Show version.
#
# Examples:
#   pitch_shift -p -2 song.mp3                    # Down one whole step
#   pitch_shift --pitch=-0.25 song.flac           # Down 25 cents
#   pitch_shift -p 0.3177 song.mp3                # Approx. A432 -> A440
#   pitch_shift -t 0.85 song.mp4                  # Slower, pitch unchanged
#   pitch_shift -p -2 -t 1.1 song.webm            # Pitch and tempo
#   pitch_shift -p -2 --formant shifted song.mp3  # Compare formant modes
#   pitch_shift -p -2 -n -- -strange-name.mp3     # Leading '-' filename
#
# Dependencies:
#   Python >= 3.9 (standard library only), FFmpeg built with librubberband,
#   FFprobe, and FFmpeg encoders for the selected output format.
#
# References:
#   - Song key and transposition data: https://tunelit.com/
#
# Notes:
#   - 100 cents = one semitone; pitch ratio = 2 ** (semitones / 12).
#   - Default Rubber Band settings: pitchq=quality, formant=preserved.
#     Preserved is a good starting point for complete mixes with vocals;
#     shifted may sound better on some recordings. Listen and compare.
#   - Audio is re-encoded; video is copied when tempo is unchanged, and
#     retimed/re-encoded when tempo changes, keeping audio/video in sync.
#   - Processes the first audio stream and first non-cover-art video stream.
#     Other tracks, subtitles, and cover art are dropped; metadata may vary.
#   - Supported output suffixes: mp3, flac, wav, ogg, oga, opus, m4a,
#     mp4, m4v, mov, mkv, webm. Outputting to an audio-only format strips video.
#   - Encodes to a temporary file in the destination directory, then publishes
#     it only after FFmpeg succeeds. Existing outputs are protected by default.
# ==============================================================================
"""Pitch/tempo adjustment for complete recordings using FFmpeg and Rubber Band."""

from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile

VERSION = "3.0.0"

# Mapping from output suffix to the FFmpeg audio encoder and its settings.
AUDIO_ENCODERS: dict[str, list[str]] = {
    "mp3": ["-c:a", "libmp3lame", "-q:a", "2"],
    "flac": ["-c:a", "flac"],
    "wav": ["-c:a", "pcm_s24le"],
    "ogg": ["-c:a", "libvorbis", "-q:a", "6"],
    "oga": ["-c:a", "libvorbis", "-q:a", "6"],
    "opus": ["-c:a", "libopus", "-b:a", "192k"],
    "m4a": ["-c:a", "aac", "-b:a", "192k"],
    "mp4": ["-c:a", "aac", "-b:a", "192k"],
    "m4v": ["-c:a", "aac", "-b:a", "192k"],
    "mov": ["-c:a", "aac", "-b:a", "192k"],
    "mkv": ["-c:a", "libopus", "-b:a", "192k"],
    "webm": ["-c:a", "libopus", "-b:a", "192k"],
}
AUDIO_ONLY = frozenset({"mp3", "flac", "wav", "ogg", "oga", "opus", "m4a"})
VIDEO_ENCODERS: dict[str, list[str]] = {
    "mp4": ["-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p"],
    "m4v": ["-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p"],
    "mov": ["-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p"],
    "mkv": ["-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p"],
    "webm": ["-c:v", "libvpx-vp9", "-crf", "30", "-b:v", "0"],
}


def finite_float(text: str) -> float:
    """Accept ordinary numeric notation but reject NaN and infinities."""
    try:
        result = float(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"expected a number, got {text!r}") from exc
    if not math.isfinite(result):
        raise argparse.ArgumentTypeError("number must be finite")
    return result


def make_parser() -> argparse.ArgumentParser:
    reference_url = "https://tunelit.com/"

    if sys.stdout.isatty() and not os.environ.get("NO_COLOR"):
        styled_url = f"\033[4;36m{reference_url}\033[0m"
    else:
        styled_url = reference_url

    parser = argparse.ArgumentParser(
        prog="pitch_shift",
        description=(
            "Shift the pitch and/or tempo of a complete recording using FFmpeg. "
            "Pitch is measured in semitones (100 cents each); tempo is a "
            "playback-speed multiplier."
        ),
        epilog=(
            "examples:\n"
            "  pitch_shift -p -2 song.mp3                  down a whole step\n"
            "  pitch_shift -p -0.25 song.mp3               down 25 cents\n"
            "  pitch_shift -p 0.3177 song.mp3              approx. A432 -> A440\n"
            "  pitch_shift -t 0.85 song.mp4                slower, same pitch\n"
            "  pitch_shift -p -2 -t 1.1 song.webm          transpose + speed up\n"
            "  pitch_shift -p -2 --formant shifted song.mp3\n"
            "  pitch_shift -p -2 -- -unusual-name.mp3     input begins with '-'\n\n"
            "Requires FFmpeg with librubberband and FFprobe. "
            "Only the first audio and regular video streams are processed.\n\n"
            f"Song key and transposition reference: {styled_url}"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False,
    )
    parser.add_argument(
        "-p", "--pitch", type=finite_float, metavar="SEMITONES", default=0.0,
        help="pitch adjustment in semitones (default: 0; fractions allowed)",
    )
    parser.add_argument(
        "-t", "--tempo", type=finite_float, metavar="FACTOR", default=1.0,
        help="playback speed multiplier (default: 1.0)",
    )
    parser.add_argument(
        "-o", "--output", type=Path, metavar="FILE",
        help="output filename (default: derived from input and settings)",
    )
    parser.add_argument(
        "--pitch-quality", choices=("quality", "speed", "consistency"),
        default="quality", metavar="MODE",
        help="Rubber Band quality: quality, speed, consistency (default: quality)",
    )
    parser.add_argument(
        "--formant", choices=("preserved", "shifted"),
        default="preserved", metavar="MODE",
        help="formant handling: preserved or shifted (default: preserved)",
    )
    parser.add_argument(
        "-f", "--force", action="store_true",
        help="replace existing output after successful encoding",
    )
    parser.add_argument(
        "-n", "--dry-run", action="store_true",
        help="show planned FFmpeg command without encoding",
    )
    parser.add_argument("--version", action="version", version=f"pitch_shift {VERSION}")
    parser.add_argument("input", type=Path, metavar="INPUT", help="input audio/video file")
    return parser


def die(message: str, status: int = 1) -> int:
    print(f"pitch_shift: {message}", file=sys.stderr)
    return status


def require_executable(name: str) -> None:
    if shutil.which(name) is None:
        raise RuntimeError(f"required executable not found: {name}")


def require_rubberband() -> None:
    result = subprocess.run(
        ["ffmpeg", "-hide_banner", "-h", "filter=rubberband"],
        capture_output=True, text=True, check=False,
    )
    if result.returncode != 0 or "Filter rubberband" not in result.stdout:
        raise RuntimeError("FFmpeg was not built with the rubberband audio filter")


def require_encoder(name: str) -> None:
    """Provide a clear error before encoding if FFmpeg lacks a needed encoder."""
    result = subprocess.run(
        ["ffmpeg", "-hide_banner", "-h", f"encoder={name}"],
        capture_output=True, text=True, check=False,
    )
    # Some FFmpeg builds return status 0 even for unknown encoder names.
    if f"Encoder {name} [" not in result.stdout:
        raise RuntimeError(f"FFmpeg does not provide required encoder: {name}")


def probe_streams(path: Path) -> tuple[int, int | None]:
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-of", "json", "-i", str(path)],
        capture_output=True, text=True, check=False,
    )
    if result.returncode:
        raise RuntimeError(f"FFprobe failed: {result.stderr.strip() or 'unknown error'}")
    try:
        streams = json.loads(result.stdout).get("streams", [])
    except (ValueError, AttributeError) as exc:
        raise RuntimeError("FFprobe returned invalid JSON") from exc

    audio = next((s["index"] for s in streams if s.get("codec_type") == "audio"), None)
    video = next((
        s["index"] for s in streams
        if s.get("codec_type") == "video"
        and not s.get("disposition", {}).get("attached_pic", 0)
    ), None)
    if audio is None:
        raise RuntimeError("input contains no audio stream")
    return audio, video


def output_path(input_file: Path, requested: Path | None, pitch: float, tempo: float,
                has_video: bool) -> Path:
    if requested is not None:
        return requested.expanduser().absolute()
    ext = input_file.suffix.lower().lstrip(".")
    if ext not in AUDIO_ENCODERS:
        ext = "mkv" if has_video else "flac"
    stem = input_file.stem if input_file.suffix else input_file.name
    filename = f"{stem}_shifted_{pitch:g}st_{tempo:g}x.{ext}"
    return input_file.with_name(filename)


def make_ffmpeg_command(
    input_file: Path, destination: Path, *, audio_index: int,
    video_index: int | None, ext: str, pitch_ratio: float, tempo: float,
    pitch_quality: str, formant: str, force: bool,
) -> list[str]:
    cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-y" if force else "-n", "-i", str(input_file)]
    if video_index is not None and ext not in AUDIO_ONLY:
        cmd += ["-map", f"0:{video_index}"]
    cmd += ["-map", f"0:{audio_index}"]
    cmd += [
        "-af", "rubberband="
        f"pitch={pitch_ratio:.15g}:tempo={tempo:.15g}:"
        f"pitchq={pitch_quality}:formant={formant}"
    ]
    if video_index is not None and ext not in AUDIO_ONLY:
        if tempo != 1.0:
            cmd += ["-vf", f"setpts=(PTS-STARTPTS)/{tempo:.15g}", "-fps_mode:v", "vfr"]
            cmd += VIDEO_ENCODERS[ext]
        else:
            cmd += ["-c:v", "copy"]
    cmd += AUDIO_ENCODERS[ext]
    cmd.append(str(destination))
    return cmd


def stage_and_publish(command: list[str], destination: Path, force: bool) -> int:
    """Encode beside destination, then publish without partial final output."""
    try:
        fd, temp_name = tempfile.mkstemp(
            prefix=f".{destination.stem}.pitch_shift-", suffix=destination.suffix,
            dir=destination.parent,
        )
    except OSError as exc:
        return die(f"could not create temporary output in {destination.parent}: {exc}")
    os.close(fd)
    staging = Path(temp_name)
    try:
        # The temporary file already exists, so FFmpeg must use -y.
        actual_command = command.copy()
        actual_command[3] = "-y"
        actual_command[-1] = str(staging)
        result = subprocess.run(actual_command, check=False)
        if result.returncode:
            return die(f"FFmpeg failed (exit status {result.returncode})")

        # mkstemp defaults to mode 0600. Use normal output permissions
        # according to the process umask (for bandmates/shared folders).
        current_umask = os.umask(0)
        try:
            staging.chmod(0o666 & ~current_umask)
        finally:
            os.umask(current_umask)

        if force:
            os.replace(staging, destination)
        else:
            # Exclusive publish: avoid a race that could overwrite another
            # process's file between the initial existence check and now.
            os.link(staging, destination)
            staging.unlink()
        return 0
    except FileExistsError:
        return die(f"output appeared during processing; use --force: {destination}")
    except OSError as exc:
        return die(f"could not write output {destination}: {exc}")
    finally:
        staging.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    args = make_parser().parse_args(argv)
    if not (0.01 <= args.tempo <= 100.0):
        return die("--tempo must be between 0.01 and 100", 2)
    if not (-12 * math.log2(100) <= args.pitch <= 12 * math.log2(100)):
        return die("--pitch exceeds Rubber Band's pitch-ratio range (0.01 to 100)", 2)
    if args.pitch == 0 and args.tempo == 1:
        return die("no adjustment requested; specify --pitch or --tempo", 2)

    input_file = args.input.expanduser().absolute()
    if not input_file.is_file():
        return die(f"input is not a file: {input_file}")

    try:
        require_executable("ffmpeg")
        require_executable("ffprobe")
        require_rubberband()
        audio_index, video_index = probe_streams(input_file)
    except (OSError, RuntimeError) as exc:
        return die(str(exc))

    destination = output_path(input_file, args.output, args.pitch, args.tempo, video_index is not None)
    ext = destination.suffix.lower().lstrip(".")
    if ext not in AUDIO_ENCODERS:
        return die(f"unsupported output suffix: {destination.suffix or '(none)'}; "
                   f"supported: {', '.join(AUDIO_ENCODERS)}", 2)
    if not destination.parent.is_dir():
        return die(f"output directory does not exist: {destination.parent}")
    if destination.is_dir():
        return die(f"output path is a directory: {destination}")
    if destination.exists() or destination.is_symlink():
        try:
            if destination.samefile(input_file):
                return die("input and output must be different files", 2)
        except OSError:
            pass  # E.g. a dangling output symlink.
        if not args.force:
            return die(f"output already exists (use --force): {destination}")
    elif destination == input_file:
        return die("input and output must be different files", 2)

    try:
        require_encoder(AUDIO_ENCODERS[ext][1])
        if video_index is not None and ext not in AUDIO_ONLY and args.tempo != 1.0:
            require_encoder(VIDEO_ENCODERS[ext][1])
    except (OSError, RuntimeError) as exc:
        return die(str(exc))

    ratio = 2.0 ** (args.pitch / 12.0)
    command = make_ffmpeg_command(
        input_file, destination, audio_index=audio_index, video_index=video_index,
        ext=ext, pitch_ratio=ratio, tempo=args.tempo,
        pitch_quality=args.pitch_quality, formant=args.formant, force=args.force,
    )

    print(f"Input:         {input_file}")
    print(f"Pitch:         {args.pitch:g} semitones ({args.pitch * 100:g} cents)")
    print(f"Tempo:         {args.tempo:g}x")
    print(f"Pitch quality: {args.pitch_quality}")
    print(f"Formants:      {args.formant}")
    print(f"Output:        {destination}")
    if video_index is not None and ext in AUDIO_ONLY:
        print("Note:          Video omitted (audio-only output format)")
    elif video_index is not None:
        print("Video:         re-encode to adjust timing" if args.tempo != 1 else "Video:         stream copy")

    if args.dry_run:
        print("FFmpeg preview:", shlex.join(command))
        print("(Actual run stages in a temporary file before publishing.)")
        return 0

    sys.stdout.flush()
    try:
        return stage_and_publish(command, destination, args.force)
    except KeyboardInterrupt:
        return die("interrupted", 130)


if __name__ == "__main__":
    sys.exit(main())
