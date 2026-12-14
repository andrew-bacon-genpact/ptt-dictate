#!/usr/bin/env python3
"""Measure transcription accuracy of each model on your own voice.

    .venv/bin/python eval.py record            # read evals/script.txt aloud, one sentence at a time
    .venv/bin/python eval.py score             # run every model in models/ on the clips, report WER
    .venv/bin/python eval.py score --clips DIR --models models/ggml-small.en.bin
    .venv/bin/python eval.py score --cleanup   # default whisper model, with and without each AI clean-up model
    .venv/bin/python eval.py score --cleanup --vocab   # ...and each of those with and without vocabulary.txt

record saves evals/clips/NN.wav plus NN.ref.txt (the sentence as it was when recorded).
A script line "what to say => what should be typed" (for self-corrections) shows only the
first part to read and scores against the second.
score prints a table and writes evals/results-YYYYmmdd-HHMMSS.md with every mistake.

WER (word error rate) = (words substituted + deleted + inserted) / words in the reference,
after lowercasing and dropping punctuation. CER (character error rate) is the same over
characters, keeping case, punctuation and number formats. Lower is better; 0% is perfect.
"""

import argparse
import difflib
import glob
import os
import re
import shutil
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
EVALS = os.path.join(HERE, "evals")
SCRIPT = os.path.join(EVALS, "script.txt")
CLIPS = os.path.join(EVALS, "clips")


def read_script(path):
    with open(path) as f:
        return [line.strip() for line in f if line.strip() and not line.lstrip().startswith("#")]


# ---- record ------------------------------------------------------------------

def record(args):
    import ptt  # needs the mic libraries; score doesn't

    sentences = read_script(args.script)
    os.makedirs(args.clips, exist_ok=True)
    device, mic_name, _ = ptt.pick_mic(args.device)
    print(f"Mic: {mic_name}")
    redo = set(args.redo or [])
    todo = [n for n in range(1, len(sentences) + 1)
            if n in redo or not os.path.exists(os.path.join(args.clips, f"{n:02d}.wav"))]
    if not todo:
        print(f"All {len(sentences)} are recorded. Use --redo N to re-record one.")
        return
    print(f"To record: {', '.join(map(str, todo))} of {len(sentences)} (already-recorded ones are skipped; --redo N to redo).")
    print("For each: Enter to start, read it, Enter to stop. s + Enter skips, q + Enter quits.\n")

    for n, line in enumerate(sentences, 1):
        if n not in todo:
            continue
        sentence, _, expected = (part.strip() for part in line.partition("=>"))
        stem = os.path.join(args.clips, f"{n:02d}")
        while True:
            print(f"[{n}/{len(sentences)}] {sentence}")
            cmd = input("  Enter to start › ").strip().lower()
            if cmd == "q":
                break
            if cmd == "s":
                break
            rec = ptt.Recorder(device=device, always_on=False)
            rec.start()
            input("  ● recording… Enter to stop › ")
            audio = rec.stop()
            secs = len(audio) / ptt.SAMPLE_RATE
            if secs < 0.5:
                print("  too short, try again")
                continue
            ptt.write_wav(stem + ".wav", audio)
            with open(stem + ".ref.txt", "w") as f:
                f.write((expected or sentence) + "\n")
            print(f"  saved {secs:.1f}s\n")
            break
        if cmd == "q":
            break
    print(f"Done. Score with: .venv/bin/python eval.py score --clips {os.path.relpath(args.clips, HERE)}")
    if ptt.STUCK_STREAMS:
        os._exit(0)   # a hung CoreAudio stream would also hang the normal exit


# ---- score -------------------------------------------------------------------

def words(text):
    text = text.lower().replace("’", "'")
    text = re.sub(r"(\d),(\d)", r"\1\2", text)                 # 2,500 = 2500
    text = re.sub(r"\b([ap])\.\s?m\b\.?", r"\1m", text)        # p.m. = pm
    text = re.sub(r"[^\w'$%:./-]+", " ", text)      # keep symbols that are part of numbers/times
    text = re.sub(r"(?<!\d)[.:/-]|[.:/-](?!\d)", " ", text)  # ...but drop them as punctuation
    return [w.strip("'") for w in text.split() if w.strip("'")]


def levenshtein(a, b):
    prev = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        cur = [i]
        for j, y in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (x != y)))
        prev = cur
    return prev[-1]


def edit_ops(ref, hyp):
    """Word differences for the report: (errors, list of (op, ref_words, hyp_words))."""
    sm = difflib.SequenceMatcher(a=ref, b=hyp, autojunk=False)
    ops = [(tag, " ".join(ref[i1:i2]), " ".join(hyp[j1:j2]))
           for tag, i1, i2, j1, j2 in sm.get_opcodes() if tag != "equal"]
    return levenshtein(ref, hyp), ops


def chars(text):
    return " ".join(text.replace("’", "'").split())


def score(args):
    from ptt import DEFAULT_MODEL, Vocabulary, transcribe_file

    whisper_bin = shutil.which("whisper-cli") or "/opt/homebrew/bin/whisper-cli"
    all_whisper = sorted(glob.glob(os.path.join(HERE, "models", "ggml-*.bin")), key=os.path.getsize)
    cleanup = args.cleanup is not None
    models = args.models or ([DEFAULT_MODEL] if cleanup else all_whisper)
    clips = sorted(glob.glob(os.path.join(args.clips, "*.wav")))
    clips = [c for c in clips if os.path.exists(c[:-4] + ".ref.txt")]
    if not clips:
        sys.exit(f"No clips with references in {args.clips}. Run: .venv/bin/python eval.py record")
    refs = {c: open(c[:-4] + ".ref.txt").read().strip() for c in clips}

    llms = []
    if cleanup:
        from cleanup import Cleaner, available_models, model_label
        llms = args.cleanup or available_models()
        if not llms:
            sys.exit("No clean-up models in models/llm/")

    print(f"{len(clips)} clips × {len(models)} whisper model(s)" + (f" × {len(llms)} clean-up model(s)" if llms else "") + "\n")
    for m in models:  # warm-up so the first clip isn't charged for GPU setup
        transcribe_file(clips[0], m, whisper_bin, "en")

    results = {}   # label -> (wer, cer, secs, rows)

    def add(label, hyps, secs):
        err = words_total = cerr = chars_total = 0
        rows = []
        for c in clips:
            ref_w, hyp_w = words(refs[c]), words(hyps[c])
            e, ops = edit_ops(ref_w, hyp_w)
            err += e
            words_total += len(ref_w)
            cerr += levenshtein(chars(refs[c]), chars(hyps[c]))
            chars_total += len(chars(refs[c]))
            rows.append((os.path.basename(c), refs[c], hyps[c], e, ops))
        results[label] = (err / words_total, cerr / chars_total, secs, rows)
        print(f"  {label:<52} WER {100 * err / words_total:5.1f}%   CER {100 * cerr / chars_total:5.1f}%   {secs:.2f}s per clip")

    vocabs = [None]
    if args.vocab is not None:
        v = Vocabulary(args.vocab or os.path.join(HERE, "vocabulary.txt")).current()
        if not v.terms:
            sys.exit(f"No terms in {v.path}")
        vocabs.append(v)

    for m in models:
      for vocab in vocabs:
        name = os.path.basename(m)[5:-4] + (" + vocab" if vocab else "")
        prompt = vocab.whisper_prompt() if vocab else None
        hyps, total = {}, 0.0
        for c in clips:
            t = time.monotonic()
            hyps[c] = transcribe_file(c, m, whisper_bin, "en", prompt)
            total += time.monotonic() - t
        whisper_secs = total / len(clips)
        add(name, hyps, whisper_secs)
        for llm in llms:
            cleaner = Cleaner(model=llm, vocabulary=vocab.for_cleaner() if vocab else (),
                              log=lambda msg: print("    " + msg))
            cleaner.start()
            try:
                cleaned, total = {}, 0.0
                for c in clips:
                    cleaned[c], _, secs = cleaner.clean(hyps[c])
                    total += secs
            finally:
                cleaner.stop()
            add(f"{name} + {model_label(llm)}", cleaned, whisper_secs + total / len(clips))

    stamp = time.strftime("%Y%m%d-%H%M%S")
    out = os.path.join(EVALS, f"results-{stamp}.md")
    with open(out, "w") as f:
        f.write(f"# Model comparison {time.strftime('%Y-%m-%d %H:%M')}\n\n")
        f.write(f"{len(clips)} clips from `{os.path.relpath(args.clips, HERE)}`. "
                "WER counts wrong words, ignoring case and punctuation. CER counts wrong characters, "
                "including case, punctuation and number formats. Lower is better. "
                "Seconds include clean-up where used.\n\n")
        f.write("| Model | WER | CER | Seconds per clip |\n|---|---|---|---|\n")
        for label, (wer, cer, secs, _) in results.items():
            f.write(f"| {label} | {100 * wer:.1f}% | {100 * cer:.1f}% | {secs:.2f} |\n")
        for label, (_, _, _, rows) in results.items():
            f.write(f"\n## {label}\n\n")
            wrong = [r for r in rows if r[3] or r[1] != r[2]]
            if not wrong:
                f.write("Exact match on every clip.\n")
            for clip, ref, hyp, err, ops in wrong:
                f.write(f"**{clip}** ({err} word error{'' if err == 1 else 's'})\n\n- Said: {ref}\n- Got: {hyp}\n")
                for tag, r, h in ops:
                    f.write(f"  - {tag}: “{r}” → “{h}”\n" if tag == "replace" else
                            f"  - missed: “{r}”\n" if tag == "delete" else f"  - added: “{h}”\n")
                f.write("\n")
    print(f"\nDetails: {out}")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("record", help="read the script aloud and save clips")
    r.add_argument("--script", default=SCRIPT)
    r.add_argument("--clips", default=CLIPS)
    r.add_argument("--device", default=None, help="mic name substring (default: built-in MacBook mic)")
    r.add_argument("--redo", type=int, nargs="+", metavar="N", help="re-record these numbers")
    s = sub.add_parser("score", help="transcribe the clips with each model and report accuracy")
    s.add_argument("--clips", default=CLIPS)
    s.add_argument("--models", nargs="+", help="whisper model files (default: every models/ggml-*.bin, "
                   "or just the app's default with --cleanup)")
    s.add_argument("--vocab", nargs="?", const="", metavar="FILE",
                   help="also run everything with the vocabulary (default file: vocabulary.txt), to compare")
    s.add_argument("--cleanup", nargs="*", metavar="GGUF",
                   help="also run AI clean-up on the transcripts, with these models (default: every models/llm/*.gguf)")
    args = p.parse_args()
    record(args) if args.cmd == "record" else score(args)


if __name__ == "__main__":
    main()
