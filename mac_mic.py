"""Is there a call on the Mac: does any program listen to a microphone (CoreAudio process objects, macOS 14.4+)."""

import ctypes
import struct

ca = ctypes.CDLL("/System/Library/Frameworks/CoreAudio.framework/CoreAudio")
cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
SYSTEM = 1
NOT_CALLS = {"com.apple.CoreSpeech"}        # Siri waits for its name all the time


class Address(ctypes.Structure):
    _fields_ = [("selector", ctypes.c_uint32), ("scope", ctypes.c_uint32), ("element", ctypes.c_uint32)]


def _get(obj: int, selector: str, kind=ctypes.c_uint32) -> list:
    code = lambda s: struct.unpack(">I", s.encode())[0]
    a, n = Address(code(selector), code("glob"), 0), ctypes.c_uint32()
    if ca.AudioObjectGetPropertyDataSize(obj, ctypes.byref(a), 0, None, ctypes.byref(n)):
        return []
    buf = (kind * (n.value // ctypes.sizeof(kind)))()
    if ca.AudioObjectGetPropertyData(obj, ctypes.byref(a), 0, None, ctypes.byref(n), buf):
        return []
    return list(buf)


def _bundle(obj: int) -> str:
    p = (_get(obj, "pbid", ctypes.c_void_p) or [None])[0]
    if not p:
        return ""
    buf = ctypes.create_string_buffer(300)
    cf.CFStringGetCString(ctypes.c_void_p(p), buf, 300, 0x08000100)
    cf.CFRelease(ctypes.c_void_p(p))
    return buf.value.decode()


def listeners() -> list[str]:
    return [b for p in _get(SYSTEM, "prs#") if any(_get(p, "piri")) and (b := _bundle(p) or "?") not in NOT_CALLS]
