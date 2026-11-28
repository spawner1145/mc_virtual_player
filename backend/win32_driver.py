"""Pure-Python Win32 window, input, screenshot, and human-activity driver (works on ANY MC version)."""
from __future__ import annotations

import base64
import ctypes
import ctypes.wintypes as wt
import io
import time
from typing import Any

from PIL import Image

user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32
kernel32 = ctypes.windll.kernel32

WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_CHAR = 0x0102
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_RBUTTONDOWN = 0x0204
WM_RBUTTONUP = 0x0205
WM_MOUSEMOVE = 0x0200
MK_LBUTTON = 0x0001
MK_RBUTTON = 0x0002
PW_RENDERFULLCONTENT = 0x00000002
SW_RESTORE = 9

VK_MAP: dict[str, int] = {
    "w": 0x57, "a": 0x41, "s": 0x53, "d": 0x44,
    "e": 0x45, "q": 0x51, "f": 0x46, "t": 0x54,
    "r": 0x52, "g": 0x47, "z": 0x5A, "x": 0x58, "c": 0x43, "v": 0x56, "b": 0x42,
    "space": 0x20, "jump": 0x20, "key.jump": 0x20,
    "shift": 0x10, "lshift": 0xA0, "sneak": 0x10, "key.sneak": 0x10,
    "ctrl": 0x11, "lctrl": 0xA2, "sprint": 0x11, "key.sprint": 0x11,
    "esc": 0x1B, "escape": 0x1B, "enter": 0x0D, "return": 0x0D, "tab": 0x09,
    "backspace": 0x08, "slash": 0xBF, "/": 0xBF,
    "key.forward": 0x57, "key.left": 0x41, "key.back": 0x53, "key.right": 0x44,
    "key.inventory": 0x45, "key.drop": 0x51, "key.swapoffhand": 0x46, "key.chat": 0x54,
    "f1": 0x70, "f2": 0x71, "f3": 0x72, "f5": 0x74, "f11": 0x7A,
    "1": 0x31, "2": 0x32, "3": 0x33, "4": 0x34, "5": 0x35,
    "6": 0x36, "7": 0x37, "8": 0x38, "9": 0x39, "0": 0x30,
}


class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.UINT), ("dwTime", wt.DWORD)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wt.DWORD),
        ("biWidth", wt.LONG),
        ("biHeight", wt.LONG),
        ("biPlanes", wt.WORD),
        ("biBitCount", wt.WORD),
        ("biCompression", wt.DWORD),
        ("biSizeImage", wt.DWORD),
        ("biXPelsPerMeter", wt.LONG),
        ("biYPelsPerMeter", wt.LONG),
        ("biClrUsed", wt.DWORD),
        ("biClrImportant", wt.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wt.DWORD * 3)]


def get_human_idle_ms() -> int:
    """Return ms since last OS-level keyboard/mouse input (universal human presence detector)."""
    lii = LASTINPUTINFO()
    lii.cbSize = ctypes.sizeof(LASTINPUTINFO)
    if user32.GetLastInputInfo(ctypes.byref(lii)):
        tick = kernel32.GetTickCount()
        return max(0, int((tick - lii.dwTime) & 0xFFFFFFFF))
    return 999999


def find_window_by_pid(pid: int) -> int | None:
    """Find main visible top-level window handle (HWND) belonging to a process PID."""
    if not pid or pid <= 0:
        return None
    matches: list[tuple[int, int]] = []

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def enum_cb(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        win_pid = wt.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(win_pid))
        if win_pid.value == pid:
            rect = wt.RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(rect))
            area = max(0, rect.right - rect.left) * max(0, rect.bottom - rect.top)
            if area > 10000:
                matches.append((area, int(hwnd)))
        return True

    user32.EnumWindows(enum_cb, 0)
    if not matches:
        return None
    matches.sort(reverse=True)
    return matches[0][1]


def get_window_info(hwnd: int) -> dict[str, Any] | None:
    if not hwnd or not user32.IsWindow(hwnd):
        return None
    length = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    rect = wt.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    fg = user32.GetForegroundWindow()
    return {
        "hwnd": hwnd,
        "title": buf.value,
        "x": rect.left,
        "y": rect.top,
        "width": rect.right - rect.left,
        "height": rect.bottom - rect.top,
        "focused": int(fg) == int(hwnd),
    }


def focus_window(hwnd: int) -> bool:
    if not hwnd or not user32.IsWindow(hwnd):
        return False
    user32.ShowWindow(hwnd, SW_RESTORE)
    return bool(user32.SetForegroundWindow(hwnd))


def move_window(hwnd: int, x: int, y: int, width: int, height: int) -> bool:
    if not hwnd or not user32.IsWindow(hwnd):
        return False
    return bool(user32.MoveWindow(hwnd, int(x), int(y), int(width), int(height), True))


def resolve_vk(key_name: str) -> int | None:
    k = key_name.strip().lower()
    if k in VK_MAP:
        return VK_MAP[k]
    if len(k) == 1:
        vk = user32.VkKeyScanW(ord(k)) & 0xFF
        return vk if vk != 0xFF else None
    if k.startswith("0x"):
        try:
            return int(k, 16)
        except ValueError:
            return None
    return None


def send_key(hwnd: int, key_name: str, action: str = "click", duration_ms: int = 80) -> dict[str, Any]:
    if not hwnd or not user32.IsWindow(hwnd):
        return {"ok": False, "error": "Minecraft window not found"}
    vk = resolve_vk(key_name)
    if vk is None:
        return {"ok": False, "error": f"Unknown key: {key_name}"}
    sc = user32.MapVirtualKeyW(vk, 0)
    lparam_down = 1 | (sc << 16)
    lparam_up = 1 | (sc << 16) | (1 << 30) | (1 << 31)

    act = (action or "click").lower()
    if act == "hold":
        user32.PostMessageW(hwnd, WM_KEYDOWN, vk, lparam_down)
        if duration_ms > 0:
            time.sleep(min(duration_ms, 5000) / 1000.0)
            user32.PostMessageW(hwnd, WM_KEYUP, vk, lparam_up)
    elif act == "release":
        user32.PostMessageW(hwnd, WM_KEYUP, vk, lparam_up)
    else:
        user32.PostMessageW(hwnd, WM_KEYDOWN, vk, lparam_down)
        time.sleep(max(20, min(duration_ms, 1000)) / 1000.0)
        user32.PostMessageW(hwnd, WM_KEYUP, vk, lparam_up)
    return {"ok": True, "driver": "win32", "key": key_name, "vk": vk, "action": act}


def type_text(hwnd: int, text: str) -> dict[str, Any]:
    if not hwnd or not user32.IsWindow(hwnd):
        return {"ok": False, "error": "Minecraft window not found"}
    for ch in text:
        user32.PostMessageW(hwnd, WM_CHAR, ord(ch), 0)
        time.sleep(0.01)
    return {"ok": True, "driver": "win32", "typed": text}


def send_mouse_click(hwnd: int, button: str = "left", x: int | None = None, y: int | None = None, hold_ms: int = 60) -> dict[str, Any]:
    if not hwnd or not user32.IsWindow(hwnd):
        return {"ok": False, "error": "Minecraft window not found"}
    rect = wt.RECT()
    user32.GetClientRect(hwnd, ctypes.byref(rect))
    cx = int(x) if x is not None else (rect.right - rect.left) // 2
    cy = int(y) if y is not None else (rect.bottom - rect.top) // 2
    lparam = (cy << 16) | (cx & 0xFFFF)

    is_right = (button or "left").lower() in ("right", "1", "use")
    down_msg = WM_RBUTTONDOWN if is_right else WM_LBUTTONDOWN
    up_msg = WM_RBUTTONUP if is_right else WM_LBUTTONUP
    mk = MK_RBUTTON if is_right else MK_LBUTTON

    user32.PostMessageW(hwnd, WM_MOUSEMOVE, 0, lparam)
    user32.PostMessageW(hwnd, down_msg, mk, lparam)
    time.sleep(max(20, min(hold_ms, 5000)) / 1000.0)
    user32.PostMessageW(hwnd, up_msg, 0, lparam)
    return {"ok": True, "driver": "win32", "button": "right" if is_right else "left", "x": cx, "y": cy}


def capture_window_screenshot(hwnd: int, max_width: int = 854, max_height: int = 480) -> dict[str, Any]:
    """Capture specific Minecraft window via Win32 PrintWindow (works even when unfocused/multi-opened)."""
    if not hwnd or not user32.IsWindow(hwnd):
        return {"ok": False, "error": "Minecraft window not found"}

    rect = wt.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    width = rect.right - rect.left
    height = rect.bottom - rect.top
    if width <= 0 or height <= 0:
        return {"ok": False, "error": "Window has invalid size (possibly minimized)"}

    hwnd_dc = user32.GetWindowDC(hwnd)
    mem_dc = gdi32.CreateCompatibleDC(hwnd_dc)
    bmp = gdi32.CreateCompatibleBitmap(hwnd_dc, width, height)
    old_obj = gdi32.SelectObject(mem_dc, bmp)
    try:
        ok = user32.PrintWindow(hwnd, mem_dc, PW_RENDERFULLCONTENT)
        if not ok:
            gdi32.BitBlt(mem_dc, 0, 0, width, height, hwnd_dc, 0, 0, 0x00CC0020)

        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = width
        bmi.bmiHeader.biHeight = -height  # top-down DIB
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0

        buf_size = width * height * 4
        buf = ctypes.create_string_buffer(buf_size)
        gdi32.GetDIBits(mem_dc, bmp, 0, height, buf, ctypes.byref(bmi), 0)

        img = Image.frombuffer("RGBA", (width, height), buf.raw, "raw", "BGRA", 0, 1).convert("RGB")
        orig_w, orig_h = img.size
        if max_width > 0 and max_height > 0:
            img.thumbnail((max_width, max_height), Image.Resampling.LANCZOS)

        out = io.BytesIO()
        img.save(out, format="PNG", optimize=True)
        png_bytes = out.getvalue()
        return {
            "ok": True,
            "driver": "win32_printwindow",
            "mimeType": "image/png",
            "width": img.width,
            "height": img.height,
            "originalWidth": orig_w,
            "originalHeight": orig_h,
            "byteLength": len(png_bytes),
            "base64": base64.b64encode(png_bytes).decode("ascii"),
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    finally:
        gdi32.SelectObject(mem_dc, old_obj)
        gdi32.DeleteObject(bmp)
        gdi32.DeleteDC(mem_dc)
        user32.ReleaseDC(hwnd, hwnd_dc)
