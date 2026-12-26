import sys
import time

from pynput.keyboard import Controller as KeyboardController
from pynput.keyboard import Key as KeyboardKey

# 特殊键名映射，避免 pynput 收到字符串时抛异常或行为异常
_KEY_MAP = {
    "space": KeyboardKey.space,
    "caps": KeyboardKey.caps_lock,
    "alt": KeyboardKey.alt,
    "alt_l": KeyboardKey.alt_l,
    "alt_r": KeyboardKey.alt_r,
    "shift": KeyboardKey.shift,
    "shift_l": KeyboardKey.shift_l,
    "shift_r": KeyboardKey.shift_r,
    "ctrl": KeyboardKey.ctrl,
    "ctrl_l": KeyboardKey.ctrl_l,
    "ctrl_r": KeyboardKey.ctrl_r,
    "esc": KeyboardKey.esc,
    "enter": KeyboardKey.enter,
    "tab": KeyboardKey.tab,
    "backspace": KeyboardKey.backspace,
}


class KeyboardEvent:
    def __init__(self):
        self.keyboard = KeyboardController()

    @staticmethod
    def translate_key(key_name: str):
        """
        转换key，支持特殊键名映射
        """
        return _KEY_MAP.get(key_name, key_name)

    @staticmethod
    def tap_escape(hold: float):
        """按一下 ESC（按下 hold 秒后抬起）。

        [Linux 云游戏适配] 按平台分流：
        - Windows：保留上游原路径 win32api.keybd_event（与 pynput 送的 scancode 不同，
          上游刻意区分，未经实机验证不合并）。
        - Linux：走 pynput（XTEST 直连），避免被 win32shim 拦成 xdotool 的每次 2 次
          fork（30~80ms 进程启动抖动），消除 back_to_main 高频 ESC 循环里的节奏抖动。
        """
        if sys.platform == "win32":
            import win32api
            import win32con
            win32api.keybd_event(win32con.VK_ESCAPE, 0, 0, 0)
            try:
                time.sleep(hold)
            finally:
                win32api.keybd_event(
                    win32con.VK_ESCAPE, 0, win32con.KEYEVENTF_KEYUP, 0
                )
        else:
            KeyboardEvent.press_key("esc")
            try:
                time.sleep(hold)
            finally:
                KeyboardEvent.release_key("esc")

    @staticmethod
    def press_key(key_name: str):
        """按下不放。用于需要持续按住的方向键与 Shift。"""
        KeyboardController().press(KeyboardEvent.translate_key(key_name))

    @staticmethod
    def release_key(key_name: str):
        """释放按键。"""
        KeyboardController().release(KeyboardEvent.translate_key(key_name))

    @staticmethod
    def release_all():
        """尽力释放所有可能被按住的键。

        [Linux 云游戏适配] fhoe 被 WebUI 的 proc.terminate()（SIGTERM）杀掉时，XTEST
        按住的方向键/Shift 在 X 服务器侧不会随进程死亡自动释放 → 角色在云游戏里一直跑。
        这里在退出前 best-effort 释放方向键与修饰键；重复释放已松开的键无副作用。
        """
        for k in ("shift", "shift_l", "shift_r", "alt", "alt_l", "alt_r",
                  "ctrl", "ctrl_l", "ctrl_r", "w", "a", "s", "d", "space",
                  "esc", "e", "f", "x", "v", "r"):
            try:
                KeyboardController().release(KeyboardEvent.translate_key(k))
            except Exception:
                pass

    @staticmethod
    def keyboard_press(key_name: str, delay: float = 0):
        """
        按下键盘后延迟抬起
        使用 try/finally 保证按键一定会被释放，避免异常导致按键卡住
        """
        key_name = KeyboardEvent.translate_key(key_name)
        controller = KeyboardController()
        try:
            controller.press(key_name)
            time.sleep(delay)
        finally:
            controller.release(key_name)
