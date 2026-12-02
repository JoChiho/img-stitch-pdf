"""ui_scroll：窗口尺寸计算 / 可滚动容器（GUI 部分在没有显示器时跳过）。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import ui_scroll  # noqa: E402

AREA = (0, 0, 1920, 1040)
VIRT = (0, 0, 1920, 1080)


def test_default_size_floor_and_cap():
    # 内容小：用 floor
    assert ui_scroll.compute_default_size(900, 600, 1920, 1040, 720, 480, 1180, 880) == (1180, 880)
    # 内容大：装下内容
    assert ui_scroll.compute_default_size(1400, 950, 1920, 1040, 720, 480, 1180, 880) == (1400, 950)
    # 小屏：不超过工作区（留边距）
    assert ui_scroll.compute_default_size(1400, 950, 1366, 728, 720, 480, 1180, 880) == (1354, 716)
    # 极小屏：不低于 min 但不超过工作区
    w, h = ui_scroll.compute_default_size(1400, 950, 700, 450, 720, 480, 1180, 880)
    assert (w, h) == (720, 480)  # min 优先；真正显示前 fit_geometry_to_area 会再限制到工作区


def test_fit_geometry_inside_screen_unchanged():
    assert ui_scroll.fit_geometry_to_area(1000, 700, 100, 50, AREA, VIRT, 720, 480) == (1000, 700, 100, 50)


def test_fit_geometry_offscreen_is_recentered():
    w, h, x, y = ui_scroll.fit_geometry_to_area(1000, 700, 5000, 3000, AREA, VIRT, 720, 480)
    assert (w, h) == (1000, 700) and 0 <= x <= 920 and 0 <= y <= 340
    w, h, x, y = ui_scroll.fit_geometry_to_area(1000, 700, -3000, 10, AREA, VIRT, 720, 480)
    assert x == 460


def test_fit_geometry_moves_up_when_covered_by_taskbar():
    w, h, x, y = ui_scroll.fit_geometry_to_area(1000, 700, 100, 800, AREA, VIRT, 720, 480)
    assert y + h <= 1040


def test_fit_geometry_clamps_size_and_no_position():
    w, h, x, y = ui_scroll.fit_geometry_to_area(5000, 5000, None, None, AREA, VIRT, 720, 480)
    assert (w, h) == (1920, 1040) and (x, y) == (0, 0)
    w, h, x, y = ui_scroll.fit_geometry_to_area(100, 100, None, None, AREA, VIRT, 720, 480)
    assert (w, h) == (720, 480)


def test_fit_geometry_second_monitor_on_left_is_kept():
    virt = (-1920, 0, 3840, 1080)
    assert ui_scroll.fit_geometry_to_area(1000, 700, -1500, 100, AREA, virt, 720, 480) == (1000, 700, -1500, 100)


@pytest.fixture
def root():
    import tkinter as tk

    try:
        r = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    yield r
    r.destroy()


def test_scrollframe_shows_scrollbars_only_when_needed(root):
    from tkinter import ttk

    root.geometry("400x300")
    sf = ui_scroll.ScrollFrame(root)
    sf.pack(fill="both", expand=True)
    btn = ttk.Button(sf.inner, text="bottom")
    ttk.Frame(sf.inner, width=200, height=900).pack()
    btn.pack()
    root.update(); root.update()
    assert sf.can_scroll_y() and not sf.can_scroll_x()
    sf.scroll_to_widget(btn); root.update_idletasks()
    assert btn.winfo_rooty() + btn.winfo_height() <= sf.canvas.winfo_rooty() + sf.canvas.winfo_height() + 2
    root.geometry("400x1200")
    root.update(); root.update()
    assert not sf.can_scroll_y()
    assert sf.inner.winfo_height() >= 1000  # 内容铺满可视区


def test_scrollframe_wraps_labels_to_viewport(root):
    from tkinter import ttk

    root.geometry("500x400")
    sf = ui_scroll.ScrollFrame(root)
    sf.pack(fill="both", expand=True)
    lbl = ttk.Label(sf.inner, text="很长的说明文字 " * 40, wraplength=900)
    lbl.pack(anchor="w")
    root.update(); root.update()
    assert int(lbl.cget("wraplength")) < 500
    assert not sf.can_scroll_x()
    root.geometry("1400x400")
    root.update(); root.update()
    assert int(lbl.cget("wraplength")) == 900

