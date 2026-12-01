#!/usr/bin/env python3
"""Regression tests for pitch_shift.py. Run: python3 -m unittest -v test_pitch_shift.py"""

from __future__ import annotations

import importlib.util
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).with_name("pitch_shift.py")
spec = importlib.util.spec_from_file_location("pitch_shift", SCRIPT)
assert spec and spec.loader
pitch_shift = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pitch_shift)


class UnitTests(unittest.TestCase):
    def test_pitch_ratio(self):
        self.assertAlmostEqual(2 ** (-2 / 12), 0.8908987181403393)
        self.assertEqual(pitch_shift.finite_float("-0.25"), -0.25)
        with self.assertRaises(Exception):
            pitch_shift.finite_float("nan")
        with self.assertRaises(Exception):
            pitch_shift.finite_float("inf")

    def test_parser_defaults(self):
        args = pitch_shift.make_parser().parse_args(["-p", "-2.25", "song.mp3"])
        self.assertEqual(args.pitch, -2.25)
        self.assertEqual(args.tempo, 1.0)
        self.assertEqual(args.pitch_quality, "quality")
        self.assertEqual(args.formant, "preserved")

    def test_video_settings(self):
        command = pitch_shift.make_ffmpeg_command(
            Path("song.webm"), Path("output.webm"), audio_index=1,
            video_index=0, ext="webm", pitch_ratio=1.0, tempo=1.25,
            pitch_quality="quality", formant="preserved", force=False,
        )
        self.assertIn("libvpx-vp9", command)
        self.assertTrue(any("setpts=" in arg for arg in command))
        self.assertIn("-map", command)
        command2 = pitch_shift.make_ffmpeg_command(
            Path("song.webm"), Path("output.webm"), audio_index=1,
            video_index=0, ext="webm", pitch_ratio=1.0, tempo=1.0,
            pitch_quality="quality", formant="preserved", force=False,
        )
        self.assertIn("copy", command2)
        self.assertNotIn("libvpx-vp9", command2)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
class IntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.folder = Path(cls.temp.name)
        cls.audio = cls.folder / "a song.mp3"
        subprocess.run([
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=1.4",
            "-c:a", "libmp3lame", "-q:a", "4", str(cls.audio),
        ], check=True)

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, str(SCRIPT), *map(str, args)],
            capture_output=True, text=True, check=False,
        )

    def test_mp3_transpose_and_output_protection(self):
        destination = self.folder / "guitar.mp3"
        proc = self.run_cli("-p", "-2.25", "-o", destination, self.audio)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(destination.stat().st_size > 1000)
        original = destination.read_bytes()
        proc = self.run_cli("-p", "-2", "-o", destination, self.audio)
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(original, destination.read_bytes())
        proc = self.run_cli("-p", "-1", "-f", "-o", destination, self.audio)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotEqual(original, destination.read_bytes())
        self.assertFalse(list(self.folder.glob(".*.pitch_shift-*.mp3")))

    def test_noop_and_invalid_number(self):
        self.assertNotEqual(self.run_cli(self.audio).returncode, 0)
        self.assertNotEqual(self.run_cli("-p", "nan", self.audio).returncode, 0)
        self.assertNotEqual(self.run_cli("-t", "-1", self.audio).returncode, 0)

    def test_dry_run_and_leading_hyphen(self):
        odd = self.folder / "-odd.mp3"
        shutil.copyfile(self.audio, odd)
        outfile = self.folder / "preview.flac"
        proc = self.run_cli("--pitch=-0.25", "--formant", "shifted", "-n", "-o", outfile, "--", odd)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("formant=shifted", proc.stdout)
        self.assertFalse(outfile.exists())

    def test_input_output_identity_protection(self):
        proc = self.run_cli("-p", "-2", "-f", "-o", self.audio, self.audio)
        self.assertNotEqual(proc.returncode, 0)
        self.assertTrue(self.audio.is_file())


if __name__ == "__main__":
    unittest.main()
