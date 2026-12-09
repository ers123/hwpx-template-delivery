"""Silence the Windows "시스템 소리" while Hancom is being driven (its file-access prompt beeps), then restore it.

Only the system-sounds session of the volume mixer is muted: the master volume, calls, music and other programs are
not touched. The previous state is put back when the caller exits; a small helper process does the same if the caller
is killed. Set HWP_KEEP_SOUNDS=1 to switch this off.

    quiet_sounds.py status | restore
"""
import atexit
import ctypes
import json
import os
import subprocess
import sys
import tempfile
import uuid
from ctypes import POINTER, byref, c_int, c_uint, c_void_p
from pathlib import Path

STATE = Path(tempfile.gettempdir()) / "hwp_quiet_sounds.json"


class GUID(ctypes.Structure):
    _fields_ = [("data", ctypes.c_ubyte * 16)]

    def __init__(self, text):
        super().__init__((ctypes.c_ubyte * 16)(*uuid.UUID(text).bytes_le))


def call(obj, index, *args, types=()):
    """Call method `index` of a COM interface pointer; raises on a failed HRESULT."""
    table = ctypes.cast(obj, POINTER(POINTER(c_void_p))).contents
    fn = ctypes.WINFUNCTYPE(ctypes.c_long, c_void_p, *types)(table[index])
    hr = fn(obj, *args)
    if hr < 0:
        raise OSError(f"COM call {index} failed: {hr & 0xffffffff:#x}")
    return hr


def release(obj):
    call_table = ctypes.cast(obj, POINTER(POINTER(c_void_p))).contents
    ctypes.WINFUNCTYPE(ctypes.c_ulong, c_void_p)(call_table[2])(obj)


def system_sound_volumes():
    """ISimpleAudioVolume pointers of the system-sounds session on the default output device(s)."""
    ole32 = ctypes.OleDLL("ole32")
    try:
        ole32.CoInitialize(None)
    except OSError:
        pass
    enumerator = c_void_p()
    ole32.CoCreateInstance(byref(GUID("BCDE0395-E52F-467C-8E3D-C4579291692E")), None, 23,
                           byref(GUID("A95664D2-9614-4F35-A746-DE8DB63617E6")), byref(enumerator))
    found = []
    for role in (0, 1, 2):                                    # console, multimedia, communications
        device, manager, sessions, count = c_void_p(), c_void_p(), c_void_p(), c_int()
        try:
            call(enumerator, 4, 0, role, byref(device), types=(c_int, c_int, POINTER(c_void_p)))
        except OSError:
            continue
        call(device, 3, byref(GUID("77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F")), 23, None, byref(manager),
             types=(POINTER(GUID), c_uint, c_void_p, POINTER(c_void_p)))
        call(manager, 5, byref(sessions), types=(POINTER(c_void_p),))
        call(sessions, 3, byref(count), types=(POINTER(c_int),))
        for i in range(count.value):
            control, control2, volume = c_void_p(), c_void_p(), c_void_p()
            call(sessions, 4, i, byref(control), types=(c_int, POINTER(c_void_p)))
            call(control, 0, byref(GUID("bfb7ff88-7239-4fc9-8fa2-07c950be9c6d")), byref(control2), types=(POINTER(GUID), POINTER(c_void_p)))
            if call(control2, 15) == 0:                       # S_OK = this is the system-sounds session
                call(control, 0, byref(GUID("87CE5498-68D6-44E5-9215-6DA47EF883D8")), byref(volume), types=(POINTER(GUID), POINTER(c_void_p)))
                found.append(volume)
            release(control2)
            release(control)
        for obj in (sessions, manager, device):
            release(obj)
    return found


def muted(volume):
    flag = c_int()
    call(volume, 6, byref(flag), types=(POINTER(c_int),))
    return bool(flag.value)


def set_mute(volume, on):
    call(volume, 5, int(on), None, types=(c_int, c_void_p))


def restore():
    if not STATE.exists():
        return False
    was = json.loads(STATE.read_text())["was_muted"]
    for volume in system_sound_volumes():
        set_mute(volume, was)
    STATE.unlink()
    return True


def silence():
    """Mute now and arrange the restore. -> True when muted. Never raises: a render must not fail over a sound."""
    if os.name != "nt" or os.environ.get("HWP_KEEP_SOUNDS") == "1":
        return False
    try:
        volumes = system_sound_volumes()
        if not volumes:
            return False
        if not STATE.exists():                                # an earlier unrestored state holds the true original
            STATE.write_text(json.dumps({"was_muted": all(muted(v) for v in volumes)}))
        for volume in volumes:
            set_mute(volume, True)
        atexit.register(restore)
        helper = [sys.executable, str(Path(__file__).resolve()), "watch", str(os.getpid())]
        for flags in (0x01000000 | 0x00000008 | 0x00000200, 0x00000008 | 0x00000200):   # break away from the caller's job if allowed,
            try:                                                                         # so stopping the whole task does not take the restorer along
                subprocess.Popen(helper, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags)
                break
            except OSError:
                continue
        return True
    except Exception as e:                                    # noqa: BLE001
        print(f"quiet_sounds: could not mute the system sounds ({e})", file=sys.stderr)
        return False


def watch(pid):
    kernel = ctypes.windll.kernel32
    kernel.OpenProcess.restype = c_void_p
    handle = kernel.OpenProcess(0x00100000, False, pid)       # SYNCHRONIZE
    if handle:
        kernel.WaitForSingleObject(c_void_p(handle), 0xFFFFFFFF)
    restore()


if __name__ == "__main__":
    action = sys.argv[1] if len(sys.argv) > 1 else "status"
    if action == "watch":
        watch(int(sys.argv[2]))
    elif action == "restore":
        print("restored" if restore() else "nothing to restore")
    else:
        print(json.dumps({"system_sound_sessions": len(system_sound_volumes()),
                          "muted": [muted(v) for v in system_sound_volumes()], "pending_restore": STATE.exists()}))
