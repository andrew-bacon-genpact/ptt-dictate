#!/usr/bin/env python3
"""Menu bar app for ptt-dictate: shows whether dictation is on, and turns it on/off.

Icon: mic.slash = off, mic = ready, red mic.fill = recording, waveform = transcribing.
Launched by "PTT Dictate.app" (see make_app.sh). Nothing is logged unless "Log for Debugging"
is ticked in the menu; then messages, including dictated text, go to ptt.log beside this file.
"""

import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time

import rumps
from AppKit import NSColor, NSImage
from ApplicationServices import AXIsProcessTrustedWithOptions, kAXTrustedCheckOptionPrompt

import cleanup
import ptt

LOG = os.path.join(ptt.HERE, "ptt.log")
CONFIG = os.path.join(ptt.HERE, "config.json")


def load_config():
    try:
        with open(CONFIG) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_config(cfg):
    with open(CONFIG, "w") as f:
        json.dump(cfg, f, indent=2)


class DebugLog:
    """Stands in for stdout/stderr: appends to ptt.log while on, discards everything while off."""

    def __init__(self):
        self.file = None
        self.lock = threading.RLock()   # engine threads write while the menu switches it

    def set(self, on):
        with self.lock:
            if on and self.file is None:
                self.file = open(LOG, "a", buffering=1, opener=lambda p, flags: os.open(p, flags, 0o600))
            elif not on and self.file is not None:
                self.file.close()
                self.file = None

    def write(self, s):
        with self.lock:
            if self.file is not None:
                self.file.write(s)
        return len(s)

    def flush(self):
        pass   # line-buffered

    def isatty(self):
        return False


DEBUG_LOG = DebugLog()


ICONS = {
    "off": ("mic.slash", None),
    "ready": ("mic", None),
    "recording": ("mic.fill", NSColor.systemRedColor),
    "transcribing": ("waveform", None),
    "error": ("exclamationmark.triangle", NSColor.systemOrangeColor),
}


class DictationApp(rumps.App):
    def __init__(self):
        super().__init__("PTT Dictate", title=None, quit_button="Quit PTT Dictate")
        self.config = load_config()
        if "correction_keyword" not in self.config:   # written out so it's visible and editable
            self.config["correction_keyword"] = cleanup.DEFAULT_CORRECTION_KEYWORD
            save_config(self.config)
        button = self.config.get("mouse_button")
        self.engine = ptt.Dictation(on_text=lambda text: ptt.log(f"→ {text}"),
                                    mouse_buttons=[button] if button else [], watch_mouse=True,
                                    mute_output=self.config.get("mute_while_talking", True))
        self.mute_item = rumps.MenuItem("Mute Sound While Talking", callback=self.toggle_mute)
        self.mute_item.state = int(self.engine.mute_output)
        self.log_item = rumps.MenuItem("Log for Debugging (saves what you say)", callback=self.toggle_log)
        self.open_log_item = rumps.MenuItem("Open Log")
        self.show_log_state()
        self.status_item = rumps.MenuItem("Off")
        self.toggle_item = rumps.MenuItem("Turn On", callback=self.toggle)
        self.mouse_menu = rumps.MenuItem("Mouse Trigger")
        self.cleanup_menu = rumps.MenuItem("AI Clean-up")
        self.detected = None       # button number from the tap thread, applied on the main thread
        self.cleaner = None
        self.cleanup_error = ""
        self.menu = [self.status_item, self.toggle_item, self.mouse_menu, self.cleanup_menu, self.mute_item,
                     rumps.MenuItem("Edit Vocabulary…", callback=self.edit_vocabulary),
                     rumps.MenuItem("Edit Settings…", callback=self.edit_settings), None,
                     self.log_item, self.open_log_item]
        self.shown = None
        self.error = ""
        self.toggle_requested = False
        ptt.prepare_paste()   # on the main thread; see prepare_paste
        # `pkill -USR1 -f menubar.py` toggles on/off, e.g. from a shortcut or script.
        signal.signal(signal.SIGUSR1, lambda *_: setattr(self, "toggle_requested", True))
        # Never leave the clean-up model's server running (and holding memory) after we exit.
        rumps.events.before_quit.register(self.stop_cleanup)
        signal.signal(signal.SIGTERM, lambda *_: (self.stop_cleanup(), os._exit(0)))
        # The engine changes state on background threads; AppKit must be updated on the main one.
        rumps.Timer(self.refresh, 0.1).start()
        self.build_mouse_menu()
        self.build_cleanup_menu()
        self.turn_on()

    # -- vocabulary

    def edit_vocabulary(self, _):
        path = ptt.VOCAB_FILE
        if not os.path.exists(path):
            shutil.copy(os.path.join(ptt.HERE, "vocabulary.example.txt"), path)
        # Default text editor; saved changes apply to the next dictation, no restart needed.
        subprocess.run(["open", "-t", path])

    def toggle_mute(self, item):
        self.engine.mute_output = not self.engine.mute_output
        item.state = int(self.engine.mute_output)
        self.config["mute_while_talking"] = self.engine.mute_output
        save_config(self.config)

    def toggle_log(self, _):
        on = not self.config.get("debug_log", False)
        try:
            DEBUG_LOG.set(on)
        except OSError as e:
            rumps.alert("Couldn't open the log", str(e))
            return
        self.config["debug_log"] = on
        save_config(self.config)
        self.show_log_state()
        if on:
            ptt.log(f"--- Logging turned on {time.strftime('%Y-%m-%d %H:%M:%S')}")

    def show_log_state(self):
        self.log_item.state = int(self.config.get("debug_log", False))
        # Greyed out until there's a log to open.
        self.open_log_item.set_callback(self.open_log if os.path.exists(LOG) else None)

    def open_log(self, _):
        subprocess.run(["open", "-a", "Console", LOG])

    def edit_settings(self, _):
        # config.json: mouse_button, cleanup_model, correction_keyword, mute_while_talking, debug_log.
        # Restart the app after editing.
        subprocess.run(["open", "-t", CONFIG])

    # -- AI clean-up

    def cleanup_choice(self):
        """Path of the chosen clean-up model, or None for off."""
        name = self.config.get("cleanup_model", os.path.basename(cleanup.DEFAULT_LLM))
        path = name and os.path.join(cleanup.LLM_DIR, name)
        return path if path and os.path.exists(path) else None

    def cleanup_title(self):
        c = self.cleaner
        if c is None:
            return "AI Clean-up: Off"
        status = "error" if self.cleanup_error else "ready" if c.ready else "loading…"
        return f"AI Clean-up: {cleanup.model_label(c.model)} ({status})"

    def build_cleanup_menu(self):
        current = self.cleanup_choice()
        if self.cleanup_menu._menu is not None:
            self.cleanup_menu.clear()
        for path in [None] + cleanup.available_models():
            label = "Off (paste whisper's text as is)" if path is None else \
                f"{cleanup.model_label(path)} ({os.path.getsize(path) / 1e9:.1f} GB)"
            item = rumps.MenuItem(label, callback=lambda _, p=path: self.set_cleanup(p))
            item.state = int(path == current)
            self.cleanup_menu.add(item)
        self.cleanup_menu.add(rumps.separator)
        kw = self.config.get("correction_keyword")
        self.cleanup_menu.add(rumps.MenuItem(
            f"Correction keyword: “{kw}”" if kw else "Correction keyword: off"))   # change in Edit Settings…

    def set_cleanup(self, path):
        self.config["cleanup_model"] = os.path.basename(path) if path else None
        save_config(self.config)
        ptt.log(f"AI clean-up: {cleanup.model_label(path) if path else 'off'}")
        self.stop_cleanup()
        if self.engine.running:
            self.start_cleanup()
        self.build_cleanup_menu()

    def start_cleanup(self):
        path = self.cleanup_choice()
        if path is None or (self.cleaner and self.cleaner.model == path and self.cleaner.proc):
            return
        self.stop_cleanup()
        self.cleanup_error = ""
        c = self.cleaner = cleanup.Cleaner(model=path, log=ptt.log,
                                           correction_keyword=self.config.get("correction_keyword"))
        self.engine.cleaner = c

        def load():   # a few seconds; dictations paste raw text until it's ready
            t = time.monotonic()
            try:
                c.start()
                ptt.log(f"AI clean-up ready: {cleanup.model_label(path)} ({time.monotonic() - t:.1f}s)")
            except Exception as e:
                self.cleanup_error = str(e)
                ptt.log(f"[clean-up error] {e}")
        threading.Thread(target=load, daemon=True).start()

    def stop_cleanup(self, *_):
        self.engine.muter.restore()   # never quit with the sound muted by us
        c, self.cleaner, self.engine.cleaner = self.cleaner, None, None
        if c is not None:
            c.stop()

    # -- mouse trigger

    def build_mouse_menu(self):
        current = next(iter(self.engine.mouse_buttons), None)
        choices = [None, 2, 3, 4] + ([current] if current not in (None, 2, 3, 4) else [])
        if self.mouse_menu._menu is not None:
            self.mouse_menu.clear()
        for btn in choices:
            item = rumps.MenuItem("Off" if btn is None else f"{ptt.mouse_label(btn)} (button {btn})",
                                  callback=lambda _, b=btn: self.set_mouse(b))
            item.state = int(btn == current)
            self.mouse_menu.add(item)
        self.mouse_menu.add(rumps.separator)
        detecting = self.engine.on_mouse_detect is not None
        self.mouse_menu.add(rumps.MenuItem("Cancel Detect" if detecting else "Detect: Press Any Mouse Button…",
                                           callback=self.detect_mouse))

    def set_mouse(self, btn):
        self.engine.mouse_buttons.clear()
        if btn is not None:
            self.engine.mouse_buttons.add(btn)
        self.config["mouse_button"] = btn
        save_config(self.config)
        ptt.log(f"Mouse trigger: {'off' if btn is None else ptt.mouse_label(btn) + f' (button {btn})'}")
        self.shown = None
        self.build_mouse_menu()

    def detect_mouse(self, _):
        if self.engine.on_mouse_detect is not None:
            self.engine.on_mouse_detect = None
        elif not self.engine.running:
            rumps.alert("Turn PTT Dictate on first", "Detecting a mouse button needs the listener running.")
            return
        else:
            self.engine.on_mouse_detect = lambda btn: setattr(self, "detected", btn)
        self.shown = None
        self.build_mouse_menu()

    def turn_on(self):
        self.error = ""
        # Opens the system prompt the first time; the event tap fails until it's granted.
        AXIsProcessTrustedWithOptions({kAXTrustedCheckOptionPrompt: True})
        try:
            self.engine.start()
            self.start_cleanup()
            ptt.log(f"On. Model: {os.path.basename(self.engine.model)}. Mic: {self.engine.mic_desc}. Hold {self.engine.trigger_label} to talk.")
        except Exception as e:
            self.error = str(e)
            ptt.log(f"[error] {e}")

    def toggle(self, _):
        if self.engine.running:
            self.engine.stop()
            self.stop_cleanup()   # frees its memory while off
            ptt.log("Off.")
        else:
            self.turn_on()

    def refresh(self, _):
        if self.toggle_requested:
            self.toggle_requested = False
            self.toggle(None)
        if self.detected is not None:
            btn, self.detected = self.detected, None
            self.set_mouse(btn)
            rumps.notification("PTT Dictate", f"Mouse trigger set: {ptt.mouse_label(btn)}",
                               f"Button {btn}. Hold it to talk.")
        state = "error" if self.error and not self.engine.running else self.engine.state
        label = {
            "off": "Off",
            "ready": ("Press the mouse button to use…" if self.engine.on_mouse_detect
                      else f"On: hold {self.engine.trigger_label} to talk"),
            "recording": "Recording…",
            "transcribing": "Transcribing…",
            "error": f"Error: {self.error or self.engine.detail}",
        }[state]
        cleanup_title = self.cleanup_title()
        if self.cleanup_menu.title != cleanup_title:
            self.cleanup_menu.title = cleanup_title
        key = (state, label, self.engine.running, self.engine.on_mouse_detect is not None)
        if key == self.shown:
            return
        self.shown = key
        self.status_item.title = label
        self.toggle_item.title = "Turn Off" if self.engine.running else "Turn On"
        symbol, color = ICONS[state]
        button = self._nsapp.nsstatusitem.button()
        image = NSImage.imageWithSystemSymbolName_accessibilityDescription_(symbol, label)
        image.setTemplate_(True)
        button.setImage_(image)
        button.setTitle_("")  # rumps shows the app name when it starts without an icon
        button.setContentTintColor_(color() if color else None)
        button.setToolTip_(f"PTT Dictate: {label}")


def main():
    # From a terminal everything prints there instead, which also shows errors at startup.
    if sys.stderr is None or not sys.stderr.isatty():
        sys.stdout = sys.stderr = DEBUG_LOG
        try:
            DEBUG_LOG.set(load_config().get("debug_log", False))
        except OSError:
            pass   # a log that can't be opened mustn't stop dictation
    ptt.log(f"--- PTT Dictate started {time.strftime('%Y-%m-%d %H:%M:%S')}")
    DictationApp().run()


if __name__ == "__main__":
    main()
