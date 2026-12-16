# PTT Dictate

Push-to-talk dictation for macOS that runs entirely on your Mac. Hold a key (fn+`) or a mouse button, speak, and let go: your words are transcribed and typed into whatever app has the cursor (email, Slack, a doc, a browser, a prompt for Claude).

It's for switching from typing to talking anywhere, without turning on macOS Dictation and without sending audio to a cloud service.

- **Private:** speech recognition ([whisper.cpp](https://github.com/ggml-org/whisper.cpp)) and the optional AI clean-up ([llama.cpp](https://github.com/ggml-org/llama.cpp) with Qwen3 4B) both run locally. Nothing leaves the Mac, and the app keeps no record of what you say unless you turn on its [debug log](#debug-log).
- **Fast:** a sentence is typed in under a second after you let go; a minute of speech takes about 3 seconds.
- **Tidy:** the AI clean-up fixes punctuation, numbers ("2500 dollars" → $2,500), filler words and names from your vocabulary list, and understands "comma", "new paragraph" and "scratch that".
- **Unobtrusive:** it lives in the menu bar, the mic is only open while you hold the trigger, your clipboard is restored after each paste, and the Mac's sound is muted while you talk (so music isn't transcribed) and comes back when you let go.

## What you need

- A Mac with **Apple Silicon** (M1 or later). Intel Macs aren't supported.
- **16 GB of memory or more** for the AI clean-up. On smaller Macs setup skips it, and dictation works without it.
- About **7 GB of free disk space** (2 GB without the clean-up).
- **[Homebrew](https://brew.sh)**. Installing it also installs Apple's command-line tools, which setup needs.

## Setup

1. **Get the code:**

   ```bash
   git clone https://github.com/andrew-bacon-genpact/ptt-dictate.git
   cd ptt-dictate
   ```

2. **Run setup.** It checks your Mac, installs whisper.cpp, llama.cpp and Python 3.14 with Homebrew, downloads the models (about 4.5 GB), and builds the app. Allow 5–15 minutes, mostly downloading. It's safe to run again if it stops partway.

   ```bash
   ./setup.sh
   ```

   `./setup.sh --no-cleanup` skips the AI clean-up model; `./setup.sh --with-cleanup` downloads it even on a Mac with less than 16 GB.

3. **Open PTT Dictate** from Spotlight or `~/Applications`. It appears in the menu bar as a mic icon, not in the Dock.

4. **Grant permissions.** In System Settings → Privacy & Security, turn on PTT Dictate under **Accessibility** and **Input Monitoring** (it listens for the trigger and presses Cmd+V to paste). Then choose **Turn On** from its menu.

5. **Try it.** Click into any text field, hold **fn+`** (the key left of 1), say something, and let go. Allow the microphone the first time.

6. **Optional:**
   - **Edit Vocabulary…** in the menu: add names and jargon you use, so they're spelled right.
   - **Mouse Trigger** in the menu: use a mouse button (such as wheel click) as well as fn+`.
   - **Start at login:** add `~/Applications/PTT Dictate.app` in System Settings → General → Login Items (in the file picker, press ⌘⇧G and type `~/Applications`).

If dictation doesn't start, the menu shows what's wrong; for more detail, turn on the [debug log](#debug-log). Each Mac builds and signs its own copy of the app, so the permissions belong to that Mac's build.

## Updating

From the `ptt-dictate` folder:

```bash
git pull
./setup.sh
```

Then choose **Quit PTT Dictate** from its menu and open it again. Your settings, vocabulary, downloaded models and macOS permissions are kept.

## Using it

- **Hold fn+`** (or your mouse button), speak, release. Short pauses are fine; keep holding until you've finished.
- **Say punctuation** if you want it exactly: "comma", "period", "question mark", "new line", "new paragraph". Otherwise the clean-up punctuates for you.
- **Say "scratch that"** to correct yourself: "Let's meet Tuesday, scratch that, Wednesday" types "Let's meet Wednesday."
- **It won't act on what you say.** "Write me an email to Sam" is typed as words, not answered.
- **Password fields** block dictation (macOS Secure Input). That's intended.

## Menu bar app

Setup builds `~/Applications/PTT Dictate.app` (`./make_app.sh` rebuilds it). It lives in the menu bar:

| Icon | Meaning |
|---|---|
| mic with slash | Off |
| mic | On, waiting for fn+` |
| red mic | Recording |
| waveform | Transcribing |
| warning triangle | Error (the menu says what) |

Click it for **Turn On / Turn Off**, **Mouse Trigger**, **AI Clean-up**, **Mute Sound While Talking**, **Edit Vocabulary…**, **Edit Settings…** (`config.json`; restart the app after saving), **Log for Debugging**, **Open Log** and **Quit PTT Dictate**.

**Mouse Trigger** adds a mouse button you hold to talk, alongside fn+`: pick Wheel click, Back or Forward, or choose **Detect** and press the button you want. The choice is saved in `config.json`. The chosen button no longer does its normal job (e.g. wheel click won't open links in new tabs). If Logi Options+ has remapped a button to a keystroke or gesture, it won't reach PTT Dictate as a mouse button; set it back to a plain mouse button (e.g. "Middle button") in Options+ first.

The app runs `menubar.py` from this folder, so Python changes take effect on the next launch with no rebuild. Rebuild (`./make_app.sh`) only after moving the folder or changing `app/launcher.c`. It's signed with a local certificate from `./make_signing_cert.sh` (kept in `~/.ptt-dictate-signing/`, its own keychain, not your login keychain), so rebuilds keep the app's macOS permissions; without that certificate it's signed ad hoc and every rebuild needs the permissions granted again.

**Mute Sound While Talking** (on by default) mutes the Mac's sound output the moment you press the trigger and unmutes it when you let go, so music or a video playing through the speakers isn't picked up. If the Mac was already muted, it stays muted. It mutes whatever the sound is playing through, headphones included; untick it if you'd rather keep listening while you dictate on headphones. A few outputs (some HDMI displays) have no mute control; sound keeps playing on those. `python mute.py` shows the current output and whether it can be muted.

### Debug log

Off by default: the app keeps nothing you dictate (each recording is a temporary file, deleted once it's transcribed). If something goes wrong, tick **Log for Debugging** in the menu, make the problem happen again, then choose **Open Log**. Untick it when you're done.

While it's on, `ptt.log` in this folder records timings, errors and **the full text of everything you dictate**. It stays on your Mac, but read it before sending it to anyone. Unticking stops the logging and leaves the file there; delete it if you don't want to keep it.

If the app won't open at all, quit any running copy and run `.venv/bin/python menubar.py` from this folder: errors print in the terminal.

## AI clean-up

After whisper transcribes, a small local model (default Qwen3 4B, run by llama.cpp's `llama-server`) tidies the text before it's pasted: punctuation, spoken punctuation ("comma", "question mark", "new paragraph"), number and time formats, filler words, and obvious mis-hearings such as "spend" for "spent". It's told never to answer or act on what you dictate, and if its output looks like anything more than a clean-up (much longer or shorter, code, mostly words you didn't say, a question turned into a statement), or takes over 4 seconds, the raw text is pasted instead. It adds about 0.2 s for a sentence and roughly 1 s per 100 words for long dictations (the time limit grows with length). Line breaks are only added when you say "new line" or "new paragraph".

Pick the model, or Off, under **AI Clean-up** in the menu. Models live in `models/llm/`; the server starts with the app, stops when it's turned off, and the [debug log](#debug-log), when on, shows the raw text whenever clean-up changed it. Try it from a terminal with `.venv/bin/python cleanup.py "um so we spend like 2500 dollars"`.

### Self-corrections

Say **"scratch that"** to correct yourself mid-dictation; the clean-up types only what you meant:

| You say | It types |
|---|---|
| Let's meet Tuesday, scratch that, Wednesday at 10:30 | Let's meet Wednesday at 10:30. |
| We should move the launch to May. Scratch that. Let's keep it in April. | Let's keep it in April. |
| Please review the deck by Monday. Also update the colors. Scratch that. | Please review the deck by Monday. |

Inside a sentence it replaces the word or phrase just before it; after a full sentence it cancels that sentence; at the end it cancels the last sentence. Only the exact keyword triggers it ("no wait", "sorry, I mean" stay as you said them), and only then may the result be much shorter than what you said. Change the keyword, or set it to `""` to turn this off, with `correction_keyword` under **Edit Settings…**; the AI Clean-up menu shows the current one. Needs AI clean-up on.

## Vocabulary

**Edit Vocabulary…** in the menu opens `vocabulary.txt` (kept out of git; `vocabulary.example.txt` is the template). One name or term per line, spelled how you want it typed, optionally followed by what it gets misheard as:

```
Genpact
Jira: Giro, Jirra
```

The AI clean-up gets the whole list and fixes near-misses: in testing, "Corvex" and "Tandiwe" became "Quorvex" and "Thandiwe" once they were listed, so keep AI clean-up on for the vocabulary to work. Whisper also gets the terms (not the misheard forms) as a hint, but that made no measurable difference to its spelling. Saved changes apply to the next dictation. Keep it to a few dozen terms: whisper only reads about the first 150 words, and if a recording has almost no speech it can "hear" the list itself, so a transcript made only of vocabulary words is dropped.

## Run from a terminal

```bash
.venv/bin/python ptt.py      # from the repo folder
```

Click into any text field (Mail, Slack, a browser, Notes) and hold **fn+`** to dictate. The text is pasted at the cursor: it goes on the clipboard, the script presses Cmd+V, and your previous clipboard is put back half a second later. Each paste ends with a space, so consecutive dictations join up.

Options:

- `--no-paste` only prints the text.
- `--no-mute` leaves the Mac's sound playing while you talk.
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

To test self-corrections, record [evals/corrections.txt](evals/corrections.txt): each line is "what to say => what should be typed", and the recorder only shows the first part.

```bash
.venv/bin/python eval.py record --script evals/corrections.txt --clips evals/clips-corrections
.venv/bin/python eval.py score --clips evals/clips-corrections --cleanup
```

It prints each setup's word error rate (WER: words wrong, missing or added, ignoring case and punctuation), character error rate (CER: also counts case, punctuation and number formats) and time per clip, and writes `evals/results-<time>.md` listing every mistake. To judge the vocabulary fairly, test it on sentences you didn't build it from.

## Models

Setup downloads one whisper model, `ggml-large-v3-turbo-q5_0.bin`, chosen with `eval.py` on one person's voice:

| Model | Word errors | Seconds per clip |
|---|---|---|
| large-v3-turbo-q5_0 (default) | 4.1% | 0.54 |
| small.en | 5.4% | 0.47 |
| base.en | 9.5% | 0.35 |

The smaller ones are faster and use less memory. To try one, download it into `models/`:

```bash
curl -L -o models/ggml-small.en.bin https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-small.en.bin
```

then pass `--model models/ggml-small.en.bin` from the terminal, or change `DEFAULT_MODEL` in `ptt.py` for the app.

The AI clean-up uses Qwen3 4B (4 GB, about 5 GB of memory while the app is on). Any instruct model in GGUF format placed in `models/llm/` appears under **AI Clean-up** in the menu; Qwen3 30B-A3B was slightly more accurate in testing but needs about 19 GB of memory.

## Files

| | |
|---|---|
| `setup.sh` | One-time setup |
| `menubar.py` | The menu bar app |
| `ptt.py` | Transcription, triggers and pasting (also runs on its own from a terminal) |
| `mic.py` | Microphone capture, in a helper process that's restarted if macOS's audio system hangs |
| `mute.py` | Muting the sound while you talk |
| `cleanup.py` | AI clean-up |
| `eval.py`, `evals/` | Accuracy tests on your own voice |
| `make_app.sh`, `app/launcher.c`, `make_signing_cert.sh` | Build and sign the app |

Kept out of git: `models/`, `.venv/`, `config.json` (settings), `vocabulary.txt`, `ptt.log` (the debug log), recordings and test clips.
