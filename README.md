# ptt-dictate

Hold a key or mouse button, speak, release: whisper.cpp transcribes locally and types the text into whichever app has focus.

## Setup

On a new Mac (needs Homebrew):

```bash
./setup.sh
```

It installs whisper.cpp and llama.cpp, creates `.venv`, downloads the default models into `models/` (not in git), and builds the app. Settings (`config.json`), the log, recordings and test clips also stay out of git.

## Menu bar app

```bash
./make_app.sh
```

builds `~/Applications/PTT Dictate.app`. Open it from Spotlight or Finder; it lives in the menu bar (no Dock icon):

| Icon | Meaning |
|---|---|
| mic with slash | Off |
| mic | On, waiting for fn+` |
| red mic | Recording |
| waveform | Transcribing |
| warning triangle | Error (the menu says what) |

Click it for **Turn On / Turn Off**, **Mouse Trigger**, **AI Clean-up**, **Edit Vocabulary…**, **Open Log** and **Quit PTT Dictate**.

**Mouse Trigger** adds a mouse button you hold to talk, alongside fn+`: pick Wheel click, Back or Forward, or choose **Detect** and press the button you want. The choice is saved in `config.json`. The chosen button no longer does its normal job (e.g. wheel click won't open links in new tabs). If Logi Options+ has remapped a button to a keystroke or gesture, it won't reach PTT Dictate as a mouse button; set it back to a plain mouse button (e.g. "Middle button") in Options+ first. To start it at login, add it in System Settings → General → Login Items.

The app runs `menubar.py` from this folder, so Python changes take effect on the next launch with no rebuild. Rebuild (`./make_app.sh`) only if you move the folder; macOS then asks for its permissions again.

## AI clean-up

After whisper transcribes, a small local model (default Qwen3 4B, run by llama.cpp's `llama-server`) tidies the text before it's pasted: punctuation, spoken punctuation ("comma", "question mark", "new paragraph"), number and time formats, filler words, and obvious mis-hearings such as "spend" for "spent". It's told never to answer or act on what you dictate, and if its output looks like anything more than a clean-up (much longer or shorter, new line breaks), or takes over 4 seconds, the raw text is pasted instead. It adds about 0.2 s for a sentence and roughly 1 s per 100 words for long dictations (the time limit grows with length). Line breaks are only added when you say "new line" or "new paragraph".

Pick the model, or Off, under **AI Clean-up** in the menu. Models live in `models/llm/`; the server starts with the app, stops when it's turned off, and the log shows the raw text whenever clean-up changed it. Try it from a terminal with `.venv/bin/python cleanup.py "um so we spend like 2500 dollars"`.

## Vocabulary

**Edit Vocabulary…** in the menu opens `vocabulary.txt` (kept out of git; `vocabulary.example.txt` is the template). One name or term per line, spelled how you want it typed, optionally followed by what it gets misheard as:

```
Genpact
Jira: Giro, Jirra
```

The AI clean-up gets the whole list and fixes near-misses: in testing, "Corvex" and "Tandiwe" became "Quorvex" and "Thandiwe" once they were listed, so keep AI clean-up on for the vocabulary to work. Whisper also gets the terms (not the misheard forms) as a hint, but that made no measurable difference to its spelling. Saved changes apply to the next dictation. Keep it to a few dozen terms: whisper only reads about the first 150 words, and if a recording has almost no speech it can "hear" the list itself, so a transcript made only of vocabulary words is dropped.

## Run from a terminal

```bash
cd ~/Documents/GitHub/ptt-dictate && .venv/bin/python ptt.py
```

Click into any text field (Mail, Slack, a browser, Notes) and hold **fn+`** to dictate. The text is pasted at the cursor: it goes on the clipboard, the script presses Cmd+V, and your previous clipboard is put back half a second later. Each paste ends with a space, so consecutive dictations join up.

Options:

- `--no-paste` only prints the text.
- `--keep-clipboard` leaves the transcript on the clipboard instead of restoring it.
- `--suffix ""` drops the trailing space (or `--suffix $'\n'` for a new line).
- `--probe` prints the code each key and mouse button sends, so you can pick triggers.
- `--key f5` changes the trigger. Accepts combinations like `fn+grave` (the default), `ctrl+opt+space`, or a keycode from `--probe`. Modifiers must match exactly, so plain ` still types. Repeatable.
- `--mouse 3` adds a mouse button trigger (3 and 4 are usually side buttons). Repeatable.
- `--device airpods` picks a mic by name (or index). `--list-devices` lists them.
- `--save` keeps each clip and transcript in `recordings/`; `compare.py` runs every model in `models/` over them.
- `--model PATH` uses another ggml model.

## Microphone

By default it uses the built-in MacBook mic and opens it only while the trigger is held: it is live within ~0.1 s, the mic indicator is off when idle, and AirPods keep full-quality audio.

Any other mic (or the default mic, when the lid is closed and the built-in one is off) stays open with a 0.5 s pre-roll, because Bluetooth mics send ~0.8 s of silence after opening and would clip the first word. Override with `--on-demand` or `--always-on`.

The trigger key or button is swallowed, so it doesn't also reach the focused app.

## macOS permissions

Whatever runs it needs these: **PTT Dictate** for the menu bar app, or your terminal app for `ptt.py`.

- **Microphone**
- **Input Monitoring** and **Accessibility** (System Settings → Privacy & Security), for the key and mouse listener and for pressing Cmd+V

After granting them, choose Turn On in the menu (or restart the terminal).

Password fields use Secure Input, which blocks both the listener and the paste; that's intended.

## Using F5 instead

On a Mac keyboard F5 is the Dictation (microphone) key and sends a system event, not F5. To use `--key f5`, hold **fn** or turn on System Settings → Keyboard → Keyboard Shortcuts → Function Keys → "Use F1, F2, etc. keys as standard function keys". `--probe` shows what a key sends.

## Testing accuracy

1. Edit [evals/script.txt](evals/script.txt) if you like: one sentence per line, ideally the names, jargon and kinds of message you really dictate.
2. Record yourself reading it (Enter to start and stop each sentence; it saves `evals/clips/`):

   ```bash
   .venv/bin/python eval.py record
   ```

3. Score:

   ```bash
   .venv/bin/python eval.py score                    # every whisper model
   .venv/bin/python eval.py score --cleanup          # the default whisper model, raw and with each AI clean-up model
   .venv/bin/python eval.py score --cleanup --vocab  # ...each with and without vocabulary.txt
   ```

It prints each setup's word error rate (WER: words wrong, missing or added, ignoring case and punctuation), character error rate (CER: also counts case, punctuation and number formats) and time per clip, and writes `evals/results-<time>.md` listing every mistake. To judge the vocabulary fairly, test it on sentences you didn't build it from.

## Models

`models/` holds three whisper models. The default is `ggml-large-v3-turbo-q5_0.bin`, chosen with `eval.py` on my own voice:

| Model | Word errors | Seconds per clip |
|---|---|---|
| large-v3-turbo-q5_0 (default) | 4.1% | 0.54 |
| small.en | 5.4% | 0.47 |
| base.en | 9.5% | 0.35 |

Pass `--model models/ggml-small.en.bin` to use another from the terminal, or change `DEFAULT_MODEL` in `ptt.py` for the app.
