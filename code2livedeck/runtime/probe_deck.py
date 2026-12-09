#!/usr/bin/env python3
"""probe_deck.py —— deck 交互自检脚本：注入真实鼠标/键盘动作，产出「操作前 | 操作后」并排图。

供 agent 通过真实输入验证交互行为。

用法（在任务工作区，使用安装了 Playwright 与 Chromium 的 Python 环境）：
    python runtime/probe_deck.py <deck.html> <out_dir> --page N --probe '<动作>'

动作串语法（`;` 分隔多步，按序执行；同一次探针里可自由组合）：
    hover:<选择器>              鼠标移到元素中心（真实 mouse.move，CSS :hover 会生效）
    click:<选择器>              鼠标左键点击元素中心
    dblclick:<选择器>           双击
    rightclick:<选择器>         右键点击
    drag:<选择器>:<dx>,<dy>     在元素上按下→移动 (dx,dy) 像素→松开
    dragto:<选择器>:<选择器2>   从元素中心拖到另一个元素中心
    wheel:<选择器>:<dy>         在元素上滚滚轮（dy 正=向下）
    move:<x>,<y>                鼠标移到 deck 画布坐标 (x,y)（1280×720 坐标系）
    key:<键名>                  按键（如 key:ArrowRight、key:Escape、key:Enter）
    type:<选择器>:<文本>        聚焦元素并输入文本
    wait:<毫秒>                 等待（默认每步后已等 SETTLE_MS，需要更久时用它）
上面是常见动作，不是交互形式的全集——deck 该有什么交互由内容决定，这里只提供注入手段。

示例：
    --probe 'hover:#s2 .s2-item[data-key="mercury"]'
    --probe 'click:.planet-card:nth-child(3)'
    --probe 'drag:#globe:120,0'                       # 拖拽旋转 3D 主体
    --probe 'hover:.legend-item[data-key="jupiter"]'   # 3D 场景的 DOM 侧联动入口
    --probe 'click:.tab-2; wait:500; hover:.bar-3'     # 多步组合

输出：
- <out_dir>/probe_p<NN>.png —— 「操作前 | 操作后」并排对比图（**agent 要 vision_analyze 看的就是这张**）
- stdout 末行是该 PNG 路径；之前几行是文字观测（定位是否命中、画面变化量、有无意外翻页、console 错误）
- 失败（页面打不开 / 选择器没命中 / 元素不可点）：stderr 说明 + 退出码非 0

判读口径（写在 stdout 里提醒 agent）：
- 变化量只是**参考**，不是判据：deck 背景通常持续微动，任意两帧本来就有差异；
  真正的判据是**看并排图里"你登记的那个变化"有没有出现**。
- `[warn] 翻页` 表示这次操作把当前页翻走了，画面差异来自换页而不是交互反馈 —— 这种要改交互实现
  （给交互元素 stopPropagation，或让 deck 的全局点击翻页用 e.target.closest 排除交互区）。

与 render_deck.py 的关系：本脚本独立自包含（同样的浏览器启动与环境处理），不改动 render_deck.py。
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import os
import re
import sys
import time
import warnings
from io import BytesIO
from pathlib import Path

# An explicit interpreter override is optional; normal use keeps this Python
# environment. Compare paths without resolving venv executable symlinks.
_python = os.environ.get("CODE2LIVEDECK_RENDER_PYTHON", sys.executable)
if ("CODE2LIVEDECK_RENDER_REEXEC" not in os.environ
        and os.path.abspath(_python) != os.path.abspath(sys.executable)):
    os.environ["CODE2LIVEDECK_RENDER_REEXEC"] = "1"
    os.execv(_python, [_python, __file__] + sys.argv[1:])


warnings.filterwarnings("ignore", category=DeprecationWarning)

DECK_W, DECK_H = 1280, 720
DEVICE_SCALE = 1
SETTLE_MS = 600            # 每步动作后等这么久让反馈画完（CSS transition 常见 .3–.4s）
LOAD_SETTLE_MS = 2600      # 载入后等入场动画落定（与 render_deck.py 的 final 帧时刻一致）
GOTO_TIMEOUT_MS = int(os.environ.get("RENDER_GOTO_TIMEOUT_MS", "90000"))
NETWORKIDLE_TIMEOUT_MS = 8000
ACTION_TIMEOUT_MS = 5000   # 单个动作（如 click）的超时：元素被遮挡时会在此超时并如实报错
MOTION_GRID = 64
MOTION_CELL_EPS = 4


def ensure_browser_libs() -> None:
    """Use installed browser dependencies, with optional Linux library overrides."""
    if not sys.platform.startswith("linux"):
        return
    roots = [Path(sys.prefix)]
    base = Path(sys.base_prefix)
    if base.is_dir() and base not in roots:
        roots.append(base)
    prefix = os.environ.get("CONDA_PREFIX")
    if prefix and Path(prefix) not in roots:
        roots.append(Path(prefix))
    wanted = [str(r / "lib") for r in roots if (r / "lib").is_dir()]
    wanted += [p for p in os.environ.get("CODE2LIVEDECK_BROWSER_LIB", "").split(os.pathsep)
               if p and Path(p).is_dir()]
    parts = [p for p in os.environ.get("LD_LIBRARY_PATH", "").split(os.pathsep) if p]
    if wanted or parts:
        os.environ["LD_LIBRARY_PATH"] = os.pathsep.join(dict.fromkeys(wanted + parts))
    if not Path("/etc/fonts/fonts.conf").exists() and "FONTCONFIG_FILE" not in os.environ:
        for _root in roots:
            _fc = _root / "etc" / "fonts" / "fonts.conf"
            if _fc.exists():
                os.environ["FONTCONFIG_FILE"] = str(_fc)
                break


# 活动页信号：返回 "活动页索引:总页数"（与 render_deck.py 同一份实现，用于检测意外翻页）
_ACTIVE_SIGNAL_JS = r"""
() => {
  const sel = '.slide,[data-slide]';
  let els = [...document.querySelectorAll(sel)];
  els = els.filter(e => {
    const r = e.getBoundingClientRect();
    return r.width >= window.innerWidth * 0.5 && r.height >= window.innerHeight * 0.5;
  });
  const total = els.length;
  if (total === 0) return "-1:0";
  for (let i = 0; i < total; i++) {
    const c = (els[i].className && els[i].className.baseVal !== undefined)
      ? els[i].className.baseVal : (els[i].className || '');
    if (/(^|[\s_-])(active|current|is-active|selected|on|visible|show)([\s_-]|$)/i.test(c))
      return i + ":" + total;
  }
  let best = -1, bo = -1;
  els.forEach((e, i) => {
    const s = getComputedStyle(e);
    if (s.display === 'none' || s.visibility === 'hidden') return;
    const o = parseFloat(s.opacity || '1');
    if (o > bo) { bo = o; best = i; }
  });
  return best + ":" + total;
}
"""


def _motion_blocks(png_bytes: bytes) -> tuple:
    from PIL import Image
    im = Image.open(BytesIO(png_bytes)).convert("L").resize((MOTION_GRID, MOTION_GRID))
    return tuple(im.getdata())


def _moving_cells(a: tuple, b: tuple) -> int:
    if not a or not b or len(a) != len(b):
        return -1
    return sum(1 for x, y in zip(a, b) if abs(x - y) >= MOTION_CELL_EPS)


def _parse_actions(spec: str) -> list[tuple]:
    """把动作串解析成 [(动作名, 参数...), ...]。语法见模块 docstring。"""
    out = []
    for raw in spec.split(";"):
        s = raw.strip()
        if not s:
            continue
        kind, _, rest = s.partition(":")
        kind = kind.strip().lower()
        rest = rest.strip()
        if kind in ("hover", "click", "dblclick", "rightclick"):
            if not rest:
                raise ValueError(f"{kind} 缺少选择器：{s}")
            out.append((kind, rest))
        elif kind == "drag":
            # drag:<选择器>:<dx>,<dy> —— 选择器自身可能含 ':'（如 :nth-child），故从右侧切
            sel, _, delta = rest.rpartition(":")
            m = re.match(r"^\s*(-?\d+)\s*,\s*(-?\d+)\s*$", delta or "")
            if not sel or not m:
                raise ValueError(f"drag 语法应为 drag:<选择器>:<dx>,<dy>：{s}")
            out.append(("drag", sel, int(m.group(1)), int(m.group(2))))
        elif kind == "dragto":
            sel, _, sel2 = rest.rpartition(":")
            if not sel or not sel2:
                raise ValueError(f"dragto 语法应为 dragto:<选择器>:<选择器2>：{s}")
            out.append(("dragto", sel, sel2))
        elif kind == "wheel":
            sel, _, dy = rest.rpartition(":")
            if not sel or not re.match(r"^\s*-?\d+\s*$", dy or ""):
                raise ValueError(f"wheel 语法应为 wheel:<选择器>:<dy>：{s}")
            out.append(("wheel", sel, int(dy)))
        elif kind == "move":
            m = re.match(r"^\s*(-?\d+)\s*,\s*(-?\d+)\s*$", rest)
            if not m:
                raise ValueError(f"move 语法应为 move:<x>,<y>：{s}")
            out.append(("move", int(m.group(1)), int(m.group(2))))
        elif kind == "key":
            if not rest:
                raise ValueError(f"key 缺少键名：{s}")
            out.append(("key", rest))
        elif kind == "type":
            sel, _, text = rest.partition(":")
            if not sel:
                raise ValueError(f"type 语法应为 type:<选择器>:<文本>：{s}")
            out.append(("type", sel.strip(), text))
        elif kind == "wait":
            if not re.match(r"^\s*\d+\s*$", rest):
                raise ValueError(f"wait 语法应为 wait:<毫秒>：{s}")
            out.append(("wait", int(rest)))
        else:
            raise ValueError(f"未知动作 `{kind}`（见脚本 docstring 的动作语法）：{s}")
    if not out:
        raise ValueError("--probe 动作串为空")
    return out


class DeckProber:
    def __init__(self, html_path: Path, out_dir: Path) -> None:
        self.html_path = html_path
        self.out_dir = out_dir
        self.console_errors: list[str] = []
        self.notes: list[str] = []
        self._pw = None
        self._browser = None
        self._page = None

    def start(self) -> None:
        ensure_browser_libs()
        from playwright.sync_api import sync_playwright
        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch(
            headless=True,
            executable_path=os.environ.get("CODE2LIVEDECK_BROWSER_EXECUTABLE") or None,
            args=["--no-sandbox", "--disable-dev-shm-usage",
                  "--use-gl=angle", "--use-angle=swiftshader",
                  "--enable-unsafe-swiftshader", "--disable-gpu-compositing"],
        )
        ctx = self._browser.new_context(
            viewport={"width": DECK_W, "height": DECK_H},
            device_scale_factor=DEVICE_SCALE, ignore_https_errors=True, bypass_csp=True)
        self._page = ctx.new_page()
        self._page.set_default_timeout(GOTO_TIMEOUT_MS)
        self._page.on("console", lambda m: self._on_console(m))
        self._page.on("pageerror", lambda e: self._rec(f"PESTACK: {str(e)[:300]}"))

    def close(self) -> None:
        for closer in (lambda: self._browser.close(), lambda: self._pw.stop()):
            try:
                closer()
            except Exception:
                pass

    def _on_console(self, msg) -> None:
        try:
            if msg.type == "error":
                self._rec(f"console: {msg.text[:200]}")
        except Exception:
            pass

    def _rec(self, t: str) -> None:
        if t not in self.console_errors and len(self.console_errors) < 10:
            self.console_errors.append(t)

    def load(self, page_no: int) -> None:
        url = self.html_path.resolve().as_uri() + f"?slide={page_no}"
        self._page.goto(url, wait_until="domcontentloaded", timeout=GOTO_TIMEOUT_MS)
        try:
            self._page.wait_for_load_state("networkidle", timeout=NETWORKIDLE_TIMEOUT_MS)
        except Exception:
            pass
        try:
            self._page.evaluate("() => window.dispatchEvent(new Event('resize'))")
        except Exception:
            pass
        self._page.wait_for_timeout(LOAD_SETTLE_MS)   # 等入场动画落定，避免把入场当成交互反馈
        idx, total = self._signal()
        if idx >= 0 and idx != page_no - 1:
            self.notes.append(
                f"[warn] ?slide={page_no} 直跳没落到目标页（活动页索引={idx}，期望 {page_no - 1}）；"
                f"deck 应按 deck 契约支持 URL 参数 slide")

    def _signal(self) -> tuple[int, int]:
        try:
            s = self._page.evaluate(_ACTIVE_SIGNAL_JS)
            i, t = s.split(":")
            return int(i), int(t)
        except Exception:
            return -1, 0

    def _shot(self) -> bytes:
        return self._page.screenshot(clip={"x": 0, "y": 0, "width": DECK_W, "height": DECK_H})

    def _locate(self, sel: str):
        """定位元素并返回 (locator, 中心点 box)。命中 0 个或不可见 → 抛错（不静默通过）。"""
        loc = self._page.locator(sel).first
        try:
            n = self._page.locator(sel).count()
        except Exception as e:
            raise RuntimeError(f"选择器语法有问题 `{sel}`：{type(e).__name__}") from e
        if n == 0:
            raise RuntimeError(f"选择器没命中任何元素：`{sel}`（交互目标必须有稳定选择器）")
        try:
            box = loc.bounding_box(timeout=ACTION_TIMEOUT_MS)
        except Exception as e:
            raise RuntimeError(f"元素定位失败 `{sel}`：{type(e).__name__}") from e
        if not box or box["width"] <= 0 or box["height"] <= 0:
            raise RuntimeError(f"元素不可见或尺寸为 0：`{sel}`（可能在未激活的页里，或被 display:none）")
        return loc, box

    def _native(self, fn, sel: str, what: str) -> None:
        """调 playwright 原生动作；超时=元素被别的东西盖住，翻译成模型看得懂的诊断。

        playwright 会反复重试直到目标可命中，超时说明**真实用户也碰不到**它
        （典型：SVG 里线被站点圆点压住、卡片被装饰浮层盖住）——这是交互本身的 bug，
        不是探针的问题，所以要明确说出来而不是丢一句 TimeoutError。
        """
        try:
            fn(timeout=ACTION_TIMEOUT_MS)
        except Exception as e:
            if "Timeout" in type(e).__name__ or "Timeout" in str(e):
                raise RuntimeError(
                    f"`{sel}` 无法{what}：{ACTION_TIMEOUT_MS}ms 内鼠标始终碰不到它，"
                    f"说明它被别的元素盖住了（**真实用户同样碰不到**，属交互本身的硬伤）。"
                    f"修法：把压在上面的装饰/浮层设 `pointer-events:none`，"
                    f"或调整 z-index / 绘制顺序让交互目标在最上层；"
                    f"SVG 里可把交互层（透明宽笔画的 hit 层）挪到装饰元素之后绘制。") from e
            raise

    def _center_hits(self, sel: str, cx: float, cy: float) -> bool:
        """bbox 中心点上，用户的鼠标真的会碰到这个目标（或它的子孙）吗？

        用 elementFromPoint 看该点最顶层元素是谁。两种情况会返回 False：
          ① 曲线/环形等非凸形状，中心落在形状内部的空白（elementFromPoint 命中别的东西或 null）；
          ② 目标被另一个元素盖住（真实用户也点不到 —— 这条会记进 notes 提示模型）。
        """
        try:
            info = self._page.evaluate(
                """([sel, x, y]) => {
                  const want = document.querySelector(sel);
                  const at = document.elementFromPoint(x, y);
                  if (!want) return {hit: false, top: null};
                  let n = at, depth = 0;
                  while (n && depth < 12) {           // 命中子孙也算命中目标
                    if (n === want) return {hit: true, top: null};
                    n = n.parentElement; depth++;
                  }
                  const name = at ? (at.tagName.toLowerCase()
                      + (at.getAttribute && at.getAttribute('class')
                         ? '.' + String(at.getAttribute('class')).split(/\\s+/)[0] : '')) : 'null';
                  return {hit: false, top: name};
                }""",
                [sel, cx, cy])
        except Exception:
            return True          # 探不出来就按老路走（bbox 中心），不因诊断失败而改变行为
        if not info.get("hit") and info.get("top"):
            self.notes.append(
                f"[info] `{sel}` 的 bbox 中心处最顶层是 `{info['top']}` —— 可能是曲线/环形的"
                f"中心空白，也可能被它盖住（后者连真实用户也点不到，属交互本身的 bug）。"
                f"本次已改用元素的可命中点注入。")
        return bool(info.get("hit"))

    def do_action(self, act: tuple) -> str:
        """执行一个动作，返回一行人类可读描述。真实鼠标注入（不是 dispatchEvent）。"""
        kind = act[0]
        m = self._page.mouse
        if kind == "wait":
            self._page.wait_for_timeout(act[1]); return f"等待 {act[1]}ms"
        if kind == "move":
            m.move(act[1], act[2]); return f"鼠标移到 ({act[1]},{act[2]})"
        if kind == "key":
            self._page.keyboard.press(act[1]); return f"按键 {act[1]}"
        if kind == "type":
            _loc, box = self._locate(act[1])
            m.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
            self._page.keyboard.type(act[2]); return f"在 `{act[1]}` 输入 {act[2]!r}"

        # 以下动作都要先定位
        sel = act[1]
        loc, box = self._locate(sel)
        cx, cy = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
        # bbox 中心对矩形元素没问题，但**曲线 / 环形 / L 形**（SVG path、ellipse、非凸形状）的
        # bbox 中心常落在形状"内部的空白"处：配 pointer-events:stroke 时鼠标压根碰不到笔画，
        # 会把"其实能用的交互"误报成无反馈。故先探一下中心点是否真落在目标（或其子孙）上，
        # 没落上就改用 playwright 原生 hover/click（它自己会算元素的可命中点）。
        hit_center = self._center_hits(sel, cx, cy)
        aim = f"@({cx:.0f},{cy:.0f})" if hit_center else "@元素可命中点（bbox 中心落在形状空白处）"
        if kind == "hover":
            if hit_center:
                m.move(cx, cy)
            else:
                self._native(loc.hover, sel, "悬停")
            return f"鼠标悬停 `{sel}` {aim}"
        if kind == "click":
            if hit_center:
                m.move(cx, cy); m.click(cx, cy)
            else:
                self._native(loc.hover, sel, "悬停"); self._native(loc.click, sel, "点击")
            return f"点击 `{sel}` {aim}"
        if kind == "dblclick":
            if hit_center:
                m.move(cx, cy); m.dblclick(cx, cy)
            else:
                loc.dblclick(timeout=ACTION_TIMEOUT_MS)
            return f"双击 `{sel}` {aim}"
        if kind == "rightclick":
            if hit_center:
                m.move(cx, cy); m.click(cx, cy, button="right")
            else:
                loc.click(button="right", timeout=ACTION_TIMEOUT_MS)
            return f"右键点击 `{sel}` {aim}"
        if kind == "wheel":
            if hit_center:
                m.move(cx, cy)
            else:
                loc.hover(timeout=ACTION_TIMEOUT_MS)
            m.wheel(0, act[2]); return f"在 `{sel}` 滚轮 dy={act[2]}"
        if kind == "drag":
            dx, dy = act[2], act[3]
            m.move(cx, cy); m.down()
            for i in range(1, 11):            # 分步移动，让 mousemove 处理器有机会跟上
                m.move(cx + dx * i / 10, cy + dy * i / 10)
                self._page.wait_for_timeout(16)
            m.up(); return f"在 `{sel}` 拖拽 ({dx},{dy})"
        if kind == "dragto":
            _l2, b2 = self._locate(act[2])
            tx, ty = b2["x"] + b2["width"] / 2, b2["y"] + b2["height"] / 2
            m.move(cx, cy); m.down()
            for i in range(1, 11):
                m.move(cx + (tx - cx) * i / 10, cy + (ty - cy) * i / 10)
                self._page.wait_for_timeout(16)
            m.up(); return f"从 `{sel}` 拖到 `{act[2]}`"
        raise RuntimeError(f"未实现的动作：{kind}")

    def probe(self, page_no: int, actions: list[tuple]) -> Path:
        self.load(page_no)
        idx_before, _ = self._signal()
        before = self._shot()

        steps = []
        for act in actions:
            steps.append(self.do_action(act))
            self._page.wait_for_timeout(SETTLE_MS)

        after = self._shot()
        idx_after, _ = self._signal()

        # 参考量：全图变化 + 目标附近变化。
        # ★两个数都只是参考，各有各的盲区，都不能当判据：
        #   · 全图变化：背景持续微动会让它天然非零，且"操作把页翻走了"会让它极大（假通过）；
        #   · 目标附近变化：**联动型交互的反馈根本不在目标附近**（hover 图例 → 远处线路图与
        #     侧栏面板整片改变），此时这个数很小却完全正常。实测过一例仅 12 格而反馈非常显著。
        # 所以判据只能是看并排图。
        cells_all = _moving_cells(_motion_blocks(before), _motion_blocks(after))
        bbox_note = ""
        first_sel = next((a[1] for a in actions
                          if a[0] in ("hover", "click", "dblclick", "rightclick", "wheel",
                                      "drag", "dragto", "type")), None)
        if first_sel:
            try:
                _l, box = self._locate(first_sel)
                cells_in = self._cells_in_box(before, after, box)
                bbox_note = f"，目标附近变化 {cells_in} 格"
                if cells_in < 5 and cells_all >= 5:
                    self.notes.append(
                        "[info] 目标附近几乎没变、但画面别处变了 —— 若本条交互是**联动型**"
                        "（悬停图例/列表项 → 远处的图表、地图、侧栏面板发生变化），这完全正常，"
                        "看图确认那处联动出现即可；若不该有联动，则要查是不是改错了地方。")
            except Exception:
                pass

        if idx_before >= 0 and idx_after >= 0 and idx_before != idx_after:
            self.notes.append(
                f"[warn] 翻页：操作把当前页从第 {idx_before + 1} 页翻到了第 {idx_after + 1} 页 —— "
                f"画面差异来自换页、不是交互反馈。修法：给交互元素 stopPropagation，"
                f"或让全局点击翻页用 e.target.closest 排除交互区")

        out = self.out_dir / f"probe_p{page_no:02d}.png"
        self._compose(before, after, out, steps)
        self.steps = steps
        self.cells_all = cells_all
        self.bbox_note = bbox_note
        return out

    def _cells_in_box(self, before: bytes, after: bytes, box: dict) -> int:
        """只统计目标元素外扩一圈范围内的变化格数（tooltip 常渲染在元素外，故外扩）。"""
        from PIL import Image
        pad = 40
        x0 = max(0, box["x"] - pad); y0 = max(0, box["y"] - pad)
        x1 = min(DECK_W, box["x"] + box["width"] + pad)
        y1 = min(DECK_H, box["y"] + box["height"] + pad)
        gx0 = int(x0 / DECK_W * MOTION_GRID); gx1 = max(gx0 + 1, int(x1 / DECK_W * MOTION_GRID))
        gy0 = int(y0 / DECK_H * MOTION_GRID); gy1 = max(gy0 + 1, int(y1 / DECK_H * MOTION_GRID))
        a = _motion_blocks(before); b = _motion_blocks(after)
        n = 0
        for gy in range(gy0, min(gy1, MOTION_GRID)):
            for gx in range(gx0, min(gx1, MOTION_GRID)):
                i = gy * MOTION_GRID + gx
                if abs(a[i] - b[i]) >= MOTION_CELL_EPS:
                    n += 1
        return n

    def _compose(self, before: bytes, after: bytes, out: Path, steps: list[str]) -> None:
        """拼「操作前 | 操作后」并排图，带标注。这张图是 agent 的正式判据。"""
        from PIL import Image, ImageDraw
        bi = Image.open(BytesIO(before)).convert("RGB")
        ai = Image.open(BytesIO(after)).convert("RGB")
        gap, bar = 16, 34
        W = bi.width + gap + ai.width
        H = bar + max(bi.height, ai.height)
        sheet = Image.new("RGB", (W, H), (18, 18, 18))
        sheet.paste(bi, (0, bar))
        sheet.paste(ai, (bi.width + gap, bar))
        d = ImageDraw.Draw(sheet)
        d.text((8, 9), "BEFORE  操作前", fill=(255, 255, 255))
        d.text((bi.width + gap + 8, 9), "AFTER  操作后（" + "；".join(steps)[:110] + "）",
               fill=(120, 255, 180))
        sheet.save(out)


@contextlib.contextmanager
def _render_slot_lock():
    """Bound simultaneous local headless-Chromium launches across parallel tasks."""
    slots = int(os.environ.get("CODE2LIVEDECK_RENDER_SLOTS", "6"))
    if slots <= 0:
        yield
        return
    lock_dir = Path("/tmp/code2livedeck-render-slots")
    lock_dir.mkdir(parents=True, exist_ok=True)
    fh = None
    try:
        while fh is None:
            for i in range(slots):
                cand = open(lock_dir / f"slot_{i}.lock", "a+")
                try:
                    fcntl.flock(cand.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    fh = cand
                    break
                except BlockingIOError:
                    cand.close()
            if fh is None:
                time.sleep(0.25)
        yield
    finally:
        if fh is not None:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            finally:
                fh.close()


def main() -> int:
    ap = argparse.ArgumentParser(
        description="HTML deck 交互自检：注入真实鼠标/键盘动作，产出操作前后并排对比图",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="动作语法见脚本顶部 docstring（hover/click/drag/dragto/wheel/key/type/move/wait，`;` 分隔多步）")
    ap.add_argument("deck", help="deck.html 路径")
    ap.add_argument("out_dir", help="输出目录（并排对比图写在这里）")
    ap.add_argument("--page", type=int, required=True, help="在第几页做这次探针（1-based）")
    ap.add_argument("--probe", required=True, help="动作串，如 'hover:#s2 .card' 或 'drag:#globe:120,0'")
    args = ap.parse_args()

    html_path = Path(args.deck)
    if not html_path.exists():
        print(f"deck 不存在: {html_path}", file=sys.stderr)
        return 2
    if args.page < 1:
        print(f"--page 必须 >= 1，收到 {args.page}", file=sys.stderr)
        return 2
    try:
        actions = _parse_actions(args.probe)
    except ValueError as e:
        print(f"--probe 解析失败：{e}", file=sys.stderr)
        return 2

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    p = DeckProber(html_path, out_dir)
    with _render_slot_lock():
        try:
            p.start()
            out = p.probe(args.page, actions)
        except Exception as e:  # noqa: BLE001
            print(f"探针失败: {type(e).__name__}: {str(e)[:400]}", file=sys.stderr)
            return 1
        finally:
            p.close()

    for err in p.console_errors:
        print(f"[console] {err}")
    for n in p.notes:
        print(n)
    print(f"[probe] 第 {args.page} 页 · 动作：{'；'.join(p.steps)}")
    print(f"[probe] 全图变化 {p.cells_all}/4096 格{p.bbox_note}")
    print("[probe] ★这两个数都只是参考，都不能当判据：背景持续微动让全图数天然非零、翻页会让它极大；"
          "而联动型交互的反馈不在目标附近、目标附近数会很小。"
          "判据是看下面这张并排图里「你登记的那个变化」有没有出现。")
    print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
