#!/usr/bin/env python3
"""Mute the Mac's sound output while you talk, so music or video isn't transcribed.

Talks to CoreAudio directly (microseconds), not AppleScript (~0.17 s per call), so the
sound stops the moment the trigger goes down. Only undoes a mute it made: if the Mac was
already muted when you pressed, it stays muted.

    .venv/bin/python mute.py        # shows the output device and whether it can be muted
"""

import ctypes
import ctypes.util
import struct
import sys
import threading

_ca = ctypes.cdll.LoadLibrary(ctypes.util.find_library("CoreAudio"))


def _fourcc(s):
    return struct.unpack(">I", s.encode())[0]


class _Address(ctypes.Structure):
    _fields_ = [("selector", ctypes.c_uint32), ("scope", ctypes.c_uint32), ("element", ctypes.c_uint32)]


SYSTEM_OBJECT = 1
DEFAULT_OUTPUT = _fourcc("dOut")
SCOPE_GLOBAL = _fourcc("glob")
SCOPE_OUTPUT = _fourcc("outp")
MUTE = _fourcc("mute")
NAME = _fourcc("lnam")   # kAudioObjectPropertyName (CFString)
ELEMENT_MAIN = 0

_ca.AudioObjectGetPropertyData.argtypes = [ctypes.c_uint32, ctypes.POINTER(_Address), ctypes.c_uint32,
                                           ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p]
_ca.AudioObjectSetPropertyData.argtypes = [ctypes.c_uint32, ctypes.POINTER(_Address), ctypes.c_uint32,
                                           ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p]
_ca.AudioObjectHasProperty.argtypes = [ctypes.c_uint32, ctypes.POINTER(_Address)]
_ca.AudioObjectHasProperty.restype = ctypes.c_ubyte
_ca.AudioObjectIsPropertySettable.argtypes = [ctypes.c_uint32, ctypes.POINTER(_Address), ctypes.POINTER(ctypes.c_ubyte)]


def _get_u32(obj, addr):
    out, size = ctypes.c_uint32(0), ctypes.c_uint32(4)
    err = _ca.AudioObjectGetPropertyData(obj, ctypes.byref(addr), 0, None, ctypes.byref(size), ctypes.byref(out))
    if err:
        raise OSError(f"CoreAudio error {err}")
    return out.value


def _set_u32(obj, addr, value):
    v = ctypes.c_uint32(value)
    err = _ca.AudioObjectSetPropertyData(obj, ctypes.byref(addr), 0, None, 4, ctypes.byref(v))
    if err:
        raise OSError(f"CoreAudio error {err}")


def default_output():
    return _get_u32(SYSTEM_OBJECT, _Address(DEFAULT_OUTPUT, SCOPE_GLOBAL, ELEMENT_MAIN))


def device_name(dev):
    try:
        from Foundation import NSString  # pyobjc, already used by the app
        import objc
        ref, size = ctypes.c_void_p(), ctypes.c_uint32(ctypes.sizeof(ctypes.c_void_p))
        addr = _Address(NAME, SCOPE_GLOBAL, ELEMENT_MAIN)
        if _ca.AudioObjectGetPropertyData(dev, ctypes.byref(addr), 0, None, ctypes.byref(size), ctypes.byref(ref)):
            return f"device {dev}"
        return str(objc.objc_object(c_void_p=ref.value))
    except Exception:
        return f"device {dev}"


def _mute_addresses(dev):
    """The mute controls a device has: one for the whole device, or one per channel."""
    found = []
    for element in (ELEMENT_MAIN, 1, 2):
        addr = _Address(MUTE, SCOPE_OUTPUT, element)
        settable = ctypes.c_ubyte(0)
        if (_ca.AudioObjectHasProperty(dev, ctypes.byref(addr))
                and _ca.AudioObjectIsPropertySettable(dev, ctypes.byref(addr), ctypes.byref(settable)) == 0
                and settable.value):
            if element == ELEMENT_MAIN:
                return [addr]
            found.append(addr)
    return found


class OutputMuter:
    """mute() on press, restore() on release. Never raises; problems are logged once."""

    def __init__(self, log=lambda msg: print(msg, file=sys.stderr, flush=True)):
        self.log = log
        self.lock = threading.Lock()
        self.muted = None        # (device, addresses) we muted, to undo exactly that
        self.warned = set()

    def mute(self):
        with self.lock:
            if self.muted:
                return
            try:
                dev = default_output()
                addrs = _mute_addresses(dev)
                if not addrs:
                    if dev not in self.warned:
                        self.warned.add(dev)
                        self.log(f"[mute] {device_name(dev)} has no mute control; sound keeps playing while you talk")
                    return
                if all(_get_u32(dev, a) for a in addrs):
                    return       # already muted: leave it, and don't unmute on release
                for a in addrs:
                    _set_u32(dev, a, 1)
                self.muted = (dev, addrs)
            except Exception as e:
                self.log(f"[mute] couldn't mute: {e}")

    def restore(self):
        with self.lock:
            if not self.muted:
                return
            dev, addrs = self.muted
            self.muted = None
            try:
                for a in addrs:
                    _set_u32(dev, a, 0)
            except Exception as e:
                self.log(f"[mute] couldn't unmute {device_name(dev)}: {e}")


if __name__ == "__main__":
    dev = default_output()
    addrs = _mute_addresses(dev)
    print(f"Output: {device_name(dev)} (id {dev})")
    if addrs:
        print(f"  mute control: {'whole device' if addrs[0].element == 0 else f'{len(addrs)} channels'}; "
              f"muted now: {bool(all(_get_u32(dev, a) for a in addrs))}")
    else:
        print("  no mute control (sound would keep playing)")
