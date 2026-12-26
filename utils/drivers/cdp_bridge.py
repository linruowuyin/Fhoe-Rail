"""把 Fhoe-Rail 的鼠标操作桥接到云游戏的 CDP 输入层。

云游戏画面是 <video>，输入层是 DIV.game-player__event-layer，只正确响应
CDP dispatched 事件和网页内 dispatchEvent 的 mousemove(movementX/Y)。
X11 的 xdotool 点击/相对移动传不进游戏（键盘可以）。所以鼠标走 CDP。

只在本进程内懒加载一个 selenium driver 连 9222；不碰助手自己的会话。

[Linux 云游戏适配] 串流有延迟：发位移/点击后画面不会立刻更新，
Fhoe-Rail 若只等 0.2s 就截图，抓到的是旧帧，导致视角校准算角度差为 0、
传送点击基于过期帧算坐标而点偏。这里在每个鼠标动作后做"等新帧"同步：
连续抓低质量 JPEG 比对，直到画面变化或超时再返回。
"""
import os
import time
import base64

_DRIVER = None
_LAST = [0, 0]
_ENABLED = False

# 与助手 module/automation/cdp_input.py 里相同的相对鼠标脚本（伪造 pointer lock）
_REL_MOUSE = r"""
async (dx, dy, expires) => {
    const expired = () => expires !== null && Date.now() >= expires;
    const player = document.querySelector('.game-player');
    const layer = player?.querySelector('.game-player__event-layer');
    if (expired() || !player || !layer || !layer.getClientRects().length
            || getComputedStyle(layer).visibility === 'hidden') return false;
    // [Linux 云游戏适配] 真实 pointer lock 已生效时直接给锁定元素派发带 movementX/Y 的
    // mousemove，保持原生锁状态（状态A），不再伪造 pointer lock。
    const realLock = document.pointerLockElement;
    if (realLock && player.contains(realLock)) {
        const rect = layer.getBoundingClientRect();
        realLock.dispatchEvent(new MouseEvent('mousemove', {bubbles:true, cancelable:true, view:window,
            clientX:rect.x+rect.width/2, clientY:rect.y+rect.height/2, movementX:dx, movementY:dy}));
        return true;
    }
    const key = Symbol.for('March7thAssistant.relativeMouse');
    if (!window[key]) {
        const request = Object.getOwnPropertyDescriptor(Element.prototype, 'requestPointerLock');
        const pointer = Object.getOwnPropertyDescriptor(document, 'pointerLockElement');
        const exit = Object.getOwnPropertyDescriptor(document, 'exitPointerLock');
        const nativePointer = Object.getOwnPropertyDescriptor(Document.prototype, 'pointerLockElement');
        const nativeExit = document.exitPointerLock;
        const nativeElement = document.pointerLockElement;
        if (nativeElement && !player.contains(nativeElement)) return false;
        const state = window[key] = {element: nativeElement, restore() {
            Object.defineProperty(Element.prototype, 'requestPointerLock', request);
            if (pointer) Object.defineProperty(document, 'pointerLockElement', pointer);
            else delete document.pointerLockElement;
            if (exit) Object.defineProperty(document, 'exitPointerLock', exit);
            else delete document.exitPointerLock;
            delete window[key];
        }};
        Object.defineProperty(document, 'pointerLockElement', {configurable:true, get() {
            return state.element?.isConnected ? state.element : nativePointer?.get.call(document);
        }});
        Object.defineProperty(Element.prototype, 'requestPointerLock', {configurable:true, writable:true,
            value:function(...args) {
                if (!this.closest('.game-player')) return request.value.apply(this, args);
                state.element = this;
                document.dispatchEvent(new Event('pointerlockchange'));
                return Promise.resolve();
            }});
        Object.defineProperty(document, 'exitPointerLock', {configurable:true, writable:true, value:function() {
            if (!state.element) return nativeExit.call(document);
            state.element = null;
            document.dispatchEvent(new Event('pointerlockchange'));
        }});
        if (nativeElement) nativeExit.call(document);
    }
    layer.dispatchEvent(new MouseEvent('mouseenter', {view:window}));
    const mouse = document.querySelector('#app')?.__vue_app__?.config.globalProperties.$pinia?._s.get('gameMouse');
    if (mouse && typeof mouse.setCursorStatus === 'function') {
        await mouse.setCursorStatus();
        if (mouse.isOutside || !mouse.isCursorStatusSynced) return false;
    } else if (!document.pointerLockElement) {
        await layer.requestPointerLock();
    }
    const target = document.pointerLockElement;
    if (expired() || !target || !player.contains(target)) return false;
    const rect = layer.getBoundingClientRect();
    target.dispatchEvent(new MouseEvent('mousemove', {bubbles:true, cancelable:true, view:window,
        clientX:rect.x+rect.width/2, clientY:rect.y+rect.height/2, movementX:dx, movementY:dy}));
    return true;
}
"""

# ---- 指针锁修复（Linux Chromium 不支持 unadjustedMovement） ----
# 游戏在异步流程里调 requestPointerLock({unadjustedMovement:true})；Linux Chromium
# 不支持该选项 → NotSupportedError（且异步里已丢失 user gesture 时还会 NotAllowedError）
# → pointerLockElement 恒为 null → 状态C：鼠标指针不吞、视角不跟、点击变平A。
# 这里在页面里把选项里的 unadjustedMovement 剥掉再调原函数，让原生 pointer lock 真正生效。
_PL_STRIP = r"""
(() => {
  if (window.__fhPlStrip) return 'already';
  window.__fhPlStrip = true;
  const orig = Element.prototype.requestPointerLock;
  Element.prototype.requestPointerLock = function(options){
    try {
      if (options && options.unadjustedMovement) {
        const o = Object.assign({}, options);
        delete o.unadjustedMovement;
        return orig.call(this, Object.keys(o).length ? o : undefined);
      }
    } catch(e) {}
    return orig.apply(this, arguments);
  };
  return 'stripped';
})()
"""

_PL_ENSURE = r"""
(async () => {
  if (window[Symbol.for('March7thAssistant.relativeMouse')]?.element?.isConnected) return 'fake-locked';
  if (document.pointerLockElement) return 'already:' + (document.pointerLockElement.className || document.pointerLockElement.tagName);
  const layer = document.querySelector('.game-player__event-layer');
  if (!layer || !layer.getClientRects().length) return 'no-layer';
  try {
    await layer.requestPointerLock();
  } catch (e) {
    return 'err:' + (e && e.name || e);
  }
  await new Promise(r => setTimeout(r, 250));
  if (!document.pointerLockElement) return 'not-locked';
  // 同步游戏 pinia store 的内部指针状态，避免浏览器已锁但游戏以为光标可见而错乱
  try {
    const s = document.querySelector('#app')?.__vue_app__?.config.globalProperties.$pinia?._s.get('gameMouse');
    if (s) {
      s.isCursorLocked = true;
      s.isRemoteCursorLocked = true;
      s.isCursorVisible = false;
      s.isRemoteCursorVisible = false;
      s.isCursorLockSynced = true;
      s.isCursorVisibleSynced = true;
      s.isCursorStatusSynced = true;
    }
  } catch (e) {}
  return 'locked:' + (document.pointerLockElement.className || '');
})()
"""


def _install_pl_strip():
    """注入 requestPointerLock 剥离补丁；用 addScriptToEvaluateOnNewDocument 让刷新后也生效。"""
    if _DRIVER is None:
        return
    try:
        _DRIVER.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument", {"source": _PL_STRIP})
    except Exception:
        pass
    try:
        _DRIVER.execute_cdp_cmd("Runtime.evaluate", {"expression": _PL_STRIP, "returnByValue": True})
    except Exception:
        pass


def _pl_status():
    """只读查看当前 pointer lock 状态，不主动申请（避免在地图/菜单打开时抢锁）。"""
    if not _ENABLED or _DRIVER is None:
        return 'disabled'
    try:
        res = _DRIVER.execute_cdp_cmd("Runtime.evaluate", {
            "expression": "document.pointerLockElement ? 'locked:' + (document.pointerLockElement.className || '') : 'none'",
            "returnByValue": True,
        })
        return res.get("result", {}).get("value") or 'none'
    except Exception as e:
        return f"err:{e}"


def ensure_pointer_lock():
    """确保游戏处于真实 pointer lock 状态（状态A）。返回状态字符串。"""
    if not _ENABLED or _DRIVER is None:
        return 'disabled'
    try:
        _install_pl_strip()
        res = _DRIVER.execute_cdp_cmd("Runtime.evaluate", {
            "expression": _PL_ENSURE, "awaitPromise": True, "returnByValue": True,
            "userGesture": True,
        })
        status = res.get("result", {}).get("value")
        return status if isinstance(status, str) else repr(status)
    except Exception as e:
        return f"err:{e}"


# ---- 串流帧同步 ----
_SYNC_ENABLED = True          # 设为 False 可整体关闭帧同步
_FRAME_WAIT_MAX = 1.6         # 最多等待新帧的秒数
_FRAME_POLL = 0.12            # 抓帧间隔
_FRAME_JPEG_Q = 25            # 比对用低质量 JPEG，够判断画面是否变化
_MIN_LATENCY = 0.5            # 云串流端到端最小延迟（输入上行 + 视频下行，实测约 0.4s）


def _frame_hash():
    """抓一张低质量截图，返回一个粗略指纹（bytes）。失败返回 None。"""
    if _DRIVER is None:
        return None
    try:
        r = _DRIVER.execute_cdp_cmd("Page.captureScreenshot", {
            "format": "jpeg", "quality": _FRAME_JPEG_Q, "captureBeyondViewport": False,
        })
        return base64.b64decode(r["data"])
    except Exception:
        return None


def _wait_new_frame(before, max_wait=_FRAME_WAIT_MAX):
    """等到画面相对 before 发生变化（说明串流推来新帧）就返回。

    [Linux 云游戏适配] 云串流下「发输入 → 画面变化」有约 0.4s 端到端延迟，而
    <video> 持续推流让 cur != before 几乎永远成立。原来只睡 0.12s 就比对，在动态
    场景下抓到的是输入前的旧帧 —— 这是「视角校准读旧箭头 / 移动窗读旧疾跑图标 /
    拖动后截到拖动前画面」的共同根源。

    当前实现的真实性质是「固定补偿 + 变化检测兜底」：
    - 动态场景：先睡满 _MIN_LATENCY，其后 cur != before 几乎必真，等价于每次固定
      等 0.5s（用时间换正确性，整轮跑图会变慢，属已知预期）；
    - 静态场景（菜单/地图页）：JPEG 字节可能真不变，仍会轮询到 max_wait 上限才返回，
      每个动作最坏 +1.6s。
    要做得更准需把「全帧字节比对」换成「操作相关小 ROI + 差异阈值」，属结构性优化，
    归入 B7（截图源换 CDP 原始帧 + 阈值回调）一并处理。
    """
    if not _SYNC_ENABLED or before is None:
        return
    deadline = time.monotonic() + max_wait
    # 先等够最小串流往返延迟，确保输入已上传、新帧已推回
    time.sleep(_MIN_LATENCY)
    while time.monotonic() < deadline:
        cur = _frame_hash()
        if cur is not None and cur != before:
            return
        time.sleep(_FRAME_POLL)


def _find_chromedriver():
    """自动定位集成浏览器 chromedriver，兼容不同部署根目录。"""
    env = os.environ.get("MARCH7TH_DRIVER_PATH")
    if env and os.path.isfile(env):
        return env
    here = os.path.dirname(os.path.abspath(__file__))
    roots = []
    cur = here
    for _ in range(7):
        cur = os.path.dirname(cur)
        roots.append(cur)
    roots.append("/root/March7thAssistant")
    seen = set()
    for r in roots:
        base = os.path.join(r, "3rdparty", "WebBrowser", "chromedriver")
        if base in seen:
            continue
        seen.add(base)
        if os.path.isdir(base):
            for dirpath, _, files in os.walk(base):
                if "chromedriver" in files:
                    return os.path.join(dirpath, "chromedriver")
    return "chromedriver"  # 交给 selenium PATH 兜底


def enable(debug_port=9222):
    """连接云游戏浏览器，启用 CDP 鼠标桥接。返回是否成功。"""
    global _DRIVER, _ENABLED
    if _ENABLED and _DRIVER is not None:
        return True
    try:
        from selenium import webdriver
        from selenium.webdriver.chrome.options import Options
        from selenium.webdriver.chrome.service import Service
        driver_path = _find_chromedriver()
        opt = Options()
        opt.add_experimental_option("debuggerAddress", f"127.0.0.1:{debug_port}")
        svc = Service(driver_path)
        _DRIVER = webdriver.Chrome(service=svc, options=opt)
        title = _DRIVER.title
        _ENABLED = True
        print(f"[cdp_bridge] 已连接浏览器: {title}")
        _install_pl_strip()
        print(f"[cdp_bridge] pointer lock: {_pl_status()}")
        return True
    except Exception as e:
        print(f"[cdp_bridge] 连接失败: {e}")
        _DRIVER = None
        _ENABLED = False
        return False


def _cdp(cmd, params):
    if not _ENABLED or _DRIVER is None:
        return None
    try:
        return _DRIVER.execute_cdp_cmd(cmd, params)
    except Exception as e:
        print(f"[cdp_bridge] {cmd} 失败: {e}")
        return None


def move_to(x, y):
    _LAST[0], _LAST[1] = int(x), int(y)
    # [Linux 云游戏适配] 视角转动期间 pointer lock 挂在 event-layer 上。此时 CDP 的
    # 绝对坐标 mouseMoved 会被游戏当成"转视角"而非"移动光标"，导致紧接着的按下落在
    # 被转过的错误位置。和助手 cdp_input.focus() 一致：lock 期间改用网页内 dispatchEvent
    # (movementX/Y=0) 只同步光标状态，不发绝对坐标。非 lock 状态仍走 CDP。
    import json as _json
    moved_in_page = False
    try:
        if _DRIVER is not None:
            expr = (
                "((x,y)=>{"
                "const l=document.querySelector('.game-player__event-layer');"
                "const p=document.querySelector('.game-player');"
                "const t=document.pointerLockElement;"
                "if(t&&p&&p.contains(t)&&typeof t.dispatchEvent==='function'){"
                "if(l)l.dispatchEvent(new MouseEvent('mouseenter',{view:window}));"
                "t.dispatchEvent(new MouseEvent('mousemove',{bubbles:true,cancelable:true,view:window,"
                "clientX:x,clientY:y,movementX:0,movementY:0}));return true;}"
                "const s=window[Symbol.for('March7thAssistant.relativeMouse')];"
                "if(!s||!s.element||!s.element.isConnected)return false;"
                "const l2=document.querySelector('.game-player__event-layer');"
                "if(l2)l2.dispatchEvent(new MouseEvent('mouseenter',{view:window}));"
                "s.element.dispatchEvent(new MouseEvent('mousemove',"
                "{bubbles:true,cancelable:true,view:window,clientX:x,clientY:y,movementX:0,movementY:0}));"
                "return true;})(..."
                + _json.dumps([_LAST[0], _LAST[1]]) + ")"
            )
            r = _DRIVER.execute_cdp_cmd("Runtime.evaluate", {"expression": expr, "returnByValue": True})
            moved_in_page = r.get("result", {}).get("value") is True
    except Exception:
        moved_in_page = False
    if not moved_in_page:
        _cdp("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": _LAST[0], "y": _LAST[1], "pointerType": "mouse"})


def mouse_down(x=None, y=None):
    if x is not None:
        _LAST[0], _LAST[1] = int(x), int(y)
    _cdp("Input.dispatchMouseEvent", {"type": "mousePressed", "button": "left", "buttons": 1,
          "x": _LAST[0], "y": _LAST[1], "clickCount": 1, "pointerType": "mouse"})


def mouse_up():
    _cdp("Input.dispatchMouseEvent", {"type": "mouseReleased", "button": "left", "buttons": 1,
          "x": _LAST[0], "y": _LAST[1], "clickCount": 1, "pointerType": "mouse"})


def click(x=None, y=None):
    if x is not None and y is not None:
        move_to(x, y)
    before = _frame_hash() if _SYNC_ENABLED else None
    mouse_down()
    time.sleep(0.05)
    mouse_up()
    _wait_new_frame(before)


def mouse_move_rel(dx, dy=0):
    """视角转动：走网页内 dispatchEvent(movementX/Y)。"""
    if not _ENABLED or _DRIVER is None:
        return False
    try:
        ensure_pointer_lock()
        before = _frame_hash() if _SYNC_ENABLED else None
        expires = int(time.time() * 1000) + 3000
        import json
        args = json.dumps([float(dx), float(dy), expires])
        res = _DRIVER.execute_cdp_cmd("Runtime.evaluate", {
            "expression": f"({_REL_MOUSE})(...{args})",
            "awaitPromise": True,
            "returnByValue": True,
        })
        ok = res.get("result", {}).get("value") is True
        if ok:
            _wait_new_frame(before)
        return ok
    except Exception as e:
        print(f"[cdp_bridge] rel move 失败: {e}")
        return False


def scroll(clicks):
    delta = -100 if clicks > 0 else 100
    for _ in range(abs(int(clicks))):
        _cdp("Input.dispatchMouseEvent", {"type": "mouseWheel", "x": _LAST[0], "y": _LAST[1],
              "deltaX": 0, "deltaY": delta, "pointerType": "mouse"})


def drag(x, y, end_x, end_y, press_time=0):
    """CDP 拖拽：按下 → 平滑移动 → 抬起。坐标为绝对 CSS 像素。

    地图拖动（map._move_default 等）原走 pyautogui（X11 XTEST），进不了云游戏，
    导致找传送点时拖动全是空操作。这里改成 CDP mousePressed→mouseMoved→mouseReleased。
    拖完后做一次帧同步，避免调用方立刻截图比对时拿到拖动前的旧帧（否则会误判
    「没拖动成功」而多拖，或反方向拖）。
    """
    x, y, end_x, end_y = int(x), int(y), int(end_x), int(end_y)
    _LAST[0], _LAST[1] = end_x, end_y
    before = _frame_hash() if _SYNC_ENABLED else None
    _cdp("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y, "pointerType": "mouse"})
    _cdp("Input.dispatchMouseEvent", {"type": "mousePressed", "button": "left", "buttons": 1,
          "x": x, "y": y, "clickCount": 1, "pointerType": "mouse"})
    steps = 6
    for i in range(1, steps + 1):
        xi = int(x + (end_x - x) * i / steps)
        yi = int(y + (end_y - y) * i / steps)
        _cdp("Input.dispatchMouseEvent", {"type": "mouseMoved", "button": "left", "buttons": 1,
              "x": xi, "y": yi, "pointerType": "mouse"})
        time.sleep(0.03)
    if press_time:
        time.sleep(press_time)
    _cdp("Input.dispatchMouseEvent", {"type": "mouseReleased", "button": "left", "buttons": 1,
          "x": end_x, "y": end_y, "clickCount": 1, "pointerType": "mouse"})
    _wait_new_frame(before)


def is_enabled():
    return _ENABLED
