#!/usr/bin/env python3
"""Push-to-talk dictation: hold a key or mouse button, speak, release to transcribe.

Runs fully locally with whisper.cpp (whisper-cli), prints the text and pastes it
into whichever app has focus.

    .venv/bin/python ptt.py                # run (hold fn+` to talk)
    .venv/bin/python ptt.py --key f5       # use F5 instead
    .venv/bin/python ptt.py --probe        # print key/mouse codes, to choose triggers
    .venv/bin/python ptt.py --mouse 4      # also trigger on mouse button 4

The menu bar app (menubar.py) runs the same engine with the default settings.
"""

import argparse
import collections
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import wave

import numpy as np
import sounddevice as sd
import Quartz
from AppKit import NSEvent, NSPasteboard, NSPasteboardItem
from pynput import keyboard, mouse

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_MODEL = os.path.join(HERE, "models", "ggml-large-v3-turbo-q5_0.bin")  # best on eval.py: 4.1% WER, ~0.55 s
SAMPLE_RATE = 16000          # what whisper expects
MIN_SECONDS = 0.3            # ignore accidental taps
PREROLL_SECONDS = 0.5        # audio kept from just before the press (always-on mode)
RECORDINGS = os.path.join(HERE, "recordings")
VOCAB_FILE = os.path.join(HERE, "vocabulary.txt")
VOCAB_PROMPT_WORDS = 150     # whisper reads at most ~224 tokens of prompt; stay well under
DEFAULT_TRIGGER = "fn+grave"  # fn + the ` key
V_KEYCODE = 9                # "v" (with Cmd = paste)
PASTE_SETTLE_SECONDS = 0.5   # time the target app gets to read the clipboard before it is restored
NON_SPEECH = re.compile(r"^\s*[\[(][^\])]*[\])]\s*$")  # whisper's [BLANK_AUDIO], (wind blowing), ...
BUILTIN_MIC = "MacBook"      # name match for the built-in mic, preferred when present


class TapListenerMixin:
    """Keeps a reference to the macOS event tap so it can be re-enabled.

    macOS disables an event tap whose callback is slow (or on some user input);
    pynput does not turn it back on, so the trigger would silently stop working.
    """

    def _create_event_tap(self):
        self.tap = super()._create_event_tap()
        return self.tap

    def reenable(self):
        if getattr(self, "tap", None) is not None:
            Quartz.CGEventTapEnable(self.tap, True)
            print("[tap] re-enabled after macOS disabled it", file=sys.stderr, flush=True)


class KeyListener(TapListenerMixin, keyboard.Listener):
    """Keyboard listener that only uses darwin_intercept.

    pynput's own _run looks up the keyboard layout (TSMGetInputSourceProperty) on the
    listener thread. Inside an AppKit app (the menu bar app) macOS only allows that on the
    main thread and kills the process. We read raw keycodes, so the layout isn't needed.
    """

    def _run(self):
        super(keyboard.Listener, self)._run()   # skip keyboard.Listener._run's layout lookup

    def _handle_message(self, *_args):
        pass                                     # everything happens in darwin_intercept


class MouseListener(TapListenerMixin, mouse.Listener):
    """Mouse listener that only sees extra-button presses (wheel click, back, forward, ...).

    pynput's default also taps every mouse move; skipping those keeps a Python callback
    out of the path of normal cursor movement.
    """

    _EVENTS = (Quartz.CGEventMaskBit(Quartz.kCGEventOtherMouseDown)
               | Quartz.CGEventMaskBit(Quartz.kCGEventOtherMouseUp))

    def _handle_message(self, *_args):
        pass                                     # everything happens in darwin_intercept


# Names macOS-style mice usually give the extra buttons. Mice and their apps
# (e.g. Logi Options+) can remap them, so --probe or the menu's Detect is the real answer.
MOUSE_NAMES = {2: "Wheel click", 3: "Back button", 4: "Forward button"}


def mouse_label(btn):
    return MOUSE_NAMES.get(btn, f"Mouse button {btn}")


TAP_DISABLED = (Quartz.kCGEventTapDisabledByTimeout, Quartz.kCGEventTapDisabledByUserInput)


STREAM_CLOSE_TIMEOUT = 2.0
STUCK_STREAMS = []   # streams CoreAudio wouldn't close; kept referenced, never touched again


def close_stream(stream):
    """Stop and close a mic stream without risking a hang.

    CoreAudio can deadlock inside AudioOutputUnitStop (seen in eval.py record after a 30 s clip),
    which would freeze the caller for good. Close on a helper thread; if it hasn't finished in
    STREAM_CLOSE_TIMEOUT, abandon that stream and carry on. The audio is already captured.
    """
    done = threading.Event()

    def work():
        try:
            stream.abort()      # don't wait for buffers to drain
            stream.close()
        except Exception as e:
            log(f"[audio] closing mic: {e}")
        finally:
            done.set()

    threading.Thread(target=work, daemon=True).start()
    if not done.wait(STREAM_CLOSE_TIMEOUT):
        STUCK_STREAMS.append(stream)
        log(f"[audio] mic didn't close within {STREAM_CLOSE_TIMEOUT:.0f} s (CoreAudio hang); abandoned it and carried on")


class Recorder:
    """Captures mono 16 kHz audio between start() and stop().

    always_on keeps the input stream open and remembers the last PREROLL_SECONDS,
    which go in front of each recording. That covers Bluetooth mics (AirPods send
    ~0.8 s of silence after opening) and the moment between pressing and speaking.
    """

    def __init__(self, device=None, always_on=True):
        self.device = device
        self.always_on = always_on
        self.frames = []
        self.preroll = collections.deque()
        self.preroll_len = 0
        self.recording = False
        self.stream = None
        self.lock = threading.Lock()
        if always_on:
            self._open()

    def _callback(self, indata, _frames, _time, status):
        if status:
            print(f"[audio] {status}", file=sys.stderr)
        chunk = indata.copy()
        with self.lock:  # held only briefly by start/stop, so the audio thread never waits long
            if self.recording:
                self.frames.append(chunk)
            elif self.always_on:
                self.preroll.append(chunk)
                self.preroll_len += len(chunk)
                while self.preroll and self.preroll_len - len(self.preroll[0]) >= PREROLL_SECONDS * SAMPLE_RATE:
                    self.preroll_len -= len(self.preroll.popleft())

    def _open(self):
        self.stream = sd.InputStream(
            samplerate=SAMPLE_RATE, channels=1, dtype="int16",
            device=self.device, callback=self._callback,
        )
        self.stream.start()

    def start(self):
        with self.lock:
            if self.recording:
                return False
            self.frames = list(self.preroll)
            self.preroll.clear()
            self.preroll_len = 0
            self.recording = True
        if not self.always_on:
            self._open()
        return True

    def stop(self):
        with self.lock:
            if not self.recording:
                return None
            self.recording = False
            frames, self.frames = self.frames, []
            stream = None if self.always_on else self.stream
            if stream is not None:
                self.stream = None
        if stream is not None:
            close_stream(stream)
        if not frames:
            return np.zeros(0, dtype=np.int16)
        return np.concatenate(frames).reshape(-1)


def write_wav(path, audio):
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(audio.tobytes())


class Vocabulary:
    """Terms from vocabulary.txt: "Term" or "Term: misheard, misheard". Re-read when the file changes."""

    def __init__(self, path=VOCAB_FILE):
        self.path = path
        self.mtime = None
        self.terms = []        # [(term, [misheard forms])]

    def current(self):
        try:
            mtime = os.path.getmtime(self.path)
        except OSError:
            self.terms, self.mtime = [], None
            return self
        if mtime != self.mtime:
            self.mtime = mtime
            terms = []
            with open(self.path) as f:
                for line in f:
                    line = line.split("#", 1)[0].strip()
                    if not line:
                        continue
                    term, _, heard = line.partition(":")
                    terms.append((term.strip(), [h.strip() for h in heard.split(",") if h.strip()]))
            self.terms = [t for t in terms if t[0]]
            log(f"Vocabulary: {len(self.terms)} terms from {os.path.basename(self.path)}")
        return self

    def whisper_prompt(self):
        """Text whisper treats as what came just before: correct spellings bias it toward them.

        Only the terms go in: listing the misheard forms would bias whisper toward those."""
        words, out = 0, []
        for term, _ in self.terms:
            words += len(term.split())
            if words > VOCAB_PROMPT_WORDS:
                break
            out.append(term)
        return (", ".join(out) + ".") if out else None

    def for_cleaner(self):
        return [f"{t} (may be misheard as {', '.join(h)})" if h else t for t, h in self.terms]

    def is_echo(self, text):
        """Whisper sometimes "hears" the prompt itself in near-silence: text made only of vocabulary."""
        vocab = {w.lower() for t, _ in self.terms for w in t.split()}
        heard = [w for w in re.findall(r"[\w'-]+", text.lower())]
        return len(heard) >= 2 and all(w in vocab for w in heard)


TIMESTAMP = re.compile(r"^\[\d\d:\d\d:\d\d\.\d+ --> \d\d:\d\d:\d\d\.\d+\]\s*")


def transcribe_file(path, model, whisper_bin, language, prompt=None):
    # Timestamps stay on and are stripped below: with -nt (no timestamps) whisper decodes each
    # 30 s window as one block and can stop early, losing words near the window's end. That cost
    # 7 words at 27-31 s in two of four long test recordings; with timestamps nothing was lost.
    result = subprocess.run(
        [whisper_bin, "-m", model, "-f", path, "-l", language, "-np"]
        # Past 30 s whisper feeds its own earlier text back in, which can loop ("…on the way to go to
        # leadership on the way to go to…"). Re-sending the vocabulary each window, or no carry-over
        # at all, stopped that in testing on a 78 s dictation.
        + (["--prompt", prompt, "--carry-initial-prompt"] if prompt else ["-mc", "0"]),
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or f"whisper-cli exited {result.returncode}")
    lines = (TIMESTAMP.sub("", line).strip() for line in result.stdout.splitlines())
    return " ".join(line for line in lines if line)


def transcribe(audio, model, whisper_bin, language, prompt=None):
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
        path = f.name
    try:
        write_wav(path, audio)
        return transcribe_file(path, model, whisper_bin, language, prompt)
    finally:
        os.unlink(path)


def clean(text):
    """Drop whisper's non-speech markers such as [BLANK_AUDIO] or (music)."""
    parts = [p for p in re.split(r"(\[[^\]]*\]|\([^)]*\))", text) if p and not NON_SPEECH.match(p)]
    return re.sub(r"\s+", " ", "".join(parts)).strip()


_PASTE_EVENTS = []


def prepare_paste():
    """Build the Cmd+V key events once.

    Creating key events can consult the keyboard layout, which macOS only allows on the
    main thread in an AppKit app, so the menu bar app calls this at startup.
    """
    if not _PASTE_EVENTS:
        src = Quartz.CGEventSourceCreate(Quartz.kCGEventSourceStateHIDSystemState)
        for down in (True, False):
            ev = Quartz.CGEventCreateKeyboardEvent(src, V_KEYCODE, down)
            Quartz.CGEventSetFlags(ev, Quartz.kCGEventFlagMaskCommand)
            _PASTE_EVENTS.append(ev)
    return _PASTE_EVENTS


def paste(text, restore=True):
    """Type text into the focused app: put it on the clipboard, press Cmd+V, restore the clipboard."""
    pb = NSPasteboard.generalPasteboard()
    saved = []
    if restore:
        for item in pb.pasteboardItems() or []:
            copy = NSPasteboardItem.alloc().init()
            for t in item.types():
                data = item.dataForType_(t)
                if data is not None:
                    copy.setData_forType_(data, t)
            saved.append(copy)

    pb.clearContents()
    pb.setString_forType_(text, "public.utf8-plain-text")
    # Ask clipboard managers not to record this temporary write.
    pb.setString_forType_("", "org.nspasteboard.TransientType")

    for ev in prepare_paste():
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, Quartz.CGEventCreateCopy(ev))

    if restore:
        time.sleep(PASTE_SETTLE_SECONDS)
        pb.clearContents()
        if saved:
            pb.writeObjects_(saved)


# ---- Triggers --------------------------------------------------------------

KEY_NAMES = {
    "grave": 50, "`": 50, "space": 49, "tab": 48, "return": 36, "escape": 53, "esc": 53,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97, "f7": 98, "f8": 100,
    "f9": 101, "f10": 109, "f11": 103, "f12": 111, "f13": 105, "f14": 107, "f15": 113,
    "f16": 106, "f17": 64, "f18": 79, "f19": 80, "f20": 90,
}
MOD_FLAGS = {
    "fn": Quartz.kCGEventFlagMaskSecondaryFn,
    "ctrl": Quartz.kCGEventFlagMaskControl,
    "opt": Quartz.kCGEventFlagMaskAlternate, "alt": Quartz.kCGEventFlagMaskAlternate,
    "cmd": Quartz.kCGEventFlagMaskCommand,
    "shift": Quartz.kCGEventFlagMaskShift,
}
ALL_MODS = (Quartz.kCGEventFlagMaskSecondaryFn | Quartz.kCGEventFlagMaskControl
            | Quartz.kCGEventFlagMaskAlternate | Quartz.kCGEventFlagMaskCommand
            | Quartz.kCGEventFlagMaskShift)
# macOS sets the fn flag on these keys by itself, whether or not fn is held.
FN_IMPLICIT = set(range(96, 123)) | {64, 79, 80, 90, 105, 106, 107, 113, 114, 115, 116, 117, 119, 121, 123, 124, 125, 126}


class KeyTrigger:
    """A key plus exact modifiers, e.g. "fn+grave", "ctrl+opt+space", "f5" or "50"."""

    def __init__(self, spec):
        *mods, key = spec.lower().replace(" ", "").split("+")
        if key.isdigit():
            self.keycode = int(key)
        elif key in KEY_NAMES:
            self.keycode = KEY_NAMES[key]
        else:
            raise ValueError(f"Unknown key {key!r} in {spec!r}. Use a name ({', '.join(sorted(KEY_NAMES))}) or a keycode from --probe.")
        self.mods = 0
        for m in mods:
            if m not in MOD_FLAGS:
                raise ValueError(f"Unknown modifier {m!r} in {spec!r}. Use {', '.join(MOD_FLAGS)}.")
            self.mods |= MOD_FLAGS[m]
        self.spec = spec
        self.label = spec.replace("grave", "`")

    def matches(self, keycode, flags):
        if keycode != self.keycode:
            return False
        relevant = ALL_MODS
        if keycode in FN_IMPLICIT and not self.mods & Quartz.kCGEventFlagMaskSecondaryFn:
            relevant &= ~Quartz.kCGEventFlagMaskSecondaryFn
        return (flags & relevant) == self.mods


def describe_mods(flags):
    return "+".join(name for name, bit in MOD_FLAGS.items() if name != "alt" and flags & bit)


# ---- Microphone --------------------------------------------------------------

def pick_mic(wanted):
    """Return (device index, name, is_builtin).

    Matched by name, since indexes shift as headphones and phones connect.
    No device given: the built-in mic if present (lid closed hides it), else the system default.
    """
    inputs = [(i, d["name"]) for i, d in enumerate(sd.query_devices()) if d["max_input_channels"] > 0]
    if wanted is None:
        for i, name in inputs:
            if BUILTIN_MIC.lower() in name.lower():
                return i, name, True
        i = sd.default.device[0]
        if i is None or i < 0:
            raise RuntimeError("No microphone found")
        return i, sd.query_devices(i)["name"], False
    if str(wanted).isdigit():
        i = int(wanted)
        name = sd.query_devices(i)["name"]
        return i, name, BUILTIN_MIC.lower() in name.lower()
    for i, name in inputs:
        if wanted.lower() in name.lower():
            return i, name, BUILTIN_MIC.lower() in name.lower()
    raise RuntimeError(f"No input device matching {wanted!r}. Try --list-devices.")


# ---- Engine ------------------------------------------------------------------

def log(msg):
    print(msg, file=sys.stderr, flush=True)


class Dictation:
    """Push-to-talk engine. start() listens for the triggers; stop() releases mic and listeners.

    state is one of: off, ready, recording, transcribing, error. on_state(state, detail)
    is called from background threads whenever it changes.
    """

    def __init__(self, keys=(DEFAULT_TRIGGER,), mouse_buttons=(), model=DEFAULT_MODEL, language="en",
                 device=None, mic_mode=None, paste=True, keep_clipboard=False, suffix=" ",
                 save=False, on_state=None, on_text=None, watch_mouse=None, cleaner=None,
                 vocabulary=VOCAB_FILE):
        self.triggers = [KeyTrigger(k) for k in keys]
        self.mouse_buttons = set(mouse_buttons)   # can be changed while running
        # Watch the mouse even with no button set, so buttons can be added or detected later.
        self.watch_mouse = bool(mouse_buttons) if watch_mouse is None else watch_mouse
        self.on_mouse_detect = None                # set to a callback to learn the next extra button
        self.cleaner = cleaner                     # cleanup.Cleaner, or None for raw whisper text
        self.vocabulary = Vocabulary(vocabulary) if vocabulary else None
        self.model, self.language, self.device, self.mic_mode = model, language, device, mic_mode
        self.do_paste, self.keep_clipboard, self.suffix, self.save = paste, keep_clipboard, suffix, save
        self.on_state = on_state or (lambda state, detail: None)
        self.on_text = on_text or (lambda text: print(text, flush=True))
        self.state, self.detail = "off", ""
        self.rec = None
        self.listeners = {}
        self.jobs = queue.Queue()      # audio waiting for whisper
        self.control = queue.Queue()   # "start"/"stop" from the event taps
        self.active_key = None         # keycode of the held trigger key
        self.active_mods = 0
        self.running = False
        threading.Thread(target=self._controller, daemon=True).start()
        threading.Thread(target=self._worker, daemon=True).start()

    @property
    def trigger_label(self):
        return " or ".join([t.label for t in self.triggers] + [mouse_label(b) for b in sorted(self.mouse_buttons)])

    def _set(self, state, detail=""):
        self.state, self.detail = state, detail
        self.on_state(state, detail)

    # -- lifecycle

    def start(self):
        if self.running:
            return
        self.whisper_bin = shutil.which("whisper-cli") or (
            "/opt/homebrew/bin/whisper-cli" if os.path.exists("/opt/homebrew/bin/whisper-cli") else None)
        if not self.whisper_bin:
            raise RuntimeError("whisper-cli not found. Install with: brew install whisper-cpp")
        if not os.path.exists(self.model):
            raise RuntimeError(f"Model not found: {self.model}")
        device, self.mic_name, builtin = pick_mic(self.device)
        # The built-in mic is live at once, so it can open per press. Others (Bluetooth
        # especially) stay open with a pre-roll so the first word isn't clipped.
        always_on = self.mic_mode == "always-on" or (self.mic_mode != "on-demand" and not builtin)
        self.mic_desc = f"{self.mic_name} ({'always on, 0.5 s pre-roll' if always_on else 'opens while held'})"
        self.rec = Recorder(device=device, always_on=always_on)

        kl = self.listeners["key"] = KeyListener(darwin_intercept=self._key_intercept)
        kl.start()
        kl.wait()
        if getattr(kl, "tap", None) is None:
            self.stop()
            raise RuntimeError("Can't watch the keyboard: grant Accessibility and Input Monitoring "
                               "in System Settings → Privacy & Security, then turn it on again.")
        if self.watch_mouse:
            ml = self.listeners["mouse"] = MouseListener(darwin_intercept=self._mouse_intercept)
            ml.start()
            ml.wait()
        self.running = True
        self._set("ready")

    def stop(self):
        self.running = False
        for l in self.listeners.values():
            l.stop()
        self.listeners = {}
        self.active_key = None
        if self.rec is not None:
            self.rec.stop()
            if self.rec.stream is not None:
                close_stream(self.rec.stream)
            self.rec = None
        self._set("off")

    # -- event taps (must return fast, or macOS disables them)

    def _key_intercept(self, event_type, event):
        if event_type in TAP_DISABLED:
            self.listeners["key"].reenable()
            return event
        if event_type == Quartz.kCGEventFlagsChanged:
            if self.active_key is not None and self.active_mods:
                flags = Quartz.CGEventGetFlags(event)
                if (flags & self.active_mods) != self.active_mods:   # a trigger modifier was let go
                    self.active_mods = 0
                    self.control.put("stop")
            return event
        if event_type not in (Quartz.kCGEventKeyDown, Quartz.kCGEventKeyUp):
            return event
        code = Quartz.CGEventGetIntegerValueField(event, Quartz.kCGKeyboardEventKeycode)
        if event_type == Quartz.kCGEventKeyUp:
            if code == self.active_key:
                self.active_key = None
                self.control.put("stop")
                return None
            return event
        if code == self.active_key:                     # auto-repeat while held
            return None
        flags = Quartz.CGEventGetFlags(event)
        for t in self.triggers:
            if t.matches(code, flags):
                self.active_key, self.active_mods = code, t.mods
                self.control.put("start")
                return None                             # swallow, so nothing is typed
        return event

    def _mouse_intercept(self, event_type, event):
        if event_type in TAP_DISABLED:
            self.listeners["mouse"].reenable()
            return event
        if event_type in (Quartz.kCGEventOtherMouseDown, Quartz.kCGEventOtherMouseUp):
            btn = Quartz.CGEventGetIntegerValueField(event, Quartz.kCGMouseEventButtonNumber)
            detect = self.on_mouse_detect
            if detect is not None:
                if event_type == Quartz.kCGEventOtherMouseDown:
                    self.detecting_button = btn
                    self.on_mouse_detect = None
                    detect(btn)
                return None                      # swallow the press being detected
            if getattr(self, "detecting_button", None) == btn:
                self.detecting_button = None     # its release, after detection
                return None
            if btn in self.mouse_buttons:
                self.control.put("start" if event_type == Quartz.kCGEventOtherMouseDown else "stop")
                return None
        return event

    # -- background threads

    def _controller(self):
        while True:
            cmd = self.control.get()
            try:
                rec = self.rec
                if rec is None or not self.running:
                    continue
                if cmd == "start":
                    if rec.start():
                        self._set("recording")
                        log("● recording…")
                    continue
                audio = rec.stop()
                if audio is None:
                    continue
                if len(audio) / SAMPLE_RATE < MIN_SECONDS:
                    log("  (too short, ignored)")
                    self._set("ready")
                    continue
                self._set("transcribing")
                self.jobs.put(audio)
            except Exception as e:
                log(f"[error] {e}")
                self._set("error", str(e))

    def _worker(self):
        while True:
            audio = self.jobs.get()
            t0 = time.monotonic()
            try:
                vocab = self.vocabulary.current() if self.vocabulary else None
                prompt = vocab.whisper_prompt() if vocab else None
                text = clean(transcribe(audio, self.model, self.whisper_bin, self.language, prompt))
                whisper_secs = time.monotonic() - t0
                if vocab and vocab.is_echo(text):
                    log(f"  (only vocabulary words, probably not speech: {text!r})")
                    text = ""
                cleaner = self.cleaner
                if cleaner is not None:
                    cleaner.vocabulary = vocab.for_cleaner() if vocab else []
                if text and cleaner is not None:
                    raw = text
                    text, changed, secs = cleaner.clean(raw)
                    if changed:
                        log(f"  raw: {raw}")
                    log(f"  ({len(audio) / SAMPLE_RATE:.1f}s audio → whisper {whisper_secs:.2f}s"
                        + (f", clean-up {secs:.2f}s)" if cleaner.ready else ", clean-up not loaded yet)"))
                else:
                    log(f"  ({len(audio) / SAMPLE_RATE:.1f}s audio → {whisper_secs:.2f}s)")
                if not text:
                    log("  (no speech)")
                else:
                    self.on_text(text)
                    if self.do_paste:
                        paste(text + self.suffix, restore=not self.keep_clipboard)
                    if self.save:
                        os.makedirs(RECORDINGS, exist_ok=True)
                        stem = os.path.join(RECORDINGS, time.strftime("%Y%m%d-%H%M%S"))
                        write_wav(stem + ".wav", audio)
                        with open(stem + ".txt", "w") as f:
                            f.write(text + "\n")
            except Exception as e:  # keep running after a bad transcription
                log(f"[error] {e}")
            if self.running and self.state == "transcribing" and self.jobs.empty():
                self._set("ready")


# ---- CLI ---------------------------------------------------------------------

def probe():
    """Print what each key and mouse button sends, to pick a trigger."""

    def key_intercept(event_type, event):
        if event_type == Quartz.kCGEventKeyDown:
            code = Quartz.CGEventGetIntegerValueField(event, Quartz.kCGKeyboardEventKeycode)
            flags = Quartz.CGEventGetFlags(event)
            if code in FN_IMPLICIT:
                flags &= ~Quartz.kCGEventFlagMaskSecondaryFn
            name = next((n for n, c in KEY_NAMES.items() if c == code and len(n) > 1), str(code))
            spec = "+".join(filter(None, [describe_mods(flags), name]))
            print(f"key down: keycode {code}, modifiers [{describe_mods(flags) or 'none'}]   → use --key {spec}", flush=True)
        elif event_type == Quartz.NSSystemDefined:
            ns = NSEvent.eventWithCGEvent_(event)
            if ns.subtype() == 8:
                data = ns.data1()
                if ((data & 0xFF00) >> 8) == 0xA:
                    print(f"media/system key: id {(data & 0xFFFF0000) >> 16} "
                          "(not usable as trigger; enable 'Use F1, F2, etc. keys as standard function keys' or hold fn)",
                          flush=True)
        return event

    def mouse_intercept(event_type, event):
        if event_type in (Quartz.kCGEventLeftMouseDown, Quartz.kCGEventRightMouseDown, Quartz.kCGEventOtherMouseDown):
            btn = Quartz.CGEventGetIntegerValueField(event, Quartz.kCGMouseEventButtonNumber)
            hint = f" ({mouse_label(btn)})   → use --mouse {btn}" if btn >= 2 else "   (left/right: don't use)"
            print(f"mouse down: button {btn}{hint}", flush=True)
        return event

    keyboard.Listener(darwin_intercept=key_intercept).start()
    ml = mouse.Listener(darwin_intercept=mouse_intercept)
    ml.start()
    print("Probe mode: press keys / mouse buttons. Ctrl+C to quit.", flush=True)
    try:
        ml.join()
    except KeyboardInterrupt:
        pass


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--key", action="append",
                   help=f"trigger key, e.g. {DEFAULT_TRIGGER}, f5, ctrl+opt+space or a keycode (default {DEFAULT_TRIGGER}); repeatable")
    p.add_argument("--mouse", type=int, action="append", default=[], help="trigger mouse button number (e.g. 3 or 4); repeatable")
    p.add_argument("--model", default=DEFAULT_MODEL, help="path to a ggml whisper model")
    p.add_argument("--language", default="en")
    p.add_argument("--device", default=None,
                   help="input device name substring or index (see --list-devices); default: built-in MacBook mic")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--on-demand", action="store_true",
                      help="open the mic only while the trigger is held (default for the built-in mic; "
                           "Bluetooth mics clip the first ~0.8 s)")
    mode.add_argument("--always-on", action="store_true",
                      help="keep the mic open with a 0.5 s pre-roll (default for other mics; "
                           "mic indicator stays on, AirPods drop to call-quality audio)")
    p.add_argument("--no-paste", action="store_true", help="only print; don't type into the focused app")
    p.add_argument("--keep-clipboard", action="store_true", help="leave the transcript on the clipboard instead of restoring it")
    p.add_argument("--suffix", default=" ", help="appended to each pasted transcript (default: a space, so dictations join up)")
    p.add_argument("--vocab", default=VOCAB_FILE, help="vocabulary file (default: vocabulary.txt)")
    p.add_argument("--no-vocab", action="store_true", help="don't use a vocabulary file")
    p.add_argument("--save", action="store_true", help="keep each clip and its transcript in recordings/")
    p.add_argument("--list-devices", action="store_true")
    p.add_argument("--probe", action="store_true", help="print key and mouse codes instead of dictating")
    args = p.parse_args()

    if args.list_devices:
        print(sd.query_devices())
        return
    if args.probe:
        probe()
        return
    try:
        d = Dictation(
            keys=args.key or [DEFAULT_TRIGGER], mouse_buttons=args.mouse, model=args.model,
            language=args.language, device=args.device,
            mic_mode="on-demand" if args.on_demand else "always-on" if args.always_on else None,
            paste=not args.no_paste, keep_clipboard=args.keep_clipboard, suffix=args.suffix, save=args.save,
            vocabulary=None if args.no_vocab else args.vocab,
        )
        d.start()
    except (RuntimeError, ValueError) as e:
        sys.exit(str(e))
    log(f"Mic: {d.mic_desc}")
    log(f"Ready. Hold {d.trigger_label} to talk. Ctrl+C to quit.")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        d.stop()


if __name__ == "__main__":
    main()
