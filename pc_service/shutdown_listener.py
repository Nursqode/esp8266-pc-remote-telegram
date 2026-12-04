import socket
import os
import sys
import time
import threading
import subprocess
import ctypes
from ctypes import wintypes
import string
import struct
import zlib
import uuid
from datetime import datetime
import urllib.request
import urllib.parse
import json
import re

# 1. Защита от дублей: системный Windows Mutex (может работать только 1 копия)
ERROR_ALREADY_EXISTS = 183
mutex = ctypes.windll.kernel32.CreateMutexW(None, False, "PC_Remote_Control_Singleton_Mutex")
if ctypes.windll.kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
    sys.exit(0)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE_DIR, "config.json")
if not os.path.exists(CONFIG_PATH):
    sys.exit(1)

with open(CONFIG_PATH, "r", encoding="utf-8") as _f:
    _cfg = json.load(_f)

BOT_TOKEN = _cfg.get("bot_token", "").strip()
CHAT_ID = str(_cfg.get("chat_id", "")).strip()
PORT = int(_cfg.get("port", 8888))
RUSTDESK_PATH = _cfg.get("rustdesk_path", r"C:\Program Files\RustDesk\RustDesk.exe")
CHROME_PATH = _cfg.get("chrome_path", r"C:\Program Files\Google\Chrome\Application\chrome.exe")
MEDIA_SCRIPT = os.path.join(BASE_DIR, "get_media.ps1")
SEEK_SCRIPT = os.path.join(BASE_DIR, "seek_media.ps1")
TEMP_SCREENSHOT = os.path.join(BASE_DIR, "screen_temp.png")

class MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("sullAvailExtendedVirtual", ctypes.c_ulonglong)
    ]

class FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

def _ft_to_int(ft):
    return (ft.dwHighDateTime << 32) | ft.dwLowDateTime

def get_cpu_percent():
    idle1, kern1, user1 = FILETIME(), FILETIME(), FILETIME()
    idle2, kern2, user2 = FILETIME(), FILETIME(), FILETIME()
    ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle1), ctypes.byref(kern1), ctypes.byref(user1))
    time.sleep(0.2)
    ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle2), ctypes.byref(kern2), ctypes.byref(user2))

    idle = _ft_to_int(idle2) - _ft_to_int(idle1)
    kern = _ft_to_int(kern2) - _ft_to_int(kern1)
    user = _ft_to_int(user2) - _ft_to_int(user1)
    total = kern + user
    if total == 0:
        return 0.0
    return round((total - idle) * 100.0 / total, 1)

def get_drives_text():
    bitmask = ctypes.windll.kernel32.GetLogicalDrives()
    lines = []
    for i, letter in enumerate(string.ascii_uppercase):
        if bitmask & (1 << i):
            drive = f"{letter}:\\"
            if ctypes.windll.kernel32.GetDriveTypeW(drive) == 3:  # DRIVE_FIXED
                free_bytes = ctypes.c_ulonglong()
                if ctypes.windll.kernel32.GetDiskFreeSpaceExW(drive, None, None, ctypes.byref(free_bytes)):
                    free_gb = round(free_bytes.value / (1024**3), 1)
                    warn = " ⚠️ Мало места!" if free_gb < 5.0 else ""
                    lines.append(f"💽 Диск {letter}: {free_gb} ГБ свободно{warn}")
    return "\n".join(lines)

PROTECTED_APPS = {
    "explorer.exe", "dwm.exe", "pythonw.exe", "python.exe",
    "applicationframehost.exe", "textinputhost.exe", "shellexperiencehost.exe",
    "startmenuexperiencehost.exe", "searchhost.exe", "lockapp.exe",
    "csrss.exe", "winlogon.exe", "svchost.exe", "system", "idle",
    "smss.exe", "services.exe", "lsass.exe", "wininit.exe", "taskmgr.exe"
}

def _get_proc_name_by_pid(pid):
    if not pid:
        return ""
    h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(260)
        size = wintypes.DWORD(260)
        if ctypes.windll.kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value)
    finally:
        ctypes.windll.kernel32.CloseHandle(h)
    return ""

def get_active_window():
    user32 = ctypes.windll.user32
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return "Рабочий стол"
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    proc = _get_proc_name_by_pid(pid.value)

    length = user32.GetWindowTextLengthW(hwnd)
    title = ""
    if length > 0:
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()

    if proc and title:
        short_title = title[:25] + "..." if len(title) > 27 else title
        return f"{proc} ({short_title})"
    return proc or title or "Рабочий стол"

class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.POINTER(wintypes.ULONG)),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]

class _PROCESS_MEMORY_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("PageFaultCount", wintypes.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]

def _get_process_memory_map():
    kernel32 = ctypes.windll.kernel32
    psapi = ctypes.windll.psapi
    snap = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)
    if snap == -1:
        return {}
    totals = {}
    pe = _PROCESSENTRY32W()
    pe.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
    try:
        if kernel32.Process32FirstW(snap, ctypes.byref(pe)):
            while True:
                pid = pe.th32ProcessID
                name = pe.szExeFile
                h = kernel32.OpenProcess(0x1010, False, pid)
                if h:
                    pmc = _PROCESS_MEMORY_COUNTERS()
                    pmc.cb = ctypes.sizeof(_PROCESS_MEMORY_COUNTERS)
                    if psapi.GetProcessMemoryInfo(h, ctypes.byref(pmc), pmc.cb):
                        totals[name] = totals.get(name, 0) + pmc.WorkingSetSize
                    kernel32.CloseHandle(h)
                if not kernel32.Process32NextW(snap, ctypes.byref(pe)):
                    break
    finally:
        kernel32.CloseHandle(snap)
    return totals

def get_top_ram_processes(totals, n=3):
    top = sorted(totals.items(), key=lambda x: x[1], reverse=True)[:n]
    parts = []
    for name, mem in top:
        gb = mem / (1024**3)
        if gb >= 1.0:
            parts.append(f"{name} ({gb:.1f} ГБ)")
        else:
            parts.append(f"{name} ({int(mem / (1024**2))} МБ)")
    return ", ".join(parts)

def get_visible_apps(limit=8):
    user32 = ctypes.windll.user32
    apps = []
    seen = set()
    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd, lparam):
        if not user32.IsWindowVisible(hwnd) or user32.GetWindowTextLengthW(hwnd) == 0:
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        proc = _get_proc_name_by_pid(pid.value)
        if proc and proc.lower() not in PROTECTED_APPS and proc.lower() not in seen:
            seen.add(proc.lower())
            apps.append(proc)
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)

    if len(apps) < limit:
        totals = _get_process_memory_map()
        for name, _ in sorted(totals.items(), key=lambda x: x[1], reverse=True):
            if name.lower() not in PROTECTED_APPS and name.lower() not in seen and name.lower().endswith(".exe"):
                seen.add(name.lower())
                apps.append(name)
                if len(apps) >= limit:
                    break
    return apps[:limit]

def kill_app(app_name):
    app_name = app_name.strip()
    if not app_name or app_name.lower() in PROTECTED_APPS:
        return False
    if any(c in app_name for c in "&|;><\"'"):
        return False
    res = subprocess.run(
        ["taskkill", "/F", "/IM", app_name],
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0,
        capture_output=True
    )
    return res.returncode == 0

WAKE_TIME = 0.0

def _get_explorer_start_time():
    kernel32 = ctypes.windll.kernel32
    snap = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)
    if snap == -1:
        return None
    pe = _PROCESSENTRY32W()
    pe.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
    earliest = None
    try:
        if kernel32.Process32FirstW(snap, ctypes.byref(pe)):
            while True:
                if pe.szExeFile.lower() == "explorer.exe":
                    h = kernel32.OpenProcess(0x1000, False, pe.th32ProcessID)
                    if h:
                        ct, et, kt, ut = FILETIME(), FILETIME(), FILETIME(), FILETIME()
                        if kernel32.GetProcessTimes(h, ctypes.byref(ct), ctypes.byref(et), ctypes.byref(kt), ctypes.byref(ut)):
                            ft = (ct.dwHighDateTime << 32) | ct.dwLowDateTime
                            ts = (ft - 116444736000000000) / 10000000.0
                            if earliest is None or ts < earliest:
                                earliest = ts
                        kernel32.CloseHandle(h)
                if not kernel32.Process32NextW(snap, ctypes.byref(pe)):
                    break
    finally:
        kernel32.CloseHandle(snap)
    return earliest

def _sleep_wake_watcher():
    global WAKE_TIME
    last_beat = time.time()
    while True:
        time.sleep(2.0)
        now = time.time()
        if now - last_beat > 15.0:
            WAKE_TIME = now
        last_beat = now

def get_stats_text():
    try:
        cpu_pct = get_cpu_percent()

        m = MEMORYSTATUSEX()
        m.dwLength = ctypes.sizeof(m)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
        total_ram = round(m.ullTotalPhys / (1024**3), 1)
        used_ram = round((m.ullTotalPhys - m.ullAvailPhys) / (1024**3), 1)
        ram_pct = m.dwMemoryLoad

        totals = _get_process_memory_map()
        top_ram = get_top_ram_processes(totals, 3)
        rustdesk_on = any(k.lower() == "rustdesk.exe" for k in totals)

        drives_str = get_drives_text()
        active_win = get_active_window()

        exp_start = _get_explorer_start_time() or 0.0
        session_start = max(exp_start, WAKE_TIME)
        if session_start > 0:
            uptime_mins = max(0, int((time.time() - session_start) // 60))
        else:
            ctypes.windll.kernel32.GetTickCount64.restype = ctypes.c_ulonglong
            uptime_mins = int(ctypes.windll.kernel32.GetTickCount64() // 60000)
        h = uptime_mins // 60
        mins = uptime_mins % 60
        uptime_str = f"{h} ч. {mins} мин." if h > 0 else f"{mins} мин."

        now_str = datetime.now().strftime("%H:%M:%S")

        res = f"🧠 CPU: {cpu_pct}%\n"
        res += f"💾 ОЗУ: {used_ram} / {total_ram} ГБ ({ram_pct}%)\n"
        if top_ram:
            res += f"🔥 Топ ОЗУ: {top_ram}\n"
        if drives_str:
            res += drives_str + "\n"
        res += f"🪟 Активна: {active_win}\n"
        res += f"🖥 RustDesk: {'Запущен' if rustdesk_on else 'Выключен'}\n"
        res += f"⏱ В работе: {uptime_str}\n"
        res += f"🕒 Время ПК: {now_str}"
        return res
    except Exception as e:
        return f"ПК в сети (ошибка чтения датчиков: {e})"

def send_telegram_message(text):
    try:
        url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
        data = urllib.parse.urlencode({"chat_id": CHAT_ID, "text": text}).encode("utf-8")
        req = urllib.request.Request(url, data=data)
        urllib.request.urlopen(req, timeout=8)
    except Exception as e:
        print(f"Error sending message: {e}")

class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]

class _RECT(ctypes.Structure):
    _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG), ("right", wintypes.LONG), ("bottom", wintypes.LONG)]

class _MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", _RECT), ("rcWork", _RECT), ("dwFlags", wintypes.DWORD)]

def get_monitors():
    user32 = ctypes.windll.user32
    try:
        user32.SetProcessDPIAware()
    except Exception:
        pass
    monitors = []
    MONITORENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(_RECT), wintypes.LPARAM)

    def cb(hMonitor, hdcMonitor, lprcMonitor, dwData):
        mi = _MONITORINFO()
        mi.cbSize = ctypes.sizeof(_MONITORINFO)
        if user32.GetMonitorInfoW(hMonitor, ctypes.byref(mi)):
            r = mi.rcMonitor
            is_primary = bool(mi.dwFlags & 1)
            monitors.append((r.left, r.top, r.right - r.left, r.bottom - r.top, is_primary))
        return True

    user32.EnumDisplayMonitors(None, None, MONITORENUMPROC(cb), 0)
    monitors.sort(key=lambda m: (not m[4], m[0], m[1]))
    if not monitors:
        w = user32.GetSystemMetrics(0)
        h = user32.GetSystemMetrics(1)
        monitors.append((0, 0, w, h, True))
    return monitors

def capture_region_png(left, top, width, height, out_path):
    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    try:
        user32.SetProcessDPIAware()
    except Exception:
        pass

    hdc_screen = user32.GetDC(0)
    hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
    hbmp = gdi32.CreateCompatibleBitmap(hdc_screen, width, height)
    old_obj = gdi32.SelectObject(hdc_mem, hbmp)

    SRCCOPY = 0x00CC0020
    CAPTUREBLT = 0x40000000
    gdi32.BitBlt(hdc_mem, 0, 0, width, height, hdc_screen, left, top, SRCCOPY | CAPTUREBLT)

    bmi = BITMAPINFOHEADER()
    bmi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bmi.biWidth = width
    bmi.biHeight = -height
    bmi.biPlanes = 1
    bmi.biBitCount = 32
    bmi.biCompression = 0

    buf_size = width * height * 4
    raw = (ctypes.c_ubyte * buf_size)()
    gdi32.GetDIBits(hdc_mem, hbmp, 0, height, raw, ctypes.byref(bmi), 0)

    gdi32.SelectObject(hdc_mem, old_obj)
    gdi32.DeleteObject(hbmp)
    gdi32.DeleteDC(hdc_mem)
    user32.ReleaseDC(0, hdc_screen)

    raw_bytes = bytes(raw)
    rgb = bytearray(width * height * 3)
    rgb[0::3] = raw_bytes[2::4]
    rgb[1::3] = raw_bytes[1::4]
    rgb[2::3] = raw_bytes[0::4]

    row_bytes = width * 3
    filtered = bytearray((row_bytes + 1) * height)
    for y in range(height):
        src_start = y * row_bytes
        dst_start = y * (row_bytes + 1)
        filtered[dst_start] = 0
        filtered[dst_start + 1 : dst_start + 1 + row_bytes] = rgb[src_start : src_start + row_bytes]

    def png_chunk(chunk_type, data):
        chunk = chunk_type + data
        return struct.pack("!I", len(data)) + chunk + struct.pack("!I", zlib.crc32(chunk) & 0xFFFFFFFF)

    ihdr = struct.pack("!IIBBBBB", width, height, 8, 2, 0, 0, 0)
    idat = zlib.compress(bytes(filtered), level=6)

    with open(out_path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n")
        f.write(png_chunk(b"IHDR", ihdr))
        f.write(png_chunk(b"IDAT", idat))
        f.write(png_chunk(b"IEND", b""))

def send_telegram_photo(file_path, caption=""):
    try:
        boundary = "----WebKitFormBoundary7MA4YWxkTrZu0gW"
        with open(file_path, "rb") as f:
            file_bytes = f.read()

        body = bytearray()
        body.extend(f"--{boundary}\r\nContent-Disposition: form-data; name=\"chat_id\"\r\n\r\n{CHAT_ID}\r\n".encode("utf-8"))
        if caption:
            body.extend(f"--{boundary}\r\nContent-Disposition: form-data; name=\"caption\"\r\n\r\n{caption}\r\n".encode("utf-8"))
        body.extend(f"--{boundary}\r\nContent-Disposition: form-data; name=\"photo\"; filename=\"screenshot.png\"\r\nContent-Type: image/png\r\n\r\n".encode("utf-8"))
        body.extend(file_bytes)
        body.extend(f"\r\n--{boundary}--\r\n".encode("utf-8"))

        url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendPhoto"
        req = urllib.request.Request(
            url,
            data=bytes(body),
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"}
        )
        urllib.request.urlopen(req, timeout=30)
    except Exception as e:
        send_telegram_message(f"❌ Ошибка отправки фото в Telegram: {e}")

def capture_and_send_screenshot():
    try:
        monitors = get_monitors()
        now_str = datetime.now().strftime("%d.%m.%Y %H:%M:%S")
        for idx, (left, top, width, height, is_primary) in enumerate(monitors, start=1):
            if os.path.exists(TEMP_SCREENSHOT):
                try:
                    os.remove(TEMP_SCREENSHOT)
                except Exception:
                    pass

            capture_region_png(left, top, width, height, TEMP_SCREENSHOT)
            if os.path.exists(TEMP_SCREENSHOT):
                tag = " (основной)" if is_primary and len(monitors) > 1 else ""
                caption = f"📸 Монитор {idx}{tag} ({width}x{height}) — {now_str}"
                send_telegram_photo(TEMP_SCREENSHOT, caption=caption)
                time.sleep(0.3)
                try:
                    os.remove(TEMP_SCREENSHOT)
                except Exception:
                    pass
            else:
                send_telegram_message(f"❌ Не удалось захватить монитор {idx}.")
    except Exception as e:
        send_telegram_message(f"❌ Ошибка скриншота: {e}")

def press_vk(vk_code, times=1):
    KEYEVENTF_KEYUP = 0x0002
    for _ in range(times):
        ctypes.windll.user32.keybd_event(vk_code, 0, 0, 0)
        ctypes.windll.user32.keybd_event(vk_code, 0, KEYEVENTF_KEYUP, 0)
        time.sleep(0.03)

class _AudioGUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]

def _make_guid(s):
    u = uuid.UUID(s)
    return _AudioGUID(u.time_low, u.time_mid, u.time_hi_version, (ctypes.c_ubyte * 8)(*u.bytes[8:]))

_CLSID_MMDeviceEnumerator = _make_guid("{BCDE0395-E52F-467C-8E3D-C4579291692E}")
_IID_IMMDeviceEnumerator  = _make_guid("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
_IID_IAudioEndpointVolume = _make_guid("{5CDF2C82-841E-4546-9722-0CF74078229A}")
_CLSID_PolicyConfigClient = _make_guid("{870AF99C-171D-4F9E-AF0D-E63DF40C2BC9}")
_IID_IPolicyConfig        = _make_guid("{F8679F50-850A-41CF-9C72-430F290290C8}")
_PKEY_FRIENDLY_NAME_FMTID = _make_guid("{A45C254E-DF1C-4EFD-8020-67D146A850E0}")

class _PROPERTYKEY(ctypes.Structure):
    _fields_ = [("fmtid", _AudioGUID), ("pid", wintypes.DWORD)]

class _PROPVARIANT(ctypes.Structure):
    _fields_ = [
        ("vt", wintypes.WORD),
        ("wReserved1", wintypes.WORD),
        ("wReserved2", wintypes.WORD),
        ("wReserved3", wintypes.WORD),
        ("pwszVal", ctypes.c_wchar_p),
        ("pad", ctypes.c_ubyte * 8),
    ]

_PKEY_Device_FriendlyName = _PROPERTYKEY(_PKEY_FRIENDLY_NAME_FMTID, 14)

def _get_endpoint_volume():
    ole32 = ctypes.oledll.ole32
    try:
        ole32.CoInitialize(None)
    except Exception:
        pass
    enum_ptr = ctypes.c_void_p()
    ole32.CoCreateInstance(
        ctypes.byref(_CLSID_MMDeviceEnumerator), None, 1,
        ctypes.byref(_IID_IMMDeviceEnumerator), ctypes.byref(enum_ptr)
    )
    vt = ctypes.cast(enum_ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    get_def = ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p))(vt[4])
    dev_ptr = ctypes.c_void_p()
    get_def(enum_ptr, 0, 1, ctypes.byref(dev_ptr))

    vt_dev = ctypes.cast(dev_ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    activate = ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, ctypes.POINTER(_AudioGUID), wintypes.DWORD, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(vt_dev[3])
    vol_ptr = ctypes.c_void_p()
    activate(dev_ptr, ctypes.byref(_IID_IAudioEndpointVolume), 1, None, ctypes.byref(vol_ptr))
    return vol_ptr

def get_volume_info():
    try:
        vol = _get_endpoint_volume()
        vt = ctypes.cast(vol, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        get_scalar = ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, ctypes.POINTER(ctypes.c_float))(vt[9])
        get_mute = ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, ctypes.POINTER(wintypes.BOOL))(vt[15])
        lvl = ctypes.c_float()
        muted = wintypes.BOOL()
        get_scalar(vol, ctypes.byref(lvl))
        get_mute(vol, ctypes.byref(muted))
        return round(lvl.value * 100), bool(muted.value)
    except Exception:
        return None, None

def change_volume(delta_pct):
    try:
        vol = _get_endpoint_volume()
        vt = ctypes.cast(vol, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        get_scalar = ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, ctypes.POINTER(ctypes.c_float))(vt[9])
        set_scalar = ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, ctypes.c_float, ctypes.c_void_p)(vt[7])
        set_mute = ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, wintypes.BOOL, ctypes.c_void_p)(vt[14])

        lvl = ctypes.c_float()
        get_scalar(vol, ctypes.byref(lvl))
        new_pct = max(0, min(100, round(lvl.value * 100) + delta_pct))
        set_scalar(vol, ctypes.c_float(new_pct / 100.0), None)
        if delta_pct > 0 and new_pct > 0:
            set_mute(vol, 0, None)
    except Exception:
        pass

def toggle_mute_direct():
    try:
        vol = _get_endpoint_volume()
        vt = ctypes.cast(vol, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        get_mute = ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, ctypes.POINTER(wintypes.BOOL))(vt[15])
        set_mute = ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, wintypes.BOOL, ctypes.c_void_p)(vt[14])

        muted = wintypes.BOOL()
        get_mute(vol, ctypes.byref(muted))
        set_mute(vol, 0 if muted.value else 1, None)
    except Exception:
        press_vk(0xAD, 1)

def _fmt_time(sec):
    sec = max(0, int(sec))
    h = sec // 3600
    m = (sec % 3600) // 60
    s = sec % 60
    if h > 0:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"

def get_media_info():
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", MEDIA_SCRIPT],
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=2.5
        )
        line = (res.stdout or "").strip()
        if not line or line == "NONE" or "|" not in line:
            return "⏹ Сейчас ничего не воспроизводится"
        parts = line.rsplit("|", 2)
        if len(parts) == 3 and parts[1].isdigit() and parts[2].isdigit():
            head = parts[0]
            pos_s = int(parts[1])
            end_s = int(parts[2])
        else:
            head = line
            pos_s = 0
            end_s = 0

        hparts = head.split("|", 2)
        status = hparts[0].strip()
        artist = hparts[1].strip() if len(hparts) > 1 else ""
        title = hparts[2].strip() if len(hparts) > 2 else ""

        track = f"{artist} — {title}" if artist and title else (title or artist or "Без названия")
        if len(track) > 55:
            track = track[:52] + "..."

        if status == "Playing":
            out = f"▶️ Играет: {track}"
        elif status == "Paused":
            out = f"⏸ На паузе: {track}"
        else:
            out = f"🎵 Медиа: {track}"

        if end_s > 0:
            out += f"\n⏱ Время: {_fmt_time(pos_s)} / {_fmt_time(end_s)}"
        return out
    except Exception:
        return "🎵 Медиа: недоступно"

def seek_media(arg):
    arg = arg.strip()
    if not arg:
        return "⚠️ Укажите время (например: 1:00 или +30)."

    mode = "abs"
    if arg.startswith("+") or arg.startswith("-"):
        mode = "rel"
        sign = -1 if arg.startswith("-") else 1
        num_str = arg[1:].strip()
        if not num_str.isdigit():
            return "⚠️ Неверный формат. Пример: +30 или -15"
        seconds = sign * int(num_str)
    else:
        parts = arg.split(":")
        try:
            if len(parts) == 1:
                seconds = int(parts[0])
            elif len(parts) == 2:
                seconds = int(parts[0]) * 60 + int(parts[1])
            elif len(parts) == 3:
                seconds = int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2])
            else:
                return "⚠️ Неверный формат. Пример: 1:00 или 1:15:30"
        except ValueError:
            return "⚠️ Неверный формат. Введите время как 1:00, 2:35 или +30"

    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", SEEK_SCRIPT, "-Mode", mode, "-Seconds", str(seconds)],
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=3.0
        )
        out = (res.stdout or "").strip()
        if out.startswith("OK|"):
            time.sleep(0.15)
            return format_media_status()
        elif "NONE" in out:
            return "⏹ Сейчас ничего не воспроизводится."
        else:
            return "⚠️ Текущий плеер не поддерживает перемотку."
    except Exception as e:
        return f"❌ Ошибка перемотки: {e}"

def get_audio_devices():
    try:
        ole32 = ctypes.oledll.ole32
        try:
            ole32.CoInitialize(None)
        except Exception:
            pass
        enum_ptr = ctypes.c_void_p()
        ole32.CoCreateInstance(
            ctypes.byref(_CLSID_MMDeviceEnumerator), None, 1,
            ctypes.byref(_IID_IMMDeviceEnumerator), ctypes.byref(enum_ptr)
        )
        vt = ctypes.cast(enum_ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        get_def = ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p))(vt[4])
        def_dev = ctypes.c_void_p()
        get_def(enum_ptr, 0, 1, ctypes.byref(def_dev))
        vt_def = ctypes.cast(def_dev, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        get_id = ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, ctypes.POINTER(ctypes.c_wchar_p))(vt_def[5])
        def_id_ptr = ctypes.c_wchar_p()
        get_id(def_dev, ctypes.byref(def_id_ptr))
        default_id = def_id_ptr.value

        enum_eps = ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, ctypes.c_int, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p))(vt[3])
        col_ptr = ctypes.c_void_p()
        enum_eps(enum_ptr, 0, 1, ctypes.byref(col_ptr))
        vt_col = ctypes.cast(col_ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        get_cnt = ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, ctypes.POINTER(wintypes.UINT))(vt_col[3])
        item_fn = ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, wintypes.UINT, ctypes.POINTER(ctypes.c_void_p))(vt_col[4])

        cnt = wintypes.UINT()
        get_cnt(col_ptr, ctypes.byref(cnt))
        devices = []
        for i in range(cnt.value):
            dev = ctypes.c_void_p()
            item_fn(col_ptr, i, ctypes.byref(dev))
            vt_d = ctypes.cast(dev, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
            get_d_id = ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, ctypes.POINTER(ctypes.c_wchar_p))(vt_d[5])
            open_ps = ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p))(vt_d[4])

            d_id_ptr = ctypes.c_wchar_p()
            get_d_id(dev, ctypes.byref(d_id_ptr))
            ps_ptr = ctypes.c_void_p()
            open_ps(dev, 0, ctypes.byref(ps_ptr))
            vt_ps = ctypes.cast(ps_ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
            get_val = ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, ctypes.POINTER(_PROPERTYKEY), ctypes.POINTER(_PROPVARIANT))(vt_ps[5])
            pv = _PROPVARIANT()
            get_val(ps_ptr, ctypes.byref(_PKEY_Device_FriendlyName), ctypes.byref(pv))
            devices.append((d_id_ptr.value, pv.pwszVal or "Аудиоустройство", d_id_ptr.value == default_id))
        return devices
    except Exception:
        return []

def switch_next_audio_device():
    devices = get_audio_devices()
    if len(devices) < 2:
        return
    idx = 0
    for i, (_, _, is_def) in enumerate(devices):
        if is_def:
            idx = (i + 1) % len(devices)
            break
    next_id = devices[idx][0]
    try:
        ole32 = ctypes.oledll.ole32
        pc = ctypes.c_void_p()
        ole32.CoCreateInstance(ctypes.byref(_CLSID_PolicyConfigClient), None, 1, ctypes.byref(_IID_IPolicyConfig), ctypes.byref(pc))
        vt = ctypes.cast(pc, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        set_def = ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, wintypes.LPCWSTR, ctypes.c_int)(vt[13])
        for role in (0, 1, 2):
            set_def(pc, next_id, role)
    except Exception:
        pass

def format_media_status():
    pct, muted = get_volume_info()
    lines = ["🎵 Медиа и звук", ""]
    if pct is not None:
        filled = max(0, min(10, round(pct / 10)))
        bar = "█" * filled + "░" * (10 - filled)
        if muted:
            lines.append(f"🔇 Звук ВЫКЛЮЧЕН (Mute) — {pct}%")
        else:
            lines.append(f"🔊 Громкость: {pct}% [{bar}]")
    else:
        lines.append("🔊 Громкость: недоступно")

    devices = get_audio_devices()
    active_name = next((name for _, name, is_def in devices if is_def), None)
    if active_name:
        if len(active_name) > 42:
            active_name = active_name[:39] + "..."
        lines.append(f"🎧 Вывод: {active_name}")

    lines.append(get_media_info())
    lines.append(f"🔁 Повтор: {'ВКЛЮЧЁН' if REPEAT_MODE else 'выкл.'}")
    return "\n".join(lines)

REPEAT_MODE = False

def _repeat_watcher():
    while True:
        try:
            if not REPEAT_MODE:
                time.sleep(2.0)
                continue

            res = subprocess.run(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", MEDIA_SCRIPT],
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=2.5
            )
            line = (res.stdout or "").strip()
            if line and line != "NONE" and "|" in line:
                parts = line.rsplit("|", 2)
                if len(parts) == 3 and parts[1].isdigit() and parts[2].isdigit():
                    status = parts[0].split("|", 1)[0].strip()
                    pos_s = int(parts[1])
                    end_s = int(parts[2])
                    if end_s > 5 and pos_s >= end_s - 2:
                        subprocess.run(
                            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", SEEK_SCRIPT, "-Mode", "abs", "-Seconds", "0"],
                            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0,
                            capture_output=True,
                            timeout=3.0
                        )
                        if status != "Playing":
                            time.sleep(0.2)
                            press_vk(0xB3, 1)  # VK_MEDIA_PLAY_PAUSE
                        time.sleep(3.5)
                        continue
        except Exception:
            pass
        time.sleep(2.0)

def restart_rustdesk():
    if not os.path.exists(RUSTDESK_PATH):
        return False
    try:
        subprocess.run(
            ["taskkill", "/F", "/IM", "RustDesk.exe"],
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL
        )
        time.sleep(0.5)
        subprocess.Popen(
            [RUSTDESK_PATH],
            creationflags=subprocess.DETACHED_PROCESS if os.name == 'nt' else 0
        )
        return True
    except Exception:
        return False

CURRENT_PLAYLIST = {"list_id": "", "host": "https://www.youtube.com", "items": []}
BOT_CHROME_HWND = None

def _get_chrome_hwnds():
    user32 = ctypes.windll.user32
    hwnds = set()
    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd, lparam):
        if not user32.IsWindowVisible(hwnd) or user32.GetWindowTextLengthW(hwnd) == 0:
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if _get_proc_name_by_pid(pid.value).lower() == "chrome.exe":
            hwnds.add(hwnd)
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)
    return hwnds

def _open_in_bot_chrome_window(target_url):
    global BOT_CHROME_HWND
    user32 = ctypes.windll.user32

    # Если предыдущее окно бота ещё открыто — аккуратно закрываем только его
    if BOT_CHROME_HWND and user32.IsWindow(BOT_CHROME_HWND):
        user32.PostMessageW(BOT_CHROME_HWND, 0x0010, 0, 0)  # WM_CLOSE
        for _ in range(15):
            if not user32.IsWindow(BOT_CHROME_HWND):
                break
            time.sleep(0.05)
        BOT_CHROME_HWND = None

    before = _get_chrome_hwnds()
    subprocess.Popen(
        [CHROME_PATH, "--new-window", target_url],
        creationflags=subprocess.DETACHED_PROCESS if os.name == "nt" else 0,
    )

    # Запоминаем HWND нового окна бота, чтобы следующее видео открылось вместо него
    for _ in range(25):
        time.sleep(0.1)
        after = _get_chrome_hwnds()
        diff = after - before
        if diff:
            BOT_CHROME_HWND = next(iter(diff))
            break

def _fetch_html(url):
    try:
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
                "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
            },
        )
        with urllib.request.urlopen(req, timeout=6) as resp:
            return resp.read().decode("utf-8", errors="ignore")
    except Exception:
        return ""

def _fetch_first_youtube_video_id(url):
    html = _fetch_html(url)
    if not html:
        return None
    m = re.search(r'"videoId":"([a-zA-Z0-9_-]{11})"', html)
    return m.group(1) if m else None

def _unescape_yt_title(raw_title):
    try:
        t = json.loads(f'"{raw_title}"')
    except Exception:
        t = raw_title
    t = t.replace("|", " ").replace('"', "").replace("\n", " ").replace("\r", " ").strip()
    return t

def _extract_playlist_items(html, renderer_name):
    items = []
    seen = set()
    pattern = rf'"{renderer_name}":\{{"videoId":"([a-zA-Z0-9_-]{{11}})".*?"title":\{{(?:"runs":\[\{{"text":"([^"\\]*(?:\\.[^"\\]*)*)"\}}|"simpleText":"([^"\\]*(?:\\.[^"\\]*)*)")'
    for m in re.finditer(pattern, html):
        vid = m.group(1)
        raw_t = m.group(2) if m.group(2) is not None else m.group(3)
        if vid not in seen and raw_t:
            seen.add(vid)
            title = _unescape_yt_title(raw_t)
            items.append((vid, title))
            if len(items) >= 48:
                break
    return items

def _load_youtube_playlist(list_id, watch_url=None, host="https://www.youtube.com"):
    html = _fetch_html(f"https://www.youtube.com/playlist?list={list_id}")
    items = _extract_playlist_items(html, "playlistVideoRenderer") if html else []
    if not items and watch_url:
        html2 = _fetch_html(watch_url)
        if html2:
            items = _extract_playlist_items(html2, "playlistPanelVideoRenderer")
    if items:
        CURRENT_PLAYLIST["list_id"] = list_id
        CURRENT_PLAYLIST["host"] = host
        CURRENT_PLAYLIST["items"] = items
    return len(items)

def get_playlist_page(page=1, per_page=6):
    items = CURRENT_PLAYLIST["items"]
    if not items:
        return "EMPTY"
    total_pages = (len(items) + per_page - 1) // per_page
    page = max(1, min(total_pages, page))
    start = (page - 1) * per_page
    chunk = items[start : start + per_page]
    parts = [str(page), str(total_pages)]
    for i, (_, title) in enumerate(chunk, start=start + 1):
        short_t = title[:19] + "…" if len(title) > 20 else title
        parts.append(f"{i}. {short_t}")
    return "|".join(parts)

def play_playlist_index(idx):
    items = CURRENT_PLAYLIST["items"]
    list_id = CURRENT_PLAYLIST["list_id"]
    host = CURRENT_PLAYLIST["host"]
    if not items or idx < 1 or idx > len(items):
        return "⚠️ Трек не найден в текущем плейлисте."
    vid, title = items[idx - 1]
    url = f"{host}/watch?v={vid}&list={list_id}&index={idx}"
    try:
        _open_in_bot_chrome_window(url)
        short_t = title[:55] + "..." if len(title) > 58 else title
        return f"▶️ Включаю #{idx}: {short_t}"
    except Exception as e:
        return f"❌ Не удалось запустить Chrome: {e}"

def play_youtube_song(query):
    query = query.strip()
    if not query:
        return "⚠️ Укажите название песни или ссылку."
    if not os.path.exists(CHROME_PATH):
        return "❌ Не найден Google Chrome на ПК."

    # Если передана прямая ссылка — сразу открываем её в окне бота
    url_match = re.search(r'(https?://\S+)', query)
    if url_match:
        target_url = url_match.group(1)
        host = "https://music.youtube.com" if "music.youtube.com" in target_url else "https://www.youtube.com"
        list_match = re.search(r'[?&]list=([a-zA-Z0-9_-]+)', target_url)
        pl_count = 0

        if list_match:
            list_id = list_match.group(1)
            pl_count = _load_youtube_playlist(list_id, watch_url=target_url, host=host)
            if "/playlist" in target_url and pl_count > 0:
                first_vid = CURRENT_PLAYLIST["items"][0][0]
                target_url = f"{host}/watch?v={first_vid}&list={list_id}"

        try:
            _open_in_bot_chrome_window(target_url)
            if pl_count > 0:
                return f"PLAYLIST|{pl_count}|{target_url}"
            return f"▶️ Открываю ссылку в окне Chrome:@@{target_url}"
        except Exception as e:
            return f"❌ Не удалось запустить Chrome: {e}"

    encoded = urllib.parse.quote_plus(query)
    search_url = f"https://www.youtube.com/results?search_query={encoded}"
    vid = _fetch_first_youtube_video_id(search_url)
    target_url = f"https://www.youtube.com/watch?v={vid}" if vid else search_url

    try:
        _open_in_bot_chrome_window(target_url)
        if vid:
            return f"▶️ Включаю в окне Chrome:@@{target_url}"
        return f"🔍 Открыл поиск YouTube в новом окне Chrome: {query}"
    except Exception as e:
        return f"❌ Не удалось запустить Chrome: {e}"

def handle_client(conn):
    try:
        conn.settimeout(8.0)
        data = conn.recv(1024)
        if not data:
            conn.close()
            return
        cmd = data.decode("utf-8", errors="ignore").strip()

        if cmd == "PING":
            stats = get_stats_text()
            reply = stats.replace("\n", "@@") + "\n"
            conn.sendall(reply.encode("utf-8"))

        elif cmd == "SHUTDOWN":
            conn.sendall(b"OK\n")
            conn.close()
            time.sleep(1)
            os.system("shutdown /s /f /t 1")
            return

        elif cmd == "RESTART":
            conn.sendall(b"OK\n")
            conn.close()
            time.sleep(1)
            os.system("shutdown /r /f /t 1")
            return

        elif cmd == "SLEEP":
            conn.sendall(b"OK\n")
            conn.close()
            time.sleep(1)
            os.system("rundll32.exe powrprof.dll,SetSuspendState 0,1,0")
            return

        elif cmd.startswith("TIMER "):
            try:
                sec = int(cmd.split()[1])
                os.system("shutdown /a >nul 2>&1")
                os.system(f"shutdown /s /f /t {sec}")
                conn.sendall(b"OK\n")
            except Exception:
                conn.sendall(b"ERR\n")

        elif cmd == "TIMER_CANCEL":
            os.system("shutdown /a >nul 2>&1")
            conn.sendall(b"OK\n")

        elif cmd == "LOCK":
            conn.sendall(b"OK\n")
            os.system("rundll32.exe user32.dll,LockWorkStation")

        elif cmd == "MEDIA_STATUS":
            reply = format_media_status().replace("\n", "@@") + "\n"
            conn.sendall(reply.encode("utf-8"))

        elif cmd == "MUTE":
            toggle_mute_direct()
            reply = format_media_status().replace("\n", "@@") + "\n"
            conn.sendall(reply.encode("utf-8"))

        elif cmd == "VOL_UP":
            change_volume(10)
            reply = format_media_status().replace("\n", "@@") + "\n"
            conn.sendall(reply.encode("utf-8"))

        elif cmd == "VOL_DOWN":
            change_volume(-10)
            reply = format_media_status().replace("\n", "@@") + "\n"
            conn.sendall(reply.encode("utf-8"))

        elif cmd == "PLAY_PAUSE":
            press_vk(0xB3, 1)  # VK_MEDIA_PLAY_PAUSE
            time.sleep(0.25)
            reply = format_media_status().replace("\n", "@@") + "\n"
            conn.sendall(reply.encode("utf-8"))

        elif cmd == "PREV_TRACK":
            press_vk(0xB1, 1)  # VK_MEDIA_PREV_TRACK
            time.sleep(0.25)
            reply = format_media_status().replace("\n", "@@") + "\n"
            conn.sendall(reply.encode("utf-8"))

        elif cmd == "NEXT_TRACK":
            press_vk(0xB0, 1)  # VK_MEDIA_NEXT_TRACK
            time.sleep(0.25)
            reply = format_media_status().replace("\n", "@@") + "\n"
            conn.sendall(reply.encode("utf-8"))

        elif cmd == "AUDIO_NEXT":
            switch_next_audio_device()
            time.sleep(0.15)
            reply = format_media_status().replace("\n", "@@") + "\n"
            conn.sendall(reply.encode("utf-8"))

        elif cmd == "REPEAT":
            global REPEAT_MODE
            REPEAT_MODE = not REPEAT_MODE
            reply = format_media_status().replace("\n", "@@") + "\n"
            conn.sendall(reply.encode("utf-8"))

        elif cmd.startswith("SEEK "):
            arg = cmd[5:].strip()
            reply = seek_media(arg).replace("\n", "@@") + "\n"
            conn.sendall(reply.encode("utf-8"))

        elif cmd.startswith("PLAY_SONG "):
            query = cmd[10:].strip()
            reply = play_youtube_song(query).replace("\n", "@@") + "\n"
            conn.sendall(reply.encode("utf-8"))

        elif cmd.startswith("GET_PLAYLIST "):
            try:
                pg = int(cmd[13:].strip())
            except Exception:
                pg = 1
            reply = get_playlist_page(pg) + "\n"
            conn.sendall(reply.encode("utf-8"))

        elif cmd.startswith("PLAY_INDEX "):
            try:
                idx = int(cmd[11:].strip())
            except Exception:
                idx = 0
            reply = play_playlist_index(idx).replace("\n", "@@") + "\n"
            conn.sendall(reply.encode("utf-8"))

        elif cmd == "SCREEN_OFF":
            conn.sendall(b"OK\n")
            ctypes.windll.user32.PostMessageW(0xFFFF, 0x0112, 0xF170, 2)

        elif cmd == "GET_APPS":
            apps = get_visible_apps(8)
            reply = (",".join(apps) if apps else "NONE") + "\n"
            conn.sendall(reply.encode("utf-8"))

        elif cmd.startswith("KILL "):
            app_name = cmd[5:].strip()
            ok = kill_app(app_name)
            conn.sendall(b"OK\n" if ok else b"ERR\n")

        elif cmd == "RUSTDESK":
            ok = restart_rustdesk()
            conn.sendall(b"OK\n" if ok else b"ERR\n")

        elif cmd == "SCREENSHOT":
            conn.sendall(b"OK\n")
            conn.close()
            capture_and_send_screenshot()
            return

        else:
            conn.sendall(b"UNKNOWN\n")

    except Exception:
        pass
    finally:
        try:
            conn.close()
        except Exception:
            pass

def tcp_server():
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("0.0.0.0", PORT))
    server.listen(5)
    while True:
        try:
            conn, addr = server.accept()
            t = threading.Thread(target=handle_client, args=(conn,))
            t.daemon = True
            t.start()
        except Exception:
            time.sleep(1)

def udp_discovery_server():
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("0.0.0.0", PORT))
        while True:
            try:
                data, addr = sock.recvfrom(512)
                if data:
                    sock.sendto(b"PONG\n", addr)
            except Exception:
                time.sleep(1)
    except Exception:
        pass

def register_bot_commands():
    commands = [
        {"command": "start", "description": "Главное меню с кнопками"},
        {"command": "wol", "description": "Включить ПК (Wake-on-LAN)"},
        {"command": "ping", "description": "Состояние ПК (CPU, ОЗУ, диски, окна)"},
        {"command": "screenshot", "description": "Скриншот всех мониторов"},
        {"command": "media", "description": "Управление звуком и плеером"},
        {"command": "play", "description": "Включить песню на YouTube (/play название)"},
        {"command": "playlist", "description": "Треки текущего плейлиста"},
        {"command": "seek", "description": "Перемотать видео/трек (/seek 1:00)"},
        {"command": "repeat", "description": "Включить/выключить повтор трека"},
        {"command": "apps", "description": "Запущенные программы и закрытие"},
        {"command": "timer", "description": "Таймер выключения ПК"},
        {"command": "sleep", "description": "Перевести ПК в спящий режим"},
        {"command": "screen_off", "description": "Погасить мониторы (без сна)"},
        {"command": "lock", "description": "Заблокировать экран (Win + L)"},
        {"command": "restart", "description": "Перезагрузить ПК"},
        {"command": "shutdown", "description": "Выключить ПК"},
        {"command": "rustdesk", "description": "Перезапустить RustDesk"},
        {"command": "status", "description": "Статус платы ESP8266"},
        {"command": "reboot_board", "description": "Перезагрузить плату ESP8266"},
    ]
    try:
        url = f"https://api.telegram.org/bot{BOT_TOKEN}/setMyCommands"
        payload = json.dumps({"commands": commands}, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=payload,
            headers={"Content-Type": "application/json; charset=utf-8"}
        )
        urllib.request.urlopen(req, timeout=8)
    except Exception:
        pass

def run():
    t_udp = threading.Thread(target=udp_discovery_server)
    t_udp.daemon = True
    t_udp.start()

    t_rep = threading.Thread(target=_repeat_watcher)
    t_rep.daemon = True
    t_rep.start()

    t_wake = threading.Thread(target=_sleep_wake_watcher)
    t_wake.daemon = True
    t_wake.start()

    time.sleep(2)
    register_bot_commands()
    now_str = datetime.now().strftime("%d.%m.%Y %H:%M:%S")
    send_telegram_message(f"🟢 Компьютер успешно запустился и в сети!\n🕒 Время: {now_str}")

    tcp_server()

if __name__ == "__main__":
    run()
