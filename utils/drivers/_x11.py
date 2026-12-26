"""Linux/X11 兼容层 —— 为 Fhoe-Rail 的 drivers 提供 Win32 等价能力。

设计目标：业务逻辑(core/vision/flows)零改动，只在 drivers 层把 Win32 调用换成 X11。
依赖：python-Xlib(已装) + xdotool(已装) + Pillow(已装)。不依赖 pyautogui 的窗口 API(Linux 下没有)。

对外接口刻意对齐 pyautogui/win32gui 的返回形状，方便上层少改：
  - WinInfo: 像 pygetwindow 的窗口对象，有 title/left/top/width/height/restore()/_hWnd
  - list_windows(): 所有可见窗口
  - get_window_rect(hwnd) -> (left, top, right, bottom)
  - activate(hwnd) / is_visible(hwnd) / is_fullscreen(hwnd)
  - grab_screen(region) -> PIL.Image (RGB)
  - move_to/click/mouse_down/mouse_up/scroll/mouse_move_rel
  - key_down/key_up/tap_key
"""
import os
import subprocess
import time

from Xlib import X, XK, display as Xdisplay
from PIL import ImageGrab

DISPLAY = os.environ.get("DISPLAY", ":1")


def _d():
    return Xdisplay.Display(DISPLAY)


# ---------- 窗口 ----------
class WinInfo:
    """轻量窗口对象，字段对齐 pygetwindow 的 Win32Window。"""
    def __init__(self, wid, title, x, y, w, h, viewable):
        self._hWnd = wid                 # 十六进制字符串，如 "0x2800007"
        self.title = title or ""
        self.left, self.top = x, y
        self.width, self.height = w, h
        self.viewable = viewable

    def restore(self):
        # X11 没有最小化概念的统一 API；map + activate 即可
        xdo("windowmap", self._hWnd)
        activate(self._hWnd)
        return True

    def __repr__(self):
        return f"WinInfo({self._hWnd}, {self.title!r}, {self.width}x{self.height})"



def _wm_name(w, d=None):
    """读窗口标题：优先 EWMH _NET_WM_NAME（Chrome/现代应用用这个），回退旧 WM_NAME。"""
    try:
        from Xlib import X
        if d is None:
            d = Xdisplay.Display(DISPLAY)
        atom = d.intern_atom("_NET_WM_NAME")
        prop = w.get_full_property(atom, X.AnyPropertyType)
        if prop and prop.value:
            v = prop.value
            return v.decode("utf-8", "replace") if isinstance(v, bytes) else str(v)
    except Exception:
        pass
    try:
        return w.get_wm_name() or ""
    except Exception:
        return ""

def _query_tree_win(display, window):
    """递归收集窗口；Xlib 几何是相对父窗口的，需 translate 到根坐标。"""
    out = []
    def walk(w):
        try:
            name = _wm_name(w, display)
            attrs = w.get_attributes()
            if name and name.strip() and attrs.map_state == X.IsViewable:
                g = w.get_geometry()
                # 转成根坐标
                try:
                    origin = w.translate_coords(display.screen().root, 0, 0)
                    rx, ry = origin.x, origin.y
                except Exception:
                    rx, ry = g.x, g.y
                out.append(WinInfo(hex(w.id), name, rx, ry, g.width, g.height, True))
        except Exception:
            pass
        try:
            for c in w.query_tree().children:
                walk(c)
        except Exception:
            pass
    walk(display.screen().root)
    return out


def list_windows():
    d = _d()
    try:
        return _query_tree_win(d, d.screen().root)
    finally:
        d.close()


def is_target_window(win):
    """与 Window.is_target_window 同规则。"""
    title = (win.title or "").replace(" ", "").replace("·", "")
    return title == "崩坏：星穹铁道" or "云星穹铁道" in title


def get_window_rect(hwnd):
    """返回 (left, top, right, bottom)，对齐 win32gui.GetWindowRect。"""
    d = _d()
    try:
        w = d.create_resource_object("window", int(hwnd, 16))
        g = w.get_geometry()
        origin = w.translate_coords(d.screen().root, 0, 0)
        x, y = origin.x, origin.y
        return (x, y, x + g.width, y + g.height)
    finally:
        d.close()


def is_visible(hwnd):
    try:
        d = _d()
        w = d.create_resource_object("window", int(hwnd, 16))
        vis = w.get_attributes().map_state == X.IsViewable
        d.close()
        return vis
    except Exception:
        return False


def get_active_window():
    d = _d()
    try:
        focused = d.get_input_focus().focus
        # 可能是 None / PointerRoot，向上找有名字的窗口
        for _ in range(6):
            if focused is None or focused.id in (0, 1):
                return None
            try:
                name = _wm_name(focused, d)
                if name and name.strip():
                    return hex(focused.id)
            except Exception:
                pass
            try:
                focused = focused.query_tree().parent
            except Exception:
                return None
        return None
    finally:
        d.close()


def activate(hwnd):
    """xdotool windowactivate，等价 SetForegroundWindow 的实用效果。"""
    r = xdo("windowactivate", "--sync", hwnd)
    if r.returncode != 0:
        # 退路：windowfocus + raise
        xdo("windowfocus", hwnd)
        xdo("windowraise", hwnd)
    time.sleep(0.15)
    return is_active(hwnd)


def is_active(hwnd):
    return get_active_window() == hwnd


def is_fullscreen(hwnd):
    """全屏判定：几何是否等于根窗口尺寸。"""
    try:
        l, t, r, b = get_window_rect(hwnd)
        d = _d()
        g = d.screen().root.get_geometry()
        d.close()
        return (l, t, r, b) == (0, 0, g.width, g.height)
    except Exception:
        return False


def screen_size():
    d = _d()
    try:
        g = d.screen().root.get_geometry()
        return (g.width, g.height)
    finally:
        d.close()


# ---------- 截图 ----------
def grab_screen(region=None):
    """region=(left, top, right, bottom)；返回 PIL.Image RGB。"""
    if region is None:
        return ImageGrab.grab(xdisplay=DISPLAY)
    l, t, r, b = [int(v) for v in region]
    return ImageGrab.grab(bbox=(l, t, r, b), xdisplay=DISPLAY)


# ---------- xdotool ----------
def xdo(*args):
    cmd = ["xdotool", *[str(a) for a in args]]
    env = dict(os.environ)
    env["DISPLAY"] = DISPLAY
    return subprocess.run(cmd, capture_output=True, text=True, env=env)


# ---------- 鼠标 ----------
def move_to(x, y):
    xdo("mousemove", int(x), int(y))


def get_cursor_pos():
    r = xdo("getmouselocation")
    # x:123 y:456 screen:0 window:...
    xs, ys = None, None
    for tok in r.stdout.split():
        if tok.startswith("x:"):
            xs = int(tok[2:])
        elif tok.startswith("y:"):
            ys = int(tok[2:])
    return (xs or 0, ys or 0)


def mouse_down():
    xdo("mousedown", "1")


def mouse_up():
    xdo("mouseup", "1")


def click(x=None, y=None, clicks=1, interval=0.1):
    if x is not None and y is not None:
        xdo("mousemove", int(x), int(y))
    for _ in range(clicks):
        xdo("click", "1")
        if interval:
            time.sleep(interval)


def mouse_move_rel(dx, dy=0):
    xdo("mousemove_relative", "--", int(dx), int(dy))


def scroll(clicks):
    # xdotool: 4=上 5=下
    btn = 4 if clicks > 0 else 5
    for _ in range(abs(int(clicks))):
        xdo("click", str(btn))


def drag(x, y, end_x, end_y, press_time=0):
    """X11 拖拽（xdotool）。云游戏下无效，仅作无 CDP 桥接时的兜底。"""
    x, y, end_x, end_y = int(x), int(y), int(end_x), int(end_y)
    xdo("mousemove", x, y)
    xdo("mousedown", "1")
    steps = 6
    for i in range(1, steps + 1):
        xi = int(x + (end_x - x) * i / steps)
        yi = int(y + (end_y - y) * i / steps)
        xdo("mousemove", xi, yi)
        time.sleep(0.03)
    if press_time:
        time.sleep(press_time)
    xdo("mouseup", "1")


# ---------- 键盘 ----------
_XDOT_KEY = {
    "space": "space", "caps": "capslock", "alt": "alt", "alt_l": "alt_l",
    "alt_r": "alt_r", "shift": "shift", "shift_l": "shift_l", "shift_r": "shift_r",
    "ctrl": "ctrl", "ctrl_l": "ctrl_l", "ctrl_r": "ctrl_r", "esc": "Escape",
    "enter": "Return", "tab": "Tab", "backspace": "BackSpace",
}


def norm_key(name):
    return _XDOT_KEY.get(str(name).lower(), str(name))


def key_down(name):
    xdo("keydown", norm_key(name))


def key_up(name):
    xdo("keyup", norm_key(name))


def tap_key(name):
    xdo("key", norm_key(name))
