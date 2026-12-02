"""可滚动的标签页容器 + 全局鼠标滚轮分发 + 窗口尺寸计算（不依赖 main.py）。

设计要点
--------
* ``ScrollFrame``：Canvas + 纵/横滚动条。内容放在 ``.inner`` 里。
  - 窗口比内容大时，``inner`` 被拉伸到整个可视区（所以原来 ``expand=True`` 的日志 / 列表仍会跟着变大）；
  - 窗口比内容小时，``inner`` 保持内容所需大小，出现滚动条，所有按钮都能滚动到。
  - 滚动条只在需要时显示；是否需要只取决于容器大小和内容所需大小，不会来回闪烁。
* 带 ``wraplength`` 的说明文字会随可视宽度自动折行（不会把内容撑得很宽）。
* ``install_wheel_dispatch(root)``：根窗口上只绑定一次滚轮；鼠标下面是 Text / Listbox /
  Treeview / 自带滚动的 Canvas 时交给它们自己，否则滚动所在标签页。
* ``work_area`` / ``virtual_screen``：Windows 下取工作区（扣除任务栏）和多显示器虚拟屏幕。
"""

from __future__ import annotations

import sys
import tkinter as tk
from tkinter import ttk
from typing import Optional, Tuple

_SELF_SCROLL_CLASSES = {"Text", "Listbox", "Treeview", "TCombobox", "Scrollbar", "TScrollbar", "Spinbox", "TSpinbox"}


# ------------------------------------------------------------------ screen geometry


def _win_rect(kind: str) -> Optional[Tuple[int, int, int, int]]:
    """(left, top, right, bottom)；仅 Windows。kind: 'work' = 主屏工作区，'virtual' = 全部显示器。"""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        if kind == "work":
            rc = wintypes.RECT()
            # SPI_GETWORKAREA = 0x0030
            if not user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rc), 0):
                return None
            return rc.left, rc.top, rc.right, rc.bottom
        x = user32.GetSystemMetrics(76)  # SM_XVIRTUALSCREEN
        y = user32.GetSystemMetrics(77)
        w = user32.GetSystemMetrics(78)
        h = user32.GetSystemMetrics(79)
        if w <= 0 or h <= 0:
            return None
        return x, y, x + w, y + h
    except Exception:
        return None


def work_area(root: tk.Misc) -> Tuple[int, int, int, int]:
    """主屏可用区域 (x, y, w, h)，已扣除任务栏；取不到时用屏幕尺寸并预留 48px 任务栏。"""
    r = _win_rect("work")
    if r is not None and r[2] > r[0] and r[3] > r[1]:
        return r[0], r[1], r[2] - r[0], r[3] - r[1]
    return 0, 0, root.winfo_screenwidth(), max(300, root.winfo_screenheight() - 48)


def virtual_screen(root: tk.Misc) -> Tuple[int, int, int, int]:
    """所有显示器合起来的区域 (x, y, w, h)。"""
    r = _win_rect("virtual")
    if r is not None:
        return r[0], r[1], r[2] - r[0], r[3] - r[1]
    return 0, 0, root.winfo_screenwidth(), root.winfo_screenheight()


def compute_default_size(
    req_w: int, req_h: int, area_w: int, area_h: int,
    min_w: int, min_h: int, floor_w: int = 1100, floor_h: int = 720,
) -> Tuple[int, int]:
    """默认窗口大小：不小于 floor、能装下内容所需大小，但不超过工作区（留 12px 边距），也不小于 min。"""
    w = max(req_w, floor_w)
    h = max(req_h, floor_h)
    w = min(w, max(min_w, area_w - 12))
    h = min(h, max(min_h, area_h - 12))
    return max(min_w, min(w, area_w)), max(min_h, min(h, area_h))


def center_in_area(w: int, h: int, ax: int, ay: int, aw: int, ah: int) -> Tuple[int, int]:
    return ax + max(0, (aw - w) // 2), ay + max(0, (ah - h) // 2)


def fit_geometry_to_area(
    w: int, h: int, x: Optional[int], y: Optional[int],
    area: Tuple[int, int, int, int], virt: Tuple[int, int, int, int],
    min_w: int, min_h: int,
) -> Tuple[int, int, int, int]:
    """把（可能来自旧配置的）窗口大小/位置校正到可见范围。

    * 大小限制在 [min, 主屏工作区]；
    * 位置若让窗口标题栏（左上 120x40 的区域）不在任何显示器内，就在工作区内居中；
    * 窗口下边超出工作区时上移（但不高于工作区顶部）。
    """
    ax, ay, aw, ah = area
    w = max(min(w, aw), min(min_w, aw))
    h = max(min(h, ah), min(min_h, ah))
    if x is None or y is None:
        x, y = center_in_area(w, h, ax, ay, aw, ah)
        return w, h, x, y
    vx, vy, vw, vh = virt
    title_visible = (
        x + w - 120 > vx and x + 120 < vx + vw and y >= vy - 4 and y + 40 < vy + vh
    )
    if not title_visible:
        x, y = center_in_area(w, h, ax, ay, aw, ah)
    elif ax <= x < ax + aw:  # 在主屏上：保证不被任务栏盖住
        if y + h > ay + ah:
            y = max(ay, ay + ah - h)
        if y < ay:
            y = ay
    return w, h, x, y


# ------------------------------------------------------------------ scroll container


class ScrollFrame(ttk.Frame):
    """Canvas + 滚动条；子控件请放进 ``self.inner``。"""

    def __init__(self, master, *, background: Optional[str] = None, style: str = "TFrame") -> None:
        super().__init__(master, style=style)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        self.canvas = tk.Canvas(self, width=10, height=10, highlightthickness=0, borderwidth=0)
        if not background:
            try:
                background = ttk.Style(self).lookup(style, "background") or None
            except tk.TclError:
                background = None
        if not background:
            try:
                background = ttk.Style(self).lookup(style, "background") or None
            except tk.TclError:
                background = None
        if background:
            self.canvas.configure(background=background)
        self.vsb = ttk.Scrollbar(self, orient=tk.VERTICAL, command=self.canvas.yview, style="Tab.Vertical.TScrollbar")
        self.hsb = ttk.Scrollbar(self, orient=tk.HORIZONTAL, command=self.canvas.xview, style="Tab.Horizontal.TScrollbar")
        self.canvas.configure(yscrollcommand=self.vsb.set, xscrollcommand=self.hsb.set)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.vsb.grid(row=0, column=1, sticky="ns")
        self.hsb.grid(row=1, column=0, sticky="ew")
        self.inner = ttk.Frame(self.canvas, style=style)
        self._win = self.canvas.create_window(0, 0, window=self.inner, anchor="nw")
        self._v_on = True
        self._h_on = True
        self._layout_job: Optional[str] = None
        self._wrap_job: Optional[str] = None
        self._wrap_orig: dict = {}
        self._last_wrap_w = -1
        self.bind("<Configure>", self._schedule_layout)
        self.inner.bind("<Configure>", self._schedule_layout)
        self.inner.bind("<Map>", self._schedule_layout)
        self.bind("<Map>", self._schedule_layout)
        self._last_req = (0, 0)
        self.after(250, self._poll_req)

    # -- layout
    def _poll_req(self) -> None:
        """内容所需大小变化时重新布局（inner 被强制成固定大小，Tk 不会因 reqsize 变化发 <Configure>）。"""
        try:
            if not self.winfo_exists():
                return
            if self.winfo_ismapped():
                req = (self.inner.winfo_reqwidth(), self.inner.winfo_reqheight())
                if req != self._last_req:
                    self._schedule_layout()
            self.after(250, self._poll_req)
        except tk.TclError:
            return

    def _schedule_layout(self, _event=None) -> None:
        if self._layout_job is None:
            try:
                self._layout_job = self.after_idle(self._layout)
            except tk.TclError:
                self._layout_job = None

    def _layout(self) -> None:
        self._layout_job = None
        try:
            fw, fh = self.winfo_width(), self.winfo_height()
            if fw <= 1 or fh <= 1:
                return
            sbw = self.vsb.winfo_reqwidth()
            sbh = self.hsb.winfo_reqheight()
            self._autowrap(fw - sbw)
            rw, rh = self.inner.winfo_reqwidth(), self.inner.winfo_reqheight()
            self._last_req = (rw, rh)
            need_h = rw > fw
            need_v = rh > (fh - (sbh if need_h else 0))
            if need_v and not need_h:
                need_h = rw > fw - sbw
            vw = fw - (sbw if need_v else 0)
            vh = fh - (sbh if need_h else 0)
            if need_v != self._v_on:
                (self.vsb.grid if need_v else self.vsb.grid_remove)()
                self._v_on = need_v
            if need_h != self._h_on:
                (self.hsb.grid if need_h else self.hsb.grid_remove)()
                self._h_on = need_h
            cw, ch = max(rw, vw), max(rh, vh)
            self.canvas.itemconfigure(self._win, width=cw, height=ch)
            self.canvas.configure(scrollregion=(0, 0, cw, ch))
            if not need_v:
                self.canvas.yview_moveto(0)
            if not need_h:
                self.canvas.xview_moveto(0)
        except tk.TclError:
            return

    # -- 自动折行
    def _autowrap(self, avail_w: int) -> None:
        """带 wraplength 的 Label 折行宽度 = min(原设定, 可视宽度 - 标签左边距 - 余量)。"""
        if avail_w == self._last_wrap_w:
            return
        self._last_wrap_w = avail_w
        try:
            base = self.inner.winfo_rootx()
        except tk.TclError:
            return
        stack = [self.inner]
        while stack:
            w = stack.pop()
            try:
                kids = w.winfo_children()
            except tk.TclError:
                continue
            stack.extend(kids)
            if getattr(w, "_no_autowrap", False):
                continue
            if w.winfo_class() not in ("TLabel", "Label"):
                continue
            try:
                cur = int(float(str(w.cget("wraplength")) or 0))
            except (tk.TclError, ValueError):
                continue
            key = str(w)
            orig = self._wrap_orig.get(key)
            if orig is None:
                if cur <= 0:
                    continue
                orig = self._wrap_orig[key] = cur
            left = max(0, w.winfo_rootx() - base)
            want = max(200, min(orig, avail_w - left - 28))
            if want != cur:
                try:
                    w.configure(wraplength=want)
                except tk.TclError:
                    pass

    # -- scrolling API
    def can_scroll_y(self) -> bool:
        return self._v_on

    def can_scroll_x(self) -> bool:
        return self._h_on

    def scroll_units(self, units: int, horizontal: bool = False) -> None:
        if horizontal:
            if self._h_on:
                self.canvas.xview_scroll(units, "units")
        elif self._v_on:
            self.canvas.yview_scroll(units, "units")

    def scroll_to_widget(self, widget: tk.Misc) -> None:
        """把某个控件滚动到可视区内（用于测试 / 键盘焦点）。"""
        self.update_idletasks()
        try:
            top = widget.winfo_rooty() - self.inner.winfo_rooty()
            bottom = top + widget.winfo_height()
            left = widget.winfo_rootx() - self.inner.winfo_rootx()
            right = left + widget.winfo_width()
            region = self.canvas.bbox("all")
            if not region:
                return
            total_h, total_w = region[3], region[2]
            vis_h, vis_w = self.canvas.winfo_height(), self.canvas.winfo_width()
            y0 = self.canvas.canvasy(0)
            if bottom > y0 + vis_h:
                self.canvas.yview_moveto(max(0.0, (bottom - vis_h) / total_h))
            elif top < y0:
                self.canvas.yview_moveto(max(0.0, top / total_h))
            x0 = self.canvas.canvasx(0)
            if right > x0 + vis_w:
                self.canvas.xview_moveto(max(0.0, (right - vis_w) / total_w))
            elif left < x0:
                self.canvas.xview_moveto(max(0.0, left / total_w))
        except tk.TclError:
            pass


# ------------------------------------------------------------------ wheel dispatch


def _find_scroll_frame(w: Optional[tk.Misc]) -> Optional[ScrollFrame]:
    while w is not None:
        if isinstance(w, ScrollFrame):
            return w
        w = getattr(w, "master", None)
    return None


def install_wheel_dispatch(root: tk.Misc) -> None:
    """在根窗口上绑定一次滚轮（只装一次）。"""
    if getattr(root, "_wheel_dispatch_installed", False):
        return
    root._wheel_dispatch_installed = True  # type: ignore[attr-defined]

    def handler(event):
        try:
            w = root.winfo_containing(event.x_root, event.y_root)
        except (tk.TclError, KeyError):
            return None
        delta = getattr(event, "delta", 0)
        if getattr(event, "num", None) == 4:
            delta = 120
        elif getattr(event, "num", None) == 5:
            delta = -120
        if not delta:
            return None
        steps = -int(delta / 120) or (-1 if delta > 0 else 1)
        shift = bool(getattr(event, "state", 0) & 0x0001)
        cur = w
        while cur is not None:
            custom = getattr(cur, "_wheel_handler", None)
            if custom is not None:
                custom(event)
                return "break"
            try:
                cls = cur.winfo_class()
            except tk.TclError:
                return None
            if cls in _SELF_SCROLL_CLASSES:
                return None
            if cls == "Canvas" and not isinstance(getattr(cur, "master", None), ScrollFrame):
                return None  # 自带滚动的 Canvas（缩略图、角色列表等）
            if isinstance(cur, ScrollFrame):
                break
            cur = getattr(cur, "master", None)
        sf = _find_scroll_frame(w)
        if sf is None:
            return None
        sf.scroll_units(steps * 3, horizontal=shift)
        return "break"

    root.bind_all("<MouseWheel>", handler, add="+")
    root.bind_all("<Button-4>", handler, add="+")
    root.bind_all("<Button-5>", handler, add="+")
