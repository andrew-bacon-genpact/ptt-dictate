#!/usr/bin/env python3
"""Microphone capture, isolated in a helper process that can be killed and replaced.

Why a separate process: CoreAudio occasionally deadlocks while a mic stream is being stopped
(AudioOutputUnitStop and PortAudio's start/stop listener wait on each other's locks). The stuck
stream keeps a CoreAudio lock, so every later attempt to open a mic in that process blocks for
good: the app looks frozen. Nothing in-process can undo it, but ending the process releases it.
So the app talks to this helper, and when a stop doesn't finish in time it kills the helper and
starts a fresh one in the background, ready for the next press.

    MicProcess(device, always_on)   # what the app uses: start() / stop() / close()
    Recorder(device, always_on)     # the in-process recorder the helper runs

Protocol: the app writes "start", "stop" or "quit" lines to the helper's stdin; the helper
answers on stdout with messages of one tag byte, a 4-byte length and a payload:
R ready, S started, A audio (int16 samples), C stream closed, E error text.
"""

import collections
import os
import queue
import struct
import subprocess
import sys
import threading
import time

import numpy as np
import sounddevice as sd

SAMPLE_RATE = 16000          # what whisper expects
PREROLL_SECONDS = 0.5        # always-on mode: audio kept from just before the press
STREAM_CLOSE_TIMEOUT = 2.0   # a normal close takes ~0.1 s; past this, CoreAudio has hung
START_TIMEOUT = 3.0          # opening the mic takes ~0.1 s (built-in) to ~1 s (Bluetooth)
HELPER_READY_TIMEOUT = 5.0   # helper start-up: Python, numpy, sounddevice (~0.3 s)


def log(msg):
    print(msg, file=sys.stderr, flush=True)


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
            log(f"[audio] {status}")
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
        """Returns the audio; in on-demand mode the stream is left for close_stream()."""
        with self.lock:
            if not self.recording:
                return None
            self.recording = False
            frames, self.frames = self.frames, []
        if not frames:
            return np.zeros(0, dtype=np.int16)
        return np.concatenate(frames).reshape(-1)

    def close_stream(self):
        """Stop and close the stream (on-demand mode after each recording; always at the end).
        This is the call that can hang inside CoreAudio."""
        stream, self.stream = self.stream, None
        if stream is not None:
            stream.abort()      # don't wait for buffers to drain
            stream.close()


# ---- the helper process --------------------------------------------------------------------

def input_index(name):
    """Current device number of the input called name.

    Looked up each time a helper starts: macOS renumbers devices as they come and go, so a
    number kept from earlier can end up pointing at a different, silent device.
    """
    for i, d in enumerate(sd.query_devices()):
        if d["name"] == name and d["max_input_channels"] > 0:
            return i
    raise RuntimeError(f"{name} isn't connected")


def _send(tag, payload=b""):
    out = sys.stdout.buffer
    out.write(tag + struct.pack("<I", len(payload)) + payload)
    out.flush()


def helper_main(argv):
    device = None
    always_on = "--always-on" in argv
    if "--device" in argv:
        device = argv[argv.index("--device") + 1]
    try:
        if device is not None:
            device = input_index(device)
        rec = Recorder(device=device, always_on=always_on)
    except Exception as e:
        _send(b"E", f"can't open the mic: {e}".encode())
        return
    _send(b"R")
    for line in sys.stdin:          # ends when the app closes our stdin or exits
        cmd = line.strip()
        try:
            if cmd == "start":
                rec.start()
                _send(b"S")
            elif cmd == "stop":
                audio = rec.stop()
                _send(b"A", b"" if audio is None else audio.astype("<i2").tobytes())
                if not always_on:
                    rec.close_stream()
                _send(b"C")
            elif cmd == "quit":
                break
        except Exception as e:
            _send(b"E", str(e).encode())
    # The app is done with us. If this last close hangs in CoreAudio, exit anyway.
    threading.Timer(STREAM_CLOSE_TIMEOUT, lambda: os._exit(0)).start()
    rec.close_stream()


# ---- the app's side ------------------------------------------------------------------------

class MicProcess:
    """start()/stop() like Recorder, with the mic in a helper process that's replaced if it hangs.

    device is the mic's name, not its number (see input_index); None is the system default.
    """

    HELPER = os.path.abspath(__file__)

    def __init__(self, device=None, always_on=True):
        self.device = device
        self.always_on = always_on
        self.recording = False
        self.pending_close = False   # a stop whose stream close hasn't been confirmed yet
        self.closed = False          # close() was called: never start another helper
        self.lock = threading.Lock()
        self.proc = None
        self.msgs = None
        self._spawn()
        self._wait_ready()

    # -- helper lifecycle

    def _spawn(self):
        cmd = [sys.executable, self.HELPER, "--helper"]
        if self.device is not None:
            cmd += ["--device", self.device]
        if self.always_on:
            cmd.append("--always-on")
        self.msgs = queue.Queue()
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0)
        threading.Thread(target=self._reader, args=(self.proc, self.msgs), daemon=True).start()

    @staticmethod
    def _read_exactly(out, n):
        """A pipe hands over at most ~64 KB per read (2 s of audio), so keep reading."""
        buf = bytearray()
        while len(buf) < n:
            chunk = out.read(n - len(buf))
            if not chunk:
                return None     # helper exited mid-message
            buf += chunk
        return bytes(buf)

    @classmethod
    def _reader(cls, proc, msgs):
        out = proc.stdout
        try:
            while True:
                head = cls._read_exactly(out, 5)
                if head is None:
                    break
                tag, n = head[:1], struct.unpack("<I", head[1:])[0]
                payload = cls._read_exactly(out, n) if n else b""
                if payload is None:
                    break
                msgs.put((tag, payload))
        finally:
            msgs.put((b"X", b""))   # helper exited

    def _expect(self, tags, timeout):
        """Next message whose tag is in tags; errors are logged; None on timeout or exit."""
        deadline = time.monotonic() + timeout
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                return None
            try:
                tag, payload = self.msgs.get(timeout=left)
            except queue.Empty:
                return None
            if tag == b"E":
                log(f"[audio] {payload.decode(errors='replace')}")
                if b"E" in tags:
                    return tag, payload
            elif tag == b"X":
                return None
            elif tag in tags:
                return tag, payload

    def _wait_ready(self):
        got = self._expect((b"R", b"E"), HELPER_READY_TIMEOUT)
        if got is None or got[0] != b"R":
            self._kill()
            raise RuntimeError("Couldn't open the microphone (see the log).")

    def _kill(self):
        proc, self.proc = self.proc, None
        if proc is not None and proc.poll() is None:
            proc.kill()
            proc.wait()

    def _replace(self, why):
        """Kill a stuck helper and start a fresh one."""
        self._kill()
        if self.closed:
            return
        log(f"[audio] {why}; restarting the mic helper")
        try:
            self._spawn()
            self._wait_ready()
            log("[audio] mic helper restarted")
        except Exception as e:
            log(f"[audio] mic helper restart failed: {e}")

    def _send(self, cmd):
        try:
            self.proc.stdin.write(cmd.encode() + b"\n")
            return True
        except (AttributeError, BrokenPipeError, OSError):
            return False

    # -- Recorder interface

    def start(self):
        with self.lock:
            if self.recording or self.closed:
                return False
            self._confirm_closed()
            if self.proc is None or self.proc.poll() is not None:
                self._replace("mic helper wasn't running")
            if not self._send("start") or self._expect((b"S",), START_TIMEOUT) is None:
                self._replace(f"mic didn't open within {START_TIMEOUT:.0f} s")
                return False
            self.recording = True
            return True

    def stop(self):
        with self.lock:
            if not self.recording:
                return None
            self.recording = False
            got = self._send("stop") and self._expect((b"A",), START_TIMEOUT)
            if not got:
                self._replace("mic didn't hand back the recording")
                return np.zeros(0, dtype=np.int16)
            audio = np.frombuffer(got[1], dtype="<i2").astype(np.int16)
            # The close happens after the audio is back, so a hang there never costs a dictation.
            # It's confirmed on a thread so transcription starts at once (or by the next start(),
            # whichever comes first), and a hung helper is replaced before the next press.
            self.pending_close = True
            threading.Thread(target=self._check_closed, daemon=True).start()
            return audio

    def _check_closed(self):
        with self.lock:
            self._confirm_closed()

    def _confirm_closed(self):
        """With the lock held: wait for the last stop's close, replacing the helper if it hung."""
        if not self.pending_close or self.closed:
            return
        self.pending_close = False
        if self._expect((b"C",), STREAM_CLOSE_TIMEOUT) is None:
            self._replace(f"mic didn't close within {STREAM_CLOSE_TIMEOUT:.0f} s (CoreAudio hang)")

    def close(self):
        with self.lock:
            self.closed = True
            self.pending_close = False
            proc = self.proc
            if proc is None:
                return
            self._send("quit")
            try:
                proc.stdin.close()
                proc.wait(timeout=STREAM_CLOSE_TIMEOUT)
            except Exception:
                pass
            self._kill()


if __name__ == "__main__" and "--helper" in sys.argv:
    helper_main(sys.argv[1:])
