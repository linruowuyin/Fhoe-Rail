"""把 X11 兼容层伪装成 win32* 模块，让 drivers 层在 Linux 下零改动运行。

用法：在 fhoe.py 最顶部 `from utils.drivers import win32shim; win32shim.install()`。
install() 只在非 win32 时注入 sys.modules；Windows 下完全是 no-op。
"""
import sys
import types

IS_WIN = sys.platform == "win32"


def install():
    if IS_WIN:
        return False
    from utils.drivers import _x11

    # ---------- win32con 常量 ----------
    con = types.ModuleType("win32con")
    consts = dict(
        VK_MENU=0x12, VK_SHIFT=0x10, VK_CONTROL=0x11, VK_ESCAPE=0x1B,
        KEYEVENTF_KEYUP=0x0002, KEYEVENTF_EXTENDEDKEY=0x0001,
        MOUSEEVENTF_LEFTDOWN=0x0002, MOUSEEVENTF_LEFTUP=0x0004,
        MOUSEEVENTF_RIGHTDOWN=0x0008, MOUSEEVENTF_RIGHTUP=0x0010,
        MOUSEEVENTF_MOVE=0x0001, MOUSEEVENTF_WHEEL=0x0800,
        GWL_STYLE=-16, WS_OVERLAPPEDWINDOW=0x00CF0000,
        SW_RESTORE=9, SW_SHOW=5, HWND_TOPMOST=-1, HWND_NOTOPMOST=-2,
        SWP_NOMOVE=0x0002, SWP_NOSIZE=0x0001, WM_PAINT=0x000F,
        MONITOR_DEFAULTTONEAREST=0x0002, LOGPIXELSX=88, LOGPIXELSY=90,
    )
    for k, v in consts.items():
        setattr(con, k, v)
    sys.modules["win32con"] = con

    # ---------- win32gui ----------
    gui = types.ModuleType("win32gui")

    def _hi(h):
        return h if isinstance(h, str) else hex(int(h))

    def IsWindowVisible(h):
        return _x11.is_visible(_hi(h))

    def EnumWindows(callback, param):
        for w in _x11.list_windows():
            callback(w._hWnd, param)
        return True

    def GetWindowText(h):
        for w in _x11.list_windows():
            if w._hWnd == _hi(h):
                return w.title
        return ""

    def GetWindowRect(h):
        return _x11.get_window_rect(_hi(h))

    def GetClientRect(h):
        l, t, r, b = _x11.get_window_rect(_hi(h))
        return (0, 0, r - l, b - t)

    def ClientToScreen(h, pt):
        l, t, r, b = _x11.get_window_rect(_hi(h))
        return (l + pt[0], t + pt[1])

    def GetForegroundWindow():
        a = _x11.get_active_window()
        return a if a else 0

    def SetForegroundWindow(h):
        return _x11.activate(_hi(h))

    def BringWindowToTop(h):
        _x11.xdo("windowraise", _hi(h))
        return True

    def SetWindowPos(h, after, x, y, cx, cy, flags):
        _x11.xdo("windowraise", _hi(h))
        return True

    def IsIconic(h):
        return False  # X11 无统一最小化态；需要时可按 _NET_WM_STATE_HIDDEN 扩展

    def ShowWindow(h, cmd):
        _x11.xdo("windowmap", _hi(h))
        return True

    def GetWindowLong(h, index):
        # 让 is_fullscreen 走"有边框"分支（返回带 WS_OVERLAPPEDWINDOW 的样式）
        return con.WS_OVERLAPPEDWINDOW

    def GetWindowDC(h):
        return object()  # 占位；capture_window_background 里后续会失败并走 fallback

    def ReleaseDC(h, dc):
        return True

    def DeleteObject(obj):
        return True

    def SendMessage(h, msg, wparam, lparam):
        return 0

    for name, fn in list(locals().items()):
        if name.startswith("_") or not callable(fn):
            continue
        if name in ("install",):
            continue
        setattr(gui, name, fn)

    def CreateDC(device, driver, unused):
        return object()  # 占位，GetDeviceCaps 不依赖它

    sys.modules["win32gui"] = gui

    # ---------- win32process ----------
    proc = types.ModuleType("win32process")

    def GetWindowThreadProcessId(h):
        # X11 下用 _NET_WM_PID；拿不到就返回 0
        try:
            from utils.drivers import _x11 as x
            d = x._d()
            wobj = d.create_resource_object("window", int(_hi(h), 16))
            pid = wobj.get_full_property(d.intern_atom("_NET_WM_PID"), 0)
            d.close()
            return (0, int(pid.value[0]) if pid else 0)
        except Exception:
            return (0, 0)

    proc.GetWindowThreadProcessId = GetWindowThreadProcessId
    sys.modules["win32process"] = proc

    # ---------- win32api ----------
    api = types.ModuleType("win32api")

    # 修饰键状态表：模拟 Win32 GetKeyState 的按下位（高位为 1 表示按下）。
    # 原实现 GetKeyState 恒返回 0，导致 click_target_with_alt 的「当前态 != 初始态才释放」
    # 条件永假、ALT 按下后永不释放（卡键）。这里由 keybd_event 自己维护。
    _MOD_STATE = {}

    def keybd_event(vk, scan=0, flags=0, extra=0):
        # 只需处理 ALT/ESC 等少数键；VK→xdotool 键名
        vkmap = {0x12: "alt", 0x10: "shift", 0x11: "ctrl", 0x1B: "Escape"}
        name = vkmap.get(vk)
        if not name:
            return
        if flags & con.KEYEVENTF_KEYUP:
            _MOD_STATE[vk] = 0
            _x11.key_up(name)
        else:
            _MOD_STATE[vk] = -128  # 0x8000：按下
            _x11.key_down(name)

    def mouse_event(flags, dx, dy, data=0, extra=0):
        if flags & con.MOUSEEVENTF_LEFTDOWN:
            _x11.mouse_down()
        elif flags & con.MOUSEEVENTF_LEFTUP:
            _x11.mouse_up()
        elif flags & con.MOUSEEVENTF_RIGHTDOWN:
            _x11.xdo("mousedown", "3")
        elif flags & con.MOUSEEVENTF_RIGHTUP:
            _x11.xdo("mouseup", "3")
        elif flags & con.MOUSEEVENTF_MOVE:
            _x11.mouse_move_rel(dx, dy)

    def SetCursorPos(pt):
        _x11.move_to(pt[0], pt[1])

    def GetCursorPos():
        return _x11.get_cursor_pos()

    def GetKeyState(vk):
        return _MOD_STATE.get(vk, 0)

    def GetCurrentThreadId():
        return 0

    def AttachThreadInput(a, b, attach):
        return True

    def MonitorFromPoint(pt, flag):
        return 0

    def GetMonitorInfo(handle):
        w, h = _x11.screen_size()
        return {"Monitor": (0, 0, w, h)}


    def EnumDisplayMonitors():
        # Linux/X11 单屏，返回一个占位 handle
        return [(0, None, (0, 0, *_x11.screen_size()))]

    api.EnumDisplayMonitors = EnumDisplayMonitors
    api.keybd_event = keybd_event
    api.mouse_event = mouse_event
    api.SetCursorPos = SetCursorPos
    api.GetCursorPos = GetCursorPos
    api.GetKeyState = GetKeyState
    api.GetCurrentThreadId = GetCurrentThreadId
    api.AttachThreadInput = AttachThreadInput
    api.MonitorFromPoint = MonitorFromPoint
    api.GetMonitorInfo = GetMonitorInfo
    sys.modules["win32api"] = api


    # ---------- win32print ----------
    printer = types.ModuleType("win32print")
    def GetDeviceCaps(dc, index):
        # 固定 96dpi => scale 1.0；118 是窗口宽，返回屏幕宽
        if index == 118:
            return _x11.screen_size()[0]
        return 96
    printer.GetDeviceCaps = GetDeviceCaps
    sys.modules["win32print"] = printer

    # ---------- win32ui ----------
    ui = types.ModuleType("win32ui")

    class _FailDC:
        def __getattr__(self, name):
            raise RuntimeError("win32ui DC 在 Linux 下不可用，走 ImageGrab fallback")

    def CreateDCFromHandle(h):
        return _FailDC()

    def CreateBitmap():
        return _FailDC()

    ui.CreateDCFromHandle = CreateDCFromHandle
    ui.CreateBitmap = CreateBitmap
    sys.modules["win32ui"] = ui

    # ---------- 给 pyautogui 补 Windows 专有 API ----------
    import pyautogui

    def getAllWindows():
        return _x11.list_windows()

    if not hasattr(pyautogui, "getAllWindows"):
        pyautogui.getAllWindows = getAllWindows

    # ctypes.windll 在 Linux 不存在；mouse_event.py / window.py 里都在 try 里，
    # 但为了干净，给 ctypes 补一个 no-op windll
    import ctypes
    if not hasattr(ctypes, "windll"):
        class _Windll:
            def __getattr__(self, name):
                return _Windll()
            def __call__(self, *a, **k):
                return 0
        ctypes.windll = _Windll()

    # ---------- 云游戏 CDP 鼠标桥接 ----------
    # 云游戏画面是 <video>，输入走 DIV.game-player__event-layer，只认 CDP 事件。
    # xdotool 键盘能进游戏，但鼠标点击/相对移动进不去 —— 用 CDP 替换鼠标函数。
    global _CDP_OK
    _CDP_OK = False
    try:
        import socket
        _port = None
        for _try_port in (9222, 9223):
            _s = socket.socket(); _s.settimeout(0.3)
            if _s.connect_ex(("127.0.0.1", _try_port)) == 0:
                _port = _try_port
                _s.close()
                break
            _s.close()
        if _port:
            from utils.drivers import cdp_bridge
            _CDP_OK = cdp_bridge.enable(_port)
            if _CDP_OK:
                # 覆盖 _x11 的鼠标函数，让 win32api/win32gui shim 调用走 CDP
                _x11.move_to = cdp_bridge.move_to
                _x11.click = cdp_bridge.click
                _x11.mouse_down = cdp_bridge.mouse_down
                _x11.mouse_up = cdp_bridge.mouse_up
                _x11.mouse_move_rel = cdp_bridge.mouse_move_rel
                _x11.scroll = cdp_bridge.scroll
                _x11.drag = cdp_bridge.drag
                # win32api shim 里直接引用了 _x11 的这些函数，自动生效
                print("[win32shim] 云游戏 CDP 鼠标桥接已启用")
    except Exception as _e:
        print(f"[win32shim] CDP 桥接跳过: {_e}")

    return True

