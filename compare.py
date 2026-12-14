#!/usr/bin/env python3
"""Run every model in models/ over saved clips and show transcripts and timings.

    .venv/bin/python compare.py                    # all clips in recordings/
    .venv/bin/python compare.py some.wav other.wav
"""
import glob
import os
import shutil
import sys
import time

from ptt import HERE, RECORDINGS, transcribe_file

whisper_bin = shutil.which("whisper-cli")
models = sorted(glob.glob(os.path.join(HERE, "models", "ggml-*.bin")), key=os.path.getsize)
clips = sys.argv[1:] or sorted(glob.glob(os.path.join(RECORDINGS, "*.wav")))
if not clips:
    sys.exit("No clips. Run ptt.py --save first.")

for m in models:  # warm-up, so the first clip isn't charged for GPU setup
    transcribe_file(clips[0], m, whisper_bin, "en")

for clip in clips:
    print(f"\n{os.path.basename(clip)}")
    for m in models:
        t = time.monotonic()
        text = transcribe_file(clip, m, whisper_bin, "en")
        name = os.path.basename(m)[5:-4]
        print(f"  {name:<24} {time.monotonic() - t:5.2f}s  {text}")
