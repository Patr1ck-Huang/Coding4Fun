import argparse
import json
import math
import os
import signal
import subprocess
import sys
import threading
import time


if os.name != "nt":
    print("This hotkey listener is Windows-only.", file=sys.stderr)
    sys.exit(1)


import ctypes
import ctypes.wintypes as wintypes


SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CONFIG_PATH = os.path.join(SCRIPT_DIR, "screen_gate.json")
BROWSER_PROFILE_DIR = os.path.join(SCRIPT_DIR, "douyin_browser_profile")

DOUYIN_URL = "https://www.douyin.com/"
COOLDOWN_SECONDS = 8.0
HOTKEY_NAME = "D+Y"

DEFAULT_MATCH_THRESHOLD = 0.82
DEFAULT_ALIVE_MARGIN = 0.03
ROUND_START_POLL_SECONDS = 0.75
ROUND_START_REQUIRED_MATCHES = 2
DOUYIN_WINDOW_WIDTH_RATIO = 0.42

WH_KEYBOARD_LL = 13
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105
WM_CLOSE = 0x0010

VK_D = 0x44
VK_Y = 0x59
HOTKEY_KEYS = {VK_D, VK_Y}

SM_CXSCREEN = 0
SM_CYSCREEN = 1
SW_RESTORE = 9

TH32CS_SNAPPROCESS = 0x00000002
PROCESS_TERMINATE = 0x0001

VALORANT_TITLE_KEYWORDS = ("valorant",)

# The browser app window is placed on the right side of the display. These
# sampling regions avoid the right edge so the HUD remains visible underneath.
SAMPLE_REGIONS = [
    ("top_left_hud", 0.04, 0.01, 0.56, 0.16, 18, 5),
    ("center_left_status", 0.05, 0.30, 0.56, 0.70, 14, 8),
    ("bottom_left_hud", 0.05, 0.76, 0.56, 0.98, 18, 6),
]


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_void_p),
    ]


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


LowLevelKeyboardProc = ctypes.WINFUNCTYPE(
    wintypes.LPARAM,
    ctypes.c_int,
    wintypes.WPARAM,
    wintypes.LPARAM,
)

EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32
kernel32 = ctypes.windll.kernel32

kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
kernel32.Process32FirstW.restype = wintypes.BOOL
kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
kernel32.Process32NextW.restype = wintypes.BOOL
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL

try:
    user32.SetProcessDPIAware()
except AttributeError:
    pass

pressed = set()
armed = True
last_triggered_at = 0.0
hook_handle = None
detector = None
active_session = None
session_lock = threading.Lock()


def build_sample_points():
    points = []
    for region_name, left, top, right, bottom, columns, rows in SAMPLE_REGIONS:
        for row in range(rows):
            y_ratio = top + ((row + 0.5) / rows) * (bottom - top)
            for column in range(columns):
                x_ratio = left + ((column + 0.5) / columns) * (right - left)
                points.append(
                    {
                        "region": region_name,
                        "x": round(x_ratio, 6),
                        "y": round(y_ratio, 6),
                    }
                )
    return points


def get_primary_screen_size():
    width = int(user32.GetSystemMetrics(SM_CXSCREEN))
    height = int(user32.GetSystemMetrics(SM_CYSCREEN))
    if width <= 0 or height <= 0:
        raise RuntimeError("Unable to read the primary screen size.")
    return width, height


def colorref_to_rgb(colorref):
    red = colorref & 0xFF
    green = (colorref >> 8) & 0xFF
    blue = (colorref >> 16) & 0xFF
    return [red, green, blue]


def capture_samples(points=None):
    points = points or build_sample_points()
    width, height = get_primary_screen_size()
    hdc = user32.GetDC(None)
    if not hdc:
        raise ctypes.WinError(ctypes.get_last_error())

    samples = []
    try:
        for point in points:
            x = min(width - 1, max(0, round(point["x"] * (width - 1))))
            y = min(height - 1, max(0, round(point["y"] * (height - 1))))
            colorref = gdi32.GetPixel(hdc, x, y)
            if colorref == 0xFFFFFFFF:
                raise RuntimeError("Unable to sample screen pixels.")
            samples.append(
                {
                    "region": point.get("region", "screen"),
                    "x": point["x"],
                    "y": point["y"],
                    "rgb": colorref_to_rgb(colorref),
                }
            )
    finally:
        user32.ReleaseDC(None, hdc)

    return samples


def color_similarity(left_rgb, right_rgb):
    distance = math.sqrt(
        sum((left_rgb[index] - right_rgb[index]) ** 2 for index in range(3))
    )
    return 1.0 - (distance / math.sqrt(3 * (255**2)))


def samples_similarity(reference_samples, current_samples):
    if not reference_samples or len(reference_samples) != len(current_samples):
        return 0.0
    scores = [
        color_similarity(reference["rgb"], current["rgb"])
        for reference, current in zip(reference_samples, current_samples)
    ]
    return sum(scores) / len(scores)


def wait_for_calibration_capture(seconds):
    for remaining in range(seconds, 0, -1):
        print(f"Capturing in {remaining}...", flush=True)
        time.sleep(1)


def load_config(path):
    if not os.path.exists(path):
        return {
            "version": 2,
            "match_threshold": DEFAULT_MATCH_THRESHOLD,
            "alive_margin": DEFAULT_ALIVE_MARGIN,
            "round_start_poll_seconds": ROUND_START_POLL_SECONDS,
            "round_start_required_matches": ROUND_START_REQUIRED_MATCHES,
            "notes": "Device-local calibration. Do not commit this file.",
        }
    with open(path, "r", encoding="utf-8") as config_file:
        data = json.load(config_file)
    data.setdefault("version", 2)
    data.setdefault("match_threshold", DEFAULT_MATCH_THRESHOLD)
    data.setdefault("alive_margin", DEFAULT_ALIVE_MARGIN)
    data.setdefault("round_start_poll_seconds", ROUND_START_POLL_SECONDS)
    data.setdefault("round_start_required_matches", ROUND_START_REQUIRED_MATCHES)
    return data


def save_config(path, data):
    with open(path, "w", encoding="utf-8") as config_file:
        json.dump(data, config_file, indent=2)
        config_file.write("\n")


def calibration_label(sample_name):
    labels = {
        "dead_samples": "death/spectator",
        "alive_samples": "alive",
        "round_start_samples": "round-start/buy-phase",
    }
    return labels.get(sample_name, sample_name)


def calibrate(config_path, sample_name, countdown):
    label = calibration_label(sample_name)
    print(f"Switch to the {label} screen now.", flush=True)
    wait_for_calibration_capture(countdown)

    data = load_config(config_path)
    width, height = get_primary_screen_size()
    data[sample_name] = capture_samples()
    data["screen"] = {"width": width, "height": height}
    data["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    save_config(config_path, data)

    print(f"Saved {label} calibration to {config_path}", flush=True)


class ScreenGate:
    def __init__(self, config_path):
        self.config_path = config_path
        self.data = load_config(config_path)
        self.dead_samples = self.data.get("dead_samples", [])
        self.alive_samples = self.data.get("alive_samples", [])
        self.round_start_samples = self.data.get("round_start_samples", [])
        self.match_threshold = float(
            self.data.get("match_threshold", DEFAULT_MATCH_THRESHOLD)
        )
        self.alive_margin = float(self.data.get("alive_margin", DEFAULT_ALIVE_MARGIN))
        self.round_start_poll_seconds = float(
            self.data.get("round_start_poll_seconds", ROUND_START_POLL_SECONDS)
        )
        self.round_start_required_matches = int(
            self.data.get("round_start_required_matches", ROUND_START_REQUIRED_MATCHES)
        )

    @property
    def is_calibrated(self):
        return bool(self.dead_samples)

    @property
    def has_round_start_calibration(self):
        return bool(self.round_start_samples or self.alive_samples)

    def score_against(self, reference_samples):
        points = [
            {
                "region": sample.get("region", "screen"),
                "x": sample["x"],
                "y": sample["y"],
            }
            for sample in reference_samples
        ]
        current_samples = capture_samples(points)
        return samples_similarity(reference_samples, current_samples)

    def check_death(self):
        if not self.dead_samples:
            return {
                "allowed": False,
                "reason": "screen gate is not calibrated; run --calibrate-dead first",
                "dead_score": None,
                "alive_score": None,
            }

        dead_score = self.score_against(self.dead_samples)
        alive_score = None

        if dead_score < self.match_threshold:
            return {
                "allowed": False,
                "reason": (
                    f"screen does not match death calibration "
                    f"({dead_score:.3f} < {self.match_threshold:.3f})"
                ),
                "dead_score": dead_score,
                "alive_score": alive_score,
            }

        if self.alive_samples:
            alive_score = self.score_against(self.alive_samples)
            if dead_score < alive_score + self.alive_margin:
                return {
                    "allowed": False,
                    "reason": (
                        f"screen is too close to alive calibration "
                        f"(dead {dead_score:.3f}, alive {alive_score:.3f})"
                    ),
                    "dead_score": dead_score,
                    "alive_score": alive_score,
                }

        return {
            "allowed": True,
            "reason": f"death screen matched ({dead_score:.3f})",
            "dead_score": dead_score,
            "alive_score": alive_score,
        }

    def check_round_start(self):
        reference = self.round_start_samples or self.alive_samples
        label = "round-start" if self.round_start_samples else "alive"

        if not reference:
            return {
                "allowed": False,
                "reason": (
                    "round-start gate is not calibrated; run "
                    "--calibrate-round-start or --calibrate-alive first"
                ),
                "round_start_score": None,
            }

        score = self.score_against(reference)
        if score < self.match_threshold:
            return {
                "allowed": False,
                "reason": (
                    f"screen does not match {label} calibration "
                    f"({score:.3f} < {self.match_threshold:.3f})"
                ),
                "round_start_score": score,
            }

        return {
            "allowed": True,
            "reason": f"{label} screen matched ({score:.3f})",
            "round_start_score": score,
        }


def candidate_browser_paths():
    program_files = os.environ.get("ProgramFiles", r"C:\Program Files")
    program_files_x86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    local_app_data = os.environ.get("LOCALAPPDATA", "")

    return [
        os.path.join(program_files, "Microsoft", "Edge", "Application", "msedge.exe"),
        os.path.join(
            program_files_x86, "Microsoft", "Edge", "Application", "msedge.exe"
        ),
        os.path.join(
            local_app_data, "Microsoft", "Edge", "Application", "msedge.exe"
        ),
        os.path.join(program_files, "Google", "Chrome", "Application", "chrome.exe"),
        os.path.join(
            program_files_x86, "Google", "Chrome", "Application", "chrome.exe"
        ),
        os.path.join(local_app_data, "Google", "Chrome", "Application", "chrome.exe"),
    ]


def find_browser_executable():
    for path in candidate_browser_paths():
        if path and os.path.exists(path):
            return path
    return None


def list_process_parent_map():
    snapshot = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    invalid_handle = ctypes.c_void_p(-1).value
    if snapshot == invalid_handle:
        return {}

    entry = PROCESSENTRY32W()
    entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
    parents = {}

    try:
        ok = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while ok:
            parents[int(entry.th32ProcessID)] = int(entry.th32ParentProcessID)
            ok = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snapshot)

    return parents


def descendant_pids(root_pid):
    if not root_pid:
        return set()

    parents = list_process_parent_map()
    descendants = {int(root_pid)}
    changed = True
    while changed:
        changed = False
        for pid, parent_pid in parents.items():
            if parent_pid in descendants and pid not in descendants:
                descendants.add(pid)
                changed = True
    return descendants


def window_text(hwnd):
    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buffer = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buffer, length + 1)
    return buffer.value


def window_pid(hwnd):
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


def enum_visible_windows():
    windows = []

    @EnumWindowsProc
    def callback(hwnd, _lparam):
        if user32.IsWindowVisible(hwnd):
            title = window_text(hwnd)
            if title:
                windows.append({"hwnd": hwnd, "pid": window_pid(hwnd), "title": title})
        return True

    user32.EnumWindows(callback, 0)
    return windows


def windows_for_pids(pids):
    return [window for window in enum_visible_windows() if window["pid"] in pids]


def set_foreground_window(hwnd):
    if not hwnd:
        return False

    user32.ShowWindow(hwnd, SW_RESTORE)

    foreground = user32.GetForegroundWindow()
    foreground_thread = user32.GetWindowThreadProcessId(foreground, None)
    target_thread = user32.GetWindowThreadProcessId(hwnd, None)
    current_thread = kernel32.GetCurrentThreadId()

    user32.AttachThreadInput(current_thread, target_thread, True)
    if foreground_thread:
        user32.AttachThreadInput(current_thread, foreground_thread, True)

    try:
        user32.BringWindowToTop(hwnd)
        success = bool(user32.SetForegroundWindow(hwnd))
    finally:
        if foreground_thread:
            user32.AttachThreadInput(current_thread, foreground_thread, False)
        user32.AttachThreadInput(current_thread, target_thread, False)

    return success


def focus_valorant_window():
    for window in enum_visible_windows():
        title = window["title"].lower()
        if any(keyword in title for keyword in VALORANT_TITLE_KEYWORDS):
            success = set_foreground_window(window["hwnd"])
            if success:
                print(f"Focused Valorant window: {window['title']}", flush=True)
            else:
                print(
                    f"Tried to focus Valorant window: {window['title']}", flush=True
                )
            return success

    print("Could not find a visible Valorant window to focus.", flush=True)
    return False


class DouyinSession:
    def __init__(self, process, browser_path):
        self.process = process
        self.browser_path = browser_path
        self.root_pid = process.pid if process else None
        self.closed = False

    @classmethod
    def launch(cls):
        browser_path = find_browser_executable()
        if not browser_path:
            raise RuntimeError(
                "Microsoft Edge or Google Chrome was not found. "
                "Install one of them to use auto-close safely."
            )

        os.makedirs(BROWSER_PROFILE_DIR, exist_ok=True)
        screen_width, screen_height = get_primary_screen_size()
        window_width = max(420, int(screen_width * DOUYIN_WINDOW_WIDTH_RATIO))
        window_height = max(640, int(screen_height * 0.96))
        window_x = max(0, screen_width - window_width)
        window_y = 0

        args = [
            browser_path,
            f"--user-data-dir={BROWSER_PROFILE_DIR}",
            "--no-first-run",
            "--disable-restore-session-state",
            f"--window-size={window_width},{window_height}",
            f"--window-position={window_x},{window_y}",
            f"--app={DOUYIN_URL}",
        ]
        process = subprocess.Popen(args)
        session = cls(process, browser_path)
        threading.Thread(target=session.position_window_when_ready, daemon=True).start()
        return session

    def pids(self):
        return descendant_pids(self.root_pid)

    def windows(self):
        return windows_for_pids(self.pids())

    def position_window_when_ready(self):
        screen_width, screen_height = get_primary_screen_size()
        window_width = max(420, int(screen_width * DOUYIN_WINDOW_WIDTH_RATIO))
        window_height = max(640, int(screen_height * 0.96))
        window_x = max(0, screen_width - window_width)
        window_y = 0

        for _attempt in range(30):
            if self.closed:
                return
            windows = self.windows()
            if windows:
                for window in windows:
                    user32.MoveWindow(
                        window["hwnd"],
                        window_x,
                        window_y,
                        window_width,
                        window_height,
                        True,
                    )
                return
            time.sleep(0.2)

    def is_alive(self):
        if self.closed:
            return False
        if self.process and self.process.poll() is None:
            return True
        return bool(self.windows())

    def close(self):
        if self.closed:
            return
        self.closed = True

        pids = self.pids()
        for window in windows_for_pids(pids):
            user32.PostMessageW(window["hwnd"], WM_CLOSE, 0, 0)

        time.sleep(1.0)

        if self.process and self.process.poll() is None:
            try:
                subprocess.run(
                    ["taskkill", "/PID", str(self.root_pid), "/T"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                )
            except OSError:
                self.process.terminate()


def watch_round_start(session):
    global active_session

    if detector is None:
        return

    if not detector.has_round_start_calibration:
        print(
            "Round-start auto-close is disabled until you run "
            "--calibrate-round-start or --calibrate-alive.",
            flush=True,
        )
        return

    consecutive_matches = 0
    print("Watching screen pixels for next round/start HUD...", flush=True)

    while session.is_alive():
        result = detector.check_round_start()
        if result["allowed"]:
            consecutive_matches += 1
            print(
                f"Round-start candidate {consecutive_matches}/"
                f"{detector.round_start_required_matches}: {result['reason']}",
                flush=True,
            )
        else:
            consecutive_matches = 0

        if consecutive_matches >= detector.round_start_required_matches:
            print("Round start detected. Closing Douyin and returning to Valorant.", flush=True)
            session.close()
            focus_valorant_window()
            with session_lock:
                if active_session is session:
                    active_session = None
            return

        time.sleep(detector.round_start_poll_seconds)

    with session_lock:
        if active_session is session:
            active_session = None
    print("Douyin window closed; watcher stopped.", flush=True)


def open_douyin_with_auto_close():
    global active_session

    with session_lock:
        if active_session and active_session.is_alive():
            print("Douyin is already open; keeping the existing watcher.", flush=True)
            return

        active_session = DouyinSession.launch()
        session = active_session

    print("Opened Douyin in a dedicated app window.", flush=True)
    threading.Thread(target=watch_round_start, args=(session,), daemon=True).start()


def handle_hotkey():
    if detector is None:
        print("Screen gate is unavailable. Hotkey blocked.", flush=True)
        return

    result = detector.check_death()
    print(f"{HOTKEY_NAME} detected: {result['reason']}", flush=True)
    if result["allowed"]:
        try:
            open_douyin_with_auto_close()
        except RuntimeError as error:
            print(str(error), flush=True)


def maybe_trigger():
    global armed, last_triggered_at

    now = time.monotonic()
    if not armed:
        return
    if not HOTKEY_KEYS.issubset(pressed):
        return
    if now - last_triggered_at < COOLDOWN_SECONDS:
        return

    armed = False
    last_triggered_at = now
    threading.Thread(target=handle_hotkey, daemon=True).start()


@LowLevelKeyboardProc
def keyboard_proc(n_code, w_param, l_param):
    global armed

    if n_code == 0:
        event = int(w_param)
        data = ctypes.cast(l_param, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
        vk = int(data.vkCode)

        if vk in HOTKEY_KEYS:
            if event in (WM_KEYDOWN, WM_SYSKEYDOWN):
                pressed.add(vk)
                maybe_trigger()
            elif event in (WM_KEYUP, WM_SYSKEYUP):
                pressed.discard(vk)
                if not HOTKEY_KEYS.issubset(pressed):
                    armed = True

    return user32.CallNextHookEx(hook_handle, n_code, w_param, l_param)


def install_hook():
    global hook_handle

    module_handle = kernel32.GetModuleHandleW(None)
    hook_handle = user32.SetWindowsHookExW(
        WH_KEYBOARD_LL,
        keyboard_proc,
        module_handle,
        0,
    )
    if not hook_handle:
        raise ctypes.WinError(ctypes.get_last_error())


def uninstall_hook():
    global hook_handle

    if hook_handle:
        user32.UnhookWindowsHookEx(hook_handle)
        hook_handle = None


def stop(_signum=None, _frame=None):
    global active_session

    uninstall_hook()
    with session_lock:
        session = active_session
        active_session = None
    if session:
        session.close()
    print("\nHotkey listener stopped.", flush=True)
    sys.exit(0)


def message_loop():
    msg = wintypes.MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))


def parse_args():
    parser = argparse.ArgumentParser(
        description=(
            "Open Douyin with D+Y only when the screen matches a calibrated "
            "death-state HUD signature, then close it when round-start HUD "
            "is detected."
        )
    )
    parser.add_argument(
        "--config",
        default=DEFAULT_CONFIG_PATH,
        help="Path to the device-local screen calibration file.",
    )
    parser.add_argument(
        "--calibrate-dead",
        action="store_true",
        help="Capture the current screen as the death/spectator HUD reference.",
    )
    parser.add_argument(
        "--calibrate-alive",
        action="store_true",
        help="Capture the current screen as an alive HUD reference.",
    )
    parser.add_argument(
        "--calibrate-round-start",
        action="store_true",
        help="Capture the current screen as the next-round/buy-phase HUD reference.",
    )
    parser.add_argument(
        "--check",
        choices=("death", "round-start"),
        nargs="?",
        const="death",
        default=None,
        help="Check the current screen against one calibration, then exit.",
    )
    parser.add_argument(
        "--countdown",
        type=int,
        default=5,
        help="Seconds to wait before capturing a calibration screenshot.",
    )
    return parser.parse_args()


def run_listener(config_path):
    global detector

    detector = ScreenGate(config_path)
    if not detector.is_calibrated:
        print(
            f"No death calibration found at {config_path}. "
            "The hotkey will be blocked until you run --calibrate-dead.",
            flush=True,
        )
    if not detector.has_round_start_calibration:
        print(
            "No round-start calibration found. Douyin can open after death, "
            "but auto-close is disabled until you run --calibrate-round-start.",
            flush=True,
        )

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)

    install_hook()
    print(f"{HOTKEY_NAME} hotkey listener is running.", flush=True)
    print(
        f"Press {HOTKEY_NAME} to open {DOUYIN_URL} when death HUD is detected.",
        flush=True,
    )
    print("Douyin will close when round-start HUD is detected.", flush=True)
    print("Press Ctrl+C in this window to stop.", flush=True)

    try:
        message_loop()
    finally:
        uninstall_hook()


def main():
    args = parse_args()

    if args.calibrate_dead:
        calibrate(args.config, "dead_samples", args.countdown)
        return

    if args.calibrate_alive:
        calibrate(args.config, "alive_samples", args.countdown)
        return

    if args.calibrate_round_start:
        calibrate(args.config, "round_start_samples", args.countdown)
        return

    if args.check == "death":
        result = ScreenGate(args.config).check_death()
        print(result["reason"], flush=True)
        return

    if args.check == "round-start":
        result = ScreenGate(args.config).check_round_start()
        print(result["reason"], flush=True)
        return

    run_listener(args.config)


if __name__ == "__main__":
    main()
