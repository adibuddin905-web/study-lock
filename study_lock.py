"""
StudyLock - focus sessions for Windows
--------------------------------------
Two separate modes:
  * Self Study : full-screen lock, PDF reader (scroll, highlight, draw, saved into the original file),
                 study audio, doubts
  * Lecture    : full-screen lock with a YouTube lecture (pause / resume / seek) and an optional PDF
                 beside it (split screen, adjustable)
Prayer break and Break (meals, toilet...) pause everything (timer, video, audio); the screen stays locked.
Video speed 0.5x-3x with configurable shortcuts. The sidebar 'Update' button updates the exe in place.
Scientific calculator (sidebar page, lock screen and study room) and a laser pointer in the PDF reader.
Plus stopwatch and Day-based progress: Day 1, Day 2... (not calendar dates), each with its own self study,
lecture, prayer and break time; Day / Week / Month / Quarter / Custom summaries.

Two operating modes (sidebar, MODE):
  * Tapasya   : the strict mode - full-screen lock, key blocking, no early exit (as before).
  * Sangharsh : normal mode - no lock, no key blocking, no full-screen takeover. You can use the
                computer freely. You can switch Sangharsh -> Tapasya during a session, never the
                other way round (a running Tapasya session cannot be unlocked).
'Invert colors' (sidebar and lock screen) flips the whole interface between dark and light.

PDF reading in both modes: 'Open PDF' in the study room (any PDF from the PC), 'Read PDF' on the lock screen,
'Read a PDF from my PC' in the Sangharsh window. Every PDF remembers its last page and zoom.
DOUBT SOLVING (Tapasya only): a study-only browser inside the study room. The program checks every question,
searches itself, shows only allow-listed study sites as clean pages and only approved study videos.
Anything it cannot recognise as study material is refused with a short message.
Offline spelling help (also Hinglish), instant study suggestions, ranked web results, study videos with related
videos, and a history of study searches - no accounts, no API keys, nothing paid.

Needs Python 3.9+ (Windows). The study room uses 'pywebview' (Edge WebView2) and 'pymupdf'
(PDF engine); the GitHub build installs both for you.
Run:  pythonw study_lock.py
"""
import sys, os, json, time, ctypes, re, queue, secrets, threading, subprocess, collections, math, base64, tempfile
import http.server
import urllib.parse
import urllib.request
import urllib.error
import html
from html.parser import HTMLParser
from collections import OrderedDict
import datetime as dt
import tkinter as tk
from tkinter import filedialog, messagebox
from tkinter import font as tkfont

IS_WIN = sys.platform.startswith("win")
APP_NAME = "StudyLock"
DATA_FILE = os.path.join(os.path.expanduser("~"), ".study_lock_data.json")
PLAYER_LOG = os.path.join(os.path.expanduser("~"), ".study_lock_player.log")
AI_STORE = os.path.join(os.path.expanduser("~"), ".study_lock_ai")      # the AI helper's own saved logins (cookies)
AI_SITES = {"claude": "https://claude.ai/new", "chatgpt": "https://chatgpt.com/"}
CHROME_PROFILE_DEFAULT = "Profile 64"
PLANNER_DEFAULT = "https://docs.google.com/spreadsheets/d/1HyuFXtrpxvQADsOpgLUcK0d9kdhSN2_kmzdL9V5B3QA/edit?gid=546455284"
PLANNER_PREFIX = "https://docs.google.com/spreadsheets/"


def chrome_exe():
    """Path of chrome.exe on Windows (None when Chrome is not installed)."""
    cands = []
    for env in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        base = os.environ.get(env)
        if base:
            cands.append(os.path.join(base, "Google", "Chrome", "Application", "chrome.exe"))
    for c in cands:
        if os.path.isfile(c):
            return c
    import shutil
    return shutil.which("chrome") or shutil.which("chrome.exe")


def chrome_profile_ok(name):
    base = os.environ.get("LOCALAPPDATA") or ""
    return bool(name) and os.path.isdir(os.path.join(base, "Google", "Chrome", "User Data", name))


def win_chrome_windows():
    """Handles of the visible Chrome windows (Windows only)."""
    out = set()
    if not IS_WIN:
        return out
    try:
        user32 = _user32()
        proc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

        def cb(h, _):
            if user32.IsWindowVisible(h):
                buf = ctypes.create_unicode_buffer(256)
                user32.GetClassNameW(h, buf, 256)
                if buf.value == "Chrome_WidgetWin_1":
                    out.add(h)
            return True
        user32.EnumWindows(proc(cb), 0)
    except Exception:
        pass
    return out


def win_taskmgr():
    """Handle of the visible Task Manager window (the emergency exit), or 0. Found by its window class, so it works
    although Task Manager runs with administrator rights."""
    if not IS_WIN:
        return 0
    try:
        from ctypes import wintypes
        u = ctypes.windll.user32
        u.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
        u.FindWindowW.restype = wintypes.HWND
        for cls, title in (("TaskManagerWindow", None), (None, "Task Manager")):
            h = u.FindWindowW(cls, title)
            if h and u.IsWindowVisible(h):
                return int(h)
    except Exception:
        pass
    return 0


def win_topmost_of(pids):
    """Visible always-on-top windows that belong to these process ids (our lock, study room, AI and planner windows)."""
    out = []
    if not IS_WIN or not pids:
        return out
    try:
        from ctypes import wintypes
        u = ctypes.windll.user32
        u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        u.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        proc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

        def cb(h, _):
            if u.IsWindowVisible(h):
                pid = wintypes.DWORD(0)
                u.GetWindowThreadProcessId(h, ctypes.byref(pid))
                if pid.value in pids and (u.GetWindowLongW(h, -20) & 0x8):        # WS_EX_TOPMOST
                    out.append(int(h))
            return True
        u.EnumWindows(proc(cb), 0)
    except Exception:
        pass
    return out


def win_set_topmost(h, on):
    try:
        u = _user32()
        u.SetWindowPos(h, ctypes.c_void_p(-1 if on else -2), 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)   # TOPMOST / NOTOPMOST, no move/size/activate
    except Exception as e:
        ds_log(f"taskmgr: could not change a window's layer: {e}")


def win_send_back(h):
    """Behind every normal window. Taking 'always on top' away is not enough: Windows then puts the window at the TOP
    of the normal windows, which is still above Task Manager."""
    try:
        u = _user32()
        u.SetWindowPos(h, ctypes.c_void_p(1), 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)           # HWND_BOTTOM, no move/size/activate
    except Exception as e:
        ds_log(f"taskmgr: could not send a window to the back: {e}")


def _user32():
    """user32 with proper 64-bit argument types (without them HWND_TOPMOST = -1 is passed as a 32-bit number and ignored)."""
    from ctypes import wintypes
    u = ctypes.windll.user32
    if not getattr(u, "_sl_typed", False):
        u.IsWindow.argtypes = [wintypes.HWND]
        u.IsWindowVisible.argtypes = [wintypes.HWND]
        u.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT]
        u.SetForegroundWindow.argtypes = [wintypes.HWND]
        u.BringWindowToTop.argtypes = [wintypes.HWND]
        u.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        u.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        u._sl_typed = True
    return u


def ds_log(msg):
    try:
        with open(PLAYER_LOG, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S") + " " + str(msg) + "\n")
    except Exception:
        pass


def win_window_alive(h):
    try:
        u = _user32()
        return bool(u.IsWindow(h)) and bool(u.IsWindowVisible(h))
    except Exception:
        return False


def win_make_top(h):
    try:
        u = _user32()
        u.ShowWindow(h, 9)                                                  # SW_RESTORE
        u.SetWindowPos(h, ctypes.c_void_p(-1), 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0040)   # HWND_TOPMOST, keep size/position, show
        u.BringWindowToTop(h)
        u.SetForegroundWindow(h)
    except Exception as e:
        ds_log(f"chrome window could not be brought to the front: {e}")


def win_close(h):
    try:
        _user32().PostMessageW(h, 0x0010, 0, 0)                            # WM_CLOSE
    except Exception:
        pass
GITHUB_REPO = "adibuddin905-web/study-lock"
UPDATE_API = f"https://api.github.com/repos/{GITHUB_REPO}/releases/tags/latest"
MIN_EXE_BYTES = 5_000_000
try:
    from build_id import BUILD_ID          # written by the GitHub build
except Exception:
    BUILD_ID = "dev"
STREAK_MIN_MINUTES = 30          # a Day counts for the streak after this much study
DAY_CATS = ("self", "lec", "pray", "brk")
DAY_NAMES = {"self": "Self study", "lec": "Lecture", "pray": "Prayer", "brk": "Break"}
DAY_GAP = 30                     # seconds: activity closer together than this is one continuous session
DAY_HOURS_DEFAULT = 16           # length of one Day (changeable in Day settings)

# ----------------------------------------------------------------- theme (dark / inverted = light)
FONT = "Segoe UI"
THEMES = {
    "dark": {
        "BG": "#0d1117", "SIDEBAR": "#010409", "SURFACE": "#161b22", "SURFACE2": "#21262d",
        "BORDER": "#30363d", "TRACK": "#262c36", "TEXT": "#e6edf3", "MUTED": "#8b949e",
        "ACC": "#4f8cff", "ACC_H": "#6ea0ff", "VIOLET": "#a371f7", "GOOD": "#3fb950",
        "WARN": "#d29922", "DANGER": "#f85149", "LOCK_BG": "#010409",
        "DIS_BG": "#1b2028", "DIS_FG": "#5b626c",
        "btn": {
            "primary":   ("#4f8cff", "#ffffff", "#6ea0ff"),
            "violet":    ("#a371f7", "#ffffff", "#b68cff"),
            "secondary": ("#21262d", "#e6edf3", "#30363d"),
            "danger":    ("#3d1417", "#f85149", "#59191d"),
            "success":   ("#10361c", "#3fb950", "#17502a"),
            "warn":      ("#3b2a08", "#d29922", "#563d0c"),
        },
    },
    "light": {       # the inverted interface: lightness flipped, accents darkened so text stays readable
        "BG": "#f0f3f6", "SIDEBAR": "#fbfcfd", "SURFACE": "#e6eaee", "SURFACE2": "#d8dee4",
        "BORDER": "#c4ccd4", "TRACK": "#d0d7de", "TEXT": "#1f2328", "MUTED": "#57606a",
        "ACC": "#1a5fd0", "ACC_H": "#2f74e6", "VIOLET": "#7c3aed", "GOOD": "#1a7f37",
        "WARN": "#9a6700", "DANGER": "#cf222e", "LOCK_BG": "#fbfcfd",
        "DIS_BG": "#e1e6eb", "DIS_FG": "#8c959f",
        "btn": {
            "primary":   ("#1a5fd0", "#ffffff", "#2f74e6"),
            "violet":    ("#7c3aed", "#ffffff", "#8b5cf6"),
            "secondary": ("#d8dee4", "#1f2328", "#c4ccd4"),
            "danger":    ("#ffd8d3", "#cf222e", "#ffc1ba"),
            "success":   ("#c8f0d2", "#1a7f37", "#aee6bc"),
            "warn":      ("#f7e9a8", "#9a6700", "#efdc85"),
        },
    },
}
THEME_COLOR_KEYS = ("BG", "SIDEBAR", "SURFACE", "SURFACE2", "BORDER", "TRACK", "TEXT", "MUTED", "ACC",
                    "ACC_H", "VIOLET", "GOOD", "WARN", "DANGER", "LOCK_BG")
BTN_KINDS = {}
THEME = "dark"


def set_theme(name):
    """Switch the module-level colour constants (BG, TEXT, ACC ...) to the 'dark' or 'light' palette."""
    global THEME, DIS_BG, DIS_FG
    p = THEMES[name]
    THEME = name
    g = globals()
    for k in THEME_COLOR_KEYS:
        g[k] = p[k]
    DIS_BG, DIS_FG = p["DIS_BG"], p["DIS_FG"]
    BTN_KINDS.clear()
    BTN_KINDS.update(p["btn"])


def theme_map(old, new):
    """{old colour: new colour} for every theme colour (lower-case hex), used to recolour live widgets."""
    a, b = THEMES[old], THEMES[new]
    m = {a[k].lower(): b[k].lower() for k in THEME_COLOR_KEYS}
    m[a["DIS_BG"].lower()] = b["DIS_BG"].lower()
    m[a["DIS_FG"].lower()] = b["DIS_FG"].lower()
    return m


set_theme("dark")


# ----------------------------------------------------------------- helpers
def hms(s):
    s = max(0, int(s))
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"

def ms(s):
    s = max(0, int(s + 0.999))
    return f"{s // 60:02d}:{s % 60:02d}"

def hm(s):
    s = int(s)
    return f"{s // 3600}h {s % 3600 // 60:02d}m"

def vt(sec):
    sec = max(0, int(sec))
    h, m, x = sec // 3600, sec % 3600 // 60, sec % 60
    return f"{h}:{m:02d}:{x:02d}" if h else f"{m}:{x:02d}"

# ----------------------------------------------------------------- calculator engine (no eval)
_CALC_TOK = re.compile(r"\s*(?:(\d+\.?\d*(?:[eE][+-]?\d+)?|\.\d+(?:[eE][+-]?\d+)?)|([A-Za-z]+)|(.))")


def calc_eval(src, deg=True, ans=0.0):
    """Safe scientific-calculator parser. Raises ValueError (or a math error) for bad input."""
    s = (src or "")
    for a, b in (("\u00d7", "*"), ("\u00f7", "/"), ("\u2212", "-"), ("\u03c0", "pi"), ("\u221a", "sqrt"),
                 ("**", "^")):
        s = s.replace(a, b)
    toks, pos = [], 0
    while pos < len(s):
        m = _CALC_TOK.match(s, pos)
        if not m:
            break
        pos = m.end()
        if m.group(1) is not None:
            toks.append(("n", float(m.group(1))))
        elif m.group(2) is not None:
            toks.append(("i", m.group(2).lower()))
        elif m.group(3) is not None and m.group(3).strip():
            toks.append(("o", m.group(3)))
    if not toks:
        raise ValueError("empty")
    st = {"p": 0}
    k = (math.pi / 180.0) if deg else 1.0

    def fact(v):
        if v < 0 or v != int(v) or v > 170:
            raise ValueError("factorial")
        return float(math.factorial(int(v)))

    def tan(x):
        if abs(math.cos(x * k)) < 1e-12:
            raise ValueError("tan undefined")
        return math.tan(x * k)

    consts = {"pi": math.pi, "e": math.e}
    funcs = {
        "sin": lambda x: math.sin(x * k), "cos": lambda x: math.cos(x * k), "tan": tan,
        "asin": lambda x: math.asin(x) / k, "acos": lambda x: math.acos(x) / k, "atan": lambda x: math.atan(x) / k,
        "sinh": math.sinh, "cosh": math.cosh, "tanh": math.tanh,
        "ln": math.log, "log": math.log10, "sqrt": math.sqrt, "cbrt": lambda x: math.copysign(abs(x) ** (1 / 3), x),
        "abs": abs, "exp": math.exp, "floor": math.floor, "ceil": math.ceil,
        "round": lambda x: math.floor(x + 0.5), "fact": fact,
    }

    def isop(v):
        p = st["p"]
        return p < len(toks) and toks[p][0] == "o" and toks[p][1] == v

    def starts_operand():
        p = st["p"]
        return p < len(toks) and (toks[p][0] in ("n", "i") or (toks[p][0] == "o" and toks[p][1] == "("))

    def expr():
        v = term()
        while isop("+") or isop("-"):
            o = toks[st["p"]][1]
            st["p"] += 1
            r = term()
            v = v + r if o == "+" else v - r
        return v

    def term():
        v = unary()
        while True:
            if isop("*") or isop("/"):
                o = toks[st["p"]][1]
                st["p"] += 1
                r = unary()
                v = v * r if o == "*" else v / r
            elif starts_operand():
                p = st["p"]
                if toks[p][0] == "n" and toks[p - 1][0] == "n":
                    raise ValueError("two numbers in a row")
                v = v * unary()
            else:
                return v

    def unary():
        if isop("-"):
            st["p"] += 1
            return -unary()
        if isop("+"):
            st["p"] += 1
            return unary()
        return power()

    def power():
        b = postfix()
        if isop("^"):
            st["p"] += 1
            return math.pow(b, unary())
        return b

    def postfix():
        v = primary()
        while True:
            if isop("!"):
                st["p"] += 1
                v = fact(v)
            elif isop("%"):
                st["p"] += 1
                v = v / 100.0
            else:
                return v

    def primary():
        p = st["p"]
        if p >= len(toks):
            raise ValueError("syntax")
        t, v = toks[p]
        if t == "n":
            st["p"] += 1
            return v
        if t == "o" and v == "(":
            st["p"] += 1
            r = expr()
            if not isop(")"):
                raise ValueError("syntax")
            st["p"] += 1
            return r
        if t == "i":
            st["p"] += 1
            if v in consts:
                return consts[v]
            if v == "ans":
                return float(ans)
            f = funcs.get(v)
            if f is None:
                raise ValueError("unknown " + v)
            if isop("("):
                st["p"] += 1
                a = expr()
                if not isop(")"):
                    raise ValueError("syntax")
                st["p"] += 1
            else:
                a = power()
            return f(a)
        raise ValueError("syntax")

    result = expr()
    if st["p"] != len(toks):
        raise ValueError("syntax")
    return float(result)


def calc_fmt(v):
    if v != v or v in (float("inf"), float("-inf")):
        return "Error"
    if abs(v) < 1e-12:
        return "0"
    r = float(f"{v:.12g}")
    text = repr(r)
    return text[:-2] if text.endswith(".0") else text


def today_key():
    return dt.date.today().isoformat()


# ----- Days: "Day 1, Day 2 ..." instead of calendar dates. A Day starts with the first counted second of a
# session and lasts `day_len` seconds; a NEW session after that starts the next Day. A session that is still
# running when the length is reached simply stays in the same Day.
def _num(x):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return 0.0
    return v if (v == v and 0.0 < v < 1e10) else 0.0


def new_daylog(legacy_self=0.0, legacy_lec=0.0):
    return {"v": 1, "day1": "", "days": [], "last": 0.0,
            "legacy": {"self": float(legacy_self), "lec": float(legacy_lec)}}


def parse_day1(text):
    """'' -> '' (count from the first recorded Day); 2026-11-29 / 29-11-2026 / 29/11/2026 -> ISO date; else None."""
    t = str(text or "").strip()
    if not t:
        return ""
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%d.%m.%Y"):
        try:
            return dt.datetime.strptime(t, fmt).date().isoformat()
        except ValueError:
            pass
    return None


def clean_daylog(dl, days=None, days_lec=None):
    """Make sure the stored Day log is well formed. The first time (no log yet) the old calendar hours become
    the 'Earlier' bucket, which is shown separately and is not part of any Day."""
    if not isinstance(dl, dict) or dl.get("v") != 1:
        tot = sum(_num(v) for v in days.values()) if isinstance(days, dict) else 0.0
        lec = sum(_num(v) for v in days_lec.values()) if isinstance(days_lec, dict) else 0.0
        lec = min(lec, tot)
        return new_daylog(tot - lec, lec)
    out = new_daylog()
    d1 = parse_day1(dl.get("day1")) if isinstance(dl.get("day1"), str) else ""
    out["day1"] = d1 or ""
    out["last"] = _num(dl.get("last"))
    lg = dl.get("legacy")
    if isinstance(lg, dict):
        out["legacy"] = {"self": _num(lg.get("self")), "lec": _num(lg.get("lec"))}
    recs = dl.get("days")
    for r in recs if isinstance(recs, list) else []:
        if isinstance(r, dict) and _num(r.get("s")) > 0:
            rec = {"s": float(r["s"])}
            for c in DAY_CATS:
                rec[c] = _num(r.get(c))
            if isinstance(r.get("plan"), dict):
                rec["plan"] = clean_plan(r["plan"])
            out["days"].append(rec)
    out["days"].sort(key=lambda r: r["s"])
    return out


LIMIT_CATS = ("pray", "brk")          # Prayer and Break have a limit (staying under it is good)
TARGET_CATS = ("lec", "self")         # Lecture and Self study have a target (reaching it is good)


def clean_plan(p, default_h=DAY_HOURS_DEFAULT):
    """A Day's plan: its length in hours plus optional targets (lec, self) and limits (pray, brk), all in hours.
    0 = not set."""
    p = p if isinstance(p, dict) else {}

    def f(k, lo, hi, d):
        try:
            v = float(p.get(k, d))
        except (TypeError, ValueError):
            v = d
        if v != v:
            v = d
        return max(lo, min(hi, v))
    return {"h": f("h", 0.5, 48.0, float(default_h)), "lec": f("lec", 0.0, 48.0, 0.0), "self": f("self", 0.0, 48.0, 0.0),
            "pray": f("pray", 0.0, 48.0, 0.0), "brk": f("brk", 0.0, 48.0, 0.0)}


def plan_of(rec, default_h=DAY_HOURS_DEFAULT):
    return clean_plan(rec.get("plan"), default_h)


def day_end(rec, default_h=DAY_HOURS_DEFAULT):
    return rec["s"] + plan_of(rec, default_h)["h"] * 3600


def new_day_rec(now, plan):
    return {"s": float(now), "self": 0.0, "lec": 0.0, "pray": 0.0, "brk": 0.0, "plan": dict(plan)}


def day_add(dl, cat, sec, now, day_len):
    """Add `sec` seconds of `cat` to the current Day. When the last Day's own length is over, a NEW session starts the
    next Day, which copies the previous Day's plan (a session still running at that moment stays in its Day)."""
    if cat not in DAY_CATS or not (sec > 0):
        return None
    days = dl["days"]
    cur = days[-1] if days else None
    dh = day_len / 3600.0
    if cur is None or (now >= day_end(cur, dh) and now - dl.get("last", 0.0) > DAY_GAP):
        cur = new_day_rec(now, plan_of(cur, dh) if cur else clean_plan(None, dh))
        days.append(cur)
    cur[cat] += sec
    dl["last"] = float(now)
    return cur


def day_start_next(dl, plan, now):
    """The 'Next Day' button: start the next Day now with its own plan, even if the last one is not finished.
    A last Day that is still empty is only re-planned (no empty Days in a row)."""
    days = dl["days"]
    plan = clean_plan(plan)
    if days and day_total(days[-1]) <= 0:
        days[-1]["plan"], days[-1]["s"] = plan, float(now)
        return days[-1]
    rec = new_day_rec(now, plan)
    days.append(rec)
    return rec


def parse_hours(text):
    """'' -> 0.0;  '4', '4.5', '4,5', '4h', '4h30', '4h 30m', '45m', '1:30' -> hours;  invalid / over 48 -> None."""
    t = str(text or "").strip().lower().replace(",", ".")
    if not t:
        return 0.0
    m = re.fullmatch(r"\d+(?:\.\d+)?", t)
    if m:
        v = float(t)
    else:
        m = re.fullmatch(r"(?:(\d+(?:\.\d+)?)\s*h)?\s*(?:(\d+)\s*(?:m(?:in)?)?)?", t)
        if m and (m.group(1) or m.group(2)) and not (m.group(2) and not m.group(1) and not t.endswith(("m", "min"))):
            v = float(m.group(1) or 0) + int(m.group(2) or 0) / 60.0
        else:
            m = re.fullmatch(r"(\d+):(\d{1,2})", t)
            if not m or int(m.group(2)) >= 60:
                return None
            v = int(m.group(1)) + int(m.group(2)) / 60.0
    return v if 0 <= v <= 48 else None


def fmt_hours(v):
    return "" if not v or v <= 0 else f"{v:g}"


def pct_txt(x):
    return f"{int(round(x * 100))}%"


def range_report(recs, default_h=DAY_HOURS_DEFAULT):
    """Totals for some Days measured against their plans: share of the planned hours, targets reached, limits kept."""
    plan_s = used = study_t = study_a = 0.0
    sums = {c: 0.0 for c in DAY_CATS}
    tgt = {c: 0.0 for c in DAY_CATS}
    act = {c: 0.0 for c in DAY_CATS}       # time on the Days that had a target / limit for that category
    has_t = False
    for r in recs:
        p = plan_of(r, default_h)
        plan_s += p["h"] * 3600
        used += day_total(r)
        for c in DAY_CATS:
            sums[c] += r[c]
            if p[c] > 0:
                tgt[c] += p[c] * 3600
                act[c] += r[c]
        zt = (p["lec"] + p["self"]) * 3600
        has_t = has_t or zt > 0
        study_t += zt if zt > 0 else p["h"] * 3600
        study_a += day_study(r)
    cats = {}
    for c in DAY_CATS:
        kind = "limit" if c in LIMIT_CATS else "target"
        t = tgt[c]
        cats[c] = {"s": sums[c], "pct": sums[c] / plan_s if plan_s else 0.0, "kind": kind, "target_s": t,
                   "tpct": act[c] / t if t else None,
                   "ok": None if not t else (act[c] >= t if kind == "target" else act[c] <= t),
                   "diff_s": abs(act[c] - t)}
    return {"plan_s": plan_s, "used_s": used, "used_pct": used / plan_s if plan_s else 0.0, "study_s": study_a,
            "study_target_s": study_t, "study_pct": study_a / study_t if study_t else 0.0, "study_has_target": has_t,
            "cats": cats}


def cat_note(info):
    """Short status of one category against its target / limit ('' when none is set)."""
    if info["target_s"] <= 0:
        return ""
    if info["kind"] == "target":
        return "target done" if info["ok"] else f"{pct_txt(info['tpct'])} of target"
    return f"{pct_txt(info['tpct'])} of limit" if info["ok"] else f"over limit by {hm(info['diff_s'])}"


def day_lines(rec, num, default_h=DAY_HOURS_DEFAULT):
    """The text of the hover box for one Day: [(line, category-or-None)]."""
    r = range_report([rec], default_h)
    out = [(f"Day {num} \u00b7 " + dt.datetime.fromtimestamp(rec["s"]).strftime("%d %b %Y, %I:%M %p"), None),
           (f"Plan {hm(r['plan_s'])} \u00b7 tracked {hm(r['used_s'])} ({pct_txt(r['used_pct'])})", None),
           (f"Study {hm(r['study_s'])} of {hm(r['study_target_s'])} "
            f"{'target' if r['study_has_target'] else 'plan'} ({pct_txt(r['study_pct'])})", None)]
    for c in DAY_CATS:
        i = r["cats"][c]
        note = cat_note(i)
        out.append((f"{DAY_NAMES[c]} {hm(i['s'])} \u00b7 {pct_txt(i['pct'])} of plan" + (f" \u00b7 {note}" if note else ""), c))
    return out


def day_numbered(dl):
    """The Days that count: from the 'Day 1 starts on' date onwards. Position + 1 in this list is the Day number."""
    lim = 0.0
    d1 = dl.get("day1") or ""
    if d1:
        try:
            lim = dt.datetime.combine(dt.date.fromisoformat(d1), dt.time()).timestamp()
        except ValueError:
            lim = 0.0
    return [r for r in dl["days"] if r["s"] >= lim]


def day_study(r):
    return r["self"] + r["lec"]


def day_total(r):
    return sum(r[c] for c in DAY_CATS)


def day_sums(recs):
    return {c: sum(r[c] for r in recs) for c in DAY_CATS}


DAY_SPAN = {"day": 1, "week": 7, "month": 30, "quarter": 90}


def day_range(view, n, off, frm, to):
    """(first, last) Day numbers (1-based, inclusive) shown for a view; (0, 0) when there are no Days.
    Week / Month / Quarter = the last 7 / 30 / 90 Days (moved back by `off` Days)."""
    if n <= 0:
        return 0, 0
    if view == "custom":
        a, b = int(frm), int(to)
    else:
        b = n - max(0, int(off))
        a = b - DAY_SPAN.get(view, 1) + 1
    a = max(1, min(a, n))
    b = max(1, min(b, n))
    return (a, b) if a <= b else (b, a)


def day_streaks(recs, now, day_len, thr, rest=86400):
    """(current, best) streak counted in Days with at least `thr` seconds of study. Two Days follow each other
    when the next one starts no later than `rest` seconds after the previous one ended."""
    dh = day_len / 3600.0
    ok = [day_study(r) >= thr for r in recs]

    def linked(i):
        return recs[i]["s"] <= day_end(recs[i - 1], dh) + rest

    best = run = 0
    for i, g in enumerate(ok):
        if g:
            run = run + 1 if (i > 0 and ok[i - 1] and linked(i)) else 1
            best = max(best, run)
        else:
            run = 0
    cur = 0
    i = len(recs) - 1
    if i >= 0 and not ok[i] and now < day_end(recs[i], dh):
        i -= 1                                    # the Day that is still running may yet reach the minimum
    if i >= 0 and ok[i] and now <= day_end(recs[i], dh) + rest:
        cur = 1
        while i > 0 and ok[i - 1] and linked(i):
            cur += 1
            i -= 1
    return cur, best


# ----------------------------------------------------------------- data
def default_settings():
    return {
        "goal": 4,
        "day_hours": DAY_HOURS_DEFAULT,
        "tmode": "tapasya",          # tapasya = strict lock, sangharsh = normal use without any lock
        "invert": False,             # inverted (light) interface
        "keys": {},
        "pdf_pos": {},               # {pdf path: {"page": n, "zoom": z}} last-read position of every PDF
        "ds": {"domains": [], "channels": []},     # Doubt Solving allow-lists (empty = built-in lists)
        "planner": PLANNER_DEFAULT,                 # the student's own study-planner sheet (button on every window)
        "chrome": False,                            # allow a Chrome window (own profile) from Doubt Solving; off by default
        "chrome_profile": CHROME_PROFILE_DEFAULT,
        "ai": False,                                # allow the AI helper (Claude / ChatGPT) in Tapasya; changed between sessions only
        "ds_hist": [],                              # recent study searches (only ones that found study material)
        "self": {"study": 50, "break": 10, "cycles": 4, "audio": "", "audio_url": "", "volume": 70,
                 "pdfs": [], "pdf_state": {}, "pdf_night": True},
        "lecture": {"study": 50, "break": 10, "cycles": 2, "url": "", "queue": [], "done": [], "titles": {}, "pos": {},
                    "pdfs": [], "split": 55, "swap": False, "speed": 1.0},
    }

def load_data():
    flush_saves()
    try:
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            d = json.load(f)
        if not isinstance(d, dict):
            d = {}
    except Exception:
        d = {}
    d.setdefault("days", {})
    d.setdefault("days_lecture", {})
    d["daylog"] = clean_daylog(d.get("daylog"), d.get("days"), d.get("days_lecture"))
    d.setdefault("doubts", [])
    st = d.get("settings")
    if not isinstance(st, dict):
        st = {}
    old = dict(st)                               # settings from the first versions of the app
    new = default_settings()
    new["goal"] = old.get("goal", 4)
    try:
        new["day_hours"] = max(1, min(48, int(old.get("day_hours", DAY_HOURS_DEFAULT))))
    except (TypeError, ValueError):
        new["day_hours"] = DAY_HOURS_DEFAULT
    if isinstance(old.get("keys"), dict):
        new["keys"] = old["keys"]
    for k in ("study", "break", "cycles"):
        if k in old:
            new["self"][k] = old[k]
            if k != "cycles":
                new["lecture"][k] = old[k]
    for k in ("audio", "volume"):
        if k in old:
            new["self"][k] = old[k]
    if old.get("lecture_url"):
        new["lecture"]["url"] = old["lecture_url"]
    if isinstance(old.get("lecture_pos"), dict):
        new["lecture"]["pos"] = old["lecture_pos"]
    for mode in ("self", "lecture"):
        if isinstance(old.get(mode), dict):
            new[mode].update(old[mode])
    if old.get("tmode") in ("tapasya", "sangharsh"):
        new["tmode"] = old["tmode"]
    new["invert"] = bool(old.get("invert", False))
    new["ai"] = bool(old.get("ai", False))
    new["chrome"] = bool(old.get("chrome", False))
    if isinstance(old.get("planner"), str) and old["planner"].startswith(PLANNER_PREFIX):
        new["planner"] = old["planner"][:600]
    if isinstance(old.get("chrome_profile"), str) and re.fullmatch(r"[A-Za-z0-9 _-]{1,40}", old["chrome_profile"].strip() or "x"):
        new["chrome_profile"] = old["chrome_profile"].strip()
    if isinstance(old.get("ds_hist"), list):
        new["ds_hist"] = [x for x in old["ds_hist"] if isinstance(x, str)][:30]
    if isinstance(old.get("ds"), dict):
        for k in ("domains", "channels"):
            v = old["ds"].get(k)
            new["ds"][k] = [str(x) for x in v if isinstance(x, str)] if isinstance(v, list) else []
    if isinstance(old.get("pdf_pos"), dict):
        new["pdf_pos"] = {str(k): v for k, v in old["pdf_pos"].items() if isinstance(v, dict)}
    lec = new["lecture"]
    if not lec.get("queue") and lec.get("url") and parse_youtube(lec["url"])[0]:
        lec["queue"] = [lec["url"]]            # the single link of older versions becomes the first lecture
    d["settings"] = new
    for r in d["daylog"]["days"]:
        if "plan" not in r:
            r["plan"] = clean_plan(None, new["day_hours"])
    return d

_SAVE_LOCK = threading.Lock()
_SAVE_STATE = {"text": None, "busy": False}
_SAVE_EVENT = threading.Event()


def _save_writer():
    while True:
        _SAVE_EVENT.wait()
        with _SAVE_LOCK:
            text, _SAVE_STATE["text"] = _SAVE_STATE["text"], None
            _SAVE_EVENT.clear()
            _SAVE_STATE["busy"] = text is not None
        if text is None:
            continue
        try:
            tmp = DATA_FILE + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(text)
            os.replace(tmp, DATA_FILE)
        except Exception as e:
            print("save error", e)
        finally:
            with _SAVE_LOCK:
                _SAVE_STATE["busy"] = False


_SAVE_THREAD = None


def save_data(d):
    """The snapshot is taken at once (so it is consistent); writing it to the disk happens in a background thread,
    so a slow disk or antivirus scan can never freeze the window."""
    global _SAVE_THREAD
    try:
        text = json.dumps(d, ensure_ascii=False, separators=(",", ":"))
    except Exception as e:
        print("save error", e)
        return
    with _SAVE_LOCK:
        _SAVE_STATE["text"] = text
        _SAVE_EVENT.set()
        if _SAVE_THREAD is None:
            _SAVE_THREAD = threading.Thread(target=_save_writer, daemon=True)
            _SAVE_THREAD.start()


def flush_saves(timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        with _SAVE_LOCK:
            if _SAVE_STATE["text"] is None and not _SAVE_STATE["busy"]:
                return
        time.sleep(0.01)


import atexit
atexit.register(flush_saves)


def dark_titlebar(win, dark=True):
    """Dark (or light) window title bar on Windows 10/11 (ignored elsewhere)."""
    if not IS_WIN:
        return
    try:
        win.update_idletasks()
        user32 = ctypes.windll.user32
        user32.GetParent.restype = ctypes.c_void_p
        user32.GetParent.argtypes = [ctypes.c_void_p]
        hwnd = user32.GetParent(win.winfo_id())
        val = ctypes.c_int(1 if dark else 0)
        for attr in (20, 19):
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                ctypes.c_void_p(hwnd), attr, ctypes.byref(val), ctypes.sizeof(val))
    except Exception:
        pass


# ----------------------------------------------------------------- audio (Windows MCI, mp3/wav)
class Audio:
    ALIAS = "studyaudio"

    def __init__(self):
        self.path = ""
        self.loaded = False
        self.playing = False
        self.started = False
        self.volume = 70

    def _cmd(self, s):
        if not IS_WIN:
            return 1, ""
        buf = ctypes.create_unicode_buffer(256)
        err = ctypes.windll.winmm.mciSendStringW(s, buf, 255, 0)
        return err, buf.value

    def load(self, path):
        self.close()
        self.path = path
        self.started = False
        if not path or not os.path.exists(path):
            return False
        kind = "waveaudio" if path.lower().endswith(".wav") else "mpegvideo"
        err, _ = self._cmd(f'open "{path}" type {kind} alias {self.ALIAS}')
        self.loaded = (err == 0)
        if self.loaded:
            self.set_volume(self.volume)
        return self.loaded

    def set_volume(self, v):
        self.volume = int(v)
        if self.loaded:
            self._cmd(f"setaudio {self.ALIAS} volume to {self.volume * 10}")

    def play(self):
        if not self.loaded:
            return
        err, _ = self._cmd(f"play {self.ALIAS}")
        self.playing = (err == 0)
        self.started = self.started or self.playing

    def pause(self):
        if self.loaded and self.playing:
            self._cmd(f"pause {self.ALIAS}")
        self.playing = False

    def resume(self):
        if self.loaded:
            err, _ = self._cmd(f"resume {self.ALIAS}")
            if err:
                self._cmd(f"play {self.ALIAS}")
            self.playing = True

    def start(self):
        """Play from the beginning the first time, resume afterwards."""
        if not self.loaded:
            return
        if self.started:
            self.resume()
        else:
            self.play()

    def keep_looping(self):
        now = time.time()
        if now - getattr(self, "_loop_t", 0) < 1.5:
            return
        self._loop_t = now
        if self.loaded and self.playing:
            _, mode = self._cmd(f"status {self.ALIAS} mode")
            if mode == "stopped":
                self._cmd(f"play {self.ALIAS} from 0")

    def close(self):
        if self.loaded:
            self._cmd(f"close {self.ALIAS}")
        self.loaded = False
        self.playing = False
        self.started = False


# ----------------------------------------------------------------- keyboard blocker (Windows)
class YtAudio:
    """Study audio taken from a YouTube link. The sound is played (hidden, looping) by the study-room
    page; this object only keeps what it should be doing, same interface as Audio."""

    def __init__(self):
        self.vid = None
        self.title = ""
        self.playing = False
        self.started = False
        self.volume = 70
        self.err = ""

    loaded = property(lambda self: bool(self.vid))
    path = property(lambda self: ("YouTube audio: " + (self.title or self.vid)) if self.vid else "")

    def load(self, vid, title=""):
        self.vid, self.title, self.err = vid, title, ""
        self.playing = self.started = False

    def clear(self):
        self.vid, self.title, self.err = None, "", ""
        self.playing = self.started = False

    def start(self):
        if self.vid:
            self.playing = self.started = True

    resume = start

    def pause(self):
        self.playing = False

    def toggle(self):
        self.pause() if self.playing else self.start()

    def set_volume(self, v):
        self.volume = int(v)

    def keep_looping(self):
        pass

    def close(self):
        self.playing = False


class KeyBlocker:
    """Study ke time Win key, Alt+Tab, Alt+Esc, Alt+F4, Ctrl+Esc block karta hai.
    Ctrl+Alt+Del aur Ctrl+Shift+Esc Windows khud allow karta hai = emergency exit."""

    def __init__(self):
        self.hook = None
        self._cb = None

    def start(self):
        if not IS_WIN or self.hook:
            return
        from ctypes import wintypes
        user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32

        class KBDLL(ctypes.Structure):
            _fields_ = [("vkCode", wintypes.DWORD), ("scanCode", wintypes.DWORD),
                        ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                        ("dwExtraInfo", ctypes.c_size_t)]

        PROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int,
                                  wintypes.WPARAM, wintypes.LPARAM)
        user32.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int,
                                          wintypes.WPARAM, wintypes.LPARAM]
        user32.CallNextHookEx.restype = ctypes.c_ssize_t
        user32.SetWindowsHookExW.argtypes = [ctypes.c_int, PROC, ctypes.c_void_p, wintypes.DWORD]
        user32.SetWindowsHookExW.restype = ctypes.c_void_p
        user32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        kernel32.GetModuleHandleW.restype = ctypes.c_void_p

        def proc(n, w, l):
            try:
                if n == 0:
                    kb = ctypes.cast(l, ctypes.POINTER(KBDLL)).contents
                    vk, alt = kb.vkCode, bool(kb.flags & 0x20)
                    ctrl = bool(user32.GetAsyncKeyState(0x11) & 0x8000)
                    shift = bool(user32.GetAsyncKeyState(0x10) & 0x8000)
                    if (vk in (0x5B, 0x5C, 0x5D)                 # Win keys, Apps
                            or (alt and vk in (0x09, 0x1B, 0x73))  # Alt+Tab / Esc / F4
                            or (ctrl and not shift and vk == 0x1B)):  # Ctrl+Esc
                        return 1
            except Exception:
                pass
            return user32.CallNextHookEx(None, n, w, l)

        self._cb = PROC(proc)
        self.hook = user32.SetWindowsHookExW(13, self._cb, kernel32.GetModuleHandleW(None), 0)

    def stop(self):
        if IS_WIN and self.hook:
            ctypes.windll.user32.UnhookWindowsHookEx(self.hook)
        self.hook = None


# ----------------------------------------------------------------- lecture (YouTube) support
def parse_youtube(url):
    """-> (video_id, start_seconds) ya (None, 0)"""
    url = (url or "").strip()
    m = re.search(r"(?:youtu\.be/|youtube\.com/(?:watch\?(?:[^#]*&)?v=|embed/|shorts/|live/|v/))"
                  r"([A-Za-z0-9_-]{11})", url)
    if m:
        vid = m.group(1)
    elif re.fullmatch(r"[A-Za-z0-9_-]{11}", url):
        vid = url
    else:
        return None, 0
    start = 0
    mt = re.search(r"[?&#](?:t|start)=([0-9hms]+)", url)
    if mt:
        v = mt.group(1)
        if v.isdigit():
            start = int(v)
        else:
            for n, u in re.findall(r"(\d+)([hms])", v):
                start += int(n) * {"h": 3600, "m": 60, "s": 1}[u]
    return vid, start


ROOM_HTML = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>StudyLock Study Room</title>
<style>
:root{--bg:#0d1117;--sur:#161b22;--sur2:#21262d;--line:#30363d;--text:#e6edf3;--mut:#8b949e;--acc:#4f8cff;--vio:#a371f7;--good:#3fb950;--warn:#d29922;--bad:#f85149;--accent:var(--acc)}
body.lec{--accent:var(--vio)}
*{box-sizing:border-box}
html,body{height:100%;margin:0;background:var(--bg);color:var(--text);font-family:"Segoe UI",system-ui,sans-serif;overflow:hidden;user-select:none;-webkit-user-select:none}
#app{display:flex;flex-direction:column;height:100%}
button,select,input,textarea{font-family:inherit}
::-webkit-scrollbar{width:12px;height:12px}::-webkit-scrollbar-thumb{background:#3a414b;border-radius:8px;border:3px solid transparent;background-clip:content-box}::-webkit-scrollbar-track{background:transparent}
/* ---- top bar ---- */
#bar{flex:0 0 auto;min-height:54px;display:flex;flex-wrap:wrap;align-items:center;gap:6px 8px;padding:5px 10px;background:var(--sur);border-bottom:1px solid var(--line);position:relative;z-index:50}
#prog{position:absolute;left:0;bottom:-1px;height:3px;width:0;background:var(--accent)}
.brand{font-weight:700;font-size:15px;white-space:nowrap}
.chip{font-size:11px;font-weight:700;color:var(--accent);background:rgba(140,140,255,.13);padding:5px 10px;border-radius:999px;white-space:nowrap}
#timer{font-size:24px;font-weight:700;font-variant-numeric:tabular-nums;min-width:74px}
.sp{flex:1 1 0;min-width:0}
#pbtn,#brkbtn{flex:0 0 auto}
.seg{display:flex;background:var(--sur2);border-radius:10px;padding:3px;gap:2px}
.seg button{border:0;background:transparent;color:var(--mut);font-size:12px;font-weight:700;padding:6px 11px;border-radius:8px;cursor:pointer}
.seg button.on{background:var(--accent);color:#fff}
.b{border:0;border-radius:9px;background:var(--sur2);color:var(--text);font-size:13px;font-weight:600;padding:8px 11px;cursor:pointer;white-space:nowrap}
.b:hover{filter:brightness(1.25)}
.b.acc{background:var(--accent);color:#fff}
.b.warn{background:#3b2a08;color:var(--warn)}
.b.good{background:#10361c;color:var(--good)}
#speedbox{display:none;align-items:center;gap:4px;background:var(--sur2);border-radius:10px;padding:3px}
#speedbox button{border:0;background:transparent;color:var(--text);font-size:14px;font-weight:700;width:28px;height:28px;border-radius:7px;cursor:pointer}
#speedbox button:hover{background:#30363d}
#speedbox #srs{width:auto;padding:0 8px;font-size:12px;color:var(--mut)}
#spv{min-width:46px;text-align:center;font-size:13px;font-weight:700;font-variant-numeric:tabular-nums}
#tpop{display:none;position:absolute;left:0;top:44px;z-index:70;width:236px;background:var(--sur);border:1px solid var(--line);border-radius:12px;padding:12px;box-shadow:0 12px 40px rgba(0,0,0,.55)}
.trow2{display:flex;gap:6px;margin-top:8px}
.trow2 .b{flex:1;padding:8px 6px}
#extn{flex:2;min-width:0;background:var(--sur2);border:1px solid var(--line);border-radius:9px;color:var(--text);font-size:13px;padding:8px 10px;outline:none;user-select:text}
#extn:focus{border-color:var(--accent)}
/* ---- panes ---- */
#main{flex:1;display:flex;min-height:0;position:relative}
.pane{position:relative;min-width:0;min-height:0;display:flex;flex-direction:column;overflow:hidden}
.vsplit{flex:0 0 8px;cursor:col-resize;background:var(--line);position:relative}
.vsplit::after{content:"";position:absolute;left:2px;top:50%;width:4px;height:36px;margin-top:-18px;border-radius:3px;background:#5a6270}
.vsplit:hover,.vsplit.drag{background:var(--accent)}
#dragcover{display:none;position:fixed;left:0;top:0;right:0;bottom:0;z-index:200;cursor:col-resize}
/* ---- video ---- */
#pv{background:#000}
#yt{position:absolute;top:0;left:0;width:100%;height:100%;border:0}
#shield{position:absolute;top:0;left:0;right:0;bottom:0;z-index:5;cursor:pointer}
.hud{position:absolute;left:0;right:0;bottom:0;z-index:20;padding:26px 16px 10px;background:linear-gradient(rgba(0,0,0,0),rgba(0,0,0,.62));transition:opacity .25s}
.hud.hide{opacity:0;pointer-events:none}
#seekrow{display:flex;align-items:center;gap:10px;font-size:12px;font-variant-numeric:tabular-nums}
#bar2{flex:1;height:20px;display:flex;align-items:center;cursor:pointer}
#track{width:100%;height:5px;background:rgba(255,255,255,.28);border-radius:4px;overflow:hidden}
#fill{height:100%;width:0;background:var(--accent)}
#vrow{display:flex;gap:6px;align-items:center;justify-content:center;padding-top:6px;flex-wrap:wrap}
#vrow .b{background:rgba(48,54,61,.85);padding:7px 12px;font-size:12px}
#vrow .b.acc{background:var(--accent)}
.msg{display:none;position:absolute;z-index:40;top:50%;left:50%;transform:translate(-50%,-50%);background:rgba(22,27,34,.97);border:1px solid var(--line);padding:22px 28px;border-radius:14px;max-width:80%;line-height:1.6;font-size:16px;text-align:center}
/* ---- pdf group ---- */
#pdfgroup{display:none;flex-direction:column;min-width:0;min-height:0;background:var(--bg);position:relative}
#ptools{flex:0 0 auto;background:var(--sur);border-bottom:1px solid var(--line);padding:8px 10px;display:flex;flex-wrap:wrap;gap:6px;align-items:center}
.tool{border:0;background:var(--sur2);color:var(--text);font-size:12px;font-weight:700;padding:7px 11px;border-radius:8px;cursor:pointer;white-space:nowrap}
.tool:hover{filter:brightness(1.25)}
.tool.on{background:var(--accent);color:#fff}
.vsep{width:1px;height:22px;background:var(--line);margin:0 4px}
#sw{display:flex;gap:6px;align-items:center}
.dot{width:20px;height:20px;border-radius:50%;border:2px solid transparent;cursor:pointer;padding:0}
.dot.on{border-color:#fff}
#thick{width:90px;accent-color:var(--accent)}
#thv{font-size:12px;color:var(--mut);min-width:34px}
#q{width:130px;background:var(--sur2);color:var(--text);border:1px solid var(--line);border-radius:8px;font-size:12px;padding:6px 8px;outline:none;user-select:text}
#q:focus{border-color:var(--accent)}
#qc{font-size:11px;color:var(--mut);min-width:40px}
#saved{font-size:12px;font-weight:700;color:var(--good);min-width:70px;text-align:right}
#prow{flex:1;display:flex;min-height:0;min-width:0}
.pdfpane{background:var(--bg);flex:1 1 0}
.phead{flex:0 0 auto;display:flex;align-items:center;gap:6px;padding:6px 8px;background:var(--sur);border-bottom:1px solid var(--line)}
.dsel{background:var(--sur2);color:var(--text);border:1px solid var(--line);border-radius:7px;font-size:12px;padding:5px 6px;max-width:230px;min-width:0}
.pgi{width:44px;background:var(--sur2);color:var(--text);border:1px solid var(--line);border-radius:7px;text-align:center;font-size:12px;padding:4px;outline:none;user-select:text}
.pgn,.zl{font-size:12px;color:var(--mut)}
.scroll{flex:1;overflow:auto;background:#1f2328;position:relative}
.pages{display:flex;flex-direction:column;align-items:flex-start;gap:12px;padding:14px 0}
.page{position:relative;background:#fff;box-shadow:0 2px 14px rgba(0,0,0,.5);flex:0 0 auto;margin:0 auto}
.page img{width:100%;height:100%;display:block;pointer-events:none;-webkit-user-drag:none}
.page canvas{position:absolute;left:0;top:0;width:100%;height:100%}
.page canvas.sr{pointer-events:none}
.page canvas.ov{touch-action:none;pointer-events:none}
.pages.night .page{background:#111}
.pages.night .page img{filter:invert(1) hue-rotate(180deg)}
.pmsg{position:absolute;top:40px;left:0;right:0;text-align:center;color:var(--mut);font-size:14px;padding:0 20px;display:none}
.tbox{position:absolute;z-index:10;background:rgba(255,255,255,.88);border:1px dashed #4f8cff;color:#000;resize:none;outline:none;font-family:Helvetica,Arial,sans-serif;line-height:1.2;padding:2px;overflow:hidden;user-select:text;-webkit-user-select:text}
.page canvas.lz{pointer-events:none}
#ftools{flex:0 0 auto;display:none;flex-wrap:wrap;gap:6px;align-items:center;padding:6px 10px;background:var(--sur);border-bottom:1px solid var(--line)}
#fnt{background:var(--sur2);color:var(--text);border:1px solid var(--line);border-radius:7px;font-size:13px;padding:5px;max-width:210px}
#fsz{width:56px;background:var(--sur2);color:var(--text);border:1px solid var(--line);border-radius:7px;text-align:center;font-size:13px;padding:5px;outline:none}
#fcol,#fhcol{width:30px;height:26px;padding:0;border:1px solid var(--line);border-radius:6px;background:var(--sur2);cursor:pointer}
#fsw,#fhsw{display:flex;gap:5px;align-items:center}
.flbl{font-size:11px;color:var(--mut)}
.flbl2{font-size:11px;color:var(--mut);margin-left:auto}
.pop{display:none;position:absolute;left:10px;top:52px;width:320px;z-index:90;background:var(--sur);border:1px solid var(--line);border-radius:12px;padding:14px;box-shadow:0 12px 40px rgba(0,0,0,.55)}
.pop .prw{display:flex;gap:6px;align-items:center;margin-bottom:8px}
.pop input[type=number],.pop select{background:var(--sur2);color:var(--text);border:1px solid var(--line);border-radius:7px;font-size:13px;padding:6px;min-width:0;flex:1;outline:none}
.pop .hint{font-size:11px;color:var(--mut);margin-top:8px;line-height:1.5}
.selbox{position:absolute;border:1.5px solid var(--accent);box-shadow:0 0 0 1px rgba(255,255,255,.55);cursor:move;z-index:8}
.sh{position:absolute;width:12px;height:12px;background:#fff;border:2px solid var(--accent);border-radius:3px}
.sh-nw{left:-7px;top:-7px;cursor:nwse-resize}.sh-ne{right:-7px;top:-7px;cursor:nesw-resize}
.sh-sw{left:-7px;bottom:-7px;cursor:nesw-resize}.sh-se{right:-7px;bottom:-7px;cursor:nwse-resize}
.sh-e{right:-7px;top:50%;margin-top:-6px;cursor:ew-resize}
.phr{position:absolute;top:0;right:-6px;width:12px;height:100%;cursor:ew-resize;background:rgba(79,140,255,.3);z-index:6}
.phb{position:absolute;left:0;bottom:-6px;height:12px;width:100%;cursor:ns-resize;background:rgba(79,140,255,.3);z-index:6}
.phc{position:absolute;right:-10px;bottom:-10px;width:22px;height:22px;cursor:nwse-resize;background:var(--accent);border-radius:5px;z-index:7}
#ptip{display:none;position:fixed;z-index:300;background:#1c2128;border:1px solid var(--line);color:var(--text);padding:5px 9px;border-radius:7px;font-size:12px;pointer-events:none}
#yaw{position:fixed;left:-420px;top:0;width:220px;height:220px;opacity:0;pointer-events:none;overflow:hidden}
#calc{display:none;position:absolute;left:12px;top:60px;width:318px;z-index:120;background:var(--sur);border:1px solid var(--line);border-radius:14px;box-shadow:0 12px 40px rgba(0,0,0,.55)}
#chead{display:flex;align-items:center;gap:8px;padding:10px 12px;cursor:move;border-bottom:1px solid var(--line)}
#chead b{flex:1;font-size:11px;letter-spacing:1px;color:var(--mut);text-transform:uppercase}
#cbody{padding:10px 12px 12px}
#cin{width:100%;background:var(--sur2);border:1px solid var(--line);border-radius:9px;color:var(--text);font-size:18px;padding:9px 10px;text-align:right;outline:none;user-select:text;-webkit-user-select:text}
#cin:focus{border-color:var(--accent)}
#cout{height:32px;text-align:right;font-size:20px;font-weight:700;color:var(--good);padding:5px 2px 0}
#cpad{display:grid;grid-template-columns:repeat(5,1fr);gap:5px}
.cb{border:0;background:var(--sur2);color:var(--text);border-radius:8px;font-size:13px;font-weight:700;padding:9px 0;cursor:pointer}
.cb:hover{filter:brightness(1.3)}
.cb.op{background:#2d333b}
.cb.eq{background:var(--accent);color:#fff}
#chist{margin-top:8px;max-height:84px;overflow:auto;font-size:12px;color:var(--mut)}
#chist div{padding:3px 6px;cursor:pointer;border-radius:5px}
#chist div:hover{background:var(--sur2)}
/* ---- drawer / toast ---- */
#drawer{display:none;position:absolute;right:12px;top:60px;width:350px;max-height:calc(100% - 80px);overflow:auto;z-index:60;background:var(--sur);border:1px solid var(--line);border-radius:14px;padding:16px;box-shadow:0 12px 40px rgba(0,0,0,.55)}
.lbl{font-size:10px;font-weight:700;letter-spacing:1px;color:var(--mut);text-transform:uppercase;margin:0 0 8px}
#inp{width:100%;background:var(--sur2);border:1px solid var(--line);border-radius:9px;color:var(--text);font-size:14px;padding:10px 12px;outline:none;user-select:text;-webkit-user-select:text}
#inp:focus{border-color:var(--accent)}
#dlist{list-style:none;margin:10px 0 0;padding:0;font-size:12px;max-height:170px;overflow:auto}
#dlist li{padding:6px 8px;background:var(--sur2);border-radius:7px;margin-bottom:5px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
#aud{display:none;align-items:center;gap:10px;margin:0 0 14px}
#vol{flex:1}
#qlist{list-style:none;margin:0;padding:0;font-size:12px;max-height:190px;overflow:auto}
#qlist li{display:flex;align-items:center;gap:6px;padding:6px 8px;background:var(--sur2);border-radius:7px;margin-bottom:5px;cursor:pointer}
#qlist li.cur{background:rgba(163,113,247,.22);border:1px solid var(--vio)}
#qlist li span{flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
#qlist li button{border:0;background:transparent;color:var(--mut);font-size:14px;cursor:pointer}
#qin{flex:1;min-width:0;background:var(--sur2);border:1px solid var(--line);border-radius:9px;color:var(--text);font-size:13px;padding:8px 10px;outline:none;user-select:text}
#qin:focus{border-color:var(--accent)}
.krow{display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:6px;font-size:12px}
.keybtn{min-width:96px;border:1px solid var(--line);background:var(--sur2);color:var(--text);border-radius:8px;padding:6px 10px;font-size:12px;font-weight:700;cursor:pointer}
.keybtn.cap{border-color:var(--accent);color:var(--accent)}
body.inv{filter:invert(1) hue-rotate(180deg)}
body.inv #yt,body.inv .page,body.inv #ya,body.inv #dsov{filter:invert(1) hue-rotate(180deg)}  /* video and documents keep their real colours */
#toast{display:none;position:fixed;left:50%;bottom:26px;transform:translateX(-50%);z-index:300;background:#1c2128;border:1px solid var(--line);color:var(--text);padding:10px 16px;border-radius:10px;font-size:13px;max-width:80%;text-align:center;box-shadow:0 8px 30px rgba(0,0,0,.5)}
</style></head><body>
<div id="app">
 <div id="bar">
  <span class="brand" id="brand">Study</span><span class="chip" id="phase">Session</span>
  <b id="timer">--:--</b>
  <button class="b" id="sbrk" style="display:none" onclick="startBreak()" title="Take your break now, then the next session starts">Start break</button>
  <button class="b acc" id="exitb" style="display:none" onclick="studyExit()" title="End the whole session">Exit</button>
  <button class="b" id="plnb" onclick="api('/planner',{})" title="Open your planner sheet in a window">Planner</button>
  <button class="b" id="toself" style="display:none" onclick="toSelf()">Switch to Self study (Tapasya)</button>
  <div style="position:relative"><button class="b" id="extb" onclick="toggleExt()">+ Time</button>
   <div id="tpop"><div class="lbl">Add time to this session</div>
    <div class="trow2"><button class="b" onclick="extend(5)">+5</button><button class="b" onclick="extend(10)">+10</button><button class="b" onclick="extend(15)">+15</button><button class="b" onclick="extend(30)">+30</button></div>
    <div class="trow2"><input id="extn" type="number" min="1" max="180" placeholder="minutes"><button class="b acc" onclick="extendCustom()">Add</button></div></div></div>
  <div class="sp"></div>
  <div id="speedbox"><button id="sdn" title="Slower">&minus;</button><span id="spv">1.0x</span><button id="sup" title="Faster">+</button><button id="srs" title="Reset speed">1x</button></div>
  <div class="seg" id="views" style="display:none"><button id="v-video" onclick="setView('video')">Video</button><button id="v-split" class="on" onclick="setView('split')">Split</button><button id="v-pdf" onclick="setView('pdf')">PDF</button></div>
  <button class="b" id="swapb" style="display:none" onclick="doSwap()">Swap sides</button>
  <button class="b" id="vpp" style="display:none" onclick="toggle()">Pause video</button>
  <button class="b warn" id="dsb" onclick="openDs()" title="Study-only internet: academic searches and study videos">DOUBT SOLVING</button>
  <button class="b" id="openpdf" onclick="pickPdf()" title="Open any PDF from your computer">Open PDF</button>
  <button class="b" id="invb" onclick="toggleInvert()" title="Invert the colours of the whole interface">Invert</button>
  <button class="b" id="cbtn" onclick="toggleCalc()">Calculator</button>
  <button class="b" id="dbtn" onclick="toggleDrawer()">Doubts</button>
  <button class="b warn" id="pbtn" onclick="prayerToggle()">Prayer break</button>
  <button class="b warn" id="brkbtn" onclick="breakToggle()" title="Meal or toilet break: pauses everything and is counted as Break">Break</button>
  <div id="prog"></div>
 </div>
 <div id="main">
  <div class="pane" id="pv" style="display:none">
   <div id="yt"></div><div id="shield" onclick="toggle()"></div>
   <div class="hud" id="hud">
    <div id="seekrow"><span id="cur">0:00</span><div id="bar2"><div id="track"><div id="fill"></div></div></div><span id="dur">0:00</span></div>
    <div id="vrow"><button class="b" id="qprev" style="display:none" onclick="prevLecture()">&laquo; Prev lecture</button><button class="b" onclick="seek(-30)">&minus;30s</button><button class="b" onclick="seek(-10)">&minus;10s</button>
     <button class="b acc" id="pp2" onclick="toggle()">Pause</button>
     <button class="b" onclick="seek(10)">+10s</button><button class="b" onclick="seek(30)">+30s</button><button class="b" id="qnext" style="display:none" onclick="nextLecture(false)">Next lecture &raquo;</button></div>
   </div>
   <div class="msg" id="vmsg"></div>
  </div>
  <div class="vsplit" id="split" style="display:none"></div>
  <div id="pdfgroup">
   <div id="ptools">
    <button class="tool on" id="t-hand" onclick="setTool('hand')">Select</button>
    <button class="tool" id="t-hl" onclick="setTool('hl')">Highlighter</button>
    <button class="tool" id="t-pen" onclick="setTool('pen')">Pen</button>
    <button class="tool" id="t-text" onclick="setTool('text')">Text</button>
    <button class="tool" id="t-erase" onclick="setTool('erase')">Eraser</button>
    <button class="tool" id="t-laser" onclick="setTool('laser')" title="Temporary laser pointer: hold the mouse button and move; the trail fades away">Laser</button>
    <button class="tool" id="t-psize" onclick="setTool('psize')" title="Drag the right edge, bottom edge or corner of a page to change its size">Page size</button>
    <span id="sw"></span>
    <span id="hlmode" style="display:none"><button class="tool on" id="hm-free" onclick="setHlMode('free')" title="Draw freely like a marker">Free</button> <button class="tool" id="hm-text" onclick="setHlMode('text')" title="Drag over text: highlights whole words, line by line">Text</button></span>
    <input type="range" id="thick" style="display:none"><span id="thv"></span>
    <span class="vsep"></span>
    <button class="tool" id="t-undo" onmousedown="event.preventDefault()" onclick="undo()" title="Undo (Ctrl+Z)">Undo</button>
    <button class="tool" id="t-redo" onmousedown="event.preventDefault()" onclick="redo()" title="Redo (Ctrl+Y or Ctrl+Shift+Z)">Redo</button>
    <button class="tool" id="nightb" onclick="toggleNight()">Night</button>
    <button class="tool" id="addpane" onclick="addPane()">+ PDF pane</button>
    <button class="tool" onclick="togglePop('pgpop')" title="Insert blank pages, set a page size, delete a page">Pages</button>
    <button class="tool" onclick="togglePop('impop')" title="Insert an image from a file or the clipboard">Image</button>
    <span class="vsep"></span>
    <input id="q" placeholder="Search (Ctrl+F)"><button class="tool" onclick="searchStep(-1)">&lsaquo;</button><button class="tool" onclick="searchStep(1)">&rsaquo;</button><span id="qc"></span>
    <span class="sp"></span>
    <span id="saved">Saved</span><button class="tool" onclick="savePdf()">Save</button>
   </div>
   <div id="ftools" style="display:none">
    <select id="fnt" onchange="setFmt('font',this.value)" title="Font (all fonts installed on this computer)"></select>
    <button class="tool" onclick="stepSize(-1)" title="Smaller">A&minus;</button><input id="fsz" type="number" min="6" max="200" step="1"><button class="tool" onclick="stepSize(1)" title="Larger">A+</button>
    <button class="tool" id="f-b" onclick="toggleFmt('b')" title="Bold"><b>B</b></button><button class="tool" id="f-i" onclick="toggleFmt('i')" title="Italic"><i>I</i></button><button class="tool" id="f-u" onclick="toggleFmt('u')" title="Underline"><u>U</u></button>
    <span class="vsep"></span><span class="flbl">Colour</span><span id="fsw"></span><input type="color" id="fcol" title="Any text colour">
    <span class="vsep"></span><button class="tool" id="f-hl" onclick="toggleFmt('hl')" title="Highlight the text">Highlight</button><span id="fhsw"></span><input type="color" id="fhcol" title="Any highlight colour">
    <span class="flbl2">Click a text to edit it. Ctrl+Enter or Esc finishes. Drag to move, arrow keys nudge, Ctrl+D copies, Delete removes.</span>
   </div>
   <div class="pop" id="pgpop">
    <div class="lbl">Insert blank page</div>
    <div class="prw"><select id="pg-preset" onchange="presetChange()"><option value="custom">Custom size</option><option value="same">Same as current page</option><option value="a4">A4</option><option value="a3">A3</option><option value="a5">A5</option><option value="letter">Letter</option><option value="legal">Legal</option></select></div>
    <div class="prw"><input id="pg-w" type="number" step="any" min="0" oninput="var v=fromU(this.value);if(!isNaN(v)){insW=v;$('pg-preset').value='custom';}"><span>&times;</span><input id="pg-h" type="number" step="any" min="0" oninput="var v=fromU(this.value);if(!isNaN(v)){insH=v;$('pg-preset').value='custom';}">
     <select id="pg-unit" onchange="refreshPageFields()"><option value="pt">pt</option><option value="mm">mm</option><option value="cm">cm</option><option value="in">in</option></select><button class="tool" onclick="swapWH()" title="Swap width and height">&#8644;</button></div>
    <div class="prw"><select id="pg-where"><option value="after">After current page</option><option value="before">Before current page</option><option value="end">At the end</option><option value="start">At the start</option></select><input id="pg-count" type="number" min="1" max="50" value="1" style="width:54px"><span>page(s)</span></div>
    <button class="b acc" style="width:100%" onclick="insertBlank()">Insert blank page</button>
    <div class="lbl" style="margin-top:14px">Size of page <span id="pg-cur">1</span></div>
    <div class="prw"><input id="cp-w" type="number" step="any" min="0"><span>&times;</span><input id="cp-h" type="number" step="any" min="0"><span id="cp-unit">pt</span></div>
    <div class="prw"><button class="b" onclick="applyPageSize()">Apply size</button><button class="b" onclick="setTool('psize');togglePop('pgpop')" title="Then drag the page edges">Resize with mouse</button></div>
    <button class="b warn" id="pg-del" style="width:100%;margin-top:6px" onclick="deletePage()">Delete page</button>
   </div>
   <div class="pop" id="impop">
    <div class="lbl">Insert image</div>
    <button class="b acc" style="width:100%" onclick="$('imfile').click()">Browse for an image...</button>
    <input type="file" id="imfile" accept="image/*" style="display:none">
    <div class="hint">Or copy an image from anywhere and press <b>Ctrl+V</b> to paste it into the page.</div>
    <div class="hint">Drag the image to move it. Drag a corner to resize it (the proportions stay locked). Click it later with the Select tool to move or resize it again; press Delete to remove it.</div>
   </div>
   <div id="prow"></div>
  </div>
 </div>
 <div id="drawer">
  <div id="aud"><button class="b" id="abtn" onclick="audioToggle()">Play audio</button><input id="vol" type="range" min="0" max="100" value="70" oninput="audioVol(this.value)"></div>
  <div class="lbl">Doubts</div>
  <input id="inp" placeholder="Write a doubt and press Enter" autocomplete="off">
  <ul id="dlist"></ul>
  <div id="lecs" style="display:none;margin-top:14px"><div class="lbl">Lectures in this session</div><ul id="qlist"></ul>
   <div style="display:flex;gap:6px;margin-top:6px"><input id="qin" placeholder="Paste another YouTube link"><button class="b acc" onclick="addLecture()">Add</button></div></div>
  <div id="keys" style="display:none;margin-top:14px"><div class="lbl">Video shortcuts (click, then press a key)</div><div id="klist"></div><button class="b" style="margin-top:6px" onclick="resetKeys()">Reset to defaults</button></div>
 </div>
</div>
<div id="calc"><div id="chead"><b>Calculator</b><button class="cb" id="cdeg" style="padding:5px 10px" onclick="calcDeg()">DEG</button><button class="cb" style="padding:5px 10px" onclick="toggleCalc()">&times;</button></div>
 <div id="cbody"><input id="cin" autocomplete="off" placeholder="Type, or use the keys"><div id="cout"></div><div id="cpad"></div><div id="chist"></div></div></div>
<div id="yaw"><div id="ya"></div></div>
<div id="ptip"></div>
<div id="dragcover"></div><div id="dsov" style="display:none;position:fixed;left:0;top:0;right:0;bottom:0;z-index:250;background:#0b0d14"><iframe id="dsf" style="border:0;width:100%;height:100%" referrerpolicy="no-referrer"></iframe></div>
<div id="toast"></div>
<script>
var K=new URLSearchParams(location.search).get('k');
function $(id){return document.getElementById(id);}
function pad(n){return String(n).padStart(2,'0');}
function fmt(s){s=Math.max(0,Math.floor(s||0));var h=Math.floor(s/3600),m=Math.floor(s%3600/60),x=s%60;return h?(h+':'+pad(m)+':'+pad(x)):(m+':'+pad(x));}
function tm(r){r=Math.max(0,Math.ceil(r));return pad(Math.floor(r/60))+':'+pad(r%60);}
function U(path,qs){return path+'?k='+encodeURIComponent(K)+(qs?'&'+qs:'');}
function api(path,body){return fetch(U(path),{method:body?'POST':'GET',body:body?JSON.stringify(body):undefined}).then(function(r){return r.json();});}
function toast(t,ms){var e=$('toast');e.textContent=t;e.style.display='block';clearTimeout(toast.t);toast.t=setTimeout(function(){e.style.display='none';},ms||4500);}
var S=null,hasVideo=false,hasPdf=false,view='split',ratio=55,swap=false,hoverPane='',prayerPaused=false,dragVol=false;

/* ================= layout ================= */
function applyLayout(){
 var showV=hasVideo&&view!=='pdf',showP=hasPdf&&view!=='video',both=showV&&showP;
 var pv=$('pv'),pg=$('pdfgroup'),sp=$('split');
 pv.style.display=showV?'flex':'none';pg.style.display=showP?'flex':'none';sp.style.display=both?'block':'none';
 if(both){pv.style.flex='0 0 '+ratio+'%';pg.style.flex='1 1 0';}else{pv.style.flex='1 1 0';pg.style.flex='1 1 0';}
 pv.style.order=swap?3:1;sp.style.order=2;pg.style.order=swap?1:3;
 ['video','split','pdf'].forEach(function(v){$('v-'+v).classList.toggle('on',v===view);});
}
function setView(v){view=v;applyLayout();}
function doSwap(){swap=!swap;applyLayout();api('/layout',{split:ratio,swap:swap});}
function dragH(onMove,onEnd,cls){
 var cover=$('dragcover');cover.style.display='block';
 function mv(e){onMove(e);}
 function up(){window.removeEventListener('mousemove',mv);window.removeEventListener('mouseup',up);cover.style.display='none';if(onEnd)onEnd();}
 window.addEventListener('mousemove',mv);window.addEventListener('mouseup',up);
}
$('split').addEventListener('mousedown',function(e){
 var sp=this;sp.classList.add('drag');e.preventDefault();
 dragH(function(ev){var r=$('main').getBoundingClientRect();var x=(ev.clientX-r.left)/r.width*100;ratio=swap?100-x:x;ratio=Math.max(20,Math.min(80,ratio));applyLayout();},
  function(){sp.classList.remove('drag');api('/layout',{split:ratio,swap:swap});});
});
function toggleExt(){var p=$('tpop');p.style.display=p.style.display==='block'?'none':'block';if(p.style.display==='block')$('extn').focus();}
function extend(m){api('/extend',{minutes:m});$('tpop').style.display='none';toast('+'+m+' min added to this session',2500);}
var toSelfAsk=0;
function toSelf(){var b=$('toself');if(!toSelfAsk){toSelfAsk=1;b.textContent='Sure? Click again';b.className='b acc';
 setTimeout(function(){toSelfAsk=0;b.textContent='Switch to Self study (Tapasya)';b.className='b';},4000);return;}
 toSelfAsk=0;api('/to_self',{});toast('Switching to self study (Tapasya)...',3000);}
function studyExit(){api('/study_exit',{});toast('Ending the session...',2500);}
function startBreak(){api('/start_break',{});toast('Starting your break...',2500);}
function extendCustom(){var m=parseInt($('extn').value,10);if(!m||m<1)return;$('extn').value='';extend(Math.min(180,m));}
$('extn').addEventListener('keydown',function(e){if(e.key==='Enter')extendCustom();});
function toggleDrawer(){var d=$('drawer');d.style.display=d.style.display==='block'?'none':'block';if(d.style.display==='block')$('inp').focus();}
$('pv').addEventListener('mouseenter',function(){hoverPane='pv';});$('pv').addEventListener('mouseleave',function(){hoverPane='';});

/* ================= doubts / audio / prayer ================= */
function prayerToggle(){if(S&&S.phase==='paused'){if((S.pause_kind||'prayer')==='prayer')api('/resume',{});}else api('/pause',{kind:'prayer'});}
function breakToggle(){if(S&&S.phase==='paused'){if(S.pause_kind==='break')api('/resume',{});}else api('/pause',{kind:'break'});}
function setPB(p,k){var a=$('pbtn'),b=$('brkbtn'),ap=p&&k==='prayer',bp=p&&k==='break';
 a.textContent=ap?'Resume':pbLabel();a.className='b '+(ap?'good':'warn');a.style.opacity=bp?'.35':'';a.style.pointerEvents=bp?'none':'';
 b.textContent=bp?'Resume':'Break';b.className='b '+(bp?'good':'warn');b.style.opacity=ap?'.35':'';b.style.pointerEvents=ap?'none':'';}
function toggleInvert(){api('/invert',{on:!(S&&S.invert)});}
var dsOpen=false,dsAck=false;
function openDs(){
 if(dsOpen||!S||S.tmode!=='tapasya')return;
 api('/ds_open',{}).then(function(r){if(!r||!r.ok)return;dsOpen=true;$('dsf').src=U('/ds');$('dsov').style.display='block';});
}
function closeDs(){dsOpen=false;$('dsov').style.display='none';$('dsf').src='about:blank';api('/ds_close',{});}
function pbLabel(){return (S&&S.tmode==='sangharsh')?'Pause':'Prayer break';}
function audioToggle(){api('/audio',{cmd:'toggle'});}
function audioVol(v){api('/audio',{cmd:'volume',v:parseInt(v,10)});}
function saveDoubt(){var v=$('inp').value.trim();if(!v)return;var t=(hasVideo&&ready)?player.getCurrentTime():0;api('/doubt',{text:v,t:t});$('inp').value='';}
$('inp').addEventListener('keydown',function(e){if(e.key==='Enter'){saveDoubt();}});
$('vol').addEventListener('mousedown',function(){dragVol=true;});
document.addEventListener('mouseup',function(){dragVol=false;});

/* ================= shortcuts (configurable) ================= */
var DEFAULT_KEYS={speedUp:']',speedDown:'[',speedReset:'\\',playPause:'K',seekBack:'J',seekFwd:'L'};
var KEY_LABELS={speedUp:'Speed up (+0.1x)',speedDown:'Speed down (-0.1x)',speedReset:'Restore speed (1x)',playPause:'Play / pause video',seekBack:'Back 10 s',seekFwd:'Forward 10 s'};
var keys={},keyAct={},capturing=null;
function combo(e){
 var k=e.key;if(k==='Control'||k==='Shift'||k==='Alt'||k==='Meta')return '';
 if(k===' ')k='Space';else if(k.length===1)k=k.toUpperCase();
 var p=[];if(e.ctrlKey)p.push('Ctrl');if(e.altKey)p.push('Alt');if(e.shiftKey&&k.length>1)p.push('Shift');
 p.push(k);return p.join('+');
}
function rebuildKeyMap(){keyAct={};Object.keys(keys).forEach(function(a){if(keys[a])keyAct[keys[a]]=a;});}
function buildKeyUI(){
 var l=$('klist');l.innerHTML='';
 Object.keys(KEY_LABELS).forEach(function(a){
  var row=document.createElement('div');row.className='krow';
  var s=document.createElement('span');s.textContent=KEY_LABELS[a];
  var b=document.createElement('button');b.className='keybtn';b.textContent=keys[a]||'(none)';
  b.onclick=function(){capturing=a;b.textContent='Press a key...';b.classList.add('cap');};
  row.appendChild(s);row.appendChild(b);l.appendChild(row);});
}
function setKey(a,c){
 Object.keys(keys).forEach(function(o){if(o!==a&&keys[o]===c&&c)keys[o]='';});
 keys[a]=c;rebuildKeyMap();buildKeyUI();api('/keys',{keys:keys});
}
function resetKeys(){keys=JSON.parse(JSON.stringify(DEFAULT_KEYS));rebuildKeyMap();buildKeyUI();api('/keys',{keys:keys});}
function runAction(a){
 if(a==='speedUp')setSpeed(speed+0.1);else if(a==='speedDown')setSpeed(speed-0.1);else if(a==='speedReset')setSpeed(1);
 else if(a==='playPause')toggle();else if(a==='seekBack')seek(-10);else if(a==='seekFwd')seek(10);
}

/* ================= video (YouTube IFrame API) ================= */
var queue=[],curVid='',qSig='',player=null,ready=false,started=false,ended=false,vpaused=false,lastSave=0,lastMove=Date.now(),vhover=false,wasPlaying=false,speed=1,speedDirect=false,warnedSpeed=false;
function vshow(h){var m=$('vmsg');m.innerHTML=h;m.style.display='block';}
function vhide(){$('vmsg').style.display='none';}
function begin(){vhide();try{player.playVideo();}catch(e){}}
function toggle(){
 if(!ready||prayerPaused)return;
 if(ended){ended=false;vhide();player.seekTo(0,true);player.playVideo();return;}
 var st=player.getPlayerState();
 if(st===1||st===3){player.pauseVideo();}else{player.playVideo();}
}
function qIdx(){for(var i=0;i<queue.length;i++)if(queue[i].id===curVid)return i;return -1;}
function savePos(){if(ready&&curVid){try{api('/pos',{v:curVid,t:player.getCurrentTime()});}catch(e){}}}
function playQ(i,auto){
 if(i<0||i>=queue.length||!ready)return;
 var it=queue[i];if(it.id!==curVid&&!auto)savePos();
 curVid=it.id;ended=false;vhide();
 player.loadVideoById({videoId:it.id,startSeconds:Math.floor(it.start||0)});
 renderQueue();toast((auto?'Next lecture: ':'Lecture ')+(i+1)+' of '+queue.length+(it.title?' - '+it.title:''),3500);
}
function nextLecture(auto){var i=qIdx();if(i>=0&&i<queue.length-1){playQ(i+1,auto);return true;}return false;}
function prevLecture(){var i=qIdx();if(i>0)playQ(i-1,false);}
function addLecture(){var v=$('qin').value.trim();if(!v)return;api('/queue_add',{url:v});$('qin').value='';toast('Lecture added to the list',2500);}
function delLecture(id){api('/queue_del',{id:id});}
$('qin').addEventListener('keydown',function(e){if(e.key==='Enter')addLecture();});
function renderQueue(){
 var ul=$('qlist');ul.innerHTML='';
 queue.forEach(function(it,i){
  var li=document.createElement('li');if(it.id===curVid)li.className='cur';
  var sp=document.createElement('span');sp.textContent=(i+1)+'. '+(it.title||('Lecture '+(i+1)))+(it.done?'  \u2713':'');li.appendChild(sp);
  li.onclick=function(){if(it.id!==curVid)playQ(i,false);};
  if(it.id!==curVid){var x=document.createElement('button');x.textContent='\u00d7';x.title='Remove from the list';x.onclick=function(e){e.stopPropagation();delLecture(it.id);};li.appendChild(x);}
  ul.appendChild(li);});
 var multi=queue.length>1;$('qprev').style.display=multi?'':'none';$('qnext').style.display=multi?'':'none';
}
function seek(d){if(!ready||prayerPaused)return;var t=player.getCurrentTime()+d,dur=player.getDuration();
 t=Math.max(0,dur>5?Math.min(t,dur-2):t);player.seekTo(t,true);}
function videoEl(){try{return $('yt').contentDocument.querySelector('video');}catch(e){return null;}}
function applyRate(){
 if(!ready)return;
 var v=videoEl();
 if(v){speedDirect=true;if(Math.abs(v.playbackRate-speed)>0.001)v.playbackRate=speed;return;}
 speedDirect=false;
 var r=Math.min(2,speed);
 try{if(Math.abs(player.getPlaybackRate()-r)>0.001)player.setPlaybackRate(r);}catch(e){}
 if(speed>2&&!warnedSpeed){warnedSpeed=true;toast('Speeds above 2x are not available through the YouTube player on this system. Using 2x.',6000);}
}
function setSpeed(r,noSave){
 r=Math.round(r*10)/10;r=Math.max(0.5,Math.min(3,r));speed=r;
 $('spv').textContent=r.toFixed(1)+'x';applyRate();
 if(!noSave)api('/speed',{v:r});
}
$('sdn').onclick=function(){setSpeed(speed-0.1);};$('sup').onclick=function(){setSpeed(speed+0.1);};$('srs').onclick=function(){setSpeed(1);};
setInterval(applyRate,1000);
$('bar2').addEventListener('click',function(e){
 if(!ready||prayerPaused)return;var r=this.getBoundingClientRect(),f=Math.max(0,Math.min(1,(e.clientX-r.left)/r.width));
 player.seekTo(f*player.getDuration(),true);});
$('pv').addEventListener('mousemove',function(){lastMove=Date.now();});
$('hud').addEventListener('mouseenter',function(){vhover=true;});$('hud').addEventListener('mouseleave',function(){vhover=false;});
setInterval(function(){
 if(!hasVideo)return;
 var show=vpaused||prayerPaused||vhover||(Date.now()-lastMove<3000)||!started;
 $('hud').classList.toggle('hide',!show);
},250);
function onReady(){ready=true;player.playVideo();applyRate();
 setTimeout(function(){if(!started)vshow('<button class="b acc" style="font-size:15px;padding:12px 22px" onclick="begin()">&#9654; Start lecture</button>');},4000);}
function onState(e){var st=e.data;
 if(st===1){started=true;ended=false;vpaused=false;vhide();try{var vd=player.getVideoData();if(vd&&vd.title){var qi=qIdx();if(qi>=0&&!queue[qi].title){queue[qi].title=vd.title;renderQueue();}}}catch(e){}$('pp2').textContent='Pause';$('vpp').textContent='Pause video';applyRate();}
 else if(st===2){vpaused=started;$('pp2').textContent='Resume';$('vpp').textContent='Play video';}
 else if(st===0){
  api('/vdone',{v:curVid});
  if(nextLecture(true))return;
  ended=true;vpaused=true;$('pp2').textContent='Replay';
  vshow((queue.length>1?'All '+queue.length+' lectures are finished.':'Lecture finished.')+'<br>The timer is still running. Add another link in the Doubts panel, or use the time for your doubts and notes.');}}
function onError(e){vshow('This video cannot be played here (error '+e.data+').<br>The owner may have disabled embedding, or the link is wrong.<br>Try another video after this session.');}
function ytApi(cb){
 if(window.YT&&window.YT.Player){cb();return;}
 (window._ytCbs=window._ytCbs||[]).push(cb);
 if(window._ytLoading)return;window._ytLoading=true;
 window.onYouTubeIframeAPIReady=function(){(window._ytCbs||[]).splice(0).forEach(function(f){try{f();}catch(e){}});};
 var sc=document.createElement('script');sc.src='https://www.youtube.com/iframe_api';
 sc.onerror=function(){window._ytLoading=false;if(hasVideo)vshow('Could not load YouTube. Please check your internet connection.');};
 document.head.appendChild(sc);
}
function loadYT(){
 ytApi(function(){
  curVid=S.video_id;
  player=new YT.Player('yt',{videoId:S.video_id,playerVars:{autoplay:1,controls:0,disablekb:1,fs:0,rel:0,modestbranding:1,playsinline:1,iv_load_policy:3,start:Math.floor(S.start||0)},
   events:{onReady:onReady,onStateChange:onState,onError:onError}});});
}
/* ---- study audio from a YouTube link: plays hidden (sound only) and repeats ---- */
var yaPlayer=null,yaReady=false;
function initYtAudio(){
 ytApi(function(){
  yaPlayer=new YT.Player('ya',{videoId:S.yt_audio.id,width:220,height:220,playerVars:{autoplay:1,controls:0,disablekb:1,fs:0,rel:0,playsinline:1},
   events:{onReady:function(){yaReady=true;applyYa();},
    onStateChange:function(e){if(e.data===0&&S&&S.yt_audio&&S.yt_audio.playing){try{yaPlayer.seekTo(0,true);yaPlayer.playVideo();}catch(x){}}},
    onError:function(e){api('/yterr',{code:e.data});}}});});
}
function applyYa(){
 if(!yaReady||!S||!S.yt_audio||!S.yt_audio.id)return;var d=S.yt_audio;
 try{
  if(Math.abs(yaPlayer.getVolume()-d.volume)>1)yaPlayer.setVolume(d.volume);
  var st=yaPlayer.getPlayerState();
  if(d.playing&&st!==1&&st!==3)yaPlayer.playVideo();
  else if(!d.playing&&(st===1||st===3))yaPlayer.pauseVideo();
 }catch(e){}
}
setInterval(function(){
 if(!ready)return;
 var t=player.getCurrentTime(),d=player.getDuration();
 $('cur').textContent=fmt(t);$('dur').textContent=fmt(d);$('fill').style.width=(d>0?Math.min(100,t/d*100):0)+'%';
 if(!prayerPaused&&Date.now()-lastSave>4000){lastSave=Date.now();api('/pos',{v:curVid,t:t});}
},300);
function syncPause(){
 var p=(S.phase==='paused');
 if(p&&!prayerPaused){prayerPaused=true;
  if(ready){var st=player.getPlayerState();wasPlaying=(st===1||st===3);try{player.pauseVideo();}catch(e){}}}
 else if(!p&&prayerPaused){prayerPaused=false;
  if(wasPlaying){try{player.playVideo();}catch(e){}}}
 setPB(p,S.pause_kind||'prayer');
}

/* ================= PDF reader: tools ================= */
var tool='hand',hlMode='free',panes=[],activePane=null,nightOn=false,wordsCache={},sel=null;
var PAL={hl:[[1,0.88,0.1],[0.45,0.9,0.4],[1,0.55,0.75],[0.45,0.75,1],[1,0.6,0.2]],
         pen:[[0.93,0.18,0.18],[0.2,0.4,0.95],[0.05,0.05,0.05],[0.1,0.65,0.3]],
         laser:[[1,0.1,0.1],[1,0.55,0.1],[1,0.9,0.1],[0.2,0.9,0.3],[0.2,0.6,1],[0.9,0.3,1]]};
var OPT={hl:{c:0,w:14,min:4,max:40,step:1,alpha:0.35},pen:{c:0,w:3,min:0.5,max:12,step:0.5},laser:{c:0,w:6,min:3,max:16,step:1}};
function rgb(c,a){return 'rgba('+Math.round(c[0]*255)+','+Math.round(c[1]*255)+','+Math.round(c[2]*255)+','+(a===undefined?1:a)+')';}
function setTool(t){
 commitText();tool=t;
 if(t!=='hand'&&t!=='text')clearSel();
 ['hand','hl','pen','text','erase','laser','psize'].forEach(function(x){$('t-'+x).classList.toggle('on',x===t);});
 panes.forEach(applyToolTo);buildOptions();updateFmtVisibility();
}
function buildOptions(){
 var sw=$('sw');sw.innerHTML='';var th=$('thick'),tv=$('thv');
 $('hlmode').style.display=(tool==='hl')?'':'none';
 if(!OPT[tool]){th.style.display='none';tv.textContent='';return;}
 var o=OPT[tool];
 PAL[tool].forEach(function(c,i){var b=document.createElement('button');b.className='dot'+(i===o.c?' on':'');b.style.background=rgb(c);b.onclick=function(){o.c=i;buildOptions();};sw.appendChild(b);});
 th.style.display='';th.min=o.min;th.max=o.max;th.step=o.step;th.value=o.w;
 tv.textContent=o.w+(tool==='text'?' pt':' pt');
 th.oninput=function(){o.w=parseFloat(this.value);tv.textContent=o.w+' pt';};
 if(tool==='hl'&&hlMode==='text'){th.style.display='none';tv.textContent='';}
}
function setHlMode(m){
 hlMode=m;$('hm-free').classList.toggle('on',m==='free');$('hm-text').classList.toggle('on',m==='text');
 buildOptions();if(m==='text')prefetchWords();
}
/* ---- text-snapping highlighter: word boxes come from the PDF's text layer ---- */
function ensureWords(P,n){
 var key=P.doc+':'+n;
 if(!wordsCache[key])wordsCache[key]=api('/words/'+P.doc+'/'+n).then(function(w){return Array.isArray(w)?w:[];}).catch(function(){return [];});
 return wordsCache[key];
}
function prefetchWords(){panes.forEach(function(P){var sc=P.scrollEl,top=sc.scrollTop,vh=sc.clientHeight;
 P.pages.forEach(function(pg,n){var d=pg.el;if(d.offsetTop+d.offsetHeight>=top&&d.offsetTop<=top+vh)ensureWords(P,n);});});}
function nearestWord(ws,p){
 var best=-1,bd=1e18;
 for(var i=0;i<ws.length;i++){var w=ws[i];
  var dx=p[0]<w[0]?w[0]-p[0]:(p[0]>w[2]?p[0]-w[2]:0),dy=p[1]<w[1]?w[1]-p[1]:(p[1]>w[3]?p[1]-w[3]:0),d=dx*dx+dy*dy*4;
  if(d<bd){bd=d;best=i;if(d===0)break;}}
 return best;
}
function mergeLines(ws,a,b){
 var out=[],r=null;
 for(var i=a;i<=b;i++){var w=ws[i];
  if(r&&Math.abs((w[1]+w[3])/2-(r[1]+r[3])/2)<(r[3]-r[1])*0.6){r[0]=Math.min(r[0],w[0]);r[1]=Math.min(r[1],w[1]);r[2]=Math.max(r[2],w[2]);r[3]=Math.max(r[3],w[3]);}
  else{if(r)out.push(r);r=[w[0],w[1],w[2],w[3]];}}
 if(r)out.push(r);return out;
}
function selRects(q){
 if(q.rect)return [[Math.min(q.start[0],q.last[0]),Math.min(q.start[1],q.last[1]),Math.max(q.start[0],q.last[0]),Math.max(q.start[1],q.last[1])]];
 if(q.i0<0||q.i1<0)return [];
 return mergeLines(q.ws,Math.min(q.i0,q.i1),Math.max(q.i0,q.i1));
}
function drawSel(){
 if(!sel||!sel.ws)return;
 var cv=sel.pg.ov,c=cv.getContext('2d'),k=cv.width/sel.P.info.pages[sel.n][0];
 c.clearRect(0,0,cv.width,cv.height);c.fillStyle=rgb(PAL.hl[OPT.hl.c],0.4);
 selRects(sel).forEach(function(r){c.fillRect(r[0]*k,r[1]*k,(r[2]-r[0])*k,(r[3]-r[1])*k);});
}
function applyToolTo(P){
 P.pages.forEach(function(pg){var c=pg.ov;
  c.style.pointerEvents=(tool==='psize')?'none':'auto';
  c.style.touchAction=(tool==='hand'||tool==='psize')?'auto':'none';
  c.style.cursor=tool==='erase'?'cell':(tool==='text'?'text':((tool==='hand'||tool==='psize')?'default':'crosshair'));});
 if(tool==='psize')addPsize(P);else removePsize(P);
}
function toggleNight(){nightOn=!nightOn;panes.forEach(function(P){P.pagesEl.classList.toggle('night',nightOn);});$('nightb').classList.toggle('on',nightOn);}
function setSaved(state,err){var s=$('saved');
 if(state==='saving'){s.textContent='Saving...';s.style.color='#d29922';}
 else if(state==='err'){s.textContent='Not saved';s.style.color='#f85149';s.title=err||'';if(err)toast('Could not save: '+err,7000);}
 else{s.textContent='Saved';s.style.color='#3fb950';s.title='';}}
function savePdf(){var P=activePane||panes[0];if(!P)return;setSaved('saving');api('/save',{doc:P.doc}).then(function(r){setSaved(r.err?'err':'ok',r.err);}).catch(function(){setSaved('err','server error');});}

/* ================= PDF reader: page loading queue ================= */
var Q={active:0,max:2,list:[]};
function imgW(d){return Math.min(2400,Math.max(400,Math.round(d.clientWidth*(window.devicePixelRatio||1)/100)*100));}
function reqPage(P,n){
 var d=P.pages[n].el,w=imgW(d),key=P.doc+'-'+w+'-'+P.ver[n];
 if(d.dataset.key===key||d.dataset.pending===key)return;
 d.dataset.pending=key;Q.list.push({P:P,n:n,key:key,w:w,doc:P.doc,ver:P.ver[n]});pump();
}
function pump(){
 while(Q.active<Q.max){
  Q.list=Q.list.filter(function(t){var pg=t.P.pages[t.n];return !t.P.dead&&pg&&pg.el.dataset.pending===t.key;});
  if(!Q.list.length)return;
  var bi=0,bd=1e18;
  Q.list.forEach(function(t,i){var d=t.P.pages[t.n].el,sc=t.P.scrollEl;var dd=Math.abs(d.offsetTop+d.offsetHeight/2-(sc.scrollTop+sc.clientHeight/2));if(dd<bd){bd=dd;bi=i;}});
  runTask(Q.list.splice(bi,1)[0]);
 }
}
function runTask(t){
 Q.active++;var pg=t.P.pages[t.n],d=pg.el,ctrl=new AbortController();pg.abort=ctrl;
 fetch(U('/page/'+t.doc+'/'+t.n,'w='+t.w+'&v='+t.ver),{signal:ctrl.signal}).then(function(r){if(!r.ok)throw new Error('x');return r.blob();}).then(function(b){
  var url=URL.createObjectURL(b),im=new Image();
  im.onload=function(){
   if(d.dataset.pending===t.key){
    if(pg.url)URL.revokeObjectURL(pg.url);
    pg.url=url;pg.img.src=url;d.dataset.key=t.key;d.dataset.pending='';clearOv(pg.ov);
   }else{URL.revokeObjectURL(url);}
  };
  im.onerror=function(){URL.revokeObjectURL(url);};
  im.src=url;
 }).catch(function(){}).then(function(){Q.active--;pump();});
}
function unloadPage(pg){
 var d=pg.el;if(!d.dataset.key&&!d.dataset.pending)return;
 d.dataset.key='';d.dataset.pending='';if(pg.abort){try{pg.abort.abort();}catch(e){}}
 if(pg.url){URL.revokeObjectURL(pg.url);pg.url=null;}pg.img.removeAttribute('src');
}
function clearOv(cv){cv.getContext('2d').clearRect(0,0,cv.width,cv.height);}
function updateVisible(P){
 var sc=P.scrollEl;if(!P.pages.length)return;
 var top=sc.scrollTop,vh=sc.clientHeight,lo=top-900,hi=top+vh+900,mid=top+vh*0.35,curP=0;
 for(var n=0;n<P.pages.length;n++){var pg=P.pages[n],d=pg.el,t=d.offsetTop,b=t+d.offsetHeight;
  if(b>=lo&&t<=hi)reqPage(P,n);else unloadPage(pg);
  if(t<=mid)curP=n;}
 P.cur=curP;
 if(document.activeElement!==P.pgi)P.pgi.value=String(curP+1);
 queuePos(P);
}
function queuePos(P){
 if(!P.info||P.dead)return;
 var d=P.doc,pg=P.cur,z=P.zoom,k=d+':'+pg+':'+z;if(P.lastPos===k)return;
 clearTimeout(P.pt);P.pt=setTimeout(function(){P.lastPos=k;api('/pdf_pos',{i:d,page:pg,zoom:z});},1200);
}
function schedLoad(P){clearTimeout(P.lt);P.lt=setTimeout(function(){updateVisible(P);},120);}
function pageW(P){return Math.max(240,Math.round((P.scrollEl.clientWidth-36)*P.zoom));}
function relayout(P,force){
 if(!P.info||!P.pages.length)return;var sc=P.scrollEl;if(sc.clientWidth<80)return;
 var W=pageW(P);if(!force&&P.pages[0].el.clientWidth===W)return;
 var ry=sc.scrollTop/Math.max(1,sc.scrollHeight),rx=(sc.scrollLeft+sc.clientWidth/2)/Math.max(1,sc.scrollWidth);
 P.pages.forEach(function(pg,n){var sz=P.info.pages[n],h=Math.round(W*sz[1]/sz[0]);
  pg.el.style.width=W+'px';pg.el.style.height=h+'px';pg.el.dataset.pending='';
  [pg.ov,pg.sr,pg.lz].forEach(function(c){c.width=W;c.height=h;});});
 sc.scrollTop=ry*sc.scrollHeight;sc.scrollLeft=Math.max(0,rx*sc.scrollWidth-sc.clientWidth/2);schedLoad(P);drawSearch(P);
 if(osel&&osel.P===P)positionSel();
}
function refreshDocPage(doc,n){
 panes.forEach(function(P){if(P.doc!==doc||!P.pages[n])return;P.ver[n]++;P.pages[n].el.dataset.pending='';reqPage(P,n);});
}

/* ================= PDF reader: panes ================= */
function makePane(docIdx){
 var P={doc:docIdx,info:null,zoom:1,pages:[],ver:[],hits:[],hi:-1,query:'',dead:false,scrollPos:{}};
 var el=document.createElement('div');el.className='pane pdfpane';
 el.innerHTML='<div class="phead"><select class="dsel"></select><span class="sp"></span><input class="pgi" value="1"><span class="pgn">/ 1</span><button class="tool zm">&minus;</button><span class="zl">Fit</span><button class="tool zp">+</button><button class="tool zf">Fit</button><button class="tool pc" title="Close this pane">&times;</button></div><div class="scroll"><div class="pages"></div><div class="pmsg"></div></div>';
 P.el=el;P.scrollEl=el.querySelector('.scroll');P.pagesEl=el.querySelector('.pages');P.msgEl=el.querySelector('.pmsg');
 P.pgi=el.querySelector('.pgi');P.pgn=el.querySelector('.pgn');P.zl=el.querySelector('.zl');P.dsel=el.querySelector('.dsel');
 S.pdfs.forEach(function(n,i){var o=document.createElement('option');o.value=i;o.textContent=n;P.dsel.appendChild(o);});
 P.dsel.value=docIdx;P.dsel.onchange=function(){openDoc(P,parseInt(this.value,10));};
 P.dsel.style.display=S.pdfs.length>1?'':'none';
 el.querySelector('.zm').onclick=function(){zoomBy(P,1/1.15);};el.querySelector('.zp').onclick=function(){zoomBy(P,1.15);};
 el.querySelector('.zf').onclick=function(){P.zoom=1;P.zl.textContent='Fit';relayout(P,true);};
 el.querySelector('.pc').onclick=function(){closePane(P);};
 P.scrollEl.addEventListener('scroll',function(){clearTimeout(P.st);P.st=setTimeout(function(){updateVisible(P);},60);});
 new ResizeObserver(function(){clearTimeout(P.rt);P.rt=setTimeout(function(){relayout(P);},200);}).observe(P.scrollEl);
 P.pgi.addEventListener('keydown',function(e){if(e.key==='Enter'){var n=parseInt(this.value,10)-1;if(!isNaN(n)&&P.pages.length){n=Math.max(0,Math.min(P.pages.length-1,n));P.scrollEl.scrollTop=P.pages[n].el.offsetTop-10;}this.blur();}});
 el.addEventListener('mouseenter',function(){activePane=P;hoverPane='pp';});el.addEventListener('mouseleave',function(){if(hoverPane==='pp')hoverPane='';});
 el.addEventListener('mousedown',function(){activePane=P;});
 return P;
}
function zoomBy(P,f){P.zoom=Math.max(0.4,Math.min(4,P.zoom*f));P.zl.textContent=Math.round(P.zoom*100)+'%';relayout(P,true);}
function openDoc(P,i){
 if(P.info)P.scrollPos[P.doc]=P.scrollEl.scrollTop;
 P.doc=i;P.dsel.value=i;P.info=null;P.hits=[];P.hi=-1;P.lastPos=null;
 if(osel&&osel.P===P)clearSel();
 P.pages.forEach(unloadPage);P.pages=[];P.ver=[];P.pagesEl.innerHTML='';
 showMsg(P,'Loading '+S.pdfs[i]+' ...');
 api('/pdfinfo/'+i).then(function(info){
  if(P.doc!==i||P.dead)return;
  if(info.error){showMsg(P,'Could not open this PDF: '+info.error);return;}
  var sp=(S.pdfpos||[])[i],rp=null;
  if(P.gotoPage==null&&P.scrollPos[i]==null&&sp&&sp.page!=null){
   if(sp.zoom&&sp.zoom>0.39&&sp.zoom<4.01){P.zoom=sp.zoom;P.zl.textContent=Math.round(P.zoom*100)+'%';}
   rp=sp.page;}
  P.info=info;P.msgEl.style.display='none';buildPages(P);
  if(P.gotoPage!=null&&P.pages.length){var gp=Math.max(0,Math.min(P.pages.length-1,P.gotoPage));P.scrollEl.scrollTop=P.pages[gp].el.offsetTop-10;P.gotoPage=null;}
  else if(rp!=null&&P.pages.length){var rq=Math.max(0,Math.min(P.pages.length-1,rp));P.scrollEl.scrollTop=P.pages[rq].el.offsetTop-10;}
  else P.scrollEl.scrollTop=P.scrollPos[i]||0;
  updateVisible(P);
 }).catch(function(){showMsg(P,'Could not load this PDF.');});
}
function showMsg(P,t){P.msgEl.textContent=t;P.msgEl.style.display='block';}
function buildPages(P){
 var W=pageW(P);P.pagesEl.innerHTML='';P.pages=[];P.ver=[];
 P.info.pages.forEach(function(sz,n){
  var h=Math.round(W*sz[1]/sz[0]),d=document.createElement('div');d.className='page';d.style.width=W+'px';d.style.height=h+'px';
  var img=document.createElement('img');img.draggable=false;d.appendChild(img);
  var sr=document.createElement('canvas');sr.className='sr';sr.width=W;sr.height=h;d.appendChild(sr);
  var lz=document.createElement('canvas');lz.className='lz';lz.width=W;lz.height=h;d.appendChild(lz);
  var ov=document.createElement('canvas');ov.className='ov';ov.width=W;ov.height=h;d.appendChild(ov);
  var pg={el:d,img:img,sr:sr,lz:lz,ov:ov,url:null,abort:null};
  attach(P,pg,n);P.pagesEl.appendChild(d);P.pages.push(pg);P.ver.push(0);
 });
 P.pgn.textContent='/ '+P.info.pages.length;
 P.pagesEl.classList.toggle('night',nightOn);
 applyToolTo(P);
}
function layoutPanes(){
 var row=$('prow');
 Array.prototype.slice.call(row.querySelectorAll('.vsplit')).forEach(function(s){s.remove();});
 panes.forEach(function(P,i){
  if(P.el.parentNode!==row)row.appendChild(P.el);
  P.el.style.order=String(i*2);P.el.style.flex=(P.w||1)+' 1 0';
  P.el.querySelector('.pc').style.display=panes.length>1?'':'none';
  if(i<panes.length-1){
   var sp=document.createElement('div');sp.className='vsplit';sp.style.order=String(i*2+1);
   sp.addEventListener('mousedown',function(e){innerSplit(e,sp,panes[i],panes[i+1]);});row.appendChild(sp);}
 });
 $('addpane').style.display=panes.length>=3?'none':'';
}
function innerSplit(e,sp,A,B){
 e.preventDefault();sp.classList.add('drag');
 var ra=A.el.getBoundingClientRect(),rb=B.el.getBoundingClientRect(),total=(A.w||1)+(B.w||1),span=ra.width+rb.width,left=ra.left;
 dragH(function(ev){var f=Math.max(0.15,Math.min(0.85,(ev.clientX-left)/span));A.w=total*f;B.w=total-A.w;A.el.style.flex=A.w+' 1 0';B.el.style.flex=B.w+' 1 0';},
  function(){sp.classList.remove('drag');});
}
function addPane(){
 if(panes.length>=3)return;
 var next=(panes.length?(panes[panes.length-1].doc+1):0)%S.pdfs.length;
 var P=makePane(next);P.w=1;panes.push(P);layoutPanes();openDoc(P,next);
}
function closePane(P){
 if(panes.length<=1)return;P.dead=true;P.pages.forEach(unloadPage);P.el.remove();panes.splice(panes.indexOf(P),1);
 if(activePane===P)activePane=panes[0];layoutPanes();
}
function refreshDocLists(){
 panes.forEach(function(P){P.dsel.innerHTML='';
  S.pdfs.forEach(function(n,i){var o=document.createElement('option');o.value=i;o.textContent=n;P.dsel.appendChild(o);});
  P.dsel.value=P.doc;P.dsel.style.display=S.pdfs.length>1?'':'none';});
}
function pickPdf(){
 toast('Choose a PDF in the window that opens...',3000);
 api('/pdf_pick',{}).then(function(r){if(r&&r.index<0)toast('No PDF was added.',2500);}).catch(function(){toast('Could not open the file dialog.',4000);});
}
var pdfRev=null;
function onPdfRev(s){
 var was=hasPdf;hasPdf=(s.pdfs||[]).length>0;
 $('views').style.display=(hasVideo&&hasPdf)?'flex':'none';$('swapb').style.display=(hasVideo&&hasPdf)?'':'none';
 if(hasPdf&&!was){initPdf(Math.max(0,s.pdf_focus));}
 else if(hasPdf){refreshDocLists();var P=activePane||panes[0];if(P&&s.pdf_focus>=0)openDoc(P,s.pdf_focus);}
 if(hasPdf&&view==='video')view='split';
 applyLayout();
}
function initPdf(first){
 first=first||0;
 var P=makePane(first);P.w=1;panes.push(P);layoutPanes();buildFmtUI();loadFonts();setTool('hand');openDoc(P,first);
 if(S.pdfs.length<2)$('addpane').title='Open a second view of the PDF';
}

/* ================= PDF reader: drawing / text / erase ================= */
function pt(P,pg,e,n){var r=pg.ov.getBoundingClientRect(),k=P.info.pages[n][0]/r.width;return [(e.clientX-r.left)*k,(e.clientY-r.top)*k];}
function simplify(pts){
 var out=[pts[0]];for(var i=1;i<pts.length;i++){var a=out[out.length-1],p=pts[i];if(Math.abs(p[0]-a[0])+Math.abs(p[1]-a[1])>0.8)out.push(p);}
 if(out.length<2)out.push(pts[pts.length-1]);if(out.length>3000)out=out.filter(function(_,i){return i%2===0;});return out;
}
var stroke=null;
function drawStroke(){
 var s=stroke,cv=s.pg.ov,c=cv.getContext('2d'),ppx=s.P.info.pages[s.n][0]/cv.width;
 c.clearRect(0,0,cv.width,cv.height);
 var o=s.kind==='hl'?OPT.hl:OPT.pen;
 c.strokeStyle=rgb(PAL[s.kind][o.c],s.kind==='hl'?o.alpha:1);c.lineWidth=o.w/ppx;c.lineCap='round';c.lineJoin='round';
 c.beginPath();s.css.forEach(function(p,i){if(i===0)c.moveTo(p[0],p[1]);else c.lineTo(p[0],p[1]);});
 if(s.css.length===1)c.lineTo(s.css[0][0]+0.1,s.css[0][1]);c.stroke();
}
function attach(P,pg,n){
 var cv=pg.ov;
 cv.addEventListener('pointerdown',function(e){
  if(e.button!==0)return;
  activePane=P;
  if(tool==='hand'){handSelect(P,pg,n,e);return;}
  if(tool==='psize')return;
  e.preventDefault();
  if(tool==='text'){textPointer(P,pg,n,e);return;}
  cv.setPointerCapture(e.pointerId);
  if(tool==='laser'){laserDown(pg,e);return;}
  var p=pt(P,pg,e,n);
  if(tool==='hl'&&hlMode==='text'){
   sel={P:P,pg:pg,n:n,ws:null,i0:-1,i1:-1,last:p,start:p,moved:false,rect:false};
   ensureWords(P,n).then(function(ws){if(!sel||sel.pg!==pg)return;sel.ws=ws;sel.rect=(ws.length===0);sel.i0=nearestWord(ws,sel.start);sel.i1=nearestWord(ws,sel.last);drawSel();});}
  else if(tool==='hl'||tool==='pen'){stroke={P:P,pg:pg,n:n,kind:tool,pts:[p],css:[[e.offsetX,e.offsetY]]};drawStroke();}
  else if(tool==='erase'){eraseAt(P,n,p);}
 });
 cv.addEventListener('pointermove',function(e){
  if(laserTr&&laserTr.pg===pg){laserMove(pg,e);return;}
  if(stroke&&stroke.pg===pg){stroke.pts.push(pt(P,pg,e,n));stroke.css.push([e.offsetX,e.offsetY]);drawStroke();}
  else if(sel&&sel.pg===pg){sel.last=pt(P,pg,e,n);
   if(Math.abs(sel.last[0]-sel.start[0])+Math.abs(sel.last[1]-sel.start[1])>3)sel.moved=true;
   if(sel.ws){if(!sel.rect)sel.i1=nearestWord(sel.ws,sel.last);drawSel();}}
 });
 cv.addEventListener('pointerup',function(){
  if(laserUp(pg))return;
  if(sel&&sel.pg===pg){var q=sel;sel=null;var rs=(q.moved&&q.ws)?selRects(q):[];
   if(rs.length)commit(P,n,{type:'highlight',rects:rs,color:PAL.hl[OPT.hl.c]});else clearOv(pg.ov);return;}
  if(stroke&&stroke.pg===pg){var s=stroke;stroke=null;var o=s.kind==='hl'?OPT.hl:OPT.pen;
   commit(P,n,{type:'ink',strokes:[simplify(s.pts)],color:PAL[s.kind][o.c],width:o.w,opacity:s.kind==='hl'?o.alpha:1});}
 });
 cv.addEventListener('pointercancel',function(){stroke=null;sel=null;laserUp(pg);clearOv(cv);});
}
function commit(P,n,body){
 body.doc=P.doc;body.page=n;setSaved('saving');
 api('/annot',body).then(function(r){
  if(r.error){setSaved('err',r.error);clearOv(P.pages[n].ov);return;}
  if(r.err)setSaved('err',r.err);refreshDocPage(body.doc,n);
 }).catch(function(){setSaved('err','server error');clearOv(P.pages[n].ov);});
}
function eraseAt(P,n,p){
 api('/annots/'+P.doc+'/'+n).then(function(list){
  var best=null,ba=1e18;
  (list||[]).forEach(function(a){if(a.type==='Link'||a.type==='Widget'||a.type==='Popup')return;[a.rect,a.rect2].forEach(function(r){
   if(r&&p[0]>=r[0]-2&&p[0]<=r[2]+2&&p[1]>=r[1]-2&&p[1]<=r[3]+2){var ar=(r[2]-r[0])*(r[3]-r[1]);if(ar<ba){ba=ar;best=a;}}});});
  if(best){setSaved('saving');api('/annot_del',{doc:P.doc,page:n,xref:best.xref}).then(function(r){if(r.err)setSaved('err',r.err);refreshDocPage(P.doc,n);});}
 });
}
/* Undo / Redo: the history (strokes, highlights, text, images, moves, page changes) is kept by the PDF engine */
function histOp(redoing){
 if(ed){ed.ta.focus();try{document.execCommand(redoing?'redo':'undo');}catch(e){}return;}   /* typing: undo the typing */
 var P=activePane||panes[0];if(!P||!P.info)return;
 clearSel();setSaved('saving');
 api(redoing?'/redo':'/undo',{doc:P.doc}).then(function(r){
  if(r.error){toast(r.error,6000);return;}
  if(r.empty){toast(redoing?'Nothing to redo':'Nothing to undo',1800);return;}
  if(r.err)setSaved('err',r.err);
  if(r.layout)reloadDoc(P.doc,r.page);else refreshDocPage(P.doc,r.page);
  toast(redoing?'Redone':'Undone',1100);
 }).catch(function(){setSaved('err','server error');});
}
function undo(){histOp(false);}
function redo(){histOp(true);}
/* ================= pages (blank pages, page size), images, formatted text ================= */
var U2PT={pt:1,mm:72/25.4,cm:72/2.54,'in':72},PRESETS={a4:[595.28,841.89],a3:[841.89,1190.55],a5:[419.53,595.28],letter:[612,792],legal:[612,1008]};
var insW=595.28,insH=841.89,delArm=0,osel=null,ed=null,FONTS=[];
var FMT={font:'Arial',size:16,b:false,i:false,u:false,color:'#000000',hl:false,hlc:'#ffe14d'};
function unitNow(){return $('pg-unit').value;}
function toU(p){var u=unitNow(),v=p/U2PT[u];return u==='pt'?String(Math.round(v)):String(Math.round(v*100)/100);}
function fromU(t){var v=parseFloat(t);return isFinite(v)?v*U2PT[unitNow()]:NaN;}
function curPageIdx(P){var c=(P&&P.cur)||0,n=(P&&P.pages.length)||1;return Math.max(0,Math.min(n-1,c));}
function showInsertSize(){$('pg-w').value=toU(insW);$('pg-h').value=toU(insH);}
function refreshPageFields(){
 var P=activePane||panes[0];if(!P||!P.info)return;
 var n=curPageIdx(P),sz=P.info.pages[n];
 $('pg-cur').textContent=String(n+1);$('cp-w').value=toU(sz[0]);$('cp-h').value=toU(sz[1]);$('cp-unit').textContent=unitNow();showInsertSize();
}
function presetChange(){
 var v=$('pg-preset').value;if(v==='custom')return;
 if(v==='same'){var P=activePane||panes[0];if(P&&P.info){var sz=P.info.pages[curPageIdx(P)];insW=sz[0];insH=sz[1];}}
 else{insW=PRESETS[v][0];insH=PRESETS[v][1];}
 showInsertSize();
}
function swapWH(){var t=insW;insW=insH;insH=t;showInsertSize();$('pg-preset').value='custom';}
function togglePop(id){
 ['pgpop','impop'].forEach(function(x){var e=$(x);e.style.display=(x===id&&e.style.display!=='block')?'block':'none';});
 if(id==='pgpop'&&$('pgpop').style.display==='block'){delArm=0;$('pg-del').textContent='Delete page';refreshPageFields();}
}
function sizeOk(w,h){return w>=36&&w<=14400&&h>=36&&h<=14400;}
function reloadDoc(doc,gotoPage){
 wordsCache={};clearSel();
 panes.forEach(function(P){if(P.doc===doc){P.gotoPage=gotoPage;openDoc(P,doc);}});
}
function insertBlank(){
 var P=activePane||panes[0];if(!P||!P.info)return;
 if(!sizeOk(insW,insH)){toast('Width and height must be between 0.5 and 200 inches (36 to 14400 points).',5000);return;}
 var cur=curPageIdx(P),w=$('pg-where').value,at=w==='after'?cur+1:(w==='before'?cur:(w==='start'?0:-1));
 var count=Math.max(1,Math.min(50,parseInt($('pg-count').value,10)||1));
 setSaved('saving');
 api('/page_insert',{doc:P.doc,at:at,width:insW,height:insH,count:count}).then(function(r){
  if(r.error){toast(r.error,6000);return;}
  togglePop('pgpop');reloadDoc(P.doc,r.index);toast(count+' blank page'+(count>1?'s':'')+' added',2500);
 }).catch(function(){toast('Could not add the page.',5000);});
}
function applyPageSize(){
 var P=activePane||panes[0];if(!P||!P.info)return;
 var n=curPageIdx(P),w=fromU($('cp-w').value),h=fromU($('cp-h').value);
 if(!sizeOk(w,h)){toast('Width and height must be between 0.5 and 200 inches (36 to 14400 points).',5000);return;}
 api('/page_resize',{doc:P.doc,page:n,width:w,height:h}).then(function(r){
  if(r.error){toast(r.error,6000);return;}
  togglePop('pgpop');reloadDoc(P.doc,n);
 }).catch(function(){toast('Could not resize the page.',5000);});
}
function deletePage(){
 var P=activePane||panes[0];if(!P||!P.info)return;
 if(!delArm){delArm=1;$('pg-del').textContent='Click again to delete';setTimeout(function(){delArm=0;$('pg-del').textContent='Delete page';},3500);return;}
 delArm=0;$('pg-del').textContent='Delete page';var n=curPageIdx(P);
 api('/page_delete',{doc:P.doc,page:n}).then(function(r){
  if(r.error){toast(r.error,6000);return;}
  togglePop('pgpop');reloadDoc(P.doc,Math.max(0,n-1));
 }).catch(function(){toast('Could not delete the page.',5000);});
}
/* ---- resize a page with the mouse (drag the right edge, bottom edge or corner) ---- */
function mkDiv(cls){var d=document.createElement('div');d.className=cls;return d;}
function addPsize(P){
 P.pages.forEach(function(pg,n){
  if(pg.ph)return;var r=mkDiv('phr'),b=mkDiv('phb'),c=mkDiv('phc');
  pg.el.appendChild(r);pg.el.appendChild(b);pg.el.appendChild(c);pg.ph=[r,b,c];
  r.addEventListener('mousedown',function(e){pageResizeDrag(P,pg,n,'r',e);});
  b.addEventListener('mousedown',function(e){pageResizeDrag(P,pg,n,'b',e);});
  c.addEventListener('mousedown',function(e){pageResizeDrag(P,pg,n,'rb',e);});
 });
}
function removePsize(P){P.pages.forEach(function(pg){if(pg.ph){pg.ph.forEach(function(h){h.remove();});pg.ph=null;}});}
function pageResizeDrag(P,pg,n,mode,e){
 e.preventDefault();e.stopPropagation();activePane=P;
 var d=pg.el,sz=P.info.pages[n],w0=d.clientWidth,h0=d.clientHeight,x0=e.clientX,y0=e.clientY,ppx=sz[0]/w0,nw=w0,nh=h0,tip=$('ptip');
 tip.style.display='block';
 dragH(function(ev){
  if(mode!=='b')nw=Math.max(40/ppx,w0+(ev.clientX-x0));
  if(mode!=='r')nh=Math.max(40/ppx,h0+(ev.clientY-y0));
  d.style.width=nw+'px';d.style.height=nh+'px';
  tip.style.left=(ev.clientX+14)+'px';tip.style.top=(ev.clientY+14)+'px';tip.textContent=toU(nw*ppx)+' \u00d7 '+toU(nh*ppx)+' '+unitNow();
 },function(){
  tip.style.display='none';
  var wp=Math.round(nw*ppx),hp=Math.round(nh*ppx);
  if(wp===Math.round(sz[0])&&hp===Math.round(sz[1])){relayout(P,true);return;}
  api('/page_resize',{doc:P.doc,page:n,width:wp,height:hp}).then(function(r){
   if(r.error){toast(r.error,6000);relayout(P,true);return;}reloadDoc(P.doc,n);
  }).catch(function(){relayout(P,true);});
 });
}

/* ---- selecting, moving and resizing images / text boxes ---- */
function pagePt(ev){var r=osel.pg.el.getBoundingClientRect(),k=osel.P.info.pages[osel.n][0]/r.width;return {x:(ev.clientX-r.left)*k,y:(ev.clientY-r.top)*k};}
function clearSel(){if(osel){if(osel.el&&osel.el.parentNode)osel.el.parentNode.removeChild(osel.el);osel=null;}updateFmtVisibility();}
function positionSel(){
 if(!osel)return;var k=osel.pg.el.clientWidth/osel.P.info.pages[osel.n][0],r=osel.o.vrect,s=osel.el.style;
 s.left=(r[0]*k)+'px';s.top=(r[1]*k)+'px';s.width=((r[2]-r[0])*k)+'px';s.height=((r[3]-r[1])*k)+'px';
}
function selectObject(P,n,o){
 clearSel();var pg=P.pages[n];if(!pg)return;
 var box=mkDiv('selbox');
 (o.kind==='image'?['nw','ne','sw','se']:['e']).forEach(function(h){var d=mkDiv('sh sh-'+h);d.dataset.h=h;box.appendChild(d);});
 pg.el.appendChild(box);osel={P:P,pg:pg,n:n,o:o,el:box};positionSel();
 box.addEventListener('mousedown',onSelDown);box.addEventListener('dblclick',function(e){e.preventDefault();editTextObject();});
 if(o.kind==='text'&&o.meta)syncFmtFromMeta(o.meta);
 updateFmtVisibility();
}
function onSelDown(e){
 if(e.button!==0||!osel)return;e.preventDefault();e.stopPropagation();activePane=osel.P;
 var h=e.target&&e.target.dataset?e.target.dataset.h:null;
 if(h&&osel.o.kind==='image')selResizeImg(e,h);else if(h&&osel.o.kind==='text')selResizeText(e);else selMove(e);
}
function selMove(e){
 var P=osel.P,n=osel.n,k=osel.pg.el.clientWidth/P.info.pages[n][0],r0=osel.o.vrect.slice(),x0=e.clientX,y0=e.clientY,moved=false,pw=P.info.pages[n][0],ph=P.info.pages[n][1];
 dragH(function(ev){
  var dx=(ev.clientX-x0)/k,dy=(ev.clientY-y0)/k,w=r0[2]-r0[0],h=r0[3]-r0[1];
  var nx=Math.max(0,Math.min(pw-w,r0[0]+dx)),ny=Math.max(0,Math.min(ph-h,r0[1]+dy));
  if(w>=pw)nx=r0[0]+dx;if(h>=ph)ny=r0[1]+dy;
  moved=moved||Math.abs(dx)+Math.abs(dy)>0.5;osel.o.vrect=[nx,ny,nx+w,ny+h];positionSel();
 },function(){if(moved)commitObjRect();});
}
function selResizeImg(e,h){
 var r0=osel.o.vrect.slice(),w0=r0[2]-r0[0],h0=r0[3]-r0[1],left=(h==='nw'||h==='sw'),top=(h==='nw'||h==='ne');
 var ax=left?r0[2]:r0[0],ay=top?r0[3]:r0[1];
 dragH(function(ev){
  var p=pagePt(ev),s=Math.max(Math.abs(p.x-ax)/w0,Math.abs(p.y-ay)/h0);   // proportions stay locked
  s=Math.max(s,12/Math.min(w0,h0));
  var W=w0*s,H=h0*s,x0=left?ax-W:ax,y0=top?ay-H:ay;
  osel.o.vrect=[x0,y0,x0+W,y0+H];positionSel();
 },commitObjRect);
}
function selResizeText(e){
 var o=osel.o,r0=o.vrect.slice();
 dragH(function(ev){var p=pagePt(ev),w=Math.max(40,p.x-r0[0]);o.vrect=[r0[0],r0[1],r0[0]+w,r0[3]];positionSel();},
  function(){var m=Object.assign({},o.meta||{});m.width=o.vrect[2]-o.vrect[0];replaceTextObject(m);});
}
var objBusy=false,objAgain=false,nudgeTimer=0;
function commitObjRect(){
 if(!osel)return;if(objBusy){objAgain=true;return;}
 var s=osel,o=s.o,P=s.P,n=s.n;objBusy=true;setSaved('saving');
 api('/obj_set',{doc:P.doc,page:n,xref:o.xref,rect:o.vrect}).then(function(r){
  objBusy=false;
  if(r.error){toast(r.error,6000);return;}
  if(r.xref&&r.xref!==o.xref)o.xref=r.xref;
  refreshDocPage(P.doc,n);
  if(objAgain){objAgain=false;if(osel===s)commitObjRect();}
 }).catch(function(){objBusy=false;setSaved('err','server error');});
}
function nudgeSel(k,d){
 if(!osel)return;var o=osel.o,sz=osel.P.info.pages[osel.n],r=o.vrect,w=r[2]-r[0],h=r[3]-r[1];
 var dx=k==='ArrowLeft'?-d:(k==='ArrowRight'?d:0),dy=k==='ArrowUp'?-d:(k==='ArrowDown'?d:0);
 var nx=Math.max(0,Math.min(sz[0]-w,r[0]+dx)),ny=Math.max(0,Math.min(sz[1]-h,r[1]+dy));
 o.vrect=[nx,ny,nx+w,ny+h];positionSel();clearTimeout(nudgeTimer);
 var s=osel;nudgeTimer=setTimeout(function(){if(osel===s)commitObjRect();},350);   /* one undo step per burst of arrow keys */
}
function dupSel(){
 if(!osel)return;var s=osel;setSaved('saving');
 api('/obj_dup',{doc:s.P.doc,page:s.n,xref:s.o.xref}).then(function(r){
  if(r.error){toast(r.error,5000);return;}
  refreshDocPage(s.P.doc,s.n);selectObject(s.P,s.n,{xref:r.xref,kind:r.kind,vrect:r.vrect,meta:r.meta});toast('Copy added',1500);
 }).catch(function(){setSaved('err','server error');});
}
function deleteSel(){
 if(!osel)return;var s=osel;clearSel();setSaved('saving');
 api('/annot_del',{doc:s.P.doc,page:s.n,xref:s.o.xref}).then(function(r){if(r.err)setSaved('err',r.err);refreshDocPage(s.P.doc,s.n);});
}
function listObjs(P,n){return api('/annots/'+P.doc+'/'+n).then(function(l){return Array.isArray(l)?l:[];}).catch(function(){return [];});}
function hitObject(list,p,kinds){
 var best=null,ba=1e18;
 list.forEach(function(a){
  if(kinds.indexOf(a.kind)<0)return;var r=a.vrect;
  if(p[0]>=r[0]&&p[0]<=r[2]&&p[1]>=r[1]&&p[1]<=r[3]){var ar=(r[2]-r[0])*(r[3]-r[1]);if(ar<ba){ba=ar;best=a;}}});
 return best;
}
function handSelect(P,pg,n,e){
 var p=pt(P,pg,e,n);
 listObjs(P,n).then(function(list){var b=hitObject(list,p,['image','text']);if(b)selectObject(P,n,b);else clearSel();});
}
function textPointer(P,pg,n,e){
 var p=pt(P,pg,e,n);
 listObjs(P,n).then(function(list){
  var b=hitObject(list,p,['text']);
  if(b){selectObject(P,n,b);editTextObject();}else{startText(P,pg,n,e);}
 });
}

/* ---- inserting images (file or clipboard) ---- */
function insertImageBlob(blob){
 var P=activePane||panes[0];if(!P||!P.info){toast('Open a PDF first.',3000);return;}
 var n=curPageIdx(P);
 (window.createImageBitmap?createImageBitmap(blob):Promise.reject(new Error('unsupported'))).then(function(bm){
  var MAX=2000,sc=Math.min(1,MAX/Math.max(bm.width,bm.height)),c=document.createElement('canvas');
  c.width=Math.max(1,Math.round(bm.width*sc));c.height=Math.max(1,Math.round(bm.height*sc));
  c.getContext('2d').drawImage(bm,0,0,c.width,c.height);
  var data=c.toDataURL('image/png');if(data.length>3500000)data=c.toDataURL('image/jpeg',0.9);
  var pg=P.pages[n],sz=P.info.pages[n],k=pg.el.clientWidth/sz[0];
  var nw=bm.width*0.75,nh=bm.height*0.75,f=Math.min(1,0.6*sz[0]/nw,0.6*sz[1]/nh);nw*=f;nh*=f;
  var mn=Math.min(nw,nh);if(mn<20){nw*=20/mn;nh*=20/mn;}
  var sc2=P.scrollEl,top=Math.max(0,sc2.scrollTop-pg.el.offsetTop),bot=Math.min(pg.el.clientHeight,sc2.scrollTop+sc2.clientHeight-pg.el.offsetTop);
  var cy=(bot>top?(top+bot)/2:pg.el.clientHeight/2)/k,cx=sz[0]/2;
  var x0=Math.max(0,Math.min(sz[0]-nw,cx-nw/2)),y0=Math.max(0,Math.min(sz[1]-nh,cy-nh/2)),rect=[x0,y0,x0+nw,y0+nh];
  setSaved('saving');
  return api('/obj_add',{doc:P.doc,page:n,kind:'image',rect:rect,png:data}).then(function(r){
   if(r.error){toast('Could not insert the image: '+r.error,7000);return;}
   $('impop').style.display='none';setTool('hand');refreshDocPage(P.doc,n);
   selectObject(P,n,{xref:r.xref,kind:'image',vrect:rect,meta:null});
   toast('Image added. Drag it to move, drag a corner to resize (proportions stay locked).',5000);
  });
 }).catch(function(e){toast('Could not read this image.',5000);});
}
$('imfile').addEventListener('change',function(){var f=this.files&&this.files[0];if(f)insertImageBlob(f);this.value='';});
document.addEventListener('paste',function(e){
 var t=e.target;if(t&&(t.tagName==='INPUT'||t.tagName==='TEXTAREA'))return;
 if(!panes.length)return;var items=(e.clipboardData&&e.clipboardData.items)||[];
 for(var i=0;i<items.length;i++){if(items[i].type&&items[i].type.indexOf('image/')===0){var b=items[i].getAsFile();if(b){e.preventDefault();insertImageBlob(b);return;}}}
});

/* ---- formatted text (any installed font, size, bold / italic / underline, colour, highlight) ---- */
var FCOLS=['#000000','#d12020','#1f5fe0','#1d8f3a','#8a2be2','#ffffff'],HCOLS=['#ffe14d','#7be37b','#ff9ecb','#8fd0ff','#ffb25c'];
function buildFontSelect(){
 var s=$('fnt');s.innerHTML='';
 FONTS.forEach(function(f){var o=document.createElement('option');o.value=f;o.textContent=f;o.style.fontFamily='"'+f+'"';s.appendChild(o);});
 if(FONTS.length&&FONTS.indexOf(FMT.font)<0)FMT.font=FONTS.indexOf('Arial')>=0?'Arial':FONTS[0];
 syncFmtUI();
}
function buildFmtUI(){
 var a=$('fsw');a.innerHTML='';
 FCOLS.forEach(function(c){var b=document.createElement('button');b.className='dot';b.style.background=c;b.title='Text colour '+c;b.onclick=function(){setFmt('color',c);};a.appendChild(b);});
 var h=$('fhsw');h.innerHTML='';
 HCOLS.forEach(function(c){var b=document.createElement('button');b.className='dot';b.style.background=c;b.title='Highlight colour '+c;b.onclick=function(){FMT.hlc=c;setFmt('hl',true);};h.appendChild(b);});
 $('fcol').oninput=function(){setFmt('color',this.value);};
 $('fhcol').oninput=function(){FMT.hlc=this.value;setFmt('hl',true);};
 $('fsz').onchange=function(){setFmt('size',clampSize(this.value));};
 $('ftools').addEventListener('mousedown',function(e){if(e.target&&e.target.tagName==='BUTTON')e.preventDefault();});
}
function clampSize(v){v=parseFloat(v);if(!isFinite(v))v=FMT.size;return Math.max(6,Math.min(200,Math.round(v*10)/10));}
function stepSize(d){setFmt('size',clampSize(FMT.size+d));}
function toggleFmt(k){setFmt(k,!FMT[k]);}
function syncFmtUI(){
 var f=$('fnt');if(FONTS.indexOf(FMT.font)>=0)f.value=FMT.font;
 $('fsz').value=FMT.size;
 $('f-b').classList.toggle('on',FMT.b);$('f-i').classList.toggle('on',FMT.i);$('f-u').classList.toggle('on',FMT.u);$('f-hl').classList.toggle('on',FMT.hl);
 $('fcol').value=FMT.color;$('fhcol').value=FMT.hlc;
}
function syncFmtFromMeta(m){
 FMT.font=m.font||FMT.font;FMT.size=m.size||FMT.size;FMT.b=!!m.b;FMT.i=!!m.i;FMT.u=!!m.u;FMT.color=m.color||FMT.color;FMT.hl=!!m.hl;FMT.hlc=m.hlc||FMT.hlc;syncFmtUI();
}
function updateFmtVisibility(){var show=(tool==='text')||!!ed||!!(osel&&osel.o.kind==='text');$('ftools').style.display=show?'flex':'none';}
function fmtCss(ta){
 ta.style.fontFamily='"'+FMT.font+'", sans-serif';ta.style.fontSize=(FMT.size/ed.ppx)+'px';ta.style.fontWeight=FMT.b?'700':'400';
 ta.style.fontStyle=FMT.i?'italic':'normal';ta.style.textDecoration=FMT.u?'underline':'none';ta.style.color=FMT.color;
 ta.style.background=FMT.hl?FMT.hlc:'rgba(255,255,255,.93)';
}
var fmtTimer=0,fmtBusy=false,fmtDirty=false;
function setFmt(key,val){
 FMT[key]=val;syncFmtUI();
 if(ed){fmtCss(ed.ta);var a=document.activeElement;if(a!==$('fsz')&&a!==$('fnt'))ed.ta.focus();}
 else if(osel&&osel.o.kind==='text'){clearTimeout(fmtTimer);fmtTimer=setTimeout(function(){if(fmtBusy){fmtDirty=true;return;}runFmt();},250);}
}
function runFmt(){
 if(!osel||osel.o.kind!=='text')return;fmtBusy=true;fmtDirty=false;
 var m=Object.assign({},osel.o.meta||{},{font:FMT.font,size:FMT.size,b:FMT.b,i:FMT.i,u:FMT.u,color:FMT.color,hl:FMT.hl,hlc:FMT.hlc});
 var p=replaceTextObject(m);
 Promise.resolve(p).then(function(){fmtBusy=false;if(fmtDirty)runFmt();}).catch(function(){fmtBusy=false;});
}
function breakWord(w,ctx,maxW){var out=[],cur='';for(var i=0;i<w.length;i++){var t=cur+w[i];if(ctx.measureText(t).width>maxW&&cur){out.push(cur);cur=w[i];}else cur=t;}if(cur)out.push(cur);return out;}
function wrapLines(text,ctx,maxW){
 var lines=[];
 text.split('\n').forEach(function(par){
  if(par===''){lines.push('');return;}
  var line='';
  par.split(' ').forEach(function(w){
   var frags=ctx.measureText(w).width>maxW?breakWord(w,ctx,maxW):[w];
   frags.forEach(function(f,fi){
    var test=line?(fi===0?line+' '+f:line+f):f;
    if(ctx.measureText(test).width<=maxW||!line)line=test;else{lines.push(line);line=f;}
   });
  });
  lines.push(line);
 });
 return lines;
}
function renderText(meta){
 var S=Math.min(4,8000/Math.max(40,meta.width)),c,x,lines,fs,pad,lh,font;
 for(var attempt=0;attempt<4;attempt++){
  c=document.createElement('canvas');x=c.getContext('2d');
  fs=meta.size*S;pad=3*S;lh=fs*1.25;font=(meta.i?'italic ':'')+(meta.b?'bold ':'')+fs+'px "'+meta.font+'", sans-serif';
  x.font=font;lines=wrapLines(meta.text,x,meta.width*S-2*pad);
  if(lines.length*lh+2*pad<=8000)break;S=S/2;
 }
 c.width=Math.max(1,Math.ceil(meta.width*S));c.height=Math.max(1,Math.ceil(lines.length*lh+2*pad));
 x=c.getContext('2d');x.font=font;x.textBaseline='alphabetic';
 lines.forEach(function(ln,i){
  var top=pad+i*lh,base=top+fs*0.95,tw=x.measureText(ln).width;
  if(meta.hl&&ln){x.fillStyle=meta.hlc;x.fillRect(pad-fs*0.08,top,tw+fs*0.16,lh);}
  x.fillStyle=meta.color;x.fillText(ln,pad,base);
  if(meta.u&&ln){x.fillRect(pad,base+fs*0.1,tw,Math.max(1,fs/15));}
 });
 return {data:c.toDataURL('image/png'),w:c.width/S,h:c.height/S};
}
function startText(P,pg,n,e){
 commitText();
 var r=pg.ov.getBoundingClientRect(),x=e.clientX-r.left,y=e.clientY-r.top,ppx=P.info.pages[n][0]/r.width;
 openEditor(P,pg,n,x,y,ppx,Math.max(60,Math.min(r.width-x-4,240/ppx*1)),'',null);
}
function openEditor(P,pg,n,x,y,ppx,wcss,text,obj){
 var ta=document.createElement('textarea');ta.className='tbox';ta.style.left=x+'px';ta.style.top=y+'px';ta.style.width=wcss+'px';ta.rows=1;ta.value=text;
 ed={P:P,pg:pg,n:n,ta:ta,ppx:ppx,x:x,y:y,obj:obj,done:false};fmtCss(ta);pg.el.appendChild(ta);
 function grow(){ta.style.height='auto';ta.style.height=ta.scrollHeight+'px';}
 ta.addEventListener('input',grow);
 ta.addEventListener('keydown',function(ev){ev.stopPropagation();if(ev.key==='Escape'||(ev.key==='Enter'&&(ev.ctrlKey||ev.metaKey))){ev.preventDefault();commitText();}});
 ta.addEventListener('blur',function(ev){var rt=ev.relatedTarget;if(rt&&$('ftools').contains(rt))return;setTimeout(function(){if(ed&&ed.ta===ta)commitText();},120);});
 updateFmtVisibility();setTimeout(function(){ta.focus();grow();},0);
}
function sameMeta(a,b){
 if(!a||!b)return false;
 return a.text===b.text&&a.font===b.font&&a.size===b.size&&!!a.b===!!b.b&&!!a.i===!!b.i&&!!a.u===!!b.u&&a.color===b.color&&!!a.hl===!!b.hl&&(!a.hl||a.hlc===b.hlc)&&Math.abs((a.width||0)-(b.width||0))<0.6;
}
function commitText(){
 if(!ed||ed.done)return;var t=ed;t.done=true;ed=null;
 var val=t.ta.value.replace(/\s+$/,''),w=t.ta.offsetWidth||200;t.ta.remove();updateFmtVisibility();
 if(!val){   /* an emptied text box is removed (Undo brings it back) */
  if(t.obj){setSaved('saving');api('/annot_del',{doc:t.P.doc,page:t.n,xref:t.obj.xref}).then(function(r){if(r.err)setSaved('err',r.err);refreshDocPage(t.P.doc,t.n);});}
  return;}
 var meta={text:val,font:FMT.font,size:FMT.size,b:FMT.b,i:FMT.i,u:FMT.u,color:FMT.color,hl:FMT.hl,hlc:FMT.hlc,width:Math.max(40,w*t.ppx)};
 if(t.obj&&sameMeta(t.obj.meta,meta)){selectObject(t.P,t.n,t.obj);return;}   /* nothing changed: no new history step */
 var img=renderText(meta),x=t.x*t.ppx,y=t.y*t.ppx,rect=[x,y,x+img.w,y+img.h],P=t.P,n=t.n;
 setSaved('saving');
 var call=t.obj?api('/obj_set',{doc:P.doc,page:n,xref:t.obj.xref,rect:rect,png:img.data,meta:meta}):api('/obj_add',{doc:P.doc,page:n,kind:'text',rect:rect,png:img.data,meta:meta});
 call.then(function(r){
  if(r.error){toast('Could not save the text: '+r.error,7000);return;}
  refreshDocPage(P.doc,n);selectObject(P,n,{xref:r.xref,kind:'text',vrect:rect,meta:meta});
 }).catch(function(){setSaved('err','server error');});
}
function editTextObject(){
 if(!osel||osel.o.kind!=='text')return;
 var o=osel.o,m=o.meta||{text:''},P=osel.P,pg=osel.pg,n=osel.n,k=pg.el.clientWidth/P.info.pages[n][0];
 syncFmtFromMeta(m);clearSel();
 openEditor(P,pg,n,o.vrect[0]*k,o.vrect[1]*k,1/k,(m.width||(o.vrect[2]-o.vrect[0]))*k,m.text||'',o);
}
function replaceTextObject(meta){
 if(!osel||osel.o.kind!=='text')return null;
 var s=osel,o=s.o,P=s.P,n=s.n,img=renderText(meta),x=o.vrect[0],y=o.vrect[1],rect=[x,y,x+img.w,y+img.h];
 setSaved('saving');
 return api('/obj_set',{doc:P.doc,page:n,xref:o.xref,rect:rect,png:img.data,meta:meta}).then(function(r){
  if(r.error){toast(r.error,6000);return;}
  o.xref=r.xref;o.vrect=rect;o.meta=meta;if(osel===s)positionSel();refreshDocPage(P.doc,n);
 });
}
function loadFonts(){
 fetch(U('/fonts')).then(function(r){return r.json();}).then(function(l){FONTS=(Array.isArray(l)&&l.length)?l:['Arial','Times New Roman','Courier New'];buildFontSelect();})
  .catch(function(){FONTS=['Arial','Times New Roman','Courier New'];buildFontSelect();});
}

/* ================= PDF reader: search ================= */
function drawSearch(P){
 if(!P.pages.length)return;
 P.pages.forEach(function(pg){clearOv(pg.sr);});
 var flat=P.hits;
 flat.forEach(function(h,i){var pg=P.pages[h.page];if(!pg)return;var c=pg.sr.getContext('2d'),k=pg.sr.width/P.info.pages[h.page][0];
  c.fillStyle=(i===P.hi)?'rgba(255,140,0,.55)':'rgba(255,220,0,.35)';c.fillRect(h.r[0]*k,h.r[1]*k,(h.r[2]-h.r[0])*k,(h.r[3]-h.r[1])*k);});
}
function runSearch(P,q){
 P.query=q;
 return fetch(U('/search/'+P.doc,'q='+encodeURIComponent(q))).then(function(r){return r.json();}).then(function(res){
  P.hits=[];(res.hits||[]).forEach(function(h){h.rects.forEach(function(r){P.hits.push({page:h.page,r:r});});});
  P.hi=P.hits.length?0:-1;drawSearch(P);showHit(P);
  $('qc').textContent=P.hits.length?('1/'+P.hits.length):'0 found';
 });
}
function showHit(P){
 if(P.hi<0||!P.hits.length)return;var h=P.hits[P.hi],pg=P.pages[h.page];if(!pg)return;
 var k=pg.el.clientWidth/P.info.pages[h.page][0];P.scrollEl.scrollTop=pg.el.offsetTop+h.r[1]*k-80;
 drawSearch(P);$('qc').textContent=(P.hi+1)+'/'+P.hits.length;
}
function searchStep(d){
 var P=activePane||panes[0];if(!P)return;var q=$('q').value.trim();
 if(!q){P.hits=[];P.hi=-1;drawSearch(P);$('qc').textContent='';return;}
 if(P.query!==q||!P.hits.length){runSearch(P,q);return;}
 P.hi=(P.hi+d+P.hits.length)%P.hits.length;showHit(P);
}
$('q').addEventListener('keydown',function(e){e.stopPropagation();if(e.key==='Enter'){searchStep(e.shiftKey?-1:1);}else if(e.key==='Escape'){this.value='';searchStep(1);this.blur();}});

/* ================= calculator ================= */
var CALC_ROWS=[
 [['sin','sin('],['cos','cos('],['tan','tan('],['ln','ln('],['log','log(']],
 [['asin','asin('],['acos','acos('],['atan','atan('],['\u221a','sqrt('],['x\u00b2','^2']],
 [['\u03c0','pi'],['e','e'],['x^y','^'],['n!','!'],['%','%']],
 [['(','('],[')',')'],['Del','BS'],['C','C'],['\u00f7','/']],
 [['7','7'],['8','8'],['9','9'],['\u00d7','*'],['ans','ans']],
 [['4','4'],['5','5'],['6','6'],['\u2212','-'],['\u00b1','NEG']],
 [['1','1'],['2','2'],['3','3'],['+','+'],['1/x','INV']],
 [['0','0',2],['.','.'],['=','EQ',2]]
];
var cDeg=true,cAns=0,cFresh=false,cHist=[];
function calcNorm(s){return String(s).replace(/\u00d7/g,'*').replace(/\u00f7/g,'/').replace(/\u2212/g,'-').replace(/\u03c0/g,'pi').replace(/\u221a/g,'sqrt').replace(/\*\*/g,'^');}
function calcEval(src,deg,ans){
 var s=calcNorm(src),toks=[],re=/\s*(?:(\d+\.?\d*(?:[eE][+-]?\d+)?|\.\d+(?:[eE][+-]?\d+)?)|([A-Za-z]+)|(.))/y,m;
 re.lastIndex=0;
 while(re.lastIndex<s.length){
  m=re.exec(s);if(!m)break;
  if(m[1]!==undefined)toks.push({t:'n',v:parseFloat(m[1])});
  else if(m[2]!==undefined)toks.push({t:'i',v:m[2].toLowerCase()});
  else if(m[3]!==undefined&&m[3].trim()!=='')toks.push({t:'o',v:m[3]});
 }
 if(!toks.length)throw new Error('empty');
 var p=0,k=deg?Math.PI/180:1;
 function fail(){throw new Error('syntax');}
 function isOp(v){var t=toks[p];return !!t&&t.t==='o'&&t.v===v;}
 function startsOperand(){var t=toks[p];return !!t&&(t.t==='n'||t.t==='i'||(t.t==='o'&&t.v==='('));}
 function fact(v){if(v<0||v!==Math.floor(v)||v>170)fail();var r=1;for(var i=2;i<=v;i++)r*=i;return r;}
 var CONST={pi:Math.PI,e:Math.E};
 var FUNCS={sin:function(x){return Math.sin(x*k);},cos:function(x){return Math.cos(x*k);},tan:function(x){if(Math.abs(Math.cos(x*k))<1e-12)fail();return Math.tan(x*k);},
  asin:function(x){return Math.asin(x)/k;},acos:function(x){return Math.acos(x)/k;},atan:function(x){return Math.atan(x)/k;},
  sinh:Math.sinh,cosh:Math.cosh,tanh:Math.tanh,ln:Math.log,log:Math.log10,sqrt:Math.sqrt,cbrt:Math.cbrt,abs:Math.abs,exp:Math.exp,
  floor:Math.floor,ceil:Math.ceil,round:Math.round,fact:fact};
 function expr(){var v=term();while(isOp('+')||isOp('-')){var o=toks[p++].v,r=term();v=o==='+'?v+r:v-r;}return v;}
 function term(){var v=unary();for(;;){if(isOp('*')||isOp('/')){var o=toks[p++].v,r=unary();v=o==='*'?v*r:v/r;}else if(startsOperand()){if(toks[p].t==='n'&&toks[p-1]&&toks[p-1].t==='n')fail();v=v*unary();}else break;}return v;}
 function unary(){if(isOp('-')){p++;return -unary();}if(isOp('+')){p++;return unary();}return power();}
 function power(){var b=postfix();if(isOp('^')){p++;return Math.pow(b,unary());}return b;}
 function postfix(){var v=primary();for(;;){if(isOp('!')){p++;v=fact(v);}else if(isOp('%')){p++;v=v/100;}else break;}return v;}
 function primary(){
  var t=toks[p];if(!t)fail();
  if(t.t==='n'){p++;return t.v;}
  if(t.t==='o'&&t.v==='('){p++;var v=expr();if(!isOp(')'))fail();p++;return v;}
  if(t.t==='i'){p++;
   if(Object.prototype.hasOwnProperty.call(CONST,t.v))return CONST[t.v];
   if(t.v==='ans')return ans;
   if(!Object.prototype.hasOwnProperty.call(FUNCS,t.v))fail();
   var a;if(isOp('(')){p++;a=expr();if(!isOp(')'))fail();p++;}else{a=power();}
   return FUNCS[t.v](a);}
  fail();
 }
 var r=expr();if(p!==toks.length)fail();return r;
}
function calcFmt(v){
 if(!isFinite(v)||isNaN(v))return 'Error';
 if(Math.abs(v)<1e-12)return '0';
 return String(parseFloat(v.toPrecision(12)));
}
function calcInsert(text){
 var el=$('cin'),a=el.selectionStart,b=el.selectionEnd;if(a==null){a=b=el.value.length;}
 el.value=el.value.slice(0,a)+text+el.value.slice(b);el.selectionStart=el.selectionEnd=a+text.length;el.focus();
}
function calcKey(v){
 var el=$('cin');
 if(v==='C'){el.value='';$('cout').textContent='';cFresh=false;return;}
 if(v==='BS'){el.value=el.value.slice(0,-1);return;}
 if(v==='EQ'){calcRun();return;}
 if(v==='NEG'){el.value=el.value.charAt(0)==='-'?el.value.slice(1):'-'+el.value;return;}
 if(v==='INV'){var c=el.value.trim();if(c)el.value='1/('+c+')';return;}
 if(cFresh){cFresh=false;if('+-*/^%!'.indexOf(v)>=0){el.value=calcFmt(cAns);}else{el.value='';}}
 calcInsert(v);
}
function calcRun(){
 var el=$('cin'),ex=el.value.trim();if(!ex)return;
 var text,val=null;
 try{val=calcEval(ex,cDeg,cAns);text=calcFmt(val);}catch(e){text='Error';val=null;}
 var out=$('cout');out.textContent=text;out.style.color=(text==='Error')?'#f85149':'#3fb950';
 if(val!==null&&text!=='Error'){cAns=val;cHist.unshift([ex,text]);cHist=cHist.slice(0,20);cFresh=true;renderCalcHist();}
}
function renderCalcHist(){
 var h=$('chist');h.innerHTML='';
 cHist.forEach(function(it){var d=document.createElement('div');d.textContent=it[0]+'  =  '+it[1];d.onclick=function(){$('cin').value=it[0];cFresh=false;$('cin').focus();};h.appendChild(d);});
}
function calcDeg(){cDeg=!cDeg;$('cdeg').textContent=cDeg?'DEG':'RAD';}
function buildCalc(){
 var pad=$('cpad');pad.innerHTML='';
 CALC_ROWS.forEach(function(row){row.forEach(function(it){
  var b=document.createElement('button');b.className='cb'+(it[1]==='EQ'?' eq':((/^[0-9.]$/.test(it[1]))?'':' op'));b.textContent=it[0];
  if(it[2])b.style.gridColumn='span '+it[2];
  b.onclick=function(){calcKey(it[1]);};pad.appendChild(b);});});
 $('cin').addEventListener('keydown',function(e){e.stopPropagation();if(e.key==='Enter'){e.preventDefault();calcKey('EQ');}else if(e.key==='Escape'){calcKey('C');}else if(cFresh&&e.key.length===1){
  if('+-*/^%!'.indexOf(e.key)>=0){this.value=calcFmt(cAns);}else if(!e.ctrlKey&&!e.altKey){this.value='';}cFresh=false;}});
 $('chead').addEventListener('mousedown',function(e){
  if(e.target.tagName==='BUTTON')return;e.preventDefault();
  var c=$('calc'),r=c.getBoundingClientRect(),dx=e.clientX-r.left,dy=e.clientY-r.top;
  dragH(function(ev){c.style.left=Math.max(0,Math.min(window.innerWidth-120,ev.clientX-dx))+'px';c.style.top=Math.max(0,Math.min(window.innerHeight-60,ev.clientY-dy))+'px';});
 });
}
function toggleCalc(){var c=$('calc');c.style.display=c.style.display==='block'?'none':'block';if(c.style.display==='block')$('cin').focus();}
buildCalc();

/* ================= laser pointer (temporary, fades like OneNote) ================= */
var LASER={trails:[],raf:0,life:2400},laserTr=null;
function laserStart(){if(!LASER.raf)LASER.raf=requestAnimationFrame(laserFrame);}
function laserFrame(){
 LASER.raf=0;var now=performance.now(),pgs=[];
 LASER.trails.forEach(function(t){
  t.pts=t.pts.filter(function(q){return now-q[2]<LASER.life;});
  if(pgs.indexOf(t.pg)<0)pgs.push(t.pg);});
 LASER.trails=LASER.trails.filter(function(t){return t.pts.length||t.down;});
 pgs.forEach(function(pg){clearOv(pg.lz);});
 LASER.trails.forEach(function(t){
  var c=t.pg.lz.getContext('2d'),col=PAL.laser[t.c],n=t.pts.length;
  c.lineCap='round';c.lineJoin='round';
  for(var i=1;i<n;i++){
   var a=1-(now-t.pts[i][2])/LASER.life;a=Math.max(0,Math.min(1,a));
   c.shadowColor=rgb(col,a);c.shadowBlur=14;c.strokeStyle=rgb(col,a);c.lineWidth=t.w*(0.35+0.65*a);
   c.beginPath();c.moveTo(t.pts[i-1][0],t.pts[i-1][1]);c.lineTo(t.pts[i][0],t.pts[i][1]);c.stroke();
   c.shadowBlur=0;c.strokeStyle='rgba(255,255,255,'+(0.55*a)+')';c.lineWidth=Math.max(1,t.w*0.3*a);c.stroke();
  }
  if(n&&t.down){var q=t.pts[n-1];c.shadowColor=rgb(col,1);c.shadowBlur=18;c.fillStyle=rgb(col,0.95);
   c.beginPath();c.arc(q[0],q[1],t.w*0.9,0,6.2832);c.fill();c.shadowBlur=0;c.fillStyle='rgba(255,255,255,.9)';
   c.beginPath();c.arc(q[0],q[1],t.w*0.35,0,6.2832);c.fill();}
 });
 if(LASER.trails.length)laserStart();
}
function laserDown(pg,e){
 var r=pg.lz.getBoundingClientRect();
 laserTr={pg:pg,pts:[[e.clientX-r.left,e.clientY-r.top,performance.now()]],c:OPT.laser.c,w:OPT.laser.w,down:true};
 LASER.trails.push(laserTr);laserStart();
}
function laserMove(pg,e){
 if(!laserTr||laserTr.pg!==pg)return false;
 var r=pg.lz.getBoundingClientRect();laserTr.pts.push([e.clientX-r.left,e.clientY-r.top,performance.now()]);laserStart();return true;
}
function laserUp(pg){if(laserTr&&laserTr.pg===pg){laserTr.down=false;laserTr=null;laserStart();return true;}return false;}

/* ================= keyboard / wheel ================= */
document.addEventListener('keydown',function(e){
 if(capturing){
  e.preventDefault();e.stopPropagation();
  if(e.key==='Escape'){capturing=null;buildKeyUI();return;}
  var c=combo(e);if(!c)return;setKey(capturing,e.key==='Backspace'?'':c);capturing=null;return;}
 var tg=e.target,typing=tg&&(tg.tagName==='INPUT'||tg.tagName==='SELECT'||tg.tagName==='TEXTAREA'),k=e.key||'';
 if(k==='F5'||k==='F11'||k==='F12'||(e.ctrlKey&&k.length===1&&'rpuownt'.indexOf(k.toLowerCase())>=0)){e.preventDefault();return;}
 if(e.ctrlKey&&k.toLowerCase()==='s'){e.preventDefault();savePdf();return;}
 if(e.ctrlKey&&k.toLowerCase()==='f'&&hasPdf){e.preventDefault();$('q').focus();$('q').select();return;}
 if(typing){if(e.altKey)e.preventDefault();return;}
 if(osel&&(k==='Delete'||k==='Backspace')){e.preventDefault();deleteSel();return;}
 if(k==='Escape'&&osel){clearSel();return;}
 if(e.ctrlKey&&!e.altKey&&k.toLowerCase()==='z'){e.preventDefault();if(e.shiftKey)redo();else undo();return;}
 if(e.ctrlKey&&!e.altKey&&k.toLowerCase()==='y'){e.preventDefault();redo();return;}
 if(e.ctrlKey&&!e.altKey&&k.toLowerCase()==='d'&&osel){e.preventDefault();dupSel();return;}
 if(osel&&!e.ctrlKey&&!e.altKey&&k.indexOf('Arrow')===0){e.preventDefault();nudgeSel(k,e.shiftKey?10:1);return;}
 var act=keyAct[combo(e)];
 if(act&&hasVideo){e.preventDefault();runAction(act);return;}
 if(hoverPane==='pv'&&hasVideo){
  if(k==='ArrowLeft'){seek(-10);e.preventDefault();}else if(k==='ArrowRight'){seek(10);e.preventDefault();}else if(k===' '){toggle();e.preventDefault();}}
},true);
document.addEventListener('wheel',function(e){if(e.ctrlKey){e.preventDefault();if(hoverPane==='pp'&&activePane)zoomBy(activePane,e.deltaY<0?1.1:1/1.1);}},{passive:false});
document.addEventListener('contextmenu',function(e){e.preventDefault();});

/* ================= state sync / boot ================= */
var lastPdfErr='';
function syncQueue(){
 var q=S.queue||[],sig=q.map(function(x){return x.id+(x.title?'t':'')+(x.done?'d':'');}).join(',')+'|'+curVid;
 if(sig===qSig)return;qSig=sig;
 var old={};queue.forEach(function(it){if(it.title)old[it.id]=it.title;});
 queue=q.map(function(x){return {id:x.id,start:x.start,title:x.title||old[x.id]||'',done:x.done};});
 renderQueue();
 if(ended&&hasVideo){var i=qIdx();if(i>=0&&i<queue.length-1){ended=false;playQ(i+1,true);}}
}
function sync(s){
 S=s;syncPause();
 if(pdfRev===null)pdfRev=s.pdf_rev||0;else if(s.pdf_rev!==pdfRev){pdfRev=s.pdf_rev;if(dsOpen)closeDs();onPdfRev(s);}
 $('dsb').style.display=(s.tmode==='tapasya')?'':'none';
 if(s.ds_pending){if(!dsAck){dsAck=true;api('/ds_ack',{});if(!dsOpen)openDs();}}else dsAck=false;
 document.body.classList.toggle('inv',!!s.invert);var ib=$('invb');if(ib)ib.className='b'+(s.invert?' acc':'');
 if(!prayerPaused)setPB(false,'');if(hasVideo)syncQueue();applyYa();
 if(s.pdf){var sv=$('saved');
  if(s.pdf.err){if(s.pdf.err!==lastPdfErr){lastPdfErr=s.pdf.err;toast('Could not save PDF edits (will keep retrying): '+s.pdf.err,9000);}
   sv.textContent='Not saved';sv.style.color='#f85149';sv.title=s.pdf.err;}
  else{lastPdfErr='';if(s.pdf.dirty){sv.textContent='Saving...';sv.style.color='#d29922';}else{sv.textContent='Saved';sv.style.color='#3fb950';sv.title='';}}}
 $('dbtn').textContent='Doubts ('+S.doubts+')';
 var dk=JSON.stringify(S.doubt_list||[]);if(dk!==window._dk){window._dk=dk;var ul=$('dlist');ul.innerHTML='';
 (S.doubt_list||[]).forEach(function(t){var li=document.createElement('li');li.textContent=t;ul.insertBefore(li,ul.firstChild);});}
 if(S.audio&&S.audio.loaded){$('aud').style.display='flex';$('abtn').textContent=S.audio.playing?'Pause audio':'Play audio';if(!dragVol)$('vol').value=S.audio.volume;}
}
function renderTop(){
 if(!S)return;
 var paused=(S.phase==='paused'),over=!!S.study_wait,rem=paused?S.paused_rem:(S.phase_end-Date.now())/1000;
 var ot=over?Math.max(0,-rem):0,show=over&&!paused;   // overtime: the clock counts UP and counts as study time
 if(!over&&rem<0)rem=0;
 $('exitb').style.display=show?'':'none';$('sbrk').style.display=(show&&S.cycle<S.cycles)?'':'none';
 $('toself').style.display=(S.mode==='lecture'&&(S.phase==='study'||S.phase==='paused'))?'':'none';
 $('timer').textContent=over?('+'+tm(ot)):tm(rem);
 var low=!over&&!paused&&rem<=60&&rem>0;$('timer').style.color=over?'#3fb950':(low?'#d29922':'');$('extb').className='b'+((low||over)?' acc':'');
 $('phase').textContent=paused?(over?'Paused \u00b7 overtime':'Paused'):(over?'Overtime':('Session '+S.cycle+' of '+S.cycles));
 var f=over?1:1-rem/Math.max(1,S.phase_total);$('prog').style.width=Math.max(0,Math.min(1,f))*100+'%';
 $('prog').style.background=paused?'#d29922':(over?'#3fb950':'');
}
api('/state').then(function(s){
 S=s;hasVideo=!!S.has_video;hasPdf=(S.pdfs||[]).length>0;ratio=S.split||55;swap=!!S.swap;
 document.body.classList.toggle('lec',S.mode==='lecture');
 $('brand').textContent=(S.mode==='lecture'?'Lecture':'Self study')+' \u00b7 '+(S.tmode==='sangharsh'?'Sangharsh':'Tapasya');
 $('views').style.display=(hasVideo&&hasPdf)?'flex':'none';
 $('swapb').style.display=(hasVideo&&hasPdf)?'':'none';
 $('vpp').style.display=hasVideo?'':'none';
 $('speedbox').style.display=hasVideo?'flex':'none';
 keys=JSON.parse(JSON.stringify(DEFAULT_KEYS));Object.keys(S.keys||{}).forEach(function(a){if(a in keys)keys[a]=S.keys[a];});
 rebuildKeyMap();buildKeyUI();$('keys').style.display=hasVideo?'block':'none';$('lecs').style.display=hasVideo?'block':'none';
 speed=Math.max(0.5,Math.min(3,S.speed||1));$('spv').textContent=speed.toFixed(1)+'x';
 applyLayout();
 if(hasVideo)loadYT();
 if(hasPdf)initPdf();
 if(S.yt_audio&&S.yt_audio.id)initYtAudio();
 sync(S);
 setInterval(function(){api('/state').then(sync).catch(function(){});},900);
 setInterval(renderTop,250);renderTop();
});
</script></body></html>
"""


BACKUP_DIR = os.path.join(os.path.expanduser("~"), ".study_lock_backups")


def load_fitz():
    try:
        import pymupdf as fitz
        return fitz
    except Exception:
        pass
    try:
        import fitz
        return fitz
    except Exception:
        return None


PDF_LOG = os.path.join(os.path.expanduser("~"), ".study_lock_pdf.log")


def pdf_log(msg):
    """Tiny diagnostic log (C:\\Users\\<you>\\.study_lock_pdf.log) so save problems can be traced."""
    try:
        if os.path.exists(PDF_LOG) and os.path.getsize(PDF_LOG) > 400_000:
            os.replace(PDF_LOG, PDF_LOG + ".old")
        with open(PDF_LOG, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S  ") + msg + "\n")
    except Exception:
        pass


_FONT_STYLE_WORDS = {"bold", "italic", "oblique", "regular"}


def _font_families(value_name):
    """'Arial Bold Italic (TrueType)' / 'Cambria & Cambria Math (TrueType)' -> family names."""
    name = re.sub(r"\s*\((TrueType|OpenType|All res|VGA res)\)\s*$", "", value_name or "", flags=re.I)
    out = []
    for part in name.split(" & "):
        words = part.strip().split()
        while len(words) > 1 and words[-1].lower() in _FONT_STYLE_WORDS:
            words.pop()
        fam = " ".join(words).strip()
        if fam:
            out.append(fam)
    return out


_FONTS_CACHE = []


def system_fonts():
    """Font families installed on this computer (Windows registry); common fallbacks elsewhere."""
    if _FONTS_CACHE:
        return list(_FONTS_CACHE)
    names = set()
    if IS_WIN:
        try:
            import winreg
            for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
                try:
                    with winreg.OpenKey(root, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Fonts") as k:
                        i = 0
                        while True:
                            try:
                                value_name = winreg.EnumValue(k, i)[0]
                            except OSError:
                                break
                            i += 1
                            names.update(_font_families(value_name))
                except OSError:
                    pass
        except Exception:
            pass
    if not names:
        names = {"Arial", "Times New Roman", "Courier New", "Verdana", "Georgia", "Calibri", "Segoe UI",
                 "Tahoma", "Trebuchet MS", "Comic Sans MS"}
    _FONTS_CACHE[:] = sorted(names, key=str.lower)
    return list(_FONTS_CACHE)


class PdfStore:
    """PDF engine (PyMuPDF).

    * Each PDF is read into memory once, so StudyLock never keeps the original file locked.
    * Edits (pen highlighter, pen, text, eraser) are applied in memory immediately.
    * A background saver writes the whole PDF back into the ORIGINAL file shortly after the last
      edit (temp file + atomic replace, retried if another program is touching the file).
    * If a save fails the edits stay in memory and are retried; nothing is thrown away.
    * Undo / Redo: every edit (strokes, highlights, text, images, moves, page changes) is recorded as a
      reversible step; see _record / _apply.
    * No backup copies are made. (Only if the original file can not be written at all when the
      session closes, one rescue copy of your edits is stored so they are not lost.)
    """
    SAVE_DELAY = 0.6

    def __init__(self):
        self.lock = threading.RLock()
        self.docs = {}              # path -> {"doc", "dirty", "t", "err"}
        self.cache = OrderedDict()
        self.ver = {}
        self.fz = load_fitz()
        self.saving = False
        threading.Thread(target=self._saver, daemon=True).start()

    # ---- documents
    def _need(self):
        if self.fz is None:
            raise RuntimeError("PDF engine (PyMuPDF) is not installed in this build")

    def _entry(self, path):
        self._need()
        e = self.docs.get(path)
        if e is None:
            with open(path, "rb") as f:
                data = f.read()
            d = self.fz.open(stream=data, filetype="pdf")
            e = {"doc": d, "dirty": False, "t": 0.0, "err": None,
                 "hist": [], "redo": [], "u2x": {}, "x2u": {}, "specs": {}, "nuid": 1}
            self.docs[path] = e
            pdf_log(f"opened {path} ({len(data)} bytes, {len(d)} pages)")
        return e

    def _doc(self, path):
        return self._entry(path)["doc"]

    def info(self, path):
        with self.lock:
            d = self._doc(path)
            if d.needs_pass:
                raise RuntimeError("this PDF is password protected")
            pages = []
            for i in range(len(d)):
                r = d[i].rect
                pages.append([round(r.width, 2), round(r.height, 2)])
            writable = os.access(path, os.W_OK) and os.access(os.path.dirname(path) or ".", os.W_OK)
            return {"pages": pages, "writable": bool(writable)}

    def _bump(self, path):
        self.ver[path] = self.ver.get(path, 0) + 1
        for k in [k for k in self.cache if k[0] == path]:
            self.cache.pop(k, None)

    def render(self, path, n, width):
        """Returns (bytes, content_type). Pages are cached; JPEG keeps rendering fast."""
        with self.lock:
            key = (path, n, int(width), self.ver.get(path, 0))
            hit = self.cache.get(key)
            if hit is not None:
                self.cache.move_to_end(key)
                return hit
            page = self._doc(path)[n]
            scale = max(0.3, min(6.0, float(width) / max(1.0, page.rect.width)))
            pix = page.get_pixmap(matrix=self.fz.Matrix(scale, scale), alpha=False)
            try:
                res = (pix.tobytes("jpeg", jpg_quality=88), "image/jpeg")
            except Exception:
                res = (pix.tobytes("png"), "image/png")
            self.cache[key] = res
            while len(self.cache) > 40:
                self.cache.popitem(last=False)
            return res

    # ---- coordinates: the page shows the ROTATED view, annotations are stored UNROTATED
    def _unrot_pt(self, page, x, y):
        if not page.rotation:
            return (x, y)
        p = self.fz.Point(x, y) * page.derotation_matrix
        return (p.x, p.y)

    def _unrot_rect(self, page, r):
        rect = self.fz.Rect(*[float(v) for v in r])
        if page.rotation:
            rect = rect * page.derotation_matrix
            rect.normalize()
        return rect

    def _visible(self, page, r):
        """Rect -> [x0, y0, x1, y1] in the coordinates shown on screen."""
        if page.rotation:
            pr = page.rect

            def inside(q):
                return q.x0 >= pr.x0 - 1 and q.y0 >= pr.y0 - 1 and q.x1 <= pr.x1 + 1 and q.y1 <= pr.y1 + 1
            if not inside(r):
                q = r * page.rotation_matrix
                q.normalize()
                r = q
        return [r.x0, r.y0, r.x1, r.y1]

    def _annot_visible(self, page, r):
        """Annotation rectangles are stored un-rotated; give back the on-screen (rotated) rectangle."""
        if page.rotation:
            q = r * page.rotation_matrix
            q.normalize()
            r = q
        return [r.x0, r.y0, r.x1, r.y1]

    # ---- reading
    def words(self, path, n):
        with self.lock:
            page = self._doc(path)[n]
            return [[round(v, 2) for v in self._visible(page, self.fz.Rect(w[0], w[1], w[2], w[3]))]
                    for w in page.get_text("words")]

    def annots(self, path, n):
        with self.lock:
            page = self._doc(path)[n]
            out = []
            for a in (page.annots() or []):
                r = a.rect
                item = {"xref": a.xref, "type": a.type[1], "rect": [r.x0, r.y0, r.x1, r.y1],
                        "vrect": self._annot_visible(page, r), "kind": "other"}
                if page.rotation:                       # also offer the rotated view of the same box
                    item["rect2"] = item["vrect"]
                if item["type"] == "Stamp":
                    try:
                        info = a.info or {}
                        if info.get("title") == "StudyLockText":
                            item["kind"] = "text"
                            try:
                                item["meta"] = json.loads(info.get("subject") or "{}")
                            except ValueError:
                                item["meta"] = {"text": info.get("content", "")}
                        elif info.get("title") == "StudyLockImage":
                            item["kind"] = "image"
                    except Exception:
                        pass
                out.append(item)
            return out

    def search(self, path, q):
        with self.lock:
            d = self._doc(path)
            hits, total = [], 0
            for i in range(len(d)):
                page = d[i]
                rects = page.search_for(q)
                if rects:
                    hits.append({"page": i, "rects": [self._visible(page, r) for r in rects]})
                    total += len(rects)
                    if total >= 500:
                        break
            return {"hits": hits}

    # ---- editing (in memory) + saving
    def _dirty(self, path, e):
        e["dirty"] = True
        e["t"] = time.monotonic()
        self._bump(path)

    # ---- undo / redo
    # Every change is recorded as a small step that can be reversed exactly:
    #   ("add", uid, page)  ("del", uid, page)  ("set", uid, page, before, after)
    #   ("pins", first, count, w, h)  ("pdel", page, snapshot)  ("pres", page, old_w, old_h, new_w, new_h)
    # An annotation keeps its `uid` for life; its PDF object number (xref) may change when an undo / redo
    # re-creates it, so history never stores xrefs. Steps are always undone / redone in strict order, which
    # keeps page numbers consistent. History lives for the current study session.
    HIST_MAX = 400
    HIST_BYTES = 300 * 1024 * 1024

    def _record(self, e, op):
        e["hist"].append(op)
        e["redo"].clear()                       # a new action ends the redo chain
        self._trim(e)

    def _trim(self, e):
        while len(e["hist"]) > self.HIST_MAX:
            e["hist"].pop(0)
        total = sum(len(o[2]) for o in e["hist"] if o[0] == "pdel" and o[2])
        while total > self.HIST_BYTES and e["hist"]:
            o = e["hist"].pop(0)
            if o[0] == "pdel" and o[2]:
                total -= len(o[2])

    def _reg(self, e, xref, spec):
        uid = e["nuid"]
        e["nuid"] += 1
        e["u2x"][uid] = int(xref)
        e["x2u"][int(xref)] = uid
        e["specs"][uid] = spec
        return uid

    @staticmethod
    def _xy(p):
        return (float(p[0]), float(p[1]))

    @staticmethod
    def _is_pt(o):
        if hasattr(o, "x") and hasattr(o, "y"):
            return True
        try:
            return len(o) == 2 and all(isinstance(c, (int, float)) for c in o)
        except TypeError:
            return False

    @staticmethod
    def _rl(r):
        return [float(r.x0), float(r.y0), float(r.x1), float(r.y1)]

    def _capture(self, page, a):
        """Describe an existing annotation (un-rotated page coordinates) so it can be re-created.
        None = this kind of annotation cannot be restored."""
        t = a.type[1]
        cols = a.colors or {}
        stroke = tuple(cols.get("stroke") or (1, 0.9, 0.2))[:3]
        if t == "Ink":
            v = a.vertices or []
            strokes = [v] if (v and self._is_pt(v[0])) else v
            strokes = [[self._xy(p) for p in s] for s in strokes if s]
            if not strokes:
                return None
            op = a.opacity
            return {"k": "ink", "strokes": strokes, "col": stroke,
                    "w": float((a.border or {}).get("width", 1) or 1),
                    "op": 1.0 if (op is None or op < 0) else float(op)}
        if t == "Highlight":
            pts = [self._xy(p) for p in (a.vertices or [])]
            rects = []
            for i in range(0, len(pts) - 3, 4):
                xs, ys = [p[0] for p in pts[i:i + 4]], [p[1] for p in pts[i:i + 4]]
                rects.append([min(xs), min(ys), max(xs), max(ys)])
            return {"k": "hl", "rects": rects, "col": stroke} if rects else None
        if t == "Stamp":
            info = a.info or {}
            title = info.get("title")
            meta = {}
            if title == "StudyLockText":
                try:
                    meta = json.loads(info.get("subject") or "{}")
                except ValueError:
                    meta = {"text": info.get("content", "")}
            png = a.get_pixmap(matrix=self.fz.Matrix(4, 4), alpha=True).tobytes("png")
            return {"k": "stamp", "rect": self._rl(a.rect), "png": png,
                    "skind": "text" if title == "StudyLockText" else "image", "meta": meta}
        if t == "FreeText":
            return {"k": "ft", "rect": self._rl(a.rect), "text": (a.info or {}).get("content", ""),
                    "size": 12.0, "col": (0, 0, 0), "rot": 0}
        return None

    def _uid_of(self, e, page, xref):
        """uid of an annotation. Annotations from an earlier session get one (and are captured) the first
        time they are touched, so erasing them can be undone too."""
        xref = int(xref)
        uid = e["x2u"].get(xref)
        if uid is not None:
            return uid
        try:
            a = page.load_annot(xref)
            spec = self._capture(page, a) if a is not None else None
        except Exception:
            spec = None
        return self._reg(e, xref, spec) if spec else None

    def _create(self, page, s):
        """Build an annotation from a spec (un-rotated page coordinates)."""
        k = s["k"]
        if k == "hl":
            a = page.add_highlight_annot(quads=[self.fz.Rect(*r) for r in s["rects"]])
            if a is None:
                raise RuntimeError("could not create the highlight")
            a.set_colors(stroke=tuple(s["col"]))
            a.update()
            return a
        if k == "ink":
            a = page.add_ink_annot([[tuple(p) for p in st] for st in s["strokes"]])
            if a is None:
                raise RuntimeError("could not create the stroke")
            a.set_colors(stroke=tuple(s["col"]))
            a.set_border(width=float(s.get("w", 3)))
            op = float(s.get("op", 1))
            if op < 1:
                a.set_opacity(op)
            a.update()
            return a
        if k == "ft":
            kw = dict(fontsize=float(s["size"]), fontname="helv", text_color=tuple(s["col"]), align=0)
            if s.get("rot"):
                kw["rotate"] = s["rot"]
            try:
                a = page.add_freetext_annot(self.fz.Rect(*s["rect"]), str(s["text"]), **kw)
            except TypeError:
                kw.pop("rotate", None)
                a = page.add_freetext_annot(self.fz.Rect(*s["rect"]), str(s["text"]), **kw)
            if a is None:
                raise RuntimeError("the text did not fit in its box")
            return a
        if k == "stamp":
            a = self._add_image_annot(page, self.fz.Rect(*s["rect"]), s["png"])
            self._stamp_info(a, s.get("skind", "image"), s.get("meta") or {})
            return a
        raise RuntimeError("unknown annotation type")

    def _make(self, e, uid, n, spec=None):
        spec = spec or e["specs"].get(uid)
        if not spec:
            raise RuntimeError("this object cannot be restored")
        a = self._create(e["doc"][n], spec)
        e["u2x"][uid] = int(a.xref)
        e["x2u"][int(a.xref)] = uid
        e["specs"][uid] = spec

    def _remove(self, e, uid, n):
        xref = e["u2x"].get(uid)
        if xref is None:
            return
        page = e["doc"][n]
        try:
            a = page.load_annot(int(xref))
        except Exception:
            a = None
        if a is not None:
            page.delete_annot(a)
        e["x2u"].pop(int(xref), None)
        e["u2x"][uid] = None

    def _snapshot(self, d):
        try:
            data = d.tobytes(garbage=0)
        except Exception:
            return None
        return data if len(data) <= self.HIST_BYTES // 2 else None

    def _apply(self, e, op, undo):
        """Run one recorded step backwards (undo) or forwards (redo). Returns (info, step for the other stack)."""
        k = op[0]
        d = e["doc"]
        if k in ("add", "del"):
            _, uid, n = op
            if (k == "add") == undo:
                self._remove(e, uid, n)
            else:
                self._make(e, uid, n)
            return {"page": n, "layout": False}, op
        if k == "set":
            _, uid, n, before, after = op
            self._remove(e, uid, n)
            self._make(e, uid, n, before if undo else after)
            return {"page": n, "layout": False}, op
        if k == "pins":
            _, first, count, w, h = op
            if undo:
                for _ in range(count):
                    d.delete_page(first)
            else:
                self._insert_pages(d, first, w, h, count)
            return {"page": max(0, min(first, len(d) - 1)), "layout": True}, op
        if k == "pdel":
            _, n, snap = op
            if undo:
                if not snap:
                    raise RuntimeError("this page was too large to restore")
                d2 = self.fz.open(stream=snap, filetype="pdf")
                try:
                    d.close()
                except Exception:
                    pass
                e["doc"] = d2
                return {"page": n, "layout": True}, ("pdel", n, None)
            snap2 = self._snapshot(d)
            d.delete_page(n)
            return {"page": max(0, n - 1), "layout": True}, ("pdel", n, snap2)
        if k == "pres":
            _, n, ow, oh, nw, nh = op
            self._resize(d[n], ow if undo else nw, oh if undo else nh)
            return {"page": n, "layout": True}, op
        raise RuntimeError("unknown history step")

    def _step(self, path, undo):
        with self.lock:
            e = self._entry(path)
            src_stack, dst_stack = (e["hist"], e["redo"]) if undo else (e["redo"], e["hist"])
            if not src_stack:
                return {"err": None, "empty": True}
            op = src_stack.pop()
            try:
                info, rev = self._apply(e, op, undo)
            except Exception as ex:
                pdf_log(f"{'undo' if undo else 'redo'} failed ({op[0]}): {ex}")
                return {"error": f"Could not {'undo' if undo else 'redo'} that: {ex}"}
            if rev[0] == "pdel" and not undo and not rev[2]:
                e["hist"].clear()               # too large to snapshot: older steps could not be trusted any more
            else:
                dst_stack.append(rev)
            self._trim(e)
            self._dirty(path, e)
            pdf_log(f"{'undo' if undo else 'redo'} {op[0]} file={os.path.basename(path)}")
            info.update({"err": None, "empty": False})
            return info

    def undo(self, path):
        return self._step(path, True)

    def redo(self, path):
        return self._step(path, False)

    # ---- annotations
    def add(self, path, n, b):
        with self.lock:
            e = self._entry(path)
            page = e["doc"][n]
            kind = b.get("type")
            col = tuple(max(0.0, min(1.0, float(c))) for c in b.get("color", [1, 0.9, 0.2]))[:3]
            if kind == "highlight":
                spec = {"k": "hl", "rects": [self._rl(self._unrot_rect(page, r)) for r in b["rects"]], "col": col}
            elif kind == "ink":
                strokes = [[self._unrot_pt(page, float(x), float(y)) for x, y in s] for s in b["strokes"]]
                spec = {"k": "ink", "strokes": strokes, "col": col, "w": float(b.get("width", 3)),
                        "op": float(b.get("opacity", 1))}
            elif kind == "text":
                size = float(b.get("size", 14))
                rect = self._unrot_rect(page, b["rect"])
                if rect.width < 40:
                    rect.x1 = rect.x0 + 40
                if rect.height < size * 1.6:
                    rect.y1 = rect.y0 + size * 1.6
                spec = {"k": "ft", "rect": self._rl(rect), "text": str(b["text"]), "size": size, "col": col,
                        "rot": page.rotation}
            else:
                raise RuntimeError("unknown annotation type")
            a = self._create(page, spec)
            xref = a.xref
            self._record(e, ("add", self._reg(e, xref, spec), n))
            self._dirty(path, e)
            pdf_log(f"edit {kind} xref={xref} page={n + 1} rotation={page.rotation} file={os.path.basename(path)}")
            return {"xref": xref, "err": None}

    def delete(self, path, n, xref):
        with self.lock:
            e = self._entry(path)
            page = e["doc"][n]
            a = page.load_annot(int(xref))
            if a is not None:
                xref = int(xref)
                uid = self._uid_of(e, page, xref)          # described BEFORE it disappears (so Undo can bring it back)
                page.delete_annot(a)
                if uid is not None:
                    e["x2u"].pop(xref, None)
                    e["u2x"][uid] = None
                    self._record(e, ("del", uid, n))
                self._dirty(path, e)
                pdf_log(f"erase xref={xref} page={n + 1} file={os.path.basename(path)}")
            return {"err": None}

    # ---- pages
    @staticmethod
    def _size(v, lo=36.0, hi=14400.0):
        v = float(v)
        if not (v == v) or v < lo or v > hi:
            raise ValueError(f"page sizes must be between {int(lo)} and {int(hi)} points")
        return v

    def _insert_pages(self, d, at, w, h, count):
        first = at if 0 <= at < len(d) else len(d)
        for i in range(count):
            d.new_page(pno=first + i if first + i < len(d) else -1, width=w, height=h)
        return first

    def page_insert(self, path, at, width, height, count=1):
        with self.lock:
            e = self._entry(path)
            d = e["doc"]
            w, h = self._size(width), self._size(height)
            count = max(1, min(50, int(count)))
            first = self._insert_pages(d, int(at), w, h, count)
            self._record(e, ("pins", first, count, w, h))
            self._dirty(path, e)
            pdf_log(f"insert {count} blank page(s) {w:.0f}x{h:.0f} at {first + 1} file={os.path.basename(path)}")
            return {"index": first, "err": None}

    def page_delete(self, path, n):
        with self.lock:
            e = self._entry(path)
            d = e["doc"]
            if len(d) <= 1:
                raise ValueError("a PDF needs at least one page")
            n = int(n)
            snap = self._snapshot(d)                  # the page (and its notes) can be brought back with Undo
            d.delete_page(n)
            if snap:
                self._record(e, ("pdel", n, snap))
            else:                                     # too large to snapshot: Undo stops before this point
                e["hist"].clear()
                e["redo"].clear()
            self._dirty(path, e)
            pdf_log(f"delete page {n + 1} file={os.path.basename(path)}")
            return {"err": None}

    def _resize(self, page, w, h):
        """Change the size of one page. The top-left corner stays where it is."""
        mb = page.mediabox                          # raw PDF box (origin bottom-left)
        rot = page.rotation
        rw, rh = (h, w) if rot in (90, 270) else (w, h)
        cb = page.cropbox
        if abs(cb.width - mb.width) > 1 or abs(cb.height - mb.height) > 1:
            raise ValueError("this page has a crop area, so it cannot be resized here")
        page.set_mediabox(self.fz.Rect(mb.x0, mb.y1 - rh, mb.x0 + rw, mb.y1))
        if abs(page.rect.width - w) > 1 or abs(page.rect.height - h) > 1:
            page.set_mediabox(mb)
            raise RuntimeError("this page could not be resized")

    def page_resize(self, path, n, width, height):
        with self.lock:
            e = self._entry(path)
            n = int(n)
            page = e["doc"][n]
            w, h = self._size(width), self._size(height)
            ow, oh = float(page.rect.width), float(page.rect.height)
            self._resize(page, w, h)
            self._record(e, ("pres", n, ow, oh, w, h))
            self._dirty(path, e)
            pdf_log(f"resize page {n + 1} to {w:.0f}x{h:.0f} file={os.path.basename(path)}")
            return {"err": None}

    # ---- images and formatted text (both are Stamp annotations that can be moved / resized / edited)
    def _add_image_annot(self, page, rect, data):
        errs = []
        try:                                       # 1) image file (best documented way)
            fd, tmp = tempfile.mkstemp(suffix=".jpg" if data[:2] == b"\xff\xd8" else ".png")
            try:
                with os.fdopen(fd, "wb") as f:
                    f.write(data)
                a = page.add_stamp_annot(rect, stamp=tmp)
            finally:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
            if a is not None:
                return a
        except Exception as ex:
            errs.append(str(ex))
        try:                                       # 2) pixmap
            a = page.add_stamp_annot(rect, stamp=self.fz.Pixmap(data))
            if a is not None:
                return a
        except Exception as ex:
            errs.append(str(ex))
        try:                                       # 3) raw bytes
            a = page.add_stamp_annot(rect, stamp=data)
            if a is not None:
                return a
        except Exception as ex:
            errs.append(str(ex))
        raise RuntimeError("could not create the image object: " + "; ".join(errs))

    @staticmethod
    def _stamp_info(a, kind, meta):
        info = {"title": "StudyLockText" if kind == "text" else "StudyLockImage"}
        if kind == "text":
            info["content"] = str(meta.get("text", ""))[:2000]
            info["subject"] = json.dumps(meta)[:6000]
        try:
            a.set_info(**info)
        except TypeError:
            a.set_info(info)

    @staticmethod
    def _png(b):
        raw = str(b.get("png", ""))
        return base64.b64decode(raw.split(",", 1)[-1])

    def obj_add(self, path, n, b):
        with self.lock:
            e = self._entry(path)
            n = int(n)
            page = e["doc"][n]
            kind = "text" if b.get("kind") == "text" else "image"
            rect = self._unrot_rect(page, b["rect"])
            spec = {"k": "stamp", "rect": self._rl(rect), "png": self._png(b), "skind": kind,
                    "meta": b.get("meta") or {}}
            a = self._create(page, spec)
            xref = a.xref
            self._record(e, ("add", self._reg(e, xref, spec), n))
            self._dirty(path, e)
            pdf_log(f"add {kind} object xref={xref} page={n + 1} file={os.path.basename(path)}")
            return {"xref": xref, "err": None}

    def obj_set(self, path, n, b):
        """Move / resize an object (no 'png'), or replace it with a new picture of itself (with 'png')."""
        with self.lock:
            e = self._entry(path)
            n = int(n)
            page = e["doc"][n]
            old_xref = int(b["xref"])
            a = page.load_annot(old_xref)
            if a is None:
                raise RuntimeError("that object no longer exists")
            uid = self._uid_of(e, page, old_xref)          # state BEFORE the change, for Undo
            before = None
            if uid is not None and e["specs"].get(uid):
                before = dict(e["specs"][uid])
                before["rect"] = list(before["rect"]) if "rect" in before else None
            rect = self._unrot_rect(page, b["rect"])
            try:
                title = (a.info or {}).get("title")
            except Exception:
                title = None
            kind = "text" if title == "StudyLockText" else "image"
            if b.get("png"):
                page.delete_annot(a)
                new = self._add_image_annot(page, rect, self._png(b))
                self._stamp_info(new, kind, b.get("meta") or {})
                xref = new.xref
            else:
                a.set_rect(rect)
                xref = a.xref
                if not page.rotation and (abs(a.rect.width - rect.width) > 0.6 or abs(a.rect.height - rect.height) > 0.6):
                    info = a.info                       # fallback: draw the object again at the new place
                    data = a.get_pixmap(matrix=self.fz.Matrix(4, 4), alpha=True).tobytes("png")
                    page.delete_annot(a)
                    new = self._add_image_annot(page, rect, data)
                    try:
                        new.set_info(title=info.get("title"), content=info.get("content"), subject=info.get("subject"))
                    except Exception:
                        pass
                    xref = new.xref
            if uid is not None and before is not None and before.get("k") == "stamp":
                after = dict(before)
                after["rect"] = self._rl(rect)
                if b.get("png"):
                    after["png"], after["meta"], after["skind"] = self._png(b), b.get("meta") or {}, kind
                e["x2u"].pop(old_xref, None)
                e["x2u"][int(xref)] = uid
                e["u2x"][uid] = int(xref)
                e["specs"][uid] = after
                self._record(e, ("set", uid, n, before, after))
            self._dirty(path, e)
            return {"xref": xref, "err": None}

    def obj_dup(self, path, n, b):
        """Ctrl+D: a copy of a text box / image, a little to the right and below."""
        with self.lock:
            e = self._entry(path)
            n = int(n)
            page = e["doc"][n]
            uid = self._uid_of(e, page, int(b["xref"]))
            spec = e["specs"].get(uid) if uid is not None else None
            if not spec or spec.get("k") != "stamp":
                raise RuntimeError("this object cannot be copied")
            spec = dict(spec)
            r = spec["rect"]
            spec["rect"] = [r[0] + 14.0, r[1] + 14.0, r[2] + 14.0, r[3] + 14.0]
            a = self._create(page, spec)
            uid2 = self._reg(e, a.xref, spec)
            self._record(e, ("add", uid2, n))
            self._dirty(path, e)
            return {"xref": a.xref, "kind": spec.get("skind", "image"), "vrect": self._annot_visible(page, a.rect),
                    "meta": spec.get("meta") or None, "err": None}

    def _write(self, path, data):
        """Write bytes into the original file. Returns None or an error string."""
        tmp = path + ".studylock.tmp"
        last = ""
        try:
            with open(tmp, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            if os.path.getsize(tmp) != len(data):
                raise OSError("short write")
            for _ in range(8):
                try:
                    os.replace(tmp, path)
                    return None
                except OSError as ex:
                    last = str(ex)
                    time.sleep(0.4)
        except OSError as ex:
            last = str(ex)
        finally:
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except OSError:
                pass
        try:                                   # last resort: overwrite the file in place
            with open(path, "r+b") as f:
                f.seek(0)
                f.write(data)
                f.truncate()
                f.flush()
                os.fsync(f.fileno())
            return None
        except OSError as ex:
            return f"{last or ex} ({ex})"

    def _flush(self, path):
        e = self.docs.get(path)
        if not e or not e["dirty"]:
            return None
        self.saving = True
        try:
            d = e["doc"]
            data = d.tobytes(garbage=0, deflate=True)
            chk = self.fz.open(stream=data, filetype="pdf")
            same = len(chk) == len(d)
            chk.close()
            if not same:
                raise RuntimeError("safety check failed (page count differs), file left untouched")
            err = self._write(path, data)
            if err:
                raise RuntimeError(err)
            e["dirty"], e["err"] = False, None
            pdf_log(f"saved {path} ({len(data)} bytes)")
            return None
        except Exception as ex:
            e["err"] = str(ex)
            e["t"] = time.monotonic()
            pdf_log(f"SAVE FAILED {path}: {ex}")
            return str(ex)
        finally:
            self.saving = False

    def _saver(self):
        while True:
            time.sleep(0.25)
            try:
                with self.lock:
                    now = time.monotonic()
                    for p, e in list(self.docs.items()):
                        if e["dirty"] and now - e["t"] >= (3.0 if e["err"] else self.SAVE_DELAY):
                            self._flush(p)
            except Exception as ex:
                pdf_log(f"saver error: {ex}")

    def save(self, path):
        with self.lock:
            return {"err": self._flush(path)}

    def status(self):
        """Lock-free snapshot for the page: are there unsaved edits / a save error?"""
        es = list(self.docs.values())
        return {"dirty": any(e["dirty"] for e in es),
                "err": next((e["err"] for e in es if e["err"]), None)}

    def close_all(self):
        """Save everything (with retries), close the PDFs. Returns warnings for the user."""
        notes = []
        with self.lock:
            for path, e in list(self.docs.items()):
                if e["dirty"]:
                    err = None
                    for _ in range(4):
                        err = self._flush(path)
                        if not err:
                            break
                        time.sleep(0.8)
                    if err:
                        rescue = None
                        try:
                            os.makedirs(BACKUP_DIR, exist_ok=True)
                            rescue = os.path.join(BACKUP_DIR, f"{os.path.basename(path)}.UNSAVED."
                                                              f"{time.strftime('%Y%m%d-%H%M%S')}.pdf")
                            with open(rescue, "wb") as f:
                                f.write(e["doc"].tobytes(garbage=0, deflate=True))
                        except Exception:
                            rescue = None
                        notes.append(f"Could not save your edits into {os.path.basename(path)}: {err}"
                                     + (f"\nA copy with your edits was saved here:\n{rescue}" if rescue else ""))
                try:
                    e["doc"].close()
                except Exception:
                    pass
            self.docs.clear()
            self.cache.clear()
        return notes


# ----------------------------------------------------------------- Doubt Solving (Tapasya): study-only browsing
# Everything the student sees comes through THIS program: queries are checked here, searches are made by the
# program (not by a browser), result pages are fetched by the program, cleaned (no scripts, no forms, no embeds),
# and shown in a sandboxed frame. Only allow-listed sites are fetched, every redirect is re-checked, and videos can
# only be played if they came out of an approved search. The classifier is a heuristic: when it cannot decide,
# it says no.
DS_MSG = "This content is outside Study Mode. Please enter an academic question or study-related topic."
DS_HINT = "Add the subject or class so it is clear this is a study question, e.g. 'Class 11 Physics: ...' or 'Explain ... in chemistry'."

DS_DEFAULT_DOMAINS = [
    "ncert.nic.in", "ncert.gov.in", "ncertbooks.guru", "cbseacademic.nic.in", "epathshala.nic.in", "diksha.gov.in",
    "nptel.ac.in", "swayam.gov.in", "wikipedia.org", "britannica.com", "khanacademy.org", "byjus.com",
    "vedantu.com", "pw.live", "physicswallah.live", "toppr.com", "doubtnut.com", "cuemath.com", "embibe.com",
    "openstax.org", "libretexts.org", "ck12.org", "hyperphysics.phy-astr.gsu.edu", "physicsclassroom.com",
    "chemguide.co.uk", "mathsisfun.com", "mathworld.wolfram.com", "geeksforgeeks.org", "brilliant.org",
    "pubchem.ncbi.nlm.nih.gov", "nasa.gov", "nist.gov", "ocw.mit.edu",
    "allen.in", "shaalaa.com", "askiitians.com", "selfstudys.com", "learncbse.in", "tiwariacademy.com", "topperlearning.com",
    "aakash.ac.in", "teachoo.com",
]
# sites that talk about everything: their pages must pass the content check too
DS_GENERAL = ("wikipedia.org", "britannica.com", "wikimedia.org")
DS_DEFAULT_CHANNELS = [
    "physics wallah", "physicswallah", "alakh pandey", "khan academy", "vedantu", "unacademy", "byju", "3blue1brown",
    "crashcourse", "nptel", "organic chemistry tutor", "professor dave explains", "toppr", "magnet brains",
    "namaste physics", "allen career", "aakash", "doubtnut", "mathologer", "numberphile", "ncert", "cbse",
    "vedantu 9&10", "vedantu neet", "vedantu jee", "learnohub", "manocha", "neso academy", "mit opencourseware",
]
DS_IMAGE_HOSTS = ("wikimedia.org", "wikipedia.org", "i.ytimg.com")

_DS_SUBJECT = """
physics chemistry mathematics mathematical maths math biology biological chemical scientific science algebra geometry trigonometry calculus statistics probability
newton newtons force forces velocity acceleration momentum inertia friction gravity gravitation gravitational
projectile kinematics dynamics torque rotation rotational angular centripetal oscillation oscillations
simple harmonic motion wave waves sound light optics lens lenses mirror refraction reflection diffraction
interference polarisation polarization thermodynamics entropy enthalpy heat temperature calorimetry
electric electricity magnetic magnetism electromagnetic induction capacitor capacitance inductor resistance resistor
ohm ohms current voltage circuit circuits transformer semiconductor diode transistor nuclear radioactivity radioactive
atom atoms atomic molecule molecules photon quantum relativity photoelectric
mole molar molarity molality stoichiometry periodic element elements isotope isotopes valency ionic covalent
hybridisation hybridization orbital orbitals electron electrons proton neutron equilibrium acid acids base bases
ph buffer salt salts oxidation reduction redox electrolysis electrochemistry kinetics catalyst catalysis
organic inorganic alkane alkene alkyne benzene aromatic isomer isomerism polymer polymers hydrocarbon
alcohol aldehyde ketone carboxylic amine coordination compounds thermochemistry solution solutions colligative
equation equations quadratic polynomial polynomials integral integrals integration derivative derivatives
differentiation limit limits continuity matrix matrices determinant determinants vector vectors scalar
logarithm logarithms exponent exponents permutation permutations combination combinations sequence series
progression binomial theorem theorems triangle triangles circle circles parabola ellipse hyperbola conic
sine cosine tangent sin cos tan identities inequality inequalities set sets relation function functions
mean median mode variance deviation regression
cell cells mitosis meiosis dna rna gene genes genetics chromosome chromosomes photosynthesis respiration
enzyme enzymes protein proteins ecosystem ecology evolution heredity inheritance mendel reproduction
digestion circulation excretion nervous hormone hormones plant plants animal kingdom taxonomy bacteria virus
immunity tissue tissues organ organs anatomy physiology biodiversity biotechnology pollination fertilisation
fertilization neuron synapse
""".split()
_DS_PHRASES = [
    "electromagnetic induction", "newton's laws", "laws of motion", "work energy", "simple harmonic",
    "black hole", "black holes", "chemical bonding", "periodic table", "atomic structure", "chemical reaction",
    "chemical reactions", "human body", "food chain", "natural selection", "cell division", "ohm's law",
    "coulomb's law", "gauss law", "kirchhoff", "de broglie", "bohr model", "le chatelier", "game theory",
    "ideal gas", "kinetic theory", "carnot", "heat engine", "free fall", "escape velocity", "surface tension",
    "viscosity", "bernoulli", "pascal's law", "archimedes", "snell's law", "total internal reflection",
    "p block", "d block", "s block", "haloalkanes", "carbon compounds", "linear equations", "arithmetic progression",
    "coordinate geometry", "pair of linear equations", "real numbers", "number system", "mensuration",
    "supply and demand", "gdp", "fundamental rights", "french revolution", "mughal empire", "indian constitution",
    "freedom struggle", "world war", "industrial revolution", "plate tectonics", "water cycle", "climate change",
    "parts of speech", "tenses", "data structure", "data structures", "time complexity", "binary search",
]
_DS_CURRICULUM = "ncert cbse icse isc jee neet cuet syllabus exemplar textbook pyq mcq".split()
_DS_CURR_PHRASES = ["board exam", "board exams", "nda exam"]
_DS_CURR_WEAK = """chapter chapters exercise exercises numerical numericals derivation derive prove proof lemma formula
formulas formulae definition definitions concept concepts lecture lectures tutorial revision notes""".split()
_DS_INTENT = """
explain explanation solve solution solved derive prove calculate find evaluate simplify define meaning difference
differences why how what example examples diagram numerical doubt understand concept
""".split()
_DS_GENERIC_SUBJECT = "history geography civics economics grammar english hindi sanskrit literature computer programming".split()
_DS_DISTRACT = """
movie movies cinema netflix hotstar webseries bollywood hollywood tollywood actor actress
celebrity celebrities gossip trailer trailers song songs lyrics album concert singer rapper dj remix reels reel
instagram facebook whatsapp snapchat tiktok twitter telegram discord reddit meme memes viral trending vlog vlogs
prank pranks roast asmr unboxing haul funny comedy joke jokes cartoon cartoons anime manga webtoon
gaming gamer gameplay walkthrough speedrun streamer minecraft roblox fortnite pubg bgmi freefire gta valorant
fifa shopping shop buy buying discount coupon coupons flipkart myntra meesho ajio olx ipl wwe horoscope astrology
dating girlfriend boyfriend
""".split()
_DS_DISTRACT_PHRASES = ["web series", "free fire", "among us", "call of duty", "counter strike", "social media", "youtube shorts",
                        "match highlights", "cricket score", "live score", "movie recommendations", "best movies",
                        "order online", "online shopping", "music video", "reaction video", "film review", "price list", "cell phone", "train simulator", "truck simulator", "car simulator", "farming simulator", "tycoon", "walkthrough", "let's play", "gameplay",
                        "mobile phone", "smart phone", "phone case"]
_DS_HARD = ["porn", "xxx", "nude", "nudes", "onlyfans", "hentai", "casino", "betting", "satta", "dream11",
            "lottery", "escort", "sex video", "adult video"]


def _ds_rx(words, phrases=()):
    items = sorted(set(list(words) + list(phrases)), key=len, reverse=True)
    return re.compile(r"(?<![a-z0-9])(?:" + "|".join(re.escape(w) for w in items) + r")(?:s|es)?(?![a-z0-9])")


_RX_SUBJECT = _ds_rx(_DS_SUBJECT, _DS_PHRASES)
_RX_CURR = _ds_rx(_DS_CURRICULUM, _DS_CURR_PHRASES)
_RX_CURR_WEAK = _ds_rx(_DS_CURR_WEAK)
_RX_CLASSNUM = re.compile(r"(?<![a-z0-9])(?:class|grade|std|standard)\s*(?:[6-9]|1[0-2]|ix|x|xi|xii)(?:th)?(?![a-z0-9])")
_RX_INTENT = _ds_rx(_DS_INTENT)
_RX_GENERIC = _ds_rx(_DS_GENERIC_SUBJECT)
_RX_DISTRACT = _ds_rx(_DS_DISTRACT, _DS_DISTRACT_PHRASES)
_RX_HARD = _ds_rx(_DS_HARD)
_RX_MATH = re.compile(r"(\d\s*[a-z]\s*[\^²]|[a-z]\s*[\^²]\s*\d|\d+\s*[a-z]\s*[+\-*/=]\s*\d|[a-z]\s*=\s*[\d.]+|[=∫∑√π∆Δ]|\bx\s*\^\s*\d|\bdy\s*/\s*dx|\bd/dx\b|\bsin\s*\(|\bcos\s*\(|\btan\s*\(|\blog\s*\(|\d\s*[+\-*/^]\s*\d)")
_RX_DEVANAGARI = re.compile("[ऀ-ॿ]")
_DS_HINDI = ("भौतिक", "रसायन", "गणित", "जीव", "विज्ञान", "समीकरण", "सूत्र", "अध्याय", "कक्षा", "प्रश्न", "व्याख्या")


class StudyGuard:
    """Decides what is study material. A heuristic with a safe fallback: unclear = not allowed."""

    def __init__(self, domains=None, channels=None):
        self.domains = [d.strip().lower().lstrip(".") for d in (domains or DS_DEFAULT_DOMAINS) if d and d.strip()]
        self.channels = [c.strip().lower() for c in (channels or DS_DEFAULT_CHANNELS) if c and c.strip()]

    # ---- scoring
    @staticmethod
    def norm(text):
        t = (text or "").lower().replace("’", "'")
        t = re.sub(r"https?://\S+|www\.\S+", " ", t)
        return re.sub(r"\s+", " ", t).strip()

    def score(self, text):
        """-> (academic, distraction, hard).  Academic = subject terms (2 each) + syllabus words (2) + a maths
        expression (2) + school-subject names (1.5); intent words ('explain', 'solve'...) only add 0.5 and only
        when something academic is already there."""
        t = self.norm(text)
        hard = bool(_RX_HARD.search(t))
        subj = {m.group(0) for m in _RX_SUBJECT.finditer(t)}
        a = 2.0 * min(len(subj), 4)
        if _RX_CLASSNUM.search(t) or _RX_CURR.search(t):
            a += 2.0
        a += min(len({m.group(0) for m in _RX_CURR_WEAK.finditer(t)}), 2)
        if _RX_MATH.search(text or ""):
            a += 2.0
        if any(h in (text or "") for h in _DS_HINDI):
            a += 2.0
        gen = {m.group(0) for m in _RX_GENERIC.finditer(t)}
        if gen:
            a += 1.5
        if a >= 1.5:
            a += 0.5 * min(len({m.group(0) for m in _RX_INTENT.finditer(t)}), 2)
        d = len({m.group(0) for m in _RX_DISTRACT.finditer(t)})
        return a, d, hard

    _QSTART = re.compile(r"^(?:what|why|how|when|where|which|who|whom|whose|explain|define|find|calculate|solve|prove|derive|"
                         r"state|differentiate|integrate|evaluate|simplify|compare|describe|discuss|name|is|are|was|were|"
                         r"does|do|did|can|could|will|would|should|if|a|an|the)\b")
    _QUNIT = re.compile(r"\b\d+(?:\.\d+)?\s*(?:m/s2?|m/s\^2|kg|g|cm|mm|km|m|s|sec|min|hr|n|j|w|v|a|hz|k|mol|ml|l|%|degree|degrees|rad)\b", re.I)

    _QDENY = re.compile(r"\b(?:bomb|explosive|hack\w*|crack\w*|wifi|wi-fi|password|weapon\w*|gun|guns|drug|drugs|weed|cheat\w*|"
                        r"price|prices|buy|sell|cost|cheap|discount|offer|deal|iphone|android|phone|laptop|youtuber|youtube|"
                        r"instagram|facebook|whatsapp|tiktok|snapchat|celebrity|actor|actress|singer|song|songs|lyrics|"
                        r"movie|movies|film|series|anime|game|games|gaming|gamer|date|dating|girlfriend|boyfriend|crush|"
                        r"kill|murder|suicide|porn\w*|sex\w*|nude|bet|betting|casino|lottery|stock|stocks|crypto|bitcoin|"
                        r"recipe|restaurant|hotel|flight|ticket|tickets|news|weather|horoscope|joke|jokes|meme|memes)\b", re.I)

    def question_ok(self, text):
        """A plain question or problem with NO distraction word and nothing harmful. It does not need a syllabus word:
        what comes back is still filtered (results only from allowed sites and only study-like pages, videos only
        with a study title), so this cannot open anything that is not study material."""
        a, d, hard = self.score(text)
        if hard or d or self._QDENY.search(text or ""):
            return False
        t = self.norm(text)
        words = [w for w in re.findall(r"[a-z]+", t) if len(w) > 1]
        if len(words) < 3:
            return False
        return True                           # anything else without a distraction/harm word: the RESULTS decide

    def verdict(self, text, need=2.0):
        a, d, hard = self.score(text)
        if hard:
            return False
        return a >= need and d * 3 <= a

    # ---- queries
    def _clean(self, q):
        """Drops search operators; refuses addresses. -> cleaned text or ''"""
        q = (q or "").strip()
        if not q or len(q) > 220:
            return ""
        q = re.sub(r"\b(?:site|inurl|intitle|filetype|related|cache|link):\S*", " ", q, flags=re.I)
        q = re.sub(r"\s+", " ", q).strip()
        low = q.lower()
        if not q or "://" in low or "www." in low or re.search(
                r"\b[a-z0-9-]+\.(?:com|net|org|in|io|tv|me|co|xyz|app|edu|gov)\b", low):
            return ""                        # no addresses: this is a search box, not an address bar
        return q

    def analyze(self, q):
        """Spelling-aware check. The corrected query goes through the same study filter as any other query, so
        spelling help can never let a non-study query through."""
        c = self._clean(q)
        if not c:
            return {"ok": False, "query": "", "original": "", "changed": False, "display": ""}
        fixed, changed = ds_speller().fix(c)
        ok = self.verdict(fixed) or self.question_ok(fixed)
        return {"ok": ok, "query": fixed, "original": c, "changed": changed, "display": DsSpell.pretty(fixed)}

    def check_query(self, q):
        """-> (allowed, query to search)"""
        info = self.analyze(q)
        return info["ok"], info["query"]

    def page_ok(self, host, title, text):
        """Every opened page is checked, also on allowed sites (an allowed domain is not trusted blindly)."""
        t = f"{title} {text[:1200]}"
        a, d, hard = self.score(t)
        if hard:
            return False
        if self.is_general(host):
            return self.verdict(t)
        return (d == 0 or d * 3 <= a) and a >= 1

    # ---- addresses and results
    def domain_ok(self, host):
        host = (host or "").lower().rstrip(".")
        return any(host == d or host.endswith("." + d) for d in self.domains)

    def is_general(self, host):
        host = (host or "").lower()
        return any(host == d or host.endswith("." + d) for d in DS_GENERAL)

    def image_host_ok(self, host):
        host = (host or "").lower()
        return self.domain_ok(host) or any(host == d or host.endswith("." + d) for d in DS_IMAGE_HOSTS)

    def url_ok(self, url):
        try:
            p = urllib.parse.urlparse(url)
        except Exception:
            return False
        if p.scheme not in ("https", "http") or not p.hostname or p.username or p.password:
            return False
        if p.port not in (None, 80, 443):
            return False
        if re.fullmatch(r"[\d.]+|\[.*\]", p.hostname):
            return False                     # raw addresses (also blocks local / private addresses)
        return self.domain_ok(p.hostname)

    def result_ok(self, url, title, snippet=""):
        if not self.url_ok(url):
            return False
        host = urllib.parse.urlparse(url).hostname
        text = f"{title} {snippet}"
        if self.is_general(host):
            return self.verdict(text)
        a, d, hard = self.score(text)
        return (not hard) and (d == 0 or d * 3 <= a)

    def channel_trusted(self, name):
        n = (name or "").lower()
        return any(c in n for c in self.channels)

    def video_ok(self, title, channel, desc="", seconds=None):
        if seconds is not None and seconds < 90:
            return False                     # Shorts and clips
        if re.search(r"#shorts?\b", f"{title} {desc}", re.I):
            return False
        a, d, hard = self.score(f"{title} {channel} {desc}")
        if hard:
            return False
        ta, td, th = self.score(title)
        if self.channel_trusted(channel):
            return d == 0 and a >= 1.5
        return ta >= 2 and d * 3 <= a


# ---- spelling help, suggestions and study topics (all offline, no service, no key) -------------------------------
_DS_CHAPTERS = """
Class 11 Physics|Units and Measurements; Motion in a Straight Line; Motion in a Plane; Laws of Motion; Work, Energy and Power; System of Particles and Rotational Motion; Gravitation; Mechanical Properties of Solids; Mechanical Properties of Fluids; Thermal Properties of Matter; Thermodynamics; Kinetic Theory; Oscillations; Waves
Class 12 Physics|Electric Charges and Fields; Electrostatic Potential and Capacitance; Current Electricity; Moving Charges and Magnetism; Magnetism and Matter; Electromagnetic Induction; Alternating Current; Electromagnetic Waves; Ray Optics and Optical Instruments; Wave Optics; Dual Nature of Radiation and Matter; Atoms; Nuclei; Semiconductor Electronics
Class 11 Chemistry|Some Basic Concepts of Chemistry; Structure of Atom; Classification of Elements and Periodicity in Properties; Chemical Bonding and Molecular Structure; Thermodynamics; Equilibrium; Redox Reactions; Organic Chemistry Some Basic Principles and Techniques; Hydrocarbons
Class 12 Chemistry|Solutions; Electrochemistry; Chemical Kinetics; The d- and f-Block Elements; Coordination Compounds; Haloalkanes and Haloarenes; Alcohols, Phenols and Ethers; Aldehydes, Ketones and Carboxylic Acids; Amines; Biomolecules
Class 11 Biology|The Living World; Biological Classification; Plant Kingdom; Animal Kingdom; Morphology of Flowering Plants; Anatomy of Flowering Plants; Structural Organisation in Animals; Cell The Unit of Life; Biomolecules; Cell Cycle and Cell Division; Photosynthesis in Higher Plants; Respiration in Plants; Plant Growth and Development; Breathing and Exchange of Gases; Body Fluids and Circulation; Excretory Products and their Elimination; Locomotion and Movement; Neural Control and Coordination; Chemical Coordination and Integration
Class 12 Biology|Sexual Reproduction in Flowering Plants; Human Reproduction; Reproductive Health; Principles of Inheritance and Variation; Molecular Basis of Inheritance; Evolution; Human Health and Disease; Microbes in Human Welfare; Biotechnology Principles and Processes; Biotechnology and its Applications; Organisms and Populations; Ecosystem; Biodiversity and Conservation
Class 11 Maths|Sets; Relations and Functions; Trigonometric Functions; Complex Numbers and Quadratic Equations; Linear Inequalities; Permutations and Combinations; Binomial Theorem; Sequences and Series; Straight Lines; Conic Sections; Introduction to Three Dimensional Geometry; Limits and Derivatives; Statistics; Probability
Class 12 Maths|Relations and Functions; Inverse Trigonometric Functions; Matrices; Determinants; Continuity and Differentiability; Application of Derivatives; Integrals; Application of Integrals; Differential Equations; Vector Algebra; Three Dimensional Geometry; Linear Programming; Probability
Class 10 Science|Chemical Reactions and Equations; Acids, Bases and Salts; Metals and Non-metals; Carbon and its Compounds; Life Processes; Control and Coordination; How do Organisms Reproduce; Heredity; Light Reflection and Refraction; The Human Eye and the Colourful World; Electricity; Magnetic Effects of Electric Current; Our Environment
Class 9 Science|Matter in Our Surroundings; Is Matter Around Us Pure; Atoms and Molecules; Structure of the Atom; The Fundamental Unit of Life; Tissues; Motion; Force and Laws of Motion; Gravitation; Work and Energy; Sound; Improvement in Food Resources
Class 10 Maths|Real Numbers; Polynomials; Pair of Linear Equations in Two Variables; Quadratic Equations; Arithmetic Progressions; Triangles; Coordinate Geometry; Introduction to Trigonometry; Some Applications of Trigonometry; Circles; Areas Related to Circles; Surface Areas and Volumes; Statistics; Probability
Class 9 Maths|Number Systems; Polynomials; Coordinate Geometry; Linear Equations in Two Variables; Introduction to Euclid's Geometry; Lines and Angles; Triangles; Quadrilaterals; Circles; Heron's Formula; Surface Areas and Volumes; Statistics
"""
_DS_CONCEPTS = """
Physics|Newton's laws of motion; Ohm's law; Kirchhoff's laws; Lenz's law; Faraday's laws of electromagnetic induction; Coulomb's law; Gauss's law; Bernoulli's principle; Projectile motion; Conservation of momentum; Conservation of energy; Simple harmonic motion; Doppler effect; Photoelectric effect; Total internal reflection; Young's double slit experiment; Bohr model of hydrogen atom; Carnot engine; Second law of thermodynamics; First law of thermodynamics; Escape velocity; Kepler's laws; Moment of inertia; Torque; Centripetal force; Friction; Archimedes' principle; Pascal's law; Hooke's law; Biot-Savart law; Ampere's circuital law; Wheatstone bridge; Potentiometer; Transformer; Radioactivity; Nuclear fission and fusion; p-n junction diode; Logic gates; Electric field; Electric potential; Capacitors; Magnetic field; Refraction of light; Lens formula; Mirror formula; Interference of light; Diffraction; Specific heat capacity; Kinetic theory of gases; Work energy theorem; Elastic and inelastic collisions; Equations of motion; Free fall; Circular motion; Universal law of gravitation; Terminal velocity; Surface tension; Viscosity; Heat transfer; Black body radiation; de Broglie wavelength; Half life
Chemistry|Le Chatelier's principle; Hybridisation; VSEPR theory; Periodic trends; Mole concept; Molarity and molality; Raoult's law; Nernst equation; Rate of reaction; Order of reaction; Arrhenius equation; Hess's law; Gibbs free energy; Enthalpy; Entropy; Aldol condensation; Cannizzaro reaction; Markovnikov's rule; SN1 and SN2 reactions; Electrophilic substitution; Isomerism; Resonance; Inductive effect; Hyperconjugation; Crystal field theory; Valence bond theory; Molecular orbital theory; Buffer solution; pH scale; Electrolysis; Galvanic cell; Ideal gas equation; Chemical bonding; Ionic and covalent bonds; Quantum numbers; Aufbau principle; Electronic configuration; Oxidation number; Balancing redox reactions; Alkanes alkenes and alkynes; Benzene; Polymers; Amino acids and proteins; Carbohydrates; Solubility product; Colligative properties; Acids and bases; Titration; Electronegativity; Ionisation enthalpy; Coordination compounds; Stereoisomerism; Preparation of alcohols
Biology|Mitosis; Meiosis; Photosynthesis; Cellular respiration; Glycolysis; Krebs cycle; DNA replication; Transcription; Translation; Mendel's laws of inheritance; Natural selection; Human heart; Nephron; Menstrual cycle; Digestive system; Nervous system; Hormones; Photoperiodism; Transpiration; Nitrogen cycle; Food chain and food web; Biodiversity; Genetic engineering; PCR; Immunity; Antibodies; Cell organelles; Prokaryotic and eukaryotic cells; Cell membrane; Osmosis and diffusion; Enzymes; Pollination; Fertilisation; Sex determination; Blood groups; Excretion; Respiratory system; Plant tissues; Animal tissues; Endocrine glands; Reflex action; Evolution; Ecosystem; Population ecology; Biotechnology; Vaccines
Maths|Quadratic equation; Quadratic formula; Pythagoras theorem; Trigonometric identities; Differentiation; Integration; Limits; Continuity; Chain rule; Product rule; Definite integral; Matrices; Determinants; Probability; Bayes' theorem; Binomial theorem; Arithmetic progression; Geometric progression; Permutations and combinations; Vectors; Complex numbers; Straight lines; Circle; Parabola; Ellipse; Hyperbola; Logarithms; Sets; Relations and functions; Mean median and mode; Standard deviation; Linear programming; Differential equations; Mathematical induction; Polynomials; Coordinate geometry; Mensuration; Inverse trigonometric functions; Maxima and minima; Area under a curve; Three dimensional geometry; Conic sections
Other|Indian Constitution; Fundamental rights; French Revolution; Mughal Empire; Industrial Revolution; World War II; Water cycle; Plate tectonics; Climate change; Supply and demand; Inflation; GDP; Parts of speech; Tenses in English grammar; Data structures; Binary search; Time complexity
"""
_DS_SUBS = {
    "newton": ["Newton's First Law of Motion", "Newton's Second Law of Motion", "Newton's Third Law of Motion",
               "Applications of Newton's laws", "NCERT explanation of Newton's laws"],
    "motion": ["Equations of motion", "Projectile motion", "Circular motion", "Relative motion", "Laws of motion"],
    "photosynthesis": ["Light reaction of photosynthesis", "Calvin cycle", "Factors affecting photosynthesis", "Photosynthesis class 10 NCERT"],
    "mitosis": ["Phases of mitosis", "Difference between mitosis and meiosis", "Significance of mitosis"],
    "meiosis": ["Phases of meiosis", "Difference between mitosis and meiosis", "Significance of meiosis"],
    "induction": ["Faraday's laws of electromagnetic induction", "Lenz's law", "Motional emf", "Self and mutual inductance", "Eddy currents"],
    "quadratic": ["Quadratic formula derivation", "Nature of roots of a quadratic equation", "Solving quadratic equations by factorisation", "Completing the square method"],
    "thermodynamics": ["First law of thermodynamics", "Second law of thermodynamics", "Isothermal and adiabatic processes", "Carnot engine"],
    "differentiation": ["Differentiation formulas", "Chain rule", "Product and quotient rule", "Application of derivatives"],
    "integration": ["Integration formulas", "Integration by parts", "Definite integrals and properties", "Application of integrals"],
    "equilibrium": ["Le Chatelier's principle", "Chemical equilibrium and equilibrium constant", "Ionic equilibrium", "Law of mass action"],
    "periodic": ["Periodic trends in properties", "Periodic table classification", "Modern periodic law"],
    "ohm": ["Ohm's law statement and limitations", "Verification of Ohm's law", "Resistance and resistivity", "Ohm's law numericals"],
    "atom": ["Bohr model of hydrogen atom", "Rutherford's atomic model", "Structure of atom class 11", "Atomic models"],
    "cell": ["Cell organelles and functions", "Prokaryotic and eukaryotic cells", "Cell cycle and cell division", "Cell membrane structure"],
    "gravitation": ["Universal law of gravitation", "Acceleration due to gravity", "Escape velocity", "Kepler's laws"],
    "reflection": ["Total internal reflection", "Reflection of light by mirrors", "Mirror formula"],
    "refraction": ["Refraction of light through a lens", "Snell's law", "Lens formula and magnification", "Refraction through a prism"],
    "heredity": ["Mendel's laws of inheritance", "Monohybrid and dihybrid cross", "Sex determination"],
    "trigonometry": ["Trigonometric identities", "Trigonometric ratios of standard angles", "Heights and distances", "Trigonometric equations"],
    "probability": ["Conditional probability", "Bayes' theorem", "Probability distributions", "Probability class 10 NCERT"],
    "chemical": ["Chemical bonding", "Chemical kinetics", "Chemical equilibrium", "Chemical reactions and equations"],
    "current": ["Current electricity", "Alternating current", "Ohm's law", "Kirchhoff's laws"],
    "magnetic": ["Magnetic field due to a current", "Magnetic effects of electric current", "Earth's magnetism", "Biot-Savart law"],
    "wave": ["Wave optics", "Sound waves", "Electromagnetic waves", "Progressive and stationary waves"],
}
_DS_PAIRS = [("mitosis", "meiosis"), ("speed", "velocity"), ("distance", "displacement"), ("mass", "weight"), ("scalar", "vector"),
             ("acid", "base"), ("ionic bond", "covalent bond"), ("DNA", "RNA"), ("photosynthesis", "respiration"),
             ("series", "parallel circuits"), ("alternating current", "direct current"), ("heat", "temperature"),
             ("elastic collision", "inelastic collision"), ("prokaryotic cell", "eukaryotic cell"), ("osmosis", "diffusion"),
             ("SN1", "SN2"), ("permutation", "combination"), ("mean", "median"), ("oxidation", "reduction"),
             ("endothermic", "exothermic"), ("weather", "climate"), ("arteries", "veins"), ("xylem", "phloem"),
             ("sound waves", "light waves"), ("speed", "acceleration"), ("work", "energy"), ("mole", "molarity")]
_DS_EXTRA_VOCAB = """
acceleration deceleration displacement velocity speed distance momentum impulse collision elastic inelastic torque couple
lever pulley incline pendulum spring amplitude frequency wavelength resonance harmonic overtone beats echo ultrasound
intensity decibel focal concave convex prism dispersion spectrum scattering rainbow microscope telescope magnification
coherent laser nucleus nuclei fission fusion isobar decay halflife alpha beta gamma neutrino charge coulomb potential dipole
dielectric conductor insulator resistivity conductivity ammeter voltmeter galvanometer solenoid toroid flux inductance
reactance impedance rectifier amplifier oscillator thermodynamic adiabatic isothermal isobaric isochoric reversible
irreversible conduction convection radiation specific latent calorie thermometer expansion density viscosity buoyancy
streamline turbulent bernoulli capillary stress strain modulus elasticity valence electronegativity ionisation ionization
affinity oxidising anode cathode electrode electrolyte electrolysis molarity molality normality titration indicator
neutralisation precipitate solubility saturated unsaturated colloid suspension emulsion adsorption absorption alkali
halogen noble transition lanthanoid actinoid ligand chelate enantiomer chiral racemic nucleophile electrophile
carbocation carbanion substitution elimination addition polymerisation condensation hydrolysis esterification
saponification fermentation distillation chromatography crystallisation sublimation allotrope graphite diamond
fullerene chromosome allele dominant recessive genotype phenotype mutation crossing monohybrid dihybrid codon anticodon
ribosome mitochondria chloroplast nucleolus vacuole lysosome golgi endoplasmic cytoplasm membrane cytoskeleton
prokaryote eukaryote prokaryotic eukaryotic fungi algae protozoa bacteriophage antibiotic vaccine antigen antibody
lymphocyte phagocyte pathogen parasite xylem phloem stomata cuticle meristem cambium parenchyma sclerenchyma
collenchyma epidermis cortex pericycle endodermis dicot monocot gymnosperm angiosperm zygote embryo endosperm seed
germination ovary ovule anther stigma style petal sepal placenta ovulation menstruation menstrual gestation lactation
puberty insulin glucagon thyroxine adrenaline cortisol pituitary hypothalamus transpiration translocation osmosis
diffusion glycolysis krebs transcription translation replication nephron neuron glucose fructose sucrose starch
cellulose glycogen lipid lipids vitamin vitamins mineral minerals coefficient variable constant expression identity
factorisation factorization discriminant root roots hypotenuse perpendicular altitude bisector congruent similar
parallelogram rhombus trapezium polygon perimeter circumference radius diameter chord secant sector segment
cylinder cone sphere hemisphere frustum cuboid cube volume surface area degree radian quadrant cosecant secant
cotangent asymptote vertex focus directrix eccentricity intercept slope gradient abscissa ordinate origin locus
collinear coplanar dot cross product magnitude unit differential normal maxima minima increasing decreasing monotonic
antiderivative indefinite definite improper bounded domain range codomain injective surjective bijective inverse
composite reciprocal rational irrational integer prime factor multiple hcf lcm fraction decimal percentage ratio
proportion average distribution histogram ogive quartile skewness correlation factorial democracy federalism
constitution parliament judiciary republic secularism renaissance colonialism nationalism imperialism industrialisation
urbanisation globalisation monsoon latitude longitude lithosphere atmosphere hydrosphere biosphere erosion weathering
glacier delta plateau peninsula inflation unemployment poverty budget taxation demand supply elasticity monopoly
algorithm variable loop array string recursion database network principle theory law laws numerical derivation
application applications introduction structure properties reactions equation equations formula formulae molecule
substance mixture compound element metal nonmetal metals oxide hydroxide carbonate sulphate sulfate nitrate chloride
ammonia methane ethane ethene ethyne benzene ethanol phenol ether ester amide protein enzyme hormone
""".split()
_DS_COMMON = """
a an the of in on at to for from by with without about as is are was were be been being do does did can could should would
will shall may might must this that these those it its they them their there here what which who whom whose when where why
how and or but if then than so such very more most less least many much some any all each every both either neither not no
nor also only just into onto over under between among through during before after above below up down out off again further
once same other another own too explain solve find give show write define derive prove calculate state describe differentiate
distinguish compare list name example examples simple language easy detail short answer question questions problem problems
topic chapter notes class numerical in hindi english please tell me us we you i my your our one two three four five six seven
eight nine ten first second third meaning meant paragraph line lines sentence word words term terms concept concepts idea
diagram figure graph graphs table chart steps step method methods way ways use used uses using work works working happen
happens happened cause causes reason reasons effect effects result results type types kind kinds part parts form forms
make makes made get gets take takes put set sets new old high low big small large long short good bad best better same
different similar difference differences relation relationship between main important basic basics general special
natural human body life living world earth water air light heat sound time space power force energy matter
kya hai hain ka ke ki ko se me mein par aur ya nahi kaise kyun kyu kaun kab kahan kitna kitni batao bataiye samjhao
samjhaiye samjhaaiye dikhao likho hal sawal prashn uttar ye yeh wo woh is us iska uska liye lie wala wali
""".split()
_DS_HINGLISH = {
    "gati": "motion", "bal": "force", "urja": "energy", "shakti": "power", "kary": "work", "vidyut": "electric",
    "chumbak": "magnet", "chumbakiya": "magnetic", "prakash": "light", "dhwani": "sound", "taap": "heat", "ushma": "heat",
    "tapman": "temperature", "dabav": "pressure", "ghanatva": "density", "veg": "velocity", "vega": "velocity",
    "tvaran": "acceleration", "gurutvakarshan": "gravitation", "gurutv": "gravity", "parmanu": "atom", "anu": "molecule",
    "tatva": "element", "yaugik": "compound", "amla": "acid", "kshar": "base", "lavan": "salt", "bhautik": "physics",
    "rasayan": "chemistry", "ganit": "mathematics", "vigyan": "science", "samikaran": "equation", "sutra": "formula",
    "koshika": "cell", "niyam": "laws", "siddhant": "theorem", "nyuton": "newton", "nyutan": "newton", "nyuten": "newton",
    "newten": "newton", "faraday": "faraday", "sanshleshan": "synthesis", "shwasan": "respiration", "pachan": "digestion",
}
_DS_HINGLISH_PHRASES = {
    "prakash sanshleshan": "photosynthesis", "vidyut dhara": "electric current", "chumbakiya kshetra": "magnetic field",
    "gati ke niyam": "laws of motion", "gati ke niyam": "laws of motion", "vidyut kshetra": "electric field",
    "gurutvakarshan bal": "gravitational force", "jeev vigyan": "biology", "bhautik vigyan": "physics",
    "rasayan vigyan": "chemistry", "dviaghat samikaran": "quadratic equation", "dwighat samikaran": "quadratic equation",
}
_DS_PROPER = {"newton": "Newton", "newtons": "Newton's", "ohm": "Ohm", "ohms": "Ohm's", "faraday": "Faraday",
              "faradays": "Faraday's", "lenz": "Lenz", "lenzs": "Lenz's", "coulomb": "Coulomb", "coulombs": "Coulomb's",
              "kirchhoff": "Kirchhoff", "kirchhoffs": "Kirchhoff's", "bernoulli": "Bernoulli", "bernoullis": "Bernoulli's",
              "mendel": "Mendel", "mendels": "Mendel's", "hooke": "Hooke", "hookes": "Hooke's", "pascal": "Pascal",
              "pascals": "Pascal's", "archimedes": "Archimedes", "kepler": "Kepler", "keplers": "Kepler's", "bohr": "Bohr",
              "gauss": "Gauss", "ampere": "Ampere", "hess": "Hess", "hesss": "Hess's", "raoult": "Raoult", "raoults": "Raoult's",
              "markovnikov": "Markovnikov", "markovnikovs": "Markovnikov's", "pythagoras": "Pythagoras", "bayes": "Bayes",
              "bayess": "Bayes'", "heron": "Heron", "herons": "Heron's", "euclid": "Euclid", "euclids": "Euclid's",
              "ncert": "NCERT", "cbse": "CBSE", "icse": "ICSE", "jee": "JEE", "neet": "NEET", "dna": "DNA", "rna": "RNA",
              "pcr": "PCR", "gdp": "GDP", "ph": "pH", "hcf": "HCF", "lcm": "LCM", "vsepr": "VSEPR"}


def _ds_parse_table(text):
    out = []
    for line in text.strip().splitlines():
        if "|" in line:
            head, items = line.split("|", 1)
            out.append((head.strip(), [x.strip() for x in items.split(";") if x.strip()]))
    return out


def _ds_words(text):
    return re.findall(r"[a-z]+", text.lower())


def _ds_stem(w):
    for suf in ("es", "s"):
        if len(w) > 4 and w.endswith(suf):
            return w[:-len(suf)]
    return w


def _is_subseq(a, b):
    it = iter(b)
    return all(ch in it for ch in a)


def ds_osa(a, b, limit):
    """Edit distance (insert, delete, replace, swap of neighbours); limit+1 when above the limit."""
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    prev2, prev = None, list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        cur = [i] + [0] * len(b)
        for j in range(1, len(b) + 1):
            c = 0 if a[i - 1] == b[j - 1] else 1
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + c)
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                cur[j] = min(cur[j], prev2[j - 2] + 1)
        prev2, prev = prev, cur
        if min(cur) > limit:
            return limit + 1
    return prev[-1]


_DS_ENGLISH_NEAR = frozenset("""
abampere abase abatement abcoulomb abdicator abduction abductor abide ablation ablative able ablution abnormal
abnormality aboard abode abortion abound abreaction abridge absolution absorptive acarology accelerator
acclimate accretion achromatic acicular acnode acrid acrobatic across actin actinide actinon actinopod
actuation adaption addiction additional additive adduction adductor adherent adjective adjunction admixture
adoption adoration adscription adsorptive adulation aeration aerobatic aerography aerology aerometer aerometry
aeron aeroscope aerosphere aether affect affection affections affective affusion afield afire aggression agio
agrology aground aide akene alack alae alate alchemical alcoholic alcoholism alga algal algebraic algorism
algorithmic alight alikeness alkahest alkalies alkalify alkaline alkalize alkaloid alkanet allative allee
allege allotropic allotropy aloha along alternation alternative alum amass ambition amice amid amie amigo
amitoses amitosis ammine ammoniac ammoniate ammonic ammonify ammonite ammonium amnio amorality amperage
amputation anabatic analysis anatomic androgen anergy angle angler angulate anile anim anima animalism
animalist anise annular anole anthem anthology antibiosis antigenic antihero antilogy antimitotic antimony
antinode antinomy antipode antipodes antler aperiodic aplacental applicative applicator aptitude arbitral
areal areca arena aria arid arithmetical aromatize arras asexual aside aslope asocial aspersion aspiration
aspiring assistance assonance aster asternal astigmia astr astrologer astrologic astronomy astrosphere
asymptotic athematic atmometer atmospheric atomy atonalism atonic atop attitude atwitter auction auctorial
audition authorial automatic aviation avid avulsion axillary axiology axiomatic azeotrope azide azine babe
bacillary back bacterial bacterin bacteriol bacterium bacteroid bade bake bale ball band bane barbital bard
bare baric baroscope bash basil basin bask bass bast baste batch bate bath baths battement batter bean beard
beast beat beatitude beet befriend belated bell belt bema bend bent benzine beset besot betta beverage
bicarbonate bichloride biconcave biconvex bield bight bigot bijection bilection bilinear bimolecular bind
binding bine binominal biog biography biol biologic biometric biometry bionic bionomics biospheric biota
biquadratic bisection bisectrix bisexual bistoury bisulfate bitt bivalent blank blase blate blight blinding
bloc blocky blog blond bloody bloom bloop blot bluffer boar boarding boart boast bock bode bold bole bolection
bolometer bone boned bong bonk bonus bony boor boot border bound bounden bounder bower boxy branks bree
breeding bride bridged bridle brights brock brood brooding bryology budge budgeted buffet buhr bund bunny
busing bust byproduct cabalist cable cacology caducity cain calamity calculation calculous calender calf
califate calk calla calm caloric calorimeter calx came campsite cane cannot cannular cantering canticle
cantorial capacious capacitate capacities capillarity capitulary capper carambola carbamate carbohydrate
carbolated carbolic carbonades carbonado carbonation carbonic carbonize carbonyl carboy cardoon carinate carl
carnation carnet carronade carrot carton cartoonish cartoonist cartoony carve case casebook catabasis
cataclysm catalase catalyses catalytic catalyze cataplasm catch cate catenoid cater cathodal cathodic cathouse
cation caul caulicle cave cavitation ceil celebrate celerity celibate cella cellmate cello cellulite celluloid
cellulosic cellulous celt cementation cementum cerebritis cerement cerography cerotype cert certification cess
cessation cetology chair chance chandelier changed changer chanter chapiter chapping chard chare charged
charger charter chatter cheat chemisorb chemosphere chess chin chipping chlorate chloridic chlorine chlorite
chop chopping choral chore chromatic chromatograph chromatographic chromoplast chromosomal chunter cine
cinematic circlet circuitous circuitry circuity circulate circulator cire cist citation citrate civic clack
clarification clash clasp classifications classy clastic clement clerical clever climatic cline clit clock
clog clone clopping coaction coalition coalitional coast coble code coeducation coenzyme coequality
coevolution cognitional cogon coherence coherency coke colander colatitude cole colic coll collation
collection colligate collimate collisional collodion colloidal collusion cologarithm colon colonialist
colorant colorful colorization colorize combinative come comedian comedo comely comic community commuter
compelling compensation compilation compiler compleat complect complete completion completist complexion
complicity complotting composer compositor composure compounded compute computing conation conceit conceive
conception concern concerted concerto concinnity concision conclave concoction concrete condemnation condition
conditioned conditioner conductance conductive confection configurational configurative conflation cong
congestion congruence congruency conk conn connection connectivity connector cons consecration consecution
conservational conservatism conservative conservator consonant constancy constantan consternation constipation
constitutional constitutions constitutive constraint construal consultant cont contactor conte contempt
contention contestant contiguity contingent continuate contrail convectional convector convention conversation
converse convert convey conviction cony coon coop coordinated coordinator coot cope copolymer copulation
coralloid cord cordon core corelation corelative cork correction correlational correlative corrugation
cortical cortisone cosigner cosmical coss cote cotenant coulter counted countered countess coupe coupler
couplet courtier covalence covariance cove covenant coverage cower coze crank crapper crashing crass crate
creation creative creativity creel cremation cress cricketer crime crocket crone cropping crosse crosswind
croton croupous cruet crushing crustal cryostat crystallization cubeb cuber cubicle cuke culet cull cult
cumber cunt curation cure curet curie currant currency curricle curse curt curved curvet curvy cute cuticula
cuticulae cynic cytolysis cytoplasmic cytoplast cytosine dada daemonic dame dapper daring date datebook dater
dato daunting deal dean dearth debating decaf decal decarbonate decelerator decimate decimation decimeter
decision declaration decompound decoy decree decreeing decretory decurion decurrent dedicator deduction
deductive deed defection deference deferential definitional definitive deflation deflection degrease
degression deification dejection dekameter delay deletion dell deme democrat demography denature denitrate
densify depiction deponent depressing depression deprive deprogramming deration deride derision derisive deriv
derivational derogation deselection desperation detection determinacy determinate determinative determinist
deuteron developmental deviating devolution devotion dhole diabetes diabetic dial dialectic dianetics diastase
diatomic dichloride dichroscope dict dictation differentia differentiable differentiae differentiator
diffidence diffusional digestible digestif digestions dight digression digressive dihydric dilation dilution
dime dimension dimeter dimple dine dire direction directive director discoid discriminate discursion diseuse
disherison disjoint dispense disperse dispersive dispersoid dissension dist distaste distinct distraction
distrain distributional distributive distributor divalence divalent dive diversion divination diving
divisional divisive divot divulsion doable dole dolorimetry domaine dome dominance dominate domination
donation done dong dork dotation doting doubled doublet doublure doubly dower drafting dramatic drank dree
drench dressing drive dropping dross drove duad ducal duel duet duffer dull duly duplication duplications
duration dusty dynameter dynamic dynamical dynamicist dynamism dynamist dynamite earths earthy ease easement
eater eave echinoid echt eclectic eclipse eclosion ecologic ecological economic economical economism economist
economize ecosphere ectoplasm ectoplasmic eddo edgy edification education educations eduction effector
efficient effusion egestion egocentricity egression ejection elasticize elastin elate elated elation election
electret electrical electrician electrify electro electrocute electrojet electrolytic electrolyze
electromagnet electromagnetism electronica electrophone electroplate electrostatics electrotype electrum
elemental eleventh elevenths elicitation eliminator ellipsis elocution elope elopement elver emblements
embryol emersion emission emoticon emotion emotional emphases employment emulation emulsify emulsive emulsoid
encircle encounter encumber endoderm endoplasm endospore endosteum endotherm engin engineer enginery
enharmonic enology ensphere enter entropic envelopment environmental envision epicycle epidemic epidermal
epidermic epidermoid equality equilibrial equilibrist equitation eradication erection ergative ergativity
ergonometric ergonomics erosional eruption escalope escapade escapee esker estrogen etcher ethereal ethnol
ethology ethylene etiological etiology euchology euchromosome euplastic evaluation evection ever everyone
eviction evocation evulsion exaction examination exception excessive exclamation excurrent excursion
execration execratory exempla exemplary exemplum exercised exerciser exertion exocrine exorcise exorcism
exorcist exosmosis exosphere exothermal expansile expansive expedient experimental experimenter expertise
expiration expiratory expire explication exploration explosion expressive expressman expulsion extension
extensity extermination external exudation fable faction factional factionalism factious factorize factory
fail fair faitor fame famine fanny faraway farce fare farl fatalist fate fatter faux fave feal feat fecal
federalese federalist federalize feed feel feet felicity fell fellation feme fenny fermentative ferocity fess
fest fester feta fetal fetation fever fiction ficus fiend fife fight fila file fill filmy filo fils filtrate
filtration filum fine finger finny fired firer firm firn fist fixation fixture fjeld flack flattering flax
flection flee flex flight flippant flit flock flog flood flooring flopping flotation flowerily flub flue fluid
fluidics foal fold foll foment fomentation fond fool foot footnote forced forceps ford fore forge fork formal
formality forme formulaic formulary formulate formulated formulism forte fortuity fortunate found founded
founding fractional fractious frae frank freeform freeware frenetic freq frequent fret fretwork frictional
fridge froe frosting fruition frustule fucus full functional fundament fungo funky fusional gable gale gall
galvanism galvanize gamb gamba gambling gamin gamine gaminess gammer gammy gamp gamy gape gaping gasometry
gasses gastrology gate gathering gave gaze gazer gean geddit gelation gemination gemma gemology generic genet
geneticist genie genotypic genre gent gentes genu genus geocentric geodetic geographer geographic geological
geometer geometrical geometrid geometrize geosphere geothermal germinal germinator gestational gigameter
ginger gist glaciation glancing gland glandes glans glass glazier glaziery gloaming globalization glowering
glucoside glycogenic glycolyses gone gong goop gossiper gossipry gossipy gradation graduation grange
granulation grapheme graphitic graphitize grate gratitude gratuity gravidity gravitas graviton gree grime
grinding grivation gross ground group grove growths guardant gumma gunmetal gunny gustation gymnospermy
gyroscope haaf habitude hail hair halation hale halftime hall halm halo halt hame hammerer hampered haole harl
harmonica harmonicon harmonies harmonist harmonium harmonize hart hatch hate hater hatter haulm have head
headstone heal healths healthy heap hear heard hearth hearty heath hectogram hector heed heel heft height
heighten heir heliosphere hell heme hemicycle hemispheric hent hereditary hereon herewith hern hero heroin
hesitance hesitation hierogram highlight highlighter hight hilarity hind hire hiss hist historic hither hive
hoard hocus hoke hold holey holm holp hols holt holy home hone hong hood hook hooker hooky hoop hoot hope
hopping hormonal horoscopy hortation hose hotelier hound hove humane hydrocarbonic hydrolyses hydrolytic
hydromel hydroscope hygroscope hyperbole hyperbolic hypothalami hypothalamic iconic ideality ideational
identified identify ideography idolization ileal illation illative illogical imide imine imit imitation
immensity immixture immunize imperialist implication importer impression improbability improved improvident
impudence impulsion impulsive impunity impurity imputation inaction incentive incoherent inconstant
incoordinate incretion incubator inculcator incurrent incursion indention indican indicant indicate indication
indicative indicatory indiction indictor indifference indigestive indign inductee induline industrialization
ineducation inertial infection inference inferential infernal infinite infinity inflator inflection infliction
informal ingenuity ingestion ingression ingrowth inhalation inhalator inharmonic inherent inheritances init
initiate injection injector injunctive inline inoculator inordinate insectile insphere inspiration inspiratory
instance instillation institution instrument instrumental insulate insulated insulation insulting integrable
integrand integrant integrate integrations integrative integrator integrity intensify intensive interaction
intercede interceptor intercity intercut interest interject interlay interment internat internee internet
interrupt intersect intersex interval intervale interwar introjection intuition intuitive inulin invariance
invective inventive invertase inverter involution iodic irate irisation ironic irradiation irrelative
irreversibly irrigational isobarism isocline isolation isolator isomeric isomerize isometric isometry isotherm
isotone isotopic isotopy isotropy issue iteration jactation jakes jarosite jean jell jess jest jester jive
joker jokey jube judicator judicial juke junctional justiciary kame keel kegler ketene ketose keystone kine
kinematic kinematical kinesics kingcraft kissogram kist knell knit laceration lack lactational lager lair
lallation lame lament lamination lane lanthanide lapser lase lass lassitude last latch late latest lath laths
latter laudation lavation lave lawn laxation layer leal lean leaser leaver lector lecturer leer leet lemme
lend lenis leno lent leper levee level leverage levier levitation lice licit lief lien lifer lift ligan like
liking lilt lime limitation limnetic limpid lineal lined linen linens liner ling linger lining link linn lino
lint liny lionization lipoid lire lisp lite literate literator liven liver livid livre local locality location
locational lock locomotive locomotor locum locust locution lode logarithmic logia login loment lone look loom
loon loopy loos loot lope loser lost lotic lotion lotus loup love lover loving lower lowering lube lumber lune
lungi lure lust lyric lyricism lyricist lysosomal lysosomes lysozyme mach magmatic magnesia magnesium
magnetite magnetize magneton magnific malar male mall malt mamma mana mange mango mangy mania manna mannerism
manta mantra mapper marcasite march marination masc maser mash mask massy mast master mate maternal mathematic
mathematician matier mating matte mattress maturate mature maul maxillary maxim maximal mead meal meany meas
measurement meat mechanic mechanician mechanics medal medial mediant mediation medic meed meet meioses
melinite membranal memo mended mender mene menology menses menstruate menstruum mensural mental mentation mere
meridian meristic mesic mess meta mete methadone methanol methodic meths metrology microbe microbic microbrew
microbus microcode microcopy microscopic microscopy microsome microspore migration migrational mile mime mimes
mine mineshaft minim minimal miosis mire miscount misnomer misology misplacement miss mission mist mistress
mitochondrial mitochondrion mitoses mixology mneme moan mobility modal modality modem moderne modiolus
modularity modulation modulations moisture moke mola molal mold moll molt moly momenta momentous monatomic
monde mong monies monition monoatomic monocular monocyte monogenic monohydric monomial monophonic monophony
monopode monopole monotone monotony monotype monotypic monsoonal monument mood moot mope morality morel
morphologic mortality moss mote motel moth moths motility motioned moue mound mounter move movingly mower
moxie mule mulley multiped multiplex multiplier multiply multitude multiuse munition mure muss mutational
mutilation mutter mycology myological myth myths napper narration natation natch nates national nationalist
nationality nationalize natter naturals nave neat necrology need negation negative negativity negatron nekton
neological neral nescience ness nest nether neuronal neut neutral neutralization never newt next night
nitration nitrite nobble node noes nomination none nonelastic nonfatal nonlegal nonlethal nonlinear nonmoral
nonorganic normalcy normalize notarization notation notational note notion notional notwork noumenal novation
nucellus nuclease nucleate nucleic nucleolar nucleoli numbered numbness nutation oases oasis oast oath oaths
objective oblation observation obviation oecology oenology ohmmeter olive omentum omission oncology oogenetic
oological oosphere opponent opposite oppression optic optician optimal optional orange orate ordinance
ordinand ordinary ordination organelle organism organismic organist organization organize orgasmic origan
original originate orogenic orography oscillate oscillatory oscitation osculation osteology ostosis otoscope
overage overbore overborne overcome overdone overdose overfond overline overlong overrode overtake overtime
overtire overtook overture oxidative oxidization oxime paction paid pail pain palate pall palliation pane
panga pant panther papillary parabolae parabolic paradise paralysis parameter paranoia parasitic parasitize
pare parentage pares parlance parr partible particle party paschal pase pass patch pate patent paternal path
pathogenic paths patio patrology patter pave pavement peal pean peart peat peculation pedal pedology pedometer
peel pelf penal pendular pendulous peninsular penology pension percentile pere periodical periotic permeation
permitter permutational perspiration perspiratory pervious pest pester petrology phagocytic phase phasis
phenolic phenom phenotypic phenyl phonol phonon phonoscope phonotypy photo photoelectrical photoelectron
photog photom photonic photosynthesize photosynthetic phototype phycology physic physical physicist
physiologic phytology piacular pice picot pictogram pictorial pimple pine pittance placation place placental
plage plaint plait plan planer planet plangent plank plantation plastic plasticity plat plateful platen
platitude platy plectron plectrum pliant plight plopping poetical poke poker polar polarity pole pollinator
pollution polyglot polygonal polygyny polymerase polymeric polymerism polymerization polymerous polyzoan pome
pomposity pond pone pong pood poof poop popularization pore porism pork portability porticoes poser
postulation potability potation potentiate potentilla potion pound pounding powder prana prang prate
precipitable precipitance precipitant precipitator precision prediction preelection premix preparative
preparator pressing preview prevision priced pricey prick pricket pride prim primer primo primp prince
principal principate principled prink privation prize proabortion proaction probabilism probabilist probation
probational probe processed procession processor produce producer production productive prof professed
profession progressionist progressist projection projective prole prolepses propagation property proportional
propping prose protean protective proteinase protocol protonic protozoal protozoan protozoic prov provability
proved proven provision pubertal publ publication puce puffer puke pule puller pullet pung pupillary puree
purge purification purism purl purr purse purulent pyre pyrolysis pyrometer quadrantal quadrat quadrate
quadrilateral quantize quartzite quintile quitrent quotation race radial radiance radiancy radiant radiational
radiator radicand radio radioactivate radioman radium rage railer rake rale rall ramentum rance ranee rang
ranger rangy rank rapacity rape raper rapier rapped rappee rappel rappen raptorial rare rascal rata rated
ratel rater rath rathe ratifier rating ration rationale rationalism rationalist ratter rave raze reabsorption
reactant realization realm ream reap rear rebel recaption recension receptive recharge reciprocate
recombination recondensation recouple rector rectorial redaction rediscount redistillation redo redouble
reductive reed reef reek reexchange refection refix refl reflecting reflectional reflective reflector
refractional refractive refractor regal regiment regional register regressive regressor regulated regulation
regulations rejection relate relater relational relativism relativist relativize relaxation released religion
reluctance reluctivity remand remex remit remittance renal reparation reparations reparatory repeated repel
repletion replicator repression repressive reprogramming repulsion reselection resistant resonant resonate
resorption respirator rest restoration restrain restrike resupply rete retinite retorsion retraction
retroaction retrusion revel revelation reversibly reversion revertible revulsion rial ribosomal rice ridge
riel rife right rightism rightist righto rile rime rimple ringer riot ripper rite rive roble robot rode
rogation rogations role romantic rood roof rook room roost rote round rounded roust rout rove rower rube ruble
rude ruler ruminant rune runny ruse sable sacculus sagacity salability salacity sale salience saliency
saltation saltus salty sample sanatory sanction sane sang sanserif sapience sapper sardonic sartorial sass
sate satiable satiation saturate savant save scald scaled scaler scalp scaly scant scape scapular scare
scatting scientistic scimitar scission scolding scone scop scope scorer scorn scrapper screamer scyphate seal
searcher seascape seat seconder secretion secretor secretory section sectional sectioned sectoral sectored
sectorial secularist secularity secularize secund sedation sedative sediment sedition seduction seductive
seedy seek seel seem seen seep seer segmental segmentation segmented seine sejant selective selectman
selectmen selector sell semination send sene separation septal sequelae serenity serf serology seta sett sever
sexology shale shalt shattering sheathing shed shelf shell shelving shine ship shipping shit shocking shod
shoe shoo shooting shore shortish shorty shot shrike side sight sigma signer significances significancy
significant signification sike silt simile simitar simplex since sinew sing singe singular sinh sink sinker
sinner sinology sinter sire site sitology situation size skipping skit slack slant slapping slat slate sled
slid slight slim slip slipping sloe slog sloop slop slopping slops slot slowness slut slype smalt smatter
smattering smell snapping snapshot snipping snit snog snore sociable sociably societal sociol sodality soke
solar sole solenoidal solid solidi solidus solubilize soma sone sonic soot sopping sorbitol sore sorption
sorptions soulmate sounding sower sparing sparling sparring spasticity specified spectral spectrochemistry
speculum sped speedy spell spend spending sphene sphenoid spherule sphery spine spit splendid split spore
sporting sprain sprang spreader spreeing sprig springe springy sprint sprung spurring squame squire stable
staggard stain stale stanch stannary starchy starless starlight starlike starling starring statemented
statesmen stationer stationery statistic statistical steamer steed steering stele stellular stemmata stenotype
sterigma sterling stichometry stigmata stile sting stinger stirring stoichiometric stole stomatal stomatic
stop stope stopping store stound straggle straggler straggly straighten strained strainer strait straiten
strake strangle strapper streaker streambed streamlet stressed stressor striae striation strickle striction
stricture stride strife striker striking stringed stringer stringy stripe strive stroke strong stropping
structured strung stuttering stylet styli subjective subseries subspace substage sucrase suctorial suet suffer
sufflate suffusion suit sulcate sulfatize sulfite sulfonate sulphonate sulphone sulphurate sunder sung sunny
suppl supple supplication sure surfaced surjection surrounding suspensoid suspensor suspiration swale swapping
swell swine swinger swore swound syllabic syllabism syllable syllabub synapsis syndicator syne synopses
systemic tabla tablet taction tactless tale tall tame tamer tamperer tangency tapper tarnation tarriance taser
tass tater tatter taxonomic teal teat technical technique tectonic teddy tegument telegraph telescopic
telescopy telicity temperate tenement tens tense tensional tensioned tensity tentation terminable terminate
termination terminus test tester testifier tether thane thee thermel thermodynamical thermodynamicist
thermometry thermomotor thole thorough though threw throe thrombus ticktock tide tight tights tile timer
timocracy tine tire titillation titivation titrate titter toast tocology tody toke tolar tole tome tonal
tonality tone tong tonic toot toque toroidal torpid torquey torrid totality tower towering toxoid traction
tractional tradition train trainer tramline trampler transaction transactor transcriptional transferal
transferee transferor transferrer transfix transfixion transform transformed transitional transitive
transitory translational translator transmigration transportation transporter trapezius trapper traveler
trawler treas tree trekking trench trend trendily trendy tress trice tricycle trigonometrical trike trimeter
trinomial trisector trough trove truculent tube tunny turbinal turbulence twister twitted twittery tyrosine
udder ultimate ululation umber umpire unceasing unclear unconditional unction unending unfit unite unity
universe unlit unloving unprogressive unrelated unsaturate unsexual unsocial unspecific unsphere upgrowth
upspring urbanization urea urethane urological vacation vaccinate vaccinia vacillation vacillator vacuolar
vair valance valiance valiancy validation vallation valorize valuable valuation variably variational
variegation varus vary vase vastitude veal vectorization vehement velleity venation venosity veracity
vermination vernation versification vest vexation vial vibration vibrational victor vide vilification
villosity vindicator vindicatory vindictive vine vinosity violence vireo virology viscidity viscount viscounty
vital vitiation vitrification vivification vocal vocation vocational volar vole volition voltameter
voltammeter volubility volumeter volute volutes vortex vortical wade wader wafer wage wager waiter waitress
waive wake wale wall wame wane ware waster watch waterage waters watery wavelengths waver wavy weal wealth
wean weatherize weave weed well west wester wether whapping wheat whetstone whipping whole whop whopping
whupping wield wife wight wimple wine wire wist withering witter wive woald woke wold wonk wood wore worm worn
wort wound wove wrapper wrench xerography yammerer yapper yawmeter yaws yean yell yest yield ylem yodel yogic
yoke york yule zapper zaratite zeal zest zeta zine zinger zone zoography zoological zoometry zygotene
""".split())       # ordinary English words spelt like study words; never "corrected"


def _ds_english(w):
    """True for an ordinary English word that is spelt like a study word ('decline' ~ 'incline'): never 'corrected'."""
    n = _DS_ENGLISH_NEAR
    if w in n or w in ("india", "china", "japan", "russia", "europe", "africa", "asia", "america", "nepal", "delhi", "mumbai"):
        return True
    for suf, add in (("ing", ""), ("ing", "e"), ("ed", ""), ("ed", "e"), ("es", ""), ("s", ""), ("ly", ""),
                     ("er", ""), ("ers", ""), ("ies", "y"), ("ied", "y")):
        if w.endswith(suf) and (w[:-len(suf)] + add) in n:
            return True
    return False


def _ds_deletes(w, dist):
    out = {w}
    frontier = {w}
    for _ in range(dist):
        nxt = set()
        for x in frontier:
            for i in range(len(x)):
                nxt.add(x[:i] + x[i + 1:])
        out |= nxt
        frontier = nxt
    return out


class DsSpell:
    """Offline spelling help (SymSpell idea): finds the study word you most likely meant. It only ever corrects
    TOWARDS study words (and towards distraction words, so those still count against a query) - it never invents
    study meaning for an unknown word, and the corrected query still goes through the normal study filter."""

    def __init__(self):
        self.topics = []          # (subject, name, kind, words)
        self.weight = {}
        self.distract = set()
        self._index = None
        subj = set(_DS_SUBJECT) | set(_DS_CURRICULUM) | set(_DS_CURR_WEAK) | set(_DS_GENERIC_SUBJECT)
        for p in _DS_PHRASES + _DS_CURR_PHRASES:
            subj |= set(_ds_words(p))
        for w in subj:
            self.weight[w] = 2
        for w in _DS_EXTRA_VOCAB:
            self.weight.setdefault(w, 1)
        for head, items in _ds_parse_table(_DS_CHAPTERS):
            subject = head.split(" ", 2)[2] if head.count(" ") >= 2 else head
            for it in items:
                self.topics.append((head, it, "ncert", _ds_words(it)))
        for head, items in _ds_parse_table(_DS_CONCEPTS):
            for it in items:
                self.topics.append((head, it, "concept", _ds_words(it)))
        for _, name, _, words in self.topics:
            for w in words:
                self.weight[w] = max(self.weight.get(w, 0), 3)
        for k, subs in _DS_SUBS.items():
            for s in subs:
                for w in _ds_words(s):
                    self.weight[w] = max(self.weight.get(w, 0), 3)
        for w in _DS_DISTRACT:
            self.distract.add(w)
        for p in _DS_DISTRACT_PHRASES:
            self.distract |= set(_ds_words(p))
        self.known = set(self.weight) | set(_DS_COMMON) | self.distract | set(_DS_HINGLISH) | set(_DS_PROPER)

    # ---- index
    def _build(self):
        idx = {}
        pool = [w for w in self.weight if len(w) >= 4] + [w for w in self.distract if len(w) >= 4]
        for w in set(pool):
            for d in _ds_deletes(w, 2):
                idx.setdefault(d, set()).add(w)
        self._index = idx

    def is_known(self, w):
        return (w in self.known or _ds_stem(w) in self.known or (w.endswith("'s") and w[:-2] in self.known)
                or _ds_english(w))

    def prefix_of_known(self, w):
        return any(k.startswith(w) for k in self.known if len(k) > len(w))

    def lookup(self, tok):
        """-> (word, distance) or None"""
        n = len(tok)
        if n < 4:
            return None
        limit = 1 if n <= 7 else 2
        if self._index is None:
            self._build()
        cands = set()
        for d in _ds_deletes(tok, limit):
            cands |= self._index.get(d, set())
        def kind(c):                              # how the typo most likely happened (a missing letter is the commonest)
            if len(c) > len(tok) and _is_subseq(tok, c):
                return 0
            if len(c) == len(tok):
                return 1 if sorted(c) == sorted(tok) else 2
            return 3
        best = []
        for c in cands:
            if c[0] != tok[0] and sorted(c[:2]) != sorted(tok[:2]):
                continue                      # people rarely mistype the first letter: 'reaching' is not 'breathing'
            if tok.endswith(("ed", "ing")) and not c.endswith(tok[-2:] if tok.endswith("ed") else "ing"):
                continue                      # an ordinary 'pulled' / 'falling' is not a typo of 'pulley' / 'fallout'
            dist = ds_osa(tok, c, limit)
            if dist <= limit:
                best.append((dist, kind(c), -self.weight.get(c, 0), c))
        if not best:
            return None
        best.sort()
        d0, k0, w0, c0 = best[0]
        ties = [b for b in best if b[:3] == (d0, k0, w0)]
        if len(ties) > 1 and len({t[3] for t in ties}) > 1:
            return None                       # two equally likely words: do not guess
        return c0, d0

    # ---- text
    def fix(self, text, keep_last=False):
        """-> (fixed text, changed?)   keep_last: the last word may still be being typed (suggestions)."""
        low = (text or "").lower().replace("’", "'")
        for src, dst in _DS_HINGLISH_PHRASES.items():
            low = re.sub(r"\b" + src + r"\b", dst, low)
        chunks = low.split()
        res = []
        for i, ch in enumerate(chunks):
            m = re.fullmatch(r"([^a-z0-9]*)([a-z]+(?:'s)?)([^a-z0-9]*)", ch)
            if not m:
                res.append(ch)
                continue
            pre, core, post = m.groups()
            base = core[:-2] if core.endswith("'s") else core
            if keep_last and i == len(chunks) - 1 and not post and self.prefix_of_known(base):
                res.append(ch)                         # still being typed
                continue
            if base in _DS_HINGLISH:
                res.append(pre + _DS_HINGLISH[base] + post)
                continue
            if self.is_known(base):
                res.append(ch)
                continue
            hit = self.lookup(base)
            res.append(pre + (hit[0] + ("'s" if core.endswith("'s") else "") if hit else core) + post)
        # joined or split words
        out, i = [], 0
        while i < len(res):
            w = res[i]
            bare = re.sub(r"[^a-z]", "", w)
            nxt = re.sub(r"[^a-z]", "", res[i + 1]) if i + 1 < len(res) else ""
            if nxt and bare and not (keep_last and i + 1 == len(res) - 1) and len(bare) + len(nxt) >= 8 and (
                    not self.is_known(bare) or not self.is_known(nxt) or (bare + nxt) in self.weight):
                joined = bare + nxt
                if joined in self.weight or self.is_known(joined):
                    out.append(joined)
                    i += 2
                    continue
                hit = self.lookup(joined)
                if hit and hit[1] <= 1 and (not self.is_known(bare) or not self.is_known(nxt)):
                    out.append(hit[0])
                    i += 2
                    continue
            if bare and len(bare) >= 8 and not self.is_known(bare) and w == bare:
                for k in range(3, len(bare) - 2):
                    x, y = bare[:k], bare[k:]
                    if self.is_known(x) and self.is_known(y) and (x in self.weight or y in self.weight):
                        out.append(x)
                        out.append(y)
                        break
                else:
                    out.append(w)
                i += 1
                continue
            out.append(w)
            i += 1
        fixed = " ".join(out)
        norm = re.sub(r"\s+", " ", (text or "").lower().replace("’", "'")).strip()
        return fixed, fixed != norm

    @staticmethod
    def pretty(text):
        out = []
        for w in (text or "").split():
            m = re.fullmatch(r"([^a-z]*)([a-z]+(?:'s)?)([^a-z]*)", w)
            if m:
                pre, core, post = m.groups()
                out.append(pre + _DS_PROPER.get(core.replace("'", ""), core) + post)
            else:
                out.append(w)
        s = " ".join(out)
        return s[:1].upper() + s[1:] if s else s


_DS_CONCEPT_PHRASES = []
for _h, _items in _ds_parse_table(_DS_CONCEPTS):
    for _n in _items:
        _p = _n.lower()
        _DS_CONCEPT_PHRASES += [_p, _p.replace("'s", "s")]
for _subs in _DS_SUBS.values():
    for _n in _subs:
        _p = _n.lower()
        _DS_CONCEPT_PHRASES += [_p, _p.replace("'s", "s")]
_DS_GENERIC_EXTRA = set("""application applications properties structure distribution constant expression variable identity
percentage fraction magnitude average multiple budget network product factor integer decimal mixture element substance
vitamin vitamins protein proteins minerals mineral metals origin normal gradient degree surface volume radius diameter
similar increasing decreasing poverty monopoly unemployment proportion ammonia methane ethane ethene ethyne ethanol
phenol ether ester amide oxide chloride nitrate sulphate sulfate carbonate hydroxide recursion database string array loop
principle theory introduction""".split())
_DS_SPECIFIC = [w for w in _DS_EXTRA_VOCAB if len(w) >= 6 and w not in _DS_GENERIC_EXTRA] + [
    "quadrilateral", "quadrilaterals", "locomotion", "movement of body"]
_DS_CONCEPT_PHRASES += """falling from|falls from|fall from|dropped from|is dropped|thrown upward|thrown upwards|thrown downward
thrown vertically|thrown horizontally|thrown up|projected from|projected with|released from rest|starts from rest|from rest
at rest|height h|at a height|from a height|from the top of|speed of the|speed of a|moving with a velocity|moving with velocity
constant speed|uniform speed|constant velocity|distance covered|distance travelled|distance traveled|time taken|slides down|rolls down
sliding down|rolling down|pulled by a force|pushed by a force|acted upon by|force acts|work done|body of mass|mass of|m/s|m/s2""".replace("\n", "|").split("|")
_RX_SUBJECT = _ds_rx(_DS_SUBJECT + _DS_SPECIFIC, _DS_PHRASES + _DS_CONCEPT_PHRASES)
_DS_SPELL = None


def ds_speller():
    global _DS_SPELL
    if _DS_SPELL is None:
        _DS_SPELL = DsSpell()
    return _DS_SPELL


_DS_STOP = set("a an the of in on at to for from by with and or is are what how why explain give solve find about class meaning".split())


class DsSuggest:
    """Instant, local suggestions: spelling fix, topics, NCERT chapters, question forms, related topics, history."""

    def __init__(self, spell=None):
        self.sp = spell or ds_speller()
        self.entries = []
        for head, name, kind, words in self.sp.topics:
            self.entries.append({"head": head, "name": name, "kind": kind, "words": [_ds_stem(w) for w in words],
                                 "subject": head.split()[-1] if kind == "ncert" else head})

    def _match(self, toks):
        out = []
        for e in self.entries:
            sc = 0
            for t in toks:
                st = _ds_stem(t)
                if st in e["words"]:
                    sc += 3
                elif any(w.startswith(st) for w in e["words"]):
                    sc += 2
                else:
                    sc = -1
                    break
            if sc > 0:
                if e["kind"] == "concept":
                    sc += 1
                out.append((sc - 0.01 * len(e["words"]), e))
        out.sort(key=lambda x: -x[0])
        return [e for _, e in out]

    def suggest(self, text, history=(), limit=10):
        text = (text or "").strip()
        res, seen = [], set()

        def add(t, kind, subject=""):
            k = t.lower()
            if t and k not in seen and len(res) < limit:
                seen.add(k)
                res.append({"text": t, "kind": kind, "subject": subject})
        if not text:
            for h in list(history)[:6]:
                add(h, "history")
            for t in ("Explain Newton's laws of motion", "Difference between mitosis and meiosis", "Quadratic formula derivation",
                      "NCERT Class 11 Chemistry Chapter 2"):
                add(t, "question")
            return res
        fixed, changed = self.sp.fix(text, keep_last=True)
        if changed:
            add(DsSpell.pretty(fixed), "fix")
        toks = [t for t in _ds_words(fixed) if t not in _DS_STOP]
        low = fixed.lower()
        for h in history:
            if toks and all(any(w.startswith(_ds_stem(t)) for w in _ds_words(h)) for t in toks):
                add(h, "history")
                if sum(1 for r in res if r["kind"] == "history") >= 2:
                    break
        if not toks:
            for t in ("Explain Newton's laws of motion", "Explain photosynthesis", "Explain the quadratic formula"):
                if low.startswith(("explain", "what", "why", "how")):
                    add(t, "question")
            return res
        for t in toks:
            for key, subs in _DS_SUBS.items():
                if _ds_stem(t) == key or (len(t) >= 4 and key.startswith(t)):
                    for s in subs:
                        add(s, "topic")
        matches = self._match(toks)
        for e in matches[:4]:
            if e["kind"] == "ncert":
                add(f"{e['name']} - NCERT {e['head']}", "ncert", e["subject"])
            else:
                add(e["name"], "topic", e["subject"])
        if matches:
            e = matches[0]
            n, subj = e["name"], e["subject"]
            for other in matches[1:]:
                if other["subject"] == subj and other["name"] != n and other["name"].lower() not in seen:
                    add(other["name"], "related", subj)
                    break
            add(f"Explain {n}", "question", subj)
            if subj in ("Physics", "Chemistry", "Maths"):
                add(f"{n} derivation", "question", subj)
                add(f"{n} numericals with solutions", "question", subj)
            add(f"NCERT explanation of {n}", "question", subj)
            if subj in ("Physics", "Biology"):
                add(f"Applications of {n}", "question", subj)
            for a, b in _DS_PAIRS:
                aw = [_ds_stem(w) for w in _ds_words(a)]
                bw = [_ds_stem(w) for w in _ds_words(b)]
                if all(w in e["words"] for w in aw) or all(w in e["words"] for w in bw):
                    add(f"Difference between {a} and {b}", "question", subj)
                    break
        else:
            for a, b in _DS_PAIRS:
                if all(_ds_stem(t) in _ds_words(a + " " + b) or any(w.startswith(t) for w in _ds_words(a + " " + b)) for t in toks):
                    add(f"Difference between {a} and {b}", "question")
                    break
        return res


class DsBlocked(Exception):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


DS_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
         "Chrome/124.0 Safari/537.36")


def ds_fetch(url, validate, max_bytes=5_000_000, accept="text/html,application/xhtml+xml,*/*;q=0.8", headers=None,
             timeout=15, opener=None):
    """GET with every redirect checked by validate(url) first. -> (final_url, content_type, charset, bytes)"""
    opener = opener or urllib.request.build_opener(_NoRedirect)
    for _ in range(6):
        if not validate(url):
            raise DsBlocked(url)
        h = {"User-Agent": DS_UA, "Accept": accept, "Accept-Language": "en-IN,en;q=0.9"}
        h.update(headers or {})
        try:
            r = opener.open(urllib.request.Request(url, headers=h), timeout=timeout)
        except urllib.error.HTTPError as e:
            loc = e.headers.get("Location") if e.headers else None
            if e.code in (301, 302, 303, 307, 308) and loc:
                url = urllib.parse.urljoin(url, loc)
                continue
            raise
        with r:
            data = r.read(max_bytes + 1)
            if len(data) > max_bytes:
                raise DsBlocked("too large")
            return r.geturl(), r.headers.get_content_type(), r.headers.get_content_charset() or "utf-8", data
    raise DsBlocked("too many redirects")


_DS_SKIP_TAGS = {"script", "style", "noscript", "iframe", "object", "embed", "form", "button", "input", "select",
                 "textarea", "video", "audio", "canvas", "template", "nav", "footer", "aside", "svg", "math",
                 "head", "title", "link", "meta", "dialog", "map", "frameset", "frame"}
_DS_SKIP_CLASS = re.compile(r"navbox|vector-|mw-editsection|mw-footer|printfooter|catlinks|sistersitebox|"
                            r"mw-jump|noprint|metadata|hatnote|ambox|reflist-hidden|sidebar|cookie|advert|ads?-", re.I)
_DS_KEEP = {"p", "br", "hr", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "li", "dl", "dt", "dd", "table", "thead",
            "tbody", "tfoot", "tr", "td", "th", "caption", "b", "strong", "i", "em", "u", "sub", "sup", "code", "pre",
            "blockquote", "span", "div", "section", "article", "main", "figure", "figcaption", "small", "mark", "a",
            "img", "abbr", "cite", "q", "center", "font", "details", "summary"}
_DS_VOID = {"br", "hr", "img", "meta", "link", "input", "area", "base", "col", "embed", "source", "track", "wbr"}


class DsSanitizer(HTMLParser):
    """Turns a web page into plain readable HTML: no scripts, no forms, no frames, no styles from the site.
    Links and images are rewritten to go through this program (and only if the address is allowed)."""

    def __init__(self, base, link, img, guard):
        super().__init__(convert_charrefs=True)
        self.base, self.link, self.img, self.guard = base, link, img, guard
        self.out, self.title, self.text = [], "", []
        self.skip = None
        self.depth = 0
        self.in_title = False
        self.open_a = []
        self.in_h1 = False

    def _skip_class(self, attrs):
        d = dict(attrs)
        return bool(_DS_SKIP_CLASS.search((d.get("class") or "") + " " + (d.get("id") or "")))

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag == "title":
            self.in_title = True
            return
        if self.skip:
            if tag == self.skip and tag not in _DS_VOID:
                self.depth += 1
            return
        if tag in _DS_SKIP_TAGS or (tag not in _DS_VOID and self._skip_class(attrs)):
            if tag not in _DS_VOID:
                self.skip, self.depth = tag, 1
            return
        if tag not in _DS_KEEP:
            return
        d = dict(attrs)
        if tag == "a":
            href = (d.get("href") or "").strip()
            new = None
            if href.startswith("#") and len(href) > 1:
                new = href
            elif href and not href.lower().startswith(("javascript:", "data:", "mailto:", "tel:")):
                full = urllib.parse.urljoin(self.base, href)
                if self.guard.url_ok(full):
                    new = self.link(full)
            self.open_a.append(bool(new))
            if new:
                self.out.append(f'<a href="{html.escape(new, quote=True)}">')
            return
        if tag == "img":
            src = d.get("src") or d.get("data-src") or ""
            full = urllib.parse.urljoin(self.base, src) if src else ""
            try:
                host = urllib.parse.urlparse(full).hostname
            except Exception:
                host = None
            if full.startswith("http") and host and self.guard.image_host_ok(host):
                alt = html.escape(d.get("alt") or "", quote=True)
                self.out.append(f'<img src="{html.escape(self.img(full), quote=True)}" alt="{alt}" loading="lazy">')
            return
        if tag in ("td", "th"):
            extra = "".join(f' {k}="{html.escape(str(d[k]), quote=True)}"' for k in ("colspan", "rowspan")
                            if str(d.get(k, "")).isdigit())
            self.out.append(f"<{tag}{extra}>")
            return
        if tag == "h1":
            self.in_h1 = True
        self.out.append(f"<{tag}>")

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag == "title":
            self.in_title = False
            return
        if self.skip:
            if tag == self.skip:
                self.depth -= 1
                if self.depth <= 0:
                    self.skip = None
            return
        if tag not in _DS_KEEP or tag in _DS_VOID:
            return
        if tag == "a":
            if self.open_a and self.open_a.pop():
                self.out.append("</a>")
            return
        if tag == "h1":
            self.in_h1 = False
        self.out.append(f"</{tag}>")

    def handle_data(self, data):
        if self.in_title and not self.title:
            self.title = data.strip()
            return
        if self.skip:
            return
        self.out.append(html.escape(data))
        if len(" ".join(self.text)) < 1500:
            self.text.append(data.strip())

    def result(self):
        body = "".join(self.out)
        return self.title, " ".join(t for t in self.text if t)[:1500], body


DS_PAGE_CSS = ("body{font:16px/1.65 'Segoe UI',Arial,sans-serif;color:#1b1f24;background:#fff;max-width:920px;margin:0 auto;"
               "padding:18px 22px 60px}img{max-width:100%;height:auto}table{border-collapse:collapse;display:block;overflow-x:auto}"
               "td,th{border:1px solid #ccd;padding:4px 8px}a{color:#1a5fd0}pre,code{background:#f1f3f5;padding:2px 4px;"
               "overflow-x:auto}h1,h2,h3{line-height:1.25}.dsbar{background:#eef3fb;border:1px solid #c9d7ef;border-radius:8px;"
               "padding:8px 12px;margin-bottom:16px;font-size:13px;color:#33415c}")


def ds_page_html(title, body, src_url):
    host = html.escape(urllib.parse.urlparse(src_url).hostname or "")
    return ("<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'>"
            f"<style>{DS_PAGE_CSS}</style><div class=dsbar>Study view of <b>{host}</b> &middot; text and pictures only "
            "(scripts, ads and forms are removed)</div>"
            f"<h1>{html.escape(title or host)}</h1>{body}")


def ds_find_json(text, marker):
    """Returns the {...} json object that follows `marker =` in a page's source (balanced braces, string aware)."""
    i = text.find(marker)
    if i < 0:
        return None
    i = text.find("{", i)
    if i < 0:
        return None
    depth, instr, esc = 0, False, False
    for j in range(i, len(text)):
        c = text[j]
        if instr:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                instr = False
            continue
        if c == '"':
            instr = True
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(text[i:j + 1])
                except Exception:
                    return None
    return None


def _ds_walk(o, key, out):
    if isinstance(o, dict):
        for k, v in o.items():
            if k == key and isinstance(v, dict):
                out.append(v)
            else:
                _ds_walk(v, key, out)
    elif isinstance(o, list):
        for v in o:
            _ds_walk(v, key, out)


def _ds_runs(o):
    if not isinstance(o, dict):
        return ""
    if "simpleText" in o:
        return str(o["simpleText"])
    return "".join(str(r.get("text", "")) for r in o.get("runs", []) if isinstance(r, dict))


def _ds_secs(s):
    try:
        parts = [int(x) for x in str(s).split(":")]
    except Exception:
        return None
    n = 0
    for p in parts:
        n = n * 60 + p
    return n


class _DdgParser(HTMLParser):
    """DuckDuckGo html results: links are a.result__a, snippets a.result__snippet."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.items, self.cur, self.mode = [], None, None

    def handle_starttag(self, tag, attrs):
        d = dict(attrs)
        cls = d.get("class") or ""
        if tag == "a" and "result__a" in cls:
            href = d.get("href") or ""
            if href.startswith("//"):
                href = "https:" + href
            q = urllib.parse.parse_qs(urllib.parse.urlparse(href).query)
            real = q.get("uddg", [href])[0]
            self.cur = {"url": real, "title": "", "snippet": ""}
            self.items.append(self.cur)
            self.mode = "title"
        elif tag == "a" and "result__snippet" in cls and self.cur is not None:
            self.mode = "snippet"

    def handle_endtag(self, tag):
        if tag == "a":
            self.mode = None

    def handle_data(self, data):
        if self.cur is not None and self.mode:
            self.cur[self.mode] += data


class _BingParser(HTMLParser):
    """Bing results: li.b_algo > h2 > a (link) and the first <p> (snippet). Links may be bing.com/ck/a redirects."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.items, self.cur, self.mode, self.in_h2, self.li = [], None, None, False, 0

    def handle_starttag(self, tag, attrs):
        d = dict(attrs)
        if tag == "li" and "b_algo" in (d.get("class") or ""):
            self.cur = {"url": "", "title": "", "snippet": ""}
            self.items.append(self.cur)
            self.li = 1
        elif self.cur is not None:
            if tag == "h2":
                self.in_h2 = True
            elif tag == "a" and self.in_h2 and not self.cur["url"]:
                self.cur["url"] = self._real(d.get("href") or "")
                self.mode = "title"
            elif tag == "p" and not self.cur["snippet"]:
                self.mode = "snippet"

    @staticmethod
    def _real(href):
        try:
            p = urllib.parse.urlparse(href)
            if p.hostname and p.hostname.endswith("bing.com") and p.path.startswith("/ck/"):
                u = urllib.parse.parse_qs(p.query).get("u", [""])[0]
                if u.startswith("a1"):
                    u = u[2:]
                    u += "=" * (-len(u) % 4)
                    return base64.urlsafe_b64decode(u).decode("utf-8", "ignore")
        except Exception:
            pass
        return href

    def handle_endtag(self, tag):
        if tag == "h2":
            self.in_h2 = False
        if tag in ("a", "p"):
            self.mode = None

    def handle_data(self, data):
        if self.cur is not None and self.mode:
            self.cur[self.mode] += data


class DoubtWeb:
    """The study-only browser engine. All network access of Doubt Solving happens here."""

    SEARCH_HOSTS = ("html.duckduckgo.com", "duckduckgo.com", "www.bing.com", "en.wikipedia.org", "www.youtube.com")

    def __init__(self, guard, fetch=None):
        self.guard = guard
        self.fetch = fetch or ds_fetch
        self.videos = collections.OrderedDict()      # approved video id -> {"title","channel"}
        self.sug = None
        self.google_fn = None        # set by the server on Windows: Google results through a hidden browser window
        self.pages_seen = 0

    # ---- helpers
    def _search_url_ok(self, url):
        p = urllib.parse.urlparse(url)
        return p.scheme == "https" and (p.hostname or "") in self.SEARCH_HOSTS

    def _get_text(self, url, headers=None):
        _, ctype, cs, data = self.fetch(url, self._search_url_ok, max_bytes=2_500_000, headers=headers)
        return data.decode(cs or "utf-8", "replace")

    # ---- web search
    def _wiki(self, q):
        url = ("https://en.wikipedia.org/w/api.php?action=query&list=search&format=json&utf8=1&srlimit=8&srsearch="
               + urllib.parse.quote(q))
        j = json.loads(self._get_text(url, {"Accept": "application/json"}))
        out = []
        for it in (j.get("query", {}).get("search", []) or []):
            t = it.get("title", "")
            out.append({"url": "https://en.wikipedia.org/wiki/" + urllib.parse.quote(t.replace(" ", "_")),
                        "title": t, "snippet": re.sub(r"<[^>]+>", "", it.get("snippet", ""))})
        return out

    def _ddg(self, q):
        p = _DdgParser()
        p.feed(self._get_text("https://html.duckduckgo.com/html/?q=" + urllib.parse.quote(q)))
        return [i for i in p.items if i["url"]]

    def _bing(self, q):
        p = _BingParser()
        p.feed(self._get_text("https://www.bing.com/search?q=" + urllib.parse.quote(q) + "&setlang=en-IN"))
        return [i for i in p.items if i["url"]]

    BADGES = (("ncert.nic.in", "NCERT"), ("ncert.gov.in", "NCERT"), ("wikipedia.org", "Wikipedia"),
              ("khanacademy.org", "Khan Academy"), ("byjus.com", "BYJU'S"), ("vedantu.com", "Vedantu"),
              ("pw.live", "Physics Wallah"), ("physicswallah.live", "Physics Wallah"), ("nptel.ac.in", "NPTEL"),
              ("britannica.com", "Britannica"), ("openstax.org", "OpenStax"), ("libretexts.org", "LibreTexts"))

    def _gate(self, q):
        info = self.guard.analyze(q)
        if not info["ok"]:
            return None, {"blocked": True, "msg": DS_MSG, "hint": DS_HINT}
        return info, None

    def _trims(self, q):
        """Variants of the query without ONE word the program does not know ('abaalis'): search engines find nothing
        for a garbled word. Single letters are always dropped. At most 3 variants."""
        sp = ds_speller()
        toks = [t for t in q.split() if len(re.sub(r"[^a-z0-9]", "", t.lower())) > 1]
        unknown = [i for i, t in enumerate(toks) if not any(c.isdigit() for c in t)
                   and not sp.is_known(re.sub(r"[^a-z']", "", t.lower()))]
        out = []
        for i in sorted(unknown, key=lambda i: -len(toks[i]))[:3]:
            v = " ".join(t for j, t in enumerate(toks) if j != i)
            if len(toks) > 2 and v.lower() != q.lower() and v not in out:
                out.append(v)
        return out

    def search_web(self, q, _q2=None):
        info, blocked = self._gate(q)
        if blocked:
            return blocked
        q0 = info["query"]
        q = _q2 or q0
        sites = "(site:ncert.nic.in OR site:wikipedia.org OR site:khanacademy.org OR site:byjus.com OR site:vedantu.com)"
        jobs = [lambda: self._wiki(q), lambda: self._ddg(q), lambda: self._ddg(f"{q} {sites}"),
                lambda: self._bing(q)]
        if self.google_fn is not None:
            jobs.append(lambda: self.google_fn(q))
        raw, errs = [], 0
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=5) as ex:
            futs = [ex.submit(j) for j in jobs]
            for f in futs:
                try:
                    items = f.result(timeout=30)
                    for k, it in enumerate(items):
                        it["rank"] = k
                    raw.extend(items)
                except Exception:
                    errs += 1
        qt = [_ds_stem(t) for t in _ds_words(q) if t not in _DS_STOP and len(t) > 2]
        best = {}
        for it in raw:
            u = it["url"].split("#")[0]
            title = re.sub(r"\s+", " ", it["title"]).strip()
            snip = re.sub(r"\s+", " ", it["snippet"]).strip()
            if not title or not self.guard.result_ok(u, title, snip):
                continue
            host = urllib.parse.urlparse(u).hostname or ""
            a_, d_, _ = self.guard.score(f"{title} {snip}")
            tl = {_ds_stem(w) for w in _ds_words(title)}
            sl_ = {_ds_stem(w) for w in _ds_words(snip)}
            bonus = 3 if host.endswith(("ncert.nic.in", "ncert.gov.in", "nptel.ac.in")) else (
                2 if not self.guard.is_general(host) else 1)
            rel = (sum(3 for t in qt if t in tl) + sum(1 for t in qt if t in sl_ and t not in tl)
                   + min(a_, 6) * 0.5 + bonus + 2.0 / (1 + it.get("rank", 0)) + (2.5 if it.get("src") == "g" else 0))
            if u in best:
                best[u]["_s"] = max(best[u]["_s"], rel) + 1.0          # found by more than one search source
                continue
            badge = next((n for d, n in self.BADGES if host == d or host.endswith("." + d)), "")
            if it.get("src") == "g" and not badge:
                badge = "Google"
            best[u] = {"url": u, "title": title, "snippet": snip[:260], "host": host, "badge": badge, "_s": rel}
        res = sorted(best.values(), key=lambda r: -r["_s"])
        for r in res:
            r.pop("_s", None)
        out = {"blocked": False, "results": res[:12], "query": q0, "display": info["display"],
               "changed": info["changed"], "original": info["original"]}
        if not res and _q2 is None and errs < len(jobs):
            for t in self._trims(q0):
                r2 = self.search_web(q0, _q2=t)
                if r2.get("results"):
                    r2["note"] = f"Showing results for: {t}"
                    return r2
        if not res:
            out["note"] = ("No study material found for this search." if errs < len(jobs)
                           else "Search is not reachable right now. Check the internet connection.")
        return out

    # ---- videos
    def _yt(self, q, exclude=None):
        """Study videos for q (None when YouTube cannot be reached). Every kept video becomes playable."""
        url = "https://www.youtube.com/results?sp=EgIQAQ%253D%253D&search_query=" + urllib.parse.quote(q)
        try:
            text = self._get_text(url, {"Cookie": "CONSENT=PENDING+987; SOCS=CAI"})
        except Exception:
            return None
        data = ds_find_json(text, "ytInitialData")
        found = []
        _ds_walk(data, "videoRenderer", found)
        vids = []
        for v in found:
            vid = str(v.get("videoId", ""))
            if not re.fullmatch(r"[A-Za-z0-9_-]{11}", vid) or vid == exclude:
                continue
            title = _ds_runs(v.get("title"))
            chan = _ds_runs(v.get("ownerText") or v.get("longBylineText"))
            desc = _ds_runs(v.get("descriptionSnippet")) if v.get("descriptionSnippet") else ""
            if not v.get("lengthText"):
                continue                                     # live streams / premieres
            secs = _ds_secs(_ds_runs(v.get("lengthText")))
            if not self.guard.video_ok(title, chan, desc, secs):
                continue
            vids.append({"id": vid, "title": title, "channel": chan, "length": _ds_runs(v.get("lengthText")),
                         "views": _ds_runs(v.get("viewCountText")), "trusted": self.guard.channel_trusted(chan)})
        vids.sort(key=lambda x: not x["trusted"])
        vids = vids[:12]
        for v in vids:
            self.videos[v["id"]] = {"title": v["title"], "channel": v["channel"]}
            self.videos.move_to_end(v["id"])
        while len(self.videos) > 400:
            self.videos.popitem(last=False)
        return vids

    def search_videos(self, q):
        info, blocked = self._gate(q)
        if blocked:
            return blocked
        q = info["query"]
        vids = self._yt(q)
        if vids == []:
            for t in self._trims(q):
                vids = self._yt(t)
                if vids:
                    break
        out = {"blocked": False, "videos": vids or [], "query": q, "display": info["display"],
               "changed": info["changed"], "original": info["original"]}
        if vids is None:
            out["note"] = "Video search is not reachable right now."
        elif not vids:
            out["note"] = "No study videos found for this search."
        return out

    def related(self, vid):
        """More study videos about the video being watched - found and filtered here, not YouTube's own suggestions."""
        meta = self.videos.get(vid)
        if not meta:
            return {"videos": []}
        q = " ".join(re.split(r"[|\-\u2013\u2014:(\[#]", meta["title"])[0].split()[:8]).strip()
        if len(q) < 4:
            return {"videos": []}
        return {"videos": (self._yt(q, exclude=vid) or [])[:8]}

    def suggest(self, q, history=()):
        if self.sug is None:
            self.sug = DsSuggest()
        return {"items": self.sug.suggest(q, list(history))}

    def video_ok(self, vid):
        return vid in self.videos

    # ---- pages and pictures
    def page(self, url, link, img):
        """-> ("html", html) | ("pdf", (bytes, filename)) | ("blocked", message)"""
        if not self.guard.url_ok(url):
            return "blocked", DS_MSG
        try:
            final, ctype, cs, data = self.fetch(url, self.guard.url_ok, max_bytes=60_000_000)
        except DsBlocked:
            return "blocked", DS_MSG
        except Exception as e:
            return "error", f"Could not open this page ({type(e).__name__})."
        host = urllib.parse.urlparse(final).hostname
        if ctype == "application/pdf" or final.lower().split("?")[0].endswith(".pdf"):
            return "pdf", (data, os.path.basename(urllib.parse.urlparse(final).path) or "document.pdf")
        if ctype not in ("text/html", "application/xhtml+xml"):
            return "blocked", DS_MSG
        sp = DsSanitizer(final, link, img, self.guard)
        sp.feed(data.decode(cs or "utf-8", "replace"))
        title, text, body = sp.result()
        if not self.guard.page_ok(host, title, text):
            return "blocked", DS_MSG
        return "html", ds_page_html(title, body, final)

    def image(self, url):
        p = urllib.parse.urlparse(url)
        if p.scheme not in ("https", "http") or not p.hostname or not self.guard.image_host_ok(p.hostname):
            raise DsBlocked(url)
        if p.hostname == "i.ytimg.com" and not re.match(r"^/vi(_webp)?/([A-Za-z0-9_-]{11})/", p.path):
            raise DsBlocked(url)
        if p.hostname == "i.ytimg.com":
            m = re.match(r"^/vi(?:_webp)?/([A-Za-z0-9_-]{11})/", p.path)
            if not self.video_ok(m.group(1)):
                raise DsBlocked(url)
        ok = lambda u: (urllib.parse.urlparse(u).scheme in ("https", "http")
                        and self.guard.image_host_ok(urllib.parse.urlparse(u).hostname or ""))
        _, ctype, _, data = self.fetch(url, ok, max_bytes=4_000_000, accept="image/*")
        if not ctype.startswith("image/"):
            raise DsBlocked("not an image")
        return ctype, data




DS_HTML = r"""<!doctype html><html><head><meta charset="utf-8"><title>Doubt Solving</title>
<style>
*{box-sizing:border-box}html,body{height:100%;margin:0}
body{background:#0e1117;color:#e6edf3;font:14px 'Segoe UI',Arial,sans-serif;display:flex;flex-direction:column}
#top{display:flex;gap:10px;align-items:center;padding:10px 14px;background:#161b22;border-bottom:1px solid #30363d;position:relative}
#top b{font-size:15px;letter-spacing:.5px;color:#d29922;white-space:nowrap}#top .tag{font-size:11px;color:#8b949e;border:1px solid #30363d;border-radius:999px;padding:2px 8px;white-space:nowrap}
#qwrap{flex:1;position:relative}
#q{width:100%;background:#0d1117;border:1px solid #30363d;color:#e6edf3;border-radius:8px;padding:9px 34px 9px 12px;font-size:14px;outline:none}
#q:focus{border-color:#4f8cff}#clr{position:absolute;right:4px;top:4px;background:none;border:0;color:#8b949e;font-size:18px;padding:2px 8px;display:none}
button{background:#21262d;color:#e6edf3;border:1px solid #30363d;border-radius:8px;padding:8px 14px;cursor:pointer;font-size:13px}
button:hover{background:#30363d}button.go{background:#4f8cff;border-color:#4f8cff;color:#fff}button.exit{background:#da3633;border-color:#da3633;color:#fff}
#dd{display:none;position:absolute;left:0;right:0;top:100%;margin-top:4px;background:#161b22;border:1px solid #30363d;border-radius:10px;z-index:20;max-height:360px;overflow:auto;box-shadow:0 8px 24px #0008}
.sg{padding:8px 12px;display:flex;gap:10px;align-items:center;cursor:pointer}.sg:hover,.sg.on{background:#1f2a3d}
.sg .k{font-size:10px;text-transform:uppercase;letter-spacing:.4px;color:#8b949e;border:1px solid #30363d;border-radius:5px;padding:1px 6px;min-width:62px;text-align:center}
.sg .k.fix{color:#d29922;border-color:#d29922}.sg .k.ncert{color:#3fb950;border-color:#3fb950}.sg .k.history{color:#58a6ff;border-color:#58a6ff}
#tabs{display:flex;gap:6px;padding:8px 14px 0;align-items:center}#tabs button{border-radius:8px 8px 0 0}#tabs button.on{background:#4f8cff;border-color:#4f8cff;color:#fff}
#busy{display:none;width:16px;height:16px;border:2px solid #30363d;border-top-color:#4f8cff;border-radius:50%;animation:sp .7s linear infinite;margin-left:8px}@keyframes sp{to{transform:rotate(360deg)}}
#fix{display:none;margin:8px 14px 0;color:#c9d1d9}#fix b{color:#e6edf3}#fix i{color:#8b949e}
#msg{display:none;margin:10px 14px 0;padding:10px 14px;border-radius:8px;background:#3d1f1f;border:1px solid #da3633;color:#ffb4ae}#msg .hint{color:#e6b4ae;font-size:12px;margin-top:4px}
#body{flex:1;display:flex;min-height:0;margin-top:8px}
#list{width:400px;min-width:300px;overflow:auto;border-right:1px solid #30363d;padding:8px 10px}
#view{flex:1;position:relative;min-width:0;background:#0b0d14;display:flex;flex-direction:column}
#pf{border:0;width:100%;flex:1;display:none;background:#fff}
#player{display:none;flex:1;flex-direction:column;min-height:0}#pbox{flex:1;position:relative;background:#000;min-height:0}#pbox iframe{border:0;width:100%;height:100%;display:block}
#cover{display:none;position:absolute;left:0;top:0;right:0;bottom:0;background:#0b0d14;color:#c9d1d9;align-items:center;justify-content:center;flex-direction:column;gap:10px;text-align:center;padding:20px}
#rel{height:128px;overflow-x:auto;display:flex;gap:10px;padding:8px 10px;border-top:1px solid #30363d;background:#0e1117}
#rel .rc{width:170px;flex:none;cursor:pointer;font-size:11px}#rel img{width:170px;height:96px;object-fit:cover;border-radius:6px;background:#0d1117;display:block}
#rel .rt{overflow:hidden;white-space:nowrap;text-overflow:ellipsis;margin-top:2px}#rlab{padding:4px 10px 0;font-size:11px;color:#8b949e;background:#0e1117}
.it{padding:10px;border:1px solid #30363d;border-radius:10px;margin-bottom:8px;cursor:pointer;background:#161b22}.it:hover{border-color:#4f8cff}
.it .t{font-weight:600;margin-bottom:3px}.it .s{font-size:12px;color:#8b949e}.it .h{font-size:11px;color:#58a6ff;margin-top:4px}
.badge{display:inline-block;font-size:10px;border:1px solid #3fb950;color:#3fb950;border-radius:5px;padding:0 5px;margin-left:6px}
.vi{display:flex;gap:10px}.vi img{width:128px;height:72px;object-fit:cover;border-radius:6px;background:#0d1117;flex:none}
.empty{color:#8b949e;padding:14px 6px;line-height:1.7}.empty code{background:#161b22;padding:1px 6px;border-radius:5px}
.chip{display:inline-block;background:#161b22;border:1px solid #30363d;border-radius:999px;padding:4px 11px;margin:3px 4px 3px 0;cursor:pointer;font-size:12px}.chip:hover{border-color:#4f8cff}
.note{padding:10px;color:#8b949e}#foot{font-size:11px;color:#6e7681;padding:6px 14px;border-top:1px solid #30363d}.trust{color:#3fb950;font-size:11px}
</style></head><body>
<div id="top"><b>DOUBT SOLVING</b><span class="tag">study-only</span>
 <div id="qwrap"><input id="q" placeholder="Ask an academic question, e.g. Explain electromagnetic induction" autocomplete="off" spellcheck="false"><button id="clr" title="Clear">&times;</button><div id="dd"></div></div>
 <button class="go" id="go">Search</button><span id="busy"></span><button class="exit" id="exit">Exit Doubt Solving</button></div>
<div id="fix"></div><div id="msg"></div>
<div id="tabs"><button id="tw" class="on">Web results <span id="cw"></span></button><button id="tv">Videos <span id="cv"></span></button><span id="aib" style="margin-left:auto"><span style="color:#8b949e;font-size:12px">AI helper:</span> <button id="aic">Claude</button> <button id="aig">ChatGPT</button> <button id="chb">Google search</button></span></div>
<div id="body"><div id="list"></div>
 <div id="view"><iframe id="pf" sandbox="" referrerpolicy="no-referrer"></iframe>
  <div id="player"><div id="pbox"><div id="cover"><div style="font-size:16px">Video finished</div><div>Search another doubt, or pick a video from the list.</div></div></div>
   <div id="rlab">Related study videos</div><div id="rel"></div></div></div></div>
<div id="foot">Only study material is available here. Pages are shown as clean text and pictures; videos come from approved study searches only. Spelling help works inside the app.</div>
<script>
var K=new URLSearchParams(location.search).get('k')||'';
function $(i){return document.getElementById(i);}
function enc(s){return encodeURIComponent(s);}
function api(p,qs){return fetch(p+'?k='+enc(K)+(qs?'&'+qs:'')).then(function(r){return r.json();});}
function esc(s){var d=document.createElement('div');d.textContent=s==null?'':String(s);return d.innerHTML;}
var tab='web',data={web:null,vid:null},cur=null,pf=null,heard=false,sug=[],sel=-1,dt=null,runId=0,sugId=0;
var KIND={fix:'Did you mean',topic:'Topic',ncert:'NCERT',question:'Question',related:'Related',history:'Recent'};
function showMsg(t,h){var m=$('msg');m.innerHTML=t?esc(t)+(h?'<div class="hint">'+esc(h)+'</div>':''):'';m.style.display=t?'block':'none';}
function busy(on){$('busy').style.display=on?'inline-block':'none';}
function thumb(id){return '/ds/img?k='+enc(K)+'&u='+enc('https://i.ytimg.com/vi/'+id+'/mqdefault.jpg');}
function openAi(w){api('/ds/ai','which='+w).then(function(r){if(!r||!r.ok)showMsg('The AI helper is off.','Switch it on in the main window: Doubt Solving sites, between sessions.');});}
function openChrome(){var q=$('q').value.trim();if(!q){showMsg('Type your question first.','');return;}
 api('/ds/chrome','q='+enc(q)).then(function(r){if(!r)return;if(r.blocked){showMsg(r.msg,r.hint);return;}if(!r.ok){showMsg(r.msg||'Could not open Google.','');return;}showMsg('Opening Google for: '+r.query,'');setTimeout(function(){showMsg('','');},4000);});}
$('chb').onclick=openChrome;
$('aic').onclick=function(){openAi('claude');};$('aig').onclick=function(){openAi('chatgpt');};
api('/ds/aiinfo').then(function(r){if(!r)return;
 $('aic').style.opacity=$('aig').style.opacity=r.on?'':'.5';$('chb').style.opacity=r.chrome?'':'.5';}).catch(function(){});
/* ---- suggestions */
function hideDd(){$('dd').style.display='none';sel=-1;}
function drawDd(){
 var dd=$('dd');if(!sug.length){hideDd();return;}var h='';
 sug.forEach(function(s,i){h+='<div class="sg'+(i===sel?' on':'')+'" data-i="'+i+'"><span class="k '+esc(s.kind)+'">'+esc(KIND[s.kind]||s.kind)+'</span><span>'+esc(s.text)+'</span></div>';});
 dd.innerHTML=h;dd.style.display='block';
 Array.prototype.forEach.call(dd.querySelectorAll('.sg'),function(el){el.onmousedown=function(e){if(e.preventDefault)e.preventDefault();run(sug[+el.dataset.i].text);};});
}
function askSug(){
 var q=$('q').value;$('clr').style.display=q?'block':'none';var id=++sugId;
 api('/ds/suggest','q='+enc(q)).then(function(r){if(id!==sugId)return;sug=r.items||[];sel=-1;drawDd();}).catch(function(){});
}
/* ---- search */
function counts(){$('cw').textContent=data.web&&data.web.results?'('+data.web.results.length+')':'';$('cv').textContent=data.vid&&data.vid.videos?'('+data.vid.videos.length+')':'';}
function setTab(t){tab=t;$('tw').className=t==='web'?'on':'';$('tv').className=t==='vid'?'on':'';renderList();}
function homeList(){
 var l=$('list');l.innerHTML='<div class="empty"><b>What you can ask here</b><br>Concepts, derivations, numericals, NCERT lines and chapters, definitions, formulas. Spelling mistakes are fine.<br><br>Try: <code>newtons laws of moton</code> &nbsp; <code>diffrentiation</code> &nbsp; <code>Class 11 Chemistry Chapter 2</code></div><div id="hist"></div>';
 api('/ds/hist').then(function(r){var it=r.items||[];if(!it.length)return;var h='<div class="empty"><b>Recent study searches</b> <a href="#" id="hclr" style="color:#58a6ff;font-size:12px">clear</a></div>';
  it.forEach(function(x,i){h+='<span class="chip" data-i="'+i+'">'+esc(x)+'</span>';});$('hist').innerHTML=h;
  Array.prototype.forEach.call($('hist').querySelectorAll('.chip'),function(el){el.onclick=function(){run(it[+el.dataset.i]);};});
  $('hclr').onclick=function(e){if(e.preventDefault)e.preventDefault();api('/ds/histclear').then(function(){$('hist').innerHTML='';});};}).catch(function(){});
}
function renderList(){
 var l=$('list'),h='',d=tab==='web'?data.web:data.vid;
 if(!d){homeList();return;}
 if(tab==='web'){(d.results||[]).forEach(function(x,i){h+='<div class="it" data-i="'+i+'"><div class="t">'+esc(x.title)+(x.badge?'<span class="badge">'+esc(x.badge)+'</span>':'')+'</div><div class="s">'+esc(x.snippet)+'</div><div class="h">'+esc(x.host)+'</div></div>';});}
 else{(d.videos||[]).forEach(function(v,i){h+='<div class="it vi" data-i="'+i+'"><img src="'+thumb(v.id)+'" alt=""><div><div class="t">'+esc(v.title)+'</div><div class="s">'+esc(v.channel)+' &middot; '+esc(v.length)+(v.views?' &middot; '+esc(v.views):'')+'</div>'+(v.trusted?'<div class="trust">trusted study channel</div>':'')+'</div></div>';});}
 if(!h)h='<div class="note">'+esc(d.note||'Nothing found.')+'</div>';
 l.innerHTML=h;
 Array.prototype.forEach.call(l.querySelectorAll('.it'),function(el){el.onclick=function(){var i=+el.dataset.i;if(tab==='web')showFrame(d.results[i].url);else playVideo(d.videos[i]);};});
}
function run(q){
 if(q!=null)$('q').value=q;q=$('q').value.trim();if(!q)return;hideDd();showMsg('');$('fix').style.display='none';$('clr').style.display='block';
 var id=++runId;busy(true);stopVideo();$('pf').style.display='none';$('player').style.display='none';$('list').innerHTML='<div class="note">Searching...</div>';
 Promise.all([api('/ds/search','q='+enc(q)),api('/ds/yt','q='+enc(q))]).then(function(r){
  if(id!==runId)return;busy(false);var w=r[0],v=r[1];
  if(w.blocked&&v.blocked){data={web:null,vid:null};counts();$('list').innerHTML='';showMsg(w.msg,w.hint);return;}
  data={web:w,vid:v};counts();var s=w.blocked?v:w;
  if(s.changed){$('fix').innerHTML='Showing results for <b>'+esc(s.display)+'</b> <i>(you typed: '+esc(s.original)+')</i>';$('fix').style.display='block';}
  renderList();
 }).catch(function(){if(id!==runId)return;busy(false);$('list').innerHTML='';showMsg('Could not search right now.');});
}
/* ---- viewing */
function showFrame(url){stopVideo();$('player').style.display='none';var f=$('pf');f.style.display='block';f.src='/ds/page?k='+enc(K)+'&u='+enc(url);}
function stopVideo(){if(pf){pf.remove();pf=null;}cur=null;$('cover').style.display='none';}
function loadRelated(id){
 $('rel').innerHTML='';
 api('/ds/related','v='+enc(id)).then(function(r){var vs=r.videos||[];if(cur!==id)return;var h='';
  vs.forEach(function(v,i){h+='<div class="rc" data-i="'+i+'"><img src="'+thumb(v.id)+'" alt=""><div class="rt">'+esc(v.title)+'</div></div>';});
  $('rel').innerHTML=h||'<div class="note">No related study videos.</div>';
  Array.prototype.forEach.call($('rel').querySelectorAll('.rc'),function(el){el.onclick=function(){playVideo(vs[+el.dataset.i]);};});}).catch(function(){});
}
function playVideo(v){
 var f=$('pf');f.style.display='none';f.src='about:blank';$('player').style.display='flex';stopVideo();cur=v.id;heard=false;
 pf=document.createElement('iframe');pf.setAttribute('sandbox','allow-scripts allow-same-origin allow-presentation');
 pf.setAttribute('allow','autoplay; fullscreen; encrypted-media');pf.allowFullscreen=true;
 pf.src='https://www.youtube-nocookie.com/embed/'+v.id+'?rel=0&modestbranding=1&iv_load_policy=3&playsinline=1&autoplay=1&enablejsapi=1&origin='+enc(location.origin);
 pf.onload=function(){listen();};$('pbox').appendChild(pf);loadRelated(v.id);
}
function listen(){try{if(pf&&pf.contentWindow)pf.contentWindow.postMessage(JSON.stringify({event:'listening',id:1,channel:'widget'}),'*');}catch(e){}}
setInterval(function(){if(pf&&!heard)listen();},700);
window.addEventListener('message',function(ev){
 if(!pf||ev.source!==pf.contentWindow)return;var d;try{d=JSON.parse(ev.data);}catch(e){return;}
 heard=true;var info=d.info||{};var vid=info.videoData&&info.videoData.video_id;
 if(vid&&cur&&vid!==cur){api('/ds/vcheck','v='+enc(vid)).then(function(r){
   if(r.ok){cur=vid;}else{pf.contentWindow.postMessage(JSON.stringify({event:'command',func:'loadVideoById',args:[cur]}),'*');showMsg('Only videos from your study search can play here.');}});}
 if(info.playerState===0){$('cover').style.display='flex';}
 if(info.playerState===1||info.playerState===3){$('cover').style.display='none';}
});
/* ---- wiring */
function clearAll(){$('q').value='';$('clr').style.display='none';runId++;busy(false);showMsg('');$('fix').style.display='none';data={web:null,vid:null};counts();stopVideo();$('pf').style.display='none';$('player').style.display='none';hideDd();homeList();}
$('go').onclick=function(){run();};$('clr').onclick=clearAll;
$('q').addEventListener('input',function(){clearTimeout(dt);dt=setTimeout(askSug,60);});
$('q').addEventListener('focus',askSug);
$('q').addEventListener('keydown',function(e){
 if(e.key==='ArrowDown'&&sug.length){sel=(sel+1)%sug.length;drawDd();if(e.preventDefault)e.preventDefault();}
 else if(e.key==='ArrowUp'&&sug.length){sel=sel<=0?sug.length-1:sel-1;drawDd();if(e.preventDefault)e.preventDefault();}
 else if(e.key==='Enter'){if(sel>=0&&sug[sel])run(sug[sel].text);else run();}
 else if(e.key==='Escape'){hideDd();}
});
document.addEventListener('click',function(e){if(!e.target||!e.target.closest||!e.target.closest('#qwrap'))hideDd();});
$('tw').onclick=function(){setTab('web');};$('tv').onclick=function(){setTab('vid');};
$('exit').onclick=function(){stopVideo();if(parent&&parent.closeDs)parent.closeDs();};
homeList();$('q').focus();
</script></body></html>"""


def parse_ds_lines(text, kind):
    """Lines typed in the 'allowed sites' editor -> clean list. Domains: bare host names only."""
    out = []
    for line in (text or "").splitlines():
        s = line.strip().lower()
        if not s:
            continue
        if kind == "domains":
            s = re.sub(r"^[a-z]+://", "", s).split("/")[0].split("?")[0].lstrip(".")
            if s.startswith("www."):
                s = s[4:]
            if not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", s):
                continue
        if s not in out:
            out.append(s)
    return out


class LectureServer:
    """Tiny local server (127.0.0.1 only): serves the study-room page, renders PDF pages,
    saves PDF edits, and receives doubts / commands from the page."""

    def __init__(self, app):
        self.app = app
        self.store = PdfStore()
        self.ds = None                      # Doubt Solving engine (created when the student opens it)
        self.ds_on = False
        self.token = secrets.token_urlsafe(12)
        srv = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _parse(self):
                q = urllib.parse.urlparse(self.path)
                qs = urllib.parse.parse_qs(q.query)
                return q.path, qs.get("k", [""])[0] == srv.token, qs

            def _send_bytes(self, code, data, ctype, extra=None):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                for hk, hv in (extra or {}).items():
                    self.send_header(hk, hv)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                try:
                    self.wfile.write(data)
                except Exception:
                    pass

            def _json(self, obj, code=200):
                self._send_bytes(code, json.dumps(obj).encode("utf-8"), "application/json; charset=utf-8")

            def _pdf_path(self, i):
                return srv.app.pdf_list[int(i)]

            def _ds_page(self, text, code=200):
                self._send_bytes(code, text.encode("utf-8"), "text/html; charset=utf-8", {
                    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; img-src 'self'; "
                                               "form-action 'none'; base-uri 'none'"})

            def _ds_get(self, path, qs):
                """Doubt Solving: only in Tapasya and only after the student opened it from the room."""
                a = srv.app
                if not (a.lock_enabled() and srv.ds_on and srv.ds is not None):
                    return self._ds_page(f"<p style='font:15px sans-serif'>{html.escape(DS_MSG)}</p>", 403)
                tok = urllib.parse.quote(srv.token, safe="")
                first = lambda k: (qs.get(k, [""])[0] or "")
                if path == "/ds":
                    return self._send_bytes(200, DS_HTML.encode("utf-8"), "text/html; charset=utf-8", {
                        "Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                                                   "script-src 'self' 'unsafe-inline'; img-src 'self' data:; "
                                                   "connect-src 'self'; frame-src 'self' https://www.youtube-nocookie.com; "
                                                   "form-action 'none'; base-uri 'none'"})
                if path == "/ds/search":
                    r = srv.ds.search_web(first("q"))
                    if not r.get("blocked") and r.get("results"):
                        a.q_cmds.put(("dshist", r["display"]))
                    return self._json(r)
                if path == "/ds/suggest":
                    return self._json(srv.ds.suggest(first("q"), a.data["settings"].get("ds_hist", [])))
                if path == "/ds/related":
                    return self._json(srv.ds.related(first("v")))
                if path == "/ds/hist":
                    return self._json({"items": list(a.data["settings"].get("ds_hist", []))[:12]})
                if path == "/ds/aiinfo":
                    return self._json({"on": bool(a.data["settings"].get("ai")), "chrome": bool(a.data["settings"].get("chrome"))})
                if path == "/ds/chrome":
                    st = a.data["settings"]
                    if not st.get("chrome"):
                        return self._json({"ok": False, "msg": "The Google button is off. Switch it on in the main window: Doubt Solving sites, between sessions."})
                    info, blocked = srv.ds._gate(first("q"))
                    if blocked:
                        return self._json(blocked)
                    a.q_cmds.put(("chrome", "https://www.google.com/search?q=" + urllib.parse.quote(info["query"])))
                    return self._json({"ok": True, "query": info["display"]})
                if path == "/ds/ai":
                    w = first("which")
                    if not a.data["settings"].get("ai") or w not in AI_SITES:
                        return self._json({"ok": False})
                    a.q_cmds.put(("aiopen", w))
                    return self._json({"ok": True})
                if path == "/ds/histclear":
                    a.q_cmds.put(("dshistclear",))
                    return self._json({"ok": True})
                if path == "/ds/yt":
                    return self._json(srv.ds.search_videos(first("q")))
                if path == "/ds/vcheck":
                    return self._json({"ok": srv.ds.video_ok(first("v"))})
                if path == "/ds/img":
                    try:
                        ctype, data = srv.ds.image(first("u"))
                    except Exception:
                        return self._json({}, 404)
                    return self._send_bytes(200, data, ctype, {"Content-Security-Policy": "default-src 'none'; sandbox"})
                if path == "/ds/page":
                    link = lambda u: f"/ds/page?k={tok}&u=" + urllib.parse.quote(u, safe="")
                    img = lambda u: f"/ds/img?k={tok}&u=" + urllib.parse.quote(u, safe="")
                    kind, val = srv.ds.page(first("u"), link, img)
                    if kind == "html":
                        return self._ds_page(val)
                    if kind == "pdf":
                        data, name = val
                        got = a.save_ds_pdf(data, name)
                        msg = ("This PDF was opened in your PDF reader. Close Doubt Solving to read it."
                               if got else "This PDF could not be opened.")
                        return self._ds_page(f"<p style='font:16px sans-serif;padding:24px'>{html.escape(msg)}</p>")
                    return self._ds_page(f"<p style='font:16px sans-serif;padding:24px'>{html.escape(val)}</p>")
                self._json({}, 404)

            def do_GET(self):
                path, ok, qs = self._parse()
                if not ok:
                    return self._json({}, 403)
                try:
                    if path == "/":
                        return self._send_bytes(200, ROOM_HTML.encode("utf-8"), "text/html; charset=utf-8")
                    if path.startswith("/ds"):
                        return self._ds_get(path, qs)
                    if path == "/state":
                        return self._json(srv.app.lecture_state())
                    m = re.fullmatch(r"/pdfinfo/(\d+)", path)
                    if m:
                        return self._json(srv.store.info(self._pdf_path(m.group(1))))
                    m = re.fullmatch(r"/page/(\d+)/(\d+)", path)
                    if m:
                        w = int(qs.get("w", ["1000"])[0])
                        data, ctype = srv.store.render(self._pdf_path(m.group(1)), int(m.group(2)), w)
                        return self._send_bytes(200, data, ctype)
                    m = re.fullmatch(r"/search/(\d+)", path)
                    if m:
                        q = qs.get("q", [""])[0]
                        return self._json(srv.store.search(self._pdf_path(m.group(1)), q) if q else {"hits": []})
                    m = re.fullmatch(r"/words/(\d+)/(\d+)", path)
                    if m:
                        return self._json(srv.store.words(self._pdf_path(m.group(1)), int(m.group(2))))
                    m = re.fullmatch(r"/annots/(\d+)/(\d+)", path)
                    if m:
                        return self._json(srv.store.annots(self._pdf_path(m.group(1)), int(m.group(2))))
                    if path == "/fonts":
                        return self._json(system_fonts())
                except Exception as e:
                    return self._json({"error": str(e)}, 500)
                self._json({}, 404)

            def do_POST(self):
                path, ok, qs = self._parse()
                if not ok:
                    return self._json({}, 403)
                try:
                    n = int(self.headers.get("Content-Length", 0) or 0)
                    body = json.loads(self.rfile.read(n) or b"{}")
                except Exception:
                    body = {}
                a = srv.app
                try:
                    if path == "/doubt":
                        a.q_doubts.put(body)
                    elif path == "/pos":
                        a.set_lec_pos(body.get("v"), body.get("t", 0) or 0)
                    elif path == "/yterr":
                        a.q_cmds.put(("yterr", body.get("code")))
                    elif path == "/vdone":
                        a.q_cmds.put(("lec", "vdone", body.get("v")))
                    elif path == "/queue_add":
                        a.q_cmds.put(("lec", "qadd", body.get("url")))
                    elif path == "/queue_del":
                        a.q_cmds.put(("lec", "qdel", body.get("id")))
                    elif path == "/pause":
                        a.q_cmds.put(("pause", "break") if body.get("kind") == "break" else "pause")
                    elif path == "/resume":
                        a.q_cmds.put("resume")
                    elif path == "/audio":
                        a.q_cmds.put(("audio", body.get("cmd"), body.get("v")))
                    elif path == "/extend":
                        a.q_cmds.put(("extend", body.get("minutes")))
                    elif path == "/study_exit":
                        a.q_cmds.put(("studyexit",))
                    elif path == "/start_break":
                        a.q_cmds.put(("startbreak",))
                    elif path == "/planner":
                        a.q_cmds.put(("planner",))
                    elif path == "/to_self":
                        a.q_cmds.put(("toself",))
                    elif path == "/speed":
                        a.q_cmds.put(("speed", body.get("v")))
                    elif path == "/invert":
                        a.q_cmds.put(("invert", bool(body.get("on"))))
                    elif path == "/ds_open":
                        if not a.lock_enabled():
                            return self._json({"ok": False})
                        cfg = a.data["settings"].get("ds", {})
                        srv.ds = DoubtWeb(StudyGuard(cfg.get("domains") or None, cfg.get("channels") or None))
                        srv.ds_on = True
                        srv.ds.google_fn = ds_google if IS_WIN else None
                        return self._json({"ok": True, "ai": bool(a.data["settings"].get("ai"))})
                    elif path == "/ds_close":
                        srv.ds_on = False
                        srv.ds = None
                        a.q_cmds.put(("dsleft",))
                    elif path == "/ds_ack":
                        a.q_cmds.put(("dsack",))
                    elif path == "/pdf_pick":
                        return self._json({"index": a.pick_pdf_external()})
                    elif path == "/pdf_pos":
                        a.q_cmds.put(("pdfpos", body.get("i"), body.get("page", 0), body.get("zoom", 1)))
                    elif path == "/keys":
                        a.q_cmds.put(("keys", body.get("keys")))
                    elif path == "/layout":
                        a.q_cmds.put(("layout", body.get("split"), body.get("swap")))
                    elif path == "/annot":
                        return self._json(srv.store.add(self._pdf_path(body["doc"]), int(body["page"]), body))
                    elif path == "/undo":
                        return self._json(srv.store.undo(self._pdf_path(body["doc"])))
                    elif path == "/redo":
                        return self._json(srv.store.redo(self._pdf_path(body["doc"])))
                    elif path == "/obj_dup":
                        return self._json(srv.store.obj_dup(self._pdf_path(body["doc"]), int(body["page"]), body))
                    elif path == "/annot_del":
                        return self._json(srv.store.delete(self._pdf_path(body["doc"]), int(body["page"]),
                                                           body["xref"]))
                    elif path == "/save":
                        return self._json(srv.store.save(self._pdf_path(body["doc"])))
                    elif path == "/obj_add":
                        return self._json(srv.store.obj_add(self._pdf_path(body["doc"]), int(body["page"]), body))
                    elif path == "/obj_set":
                        return self._json(srv.store.obj_set(self._pdf_path(body["doc"]), int(body["page"]), body))
                    elif path == "/page_insert":
                        return self._json(srv.store.page_insert(self._pdf_path(body["doc"]), body.get("at", -1),
                                                                body["width"], body["height"], body.get("count", 1)))
                    elif path == "/page_delete":
                        return self._json(srv.store.page_delete(self._pdf_path(body["doc"]), int(body["page"])))
                    elif path == "/page_resize":
                        return self._json(srv.store.page_resize(self._pdf_path(body["doc"]), int(body["page"]),
                                                                body["width"], body["height"]))
                except Exception as e:
                    return self._json({"error": str(e)})
                self._json({})

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def url(self, path="/"):
        return f"http://127.0.0.1:{self.port}{path}?k={self.token}"


AI_BAR_JS = """(function(){if(document.getElementById('slai'))return;var b=document.createElement('div');b.id='slai';
b.style.cssText='position:fixed;z-index:2147483647;top:8px;left:50%;transform:translateX(-50%);background:#0b0d14;color:#fff;border:1px solid #4f8cff;border-radius:10px;padding:6px 10px;font:13px Segoe UI,sans-serif;display:flex;gap:10px;align-items:center;opacity:.92';
b.innerHTML='<span>Study window</span>';var x=document.createElement('button');x.textContent='Back to study';
x.style.cssText='background:#4f8cff;color:#fff;border:0;border-radius:7px;padding:5px 12px;cursor:pointer;font:13px Segoe UI,sans-serif';
x.onclick=function(){try{window.pywebview.api.close();}catch(e){}};b.appendChild(x);document.documentElement.appendChild(b);})();"""


GJS = """(function(){try{var out=[],seen={};
document.querySelectorAll('a h3').forEach(function(h){var a=h.closest('a');if(!a)return;var u=a.href||'';
var m=u.match(/[?&]q=(https?[^&]+)/);if(u.indexOf('google.')>-1&&m)u=decodeURIComponent(m[1]);
if(!/^https?:/.test(u)||/^https?:\\/\\/[^\\/]*google\\./.test(u)||seen[u])return;seen[u]=1;
var box=a.closest('div.g,div.tF2Cxc,div[data-hveid]')||(a.parentElement&&a.parentElement.parentElement&&a.parentElement.parentElement.parentElement);
var sn=box?box.querySelector('div[data-sncf],.VwiC3b,div.IsZvec,span.aCOpRe'):null;
out.push({title:h.innerText||'',url:u,snippet:sn?(sn.innerText||''):''});});return JSON.stringify(out);}catch(e){return '[]';}})()"""
GJS_CONSENT = """(function(){var b=[].slice.call(document.querySelectorAll('button,input[type=submit]')).filter(function(x){
return /accept all|i agree|agree|accept/i.test((x.innerText||x.value||''));})[0];if(b){b.click();return 'clicked';}return '';})()"""


def run_gsearch(q, outfile):
    """Separate process: asks Google for the results in a hidden Edge WebView2 window (a real browser, so Google answers
    normally) and writes [{title,url,snippet}] to outfile. No Chrome, no login, no API key."""
    result = []
    try:
        import webview
        win = webview.create_window("search", "https://www.google.com/search?hl=en&gl=in&num=10&pws=0&q=" + urllib.parse.quote(q),
                                    hidden=True, width=1000, height=800)

        def work():
            nonlocal result
            time.sleep(1.5)
            for _ in range(14):
                try:
                    r = win.evaluate_js(GJS)
                    got = json.loads(r) if r else []
                except Exception:
                    got = []
                if got:
                    result = got
                    break
                try:
                    win.evaluate_js(GJS_CONSENT)
                except Exception:
                    pass
                time.sleep(1)
            try:
                win.destroy()
            except Exception:
                pass
        webview.start(work, gui="edgechromium" if IS_WIN else None)
    except Exception as e:
        ds_log(f"google search error: {e}")
    try:
        with open(outfile, "w", encoding="utf-8") as f:
            json.dump(result, f)
    except Exception:
        pass


def ds_google(q):
    """Google results through the hidden window above (Windows). [] when anything goes wrong."""
    if not IS_WIN:
        return []
    out = os.path.join(tempfile.gettempdir(), f"sl_g_{secrets.token_hex(6)}.json")
    cmd = [sys.executable]
    if not getattr(sys, "frozen", False):
        cmd.append(os.path.abspath(__file__))
    cmd += ["--gsearch", out, q]
    try:
        subprocess.run(cmd, timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        with open(out, encoding="utf-8") as f:
            data = json.load(f)
        return [{"title": str(x.get("title", "")), "url": str(x.get("url", "")), "snippet": str(x.get("snippet", "")), "src": "g"}
                for x in data if isinstance(x, dict) and str(x.get("url", "")).startswith("http")][:10]
    except Exception as e:
        ds_log(f"google search failed: {e}")
        return []
    finally:
        try:
            os.remove(out)
        except Exception:
            pass


ZOOM_STEPS = (0.5, 0.67, 0.75, 0.8, 0.9, 1.0, 1.1, 1.25, 1.5, 1.75, 2.0, 2.5, 3.0)
ZOOM_JS = """(function(){if(window.__slz)return;window.__slz=1;function z(d){try{window.pywebview.api.zoom(d);}catch(e){}}
window.addEventListener('keydown',function(e){if(!(e.ctrlKey||e.metaKey)||e.altKey)return;var k=e.key;
if(k==='+'||k==='='||k==='Add'){e.preventDefault();e.stopPropagation();z(1);}
else if(k==='-'||k==='_'||k==='Subtract'){e.preventDefault();e.stopPropagation();z(-1);}
else if(k==='0'){e.preventDefault();e.stopPropagation();z(0);}},true);
window.addEventListener('wheel',function(e){if(!e.ctrlKey)return;e.preventDefault();z(e.deltaY<0?1:-1);},{passive:false,capture:true});})()"""


def planner_zoom_apply(win, f):
    """Sets the page zoom of a pywebview window (Edge WebView2 ZoomFactor). Falls back to CSS zoom."""
    try:
        n = win.native
        wv = None
        for path in (("browser", "web_view"), ("web_view",), ("browser", "webview"), ("webview",)):
            o = n
            for p in path:
                o = getattr(o, p, None)
                if o is None:
                    break
            if o is not None and hasattr(o, "ZoomFactor"):
                wv = o
                break
        if wv is None:
            raise AttributeError("no WebView2 control")

        def setz():
            wv.ZoomFactor = f
        try:
            from System import Func, Type
            n.Invoke(Func[Type](lambda: (setz(), None)[1]))
        except Exception:
            setz()
        return True
    except Exception:
        try:
            win.evaluate_js(f"document.documentElement.style.zoom='{f}'")
        except Exception:
            pass
        return False


def planner_zoom_step(cur, d):
    """Next zoom factor: d=+1 bigger, -1 smaller, 0 back to 100%."""
    if d == 0:
        return 1.0
    i = min(range(len(ZOOM_STEPS)), key=lambda k: abs(ZOOM_STEPS[k] - cur))
    return ZOOM_STEPS[max(0, min(len(ZOOM_STEPS) - 1, i + (1 if d > 0 else -1)))]


def run_sheet(url):
    """The student's planner sheet in a normal, resizable, movable window that stays above the other windows.
    Same saved logins as the AI window (sign in to Google once)."""
    if not url.startswith(PLANNER_PREFIX):
        sys.exit(1)
    try:
        import webview
        try:
            webview.settings["ALLOW_DOWNLOADS"] = True
        except Exception:
            pass
        zfile = os.path.join(AI_STORE, "planner_zoom.txt")
        try:
            zoom = float(open(zfile).read().strip())
        except Exception:
            zoom = 1.0
        state = {"z": zoom}
        holder = {}

        class Api:
            def zoom(self, d):
                state["z"] = planner_zoom_step(state["z"], int(d))
                planner_zoom_apply(holder["w"], state["z"])
                try:
                    os.makedirs(AI_STORE, exist_ok=True)
                    with open(zfile, "w") as f:
                        f.write(str(state["z"]))
                except Exception:
                    pass

        win = webview.create_window("Study planner", url, js_api=Api(), width=1100, height=720, min_size=(420, 300),
                                    resizable=True, on_top=True, background_color="#0b0d14")
        holder["w"] = win

        def loaded():
            try:
                win.evaluate_js(ZOOM_JS)
                if state["z"] != 1.0:
                    planner_zoom_apply(win, state["z"])
            except Exception:
                pass
        win.events.loaded += loaded
        gui = "edgechromium" if IS_WIN else None
        try:
            os.makedirs(AI_STORE, exist_ok=True)
            webview.start(gui=gui, private_mode=False, storage_path=AI_STORE)
        except TypeError:
            webview.start(gui=gui)
    except Exception as e:
        ds_log(f"planner window error: {e}")
        sys.exit(1)


def run_ai(url, normal=False):
    if not (url.startswith("https://claude.ai/") or url.startswith("https://chatgpt.com/")
            or url.startswith("https://www.google.com/search?q=")):
        sys.exit(1)                      # this window only ever opens the addresses the app itself asks for
    """Alag process: Claude / ChatGPT in the app's own window (Edge WebView2). Logins are kept in AI_STORE,
    so the student signs in once. It is NOT Chrome and cannot use a Chrome profile."""
    try:
        import webview

        class Api:
            def close(self):
                for w in list(webview.windows):
                    w.destroy()

        try:
            webview.settings["ALLOW_DOWNLOADS"] = True          # PDFs can be downloaded; the app then opens them in the reader
        except Exception:
            pass
        win = webview.create_window("Study AI helper", url, js_api=Api(), fullscreen=not normal, on_top=not normal,
                                    width=1200, height=800, background_color="#0b0d14", easy_drag=False)

        def loaded():
            try:
                win.evaluate_js(AI_BAR_JS)
            except Exception:
                pass
        win.events.loaded += loaded
        gui = "edgechromium" if IS_WIN else None
        try:
            os.makedirs(AI_STORE, exist_ok=True)
            webview.start(gui=gui, private_mode=False, storage_path=AI_STORE)
        except TypeError:                      # older pywebview: no saved logins
            webview.start(gui=gui)
    except Exception:
        import traceback
        try:
            with open(PLAYER_LOG, "a", encoding="utf-8") as f:
                f.write(time.strftime("%Y-%m-%d %H:%M:%S") + "\n" + traceback.format_exc() + "\n")
        except Exception:
            pass
        sys.exit(1)


def run_player(url, aux=False, normal=False):
    """Alag process: the study room (Edge WebView2).
    Tapasya: fullscreen + always-on-top.  Sangharsh (normal=True): an ordinary resizable window."""
    try:
        os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = (
            "--autoplay-policy=no-user-gesture-required --disable-web-security "
            "--disable-site-isolation-trials --disable-features=IsolateOrigins,site-per-process")
        import webview
        if aux:       # sound-only helper: a tiny window outside the screen (the lock screen covers it anyway)
            webview.create_window("StudyLock audio", url, width=240, height=240, x=-3000, y=-3000,
                                  frameless=True, background_color="#0d1117", easy_drag=False)
        elif normal:
            try:
                webview.create_window("Study Room", url, width=1280, height=800, resizable=True, maximized=True,
                                      background_color="#0b0d14", easy_drag=False, text_select=False)
            except TypeError:          # older pywebview without 'maximized'
                webview.create_window("Study Room", url, width=1280, height=800, resizable=True,
                                      background_color="#0b0d14", easy_drag=False, text_select=False)
        else:
            webview.create_window("Study Lecture", url, fullscreen=True, on_top=True,
                                  background_color="#0b0d14", easy_drag=False, text_select=False)
        webview.start(gui="edgechromium" if IS_WIN else None)
    except Exception:
        import traceback
        try:
            with open(PLAYER_LOG, "a", encoding="utf-8") as f:
                f.write(time.strftime("%Y-%m-%d %H:%M:%S") + "\n" + traceback.format_exc() + "\n")
        except Exception:
            pass
        sys.exit(1)


def run_pick_pdf(out_path):
    """Tiny separate process: a file dialog above everything else; the chosen paths go to a json file."""
    paths = []
    try:
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        paths = list(filedialog.askopenfilenames(parent=root, title="Choose PDF files to read",
                                                 filetypes=[("PDF files", "*.pdf")]))
        root.destroy()
    except Exception:
        pass
    try:
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(paths, f)
    except Exception:
        pass


# ----------------------------------------------------------------- in-app updater
class Updater:
    """Checks the 'latest' GitHub release and replaces the running exe (no manual download)."""

    def __init__(self):
        self.state = "idle"   # idle | checking | uptodate | available | downloading | ready | error | unavailable
        self.msg = ""
        self.pct = 0
        self.url = None
        self.size = 0
        self.dirty = True
        self.frozen = bool(getattr(sys, "frozen", False))
        self.exe = sys.executable
        self._busy = False

    def _set(self, state, msg="", pct=None):
        self.state, self.msg = state, msg
        if pct is not None:
            self.pct = pct
        self.dirty = True

    def cleanup(self):
        if self.frozen:
            try:
                if os.path.exists(self.exe + ".old"):
                    os.remove(self.exe + ".old")
            except Exception:
                pass

    def check(self):
        if self._busy:
            return
        if not self.frozen:
            self._set("unavailable", "Updates work in the .exe build only.")
            return
        self._busy = True
        self._set("checking", "Checking for updates...")
        threading.Thread(target=self._check, daemon=True).start()

    def _check(self):
        try:
            req = urllib.request.Request(UPDATE_API, headers={"User-Agent": APP_NAME,
                                                              "Accept": "application/vnd.github+json"})
            with urllib.request.urlopen(req, timeout=20) as r:
                data = json.load(r)
            body = (data.get("body") or "").strip()
            sha = body.split()[0] if body else ""
            asset = next((a for a in data.get("assets", []) if a.get("name", "").lower().endswith(".exe")), None)
            if not asset:
                raise RuntimeError("no build found on GitHub yet")
            self.url = asset["browser_download_url"]
            self.size = int(asset.get("size", 0) or 0)
            if sha and BUILD_ID != "dev" and sha == BUILD_ID:
                self._set("uptodate", "You are up to date.")
            else:
                self._set("available", "A new version is available.")
        except Exception as e:
            self._set("error", f"Could not check for updates: {e}")
        finally:
            self._busy = False

    def install(self):
        if self._busy or self.state != "available":
            return
        self._busy = True
        self._set("downloading", "Downloading update...", 0)
        threading.Thread(target=self._install, daemon=True).start()

    def _install(self):
        exe = self.exe
        new = os.path.join(os.path.dirname(exe), "StudyLock.new.exe")
        old = exe + ".old"
        try:
            req = urllib.request.Request(self.url, headers={"User-Agent": APP_NAME})
            with urllib.request.urlopen(req, timeout=60) as r, open(new, "wb") as f:
                total = int(r.headers.get("Content-Length") or self.size or 0)
                got = 0
                while True:
                    chunk = r.read(1 << 16)
                    if not chunk:
                        break
                    f.write(chunk)
                    got += len(chunk)
                    if total:
                        self._set("downloading", "Downloading update...", int(got * 100 / total))
            if os.path.getsize(new) < MIN_EXE_BYTES:
                raise RuntimeError("the downloaded file looks incomplete")
            with open(new, "rb") as f:
                if f.read(2) != b"MZ":
                    raise RuntimeError("the downloaded file is not a Windows program")
            if os.path.exists(old):
                try:
                    os.remove(old)
                except Exception:
                    pass
            os.replace(exe, old)              # a running exe can be renamed on Windows
            try:
                os.replace(new, exe)
            except Exception:
                os.replace(old, exe)
                raise
            self._set("ready", "Update installed. Restart to use it.")
        except Exception as e:
            try:
                if os.path.exists(new):
                    os.remove(new)
            except Exception:
                pass
            self._set("error", f"Update failed: {e}")
        finally:
            self._busy = False


# ----------------------------------------------------------------- UI widgets
# (button colours live in THEMES / BTN_KINDS at the top of the file)


def round_rect(cv, x1, y1, x2, y2, r, **kw):
    pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2,
           x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
    return cv.create_polygon(pts, smooth=True, **kw)


class Btn(tk.Canvas):
    """Rounded flat button (hover effect, enable / disable, stretches with pack(fill='x'))."""

    def __init__(self, parent, text, command=None, kind="secondary", size=10, padx=18, pady=9, radius=9):
        self.cmd = command
        self.enabled = True
        self._hover = False
        self._text = text
        self._r = radius
        self._padx, self._pady = padx, pady
        self._font = tkfont.Font(family=FONT, size=size, weight="bold")
        self._kind = kind
        try:
            pbg = parent.cget("bg")
        except Exception:
            pbg = SURFACE
        w, h = self._min_size()
        super().__init__(parent, width=w, height=h, bg=pbg, highlightthickness=0, cursor="hand2")
        self.bind("<Configure>", self._draw)
        self.bind("<Enter>", self._enter)
        self.bind("<Leave>", self._leave)
        self.bind("<Button-1>", self._click)
        self._draw()

    def _min_size(self):
        return (self._font.measure(self._text) + 2 * self._padx,
                self._font.metrics("linespace") + 2 * self._pady)

    def _draw(self, event=None):
        mw, mh = self._min_size()
        w = event.width if event is not None else max(self.winfo_width(), mw)
        h = event.height if event is not None else max(self.winfo_height(), mh)
        c_bg, c_fg, c_hv = BTN_KINDS[self._kind]
        bg = (c_hv if self._hover else c_bg) if self.enabled else DIS_BG
        fg = c_fg if self.enabled else DIS_FG
        self.delete("all")
        round_rect(self, 1, 1, w - 1, h - 1, self._r, fill=bg, outline="")
        self.create_text(w / 2, h / 2, text=self._text, fill=fg, font=self._font)

    def _enter(self, e):
        self._hover = True
        self._draw()

    def _leave(self, e):
        self._hover = False
        self._draw()

    def _click(self, e):
        if self.enabled and self.cmd:
            self.cmd()

    def enable(self, on=True):
        if on != self.enabled:
            self.enabled = on
            self.config(cursor="hand2" if on else "arrow")
            self._draw()

    def set_text(self, text):
        if text != self._text:
            self._text = text
            self.config(width=self._min_size()[0])
            self._draw()

    def set_kind(self, kind):
        self._kind = kind
        self._draw()


def card(parent, title=None, pad=16):
    """Bordered surface. Returns (outer, inner): pack/grid `outer`, put widgets in `inner`."""
    outer = tk.Frame(parent, bg=BORDER)
    inner = tk.Frame(outer, bg=SURFACE, padx=pad, pady=pad)
    inner.pack(fill="both", expand=True, padx=1, pady=1)
    if title:
        tk.Label(inner, text=title.upper(), bg=SURFACE, fg=MUTED,
                 font=(FONT, 9, "bold")).pack(anchor="w", pady=(0, 10))
    return outer, inner


def make_entry(parent, var, size=11, accent=None):
    accent = accent or ACC
    return tk.Entry(parent, textvariable=var, bg=SURFACE2, fg=TEXT, insertbackground=TEXT,
                    relief="flat", font=(FONT, size), highlightthickness=1,
                    highlightbackground=BORDER, highlightcolor=accent)


def make_listbox(parent, height=5):
    return tk.Listbox(parent, height=height, bg=SURFACE2, fg=TEXT, bd=0, highlightthickness=1,
                      highlightbackground=BORDER, highlightcolor=BORDER, selectbackground=ACC,
                      selectforeground="#ffffff", font=(FONT, 10), activestyle="none")


def page_header(parent, title, subtitle):
    head = tk.Frame(parent, bg=BG)
    head.pack(fill="x", pady=(0, 16))
    left = tk.Frame(head, bg=BG)
    left.pack(side="left")
    tk.Label(left, text=title, bg=BG, fg=TEXT, font=(FONT, 22, "bold")).pack(anchor="w")
    tk.Label(left, text=subtitle, bg=BG, fg=MUTED, font=(FONT, 10)).pack(anchor="w", pady=(2, 0))
    tk.Label(head, text=dt.date.today().strftime("%A, %d %B %Y"), bg=BG, fg=MUTED,
             font=(FONT, 10)).pack(side="right", anchor="s")


class Stepper(tk.Frame):
    """Label + [-] value [+] number input."""

    def __init__(self, parent, label, value, lo, hi, step=1, bg=None, command=None):
        bg = bg or SURFACE
        super().__init__(parent, bg=bg)
        self.lo, self.hi, self.step, self.command = lo, hi, step, command
        self.var = tk.StringVar(value=str(value))
        tk.Label(self, text=label, bg=bg, fg=MUTED, font=(FONT, 9, "bold")).pack(anchor="w")
        row = tk.Frame(self, bg=bg)
        row.pack(pady=(6, 0))
        Btn(row, "\u2212", lambda: self.bump(-1), "secondary", size=12, padx=12, pady=3).pack(side="left")
        self.entry = tk.Entry(row, textvariable=self.var, width=4, justify="center", bg=SURFACE2, fg=TEXT,
                              insertbackground=TEXT, relief="flat", font=(FONT, 14, "bold"),
                              highlightthickness=1, highlightbackground=BORDER, highlightcolor=ACC)
        self.entry.pack(side="left", padx=6, ipady=5)
        Btn(row, "+", lambda: self.bump(1), "secondary", size=12, padx=12, pady=3).pack(side="left")
        self.entry.bind("<FocusOut>", lambda e: self._commit())

    def peek(self):
        try:
            v = int(self.var.get())
        except ValueError:
            v = self.lo
        return max(self.lo, min(self.hi, v))

    def get(self):
        v = self.peek()
        self.var.set(str(v))
        return v

    def bump(self, d):
        self.var.set(str(self.peek() + d * self.step))
        self._commit()

    def _commit(self):
        self.get()
        if self.command:
            self.command()


class Ring(tk.Canvas):
    """Circular progress timer."""

    def __init__(self, parent, size=250, thick=12, bg=None, color=None):
        bg, color = bg or SURFACE, color or ACC
        super().__init__(parent, width=size, height=size, bg=bg, highlightthickness=0)
        self.size = size
        p = thick / 2 + 3
        self.create_oval(p, p, size - p, size - p, outline=TRACK, width=thick)
        self.arc = self.create_arc(p, p, size - p, size - p, start=90, extent=0, style="arc",
                                   outline=color, width=thick)
        self.t = self.create_text(size / 2, size / 2 - size * 0.04, text="00:00", fill=TEXT,
                                  font=(FONT, int(size / 5.2), "bold"))
        self.sub = self.create_text(size / 2, size / 2 + size * 0.17, text="", fill=MUTED,
                                    font=(FONT, max(8, int(size / 24)), "bold"))

    def set(self, frac, text, sub="", color=None):
        color = color or ACC
        frac = max(0.0, min(1.0, frac))
        sig = (round(frac, 4), text, sub, color)
        if sig == getattr(self, "_sig", None):
            return
        self._sig = sig
        self.itemconfigure(self.arc, extent=-359.9 * frac, outline=color)
        self.itemconfigure(self.t, text=text)
        self.itemconfigure(self.sub, text=sub)


class Bar(tk.Canvas):
    """Thin horizontal progress bar."""

    def __init__(self, parent, height=10, bg=None, color=None):
        bg, color = bg or SURFACE, color or GOOD
        super().__init__(parent, height=height, bg=bg, highlightthickness=0)
        self.h, self.frac, self.color = height, 0.0, color
        self.bind("<Configure>", lambda e: self.redraw())

    def set(self, frac, color=None):
        self.frac = max(0.0, min(1.0, frac))
        if color:
            self.color = color
        self.redraw()

    def redraw(self):
        w = self.winfo_width()
        self.delete("all")
        self.create_rectangle(0, 0, w, self.h, fill=TRACK, outline="")
        if self.frac > 0:
            self.create_rectangle(0, 0, w * self.frac, self.h, fill=self.color, outline="")


# ----------------------------------------------------------------- calculator (Tk)
CALC_ROWS = [
    [("sin", "sin("), ("cos", "cos("), ("tan", "tan("), ("ln", "ln("), ("log", "log(")],
    [("asin", "asin("), ("acos", "acos("), ("atan", "atan("), ("\u221a", "sqrt("), ("x\u00b2", "^2")],
    [("\u03c0", "pi"), ("e", "e"), ("x^y", "^"), ("n!", "!"), ("%", "%")],
    [("(", "("), (")", ")"), ("Del", "BS"), ("C", "C"), ("\u00f7", "/")],
    [("7", "7"), ("8", "8"), ("9", "9"), ("\u00d7", "*"), ("ans", "ans")],
    [("4", "4"), ("5", "5"), ("6", "6"), ("\u2212", "-"), ("\u00b1", "NEG")],
    [("1", "1"), ("2", "2"), ("3", "3"), ("+", "+"), ("1/x", "INV")],
    [("0", "0", 2), (".", "."), ("=", "EQ", 2)],
]
CALC_OPERATORS = ("+", "-", "*", "/", "^", "%", "!")


class CalcPanel(tk.Frame):
    """Scientific calculator. Type in the box (Enter = equals) or use the keys."""

    def __init__(self, parent, bg=None, accent=None):
        bg, accent = bg or SURFACE, accent or ACC
        super().__init__(parent, bg=bg)
        self.bg, self.accent = bg, accent
        self.deg, self.ans, self.fresh, self.result = True, 0.0, False, ""
        head = tk.Frame(self, bg=bg)
        head.pack(fill="x")
        tk.Label(head, text="CALCULATOR", bg=bg, fg=MUTED, font=(FONT, 9, "bold")).pack(side="left")
        self.btn_deg = Btn(head, "DEG", self.toggle_deg, "secondary", size=8, padx=10, pady=3)
        self.btn_deg.pack(side="right")
        self.var = tk.StringVar()
        self.entry = tk.Entry(self, textvariable=self.var, bg=SURFACE2, fg=TEXT, insertbackground=TEXT,
                              relief="flat", font=(FONT, 15), justify="right", highlightthickness=1,
                              highlightbackground=BORDER, highlightcolor=accent)
        self.entry.pack(fill="x", ipady=8, pady=(8, 2))
        self.entry.bind("<Return>", lambda e: self.press("EQ"))
        self.entry.bind("<Escape>", lambda e: self.press("C"))
        self.out = tk.Label(self, text="", bg=bg, fg=GOOD, font=(FONT, 18, "bold"), anchor="e")
        self.out.pack(fill="x", pady=(0, 6))
        pad = tk.Frame(self, bg=bg)
        pad.pack(fill="x")
        for c in range(5):
            pad.columnconfigure(c, weight=1, uniform="ck")
        for r, row in enumerate(CALC_ROWS):
            c = 0
            for item in row:
                label, val = item[0], item[1]
                span = item[2] if len(item) > 2 else 1
                kind = "primary" if val == "EQ" else ("secondary" if val.isdigit() or val == "." else "secondary")
                b = Btn(pad, label, lambda v=val: self.press(v), kind, size=10, padx=4, pady=6, radius=7)
                b.grid(row=r, column=c, columnspan=span, sticky="nsew", padx=2, pady=2)
                c += span
        self.hist = make_listbox(self, height=3)
        self.hist.pack(fill="x", pady=(8, 0))
        self.hist.bind("<Double-Button-1>", lambda e: self.reuse())
        self.history = []

    def toggle_deg(self):
        self.deg = not self.deg
        self.btn_deg.set_text("DEG" if self.deg else "RAD")

    def _insert(self, text):
        cur = self.var.get()
        try:
            i = int(self.entry.index("insert"))
        except Exception:
            i = len(cur)
        self.var.set(cur[:i] + text + cur[i:])
        try:
            self.entry.icursor(i + len(text))
        except Exception:
            pass

    def press(self, val):
        if val == "C":
            self.var.set("")
            self.out.config(text="")
            self.result = ""
            self.fresh = False
            return
        if val == "BS":
            cur = self.var.get()
            self.var.set(cur[:-1])
            return
        if val == "EQ":
            return self.evaluate()
        if val == "NEG":
            cur = self.var.get()
            self.var.set(cur[1:] if cur.startswith("-") else "-" + cur)
            return
        if val == "INV":
            cur = self.var.get().strip()
            if cur:
                self.var.set("1/(" + cur + ")")
            return
        if self.fresh:                       # after "=": operators continue from the result, others start fresh
            self.fresh = False
            if val in CALC_OPERATORS:
                self.var.set(calc_fmt(self.ans))
                try:
                    self.entry.icursor("end")
                except Exception:
                    pass
            else:
                self.var.set("")
        self._insert(val)

    def evaluate(self):
        expr = self.var.get().strip()
        if not expr:
            return None
        try:
            v = calc_eval(expr, self.deg, self.ans)
            text = calc_fmt(v)
        except Exception:
            text = "Error"
            v = None
        self.result = text
        self.out.config(text=text, fg=GOOD if text != "Error" else DANGER)
        if v is not None and text != "Error":
            self.ans = v
            self.history.insert(0, (expr, text))
            self.history = self.history[:20]
            self.hist.delete(0, "end")
            for e, r in self.history:
                self.hist.insert("end", f"  {e}  =  {r}")
            self.fresh = True
        return text

    def reuse(self):
        sel = self.hist.curselection()
        if sel and sel[0] < len(self.history):
            self.var.set(self.history[sel[0]][0])
            self.fresh = False


class CalcView(tk.Frame):
    """Sidebar page with the calculator (handy during breaks)."""

    def __init__(self, parent, app):
        super().__init__(parent, bg=BG)
        page_header(self, "Calculator", "Scientific calculator. It is also available inside Self Study and Lecture sessions.")
        o, i = card(self, pad=18)
        o.pack(anchor="nw")
        self.panel = CalcPanel(i, bg=SURFACE, accent=ACC)
        self.panel.pack()


# ----------------------------------------------------------------- pages
class SessionView(tk.Frame):
    """One page per mode ('self' or 'lecture'): timer, settings, source cards, doubts."""

    def __init__(self, parent, app, mode):
        super().__init__(parent, bg=BG)
        self.app, self.mode = app, mode
        self.accent = ACC if mode == "self" else VIOLET
        self.kind = "primary" if mode == "self" else "violet"
        st = app.data["settings"][mode]
        self._last = None
        self._btnkey = None

        if mode == "self":
            page_header(self, "Self Study", "Lock your screen and study from your books or PDFs.")
        else:
            page_header(self, "Lecture", "Watch a YouTube lecture on a locked screen. Pause and seek freely.")

        body = tk.Frame(self, bg=BG)
        body.pack(fill="both", expand=True)
        body.columnconfigure(1, weight=1)
        body.rowconfigure(0, weight=1)

        # ---- left: timer
        lo, li = card(body, "Timer", pad=18)
        lo.grid(row=0, column=0, sticky="ns", padx=(0, 16))
        self.ring = Ring(li, size=250, thick=12, bg=SURFACE, color=self.accent)
        self.ring.pack()
        self.lbl_status = tk.Label(li, text="", bg=SURFACE, fg=MUTED, font=(FONT, 10), wraplength=250,
                                   justify="center")
        self.lbl_status.pack(pady=(14, 14))
        self.btn_start = Btn(li, "Start session", lambda: app.start_session(mode), self.kind, size=11, pady=11)
        self.btn_start.pack(fill="x")
        self.btn_resume = Btn(li, "Resume", app.resume_session, "success", size=11, pady=11)
        self.btn_skip = Btn(li, "Skip break", app.skip_break, "secondary")
        self.btn_prayer = Btn(li, "Prayer break", app.pause_session, "warn")
        self.btn_break = Btn(li, "Break", lambda: app.pause_session("break"), "warn")
        self.btn_plus = Btn(li, "+10 min", lambda: app.extend_session(10), "secondary")
        self.btn_room = Btn(li, "Open study room", app.reopen_room, "secondary")
        self.btn_pdf = Btn(li, "Read a PDF from my PC", app.read_pdf_now, "secondary")
        self.btn_end = Btn(li, "End session", app.stop_session, "danger")

        # ---- right column
        right = tk.Frame(body, bg=BG)
        right.grid(row=0, column=1, sticky="nsew")

        so, si = card(right, "Session settings")
        so.pack(fill="x")
        row = tk.Frame(si, bg=SURFACE)
        row.pack(fill="x")
        self.s_study = Stepper(row, "FOCUS (MIN)", st["study"], 1, 240, step=5)
        self.s_study.pack(side="left", padx=(0, 30))
        self.s_break = Stepper(row, "BREAK (MIN)", st["break"], 1, 60, step=1)
        self.s_break.pack(side="left", padx=(0, 30))
        self.s_cycles = Stepper(row, "SESSIONS", st["cycles"], 1, 12, step=1)
        self.s_cycles.pack(side="left")

        if mode == "self":
            self._build_audio_card(right)
            self._build_pdf_card(right)
        else:
            self._build_lecture_card(right, st)
            self._build_pdf_card(right)

        do, di = card(right, "Doubts to clear in your break")
        do.pack(fill="both", expand=True, pady=(12, 0))
        self.lb = make_listbox(di, height=3)
        self.lb.pack(fill="both", expand=True)
        r = tk.Frame(di, bg=SURFACE)
        r.pack(fill="x", pady=(10, 0))
        self.v_doubt = tk.StringVar()
        e = make_entry(r, self.v_doubt, accent=self.accent)
        e.pack(side="left", fill="x", expand=True, ipady=6, padx=(0, 8))
        e.bind("<Return>", lambda ev: app.add_doubt(self.v_doubt))
        Btn(r, "Add", lambda: app.add_doubt(self.v_doubt), "secondary").pack(side="left", padx=(0, 6))
        Btn(r, "Mark resolved", lambda: app.resolve_doubt(self.lb), "secondary").pack(side="left")

    # ---- source cards
    def _build_audio_card(self, right):
        ao, ai = card(right, "Study audio (optional)")
        ao.pack(fill="x", pady=(12, 0))
        row = tk.Frame(ai, bg=SURFACE)
        row.pack(fill="x")
        self.audio_name = tk.StringVar(value="No audio selected")
        tk.Label(row, textvariable=self.audio_name, bg=SURFACE, fg=TEXT, font=(FONT, 10),
                 anchor="w").pack(side="left", fill="x", expand=True)
        self.vol = tk.Scale(row, from_=0, to=100, orient="horizontal", showvalue=False, bg=SURFACE,
                            troughcolor=SURFACE2, highlightthickness=0, bd=0, sliderrelief="flat",
                            width=12, sliderlength=22, activebackground=ACC, length=120)
        self.vol.set(self.app.data["settings"]["self"]["volume"])
        self.vol.config(command=self.app.on_volume)
        self.vol.pack(side="right", padx=(10, 0))
        self.btn_play = Btn(row, "Play", self.app.toggle_audio, "secondary")
        self.btn_play.pack(side="right", padx=6)
        Btn(row, "Choose file", self.app.pick_audio, "secondary").pack(side="right")
        yrow = tk.Frame(ai, bg=SURFACE)
        yrow.pack(fill="x", pady=(8, 0))
        self.v_ayt = tk.StringVar()
        ye = make_entry(yrow, self.v_ayt, accent=ACC)
        ye.pack(side="left", fill="x", expand=True, ipady=5, padx=(0, 8))
        ye.bind("<Return>", lambda e: self.app.set_yt_audio())
        Btn(yrow, "Use YouTube link", self.app.set_yt_audio, "secondary").pack(side="left", padx=(0, 6))
        Btn(yrow, "Clear", self.app.clear_yt_audio, "secondary").pack(side="left")
        self.lbl_audio = tk.Label(ai, text="", bg=SURFACE, fg=MUTED, font=(FONT, 9), anchor="w")
        self.lbl_audio.pack(anchor="w", pady=(6, 0))

    def _build_pdf_card(self, right):
        title = "Study material (PDF, optional)" if self.mode == "self" else "PDF beside the video (optional)"
        po, pi = card(right, title)
        po.pack(fill="x", pady=(12, 0))
        row = tk.Frame(pi, bg=SURFACE)
        row.pack(fill="x")
        self.lb_pdf = make_listbox(row, height=2)
        self.lb_pdf.pack(side="left", fill="x", expand=True)
        col = tk.Frame(row, bg=SURFACE)
        col.pack(side="left", padx=(10, 0))
        Btn(col, "Add PDF", lambda: self.app.add_pdfs(self.mode), "secondary").pack(fill="x")
        Btn(col, "Remove", lambda: self.app.remove_pdf(self.mode, self.lb_pdf), "secondary").pack(fill="x", pady=(6, 0))
        hint = ("Opens in a full-screen reader: scroll, highlight, draw. Edits are saved into the original file."
                if self.mode == "self" else
                "Opens next to the video in a split screen you can resize. Edits are saved into the original file.")
        tk.Label(pi, text=hint, bg=SURFACE, fg=MUTED, font=(FONT, 9), anchor="w").pack(anchor="w", pady=(8, 0))

    def _build_lecture_card(self, right, st):
        lo, li = card(right, "YouTube lectures (played one after another)")
        lo.pack(fill="x", pady=(12, 0))
        row = tk.Frame(li, bg=SURFACE)
        row.pack(fill="x")
        self.v_url = tk.StringVar(value="")
        e = make_entry(row, self.v_url, accent=VIOLET)
        e.pack(side="left", fill="x", expand=True, ipady=6, padx=(0, 8))
        e.bind("<Return>", lambda ev: self.lec_add())
        e.bind("<KeyRelease>", lambda ev: self.update_lec_label())
        Btn(row, "Paste", self.paste_url, "secondary").pack(side="left", padx=(0, 6))
        Btn(row, "Add", self.lec_add, "violet").pack(side="left")
        lrow = tk.Frame(li, bg=SURFACE)
        lrow.pack(fill="x", pady=(8, 0))
        self.lb_lec = make_listbox(lrow, height=2)
        self.lb_lec.pack(side="left", fill="x", expand=True)
        col = tk.Frame(lrow, bg=SURFACE)
        col.pack(side="left", padx=(10, 0))
        brow = tk.Frame(col, bg=SURFACE)
        brow.pack()
        Btn(brow, "Remove", self.lec_remove, "secondary", size=9, padx=10, pady=5).pack(side="left")
        Btn(brow, "\u2191", lambda: self.lec_move(-1), "secondary", size=9, padx=9, pady=5).pack(side="left", padx=(5, 0))
        Btn(brow, "\u2193", lambda: self.lec_move(1), "secondary", size=9, padx=9, pady=5).pack(side="left", padx=(5, 0))
        Btn(col, "Reset progress", self.lec_reset, "secondary", size=9, padx=10, pady=5).pack(fill="x", pady=(5, 0))
        self.lbl_lec = tk.Label(li, text="", bg=SURFACE, fg=MUTED, font=(FONT, 9), anchor="w")
        self.lbl_lec.pack(anchor="w", pady=(6, 0))

    def paste_url(self):
        try:
            self.v_url.set(self.app.root.clipboard_get().strip())
        except Exception:
            pass
        self.update_lec_label()

    def _lec(self):
        return self.app.data["settings"]["lecture"]

    def lec_add(self, silent=False):
        url = self.v_url.get().strip()
        if not url:
            return False
        vid, _ = parse_youtube(url)
        if not vid:
            if not silent:
                self.lbl_lec.config(text="This does not look like a single YouTube video link.", fg=WARN)
            return False
        lec = self._lec()
        if any(parse_youtube(u)[0] == vid for u in lec["queue"]):
            self.lbl_lec.config(text="This lecture is already in the list.", fg=WARN)
            self.v_url.set("")
            return True
        lec["queue"].append(url)
        self.v_url.set("")
        save_data(self.app.data)
        self.app.fetch_title(vid)
        self.refresh_lec_list()
        return True

    def lec_remove(self):
        sel = self.lb_lec.curselection()
        if not sel:
            self.lbl_lec.config(text="Select a lecture in the list first.", fg=WARN)
            return
        del self._lec()["queue"][sel[0]]
        save_data(self.app.data)
        self.refresh_lec_list()

    def lec_move(self, d):
        sel = self.lb_lec.curselection()
        q = self._lec()["queue"]
        if not sel:
            return
        i, j = sel[0], sel[0] + d
        if 0 <= j < len(q):
            q[i], q[j] = q[j], q[i]
            save_data(self.app.data)
            self.refresh_lec_list()
            self.lb_lec.selection_set(j)

    def lec_reset(self):
        lec = self._lec()
        for u in lec["queue"]:
            vid, _ = parse_youtube(u)
            lec["pos"].pop(vid, None)
        lec["done"] = []
        save_data(self.app.data)
        self.refresh_lec_list()

    def refresh_lec_list(self):
        if self.mode != "lecture":
            return
        lec = self._lec()
        self.lb_lec.delete(0, "end")
        for i, u in enumerate(lec["queue"]):
            vid, t0 = parse_youtube(u)
            title = lec["titles"].get(vid, "") or u
            if vid in lec["done"]:
                tag = "   \u2713 watched"
            elif lec["pos"].get(vid):
                tag = f"   (resume {vt(lec['pos'][vid])})"
            else:
                tag = ""
            self.lb_lec.insert("end", f"  {i + 1}. {title[:70]}{tag}")
        self.update_lec_label()

    def update_lec_label(self):
        if self.mode != "lecture":
            return
        url = self.v_url.get().strip()
        n = len(self._lec()["queue"])
        if url:
            vid, _ = parse_youtube(url)
            if vid:
                self.lbl_lec.config(text="Link OK. Press Add (or Enter) to put it in the list.", fg=GOOD)
            else:
                self.lbl_lec.config(text="This does not look like a single YouTube video link.", fg=WARN)
        elif n == 0:
            self.lbl_lec.config(text="Paste a YouTube link and press Add. You can add several lectures.", fg=MUTED)
        else:
            self.lbl_lec.config(text=f"{n} lecture(s) in the list. They play in this order; you can add more "
                                     "during the session.", fg=MUTED)

    # ---- rendering (called every tick)
    def _layout_buttons(self, key):
        """key = (state, strict). state: idle | break | paused | free | free_room.
        'free' / 'free_room' only exist in Sangharsh mode (a running focus session without a lock)."""
        if key == self._btnkey:
            return
        self._btnkey = key
        state, strict = key
        for b in (self.btn_resume, self.btn_skip, self.btn_prayer, self.btn_break, self.btn_plus, self.btn_room, self.btn_pdf, self.btn_end):
            b.pack_forget()
        self.btn_prayer.set_text("Prayer break" if strict else "Pause")
        if state == "break":
            self.btn_skip.pack(fill="x", pady=(8, 0))
            self.btn_prayer.pack(fill="x", pady=(8, 0))
            self.btn_break.pack(fill="x", pady=(8, 0))
            self.btn_end.pack(fill="x", pady=(8, 0))
        elif state == "paused":
            self.btn_resume.pack(fill="x", pady=(8, 0))
            self.btn_end.pack(fill="x", pady=(8, 0))
        elif state in ("free", "free_room"):
            self.btn_prayer.pack(fill="x", pady=(8, 0))
            self.btn_break.pack(fill="x", pady=(8, 0))
            self.btn_plus.pack(fill="x", pady=(8, 0))
            self.btn_pdf.pack(fill="x", pady=(8, 0))
            if state == "free_room":
                self.btn_room.set_text("Restart audio" if self.app.player_helper else "Open study room")
                self.btn_room.pack(fill="x", pady=(8, 0))
            self.btn_end.pack(fill="x", pady=(8, 0))

    def render(self):
        app = self.app
        mine = app.phase != "idle" and app.mode == self.mode
        key = "idle"
        status_fg = MUTED
        if mine and app.phase == "study":
            rem = max(0.0, app.phase_end - time.time())
            frac = 1 - rem / max(1, app.phase_total)
            vals = (frac, ms(rem), "FOCUS", self.accent,
                    f"Focus \u00b7 session {app.cycle} of {app.cycles}")
            if not app.lock_enabled():            # Sangharsh: the window stays usable, with its own controls
                room = bool(app.player_kind) and app.player is None
                key = "free_room" if room else "free"
                if room:
                    vals = vals[:4] + (vals[4] + ("\nThe study window is closed. Press the button below "
                                                  "to open it again."),)
        elif mine and app.phase == "break":
            rem = max(0.0, app.phase_end - time.time())
            frac = 1 - rem / max(1, app.phase_total)
            vals = (frac, ms(rem), "BREAK", GOOD,
                    f"Break \u00b7 clear your doubts ({app.cycle} of {app.cycles} done)")
            key, status_fg = "break", GOOD
        elif mine and app.phase == "paused":
            frac = 1 - app.paused_rem / max(1, app.phase_total)
            away = ms(time.time() - app.paused_at)
            vals = (frac, ms(app.paused_rem), "PAUSED", WARN,
                    f"{'Break' if app.pause_kind == 'break' else 'Prayer break'} \u00b7 everything is paused ({away}).\n"
                    "Press Resume when you are back.")
            key, status_fg = "paused", WARN
        else:
            mins = self.s_study.peek()
            if app.phase != "idle":
                msg = "Another session is running."
            elif app.end_msg and app.mode == self.mode:
                msg = app.end_msg
            else:
                msg = "Ready when you are."
            vals = (0.0, f"{mins:02d}:00", "READY", self.accent, msg)
        sig = (vals, key, app.lock_enabled())
        if sig == self._last:
            return
        self._last = sig
        frac, text, sub, color, status = vals
        self.ring.set(frac, text, sub, color)
        self.lbl_status.config(text=status, fg=status_fg)
        idle = app.phase == "idle"
        self.btn_start.enable(idle)
        self.btn_start.set_text("Start session" if idle else "Session in progress")
        self._layout_buttons((key, app.lock_enabled()))


class StopwatchView(tk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, bg=BG)
        self.app = app
        self.running = False
        self.acc = 0.0
        self.t0 = 0.0
        self.laps = []
        page_header(self, "Stopwatch", "A free-running stopwatch. Add the time to your study log when you finish.")
        o, i = card(self, pad=24)
        o.pack(fill="x")
        self.lbl = tk.Label(i, text="00:00:00.0", bg=SURFACE, fg=TEXT, font=(FONT, 66, "bold"))
        self.lbl.pack(pady=(6, 16))
        row = tk.Frame(i, bg=SURFACE)
        row.pack()
        self.btn = Btn(row, "Start", self.toggle, "primary", size=11, padx=28, pady=10)
        self.btn.pack(side="left", padx=5)
        Btn(row, "Lap", self.lap, "secondary", size=11, padx=24, pady=10).pack(side="left", padx=5)
        Btn(row, "Reset", self.reset, "secondary", size=11, padx=24, pady=10).pack(side="left", padx=5)
        Btn(row, "Add to study log", self.save, "success", size=11, padx=24, pady=10).pack(side="left", padx=5)
        lo, li = card(self, "Laps")
        lo.pack(fill="both", expand=True, pady=(14, 0))
        self.lb = make_listbox(li, height=6)
        self.lb.pack(fill="both", expand=True)

    @staticmethod
    def fmt(e):
        return f"{hms(e)}.{int(e * 10) % 10}"

    def elapsed(self):
        return self.acc + (time.monotonic() - self.t0 if self.running else 0.0)

    def refresh(self):
        t = self.fmt(self.elapsed())
        if t != getattr(self, "_t", None):
            self._t = t
            self.lbl.config(text=t)

    def toggle(self):
        if self.running:
            self.acc = self.elapsed()
            self.running = False
            self.btn.set_text("Start")
        else:
            self.t0 = time.monotonic()
            self.running = True
            self.btn.set_text("Pause")

    def lap(self):
        e = self.elapsed()
        if e <= 0:
            return
        self.laps.append(e)
        prev = self.laps[-2] if len(self.laps) > 1 else 0
        self.lb.insert(0, f"  Lap {len(self.laps):<3} {self.fmt(e)}     +{self.fmt(e - prev)}")

    def reset(self):
        self.running = False
        self.acc = 0.0
        self.laps.clear()
        self.lb.delete(0, "end")
        self.btn.set_text("Start")
        self.refresh()

    def save(self):
        e = self.elapsed()
        if e < 1:
            return
        self.app.add_study(e, mode="self")
        save_data(self.app.data)
        self.reset()
        self.app.refresh_progress()
        messagebox.showinfo(APP_NAME, f"{hm(e)} added to your current Day.")


class ProgressView(tk.Frame):
    """Progress by Day (Day 1, Day 2 ...): each Day has its own plan (hours, targets, limits) and is shown as a
    percentage of it: self study, lecture, prayer and break."""
    VIEWS = (("day", "Day"), ("week", "Week"), ("month", "Month"), ("quarter", "Quarter"), ("custom", "Custom"))

    def __init__(self, parent, app):
        super().__init__(parent, bg=BG)
        self.app = app
        self.view, self.off, self.rng, self.nrecs = "day", 0, (0, 0), 0
        self.hits, self.hover = [], None
        page_header(self, "Progress", "Each Day against its own plan: self study, lecture, prayer and break.")

        ctl = tk.Frame(self, bg=BG)
        ctl.pack(fill="x")
        self.vbtn = {}
        for k, name in self.VIEWS:
            b = Btn(ctl, name, lambda k=k: self.set_view(k), "secondary", size=10, padx=14, pady=6)
            b.pack(side="left", padx=(0, 6))
            self.vbtn[k] = b
        Btn(ctl, "Day settings", app.edit_day_settings, "secondary", size=10, padx=14, pady=6).pack(side="right")
        Btn(ctl, "Next Day", lambda: app.plan_dialog("next"), "primary", size=10, padx=14, pady=6).pack(
            side="right", padx=(0, 8))
        self.nav = tk.Frame(ctl, bg=BG)
        self.nav.pack(side="right", padx=(0, 10))
        self.b_prev = Btn(self.nav, "‹", lambda: self.shift(1), "secondary", size=12, padx=12, pady=3)
        self.b_prev.pack(side="left")
        self.lbl_rng = tk.Label(self.nav, text="", bg=BG, fg=TEXT, font=(FONT, 10, "bold"), width=22)
        self.lbl_rng.pack(side="left", padx=6)
        self.b_next = Btn(self.nav, "›", lambda: self.shift(-1), "secondary", size=12, padx=12, pady=3)
        self.b_next.pack(side="left")
        self.cust = tk.Frame(ctl, bg=BG)
        self.s_from = Stepper(self.cust, "FROM DAY", 1, 1, 1, bg=BG, command=self.refresh)
        self.s_from.pack(side="left", padx=(0, 10))
        self.s_to = Stepper(self.cust, "TO DAY", 1, 1, 1, bg=BG, command=self.refresh)
        self.s_to.pack(side="left")
        self.lbl_sub = tk.Label(self, text="", bg=BG, fg=MUTED, font=(FONT, 9), anchor="w")
        self.lbl_sub.pack(fill="x", pady=(8, 0))

        grid = tk.Frame(self, bg=BG)
        grid.pack(fill="x", pady=(6, 0))
        self.stat, self.statp = {}, {}
        names = (("study", "Study (self + lecture)", None), ("self", "Self study", "self"), ("lec", "Lecture", "lec"),
                 ("pray", "Prayer", "pray"), ("brk", "Break", "brk"))
        for i, (k, name, ck) in enumerate(names):
            grid.columnconfigure(i, weight=1, uniform="stat")
            o, inn = card(grid, pad=12)
            o.grid(row=0, column=i, sticky="ew", padx=(0 if i == 0 else 8, 0))
            self.stat[k] = tk.Label(inn, text="-", bg=SURFACE, fg=TEXT, font=(FONT, 17, "bold"))
            self.stat[k].pack(anchor="w")
            self.statp[k] = tk.Label(inn, text="", bg=SURFACE, fg=MUTED, font=(FONT, 9))
            self.statp[k].pack(anchor="w")
            tk.Label(inn, text=name.upper(), bg=SURFACE, fg=self.colors[ck] if ck else MUTED,
                     font=(FONT, 8, "bold")).pack(anchor="w", pady=(2, 0))

        co, ci = card(self, "Days")
        co.pack(fill="both", expand=True, pady=(10, 0))
        leg = tk.Frame(ci, bg=SURFACE)
        leg.place(relx=1.0, rely=0.0, anchor="ne")
        for k in DAY_CATS:
            tk.Label(leg, text="■ " + DAY_NAMES[k], bg=SURFACE, fg=self.colors[k],
                     font=(FONT, 9, "bold")).pack(side="left", padx=5)
        tk.Label(leg, text="- - plan", bg=SURFACE, fg=MUTED, font=(FONT, 9, "bold")).pack(side="left", padx=5)
        self.cv = tk.Canvas(ci, bg=SURFACE, highlightthickness=0, height=170)
        self.cv.pack(fill="both", expand=True)
        self.cv.bind("<Configure>", lambda e: self.draw_chart())
        self.cv.bind("<Motion>", self.on_hover)
        self.cv.bind("<Leave>", lambda e: self.on_hover(None))

        bot = tk.Frame(self, bg=BG)
        bot.pack(fill="x", pady=(10, 0))
        bot.columnconfigure(0, weight=3, uniform="bot")
        bot.columnconfigure(1, weight=2, uniform="bot")
        so, si = card(bot, "Summary (share of the planned hours)")
        so.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        self.sbar, self.stxt, self.ttxt = {}, {}, {}
        for k in DAY_CATS:
            r = tk.Frame(si, bg=SURFACE)
            r.pack(fill="x", pady=2)
            tk.Label(r, text=DAY_NAMES[k], bg=SURFACE, fg=self.colors[k], font=(FONT, 9, "bold"), width=10,
                     anchor="w").pack(side="left")
            self.ttxt[k] = tk.Label(r, text="", bg=SURFACE, fg=MUTED, font=(FONT, 9), width=17, anchor="w")
            self.ttxt[k].pack(side="right")
            self.stxt[k] = tk.Label(r, text="", bg=SURFACE, fg=TEXT, font=(FONT, 9), width=13, anchor="e")
            self.stxt[k].pack(side="right")
            self.sbar[k] = Bar(r, height=8)
            self.sbar[k].pack(side="left", fill="x", expand=True, padx=6)
        self.lbl_legacy = tk.Label(si, text="", bg=SURFACE, fg=MUTED, font=(FONT, 8), anchor="w", justify="left",
                                   wraplength=330)
        self.lbl_legacy.pack(fill="x", pady=(6, 0))

        po, pi = card(bot, "Plan")
        po.grid(row=0, column=1, sticky="nsew")
        self.lbl_ptitle = tk.Label(pi, text="", bg=SURFACE, fg=TEXT, font=(FONT, 10, "bold"), anchor="w")
        self.lbl_ptitle.pack(fill="x")
        self.prow = {}
        for k in ("study",) + DAY_CATS:
            self.prow[k] = tk.Label(pi, text="", bg=SURFACE, fg=MUTED, font=(FONT, 9), anchor="w")
            self.prow[k].pack(fill="x", pady=1)
        self.bar = Bar(pi, height=10)
        self.bar.pack(fill="x", pady=(6, 6))
        self.btn_plan = Btn(pi, "Edit plan", lambda: app.plan_dialog("edit"), "secondary", size=9, padx=12, pady=4)
        self.btn_plan.pack(anchor="w")

    @property
    def colors(self):
        """Read from the current theme every time, so Invert colors recolours the chart too."""
        return {"self": ACC, "lec": VIOLET, "pray": WARN, "brk": GOOD}

    def set_view(self, k):
        if k == self.view:
            return
        self.view, self.off = k, 0
        if k == "custom":
            n = self.nrecs
            self.s_from.var.set(str(max(1, n - 6)))
            self.s_to.var.set(str(max(1, n)))
        self.refresh()

    def shift(self, direction):
        span = DAY_SPAN.get(self.view, 1)
        self.off = max(0, self.off + direction * span)
        self.refresh()

    def focus_index(self):
        """0-based index of the Day the Plan card and 'Edit plan' are about: the Day shown in Day view, else the latest."""
        n = self.nrecs
        if not n:
            return None
        if self.view == "day" and self.rng[0]:
            return self.rng[0] - 1
        return n - 1

    @staticmethod
    def _fmt_date(rec):
        return dt.datetime.fromtimestamp(rec["s"]).strftime("%d %b")

    def _note_color(self, info):
        return MUTED if info["ok"] is None else (GOOD if info["ok"] else DANGER)

    def refresh(self):
        app = self.app
        recs = app.day_recs()
        n = self.nrecs = len(recs)
        dh = app.day_len() / 3600.0
        if self.view != "custom":
            self.off = max(0, min(self.off, max(0, n - 1)))
        for s in (self.s_from, self.s_to):
            s.hi = max(1, n)
        a, b = day_range(self.view, n, self.off, self.s_from.peek(), self.s_to.peek())
        self.rng = (a, b)
        sel = recs[a - 1:b] if n else []
        rep = range_report(sel, dh)
        plan = rep["plan_s"]
        for k, b_ in self.vbtn.items():
            b_.set_kind("primary" if k == self.view else "secondary")
        if self.view == "custom":
            self.nav.pack_forget()
            self.cust.pack(side="left", padx=(12, 0))
        else:
            self.cust.pack_forget()
            self.nav.pack(side="right", padx=(0, 10))
            self.b_prev.enable(self.off < n - 1)
            self.b_next.enable(self.off > 0)
        if not n:
            head, sub = "No Days yet", "Day 1 starts with your next study session, or press Next Day to plan it first."
        elif a == b:
            head = f"Day {a} · {self._fmt_date(sel[0])}"
            sub = (f"Day {a} started {dt.datetime.fromtimestamp(sel[0]['s']).strftime('%A, %d %B %Y at %H:%M')}. "
                   f"Plan {hm(plan)} · tracked {hm(rep['used_s'])} ({pct_txt(rep['used_pct'])} of the plan)")
        else:
            head = f"Days {a} – {b}"
            sub = (f"Day {a} ({self._fmt_date(sel[0])}) to Day {b} ({self._fmt_date(sel[-1])}) · {b - a + 1} Days · "
                   f"plan {hm(plan)} · tracked {hm(rep['used_s'])} ({pct_txt(rep['used_pct'])} of the plan)")
        self.lbl_rng.config(text=head)
        self.lbl_sub.config(text=sub)
        self.stat["study"].config(text=hm(rep["study_s"]))
        self.statp["study"].config(text=(pct_txt(rep["study_s"] / plan) + " of plan") if plan else "")
        for k in DAY_CATS:
            i = rep["cats"][k]
            self.stat[k].config(text=hm(i["s"]))
            self.statp[k].config(text=(pct_txt(i["pct"]) + " of plan") if plan else "")
            self.sbar[k].set(min(1.0, i["pct"]), self.colors[k])
            self.stxt[k].config(text=f"{hm(i['s'])} · {pct_txt(i['pct'])}")
            self.ttxt[k].config(text=cat_note(i), fg=self._note_color(i))
        lg = app.daylog().get("legacy", {})
        old = lg.get("self", 0) + lg.get("lec", 0)
        self.lbl_legacy.config(text=(f"Earlier study from before Days were introduced: {hm(old)} "
                                     f"(not part of any Day)." if old >= 60 else ""))
        self._refresh_plan_card(recs, dh)
        self.draw_chart()

    def _refresh_plan_card(self, recs, dh):
        idx = self.focus_index()
        if idx is None:
            self.lbl_ptitle.config(text="No Day yet")
            for k, l in self.prow.items():
                l.config(text="Press Next Day to plan one." if k == "study" else "", fg=MUTED)
            self.bar.set(0.0, ACC)
            return
        r = range_report([recs[idx]], dh)
        self.lbl_ptitle.config(text=f"Day {idx + 1} · plan {hm(r['plan_s'])}")
        st_done = r["study_s"] >= r["study_target_s"]
        self.prow["study"].config(text=f"Study {hm(r['study_s'])} of {hm(r['study_target_s'])} "
                                       f"{'target' if r['study_has_target'] else 'plan'} ({pct_txt(r['study_pct'])})",
                                  fg=GOOD if st_done else TEXT)
        for k in DAY_CATS:
            i = r["cats"][k]
            note = cat_note(i)
            tgt = f" of {hm(i['target_s'])}" if i["target_s"] > 0 else ""
            self.prow[k].config(text=f"{DAY_NAMES[k]} {hm(i['s'])}{tgt}" + (f" · {note}" if note else ""),
                                fg=self._note_color(i) if note else MUTED)
        self.bar.set(min(1.0, r["study_pct"]), GOOD if st_done else ACC)

    def on_hover(self, e):
        nh = None
        if e is not None:
            for x0, x1, num, _rec in self.hits:
                if x0 <= e.x < x1:
                    nh = num
                    break
        if nh != self.hover:
            self.hover = nh
            self.draw_chart()

    def draw_chart(self):
        cv, app = self.cv, self.app
        cv.delete("all")
        self.hits = []
        w, h = cv.winfo_width(), cv.winfo_height()
        if w < 80 or h < 80:
            return
        recs = app.day_recs()
        a, b = self.rng
        sel = recs[a - 1:b] if recs and a else []
        if not sel:
            cv.create_text(w / 2, h / 2, text="No Days yet. Start a session and your first Day appears here.",
                           fill=MUTED, font=(FONT, 10))
            return
        n = len(sel)
        dh = app.day_len() / 3600.0
        mx = max(max(max(day_total(r) / 3600, plan_of(r, dh)["h"]) for r in sel), 1.0)
        left, pad_b, pad_t = 34, 40, 22
        plot_h = h - pad_b - pad_t
        y_base = h - pad_b
        step = 1 if mx <= 6 else (2 if mx <= 14 else 4)
        for g in range(step, int(mx) + 1, step):
            y = y_base - plot_h * g / mx
            cv.create_line(left, y, w, y, fill=BORDER, dash=(2, 4))
            cv.create_text(left - 8, y, text=f"{g}h", fill=MUTED, font=(FONT, 8), anchor="e")
        cv.create_line(left, y_base, w, y_base, fill=BORDER)
        avail = w - left - 6
        slot = min(avail / n, 96.0)
        x_start = left + (avail - slot * n) / 2
        every = max(1, int(math.ceil(34.0 / slot)))
        open_n = app.cur_day()[0] if app.cur_day() else -1
        for i, r in enumerate(sel):
            num = a + i
            sx0 = x_start + i * slot
            x0, x1 = sx0 + slot * 0.18, sx0 + slot * 0.82
            self.hits.append((sx0, sx0 + slot, num, r))
            y = y_base
            for k in DAY_CATS:
                hh = r[k] / 3600
                if hh > 0:
                    y2 = y - plot_h * hh / mx
                    cv.create_rectangle(x0, y2, x1, y, fill=self.colors[k], outline="")
                    y = y2
            yp = y_base - plot_h * plan_of(r, dh)["h"] / mx
            cv.create_line(x0 - 3, yp, x1 + 3, yp, fill=MUTED, dash=(3, 3))
            if day_total(r) > 0 and slot >= 26:
                cv.create_text((x0 + x1) / 2, y - 9, text=f"{day_total(r) / 3600:.1f}", fill=TEXT,
                               font=(FONT, 8, "bold"))
            if i % every == 0 or n == 1:
                cur = num == open_n
                cv.create_text((x0 + x1) / 2, h - 22, text=f"Day {num}" if slot >= 44 else f"D{num}",
                               fill=TEXT if cur else MUTED, font=(FONT, 8, "bold" if cur else "normal"))
                cv.create_text((x0 + x1) / 2, h - 9, text=self._fmt_date(r), fill=TEXT if cur else MUTED,
                               font=(FONT, 8, "bold" if cur else "normal"))
        self._draw_tooltip(w, h, dh)

    def _draw_tooltip(self, w, h, dh):
        hit = next((x for x in self.hits if x[2] == self.hover), None)
        if not hit:
            return
        sx0, sx1, num, rec = hit
        lines = day_lines(rec, num, dh)
        bw = max(len(t) for t, _ in lines) * 6.3 + 22
        bh = len(lines) * 17 + 12
        x = sx1 + 4
        if x + bw > w - 4:
            x = sx0 - bw - 4
        x = max(4, x)
        y = max(4, min(8, h - bh - 4))
        cv = self.cv
        cv.create_rectangle(x, y, x + bw, y + bh, fill=SURFACE2, outline=BORDER)
        for i, (t, c) in enumerate(lines):
            cv.create_text(x + 10, y + 12 + i * 17, text=t, anchor="w",
                           fill=self.colors[c] if c else TEXT, font=(FONT, 9, "bold" if i == 0 else "normal"))


# ----------------------------------------------------------------- live recolouring (Invert colors)
COLOR_OPTS = ("bg", "fg", "background", "foreground", "activebackground", "activeforeground",
              "highlightbackground", "highlightcolor", "insertbackground", "selectbackground",
              "selectforeground", "troughcolor", "disabledforeground", "selectcolor", "readonlybackground")


def recolor(widget, mp):
    """Walk the whole widget tree (main window AND the lock screen) and swap every colour found in `mp`."""
    try:
        keys = widget.keys()
    except Exception:
        keys = ()
    for opt in COLOR_OPTS:
        if opt in keys:
            try:
                cur = str(widget.cget(opt)).lower()
                if cur in mp:
                    widget.configure(**{opt: mp[cur]})
            except Exception:
                pass
    if isinstance(widget, Btn):
        widget._draw()                       # buttons repaint themselves from BTN_KINDS
    elif isinstance(widget, Bar):
        widget.redraw()
    elif isinstance(widget, tk.Canvas):
        for item in widget.find_all():
            for opt in ("fill", "outline"):
                try:
                    cur = str(widget.itemcget(item, opt)).lower()
                    if cur in mp:
                        widget.itemconfigure(item, **{opt: mp[cur]})
                except Exception:
                    pass
    for child in widget.winfo_children():
        recolor(child, mp)


# ----------------------------------------------------------------- application
LOCK_ATTRS = ("l_exit", "l_startbrk", "l_need", "l_ring", "l_msg", "l_entry", "l_lb", "l_count", "l_play", "l_vol", "lv_doubt", "l_prayer",
              "l_extra", "v_ext", "calc_box", "l_audio_lbl", "l_inv", "l_break")


class App:
    pause_kind = "prayer"          # prayer | break (why a paused session is paused)

    @property
    def audio(self):
        """The active study-audio source: a YouTube link wins over a file."""
        return self.yt_audio if self.yt_audio.loaded else self.file_audio

    def __init__(self, root):
        self.root = root
        self.data = load_data()
        set_theme("light" if self.data["settings"].get("invert") else "dark")
        self.file_audio = Audio()
        self.yt_audio = YtAudio()
        self.blocker = KeyBlocker()

        self.phase = "idle"       # idle | study | break | paused
        self.mode = "self"        # self | lecture
        self.cycle = 0
        self.cycles = 1
        self.study_min = 50
        self.break_min = 10
        self.phase_total = 1
        self.phase_end = 0.0
        self.end_msg = ""
        self.resume_phase = "study"
        self.paused_rem = 0.0
        self.paused_at = 0.0
        self.pause_kind = "prayer"    # prayer | break: why the session is paused (counted separately)
        self.last_tick = time.time()
        self.last_save = time.time()
        self.lock = None

        # lecture
        self.q_cmds = queue.Queue()
        self.q_doubts = queue.Queue()
        self.server = None
        self.player = None
        self.player_started = 0.0
        self.player_fail = 0
        self.lec_active = False
        self.pdf_notices = []
        self.player_helper = False   # True: the web page runs off-screen only to play YouTube audio
        self.player_kind = None      # None | 'lecture' | 'pdf'
        self.pdf_list = []
        self.pdf_rev = 0             # grows whenever a PDF is added while the study room is open
        self.pdf_focus = -1          # index of the PDF the room should show after such a change
        self.ds_pending = False      # the lock screen asked the room to open Doubt Solving
        self.ai_proc = None          # the AI helper window (own process), if open
        self.chrome_wins = set()     # Chrome windows opened from Doubt Solving
        self.chrome_pending = None   # (windows that existed before, deadline) while waiting for the new window
        self.study_wait = False      # the study time is over, the room stays open until the student presses Exit
        self.audio_was_playing = False
        self.lec_vid = None
        self.lec_queue = []          # [{"url", "id", "t0"}] for the running lecture session
        self.lec_pos = {}            # live positions reported by the player {video id: seconds}
        self.lec_list_dirty = False
        self.player_closed = False   # Sangharsh: the user closed the study window on purpose

        root.title(APP_NAME)
        root.geometry("1060x780")
        root.minsize(980, 720)
        root.configure(bg=BG)
        root.protocol("WM_DELETE_WINDOW", self.on_close)

        self.updater = Updater()
        self.updater.cleanup()
        self.build_ui()

        s = self.data["settings"]["self"]
        self.file_audio.volume = self.yt_audio.volume = s["volume"]
        avid = parse_youtube(s.get("audio_url", ""))[0]
        if avid:
            self.yt_audio.load(avid, self.data["settings"]["lecture"]["titles"].get(avid, ""))
            self.fetch_title(avid)
        elif s["audio"]:
            self.file_audio.load(s["audio"])
        self.refresh_audio_label()

        self.refresh_doubts()
        self.refresh_pdf_list()
        self.views["lecture"].refresh_lec_list()
        for u in self.data["settings"]["lecture"]["queue"]:
            vid = parse_youtube(u)[0]
            if vid and vid not in self.data["settings"]["lecture"]["titles"]:
                self.fetch_title(vid)
        self.refresh_progress()
        dark_titlebar(root, THEME == "dark")
        self.sync_mode_ui()
        self.show_page("self")
        if self.updater.frozen:
            root.after(5000, self.updater.check)       # quiet check a few seconds after start
        self.tick()

    # ---------- layout
    def build_ui(self):
        side = tk.Frame(self.root, bg=SIDEBAR, width=224)
        side.pack(side="left", fill="y")
        side.pack_propagate(False)
        logo = tk.Frame(side, bg=SIDEBAR)
        logo.pack(fill="x", padx=22, pady=(28, 26))
        tk.Label(logo, text=APP_NAME, bg=SIDEBAR, fg=TEXT, font=(FONT, 18, "bold")).pack(anchor="w")
        tk.Label(logo, text="Deep focus sessions", bg=SIDEBAR, fg=MUTED, font=(FONT, 9)).pack(anchor="w", pady=(2, 0))

        mf = tk.Frame(side, bg=SIDEBAR)
        mf.pack(fill="x", padx=14, pady=(0, 14))
        tk.Label(mf, text="MODE", bg=SIDEBAR, fg=MUTED, font=(FONT, 8, "bold")).pack(anchor="w", padx=2)
        self.mode_btns = {}
        mrow = tk.Frame(mf, bg=SIDEBAR)
        mrow.pack(fill="x", pady=(4, 0))
        for k, label in (("tapasya", "Tapasya"), ("sangharsh", "Sangharsh")):
            b = Btn(mrow, label, lambda k=k: self.switch_tmode(k), "secondary", size=9, padx=6, pady=7)
            b.pack(side="left", fill="x", expand=True, padx=(0, 4 if k == "tapasya" else 0))
            self.mode_btns[k] = b
        self.lbl_mode = tk.Label(mf, text="", bg=SIDEBAR, fg=MUTED, font=(FONT, 8), wraplength=190,
                                 justify="left", anchor="w")
        self.lbl_mode.pack(fill="x", padx=2, pady=(6, 0))

        self.nav = {}
        for key, label in (("self", "Self Study"), ("lecture", "Lecture"), ("calc", "Calculator"),
                           ("stopwatch", "Stopwatch"), ("progress", "Progress")):
            self._nav_item(side, key, label)
        Btn(side, "My planner (sheet)", self.open_planner, "primary", size=10, padx=12, pady=9).pack(
            side="top", fill="x", padx=14, pady=(16, 0))

        box = tk.Frame(side, bg=BORDER)
        box.pack(side="bottom", fill="x", padx=14, pady=16)
        self.upd_btn = Btn(side, "Check for updates", self.on_update_click, "secondary", size=9, padx=12, pady=7)
        self.upd_btn.pack(side="bottom", fill="x", padx=14)
        self.upd_lbl = tk.Label(side, text="", bg=SIDEBAR, fg=MUTED, font=(FONT, 8), wraplength=190,
                                justify="left", anchor="w")
        self.upd_lbl.pack(side="bottom", fill="x", padx=16, pady=(0, 6))
        self.inv_btn = Btn(side, "Invert colors", self.toggle_invert, "secondary", size=9, padx=12, pady=7)
        self.inv_btn.pack(side="bottom", fill="x", padx=14, pady=(0, 8))
        Btn(side, "Doubt Solving sites", self.edit_ds_sites, "secondary", size=9, padx=12, pady=7).pack(
            side="bottom", fill="x", padx=14, pady=(0, 8))
        inner = tk.Frame(box, bg=SURFACE, padx=14, pady=12)
        inner.pack(fill="x", padx=1, pady=1)
        tk.Label(inner, text="THIS DAY", bg=SURFACE, fg=MUTED, font=(FONT, 8, "bold")).pack(anchor="w")
        self.side_today = tk.Label(inner, text="0h 00m", bg=SURFACE, fg=TEXT, font=(FONT, 15, "bold"))
        self.side_today.pack(anchor="w")
        tk.Label(inner, text="STREAK", bg=SURFACE, fg=MUTED, font=(FONT, 8, "bold")).pack(anchor="w", pady=(8, 0))
        self.side_streak = tk.Label(inner, text="0 days", bg=SURFACE, fg=GOOD, font=(FONT, 12, "bold"))
        self.side_streak.pack(anchor="w")

        self.content = tk.Frame(self.root, bg=BG)
        self.content.pack(side="left", fill="both", expand=True, padx=30, pady=24)
        self.views = {"self": SessionView(self.content, self, "self"),
                      "lecture": SessionView(self.content, self, "lecture")}
        self.sw_view = StopwatchView(self.content, self)
        self.calc_view = CalcView(self.content, self)
        self.prog_view = ProgressView(self.content, self)
        self.pages = {"self": self.views["self"], "lecture": self.views["lecture"], "calc": self.calc_view,
                      "stopwatch": self.sw_view, "progress": self.prog_view}
        self.current_page = None

    def _nav_item(self, parent, key, label):
        row = tk.Frame(parent, bg=SIDEBAR, cursor="hand2")
        row.pack(fill="x", pady=1)
        bar = tk.Frame(row, width=3, bg=SIDEBAR)
        bar.pack(side="left", fill="y")
        lab = tk.Label(row, text=label, bg=SIDEBAR, fg=MUTED, font=(FONT, 11, "bold"),
                       anchor="w", padx=19, pady=11)
        lab.pack(side="left", fill="x", expand=True)
        self.nav[key] = (row, bar, lab)
        for wdg in (row, bar, lab):
            wdg.bind("<Button-1>", lambda e, k=key: self.show_page(k))
            wdg.bind("<Enter>", lambda e, k=key: self._nav_hover(k, True))
            wdg.bind("<Leave>", lambda e, k=key: self._nav_hover(k, False))

    def _nav_hover(self, key, on):
        if key == self.current_page:
            return
        row, bar, lab = self.nav[key]
        c = BG if on else SIDEBAR
        for wdg in (row, bar, lab):
            wdg.config(bg=c)

    def show_page(self, name):
        for page in self.pages.values():
            page.pack_forget()
        self.pages[name].pack(fill="both", expand=True)
        self.current_page = name
        for k, (row, bar, lab) in self.nav.items():
            active = k == name
            row.config(bg=SURFACE if active else SIDEBAR)
            lab.config(bg=SURFACE if active else SIDEBAR, fg=TEXT if active else MUTED)
            bar.config(bg=(VIOLET if k == "lecture" else ACC) if active else SIDEBAR)
        if name == "progress":
            self.prog_view.refresh()

    # ---------- Tapasya / Sangharsh
    @property
    def tmode(self):
        m = self.data["settings"].get("tmode")
        return m if m in ("tapasya", "sangharsh") else "tapasya"

    def lock_enabled(self):
        """The ONE switch for every lock-related behaviour: lock screen, key blocker, topmost full-screen
        player, 'cannot quit while studying'. Sangharsh mode never touches any of them."""
        return self.tmode == "tapasya"

    def sync_mode_ui(self):
        for k, b in self.mode_btns.items():
            b.set_kind(("primary" if k == "tapasya" else "success") if k == self.tmode else "secondary")
        self.lbl_mode.config(
            text=("Tapasya: strict. The screen locks during focus time." if self.lock_enabled()
                  else "Sangharsh: free. No lock, use your computer normally."))
        self.inv_btn.set_text("Normal colors" if THEME == "light" else "Invert colors")

    def switch_tmode(self, key):
        if key == self.tmode or key not in ("tapasya", "sangharsh"):
            return
        if key == "sangharsh" and self.phase != "idle":
            messagebox.showinfo(APP_NAME, "A session is running, so Tapasya mode cannot be switched off now.\n"
                                          "Finish or end the session first. (Sangharsh to Tapasya is always allowed.)")
            return
        self.data["settings"]["tmode"] = key
        save_data(self.data)
        self.sync_mode_ui()
        for v in self.views.values():
            v._last = None
        if key == "tapasya" and (self.phase == "study" or (self.phase == "paused" and self.resume_phase == "study")):
            self.engage_lock()          # a Sangharsh session that is already running becomes strict now

    def lecture_to_self(self):
        """In the middle of a lecture session: leave the lecture and carry on as SELF STUDY in Tapasya (locked).
        The remaining focus time and the cycle stay as they are; the lecture video stops, the self-study PDFs / audio open."""
        if self.mode != "lecture" or not (self.phase == "study" or (self.phase == "paused" and self.resume_phase == "study")):
            return
        self._kill_player()
        self.lec_active = False
        self.mode = "self"
        self.data["settings"]["tmode"] = "tapasya"
        save_data(self.data)
        self.pdf_list = self.pdf_paths("self")
        self.pdf_rev += 1
        if self.pdf_list or self.yt_audio.loaded:
            self.player_kind = "room"
            self.player_helper = not self.pdf_list
        else:
            self.player_kind = None
            self.player_helper = False
        self.player_closed = False
        self.player_fail = 0
        self.player_started = 0
        if not self.lock:
            self.open_lock()
            self.root.withdraw()
        if self.lock and hasattr(self, "l_msg"):
            self.l_msg.config(text=("Opening your self-study room\u2026 (2\u20135 seconds)" if self.player_kind
                                    else "Self study. Stay focused. Write doubts below and clear them in your break."))
        if self.yt_audio.loaded and not self.yt_audio.playing:
            self.yt_audio.start()
        self.sync_mode_ui()
        for v in self.views.values():
            v._last = None

    def engage_lock(self):
        """Sangharsh -> Tapasya in the middle of a focus session: lock the screen right away."""
        if self.lock:
            return
        self._kill_player()                       # the normal-window player is replaced by the full-screen one
        self.player_closed = False
        self.player_fail = 0
        self.player_started = 0                   # lecture_tick() starts the full-screen player at once
        self.open_lock()
        if self.player_kind:
            self.l_msg.config(text="Opening your study room\u2026 (2\u20135 seconds)")
        self.root.withdraw()

    def dl_folders(self):
        h = os.path.expanduser("~")
        return [os.path.join(h, n) for n in ("Downloads", "Desktop", "Documents")]

    def dl_start(self):
        self.dl_t0 = time.time()
        self.dl_done = set()
        self.dl_sizes = {}
        self.dl_until = time.time() + 60

    def dl_tick(self, now):
        """A PDF downloaded in the AI / Google window shows up in the study room's PDF reader by itself.
        Watches the Downloads, Desktop and Documents folders while that window is open (and a minute after)."""
        if self.ai_alive():
            self.dl_until = now + 60
        elif now > getattr(self, "dl_until", 0):
            return
        if now - getattr(self, "_dl_chk", 0) < 1.0:
            return
        self._dl_chk = now
        t0 = getattr(self, "dl_t0", now) - 2
        done = self.__dict__.setdefault("dl_done", set())
        sizes = self.__dict__.setdefault("dl_sizes", {})
        for folder in self.dl_folders():
            try:
                entries = list(os.scandir(folder))
            except Exception:
                continue
            for e in entries:
                try:
                    if not e.name.lower().endswith(".pdf") or not e.is_file():
                        continue
                    st = e.stat()
                except Exception:
                    continue
                if st.st_mtime < t0 or e.path in done or st.st_size <= 0:
                    continue
                if sizes.get(e.path) == st.st_size:          # same size twice in a row: the download has finished
                    done.add(e.path)
                    if self._add_pdfs_runtime([e.path]) >= 0:
                        ds_log(f"downloaded PDF opened in the reader: {e.path}")
                        self._kill_ai()
                        self.dl_until = 0
                        return
                else:
                    sizes[e.path] = st.st_size

    def sheet_alive(self):
        p = getattr(self, "sheet_proc", None)
        return p is not None and p.poll() is None

    def open_planner(self):
        """The planner button (main window, lock screen, study room): the sheet in its own resizable window."""
        url = self.data["settings"].get("planner") or PLANNER_DEFAULT
        if not str(url).startswith(PLANNER_PREFIX):
            url = PLANNER_DEFAULT
        self._kill_sheet()
        cmd = [sys.executable]
        if not getattr(sys, "frozen", False):
            cmd.append(os.path.abspath(__file__))
        cmd += ["--sheet", url]
        try:
            self.sheet_proc = subprocess.Popen(cmd, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception as e:
            ds_log(f"planner launch error: {e}")
            self.sheet_proc = None

    def _kill_sheet(self):
        p = getattr(self, "sheet_proc", None)
        if p is not None:
            try:
                if p.poll() is None:
                    p.terminate()
            except Exception:
                pass
        self.sheet_proc = None

    def ai_alive(self):
        p = getattr(self, "ai_proc", None)
        return p is not None and p.poll() is None

    def open_ai(self, which):
        """The AI helper (Claude / ChatGPT) in the app's own window. Only when the student switched it on
        (between sessions) and only from inside Doubt Solving; the lock gives it the screen while it is open."""
        if which not in AI_SITES or not self.data["settings"].get("ai") or self.ai_alive():
            return
        if self.phase == "idle" or not self.lock_enabled():
            return
        cmd = [sys.executable]
        if not getattr(sys, "frozen", False):
            cmd.append(os.path.abspath(__file__))
        cmd += ["--ai", AI_SITES[which]]
        try:
            self.dl_start()
            self.ai_proc = subprocess.Popen(cmd, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception as e:
            print("ai launch error", e)
            self.ai_proc = None

    def chrome_alive(self):
        return any(win_window_alive(h) for h in list(getattr(self, "chrome_wins", ())))

    def open_chrome(self, url):
        """Tapasya only, switched on by the student between sessions: the study-checked Google search, shown in the
        app's OWN window (Edge WebView2, same window kind as the AI helper). That window is NOT filtered."""
        st = self.data["settings"]
        if not st.get("chrome") or self.phase == "idle" or not self.lock_enabled() or not str(url).startswith("https://www.google.com/search?q="):
            ds_log(f"chrome: request ignored (on={st.get('chrome')}, phase={self.phase}, lock={self.lock_enabled()})")
            return
        self._kill_ai()                              # one extra window at a time
        cmd = [sys.executable]
        if not getattr(sys, "frozen", False):
            cmd.append(os.path.abspath(__file__))
        cmd += ["--ai", url]
        try:
            self.dl_start()
            self.ai_proc = subprocess.Popen(cmd, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception as e:
            ds_log(f"google window launch error: {e}")
            self.ai_proc = None

    def chrome_tick(self):
        """Puts the new Chrome window in front of the study room (both are always-on-top), and notices when it closes."""
        p = getattr(self, "chrome_pending", None)
        if not p:
            return
        before, deadline = p
        new = win_chrome_windows() - before - set(self.chrome_wins)
        for h in new:
            self.chrome_wins.add(h)
            win_make_top(h)
        if new:
            ds_log(f"chrome: window found and put in front: {sorted(new)}")
        if time.time() > deadline or (new and time.time() > deadline - 17):
            if time.time() > deadline and not self.chrome_wins:
                ds_log("chrome: no new Chrome window appeared within 20 seconds")
            self.chrome_pending = None

    def _close_chrome(self):
        for h in list(getattr(self, "chrome_wins", ())):
            win_close(h)
        self.chrome_wins = set()
        self.chrome_pending = None

    def _kill_ai(self):
        if getattr(self, "ai_proc", None) is not None:
            try:
                if self.ai_proc.poll() is None:
                    self.ai_proc.terminate()
            except Exception:
                pass
        self.ai_proc = None

    def _kill_player(self):
        self._kill_sheet()
        self._kill_ai()
        self._close_chrome()
        if self.player is not None:
            try:
                if self.player.poll() is None:
                    self.player.terminate()
            except Exception:
                pass
        self.player = None

    def reopen_room(self):
        """Sangharsh: open the study window again after the user closed it."""
        if self.phase not in ("study", "paused") or not self.player_kind:
            return
        self.player_closed = False
        self.player_fail = 0
        self.launch_player()

    # ---------- invert colors
    def toggle_invert(self):
        self.set_invert(THEME == "dark")

    def set_invert(self, on):
        on = bool(on)
        new = "light" if on else "dark"
        self.data["settings"]["invert"] = on
        if new != THEME:
            mp = theme_map(THEME, new)
            set_theme(new)
            recolor(self.root, mp)               # main window and (if open) the lock screen
            for k, v in self.views.items():
                v.accent = ACC if k == "self" else VIOLET
                v._last = None
            self.prog_view.refresh()
            dark_titlebar(self.root, new == "dark")
            self.sync_mode_ui()
            if self.lock and hasattr(self, "l_inv"):
                self.l_inv.set_text("Normal colors" if on else "Invert colors")
        save_data(self.data)

    # ---------- data / progress
    def daylog(self):
        dl = self.data.get("daylog")
        if not (isinstance(dl, dict) and dl.get("v") == 1 and isinstance(dl.get("days"), list)
                and isinstance(dl.get("legacy"), dict)):
            dl = clean_daylog(dl, self.data.get("days"), self.data.get("days_lecture"))
            self.data["daylog"] = dl
        return dl

    def day_len(self):
        try:
            h = int(self.data["settings"].get("day_hours", DAY_HOURS_DEFAULT))
        except (KeyError, TypeError, ValueError):
            h = DAY_HOURS_DEFAULT
        return max(1, min(48, h)) * 3600

    def add_time(self, cat, sec, now=None):
        """Count `sec` seconds of self study / lecture / prayer / break in the current Day."""
        day_add(self.daylog(), cat, sec, time.time() if now is None else now, self.day_len())

    def add_study(self, sec, mode=None):
        mode = mode or self.mode
        self.add_time("lec" if mode == "lecture" else "self", sec)

    def day_recs(self):
        return day_numbered(self.daylog())

    def cur_day(self):
        """(number, record) of the Day that is running now, or None."""
        recs = self.day_recs()
        if not recs:
            return None
        now = time.time()
        r = recs[-1]
        if now < day_end(r, self.day_len() / 3600.0) or now - self.daylog().get("last", 0.0) <= 60:
            return len(recs), r
        return None

    def start_next_day(self, plan):
        """Start the next Day now (the 'Next Day' button). Returns its number."""
        rec = day_start_next(self.daylog(), plan, time.time())
        save_data(self.data)
        self.refresh_progress()
        return next((i + 1 for i, r in enumerate(self.day_recs()) if r is rec), None)

    def plan_dialog(self, mode):
        """mode 'next': start the next Day with its own hours, targets and limits. mode 'edit': change the plan of
        the Day shown on the Progress page."""
        recs = self.day_recs()
        dh = self.day_len() / 3600.0
        if mode == "edit":
            idx = self.prog_view.focus_index()
            if idx is None:
                messagebox.showinfo(APP_NAME, "There is no Day yet. Start a session or press Next Day.")
                return
            rec = recs[idx]
            base, title, ok_text = plan_of(rec, dh), f"Plan for Day {idx + 1}", "Save"
        else:
            rec = None
            base = plan_of(recs[-1], dh) if recs else clean_plan(None, dh)
            title = ok_text = f"Start Day {len(recs) + 1}"
        w = tk.Toplevel(self.root)
        w.title(title)
        w.configure(bg=BG)
        tk.Label(w, text=title, bg=BG, fg=TEXT, font=(FONT, 14, "bold")).pack(anchor="w", padx=18, pady=(16, 2))
        tk.Label(w, text=("Hours such as 4, 4.5, 4h30 or 1:30. Leave a target or limit empty if you don't want one.\n"
                          "Lecture and Self study have TARGETS (reach them). Prayer and Break have LIMITS (stay under them)."),
                 bg=BG, fg=MUTED, font=(FONT, 9), justify="left").pack(anchor="w", padx=18, pady=(0, 10))
        fields = (("h", "Day length (hours)"), ("lec", "Lecture target (hours)"), ("self", "Self study target (hours)"),
                  ("pray", "Prayer limit (hours)"), ("brk", "Break limit (hours)"))
        vars_ = {}
        grid = tk.Frame(w, bg=BG)
        grid.pack(anchor="w", padx=18)
        for r_, (k, label) in enumerate(fields):
            tk.Label(grid, text=label, bg=BG, fg=TEXT, font=(FONT, 10, "bold"), width=24, anchor="w").grid(
                row=r_, column=0, pady=4, sticky="w")
            vars_[k] = tk.StringVar(value=fmt_hours(base[k]))
            tk.Entry(grid, textvariable=vars_[k], width=10, bg=SURFACE2, fg=TEXT, insertbackground=TEXT, relief="flat",
                     font=(FONT, 11), justify="center").grid(row=r_, column=1, ipady=4, padx=(8, 0))
        msg = tk.Label(w, text="", bg=BG, fg=WARN, font=(FONT, 9), anchor="w", justify="left")
        msg.pack(fill="x", padx=18, pady=(8, 0))

        def ok():
            vals = {}
            for k, label in fields:
                v = parse_hours(vars_[k].get())
                if v is None or (k == "h" and v < 0.5):
                    msg.config(text=f"'{vars_[k].get()}' is not valid for {label}. "
                                    + ("Use at least 0.5 hours." if k == "h" else "Use hours such as 4, 4.5 or 1:30 (up to 48)."))
                    return
                vals[k] = v
            plan = clean_plan(vals)
            if rec is not None:
                rec["plan"] = plan
                save_data(self.data)
                self.refresh_progress()
            else:
                self.start_next_day(plan)
                self.prog_view.view, self.prog_view.off = "day", 0
                self.refresh_progress()
            w.destroy()

        row = tk.Frame(w, bg=BG)
        row.pack(fill="x", padx=18, pady=(8, 16))
        Btn(row, ok_text, ok, "primary").pack(side="left")
        Btn(row, "Cancel", w.destroy, "secondary").pack(side="right")

    def streaks(self):
        return day_streaks(self.day_recs(), time.time(), self.day_len(), STREAK_MIN_MINUTES * 60)

    def refresh_progress(self):
        cur, _ = self.streaks()
        cd = self.cur_day()
        self.side_today.config(text=hm(day_study(cd[1])) if cd else "0h 00m")
        self.side_streak.config(text=f"{cur} day{'s' if cur != 1 else ''}")
        if self.current_page == "progress":
            self.prog_view.refresh()

    def edit_day_settings(self):
        """Day length, the date Day 1 starts on, and a full reset (start fresh from Day 1)."""
        st = self.data["settings"]
        w = tk.Toplevel(self.root)
        w.title("Day settings")
        w.configure(bg=BG)
        tk.Label(w, text="A Day starts with your first study session. This is the length of the FIRST Day; every later Day\n"
                         "copies the previous Day's plan. Change a Day's hours and targets with Edit plan, or start the\n"
                         "next Day early with the Next Day button. A session still running when the time is over stays\n"
                         "in its Day; the next session starts the next Day.",
                 bg=BG, fg=MUTED, font=(FONT, 9), justify="left").pack(anchor="w", padx=16, pady=(14, 8))
        s_len = Stepper(w, "FIRST DAY LENGTH (HOURS)", max(1, min(48, int(st.get("day_hours", DAY_HOURS_DEFAULT)))), 1, 48, bg=BG)
        s_len.pack(anchor="w", padx=16)
        tk.Label(w, text="Day 1 starts on (YYYY-MM-DD or DD-MM-YYYY, empty = from the first recorded Day):", bg=BG,
                 fg=TEXT, font=(FONT, 10, "bold")).pack(anchor="w", padx=16, pady=(14, 4))
        d1 = tk.StringVar(value=self.daylog().get("day1", ""))
        row = tk.Frame(w, bg=BG)
        row.pack(anchor="w", padx=16)
        tk.Entry(row, textvariable=d1, width=16, bg=SURFACE2, fg=TEXT, insertbackground=TEXT, relief="flat",
                 font=(FONT, 11)).pack(side="left", ipady=4)
        Btn(row, "Today", lambda: d1.set(dt.date.today().isoformat()), "secondary", size=9, padx=10, pady=4).pack(
            side="left", padx=(8, 0))
        msg = tk.Label(w, text="", bg=BG, fg=WARN, font=(FONT, 9), anchor="w")
        msg.pack(fill="x", padx=16, pady=(6, 0))

        def save():
            iso = parse_day1(d1.get())
            if iso is None:
                msg.config(text="That date is not valid. Use YYYY-MM-DD, for example 2026-11-29.")
                return
            st["day_hours"] = s_len.get()
            self.daylog()["day1"] = iso
            save_data(self.data)
            self.refresh_progress()
            w.destroy()

        def reset():
            if self.reset_days():
                w.destroy()

        brow = tk.Frame(w, bg=BG)
        brow.pack(fill="x", padx=16, pady=(8, 6))
        Btn(brow, "Save", save, "primary").pack(side="left")
        Btn(brow, "Cancel", w.destroy, "secondary").pack(side="right")
        tk.Frame(w, bg=BORDER, height=1).pack(fill="x", padx=16, pady=(8, 8))
        Btn(w, "Reset everything and start fresh from Day 1", reset, "danger").pack(anchor="w", padx=16, pady=(0, 14))

    def reset_days(self):
        """Delete all study history; the next session is Day 1 again."""
        if self.phase != "idle":
            messagebox.showinfo(APP_NAME, "Reset between sessions, not during one.")
            return False
        if not messagebox.askyesno(APP_NAME, "Delete ALL Days and all study history, and start fresh?\n\n"
                                              "Your next session will be Day 1. This cannot be undone."):
            return False
        self.data["daylog"] = new_daylog()
        self.data["days"], self.data["days_lecture"] = {}, {}
        save_data(self.data)
        self.refresh_progress()
        return True

    # ---------- audio
    def pick_audio(self):
        path = filedialog.askopenfilename(
            title="Choose study audio",
            filetypes=[("Audio files", "*.mp3 *.wav *.wma *.m4a"), ("All files", "*.*")])
        if not path:
            return
        if self.file_audio.load(path):
            self.yt_audio.clear()
            st = self.data["settings"]["self"]
            st["audio"], st["audio_url"] = path, ""
            save_data(self.data)
            self.refresh_audio_label()
            self.sync_audio_buttons()
        else:
            messagebox.showerror(APP_NAME, "This file could not be loaded. Please try an MP3 or WAV file.")

    def set_yt_audio(self):
        v = self.views["self"]
        url = v.v_ayt.get().strip()
        vid, _ = parse_youtube(url)
        if not vid:
            v.lbl_audio.config(text="This does not look like a single YouTube video link.", fg=WARN)
            return
        self.file_audio.pause()
        self.file_audio.close()
        st = self.data["settings"]["self"]
        st["audio"], st["audio_url"] = "", url
        self.yt_audio.load(vid, self.data["settings"]["lecture"]["titles"].get(vid, ""))
        self.fetch_title(vid)
        v.v_ayt.set("")
        save_data(self.data)
        self.refresh_audio_label()
        self.sync_audio_buttons()

    def clear_yt_audio(self):
        self.yt_audio.clear()
        self.data["settings"]["self"]["audio_url"] = ""
        save_data(self.data)
        self.refresh_audio_label()
        self.sync_audio_buttons()

    def refresh_audio_label(self):
        v = self.views["self"]
        if self.yt_audio.loaded:
            self.yt_audio.title = self.data["settings"]["lecture"]["titles"].get(self.yt_audio.vid, self.yt_audio.title)
            v.audio_name.set(self.yt_audio.path)
            hint = ("The video stays hidden. It plays during focus sessions and repeats until the session ends."
                    if not self.yt_audio.err else self.yt_audio.err)
            v.lbl_audio.config(text=hint, fg=MUTED if not self.yt_audio.err else WARN)
        elif self.file_audio.loaded:
            v.audio_name.set(os.path.basename(self.file_audio.path))
            v.lbl_audio.config(text="Plays during focus sessions and repeats. Or paste a YouTube link below "
                                    "to use its sound.", fg=MUTED)
        else:
            v.audio_name.set("No audio selected")
            v.lbl_audio.config(text="Choose a file, or paste a YouTube link: only its sound plays, and it repeats.",
                               fg=MUTED)
        if self.lock and hasattr(self, "l_audio_lbl"):
            self.l_audio_lbl.config(text=self.audio.path if self.audio.loaded else "No audio selected")

    def toggle_audio(self):
        if not self.audio.loaded:
            if self.lock:
                return
            self.pick_audio()
            if not self.audio.loaded:
                return
        if self.audio is self.yt_audio and not (self.lock and self.player is not None):
            messagebox.showinfo(APP_NAME, "YouTube audio plays during your focus sessions. "
                                          "Press Start to hear it.")
            return
        if self.audio.playing:
            self.audio.pause()
        else:
            self.audio.start()
        self.sync_audio_buttons()

    def on_volume(self, v):
        self.file_audio.set_volume(float(v))
        self.yt_audio.set_volume(float(v))
        self.data["settings"]["self"]["volume"] = int(float(v))

    def sync_audio_buttons(self):
        txt = "Pause" if self.audio.playing else "Play"
        self.views["self"].btn_play.set_text(txt)
        if self.lock and hasattr(self, "l_play"):
            self.l_play.set_text(txt)

    # ---------- PDFs (separate list for each mode)
    def pdf_paths(self, mode=None):
        mode = mode or self.mode
        return [p for p in self.data["settings"][mode]["pdfs"] if os.path.exists(p)]

    def add_pdfs(self, mode):
        paths = filedialog.askopenfilenames(title="Choose PDF files", filetypes=[("PDF files", "*.pdf")])
        if not paths:
            return
        lst = self.data["settings"][mode]["pdfs"]
        for p in paths:
            p = os.path.normpath(p)
            if p not in lst:
                lst.append(p)
        save_data(self.data)
        self.refresh_pdf_list()

    def _add_pdfs_runtime(self, paths):
        """Add PDFs to the running session (any thread). Returns the index of the first one, or -1."""
        first = -1
        added = []
        for p in paths or []:
            p = os.path.normpath(str(p))
            if not os.path.isfile(p) or not p.lower().endswith(".pdf"):
                continue
            if p not in self.pdf_list:
                self.pdf_list.append(p)
                added.append(p)
            if first < 0:
                first = self.pdf_list.index(p)
        if first >= 0:
            self.pdf_focus = first
            self.pdf_rev += 1
            if added:
                self.q_cmds.put(("pdfadd", added))     # remembered in the list of this mode (main thread saves it)
        return first

    def _pick_pdf_paths(self):
        """The file dialog runs in its own small process, so that it appears above the lock screen and the full-screen
        room (a dialog of this process would stay hidden behind them). Returns the chosen paths."""
        out = os.path.join(tempfile.gettempdir(), f"studylock_pick_{secrets.token_hex(4)}.json")
        cmd = [sys.executable]
        if not getattr(sys, "frozen", False):
            cmd.append(os.path.abspath(__file__))
        cmd += ["--pick-pdf", out]
        try:
            subprocess.run(cmd, timeout=1800, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            with open(out, "r", encoding="utf-8") as f:
                paths = json.load(f)
        except Exception:
            paths = []
        try:
            os.remove(out)
        except Exception:
            pass
        return paths if isinstance(paths, list) else []

    def pick_pdf_external(self):
        """Called from the room (server thread). Returns the index of the first chosen PDF or -1."""
        return self._add_pdfs_runtime(self._pick_pdf_paths())

    def read_pdf_now(self):
        """Choose a PDF from the PC and read it in the study room - works in Tapasya (also while locked)
        and in Sangharsh, during a session. The dialog opens in its own process (above the lock screen) and the
        window stays responsive meanwhile."""
        if self.phase == "idle":
            messagebox.showinfo(APP_NAME, "Start a session first. PDFs you add with 'Add PDF' open in the reader.")
            return
        if getattr(self, "pdf_picking", False):
            return
        self.pdf_picking = True

        def work():
            try:
                paths = self._pick_pdf_paths()
            except Exception:
                paths = []
            self.q_cmds.put(("pdfpicked", paths))
        threading.Thread(target=work, daemon=True).start()

    def finish_read_pdf(self, paths):
        self.pdf_picking = False
        if not paths:
            return
        if self._add_pdfs_runtime(paths) < 0:
            return
        alive = self.player is not None and self.player.poll() is None and not self.player_helper
        if alive:
            return                                   # the open room notices the new PDF by itself
        self.player_kind = "room"
        self.player_helper = False
        self.player_closed = False
        self.player_fail = 0
        self._kill_player()
        self.launch_player()

    def save_ds_pdf(self, data, name):
        """A PDF found through Doubt Solving (e.g. an NCERT chapter) is opened in the normal PDF reader."""
        try:
            folder = os.path.join(os.path.expanduser("~"), ".study_lock_doubt_pdfs")
            os.makedirs(folder, exist_ok=True)
            safe = re.sub(r"[^A-Za-z0-9._-]", "_", name).lstrip(".")[:80] or "document.pdf"
            if not safe.lower().endswith(".pdf"):
                safe += ".pdf"
            p = os.path.join(folder, safe)
            with open(p, "wb") as f:
                f.write(data)
            return self._add_pdfs_runtime([p]) >= 0
        except Exception:
            return False

    def _ensure_room(self):
        alive = self.player is not None and self.player.poll() is None and not self.player_helper
        if alive:
            return
        self.player_kind = "room"
        self.player_helper = False
        self.player_closed = False
        self.player_fail = 0
        self._kill_player()
        self.launch_player()

    def open_doubt_solving(self):
        """Tapasya only: the DOUBT SOLVING button of the lock screen. Opens the room with the study-only browser."""
        if self.phase == "idle" or not self.lock_enabled():
            return
        alive = self.player is not None and self.player.poll() is None and not self.player_helper
        if not alive and not getattr(self, "ds_room_temp", False):
            # the room is opened only for Doubt Solving: remember how it was, to go back to the lock screen afterwards
            self.ds_room_temp = True
            self.ds_prev_room = (self.player_kind, self.player_helper)
        self.ds_pending = True
        self._ensure_room()

    def ds_left(self):
        """The student left Doubt Solving. If the study room was opened only for it (nothing else to show in it), close
        the room again: back to the lock screen, as it was before."""
        if not getattr(self, "ds_room_temp", False):
            return
        self.ds_room_temp = False
        if self.pdf_list or self.lec_active or self.phase not in ("study", "paused"):
            return                                   # a PDF was opened (or a lecture runs): the room is needed
        kind, helper = getattr(self, "ds_prev_room", (None, False))
        self.player_kind, self.player_helper = kind, helper
        self.player_closed = False
        self.player_fail = 0
        self.player_started = 0
        self._kill_player()                          # a helper room (audio only) is started again by the lock loop

    def edit_ds_sites(self):
        """Main window: the allow-lists of Doubt Solving. Only between sessions, so it cannot be loosened while locked."""
        if self.phase != "idle":
            messagebox.showinfo(APP_NAME, "Change the Doubt Solving sites between sessions, not during one.")
            return
        cfg = self.data["settings"].setdefault("ds", {"domains": [], "channels": []})
        w = tk.Toplevel(self.root)
        w.title("Doubt Solving - allowed sites")
        w.configure(bg=BG)
        tk.Label(w, text="Websites allowed in Doubt Solving (one per line)", bg=BG, fg=TEXT, font=(FONT, 11, "bold")).pack(
            anchor="w", padx=16, pady=(14, 4))
        t1 = tk.Text(w, width=52, height=7, bg=SURFACE2, fg=TEXT, insertbackground=TEXT, relief="flat", font=(FONT, 10))
        t1.pack(padx=16)
        t1.insert("1.0", "\n".join(cfg.get("domains") or DS_DEFAULT_DOMAINS))
        tk.Label(w, text="Trusted YouTube channels (part of the name, one per line)", bg=BG, fg=TEXT,
                 font=(FONT, 11, "bold")).pack(anchor="w", padx=16, pady=(12, 4))
        t2 = tk.Text(w, width=52, height=4, bg=SURFACE2, fg=TEXT, insertbackground=TEXT, relief="flat", font=(FONT, 10))
        t2.pack(padx=16)
        t2.insert("1.0", "\n".join(cfg.get("channels") or DS_DEFAULT_CHANNELS))
        tk.Label(w, text="Only add study sites. Anything you add here can be opened while the screen is locked.",
                 bg=BG, fg=MUTED, font=(FONT, 9)).pack(anchor="w", padx=16, pady=(8, 0))
        ai_var = tk.BooleanVar(value=bool(self.data["settings"].get("ai")))
        tk.Checkbutton(w, text="Allow the AI helper (Claude / ChatGPT) inside Doubt Solving", variable=ai_var, bg=BG, fg=TEXT,
                       selectcolor=SURFACE2, activebackground=BG, activeforeground=TEXT, font=(FONT, 10)).pack(
            anchor="w", padx=16, pady=(8, 0))
        tk.Label(w, text="AI answers are not limited to study topics. Off by default; you can only change it between sessions.",
                 bg=BG, fg=MUTED, font=(FONT, 9)).pack(anchor="w", padx=16)
        tk.Label(w, text="Planner sheet link (Google Sheets):", bg=BG, fg=MUTED, font=(FONT, 9)).pack(anchor="w", padx=16, pady=(8, 0))
        pl_var = tk.StringVar(value=self.data["settings"].get("planner") or PLANNER_DEFAULT)
        tk.Entry(w, textvariable=pl_var, width=60, bg=SURFACE2, fg=TEXT, insertbackground=TEXT, relief="flat").pack(
            anchor="w", padx=16, ipady=3)
        ch_var = tk.BooleanVar(value=bool(self.data["settings"].get("chrome")))
        tk.Checkbutton(w, text="Allow Google search from Doubt Solving (opens in this app's own window)", variable=ch_var, bg=BG, fg=TEXT,
                       selectcolor=SURFACE2, activebackground=BG, activeforeground=TEXT, font=(FONT, 10)).pack(
            anchor="w", padx=16, pady=(8, 0))
        tk.Label(w, text="Google pages are NOT limited to study topics - the study filter only checks what you search. Off by default.",
                 bg=BG, fg=MUTED, font=(FONT, 9)).pack(anchor="w", padx=16)

        def save(reset=False):
            if reset:
                cfg["domains"], cfg["channels"] = [], []
            else:
                d = parse_ds_lines(t1.get("1.0", "end"), "domains")
                c = parse_ds_lines(t2.get("1.0", "end"), "channels")
                cfg["domains"] = [] if sorted(d) == sorted(DS_DEFAULT_DOMAINS) else d
                cfg["channels"] = [] if sorted(c) == sorted(DS_DEFAULT_CHANNELS) else c
            self.data["settings"]["ai"] = bool(ai_var.get())
            self.data["settings"]["chrome"] = bool(ch_var.get())
            pu = str(pl_var.get()).strip()
            self.data["settings"]["planner"] = pu[:600] if pu.startswith(PLANNER_PREFIX) else PLANNER_DEFAULT
            save_data(self.data)
            w.destroy()

        row = tk.Frame(w, bg=BG)
        row.pack(fill="x", padx=16, pady=14)
        Btn(row, "Save", lambda: save(False), "primary").pack(side="left")
        Btn(row, "Restore the default list", lambda: save(True), "secondary").pack(side="left", padx=(8, 0))
        Btn(row, "Cancel", w.destroy, "secondary").pack(side="right")

    def remove_pdf(self, mode, listbox):
        sel = listbox.curselection()
        if not sel:
            messagebox.showinfo(APP_NAME, "Select a PDF in the list first.")
            return
        del self.data["settings"][mode]["pdfs"][sel[0]]
        save_data(self.data)
        self.refresh_pdf_list()

    def refresh_pdf_list(self):
        for mode, view in self.views.items():
            lb = view.lb_pdf
            lb.delete(0, "end")
            for p in self.data["settings"][mode]["pdfs"]:
                flag = "" if os.path.exists(p) else "   (file not found)"
                lb.insert("end", f"  {os.path.basename(p)}{flag}")

    # ---------- doubts
    def add_doubt(self, var):
        t = var.get().strip()
        if not t:
            return
        self.data["doubts"].append({"t": t, "at": dt.datetime.now().strftime("%H:%M")})
        var.set("")
        save_data(self.data)
        self.refresh_doubts()

    def resolve_doubt(self, listbox):
        sel = listbox.curselection()
        if not sel:
            messagebox.showinfo(APP_NAME, "Select a doubt in the list first.")
            return
        del self.data["doubts"][sel[0]]
        save_data(self.data)
        self.refresh_doubts()

    def refresh_doubts(self):
        for v in self.views.values():
            v.lb.delete(0, "end")
            for d in self.data["doubts"]:
                v.lb.insert("end", f"  {d['at']}    {d['t']}")
        if self.lock and hasattr(self, "l_lb"):
            self.l_lb.delete(0, "end")
            for d in self.data["doubts"][-6:]:
                self.l_lb.insert("end", f"  {d['at']}    {d['t']}")
            self.l_count.config(text=f"{len(self.data['doubts'])} doubt(s) saved")

    def drain_doubts(self):
        changed = False
        while True:
            try:
                b = self.q_doubts.get_nowait()
            except queue.Empty:
                break
            text = str(b.get("text", "")).strip()
            if not text:
                continue
            try:
                t = float(b.get("t", 0) or 0)
            except Exception:
                t = 0
            if t > 0:
                text += f"   [video {vt(t)}]"
            self.data["doubts"].append({"t": text, "at": dt.datetime.now().strftime("%H:%M")})
            changed = True
        if changed:
            save_data(self.data)
            self.refresh_doubts()

    def on_update_click(self):
        u = self.updater
        if u.state == "available":
            if self.phase != "idle":
                messagebox.showinfo(APP_NAME, "Please finish or end the current session before updating.")
                return
            if messagebox.askyesno("Update StudyLock", "Download and install the new version now?\n"
                                   "Your data and settings are kept."):
                u.install()
        elif u.state == "ready":
            self.restart_app()
        elif u.state in ("idle", "uptodate", "error", "unavailable"):
            u.check()

    def update_ui(self):
        u = self.updater
        ver = BUILD_ID[:7] if BUILD_ID != "dev" else "dev"
        lbl, btn, kind, en = f"Version {ver}", "Check for updates", "secondary", True
        if u.state == "checking":
            lbl, btn, en = "Checking for updates...", "Please wait", False
        elif u.state == "uptodate":
            lbl, btn = f"Up to date ({ver})", "Check again"
        elif u.state == "available":
            lbl, btn, kind = "A new version is available.", "Update now", "success"
        elif u.state == "downloading":
            lbl, btn, en = f"Downloading update... {u.pct}%", "Downloading", False
        elif u.state == "ready":
            lbl, btn, kind = "Update installed.", "Restart now", "primary"
        elif u.state in ("error", "unavailable"):
            lbl, btn = u.msg[:70], "Retry" if u.state == "error" else "OK"
            en = u.state == "error"
        self.upd_lbl.config(text=lbl)
        self.upd_btn.set_text(btn)
        self.upd_btn.set_kind(kind)
        self.upd_btn.enable(en)
        u.dirty = False

    def restart_app(self):
        exe = sys.executable
        self.stop_player()
        self.flush_pdf_notices()
        self.blocker.stop()
        self.audio.close()
        save_data(self.data)
        env = dict(os.environ)
        env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
        try:
            subprocess.Popen([exe], env=env, close_fds=True,
                             creationflags=(0x00000008 | 0x00000200) if IS_WIN else 0)
        except Exception as e:
            messagebox.showerror(APP_NAME, f"Could not restart automatically: {e}\nPlease start StudyLock again.")
        self.root.destroy()

    def drain_cmds(self):
        while True:
            try:
                c = self.q_cmds.get_nowait()
            except queue.Empty:
                break
            if c == "pause":
                self.pause_session()
            elif isinstance(c, tuple) and c[0] == "pause":
                self.pause_session(c[1])
            elif c == "resume":
                self.resume_session()
            elif isinstance(c, tuple) and c[0] == "audio":
                if c[1] == "toggle" and self.audio.loaded:
                    if self.audio.playing:
                        self.audio.pause()
                    else:
                        self.audio.start()
                    self.sync_audio_buttons()
                elif c[1] == "volume" and c[2] is not None:
                    self.on_volume(c[2])
            elif isinstance(c, tuple) and c[0] == "invert":
                self.set_invert(c[1])
            elif isinstance(c, tuple) and c[0] == "dshist":
                h = [x for x in self.data["settings"].get("ds_hist", []) if x.lower() != str(c[1]).lower()]
                h.insert(0, str(c[1])[:200])
                self.data["settings"]["ds_hist"] = h[:30]
                save_data(self.data)
            elif isinstance(c, tuple) and c[0] == "dshistclear":
                self.data["settings"]["ds_hist"] = []
                save_data(self.data)
            elif isinstance(c, tuple) and c[0] == "pdfpicked":
                self.finish_read_pdf(c[1])
            elif isinstance(c, tuple) and c[0] == "dsleft":
                self.ds_left()
            elif isinstance(c, tuple) and c[0] == "planner":
                self.open_planner()
            elif isinstance(c, tuple) and c[0] == "toself":
                self.lecture_to_self()
            elif isinstance(c, tuple) and c[0] == "studyexit":
                self.study_exit()
            elif isinstance(c, tuple) and c[0] == "startbreak":
                self.start_break_now()
            elif isinstance(c, tuple) and c[0] == "chrome":
                self.open_chrome(c[1])
            elif isinstance(c, tuple) and c[0] == "aiopen":
                self.open_ai(c[1])
            elif isinstance(c, tuple) and c[0] == "dsack":
                self.ds_pending = False
            elif isinstance(c, tuple) and c[0] == "pdfadd":
                lst = self.data["settings"][self.mode]["pdfs"]
                for p in c[1]:
                    if p not in lst:
                        lst.append(p)
                save_data(self.data)
                self.refresh_pdf_list()
            elif isinstance(c, tuple) and c[0] == "pdfpos":
                try:
                    i, page, zoom = int(c[1]), int(c[2]), float(c[3])
                    pos = self.data["settings"].setdefault("pdf_pos", {})
                    p = self.pdf_list[i]
                    pos.pop(p, None)
                    pos[p] = {"page": max(0, page), "zoom": max(0.4, min(4.0, zoom))}
                    while len(pos) > 300:
                        pos.pop(next(iter(pos)))
                    save_data(self.data)
                except Exception:
                    pass
            elif isinstance(c, tuple) and c[0] == "yterr":
                self.yt_audio.err = (f"YouTube could not play this video (error {c[1]}). "
                                     "The owner may have blocked embedding - try another link.")
                self.refresh_audio_label()
            elif isinstance(c, tuple) and c[0] == "lec":
                self.lec_cmd(c[1], c[2])
            elif isinstance(c, tuple) and c[0] == "extend":
                self.extend_session(c[1])
            elif isinstance(c, tuple) and c[0] == "speed":
                try:
                    self.data["settings"]["lecture"]["speed"] = max(0.5, min(3.0, round(float(c[1]), 1)))
                    save_data(self.data)
                except Exception:
                    pass
            elif isinstance(c, tuple) and c[0] == "keys":
                if isinstance(c[1], dict):
                    self.data["settings"]["keys"] = {str(k): str(v) for k, v in c[1].items()}
                    save_data(self.data)
            elif isinstance(c, tuple) and c[0] == "layout":
                try:
                    lec = self.data["settings"]["lecture"]
                    lec["split"] = max(20.0, min(80.0, float(c[1])))
                    lec["swap"] = bool(c[2])
                    save_data(self.data)
                except Exception:
                    pass

    # ---------- session control
    def start_session(self, mode):
        if self.phase != "idle":
            return
        v = self.views[mode]
        study, brk, cyc = v.s_study.get(), v.s_break.get(), v.s_cycles.get()
        self.lec_active = False
        self.player_kind = None
        self.player_helper = False
        self.pdf_list = self.pdf_paths(mode)
        extra = ""
        if mode == "lecture":
            if v.v_url.get().strip() and not v.lec_add(silent=True):
                messagebox.showerror(APP_NAME, "The link in the box is not a valid YouTube video link.")
                return
            queue = self.build_lec_queue()
            if not queue:
                messagebox.showerror(APP_NAME, "Add at least one YouTube lecture link first.")
                return
            lec = self.data["settings"]["lecture"]
            first = next((it for it in queue if it["id"] not in lec["done"]), None)
            if first is None:                      # everything was watched: start again from the first one
                lec["done"] = []
                first = queue[0]
            self.lec_queue, self.lec_pos = queue, {}
            self.lec_vid = first["id"]
            self.lec_active = True
            self.player_kind = "room"
            extra = (f"{len(queue)} YouTube lecture(s) will play one after another, full screen. "
                     "You can pause, resume and seek.\n")
            if self.pdf_list:
                extra += f"{len(self.pdf_list)} PDF file(s) will open beside the video (split screen).\n"
            extra += "\n"
        elif self.pdf_list or self.yt_audio.loaded:
            self.player_kind = "room"
            self.player_helper = not self.pdf_list          # no PDF: the page only plays the sound, off-screen
            if self.pdf_list:
                extra = (f"{len(self.pdf_list)} PDF file(s) will open in a full-screen reader "
                         "(scroll, highlight, draw). Edits are saved into the original files.\n")
            if self.yt_audio.loaded:
                extra += "Your YouTube audio will play in the background (no video) and repeat.\n"
            extra += "\n"
        if self.lock_enabled():
            ask_title = "Start focus session"
            ask_text = (f"Your screen will be locked for {study} minutes (strict mode: no exit before the timer ends).\n"
                        f"Then a {brk} minute break. {cyc} session(s) in total.\n\n{extra}"
                        "Prayer break and Break pause the timer, video and audio at any time (the screen stays locked).\n"
                        "Emergency exit: Ctrl+Alt+Del or Ctrl+Shift+Esc, open Task Manager and end StudyLock.\n\n"
                        "Start now?")
        else:
            ask_title = "Start focus session (Sangharsh mode)"
            ask_text = (f"Focus time: {study} minutes, then a {brk} minute break. {cyc} session(s) in total.\n\n"
                        f"{extra.replace('full-screen reader', 'normal-window reader').replace('full screen.', 'in a normal window.')}"
                        "Sangharsh mode: nothing is locked. You can use your computer normally and "
                        "pause or end the session at any time.\n\nStart now?")
        if not messagebox.askyesno(ask_title, ask_text):
            self.lec_active = False
            self.player_kind = None
            self.player_helper = False
            return
        s = self.data["settings"][mode]
        s.update(study=study, cycles=cyc, **{"break": brk})
        save_data(self.data)
        self.mode = mode
        self.study_min, self.break_min = study, brk
        self.cycles, self.cycle = cyc, 1
        self.end_msg = ""
        self.start_study()

    def enter_study_screen(self):
        self.player_closed = False
        if self.lock_enabled():
            self.open_lock()
        if self.player_kind:
            self.player_fail = 0
            self.launch_player()
        if self.lec_active:
            self.audio.pause()
            self.sync_audio_buttons()
        elif self.mode == "self" and self.audio.loaded and not self.audio.playing:
            self.audio.start()
            self.sync_audio_buttons()
        if self.lock_enabled():
            self.root.withdraw()            # Tapasya: the lock screen / full-screen room owns the display

    def start_study(self):
        self.ds_room_temp = False
        self.study_wait = False
        self.phase = "study"
        self.phase_total = self.study_min * 60
        self.phase_end = time.time() + self.phase_total
        self.enter_study_screen()
        self.beep()

    def flush_pdf_notices(self):
        """Tell the user if PDF edits could not be written into the original file."""
        notes, self.pdf_notices = self.pdf_notices, []
        if notes:
            messagebox.showwarning(APP_NAME, "\n\n".join(notes))

    def show_main(self):
        self.root.deiconify()
        self.root.lift()
        self.root.attributes("-topmost", True)
        self.root.after(1500, lambda: self.root.attributes("-topmost", False))
        self.show_page(self.mode)
        if self.pdf_notices:
            self.root.after(400, self.flush_pdf_notices)

    def over_buttons(self, show):
        """Lock screen: 'Start break' (only while more sessions remain) and 'Exit' during overtime."""
        if not (self.lock and hasattr(self, "l_exit")):
            return
        sb = self.__dict__.get("l_startbrk")
        for b in (sb, self.l_exit):
            if b is not None:
                b.pack_forget()
        if show:
            anchor = self.__dict__.get("l_need")
            kw = {"before": anchor} if anchor is not None else {}
            if sb is not None and self.cycle < self.cycles:
                sb.pack(side="left", padx=(0, 10), **kw)
            self.l_exit.pack(side="left", padx=(0, 16), **kw)

    def study_end_wait(self):
        """The study time is over. Nothing closes: the clock keeps going as OVERTIME and every minute still counts as
        study time. The student decides: start the break (while sessions remain), add time, or Exit."""
        self.study_wait = True
        save_data(self.data)
        self.refresh_progress()
        self.beep()
        self.over_buttons(True)
        if self.lock and hasattr(self, "l_msg"):
            more = " Start your break," if self.cycle < self.cycles else ""
            self.l_msg.config(text=f"Time is up, but you can keep going: overtime counts as study time.{more} add more time, or Exit.")

    def study_exit(self):
        """Exit during overtime: the whole session ends (no break is forced on the student)."""
        if self.phase == "study" and getattr(self, "study_wait", False):
            last = self.cycle >= self.cycles
            self.study_wait = False
            self.leave_study_screen()
            save_data(self.data)
            self.end_all("All sessions complete. Great work!" if last else "Session ended.")
            self.show_main()
            self.views["lecture"].update_lec_label()

    def start_break_now(self):
        """'Start break' during overtime (only while more sessions remain): the normal break, then the next session."""
        if self.phase == "study" and getattr(self, "study_wait", False) and self.cycle < self.cycles:
            self.finish_study()

    def finish_study(self):
        self.study_wait = False
        self.leave_study_screen()
        save_data(self.data)
        self.phase = "break"
        self.phase_total = self.break_min * 60
        self.phase_end = time.time() + self.phase_total
        self.show_main()
        self.views["lecture"].update_lec_label()
        self.beep()
        self.refresh_progress()

    def leave_study_screen(self):
        self.stop_player()
        self.close_lock()
        self.audio.pause()
        self.sync_audio_buttons()

    def pause_session(self, kind="prayer"):
        """Prayer break / Break: freeze timer, study counting, audio and video. The screen stays locked.
        The paused time is counted as Prayer or Break in the current Day."""
        if self.phase not in ("study", "break"):
            return
        self.pause_kind = "break" if kind == "break" else "prayer"
        now = time.time()
        # in overtime the remaining time is negative: keep it, so Resume goes back to counting overtime
        self.paused_rem = (self.phase_end - now) if getattr(self, "study_wait", False) else max(1.0, self.phase_end - now)
        self.paused_at = now
        self.resume_phase = self.phase
        self.phase = "paused"
        self.audio_was_playing = self.audio.playing
        if self.audio.playing:
            self.audio.pause()
            self.sync_audio_buttons()
        self.sync_prayer_btn()
        save_data(self.data)

    def resume_session(self):
        if self.phase != "paused":
            return
        now = time.time()
        self.phase = self.resume_phase
        self.phase_end = now + self.paused_rem
        self.last_tick = now
        if self.audio_was_playing and self.audio.loaded and not self.lec_active:
            self.audio.start()
        self.audio_was_playing = False
        self.sync_audio_buttons()
        self.sync_prayer_btn()
        self.beep()

    def toggle_lock_calc(self):
        """Calculator panel inside the lock screen (Self Study without a PDF)."""
        if not self.lock:
            return
        box = self.__dict__.get("calc_box")
        if box is not None:
            try:
                box.destroy()
            except Exception:
                pass
            self.__dict__.pop("calc_box", None)
            return
        outer = tk.Frame(self.lock, bg=BORDER)
        inner = tk.Frame(outer, bg=SURFACE, padx=14, pady=14)
        inner.pack(padx=1, pady=1)
        CalcPanel(inner, bg=SURFACE, accent=ACC if self.mode == "self" else VIOLET).pack()
        outer.place(relx=0.985, rely=0.5, anchor="e")
        outer.lift()
        self.calc_box = outer

    def extend_session(self, minutes):
        """Add minutes to the running focus session (also while it is paused for prayer)."""
        try:
            m = max(1, min(180, int(float(minutes))))
        except (TypeError, ValueError):
            return False
        if self.phase == "study" and getattr(self, "study_wait", False):
            now = time.time()                             # +Time on top of the overtime already studied:
            self.phase_total += max(0.0, now - self.phase_end)    # (e.g. 62 min passed + 10 = 72 min in total)
            self.study_wait = False
            self.phase_end = now + m * 60
            self.last_tick = now
            self.over_buttons(False)
            if self.lock and hasattr(self, "l_msg"):
                self.l_msg.config(text="Stay focused. Write doubts below and clear them in your break.")
        elif self.phase == "study":
            self.phase_end += m * 60
        elif self.phase == "paused" and self.resume_phase == "study":
            if getattr(self, "study_wait", False):        # paused during overtime: same rule
                self.phase_total += max(0.0, -self.paused_rem)
                self.study_wait = False
                self.paused_rem = 0.0
                self.over_buttons(False)
            self.paused_rem += m * 60
        else:
            return False
        self.phase_total += m * 60
        if self.lock and hasattr(self, "l_extra"):
            self.l_extra.config(text=f"+{m} min added")
            self.root.after(3500, lambda: self.l_extra.config(text="") if self.lock and hasattr(self, "l_extra") else None)
        return True

    def extend_custom(self):
        try:
            m = int(self.v_ext.get().strip())
        except (ValueError, AttributeError):
            return
        self.v_ext.set("")
        self.extend_session(m)

    def toggle_pause(self, kind="prayer"):
        if self.phase == "paused":
            if self.pause_kind == kind:             # only the button that paused can resume
                self.resume_session()
        else:
            self.pause_session(kind)

    def sync_prayer_btn(self):
        if self.lock and hasattr(self, "l_prayer") and hasattr(self, "l_break"):
            paused = self.phase == "paused"
            for btn, name, label in ((self.l_prayer, "prayer", "Prayer break"), (self.l_break, "break", "Break")):
                mine = paused and self.pause_kind == name
                btn.set_text("Resume" if mine else label)
                btn.set_kind("success" if mine else "warn")
                btn.enable(mine or not paused)

    def finish_break(self):
        if self.cycle < self.cycles:
            self.cycle += 1
            self.start_study()
        else:
            self.end_all("All sessions complete. Great work!")

    def skip_break(self):
        if self.phase == "break":
            self.finish_break()

    def stop_session(self):
        if self.lock_enabled():
            allowed = self.phase in ("break", "paused")              # Tapasya: exactly as before
        else:
            allowed = self.phase in ("study", "break", "paused")      # Sangharsh: any time
        if allowed and messagebox.askyesno(APP_NAME, "End the session now?"):
            if not self.lock_enabled():
                self.leave_study_screen()                            # close the study window, save PDF edits
            self.end_all("Session ended.")

    def end_all(self, msg):
        self.study_wait = False
        self.phase = "idle"
        self.lec_active = False
        self.player_kind = None
        self.end_msg = msg
        self.beep()
        save_data(self.data)
        self.refresh_progress()

    def beep(self):
        try:
            import winsound
            winsound.MessageBeep()
        except Exception:
            self.root.bell()

    # ---------- lecture player process
    def build_lec_queue(self):
        out = []
        for u in self.data["settings"]["lecture"]["queue"]:
            vid, t0 = parse_youtube(u)
            if vid and all(it["id"] != vid for it in out):
                out.append({"url": u, "id": vid, "t0": t0})
        return out

    def _lec_start(self, it):
        lec = self.data["settings"]["lecture"]
        if it["id"] in self.lec_pos:
            return float(self.lec_pos[it["id"]])
        saved = lec["pos"].get(it["id"])
        return float(saved if saved is not None else it.get("t0", 0))

    def set_lec_pos(self, vid, t):             # called from the server thread
        if any(it["id"] == vid for it in list(self.lec_queue)):
            self.lec_pos[vid] = max(0.0, float(t))
            self.lec_vid = vid

    def fetch_title(self, vid):
        def work():
            try:
                u = ("https://www.youtube.com/oembed?format=json&url="
                     + urllib.parse.quote(f"https://www.youtube.com/watch?v={vid}", safe=""))
                with urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": APP_NAME}),
                                            timeout=10) as r:
                    t = json.load(r).get("title", "")
                if t:
                    self.data["settings"]["lecture"]["titles"][vid] = t
                    self.lec_list_dirty = True
            except Exception:
                pass
        threading.Thread(target=work, daemon=True).start()

    def lec_cmd(self, kind, arg):
        """Queue changes made from the study room (main thread)."""
        lec = self.data["settings"]["lecture"]
        if kind == "qadd":
            vid, t0 = parse_youtube(str(arg or ""))
            if not vid or any(it["id"] == vid for it in self.lec_queue):
                return
            lec["queue"].append(str(arg).strip())
            self.lec_queue.append({"url": str(arg).strip(), "id": vid, "t0": t0})
            self.fetch_title(vid)
        elif kind == "qdel":
            if arg == self.lec_vid:
                return
            self.lec_queue = [it for it in self.lec_queue if it["id"] != arg]
            lec["queue"] = [u for u in lec["queue"] if parse_youtube(u)[0] != arg]
        elif kind == "vdone":
            if arg not in lec["done"]:
                lec["done"].append(arg)
            lec["pos"].pop(arg, None)
            self.lec_pos.pop(arg, None)
            ids = [it["id"] for it in self.lec_queue]
            if arg in ids and ids.index(arg) < len(ids) - 1:
                self.lec_vid = ids[ids.index(arg) + 1]
        save_data(self.data)
        self.lec_list_dirty = True

    def lecture_state(self):          # called from the server thread
        a = self.audio
        lec = self.data["settings"]["lecture"]
        q = list(self.lec_queue)
        cur = next((it for it in q if it["id"] == self.lec_vid), None)
        return {"video_id": self.lec_vid, "has_video": bool(self.lec_active), "mode": self.mode,
                "start": self._lec_start(cur) if cur else 0,
                "queue": [{"id": it["id"], "start": self._lec_start(it),
                           "title": lec["titles"].get(it["id"], ""), "done": it["id"] in lec["done"]} for it in q],
                "split": lec.get("split", 55), "swap": lec.get("swap", False),
                "speed": lec.get("speed", 1.0), "keys": self.data["settings"].get("keys", {}),
                "tmode": self.tmode, "invert": bool(self.data["settings"].get("invert")),
                "phase": self.phase, "phase_end": self.phase_end * 1000, "study_wait": bool(getattr(self, "study_wait", False)),
                "paused_rem": self.paused_rem, "phase_total": self.phase_total, "pause_kind": self.pause_kind,
                "cycle": self.cycle, "cycles": self.cycles,
                "doubts": len(self.data["doubts"]),
                "doubt_list": [d["t"] for d in self.data["doubts"][-8:]],
                "pdfs": [os.path.basename(p) for p in self.pdf_list],
                "pdf_rev": self.pdf_rev, "pdf_focus": self.pdf_focus, "ds_pending": self.ds_pending,
                "pdfpos": [self.data["settings"].get("pdf_pos", {}).get(p) or {} for p in self.pdf_list],
                "pdf": self.server.store.status() if self.server is not None else {},
                "audio": {"loaded": bool(a.loaded and self.mode == "self"), "playing": bool(a.playing),
                          "volume": int(a.volume)},
                "yt_audio": ({"id": self.yt_audio.vid, "playing": bool(self.yt_audio.playing),
                              "volume": int(self.yt_audio.volume)}
                             if (self.mode == "self" and self.yt_audio.loaded) else {"id": None})}

    def launch_player(self):
        if self.server is None:
            self.server = LectureServer(self)
        cmd = [sys.executable]
        if not getattr(sys, "frozen", False):
            cmd.append(os.path.abspath(__file__))
        cmd += ["--player", self.server.url("/")]
        if self.player_helper:
            cmd.append("--aux")
        if not self.lock_enabled():
            cmd.append("--normal")          # Sangharsh: ordinary resizable window, not full-screen / always-on-top
        self.player_started = time.time()
        try:
            self.player = subprocess.Popen(cmd, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception as e:
            print("player launch error", e)
            self.player = None
            self.player_fail += 1

    def stop_player(self):
        self._kill_sheet()
        self._kill_ai()
        self._close_chrome()
        if self.player is not None:
            try:
                if self.player.poll() is None:
                    self.player.terminate()
            except Exception:
                pass
        self.player = None
        if self.server is not None:
            self.pdf_notices.extend(self.server.store.close_all())     # saves edits, releases the PDF files
        if self.lec_active:
            lec = self.data["settings"]["lecture"]
            for vid, t in list(self.lec_pos.items()):
                if vid in lec["done"]:
                    lec["pos"].pop(vid, None)
                elif t > 0:
                    lec["pos"][vid] = max(0, t - 3)
            save_data(self.data)
            self.lec_list_dirty = True

    def retry_player(self):
        self.player_fail = 0
        self.player_started = 0
        if self.lock and hasattr(self, "l_msg"):
            self.l_msg.config(text="Opening the player\u2026 (2\u20135 seconds)")

    def lecture_tick(self, now):
        """True while the player window owns the screen (the lock screen stays behind it)."""
        if self.player is not None and self.player.poll() is not None:
            ran = now - self.player_started
            self.player = None
            self.player_fail = self.player_fail + 1 if ran < 10 else 0
            if not self.lock_enabled():
                self.player_closed = True           # Sangharsh: the user is free to close the window
        if self.player is None:
            if not self.lock_enabled():
                return False                        # Sangharsh never forces the window back (button: Open study room)
            if self.player_fail < 3:
                if now - self.player_started > 2:
                    self.launch_player()
            elif self.lock and hasattr(self, "l_msg"):
                self.l_msg.config(text="The player could not start (Edge WebView2 missing?). "
                                       f"Press Retry. Log: {PLAYER_LOG}")
            elif self.lock and self.player_helper and hasattr(self, "l_audio_lbl"):
                self.l_audio_lbl.config(text="YouTube audio could not start (Edge WebView2 missing?). Press Retry.")
        return self.player is not None

    # ---------- lock screen
    def _prayer_btn(self, parent):
        self.l_prayer = Btn(parent, "Prayer break", lambda: self.root.after(30, lambda: self.toggle_pause("prayer")), "warn")
        self.l_break = Btn(parent, "Break", lambda: self.root.after(30, lambda: self.toggle_pause("break")), "warn")
        self.sync_prayer_btn()
        return self.l_prayer

    def _lock_doubt_box(self, parent, accent, bg, entry_width, list_height, expand=False):
        self.lv_doubt = tk.StringVar()
        self.l_entry = tk.Entry(parent, textvariable=self.lv_doubt, width=entry_width, bg=SURFACE2 if bg == SURFACE else SURFACE,
                                fg=TEXT, insertbackground=TEXT, relief="flat", font=(FONT, 12),
                                highlightthickness=1, highlightbackground=BORDER, highlightcolor=accent)
        self.l_entry.bind("<Return>", lambda e: self.add_doubt(self.lv_doubt))
        return self.l_entry

    def _lock_audio_row(self, parent, bg):
        arow = tk.Frame(parent, bg=bg)
        self.l_play = Btn(arow, "Play", self.toggle_audio, "secondary", size=9, padx=14, pady=6)
        self.l_play.pack(side="left")
        self.l_vol = tk.Scale(arow, from_=0, to=100, orient="horizontal", showvalue=False,
                              bg=bg, troughcolor=SURFACE2, highlightthickness=0, bd=0,
                              sliderrelief="flat", width=12, sliderlength=20, activebackground=ACC, length=150)
        self.l_vol.set(self.audio.volume)
        self.l_vol.config(command=self.on_volume)
        self.l_vol.pack(side="left", padx=(10, 0), fill="x", expand=True)
        return arow

    def open_lock(self):
        w = tk.Toplevel(self.root)
        self.lock = w
        accent = ACC if self.mode == "self" else VIOLET
        w.configure(bg=LOCK_BG, cursor="arrow")
        w.attributes("-fullscreen", True)
        w.attributes("-topmost", True)
        w.protocol("WM_DELETE_WINDOW", lambda: None)
        for seq in ("<Alt-F4>", "<Escape>"):
            w.bind(seq, lambda e: "break")
        self.blocker.start()

        self._lock_layout_center(w, accent)

        self.refresh_doubts()
        self.sync_audio_buttons()
        w.update_idletasks()
        w.focus_force()
        self.l_entry.focus_set()

    def _lock_layout_center(self, w, accent):
        box = tk.Frame(w, bg=LOCK_BG)
        box.place(relx=0.5, rely=0.5, anchor="center")
        tk.Label(box, text=("SELF STUDY" if self.mode == "self" else "LECTURE") + "  \u00b7  TAPASYA", bg=LOCK_BG,
                 fg=accent, font=(FONT, 13, "bold")).pack(pady=(0, 10))
        self.l_ring = Ring(box, size=300, thick=14, bg=LOCK_BG, color=accent)
        self.l_ring.pack()
        if self.player_kind and not self.player_helper:
            msg = "Opening your study room\u2026 (2\u20135 seconds)"
        else:
            msg = "Stay focused. Write doubts below and clear them in your break."
        self.l_msg = tk.Label(box, text=msg, bg=LOCK_BG, fg=MUTED, font=(FONT, 13), wraplength=620)
        self.l_msg.pack(pady=(14, 18))

        row = tk.Frame(box, bg=LOCK_BG)
        row.pack()
        self._lock_doubt_box(row, accent, LOCK_BG, 46, 4)
        self.l_entry.config(font=(FONT, 13))
        self.l_entry.pack(side="left", ipady=8, padx=(0, 8))
        Btn(row, "Save doubt", lambda: self.add_doubt(self.lv_doubt),
            "primary" if self.mode == "self" else "violet", size=11, pady=9).pack(side="left")
        self.l_count = tk.Label(box, bg=LOCK_BG, fg=MUTED, font=(FONT, 10))
        self.l_count.pack(pady=(10, 4))
        self.l_lb = make_listbox(box, height=4)
        self.l_lb.config(width=66, bg=SURFACE)
        self.l_lb.pack()

        bottom = tk.Frame(box, bg=LOCK_BG)
        bottom.pack(pady=(20, 0))
        if self.mode == "self":
            arow = self._lock_audio_row(bottom, LOCK_BG)
            arow.pack(side="left", padx=(0, 20))
            name = self.audio.path if self.audio.loaded else "No audio selected"
            self.l_audio_lbl = tk.Label(bottom, text=name[:60], bg=LOCK_BG, fg=MUTED, font=(FONT, 10))
            self.l_audio_lbl.pack(side="left", padx=(0, 20))
        if self.player_kind:
            Btn(bottom, "Retry player", self.retry_player, "secondary").pack(side="left", padx=(0, 12))
        self._prayer_btn(bottom).pack(side="left")
        self.l_break.pack(side="left", padx=(12, 0))
        Btn(bottom, "Calculator", self.toggle_lock_calc, "secondary").pack(side="left", padx=(12, 0))
        Btn(bottom, "Read PDF", self.read_pdf_now, "secondary").pack(side="left", padx=(12, 0))
        Btn(bottom, "My planner", self.open_planner, "secondary").pack(side="left", padx=(12, 0))
        Btn(bottom, "DOUBT SOLVING", self.open_doubt_solving, "warn").pack(side="left", padx=(12, 0))
        self.l_inv = Btn(bottom, "Normal colors" if THEME == "light" else "Invert colors", self.toggle_invert,
                         "secondary")
        self.l_inv.pack(side="left", padx=(12, 0))

        erow = tk.Frame(box, bg=LOCK_BG)
        erow.pack(pady=(16, 0))
        self.l_startbrk = Btn(erow, "Start break", self.start_break_now, "success")
        self.l_exit = Btn(erow, "Exit", self.study_exit, "danger")
        self.l_need = tk.Label(erow, text="Need more time?", bg=LOCK_BG, fg=MUTED, font=(FONT, 10))
        self.l_need.pack(side="left", padx=(0, 10))
        self.over_buttons(getattr(self, "study_wait", False))
        for m in (5, 10, 15):
            Btn(erow, f"+{m} min", lambda m=m: self.extend_session(m), "secondary", size=9, padx=12,
                pady=6).pack(side="left", padx=3)
        self.v_ext = tk.StringVar()
        ee = tk.Entry(erow, textvariable=self.v_ext, width=4, justify="center", bg=SURFACE, fg=TEXT,
                      insertbackground=TEXT, relief="flat", font=(FONT, 11), highlightthickness=1,
                      highlightbackground=BORDER, highlightcolor=accent)
        ee.pack(side="left", padx=(10, 4), ipady=4)
        ee.bind("<Return>", lambda e: self.extend_custom())
        Btn(erow, "Add min", self.extend_custom, "primary", size=9, padx=12, pady=6).pack(side="left")
        self.l_extra = tk.Label(erow, text="", bg=LOCK_BG, fg=GOOD, font=(FONT, 10, "bold"))
        self.l_extra.pack(side="left", padx=10)

    def close_lock(self):
        self.blocker.stop()
        if self.lock:
            try:
                self.lock.destroy()
            except Exception:
                pass
        self.lock = None
        for a in LOCK_ATTRS:
            self.__dict__.pop(a, None)

    # ---------- main loop
    def taskmgr_tick(self, now):
        """Emergency exit: while Task Manager is open the lock screen and the study windows lose 'always on top' and
        stop raising themselves, so Task Manager shows in front. Everything goes back when it is closed.
        Returns True while Task Manager is open."""
        if not IS_WIN:
            return False
        if now - getattr(self, "_tm_t", 0) < 0.3:
            return bool(getattr(self, "_tm_open", False))
        self._tm_t = now
        h = win_taskmgr()
        if h and not getattr(self, "_tm_open", False):
            self._tm_open = True
            pids = {os.getpid()}
            for p in (self.player, getattr(self, "ai_proc", None), getattr(self, "sheet_proc", None)):
                if p is not None and getattr(p, "pid", None):
                    pids.add(p.pid)
            self._tm_wins = [w for w in win_topmost_of(pids)]
            for w in self._tm_wins:
                win_set_topmost(w, False)
                win_send_back(w)
            try:
                if self.lock:
                    self.lock.attributes("-topmost", False)
                    self.lock.lower()
            except Exception:
                pass
            ds_log(f"taskmgr: Task Manager {h} is open; {len(self._tm_wins)} window(s) stepped aside")
        elif not h and getattr(self, "_tm_open", False):
            self._tm_open = False
            for w in getattr(self, "_tm_wins", []):
                if win_window_alive(w):
                    win_set_topmost(w, True)
            self._tm_wins = []
            ds_log("taskmgr: Task Manager closed; the lock is back on top")
        return bool(getattr(self, "_tm_open", False))

    def maintain_lock(self, now, rem, paused):
        alive = self.lecture_tick(now) if self.player_kind else False
        self.chrome_tick()
        self.dl_tick(now)
        owns = (alive and not self.player_helper) or self.ai_alive() or self.chrome_alive() or self.sheet_alive()
        tm = self.taskmgr_tick(now)
        if not self.lock:
            return
        if getattr(self, "study_wait", False):       # overtime: the clock counts UP and every minute is study time
            self.l_ring.set(1.0, "+" + ms(max(0.0, -rem)), "PAUSED \u00b7 OVERTIME" if paused else "OVERTIME",
                            WARN if paused else GOOD)
        else:
            frac = 1 - rem / max(1, self.phase_total)
            color = WARN if paused else (ACC if self.mode == "self" else VIOLET)
            self.l_ring.set(frac, ms(rem), "PAUSED" if paused else f"SESSION {self.cycle} OF {self.cycles}", color)
        if not owns and not tm and now - getattr(self, "_lift_t", 0) >= 0.35:   # when the player window is on screen, do not cover it
            self._lift_t = now
            self.lock.lift()
            self.lock.attributes("-topmost", True)
            if self.lock.focus_displayof() is None:
                self.lock.focus_force()
                self.l_entry.focus_set()

    def tick(self):
        now = time.time()
        d = now - self.last_tick
        self.last_tick = now
        if d > 2:          # laptop slept / app hung: do not count that time as study
            d = 0
        self.drain_doubts()
        self.drain_cmds()
        if self.updater.dirty:
            self.update_ui()
        if self.lec_list_dirty:
            self.lec_list_dirty = False
            self.views["lecture"].refresh_lec_list()
            self.refresh_audio_label()

        if self.phase == "study":
            waiting = getattr(self, "study_wait", False)
            self.add_study(d)                       # overtime counts as study time too
            rem = self.phase_end - now              # negative while in overtime
            self.maintain_lock(now, rem, False)
            if rem <= 0 and not waiting:
                self.study_end_wait()
            elif now - self.last_save > 20:
                save_data(self.data)
                self.last_save = now
                self.refresh_progress()
        elif self.phase == "paused":
            self.add_time("brk" if self.pause_kind == "break" else "pray", d)
            if self.resume_phase == "study":
                self.maintain_lock(now, self.paused_rem, True)
        elif self.phase == "break":
            self.add_time("brk", d)
            if self.phase_end - now <= 0:
                self.finish_break()

        for v in self.views.values():
            v.render()
        self.sw_view.refresh()
        self.audio.keep_looping()
        self.root.after(200, self.tick)

    def on_close(self):
        if self.phase == "study" and self.lock_enabled():
            return                                   # Tapasya: no quitting while a focus session runs
        if self.phase != "idle" and not messagebox.askyesno(APP_NAME, "A session is running. Quit anyway?"):
            return
        self.stop_player()
        self.flush_pdf_notices()
        self.blocker.stop()
        self.file_audio.close()
        self.yt_audio.close()
        save_data(self.data)
        self.root.destroy()


def main():
    if IS_WIN:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
    if "--pick-pdf" in sys.argv:
        run_pick_pdf(sys.argv[sys.argv.index("--pick-pdf") + 1])
        return
    if "--sheet" in sys.argv:
        run_sheet(sys.argv[sys.argv.index("--sheet") + 1])
        return
    if "--gsearch" in sys.argv:
        i = sys.argv.index("--gsearch")
        run_gsearch(" ".join(sys.argv[i + 2:]), sys.argv[i + 1])
        return
    if "--ai" in sys.argv:
        run_ai(sys.argv[sys.argv.index("--ai") + 1])
        return
    if "--player" in sys.argv:
        run_player(sys.argv[sys.argv.index("--player") + 1], aux="--aux" in sys.argv, normal="--normal" in sys.argv)
        return
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
