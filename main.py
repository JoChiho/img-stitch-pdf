#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""多图 / PDF 导出为多页 PDF — 桌面 Tkinter GUI。

默认：列表项按顺序组成多页 PDF（图片一图一页；PDF 贡献其全部页），
不拼接成巨图，避免 OOM。JPEG 尽量经 img2pdf 原样嵌入；PDF 页经 pypdf
合并，不重新栅格化。

可选：本地 EN→ZH 图片翻译（EasyOCR + Ollama / Argos），将中文绘制到
原图目录下新建子文件夹 ``translated_zh/``（不与原图同级混放，便于清理），再走同一套多页 PDF 导出。

界面为标签页：图片转 PDF · OCR 翻译 · 视频下载（yt-dlp，`video_dl.py`，含 TS 转 MP4）· 图集下载（gallery-dl，`gallery_fetch.py`）· 视频压缩（`video_compress.py`）· 视频翻译（`video_translate.py`）· 小说朗读。
"""

from __future__ import annotations

import io
import json
import os
import re
import subprocess
import sys
import queue
import tempfile
import threading
import time
import traceback
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Set, Tuple, Union

try:
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk
    import ui_scroll
except ImportError:  # 无 GUI 环境仍可导入核心导出逻辑（如 pytest）
    tk = None  # type: ignore
    filedialog = messagebox = ttk = None  # type: ignore

try:
    from PIL import Image
except ImportError:
    print("请先安装依赖: pip install -r requirements.txt", file=sys.stderr)
    raise

try:
    from PIL import ImageTk, ImageDraw, ImageFont
except ImportError:  # headless / minimal Pillow
    ImageTk = None  # type: ignore
    ImageDraw = None  # type: ignore
    ImageFont = None  # type: ignore

try:
    import img2pdf
except ImportError:
    img2pdf = None  # type: ignore

try:
    from pypdf import PdfReader, PdfWriter
except ImportError:
    PdfReader = None  # type: ignore
    PdfWriter = None  # type: ignore


translate_local = None  # type: ignore  # lazy — avoid heavy imports on UI startup


def _ensure_translate_local():
    """Import translate_local on first use (worker thread preferred)."""
    global translate_local
    if translate_local is None:
        import translate_local as _tl

        translate_local = _tl
    return translate_local


IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp")  # skip .gif by default
PDF_EXT = ".pdf"
MEDIA_EXTS = IMAGE_EXTS + (PDF_EXT,)
PROJECT_DIR = Path(__file__).resolve().parent

ProgressCallback = Callable[[int, int], None]
Img2pdfInput = Union[str, bytes]


def natural_key(name: str):
    """按文件名自然排序（img2 在 img10 前面）。"""
    parts = re.split(r"(\d+)", name.lower())
    key = []
    for part in parts:
        if part.isdigit():
            key.append(int(part))
        else:
            key.append(part)
    return key


def is_pdf(path: Path) -> bool:
    return Path(path).suffix.lower() == PDF_EXT


def is_image(path: Path) -> bool:
    return Path(path).suffix.lower() in IMAGE_EXTS


def list_images_in_folder(
    folder: Path,
    *,
    skip_gif: bool = True,
    include_pdf: bool = True,
    recurse: bool = True,
) -> List[Path]:
    """收集文件夹内常见扩展名图片与 PDF，按相对路径自然排序。

    recurse=True（默认）时递归子目录；False 时仅扫描顶层文件。
    默认跳过 .gif；保留 jpg/jpeg/png/webp/bmp/tif/tiff，以及 .pdf。
    """
    folder = Path(folder)
    allowed = set(IMAGE_EXTS)
    if include_pdf:
        allowed.add(PDF_EXT)
    if not skip_gif:
        allowed = set(allowed) | {".gif"}
    found: List[Path] = []
    skip_dir_names = {"translated_zh"}
    try:
        import translate_local as _tl

        skip_dir_names.add(getattr(_tl, "TRANSLATED_SUBDIR", "translated_zh"))
    except ImportError:
        pass
    iterator = folder.rglob("*") if recurse else folder.iterdir()
    for p in iterator:
        if not p.is_file():
            continue
        # Skip outputs living under translated_zh/ (and any *_zh names)
        if any(part in skip_dir_names for part in p.parts):
            continue
        if p.stem.endswith("_zh"):
            continue
        suf = p.suffix.lower()
        if suf not in allowed:
            continue
        found.append(p)
    found.sort(key=lambda p: natural_key(p.relative_to(folder).as_posix()))
    return found



def decode_drop_path(raw) -> str:
    """Normalize a Windows drop path (bytes or str) to a filesystem str."""
    if isinstance(raw, bytes):
        for enc in ("utf-8", "mbcs", "gbk", "cp936"):
            try:
                return raw.decode(enc)
            except UnicodeDecodeError:
                continue
        return raw.decode("utf-8", errors="replace")
    return str(raw)


def resolve_dropped_paths(
    dropped,
    *,
    recurse: bool = True,
) -> List[Path]:
    """Turn Windows drop items into image/PDF paths for the file list.

    - Files: keep only MEDIA_EXTS (images + PDF; gif skipped like folder scan).
    - Directories: scan with ``list_images_in_folder(..., recurse=recurse)``
      so the GUI ``include_subfolders`` checkbox is honored.
    - Order: preserve drop order; within each folder, natural relative sort.
    - Deduplicate while preserving first occurrence.
    """
    out: List[Path] = []
    seen: Set[Path] = set()

    def _add(p: Path) -> None:
        try:
            key = p.resolve()
        except OSError:
            key = p
        if key in seen:
            return
        seen.add(key)
        out.append(p)

    for raw in dropped or ():
        try:
            path = Path(decode_drop_path(raw))
        except (TypeError, ValueError, OSError):
            continue
        try:
            if path.is_dir():
                for item in list_images_in_folder(path, recurse=recurse):
                    _add(item)
            elif path.is_file():
                suf = path.suffix.lower()
                if suf in MEDIA_EXTS:
                    _add(path)
        except OSError:
            continue
    return out



def drop_error_log_path() -> Path:
    """Log file for drag-drop failures (pythonw has no console)."""
    base = os.environ.get("APPDATA") or os.environ.get("TEMP") or str(Path.cwd())
    return Path(base) / "img-stitch-pdf" / "drop_errors.log"


def log_drop_exception(where: str) -> None:
    """Append traceback for a drop-handler failure."""
    try:
        path = drop_error_log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')} [{where}] ---\n")
            fh.write(traceback.format_exc())
    except Exception:
        pass


def hook_win_dropfiles(tk_widget, on_files: Callable) -> bool:
    """Enable WM_DROPFILES on a Tk widget with a crash-safe Unicode WndProc.

    Critical: ``on_files`` must NOT call into Tk/Tcl (no ``after``, widget
    updates, etc.). Explorer delivers WM_DROPFILES via the Win32 message pump;
    touching Tk from the subclassed WndProc re-enters Tcl and aborts the
    process (``PyEval_RestoreThread`` / flash-crash). Only enqueue paths;
    drain from a poller started with ``root.after`` *before* any drop.

    Also avoids ``windnd``'s 64-bit bugs (``SetWindowLongPtrA``, byte-sized
    ``DragQueryFileW`` buffers). Uses ``*W`` APIs and keeps the ctypes
    callback alive on the widget.
    """
    if sys.platform != "win32" or tk_widget is None:
        return False
    try:
        import ctypes
        from ctypes import wintypes
    except ImportError:
        return False

    try:
        hwnd = int(tk_widget.winfo_id())
    except Exception:
        return False
    if not hwnd:
        return False

    user32 = ctypes.windll.user32
    shell32 = ctypes.windll.shell32
    is64 = ctypes.sizeof(ctypes.c_void_p) == 8

    if is64:
        GetWindowLongPtr = user32.GetWindowLongPtrW
        SetWindowLongPtr = user32.SetWindowLongPtrW
    else:
        GetWindowLongPtr = user32.GetWindowLongW
        SetWindowLongPtr = user32.SetWindowLongW

    GetWindowLongPtr.argtypes = [wintypes.HWND, ctypes.c_int]
    GetWindowLongPtr.restype = ctypes.c_void_p
    SetWindowLongPtr.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_void_p]
    SetWindowLongPtr.restype = ctypes.c_void_p
    user32.CallWindowProcW.argtypes = [
        ctypes.c_void_p,
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    user32.CallWindowProcW.restype = ctypes.c_ssize_t
    shell32.DragAcceptFiles.argtypes = [wintypes.HWND, wintypes.BOOL]
    shell32.DragQueryFileW.argtypes = [
        wintypes.HANDLE,
        wintypes.UINT,
        wintypes.LPWSTR,
        wintypes.UINT,
    ]
    shell32.DragQueryFileW.restype = wintypes.UINT
    shell32.DragFinish.argtypes = [wintypes.HANDLE]

    GWL_WNDPROC = -4
    WM_DROPFILES = 0x0233
    WNDPROC = ctypes.WINFUNCTYPE(
        ctypes.c_ssize_t,
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    )

    old_raw = GetWindowLongPtr(hwnd, GWL_WNDPROC)
    old_proc = int(old_raw) if old_raw else 0
    if not old_proc:
        return False

    def _query_paths(hdrop) -> list:
        count = shell32.DragQueryFileW(hdrop, 0xFFFFFFFF, None, 0)
        out = []
        for i in range(int(count)):
            # First call with NULL returns required character count (without NUL).
            nchars = shell32.DragQueryFileW(hdrop, i, None, 0)
            buf = ctypes.create_unicode_buffer(int(nchars) + 1)
            shell32.DragQueryFileW(hdrop, i, buf, int(nchars) + 1)
            if buf.value:
                out.append(buf.value)
        return out

    @WNDPROC
    def wndproc(hwnd_, msg, wparam, lparam):
        if msg == WM_DROPFILES:
            try:
                paths = _query_paths(wparam)
                try:
                    # Must not touch Tk here — see docstring.
                    on_files(paths)
                except Exception:
                    log_drop_exception("drop_callback")
            except Exception:
                log_drop_exception("DragQueryFileW")
            try:
                shell32.DragFinish(wparam)
            except Exception:
                log_drop_exception("DragFinish")
            return 0
        try:
            return int(
                user32.CallWindowProcW(old_proc, hwnd_, msg, wparam, lparam) or 0
            )
        except Exception:
            log_drop_exception("CallWindowProcW")
            return 0

    # Prevent GC of the callback while the HWND is subclassed.
    refs = getattr(tk_widget, "_win_drop_hook_refs", None)
    if refs is None:
        refs = []
        try:
            tk_widget._win_drop_hook_refs = refs  # type: ignore[attr-defined]
        except Exception:
            pass
    refs.append((wndproc, old_proc, hwnd))

    shell32.DragAcceptFiles(wintypes.HWND(hwnd), True)
    new_ptr = ctypes.cast(wndproc, ctypes.c_void_p).value
    SetWindowLongPtr(hwnd, GWL_WNDPROC, new_ptr)
    return True



def move_items_to_index(
    items: Sequence,
    selected_indices: Sequence[int],
    target_1based: int,
) -> List:
    """将选中项移到 1-based 目标位置，返回新列表。

    - selected_indices：0-based，可乱序；按原相对顺序组成一块
    - target_1based：第一块选中项在结果中的目标序号（夹到 1..len）
    - 未选中项保持相对顺序
    """
    items_list = list(items)
    n = len(items_list)
    if n == 0 or not selected_indices:
        return items_list
    try:
        target = int(target_1based)
    except (TypeError, ValueError):
        raise ValueError("目标位置必须是整数") from None
    target = max(1, min(target, n))
    idx_set = {i for i in selected_indices if isinstance(i, int) and 0 <= i < n}
    if not idx_set:
        return items_list
    ordered = sorted(idx_set)
    moving = [items_list[i] for i in ordered]
    remaining = [items_list[i] for i in range(n) if i not in idx_set]
    insert_at = max(0, min(target - 1, len(remaining)))
    return remaining[:insert_at] + moving + remaining[insert_at:]


def default_pdf_name(paths: List[Path], source_folder: Optional[Path]) -> str:
    """默认 PDF 文件名：文件夹名 / 首文件 stem / merge.pdf。"""
    if source_folder is not None:
        name = source_folder.name.strip()
        if name:
            return f"{name}.pdf"
    if paths:
        parents = {p.resolve().parent for p in paths}
        if len(parents) == 1:
            folder_name = next(iter(parents)).name.strip()
            if folder_name:
                return f"{folder_name}.pdf"
        return f"{paths[0].stem}.pdf"
    return "merge.pdf"


def _rgba_to_rgb(img: Image.Image) -> Image.Image:
    """透明通道铺白底后转 RGB。"""
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        bg = Image.new("RGB", rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.split()[-1])
        return bg
    if img.mode == "RGB":
        return img
    return img.convert("RGB")


def _prepare_img2pdf_input(path: Path) -> Img2pdfInput:
    """准备单张图给 img2pdf：JPEG 原路径嵌入；其余转 PNG 字节（不建巨图）。"""
    path = Path(path)
    suf = path.suffix.lower()

    # JPEG：原样嵌入，不解码、不重压缩
    if suf in (".jpg", ".jpeg"):
        return str(path)

    # 非 JPEG：经 Pillow 转 PNG 字节再交给 img2pdf（无损路径，一图一页）
    with Image.open(path) as im:
        im.load()
        rgb = _rgba_to_rgb(im)
        buf = io.BytesIO()
        rgb.save(buf, format="PNG", optimize=False)
        return buf.getvalue()


def images_to_multipage_pdf(
    paths: Sequence[Path],
    out_path: Path,
    progress_callback: Optional[ProgressCallback] = None,
) -> int:
    """将多张图片导出为多页 PDF（一图一页，列表顺序）。返回页数。

    不拼接成单张巨图。优先 img2pdf；不可用时退回 Pillow 多页 PDF。
    """
    paths = [Path(p) for p in paths]
    if not paths:
        raise ValueError("没有可导出的图片")

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    n = len(paths)

    def report(i: int) -> None:
        if progress_callback is not None:
            progress_callback(i, n)

    if img2pdf is not None:
        prepared: List[Img2pdfInput] = []
        for i, p in enumerate(paths, start=1):
            report(i)
            prepared.append(_prepare_img2pdf_input(p))
        with open(out_path, "wb") as f:
            f.write(img2pdf.convert(prepared))
        return n

    # 无 img2pdf：Pillow 逐页写入，仍不拼接
    pil_images: List[Image.Image] = []
    try:
        for i, p in enumerate(paths, start=1):
            report(i)
            im = Image.open(p)
            im.load()
            pil_images.append(_rgba_to_rgb(im))
        first, rest = pil_images[0], pil_images[1:]
        first.save(out_path, "PDF", save_all=True, append_images=rest, resolution=100.0)
    finally:
        for im in pil_images:
            try:
                im.close()
            except Exception:
                pass
    return n


def _require_pypdf() -> None:
    if PdfWriter is None or PdfReader is None:
        raise ImportError(
            "合并 PDF 需要 pypdf。请执行: pip install pypdf"
        )


def merge_pdf_files(
    pdf_paths: Sequence[Path],
    out_path: Path,
    progress_callback: Optional[ProgressCallback] = None,
) -> int:
    """按列表顺序合并多个 PDF 的全部页（不重新栅格化）。返回总页数。"""
    _require_pypdf()
    paths = [Path(p) for p in pdf_paths]
    if not paths:
        raise ValueError("没有可合并的 PDF")

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    n = len(paths)
    writer = PdfWriter()
    total_pages = 0

    for i, p in enumerate(paths, start=1):
        if progress_callback is not None:
            progress_callback(i, n)
        reader = PdfReader(str(p))
        for page in reader.pages:
            writer.add_page(page)
            total_pages += 1

    with open(out_path, "wb") as f:
        writer.write(f)
    return total_pages


def _image_to_temp_pdf(path: Path, tmp_dir: Path) -> Path:
    """把单张图片写成临时单页 PDF，供后续与其它 PDF 合并。"""
    tmp_pdf = tmp_dir / f"img_{path.stem}_{id(path)}.pdf"
    images_to_multipage_pdf([path], tmp_pdf)
    return tmp_pdf


def items_to_multipage_pdf(
    paths: Sequence[Path],
    out_path: Path,
    progress_callback: Optional[ProgressCallback] = None,
) -> int:
    """将图片与/或 PDF 按列表顺序导出为一个多页 PDF。返回总页数。

    - 仅图片：走 images_to_multipage_pdf（img2pdf）
    - 仅 PDF：pypdf 合并页，不栅格化
    - 混合：图片先转临时 PDF，再与 PDF 页按顺序合并
    """
    paths = [Path(p) for p in paths]
    if not paths:
        raise ValueError("没有可导出的文件")

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    pdfs = [p for p in paths if is_pdf(p)]
    images = [p for p in paths if is_image(p)]
    unknown = [p for p in paths if not is_pdf(p) and not is_image(p)]
    if unknown:
        raise ValueError(f"不支持的文件类型: {unknown[0].suffix}")

    n = len(paths)

    def report(i: int) -> None:
        if progress_callback is not None:
            progress_callback(i, n)

    # 纯图片：原有路径
    if not pdfs:
        return images_to_multipage_pdf(paths, out_path, progress_callback=progress_callback)

    # 纯 PDF：直接合并
    if not images:
        return merge_pdf_files(paths, out_path, progress_callback=progress_callback)

    # 混合：逐项生成 PDF 片段再合并
    _require_pypdf()
    writer = PdfWriter()
    total_pages = 0
    with tempfile.TemporaryDirectory(prefix="img_stitch_pdf_") as tmp:
        tmp_dir = Path(tmp)
        for i, p in enumerate(paths, start=1):
            report(i)
            if is_pdf(p):
                reader = PdfReader(str(p))
                for page in reader.pages:
                    writer.add_page(page)
                    total_pages += 1
            else:
                seg = _image_to_temp_pdf(p, tmp_dir)
                reader = PdfReader(str(seg))
                for page in reader.pages:
                    writer.add_page(page)
                    total_pages += 1
        with open(out_path, "wb") as f:
            writer.write(f)
    return total_pages



APP_NAME = "img-stitch-pdf"
CONFIG_FILENAME = "config.json"


def config_dir() -> Path:
    """用户级配置目录：Windows 用 %APPDATA%/img-stitch-pdf，其它用 ~/.config/img-stitch-pdf。"""
    if sys.platform == "win32":
        base = os.environ.get("APPDATA")
        if base:
            return Path(base) / APP_NAME
        return Path.home() / "AppData" / "Roaming" / APP_NAME
    xdg = os.environ.get("XDG_CONFIG_HOME")
    if xdg:
        return Path(xdg) / APP_NAME
    return Path.home() / ".config" / APP_NAME


def config_path() -> Path:
    return config_dir() / CONFIG_FILENAME


def suggested_default_output_dir() -> Path:
    """首次建议的默认导出目录：~/Documents/PDF导出（跨平台友好）。"""
    docs = Path.home() / "Documents"
    # Windows 上 Documents 可能在 OneDrive 下；仍优先 ~/Documents
    if sys.platform == "win32":
        try:
            import ctypes.wintypes

            CSIDL_PERSONAL = 5  # My Documents
            SHGFP_TYPE_CURRENT = 0
            buf = ctypes.create_unicode_buffer(ctypes.wintypes.MAX_PATH)
            ctypes.windll.shell32.SHGetFolderPathW(
                None, CSIDL_PERSONAL, None, SHGFP_TYPE_CURRENT, buf
            )
            if buf.value:
                docs = Path(buf.value)
        except Exception:
            pass
    return docs / "PDF导出"


def load_config() -> dict:
    """读取 JSON 配置；文件不存在或损坏时返回空 dict。"""
    path = config_path()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeError):
        return {}
    return data if isinstance(data, dict) else {}


def save_config(data: dict) -> Path:
    """写入配置文件，自动创建配置目录。返回配置文件路径。"""
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = dict(data) if isinstance(data, dict) else {}
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return path


def get_output_dir() -> Optional[Path]:
    """返回已配置的 output_dir（Path）；未设置或无效则 None。"""
    raw = load_config().get("output_dir")
    if raw is None or raw == "":
        return None
    try:
        p = Path(str(raw)).expanduser()
    except (TypeError, ValueError):
        return None
    return p


def set_output_dir(path: Union[str, Path]) -> Path:
    """设置并持久化 output_dir，返回规范化 Path。"""
    out = Path(path).expanduser().resolve()
    data = load_config()
    data["output_dir"] = str(out)
    save_config(data)
    return out


DEFAULT_OLLAMA_MODEL = "qwen2.5:14b"


def get_ollama_model_config() -> Optional[str]:
    """Return persisted ``ollama_model`` from config.json, or None if unset."""
    raw = load_config().get("ollama_model")
    if raw is None or raw == "":
        return None
    return str(raw).strip() or None


def set_ollama_model_config(model: str) -> str:
    """Persist ``ollama_model`` in config.json and apply to translate_local if loaded."""
    name = (model or "").strip() or DEFAULT_OLLAMA_MODEL
    data = load_config()
    data["ollama_model"] = name
    save_config(data)
    if translate_local is not None and hasattr(translate_local, "set_ollama_model"):
        translate_local.set_ollama_model(name)
    return name


def list_ollama_models_for_ui() -> List[str]:
    """Model names from Ollama (``/api/tags``, same as ``ollama list``). Empty if down."""
    try:
        tl = _ensure_translate_local()
    except ImportError:
        return []
    try:
        names = list(tl.ollama_list_models())
    except Exception:
        return []
    seen = set()
    out: List[str] = []
    for n in names:
        if n and n not in seen:
            seen.add(n)
            out.append(n)
    return out


def resolve_ollama_model_choice(available: Optional[Sequence[str]] = None) -> str:
    """Pick model: config → qwen2.5:14b if present → first available → default."""
    names = list(available) if available is not None else list_ollama_models_for_ui()
    cfg = get_ollama_model_config()
    if cfg:
        if not names or cfg in names:
            return cfg
        for n in names:
            if n.startswith(cfg) or cfg in n:
                return n
        return cfg
    prefer = DEFAULT_OLLAMA_MODEL
    if prefer in names:
        return prefer
    for n in names:
        if n.startswith(prefer) or prefer in n:
            return n
    if names:
        return names[0]
    if translate_local is not None and hasattr(translate_local, "get_ollama_model"):
        return translate_local.get_ollama_model()
    return prefer


def apply_ollama_model_to_runtime(model: Optional[str] = None) -> str:
    """Resolve choice and push selection into config + translate_local."""
    names = list_ollama_models_for_ui()
    chosen = (model or "").strip() or resolve_ollama_model_choice(names)
    set_ollama_model_config(chosen)
    return chosen


def get_novel_tts_ollama_model_config() -> Optional[str]:
    """Return persisted ``novel_tts_ollama_model`` from config.json, or None if unset."""
    raw = load_config().get("novel_tts_ollama_model")
    if raw is None or raw == "":
        return None
    return str(raw).strip() or None


def set_novel_tts_ollama_model_config(model: str) -> str:
    """Persist ``novel_tts_ollama_model``; does not touch OCR ``ollama_model``."""
    name = (model or "").strip() or DEFAULT_OLLAMA_MODEL
    data = load_config()
    data["novel_tts_ollama_model"] = name
    save_config(data)
    return name


def resolve_novel_tts_ollama_model_choice(available: Optional[Sequence[str]] = None) -> str:
    """Pick 小说朗读 model: novel_tts_ollama_model then qwen2.5:14b.

    Never inherits the OCR/translation ``ollama_model``. On first use (key unset),
    persists the 14b default so a leftover 32b translation model is not reused.
    """
    names = list(available) if available is not None else list_ollama_models_for_ui()
    cfg = get_novel_tts_ollama_model_config()
    if cfg is None:
        cfg = DEFAULT_OLLAMA_MODEL
        set_novel_tts_ollama_model_config(cfg)
    if not names or cfg in names:
        return cfg
    for n in names:
        if n.startswith(cfg) or cfg in n:
            return n
    return cfg




def ensure_default_output_dir() -> Path:
    """若尚未配置 output_dir，则创建建议目录并写入配置；返回当前默认目录。"""
    existing = get_output_dir()
    if existing is not None:
        try:
            existing.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        return existing
    suggested = suggested_default_output_dir()
    suggested.mkdir(parents=True, exist_ok=True)
    return set_output_dir(suggested)



def find_pythonw() -> Path:
    """查找 pythonw.exe（尽量与当前解释器同目录）。"""
    exe = Path(sys.executable)
    candidate = exe.with_name("pythonw.exe")
    if candidate.is_file():
        return candidate
    for name in ("pythonw.exe", "pythonw"):
        which = _which(name)
        if which:
            return Path(which)
    return exe


def _which(cmd: str) -> Optional[str]:
    from shutil import which

    return which(cmd)


APP_ICON_PATH = PROJECT_DIR / "assets" / "app.ico"
APP_USER_MODEL_ID = "JoChiho.ImgStitchPDF"
SHORTCUT_DESCRIPTION = "图片转 PDF 工具箱"
DEFAULT_SHORTCUT_NAME = "PDF工具箱.lnk"


def set_app_user_model_id(app_id: str = APP_USER_MODEL_ID) -> None:
    """让 pythonw 启动的窗口在任务栏独立分组，并使用应用自己的图标。"""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(str(app_id))
    except Exception:
        pass


def apply_window_icon(window) -> None:
    """为 Tk 窗口设置应用图标；找不到文件或调用失败时静默回退。"""
    if tk is None or window is None:
        return
    ico = APP_ICON_PATH
    if not ico.is_file():
        return
    path = str(ico)
    try:
        window.iconbitmap(path)
    except Exception:
        pass
    try:
        window.iconbitmap(default=path)
    except Exception:
        pass
    if ImageTk is None:
        return
    try:
        img = Image.open(ico)
        # ICO 可能含多尺寸，取最大的一档，任务栏更清晰
        try:
            if hasattr(img, "ico") and hasattr(img.ico, "sizes"):
                sizes = list(img.ico.sizes() or [])
                if sizes:
                    best = max(sizes, key=lambda s: s[0] * s[1])
                    img = img.ico.getimage(best)
        except Exception:
            pass
        img = img.convert("RGBA")
        if max(img.size) > 256:
            img = img.resize((256, 256), Image.Resampling.LANCZOS)
        photo = ImageTk.PhotoImage(img)
        window.iconphoto(True, photo)
        window._app_icon_photo = photo  # 防止被 GC 收掉
    except Exception:
        pass


def powershell_unicode_literal(text: str) -> str:
    """生成只含 ASCII 的 PowerShell 表达式，求值结果为 *text*。

    Windows PowerShell 5.1 默认按系统 ANSI（中文 Windows 为 GBK）读无 BOM
    脚本；把 UTF-8 中文直接写进 .lnk 的 Description 就会变成「鍒涘缓…」
    这类乱码。用码点拼接可彻底避开源文件编码问题。
    """
    if text == "":
        return '""'
    parts = ", ".join(f"0x{ord(ch):04X}" for ch in text)
    return f"(-join (({parts}) | ForEach-Object {{ [char]$_ }}))"


def shortcut_targets_app(
    arguments: str,
    working_directory: str,
    main_py: Path,
    project_dir: Path,
) -> bool:
    """判断一个快捷方式（目标参数 + 工作目录）是否指向本应用。"""
    args = (arguments or "").replace("/", "\\")
    work = (working_directory or "").replace("/", "\\").rstrip("\\")
    main = str(main_py).replace("/", "\\")
    proj = str(project_dir).replace("/", "\\").rstrip("\\")
    if main.lower() in args.lower():
        return True
    # 仅当参数是相对的 main.py（不是指向别的项目的绝对路径）且工作目录是本项目
    token = args.strip().strip('"').strip("'")
    if Path(token).name.lower() == "main.py" and not Path(token).is_absolute() and work.lower() == proj.lower():
        return True
    return False


def _iter_desktop_dirs() -> List[Path]:
    dirs: List[Path] = []
    home = Path(os.path.expanduser("~"))
    if sys.platform == "win32":
        try:
            import ctypes
            import ctypes.wintypes

            CSIDL_DESKTOP = 0
            SHGFP_TYPE_CURRENT = 0
            buf = ctypes.create_unicode_buffer(ctypes.wintypes.MAX_PATH)
            ctypes.windll.shell32.SHGetFolderPathW(
                None, CSIDL_DESKTOP, None, SHGFP_TYPE_CURRENT, buf
            )
            if buf.value:
                dirs.append(Path(buf.value))
        except Exception:
            pass
        dirs.append(home / "Desktop")
        dirs.append(home / "OneDrive" / "Desktop")
    else:
        dirs.append(home / "Desktop")
    seen = set()
    out: List[Path] = []
    for d in dirs:
        try:
            key = str(d.resolve()) if d.exists() else str(d)
        except Exception:
            key = str(d)
        if key in seen:
            continue
        seen.add(key)
        out.append(d)
    return out


def resolve_desktop_dir() -> Path:
    """当前用户桌面（Windows 上优先用 Shell 提供的真实路径，含 OneDrive 桌面）。"""
    for d in _iter_desktop_dirs():
        if d.is_dir():
            return d
    desktop = Path(os.path.join(os.path.expanduser("~"), "Desktop"))
    desktop.mkdir(parents=True, exist_ok=True)
    return desktop


def _run_powershell_script(script: str) -> subprocess.CompletedProcess:
    """把脚本写成 UTF-8 BOM 临时文件再执行，避免 -Command 的编码坑。"""
    tmp = tempfile.NamedTemporaryFile(
        "w", suffix=".ps1", delete=False, encoding="utf-8-sig"
    )
    try:
        tmp.write(script)
        tmp.close()
        return subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                tmp.name,
            ],
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    finally:
        try:
            os.unlink(tmp.name)
        except OSError:
            pass


def _read_shortcut_props(lnk_path: Path) -> dict:
    path_lit = powershell_unicode_literal(str(lnk_path))
    script = f"""
$OutputEncoding = [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$WshShell = New-Object -ComObject WScript.Shell
$s = $WshShell.CreateShortcut({path_lit})
Write-Output ("TARGET=" + $s.TargetPath)
Write-Output ("ARGS=" + $s.Arguments)
Write-Output ("WORK=" + $s.WorkingDirectory)
Write-Output ("DESC=" + $s.Description)
Write-Output ("ICON=" + $s.IconLocation)
Write-Output ("STYLE=" + $s.WindowStyle)
Write-Output ("HOTKEY=" + $s.Hotkey)
"""
    proc = _run_powershell_script(script)
    out: dict = {
        "TargetPath": "",
        "Arguments": "",
        "WorkingDirectory": "",
        "Description": "",
        "IconLocation": "",
        "WindowStyle": "",
        "Hotkey": "",
    }
    key_map = {
        "TARGET": "TargetPath",
        "ARGS": "Arguments",
        "WORK": "WorkingDirectory",
        "DESC": "Description",
        "ICON": "IconLocation",
        "STYLE": "WindowStyle",
        "HOTKEY": "Hotkey",
    }
    for line in (proc.stdout or "").splitlines():
        if "=" not in line:
            continue
        k, _, v = line.partition("=")
        mapped = key_map.get(k.strip())
        if mapped is not None:
            out[mapped] = v
    return out


def list_existing_app_shortcuts(
    desktop_dir: Path,
    main_py: Path,
    project_dir: Path,
) -> List[Path]:
    """桌面上已经指向本应用 main.py 的 .lnk（不改文件名，只查找）。"""
    if not desktop_dir.is_dir():
        return []
    if sys.platform != "win32":
        return []
    desktop_lit = powershell_unicode_literal(str(desktop_dir))
    main_lit = powershell_unicode_literal(str(main_py))
    proj_lit = powershell_unicode_literal(str(project_dir))
    script = f"""
$OutputEncoding = [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$WshShell = New-Object -ComObject WScript.Shell
$desktop = {desktop_lit}
$main = {main_lit}
$proj = {proj_lit}
Get-ChildItem -LiteralPath $desktop -Filter *.lnk -ErrorAction SilentlyContinue | ForEach-Object {{
    $s = $WshShell.CreateShortcut($_.FullName)
    $a = [string]$s.Arguments
    $work = [string]$s.WorkingDirectory
    if ($a.IndexOf($main, [StringComparison]::OrdinalIgnoreCase) -ge 0) {{ Write-Output $_.FullName }}
}}
"""
    proc = _run_powershell_script(script)
    found: List[Path] = []
    for line in (proc.stdout or "").splitlines():
        line = line.strip()
        if line:
            found.append(Path(line))
    return found


def write_windows_shortcut(
    lnk_path: Path,
    *,
    target: Optional[Path] = None,
    arguments: Optional[str] = None,
    working_directory: Optional[Path] = None,
    description: str = SHORTCUT_DESCRIPTION,
    icon_path: Optional[Path] = None,
    appearance_only: bool = False,
) -> None:
    """创建或更新 Windows .lnk。

    *appearance_only* 为真时只改 Description 和 IconLocation，其它属性保持不变。
    全部字符串经码点表达式传入 PowerShell，不依赖脚本文件编码。
    """
    lnk_lit = powershell_unicode_literal(str(lnk_path))
    desc_lit = powershell_unicode_literal(description)
    lines = [
        "$OutputEncoding = [Console]::OutputEncoding = [System.Text.Encoding]::UTF8",
        "$WshShell = New-Object -ComObject WScript.Shell",
        f"$Shortcut = $WshShell.CreateShortcut({lnk_lit})",
    ]
    if not appearance_only:
        if target is None or arguments is None or working_directory is None:
            raise ValueError("创建快捷方式需要 target、arguments 和 working_directory")
        lines.append(f"$Shortcut.TargetPath = {powershell_unicode_literal(str(target))}")
        lines.append(f"$Shortcut.Arguments = {powershell_unicode_literal(arguments)}")
        lines.append(
            f"$Shortcut.WorkingDirectory = {powershell_unicode_literal(str(working_directory))}"
        )
        lines.append("$Shortcut.WindowStyle = 1")
    lines.append(f"$Shortcut.Description = {desc_lit}")
    if icon_path is not None and Path(icon_path).is_file():
        lines.append(
            f"$Shortcut.IconLocation = {powershell_unicode_literal(str(icon_path) + ',0')}"
        )
    lines.append("$Shortcut.Save()")
    _run_powershell_script("\n".join(lines) + "\n")


def create_desktop_shortcut(
    project_dir: Optional[Path] = None,
    shortcut_name: str = DEFAULT_SHORTCUT_NAME,
    desktop_dir: Optional[Path] = None,
    appearance_only: bool = False,
) -> Path:
    """在用户桌面创建或更新 .lnk：用 pythonw 启动 main.py，工作目录=项目目录。

    若桌面上已有指向本应用的快捷方式（例如用户已改名为 PDF.lnk），则就地
    更新说明和图标，不改文件名，也不再另建一份。
    """
    project_dir = Path(project_dir or PROJECT_DIR).resolve()
    main_py = project_dir / "main.py"
    if not main_py.is_file():
        raise FileNotFoundError(f"找不到 main.py: {main_py}")

    desktop = Path(desktop_dir) if desktop_dir is not None else resolve_desktop_dir()
    desktop.mkdir(parents=True, exist_ok=True)

    icon = project_dir / "assets" / "app.ico"
    if not icon.is_file():
        icon = APP_ICON_PATH

    if sys.platform == "win32":
        existing = list_existing_app_shortcuts(desktop, main_py, project_dir)
        if existing:
            for lnk_path in existing:
                write_windows_shortcut(
                    lnk_path,
                    target=find_pythonw(),
                    arguments=f'"{main_py}"',
                    working_directory=project_dir,
                    description=SHORTCUT_DESCRIPTION,
                    icon_path=icon if icon.is_file() else None,
                    appearance_only=appearance_only,
                )
            return existing[0]

        lnk_path = desktop / shortcut_name
        write_windows_shortcut(
            lnk_path,
            target=find_pythonw(),
            arguments=f'"{main_py}"',
            working_directory=project_dir,
            description=SHORTCUT_DESCRIPTION,
            icon_path=icon if icon.is_file() else None,
            appearance_only=False,
        )
        return lnk_path

    sh_path = desktop / "图片导出PDF.sh"
    sh_path.write_text(
        f"#!/bin/sh\ncd '{project_dir}' && exec '{sys.executable}' main.py\n",
        encoding="utf-8",
    )
    sh_path.chmod(0o755)
    return sh_path


DEFAULT_OCR_ENGINE = "paddle"


def get_ocr_engine_config():
    """Return persisted ``ocr_engine`` from config.json, or None if unset."""
    raw = load_config().get("ocr_engine")
    if raw is None or raw == "":
        return None
    return str(raw).strip() or None


def set_ocr_engine_config(engine: str) -> str:
    """Persist ``ocr_engine`` (paddle|easyocr) and apply to translate_local."""
    name = (engine or "").strip().lower() or DEFAULT_OCR_ENGINE
    if name not in ("paddle", "easyocr"):
        name = DEFAULT_OCR_ENGINE
    data = load_config()
    data["ocr_engine"] = name
    save_config(data)
    if translate_local is not None and hasattr(translate_local, "set_ocr_engine"):
        translate_local.set_ocr_engine(name)
    return name


def resolve_ocr_engine_choice() -> str:
    """Pick OCR engine: config -> translate_local default -> paddle."""
    cfg = get_ocr_engine_config()
    if cfg in ("paddle", "easyocr"):
        return cfg
    if translate_local is not None and hasattr(translate_local, "get_ocr_engine"):
        return translate_local.get_ocr_engine()
    return DEFAULT_OCR_ENGINE


def apply_ocr_engine_to_runtime(engine=None) -> str:
    """Resolve choice and push into config + translate_local."""
    chosen = (engine or "").strip() or resolve_ocr_engine_choice()
    return set_ocr_engine_config(chosen)


def get_include_subfolders_config() -> bool:
    """Return persisted ``include_subfolders`` (default True = recurse)."""
    raw = load_config().get("include_subfolders")
    if raw is None:
        return True
    if isinstance(raw, str):
        return raw.strip().lower() not in ("0", "false", "no", "off", "")
    return bool(raw)


def set_include_subfolders_config(value: bool) -> bool:
    """Persist ``include_subfolders`` in config.json."""
    flag = bool(value)
    data = load_config()
    data["include_subfolders"] = flag
    save_config(data)
    return flag


DEFAULT_OCR_DOWNSCALE_ENABLED = False
DEFAULT_OCR_DOWNSCALE_MAX_LONG_SIDE = 1600


def get_ocr_downscale_enabled_config() -> bool:
    """Return persisted ``ocr_downscale`` (default False = off)."""
    raw = load_config().get("ocr_downscale")
    if raw is None:
        return DEFAULT_OCR_DOWNSCALE_ENABLED
    if isinstance(raw, str):
        return raw.strip().lower() not in ("0", "false", "no", "off", "")
    return bool(raw)


def get_ocr_downscale_max_long_side_config() -> int:
    """Return persisted ``ocr_downscale_max_long_side`` (default 1600)."""
    raw = load_config().get("ocr_downscale_max_long_side")
    if raw is None or raw == "":
        return DEFAULT_OCR_DOWNSCALE_MAX_LONG_SIDE
    try:
        return max(1, int(raw))
    except (TypeError, ValueError):
        return DEFAULT_OCR_DOWNSCALE_MAX_LONG_SIDE


def set_ocr_downscale_config(enabled: bool, max_long_side=None):
    """Persist OCR downscale settings and apply to translate_local if loaded."""
    flag = bool(enabled)
    if max_long_side is None:
        side = get_ocr_downscale_max_long_side_config()
    else:
        try:
            side = max(1, int(max_long_side))
        except (TypeError, ValueError):
            side = DEFAULT_OCR_DOWNSCALE_MAX_LONG_SIDE
    data = load_config()
    data["ocr_downscale"] = flag
    data["ocr_downscale_max_long_side"] = side
    save_config(data)
    if translate_local is not None and hasattr(translate_local, "set_ocr_downscale"):
        translate_local.set_ocr_downscale(flag, side)
    return flag, side


def apply_ocr_downscale_to_runtime(enabled=None, max_long_side=None):
    """Resolve choice from args/config and push into config + translate_local."""
    flag = (
        get_ocr_downscale_enabled_config()
        if enabled is None
        else bool(enabled)
    )
    side = (
        get_ocr_downscale_max_long_side_config()
        if max_long_side is None
        else max_long_side
    )
    return set_ocr_downscale_config(flag, side)


# ---------------------------------------------------------------- video download (yt-dlp)


def get_video_download_dir_config() -> Path:
    """Return persisted ``video_download_dir`` (default %USERPROFILE%\\Downloads)."""
    import video_dl

    raw = load_config().get("video_download_dir")
    if raw:
        try:
            return Path(str(raw)).expanduser()
        except (TypeError, ValueError):
            pass
    return video_dl.default_download_dir()


def set_video_download_dir_config(path: Union[str, Path]) -> Path:
    """Persist ``video_download_dir`` in config.json."""
    out = Path(path).expanduser().resolve()
    data = load_config()
    data["video_download_dir"] = str(out)
    save_config(data)
    return out


def get_video_cookies_browser_config() -> str:
    """Return persisted ``video_cookies_browser`` (无/chrome/edge/firefox; default 无)."""
    import video_dl

    raw = load_config().get("video_cookies_browser")
    norm = video_dl.normalize_cookies_browser(raw if isinstance(raw, str) else None)
    return norm or video_dl.COOKIE_BROWSER_NONE


def set_video_cookies_browser_config(value: Optional[str]) -> str:
    import video_dl

    norm = video_dl.normalize_cookies_browser(value) or video_dl.COOKIE_BROWSER_NONE
    data = load_config()
    data["video_cookies_browser"] = norm
    save_config(data)
    return norm


def migrate_video_cookies_store(store_dir=None) -> List[str]:
    """Old single-file layout → per-site files; drop the obsolete ``video_cookies_file`` key.

    ``cookies\\cookies.txt`` is renamed to ``cookies\\<site>.txt`` (site detected from its
    cookie domains). Returns Chinese log lines (never cookie values); does not raise.
    """
    import video_dl

    msgs = video_dl.migrate_legacy_cookies(store_dir)
    data = load_config()
    if "video_cookies_file" in data:
        data.pop("video_cookies_file", None)
        save_config(data)
    return msgs


def import_video_cookies_file(src: Union[str, Path], store_dir=None):
    """Move *src* into ``<工具文件夹>\\cookies\\<site>.txt``.

    Returns ``video_dl.CookiesImportResult``; raises ``video_dl.CookiesFileError``.
    """
    import video_dl

    return video_dl.import_cookies_file(src, store_dir)


def delete_video_cookies(site: str, store_dir=None) -> bool:
    """Delete only ``cookies\\<site>.txt``."""
    import video_dl

    return video_dl.delete_stored_cookies(site, store_dir)


def get_video_no_playlist_config() -> bool:
    """Return persisted ``video_no_playlist`` (default True)."""
    raw = load_config().get("video_no_playlist")
    if raw is None:
        return True
    if isinstance(raw, str):
        return raw.strip().lower() not in ("0", "false", "no", "off", "")
    return bool(raw)


def set_video_no_playlist_config(value: bool) -> bool:
    flag = bool(value)
    data = load_config()
    data["video_no_playlist"] = flag
    save_config(data)
    return flag


def get_video_ts_delete_source_config() -> bool:
    """Return persisted ``video_ts_delete_source`` (default False)."""
    raw = load_config().get("video_ts_delete_source")
    if raw is None:
        return False
    if isinstance(raw, str):
        return raw.strip().lower() in ("1", "true", "yes", "on")
    return bool(raw)


def set_video_ts_delete_source_config(value: bool) -> bool:
    flag = bool(value)
    data = load_config()
    data["video_ts_delete_source"] = flag
    save_config(data)
    return flag


# ---------------------------------------------------------------- UI preferences (tabs / window / theme)

UI_TAB_KEYS: Tuple[str, ...] = ("pdf", "ocr", "video", "gallery", "compress", "translate", "tts")
UI_TAB_TITLES: Dict[str, str] = {
    "pdf": "图片转 PDF",
    "ocr": "OCR 翻译",
    "video": "视频下载",
    "gallery": "图集下载",
    "compress": "视频压缩",
    "translate": "视频翻译",
    "tts": "小说朗读",
}
UI_THEMES: Dict[str, Dict[str, str]] = {
    "light": {
        "BG": "#f3f5f9",
        "CARD": "#ffffff",
        "TEXT": "#1f2933",
        "MUTED": "#5f6b7a",
        "BORDER": "#d9e0ea",
        "HEADER_BG": "#eaf1fd",
        "ACCENT": "#3b73d1",
        "ACCENT_HOVER": "#2f5fb0",
        "ACCENT_TEXT": "#ffffff",
        "EXPORT_BG": "#e7f5ee",
        "EXPORT_ACCENT": "#2f8a65",
        "HINT_BG": "#eef2f7",
        "FIELD": "#ffffff",
        "SELECT": "#3b73d1",
        "TOPBAR": "#ffffff",
        "THUMB_BG": "#eef2f7",
        "THUMB_CELL": "#e4e9f0",
        "THUMB_IMG": "#f5f7fa",
        "DISABLED": "#a9b4c2",
    },
    "dark": {
        "BG": "#1e2127",
        "CARD": "#272b33",
        "TEXT": "#e3e7ee",
        "MUTED": "#9aa5b4",
        "BORDER": "#3a404b",
        "HEADER_BG": "#2e3542",
        "ACCENT": "#5b8def",
        "ACCENT_HOVER": "#7aa3f5",
        "ACCENT_TEXT": "#ffffff",
        "EXPORT_BG": "#25372f",
        "EXPORT_ACCENT": "#5cc499",
        "HINT_BG": "#252a32",
        "FIELD": "#1b1e24",
        "SELECT": "#5b8def",
        "TOPBAR": "#23272e",
        "THUMB_BG": "#1b1e24",
        "THUMB_CELL": "#323844",
        "THUMB_IMG": "#272b33",
        "DISABLED": "#5d6673",
    },
}
UI_FONT_SIZES: Dict[str, int] = {"normal": 10, "large": 11}
_GEOMETRY_RE = re.compile(r"^(\d+)x(\d+)(?:([+-]-?\d+)([+-]-?\d+))?$")


def get_ui_theme_config() -> str:
    v = load_config().get("ui_theme")
    return v if isinstance(v, str) and v in UI_THEMES else "light"


def set_ui_theme_config(value: str) -> str:
    v = value if value in UI_THEMES else "light"
    data = load_config()
    data["ui_theme"] = v
    save_config(data)
    return v


def get_ui_font_size_config() -> str:
    v = load_config().get("ui_font_size")
    return v if isinstance(v, str) and v in UI_FONT_SIZES else "normal"


def set_ui_font_size_config(value: str) -> str:
    v = value if value in UI_FONT_SIZES else "normal"
    data = load_config()
    data["ui_font_size"] = v
    save_config(data)
    return v


def get_ui_last_tab_config() -> str:
    v = load_config().get("ui_last_tab")
    if v == "upscale":
        v = "compress"
    return v if isinstance(v, str) and v in UI_TAB_KEYS else UI_TAB_KEYS[0]


def set_ui_last_tab_config(key: str) -> str:
    v = key if key in UI_TAB_KEYS else UI_TAB_KEYS[0]
    data = load_config()
    if data.get("ui_last_tab") != v:
        data["ui_last_tab"] = v
        save_config(data)
    return v


DEFAULT_TTS_ROOT = Path(r"D:\workspace\king\tts")
DEFAULT_TTS_OUTPUT_DIR = Path(r"D:\workspace\king\tts\output")


def get_tts_root_config() -> Path:
    """CosyVoice install root (venv / models live here)."""
    raw = load_config().get("tts_root")
    if isinstance(raw, str) and raw.strip():
        try:
            return Path(raw.strip()).expanduser()
        except (TypeError, ValueError):
            pass
    return Path(DEFAULT_TTS_ROOT)


def set_tts_root_config(path: Union[str, Path]) -> Path:
    out = Path(path).expanduser()
    data = load_config()
    data["tts_root"] = str(out)
    save_config(data)
    return out


def get_tts_output_dir_config() -> Path:
    raw = load_config().get("tts_output_dir")
    if isinstance(raw, str) and raw.strip():
        try:
            return Path(raw.strip()).expanduser()
        except (TypeError, ValueError):
            pass
    return Path(DEFAULT_TTS_OUTPUT_DIR)


def set_tts_output_dir_config(path: Union[str, Path]) -> Path:
    out = Path(path).expanduser()
    data = load_config()
    data["tts_output_dir"] = str(out)
    save_config(data)
    return out


def get_tts_export_wav_config() -> bool:
    raw = load_config().get("tts_export_wav")
    if raw is None:
        return False
    if isinstance(raw, str):
        return raw.strip().lower() not in ("0", "false", "no", "off", "")
    return bool(raw)


def set_tts_export_wav_config(value: bool) -> bool:
    flag = bool(value)
    data = load_config()
    data["tts_export_wav"] = flag
    save_config(data)
    return flag


def get_tts_preset_refs_config() -> dict:
    raw = load_config().get("tts_preset_refs")
    if not isinstance(raw, dict):
        return {}
    refs = {str(k): str(v) for k, v in raw.items() if v}
    try:
        import novel_tts as _nt
        refs = _nt.migrate_preset_refs(refs)
    except Exception:
        pass
    return refs


DEFAULT_INDEXTTS_ROOT = Path(r"D:\workspace\king\indextts2")


def get_tts_engine_config() -> str:
    """小说朗读 engine: ``indextts2`` (default) or ``cosyvoice2``."""
    import novel_tts as _nt
    return _nt.normalize_engine(load_config().get("tts_engine"))


def set_tts_engine_config(engine: str) -> str:
    import novel_tts as _nt
    value = _nt.normalize_engine(engine)
    data = load_config()
    data["tts_engine"] = value
    save_config(data)
    return value


def get_indextts_root_config() -> Path:
    """IndexTTS2 repo root (.venv, checkpoints_2, samples/voices)."""
    raw = load_config().get("indextts_root")
    if isinstance(raw, str) and raw.strip():
        try:
            return Path(raw.strip()).expanduser()
        except (TypeError, ValueError):
            pass
    return Path(DEFAULT_INDEXTTS_ROOT)


def set_indextts_root_config(path: Union[str, Path]) -> Path:
    out = Path(path).expanduser()
    data = load_config()
    data["indextts_root"] = str(out)
    save_config(data)
    return out


def set_tts_preset_refs_config(refs: dict) -> dict:
    clean = {str(k): str(v) for k, v in (refs or {}).items() if v}
    try:
        import novel_tts as _nt
        clean = _nt.migrate_preset_refs(clean)
    except Exception:
        pass
    data = load_config()
    data["tts_preset_refs"] = clean
    save_config(data)
    return clean



def parse_geometry(value) -> Optional[Tuple[int, int, Optional[int], Optional[int]]]:
    """Parse a Tk geometry string ``WxH[+X+Y]`` → (w, h, x, y); None if invalid."""
    if not isinstance(value, str):
        return None
    m = _GEOMETRY_RE.match(value.strip())
    if not m:
        return None
    w, h = int(m.group(1)), int(m.group(2))
    if w <= 0 or h <= 0:
        return None
    x = int(m.group(3).replace("+-", "-")) if m.group(3) else None
    y = int(m.group(4).replace("+-", "-")) if m.group(4) else None
    return w, h, x, y


def clamp_geometry(
    value, screen_w: int, screen_h: int, min_w: int = 960, min_h: int = 640
) -> Optional[str]:
    """Keep a saved window geometry usable on the current screen.

    Size is clamped to [min, screen]; the window is moved back on-screen when the
    saved position would leave less than ~100px of the title bar visible.
    """
    g = parse_geometry(value)
    if g is None:
        return None
    w, h, x, y = g
    w = max(min(w, screen_w), min(min_w, screen_w))
    h = max(min(h, screen_h), min(min_h, screen_h))
    if x is None or y is None:
        return f"{w}x{h}"
    if x > screen_w - 100 or x + w < 100:
        x = max(0, (screen_w - w) // 2)
    if y < 0 or y > screen_h - 60:
        y = max(0, (screen_h - h) // 2)
    return f"{w}x{h}+{x}+{y}"


def get_ui_window_config() -> Tuple[Optional[str], bool]:
    data = load_config()
    geom = data.get("ui_geometry")
    geom = geom if parse_geometry(geom) is not None else None
    return geom, bool(data.get("ui_zoomed", False))


def set_ui_window_config(geometry: Optional[str], zoomed: bool = False) -> None:
    data = load_config()
    if geometry is not None and parse_geometry(geometry) is not None:
        data["ui_geometry"] = geometry
    data["ui_zoomed"] = bool(zoomed)
    save_config(data)


def open_folder_in_explorer(path: Path) -> None:
    """Open *path* in the OS file browser (Explorer / Finder / xdg-open)."""
    p = Path(path)
    if sys.platform == "win32":
        os.startfile(str(p))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(p)])
    else:
        subprocess.Popen(["xdg-open", str(p)])



# ---------------------------------------------------------------- tab panels (shared base)


class ToolPanel(ttk.Frame if ttk is not None else object):  # type: ignore[misc]
    """Base for the tool tabs (视频下载 / 图集下载 / 视频压缩).

    Each panel is a plain ``ttk.Frame`` embedded in the main window's notebook.
    Worker threads only put tuples on ``self._events``; the Tk main thread drains
    them every ``POLL_MS`` via ``after()``. Polling is tied to the panel (not to
    tab visibility), so jobs keep running and reporting while another tab is shown.
    """

    POLL_MS = 100
    TAB_TITLE = ""
    LOG_MAX_LINES = 2000

    def __init__(self, master, app: "App") -> None:
        super().__init__(master, style="TFrame")
        self.app = app
        self._events: "queue.Queue[tuple]" = queue.Queue()
        self._poll_job: Optional[str] = None
        self._busy = False
        self._shown_once = False
        self._runner = None
        self.progress_var = tk.DoubleVar(value=0.0)
        self.progress_text_var = tk.StringVar(value="")
        self.log_text: Optional[tk.Text] = None

    # ------------------------------------------------------------ lifecycle
    def _start_polling(self) -> None:
        self._poll_job = self.after(self.POLL_MS, self._poll_events)

    def on_shown(self) -> None:
        """Called by the app whenever this tab becomes visible."""
        if not self._shown_once:
            self._shown_once = True
            try:
                self._on_first_shown()
            except Exception:
                traceback.print_exc()

    def _on_first_shown(self) -> None:
        pass

    def is_busy(self) -> bool:
        return bool(self._busy)

    def job_summary(self) -> str:
        """Short text for the status bar while a job is running ('' when idle)."""
        if not self._busy:
            return ""
        txt = (self.progress_text_var.get() or "运行中").strip()
        if len(txt) > 48:
            txt = txt[:47] + "…"
        return f"{self.TAB_TITLE}：{txt}"

    def _cancel_jobs(self) -> None:
        """Subclasses: request cancellation of every running job (never blocks Tk)."""

    def shutdown(self) -> None:
        """App is closing: cancel running jobs and stop polling."""
        if self._busy:
            try:
                self._cancel_jobs()
            except Exception:
                traceback.print_exc()
        if self._poll_job is not None:
            try:
                self.after_cancel(self._poll_job)
            except tk.TclError:
                pass
            self._poll_job = None

    # ------------------------------------------------------------ helpers
    def _make_log(self, parent) -> tk.Text:
        log_fr = ttk.Frame(parent, style="Card.TFrame")
        log_fr.pack(fill=tk.BOTH, expand=True, pady=(6, 6))
        self.log_text = tk.Text(log_fr, height=8, wrap=tk.WORD, state=tk.DISABLED)
        self.app.style_text_widget(self.log_text, log=True)
        log_scroll = ttk.Scrollbar(log_fr, orient=tk.VERTICAL, command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=log_scroll.set)
        self.log_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        log_scroll.pack(side=tk.LEFT, fill=tk.Y)
        return self.log_text

    def _make_progress(self, parent) -> None:
        prow = ttk.Frame(parent, style="Card.TFrame")
        prow.pack(fill=tk.X)
        ttk.Progressbar(
            prow, variable=self.progress_var, maximum=100.0, mode="determinate",
            style="Accent.Horizontal.TProgressbar",
        ).pack(side=tk.LEFT, fill=tk.X, expand=True)
        ttk.Label(prow, textvariable=self.progress_text_var, style="Card.TLabel", width=46).pack(
            side=tk.LEFT, padx=(10, 0)
        )

    def _log(self, msg: str) -> None:
        if self.log_text is None:
            return
        self.log_text.configure(state=tk.NORMAL)
        self.log_text.insert(tk.END, msg + "\n")
        # keep the widget light on long jobs
        lines = int(self.log_text.index("end-1c").split(".")[0])
        if lines > self.LOG_MAX_LINES:
            self.log_text.delete("1.0", f"{lines - self.LOG_MAX_LINES}.0")
        self.log_text.see(tk.END)
        self.log_text.configure(state=tk.DISABLED)

    def _emit(self, event: tuple) -> None:
        """Thread-safe: worker threads only enqueue."""
        self._events.put(event)

    def _read_clipboard(self) -> str:
        try:
            return self.clipboard_get()
        except tk.TclError:
            return ""

    def _poll_events(self) -> None:
        try:
            for _ in range(500):
                ev = self._events.get_nowait()
                try:
                    self._handle_event(ev)
                except Exception:
                    traceback.print_exc()
        except queue.Empty:
            pass
        try:
            self._poll_job = self.after(self.POLL_MS, self._poll_events)
        except tk.TclError:
            self._poll_job = None

    def _handle_event(self, ev: tuple) -> None:  # pragma: no cover - overridden
        if ev and ev[0] == "log":
            self._log(str(ev[1]))


class CookiesStoreFrame(ttk.Frame if ttk is not None else object):  # type: ignore[misc]
    """Cookies 文件列表（按网站保存在工具 cookies 文件夹）：导入 / 删除 / 打开文件夹。

    视频下载与图集下载两个标签页共用同一个文件夹；任何一处改动后经
    ``app.refresh_cookies_views()`` 同步刷新所有实例。
    """

    def __init__(self, master, app: "App", *, log: Callable[[str], None], hint=None, height: int = 3) -> None:
        super().__init__(master, style="Card.TFrame")
        import video_dl

        self._vd = video_dl
        self.app = app
        self._log = log
        self._hint_fn = hint
        self.hint_var = tk.StringVar(value="")
        row = ttk.Frame(self, style="Card.TFrame")
        row.pack(fill=tk.X)
        tree = ttk.Treeview(
            row, columns=("site", "mtime", "count"), show="headings", height=height, selectmode="browse"
        )
        tree.heading("site", text="网站")
        tree.heading("mtime", text="更新时间")
        tree.heading("count", text="Cookie 条数")
        tree.column("site", width=200, anchor=tk.W)
        tree.column("mtime", width=150, anchor=tk.W)
        tree.column("count", width=90, anchor=tk.E)
        tree.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6))
        self.tree = tree
        btns = ttk.Frame(row, style="Card.TFrame")
        btns.pack(side=tk.LEFT, anchor=tk.N)
        ttk.Button(btns, text="导入…", command=self.import_file).pack(fill=tk.X, pady=(0, 4))
        ttk.Button(btns, text="删除所选", command=self.delete_selected).pack(fill=tk.X, pady=(0, 4))
        ttk.Button(btns, text="打开文件夹", command=self.open_folder).pack(fill=tk.X)
        self._hint_lbl = ttk.Label(
            self, textvariable=self.hint_var, style="Muted.TLabel", wraplength=780, justify=tk.LEFT
        )
        self._hint_lbl._no_autowrap = True  # 自己按宽度折行
        self._hint_lbl.pack(fill=tk.X, pady=(4, 0))
        self.bind("<Configure>", self._on_configure, add="+")
        app.register_cookies_view(self)
        self.refresh()

    def _on_configure(self, event) -> None:
        try:
            self._hint_lbl.configure(wraplength=max(300, int(event.width) - 10))
        except tk.TclError:
            pass

    def refresh(self) -> None:
        vd = self._vd
        try:
            items = vd.list_stored_cookies()
        except Exception as e:  # never break the tab
            items = []
            self._log(f"读取 Cookies 文件夹失败：{e}")
        try:
            self.tree.delete(*self.tree.get_children())
            for it in items:
                ts = time.strftime("%Y-%m-%d %H:%M", time.localtime(it.mtime))
                self.tree.insert("", tk.END, iid=it.site, values=(it.site, ts, it.count))
        except tk.TclError:
            return
        if self._hint_fn is not None:
            try:
                self.hint_var.set(self._hint_fn(items))
            except Exception:
                traceback.print_exc()

    def import_file(self) -> None:
        init = self._vd.default_download_dir()
        chosen = filedialog.askopenfilename(
            title="导入 Cookies 文件（Netscape 格式 cookies.txt）",
            initialdir=str(init) if init.is_dir() else str(Path.home()),
            filetypes=[("Cookies 文件", "*.txt"), ("所有文件", "*.*")],
            parent=self,
        )
        if not chosen:
            return
        try:
            res = import_video_cookies_file(chosen)
        except self._vd.CookiesFileError as e:
            messagebox.showerror("Cookies 文件无效", str(e), parent=self)
            self._log(str(e))
            return
        self.app.refresh_cookies_views()
        if res.moved:
            verb = "已更新" if res.replaced else "已导入"
            self._log(f"{verb} {res.site} 的 Cookies 文件：{res.stored.name}（{res.kept} 条，已移入工具文件夹）")
        else:
            self._log(f"{res.site} 的 Cookies 文件已在工具文件夹中，未改动。")
        if res.warning:
            self._log(res.warning)

    def delete_selected(self) -> None:
        sel = self.tree.selection()
        if not sel:
            messagebox.showinfo("删除 Cookies", "请先在列表里选择一个网站。", parent=self)
            return
        site = sel[0]
        if not messagebox.askyesno("删除 Cookies", f"删除 {site} 的 Cookies 文件？", parent=self):
            return
        if delete_video_cookies(site):
            self._log(f"已删除 {site} 的 Cookies 文件。")
        else:
            self._log(f"删除 {site} 的 Cookies 文件失败（可能已不存在或被占用）。")
        self.app.refresh_cookies_views()

    def open_folder(self) -> None:
        d = self._vd.tool_cookies_dir()
        try:
            d.mkdir(parents=True, exist_ok=True)
            open_folder_in_explorer(d)
        except Exception as e:
            messagebox.showerror("打开失败", str(e), parent=self)


class VideoDownloadPanel(ToolPanel):
    """「视频下载」标签页：粘贴链接 → yt-dlp 顺序下载；含 Cookies 管理。

    后台线程只往 ``self._events`` 放元组；Tk 只在主线程经 ``after()`` 轮询处理
    （Tk 不可重入，worker 里碰 Tk 会导致闪退）。
    """

    TAB_TITLE = "视频下载"

    def __init__(self, master, app: "App") -> None:
        super().__init__(master, app)
        import video_dl

        self._vd = video_dl
        self._pip_cancel = threading.Event()
        self._ytdlp_base: Optional[List[str]] = None
        self._ffmpeg: Optional[str] = None
        self._deno: Optional[str] = None
        self._ffmpeg_warned = False
        self._asked_install = False
        self._last_file: Optional[str] = None
        self._ts_files: List[Path] = []
        self._job_kind = ""
        self.merge_ts_var = tk.BooleanVar(value=False)
        self.delete_ts_var = tk.BooleanVar(value=get_video_ts_delete_source_config())

        self.out_dir_var = tk.StringVar(value=str(get_video_download_dir_config()))
        self.no_playlist_var = tk.BooleanVar(value=get_video_no_playlist_config())
        self.cookies_var = tk.StringVar(value=get_video_cookies_browser_config())
        try:
            self._cookies_migrate_msgs = migrate_video_cookies_store()
        except Exception as e:  # never block the dialog
            self._cookies_migrate_msgs = [f"迁移 Cookies 文件失败：{e}"]
        self._cookies_combo = None
        self._cookies: Optional[CookiesStoreFrame] = None
        self.tool_var = tk.StringVar(value="正在检测 yt-dlp / ffmpeg…")

        self._build()
        for m in self._cookies_migrate_msgs:
            self._log(m)
        self._start_polling()
        self._probe_tools_async()

    def _on_first_shown(self) -> None:
        if not self.url_text.get("1.0", "end-1c").strip():
            self._prefill_from_clipboard()

    # ------------------------------------------------------------ UI
    def _build(self) -> None:
        app = self.app
        pad = {"padx": 10, "pady": (8, 0)}
        root = ttk.Frame(self)
        root.pack(fill=tk.BOTH, expand=True, padx=6, pady=(2, 8))

        url_outer, url_fr = app._make_section(root, "视频链接（每行一个，按顺序下载）")
        url_outer.pack(fill=tk.X, **pad)
        txt_fr = ttk.Frame(url_fr, style="Card.TFrame")
        txt_fr.pack(fill=tk.X)
        self.url_text = tk.Text(txt_fr, height=3, wrap=tk.NONE, undo=True)
        app.style_text_widget(self.url_text)
        self.url_text.pack(side=tk.LEFT, fill=tk.X, expand=True)
        url_btns = ttk.Frame(txt_fr, style="Card.TFrame")
        url_btns.pack(side=tk.LEFT, fill=tk.Y, padx=(8, 0))
        ttk.Button(url_btns, text="粘贴", command=self._paste).pack(fill=tk.X, pady=(0, 4))
        ttk.Button(url_btns, text="清空", command=self._clear_urls).pack(fill=tk.X)

        opt_outer, opt_fr = app._make_section(root, "选项")
        opt_outer.pack(fill=tk.X, **pad)
        row1 = ttk.Frame(opt_fr, style="Card.TFrame")
        row1.pack(fill=tk.X)
        ttk.Label(row1, text="保存到：", style="Card.TLabel").pack(side=tk.LEFT)
        ttk.Entry(row1, textvariable=self.out_dir_var).pack(
            side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 4)
        )
        ttk.Button(row1, text="选择文件夹…", command=self._choose_dir).pack(side=tk.LEFT, padx=2)
        ttk.Button(row1, text="打开文件夹", command=self._open_dir).pack(side=tk.LEFT, padx=2)
        row2 = ttk.Frame(opt_fr, style="Card.TFrame")
        row2.pack(fill=tk.X, pady=(6, 0))
        ttk.Checkbutton(
            row2,
            text="只下载单个视频（--no-playlist）",
            variable=self.no_playlist_var,
            command=lambda: set_video_no_playlist_config(bool(self.no_playlist_var.get())),
        ).pack(side=tk.LEFT)
        ttk.Label(row2, text="没有 Cookies 文件时读取浏览器：", style="Card.TLabel").pack(
            side=tk.LEFT, padx=(16, 0)
        )
        combo = ttk.Combobox(
            row2,
            textvariable=self.cookies_var,
            values=list(self._vd.COOKIE_BROWSERS),
            width=10,
            state="readonly",
        )
        combo.pack(side=tk.LEFT)
        self._cookies_combo = combo
        combo.bind(
            "<<ComboboxSelected>>",
            lambda e: set_video_cookies_browser_config(self.cookies_var.get()),
        )
        row3 = ttk.Frame(opt_fr, style="Card.TFrame")
        row3.pack(fill=tk.X, pady=(6, 0))
        ttk.Label(row3, textvariable=self.tool_var, style="Muted.TLabel").pack(
            side=tk.LEFT, fill=tk.X, expand=True
        )
        self._install_btn = ttk.Button(
            row3, text="安装 yt-dlp", command=lambda: self._pip_ytdlp(upgrade=False)
        )
        self._update_btn = ttk.Button(
            row3, text="更新 yt-dlp", command=lambda: self._pip_ytdlp(upgrade=True)
        )
        self._update_btn.pack(side=tk.RIGHT, padx=2)

        ck_outer, ck_fr, self._cookies_title_var, self._set_cookies_expanded = app._make_collapsible_section(
            root, "Cookies 管理（登录后才能下载的视频）", expanded=False
        )
        ck_outer.pack(fill=tk.X, **pad)
        rowg = ttk.Frame(ck_fr, style="Card.TFrame")
        rowg.pack(fill=tk.X, pady=(0, 6))
        ttk.Label(rowg, text="获取 Cookies：", style="Card.TLabel").pack(side=tk.LEFT)
        self.grab_site_var = tk.StringVar(value="YouTube")
        ttk.Combobox(
            rowg, textvariable=self.grab_site_var, values=("YouTube", "X", "其他 URL"), state="readonly", width=9
        ).pack(side=tk.LEFT, padx=(0, 4))
        self.grab_url_var = tk.StringVar(value="")
        ttk.Entry(rowg, textvariable=self.grab_url_var, width=26).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(rowg, text="打开 Edge 登录…", command=self._grab_login).pack(side=tk.LEFT, padx=2)
        ttk.Button(rowg, text="导出 Cookies", command=self._grab_export).pack(side=tk.LEFT, padx=2)
        ttk.Button(rowg, text="直接刷新", command=self._grab_refresh).pack(side=tk.LEFT, padx=2)
        ttk.Button(rowg, text="检测", command=self._grab_verify).pack(side=tk.LEFT, padx=2)
        self._cookies = CookiesStoreFrame(ck_fr, app, log=self._log, hint=self._cookies_hint, height=3)
        self._cookies.pack(fill=tk.X)

        ts_outer, ts_fr = app._make_section(root, "TS 转 MP4（可把 .ts 或文件夹拖到本标签页）")
        ts_outer.pack(fill=tk.X, **pad)
        ts_row = ttk.Frame(ts_fr, style="Card.TFrame")
        ts_row.pack(fill=tk.X)
        self.ts_list = tk.Listbox(ts_row, height=3, selectmode=tk.EXTENDED, exportselection=False)
        app.style_listbox(self.ts_list)
        ts_scroll = ttk.Scrollbar(ts_row, orient=tk.VERTICAL, command=self.ts_list.yview)
        self.ts_list.configure(yscrollcommand=ts_scroll.set)
        self.ts_list.pack(side=tk.LEFT, fill=tk.X, expand=True)
        ts_scroll.pack(side=tk.LEFT, fill=tk.Y)
        ts_btns = ttk.Frame(ts_row, style="Card.TFrame")
        ts_btns.pack(side=tk.LEFT, fill=tk.Y, padx=(8, 0))
        self._ts_add_btn = ttk.Button(ts_btns, text="添加 TS…", command=self._add_ts_files)
        self._ts_add_btn.pack(fill=tk.X, pady=(0, 4))
        self._ts_clear_btn = ttk.Button(ts_btns, text="清空", command=self._clear_ts_files)
        self._ts_clear_btn.pack(fill=tk.X)
        ts_opt = ttk.Frame(ts_fr, style="Card.TFrame")
        ts_opt.pack(fill=tk.X, pady=(6, 0))
        ttk.Checkbutton(
            ts_opt,
            text="多个 TS 合并为一个 MP4",
            variable=self.merge_ts_var,
        ).pack(side=tk.LEFT)
        ttk.Checkbutton(
            ts_opt,
            text="转换成功后自动删除源文件",
            variable=self.delete_ts_var,
            command=self._on_delete_ts_toggle,
        ).pack(side=tk.LEFT, padx=(16, 0))
        self._ts_convert_btn = ttk.Button(
            ts_opt, text="开始转换", command=self._start_ts_convert, style="Primary.TButton"
        )
        self._ts_convert_btn.pack(side=tk.RIGHT)

        run_outer, run_fr = app._make_section(root, "下载", export=True)
        run_outer.pack(fill=tk.BOTH, expand=True, **pad)
        brow = ttk.Frame(run_fr, style="Card.TFrame")
        brow.pack(fill=tk.X, pady=(0, 6))
        self._download_btn = ttk.Button(
            brow, text="开始下载", command=self._start_download, style="Primary.TButton"
        )
        self._download_btn.pack(side=tk.LEFT, padx=(0, 6))
        self._cancel_btn = ttk.Button(
            brow, text="取消", command=self._cancel, state=tk.DISABLED
        )
        self._cancel_btn.pack(side=tk.LEFT, padx=4)
        self._make_progress(run_fr)
        self._make_log(run_fr)

    # ------------------------------------------------------------ helpers
    def drop_targets(self) -> list:
        """Widgets that should accept dropped .ts files / folders."""
        return [w for w in (self, getattr(self, "ts_list", None)) if w is not None]

    def add_dropped(self, paths: Sequence[Path]) -> int:
        """Add dropped .ts files / top-level .ts in folders. Returns how many were found."""
        import ts_convert as tc

        found = tc.collect_ts_files(paths)
        if found:
            self._add_ts_paths(found)
        return len(found)

    def _refresh_ts_list(self) -> None:
        self.ts_list.delete(0, tk.END)
        for p in self._ts_files:
            self.ts_list.insert(tk.END, str(p))

    def _add_ts_paths(self, paths: Sequence[Path]) -> None:
        import ts_convert as tc

        existing = {str(p).lower() for p in self._ts_files}
        added = 0
        for p in paths:
            if not p.is_file() or not tc.is_ts_file(p):
                continue
            key = str(p).lower()
            if key in existing:
                continue
            self._ts_files.append(p)
            existing.add(key)
            added += 1
        self._refresh_ts_list()
        if added:
            self._log(f"已添加 {added} 个 TS 文件")

    def _add_ts_files(self) -> None:
        if self._busy:
            return
        chosen = filedialog.askopenfilenames(
            title="选择要转换为 MP4 的 TS 文件",
            filetypes=[("MPEG-TS", "*.ts"), ("所有文件", "*.*")],
            parent=self,
        )
        if chosen:
            self._add_ts_paths([Path(p) for p in chosen])

    def _clear_ts_files(self) -> None:
        if self._busy:
            return
        self._ts_files.clear()
        self._refresh_ts_list()

    def _on_delete_ts_toggle(self) -> None:
        set_video_ts_delete_source_config(bool(self.delete_ts_var.get()))

    def _remove_ts_path(self, path: Path) -> None:
        key = str(path).lower()
        try:
            rkey = str(Path(path).resolve()).lower()
        except OSError:
            rkey = key
        kept: List[Path] = []
        for p in self._ts_files:
            try:
                pk = str(p.resolve()).lower()
            except OSError:
                pk = str(p).lower()
            if str(p).lower() == key or pk == rkey:
                continue
            kept.append(p)
        if len(kept) != len(self._ts_files):
            self._ts_files = kept
            self._refresh_ts_list()

    def _start_ts_convert(self) -> None:
        if self._busy:
            return
        import ts_convert as tc

        if not self._ts_files:
            messagebox.showwarning("提示", "请先添加要转换的 .ts 文件。", parent=self)
            return
        ffmpeg = self._ffmpeg or tc.find_ffmpeg()
        if not ffmpeg:
            messagebox.showerror("未找到 ffmpeg", tc.missing_ffmpeg_hint(), parent=self)
            return
        self._ffmpeg = ffmpeg
        merge = bool(self.merge_ts_var.get()) and len(self._ts_files) >= 2
        delete_source = set_video_ts_delete_source_config(bool(self.delete_ts_var.get()))
        self._job_kind = "convert"
        self._runner = tc.ConvertRunner(
            list(self._ts_files),
            ffmpeg,
            merge=merge,
            delete_source=delete_source,
            on_event=self._emit,
        )
        n = 1 if merge else len(self._ts_files)
        self.progress_var.set(0.0)
        if merge:
            self.progress_text_var.set(f"准备合并 {len(self._ts_files)} 个 TS…")
            self._log(f"开始合并 {len(self._ts_files)} 个 TS → MP4（输出在第一个文件旁）")
        else:
            self.progress_text_var.set(f"准备转换 {n} 个 TS…")
            self._log(f"开始转换 {n} 个 TS → MP4（输出在源文件旁）")
        self._set_busy(True)
        runner = self._runner

        def worker() -> None:
            try:
                runner.run()
            except Exception as e:
                self._emit(("log", f"转换出错：{e}"))
                self._emit(("finished", 0, n, runner.cancelled))

        threading.Thread(target=worker, daemon=True, name="ts-convert").start()
        self.app._set_status("TS 转 MP4 进行中…")

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self._download_btn.configure(state=tk.DISABLED if busy else tk.NORMAL)
        self._cancel_btn.configure(state=tk.NORMAL if busy else tk.DISABLED)
        st = tk.DISABLED if busy else tk.NORMAL
        self._update_btn.configure(state=st)
        self._install_btn.configure(state=st)
        if getattr(self, "_ts_convert_btn", None) is not None:
            self._ts_convert_btn.configure(state=st)
            self._ts_add_btn.configure(state=st)
            self._ts_clear_btn.configure(state=st)

    def _prefill_from_clipboard(self) -> None:
        clip = self._read_clipboard()
        urls = self._vd.split_urls(clip)
        if urls:
            self.url_text.insert("1.0", "\n".join(urls) + "\n")

    def _paste(self) -> None:
        clip = self._read_clipboard()
        urls = self._vd.split_urls(clip)
        if not urls:
            messagebox.showinfo("提示", "剪贴板里没有 http(s) 链接。", parent=self)
            return
        existing = self._vd.split_urls(self.url_text.get("1.0", tk.END))
        new = [u for u in urls if u not in existing]
        cur = self.url_text.get("1.0", "end-1c")
        prefix = "\n" if cur.strip() and not cur.endswith("\n") else ""
        if new:
            self.url_text.insert(tk.END, prefix + "\n".join(new) + "\n")
        self.url_text.see(tk.END)

    def _clear_urls(self) -> None:
        self.url_text.delete("1.0", tk.END)

    def _current_out_dir(self) -> Path:
        raw = (self.out_dir_var.get() or "").strip()
        return Path(raw).expanduser() if raw else self._vd.default_download_dir()

    def _choose_dir(self) -> None:
        cur = self._current_out_dir()
        chosen = filedialog.askdirectory(
            title="选择视频保存文件夹",
            initialdir=str(cur) if cur.is_dir() else str(Path.home()),
            parent=self,
        )
        if not chosen:
            return
        out = set_video_download_dir_config(chosen)
        self.out_dir_var.set(str(out))

    def _cookies_hint(self, items) -> str:
        vd = self._vd
        sites = "、".join(it.site for it in items) if items else "（暂无）"
        tv = getattr(self, "_cookies_title_var", None)
        if tv is not None:
            tv.set(f"Cookies 管理（登录后才能下载的视频）· 已存：{sites}")
        return (
            f"{vd.COOKIES_AUTO_HINT}（已存：{sites}；位置 {vd.tool_cookies_dir()}，按网站分别保存）。"
            "「打开 Edge 登录…」弹出独立的普通 Edge 窗口，在里面登录后关闭它，再点「导出 Cookies」（推荐，无需扩展；之后可「直接刷新」）；"
            "「导入…」选浏览器扩展导出的 cookies.txt，自动识别网站并移入工具文件夹（同网站覆盖旧文件）。"
            "没有对应网站的文件时使用上面选的浏览器（Chrome/Edge 需先完全关闭浏览器）。"
        )

    # ------------------------------------------------------------ 内置获取 Cookies（专用 Edge 配置 + CDP）
    def _grab_spec(self):
        import cookie_grabber as cg

        choice = self.grab_site_var.get()
        target = {"YouTube": "youtube", "X": "x"}.get(choice) or (self.grab_url_var.get() or "").strip()
        if not target:
            raise cg.CookieGrabError("选择「其他 URL」时，请在右侧输入框填写网站网址。")
        return cg.resolve_site(target)

    def _grab_run(self, name: str, fn) -> None:
        import cookie_grabber as cg

        if getattr(self, "_grab_busy", False):
            self._log("获取 Cookies 正在进行中，请稍候…")
            return
        try:
            spec = self._grab_spec()
        except cg.CookieGrabError as e:
            messagebox.showerror("获取 Cookies", str(e), parent=self)
            return
        self._grab_busy = True

        def log(m: str) -> None:
            self._emit(("log", m))

        def work() -> None:
            try:
                fn(cg, spec, log)
            except cg.CookieGrabError as e:
                log(f"获取 Cookies 失败：{e}")
            except Exception as e:  # noqa: BLE001
                log(f"获取 Cookies 出错：{type(e).__name__}: {e}")
            finally:
                self._grab_busy = False
                self._emit(("cookies_refresh",))

        threading.Thread(target=work, daemon=True, name=name).start()

    def _grab_login(self) -> None:
        def fn(cg, spec, log):
            cg.launch_login(spec, log=log)

        self._grab_run("cookie-login", fn)

    def _grab_export(self) -> None:
        def fn(cg, spec, log):
            log(f"导出 {spec.label} 的 Cookies（无界面读取专用 Edge 配置）…")
            res = self._grab_export_checked(cg, spec, log)
            if res is not None:
                log(res.summary())
                self._grab_verify_after(cg, spec, log)

        self._grab_run("cookie-export", fn)

    def _grab_refresh(self) -> None:
        def fn(cg, spec, log):
            log(f"直接刷新 {spec.label} 的 Cookies（无界面启动专用 Edge）…")
            res = self._grab_export_checked(cg, spec, log)
            if res is not None:
                log(res.summary())
                self._grab_verify_after(cg, spec, log)

        self._grab_run("cookie-refresh", fn)

    @staticmethod
    def _grab_verify_after(cg, spec, log):
        if spec.key != "youtube.com":
            return None
        log("正在用 yt-dlp 检测 YouTube Cookies（年龄限制测试视频，约 10 秒）…")
        v = cg.verify_youtube_cookies()
        log(v.message)
        return v

    def _grab_export_checked(self, cg, spec, log):
        """导出；YouTube 导出失败时检测现有文件，告诉用户是否真的需要重新登录。"""
        try:
            return cg.export_cookies(spec, log=log)
        except cg.CookieGrabError as e:
            if spec.key != "youtube.com":
                raise
            log(f"获取 Cookies 失败：{e}")
            v = self._grab_verify_after(cg, spec, log)
            if v is not None and v.ok:
                log("→ 现有的 YouTube Cookies 文件仍然有效，可以照常下载，暂时不需要重新登录"
                    "（专用 Edge 里的登录会被 Google 自动注销，这不影响已导出的文件；文件失效时下载/检测会提示）。")
            return None

    def _grab_verify(self) -> None:
        def fn(cg, spec, log):
            if spec.key != "youtube.com":
                log("「检测」目前只支持 YouTube。")
                return
            self._grab_verify_after(cg, spec, log)

        self._grab_run("cookie-verify", fn)

    def _open_dir(self) -> None:
        d = self._current_out_dir()
        try:
            d.mkdir(parents=True, exist_ok=True)
            open_folder_in_explorer(d)
        except Exception as e:
            messagebox.showerror("打开失败", str(e), parent=self)

    # ------------------------------------------------------------ tools
    def _probe_tools_async(self) -> None:
        vd = self._vd

        def worker() -> None:
            try:
                info = vd.probe_tools()
            except Exception as e:  # pragma: no cover - defensive
                info = {"ytdlp": None, "ytdlp_version": None, "ffmpeg": None, "error": str(e)}
            self._emit(("tools", info))

        threading.Thread(target=worker, daemon=True, name="ytdlp-probe").start()

    def _apply_tools(self, info: dict) -> None:
        vd = self._vd
        self._ytdlp_base = info.get("ytdlp")  # type: ignore[assignment]
        self._ffmpeg = info.get("ffmpeg")  # type: ignore[assignment]
        self._deno = info.get("deno")  # type: ignore[assignment]
        if self._ytdlp_base:
            how = (
                "PATH"
                if len(self._ytdlp_base) == 1
                else "python -m yt_dlp"
            )
            ver = info.get("ytdlp_version") or "版本未知"
            ytxt = f"yt-dlp {ver}（{how}）"
            self._install_btn.pack_forget()
        else:
            ytxt = "未找到 yt-dlp"
            if not self._install_btn.winfo_manager():
                self._install_btn.pack(side=tk.RIGHT, padx=2)
        ftxt = "ffmpeg ✓" if self._ffmpeg else f"ffmpeg 未找到（{vd.FFMPEG_INSTALL_HINT}）"
        self.tool_var.set(f"{ytxt} · {ftxt}")
        if not self._ytdlp_base:
            self._log("未找到 yt-dlp。点「安装 yt-dlp」可一键 pip install yt-dlp[default]。")
            if not self._busy and not self._asked_install:
                self._asked_install = True
                if messagebox.askyesno(
                    "未找到 yt-dlp",
                    "没有找到 yt-dlp。\n现在用 pip 安装吗？（pip install yt-dlp[default]）",
                    parent=self,
                ):
                    self._pip_ytdlp(upgrade=False)
        if not self._ffmpeg:
            self._log(vd.ffmpeg_missing_message())
        if not self._deno:
            self._log(vd.DENO_MISSING_TIP)

    def _pip_ytdlp(self, upgrade: bool) -> None:
        if self._busy:
            return
        vd = self._vd
        cmd = vd.pip_install_command(upgrade=upgrade)
        self._set_busy(True)
        self._pip_cancel.clear()
        self.progress_text_var.set("正在更新 yt-dlp…" if upgrade else "正在安装 yt-dlp…")
        self._log("> " + subprocess.list2cmdline(cmd))

        def worker() -> None:
            try:
                rc = vd.stream_command(
                    cmd, lambda line: self._emit(("log", line)), self._pip_cancel
                )
            except Exception as e:
                self._emit(("log", f"pip 失败：{e}"))
                rc = -1
            self._emit(("pip_done", rc, upgrade))

        threading.Thread(target=worker, daemon=True, name="ytdlp-pip").start()

    # ------------------------------------------------------------ download
    def _start_download(self) -> None:
        if self._busy:
            return
        vd = self._vd
        urls = vd.split_urls(self.url_text.get("1.0", tk.END))
        if not urls:
            messagebox.showwarning("提示", "请先粘贴视频链接（http/https，每行一个）。", parent=self)
            return
        if not self._ytdlp_base:
            if messagebox.askyesno(
                "未找到 yt-dlp", "没有找到 yt-dlp，现在用 pip 安装吗？", parent=self
            ):
                self._pip_ytdlp(upgrade=False)
            return
        if not self._ffmpeg and not self._ffmpeg_warned:
            self._ffmpeg_warned = True
            if not messagebox.askyesno(
                "未找到 ffmpeg",
                vd.ffmpeg_missing_message() + "\n\n仍然继续下载吗？",
                parent=self,
            ):
                return
        out_dir = self._current_out_dir()
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            messagebox.showerror("目录错误", f"无法创建保存目录：{e}", parent=self)
            return
        set_video_download_dir_config(out_dir)
        set_video_no_playlist_config(bool(self.no_playlist_var.get()))
        cookies = set_video_cookies_browser_config(self.cookies_var.get())

        self._runner = vd.DownloadRunner(
            self._ytdlp_base,
            urls,
            out_dir,
            no_playlist=bool(self.no_playlist_var.get()),
            cookies_browser=cookies,
            ffmpeg_location=vd.ffmpeg_location_arg(self._ffmpeg),
            cookies_dir=vd.tool_cookies_dir(),
            deno_path=vd.deno_runtime_arg(getattr(self, "_deno", None)),
            on_event=self._emit,
        )
        self._last_file = None
        self._job_kind = "download"
        self.progress_var.set(0.0)
        self.progress_text_var.set(f"准备下载 {len(urls)} 个链接…")
        self._set_busy(True)
        self._log(f"开始下载 {len(urls)} 个链接 → {out_dir}")
        runner = self._runner

        def worker() -> None:
            try:
                runner.run()
            except Exception as e:
                self._emit(("log", f"下载出错：{e}"))
                self._emit(("finished", 0, len(urls), runner.cancelled))

        threading.Thread(target=worker, daemon=True, name="ytdlp-download").start()
        self.app._set_status(f"视频下载中（{len(urls)} 个链接）…")

    def _cancel(self) -> None:
        if not self._busy:
            return
        self.progress_text_var.set("正在取消…")
        self._pip_cancel.set()
        runner = self._runner
        if runner is not None:
            # taskkill may block briefly; never block Tk
            threading.Thread(target=runner.cancel, daemon=True, name="ytdlp-cancel").start()

    # ------------------------------------------------------------ events (main thread)
    def _handle_event(self, ev: tuple) -> None:
        kind = ev[0]
        if kind == "log":
            self._log(str(ev[1]))
        elif kind == "cookies_refresh":
            self.app.refresh_cookies_views()
        elif kind == "tools":
            self._apply_tools(ev[1])
        elif kind == "start":
            _, idx, n, url = ev
            self.progress_var.set(0.0)
            self.progress_text_var.set(f"[{idx}/{n}] 正在解析…")
            self._log(f"—— [{idx}/{n}] {url}")
        elif kind == "progress":
            _, idx, n, info = ev
            self.progress_var.set(float(info["percent"]))
            if info.get("text") and self._job_kind == "convert":
                self.progress_text_var.set(f"[{idx}/{n}] {info['text']}")
            else:
                self.progress_text_var.set(f"[{idx}/{n}] {self._vd.format_progress(info)}")
        elif kind == "file":
            self._last_file = str(ev[3])
        elif kind == "item_done":
            _, idx, n, url, rc = ev[:5]
            out = ev[5] if len(ev) > 5 else None
            if rc == 0:
                self.progress_var.set(100.0)
                extra = f" → {out}" if out else ""
                self._log(f"✓ [{idx}/{n}] 完成{extra}")
            elif self._runner is not None and getattr(self._runner, "cancelled", False):
                self._log(f"✗ [{idx}/{n}] 已取消")
            else:
                self._log(f"✗ [{idx}/{n}] 失败（退出码 {rc}）")
        elif kind == "source_deleted":
            self._remove_ts_path(Path(ev[1]))
        elif kind == "finished":
            _, ok, failed, cancelled = ev
            job = self._job_kind or "download"
            self._job_kind = ""
            self._runner = None
            self._set_busy(False)
            verb = "转换" if job == "convert" else "下载"
            if cancelled:
                msg = f"已取消。成功 {ok} 个，未完成 {failed} 个。"
            else:
                msg = f"{verb}结束：成功 {ok} 个，失败 {failed} 个。"
            self.progress_text_var.set(msg)
            self._log(msg)
            prefix = "TS 转 MP4 " if job == "convert" else "视频"
            self.app._set_status(f"{prefix}{msg}")
            if job == "convert":
                self._ts_files = [p for p in self._ts_files if p.is_file()]
                self._refresh_ts_list()
        elif kind == "pip_done":
            _, rc, upgrade = ev
            self._set_busy(False)
            what = "更新" if upgrade else "安装"
            if rc == 0:
                self.progress_text_var.set(f"yt-dlp {what}完成")
                self._log(f"yt-dlp {what}完成，重新检测…")
            else:
                self.progress_text_var.set(f"yt-dlp {what}失败（{rc}）")
                self._log(f"yt-dlp {what}失败（退出码 {rc}）")
            self.tool_var.set("正在检测 yt-dlp / ffmpeg…")
            self._probe_tools_async()

    def _cancel_jobs(self) -> None:
        self._pip_cancel.set()
        runner = self._runner
        if runner is not None:
            threading.Thread(target=runner.cancel, daemon=True, name="ytdlp-cancel").start()


# Backwards-compatible name (was a Toplevel window before the tabbed UI).
VideoDownloadDialog = VideoDownloadPanel


# ---------------------------------------------------------------- gallery download (gallery-dl)


def get_gallery_download_dir_config() -> Path:
    """Return persisted ``gallery_download_dir`` (default %USERPROFILE%\\Downloads)."""
    import video_dl

    raw = load_config().get("gallery_download_dir")
    if isinstance(raw, str) and raw.strip():
        try:
            return Path(raw).expanduser()
        except Exception:
            pass
    return video_dl.default_download_dir()


def set_gallery_download_dir_config(path: Union[str, Path]) -> Path:
    """Persist ``gallery_download_dir`` in config.json."""
    out = Path(path).expanduser()
    data = load_config()
    data["gallery_download_dir"] = str(out)
    save_config(data)
    return out


def get_gallery_convert_webp_config() -> bool:
    """Return persisted ``gallery_convert_webp`` (default True)."""
    raw = load_config().get("gallery_convert_webp")
    if raw is None:
        return True
    return bool(raw)


def set_gallery_convert_webp_config(value: bool) -> bool:
    flag = bool(value)
    data = load_config()
    data["gallery_convert_webp"] = flag
    save_config(data)
    return flag


def get_gallery_cookies_browser_config() -> str:
    """Reuse video cookies-browser preference (无/chrome/edge/firefox)."""
    return get_video_cookies_browser_config()


class GalleryDownloadPanel(ToolPanel):
    """「图集下载」标签页：粘贴 E-Hentai/ExHentai 等链接 → gallery-dl 顺序下载。

    后台线程只往 ``self._events`` 放元组；Tk 只在主线程经 ``after()`` 轮询处理。
    """

    TAB_TITLE = "图集下载"

    def __init__(self, master, app: "App") -> None:
        super().__init__(master, app)
        import gallery_fetch
        import video_dl

        self._gf = gallery_fetch
        self._vd = video_dl
        self._pip_cancel = threading.Event()
        self._gdl_base: Optional[List[str]] = None
        self._asked_install = False
        self._last_file: Optional[str] = None
        self._converted_n = 0

        self.out_dir_var = tk.StringVar(value=str(get_gallery_download_dir_config()))
        self.convert_webp_var = tk.BooleanVar(value=get_gallery_convert_webp_config())
        self.cookies_var = tk.StringVar(value=get_gallery_cookies_browser_config())
        self._cookies: Optional[CookiesStoreFrame] = None
        self.tool_var = tk.StringVar(value="正在检测 gallery-dl…")

        self._build()
        self._start_polling()
        self._probe_tools_async()

    def _on_first_shown(self) -> None:
        if not self.url_text.get("1.0", "end-1c").strip():
            self._prefill_from_clipboard()

    def _build(self) -> None:
        app = self.app
        pad = {"padx": 10, "pady": (8, 0)}
        root = ttk.Frame(self)
        root.pack(fill=tk.BOTH, expand=True, padx=6, pady=(2, 8))

        url_outer, url_fr = app._make_section(root, "图集链接（每行一个，按顺序下载）")
        url_outer.pack(fill=tk.X, **pad)
        txt_fr = ttk.Frame(url_fr, style="Card.TFrame")
        txt_fr.pack(fill=tk.X)
        self.url_text = tk.Text(txt_fr, height=3, wrap=tk.NONE, undo=True)
        app.style_text_widget(self.url_text)
        self.url_text.pack(side=tk.LEFT, fill=tk.X, expand=True)
        url_btns = ttk.Frame(txt_fr, style="Card.TFrame")
        url_btns.pack(side=tk.LEFT, fill=tk.Y, padx=(8, 0))
        ttk.Button(url_btns, text="粘贴", command=self._paste).pack(fill=tk.X, pady=(0, 4))
        ttk.Button(url_btns, text="清空", command=self._clear_urls).pack(fill=tk.X)

        opt_outer, opt_fr = app._make_section(root, "选项")
        opt_outer.pack(fill=tk.X, **pad)
        row1 = ttk.Frame(opt_fr, style="Card.TFrame")
        row1.pack(fill=tk.X)
        ttk.Label(row1, text="保存到：", style="Card.TLabel").pack(side=tk.LEFT)
        ttk.Entry(row1, textvariable=self.out_dir_var).pack(
            side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 4)
        )
        ttk.Button(row1, text="选择文件夹…", command=self._choose_dir).pack(side=tk.LEFT, padx=2)
        ttk.Button(row1, text="打开文件夹", command=self._open_dir).pack(side=tk.LEFT, padx=2)
        row2 = ttk.Frame(opt_fr, style="Card.TFrame")
        row2.pack(fill=tk.X, pady=(6, 0))
        ttk.Checkbutton(
            row2,
            text="边下边把 webp 转成 jpg（并删除 webp）",
            variable=self.convert_webp_var,
            command=lambda: set_gallery_convert_webp_config(bool(self.convert_webp_var.get())),
        ).pack(side=tk.LEFT)
        ttk.Label(row2, text="没有 Cookies 文件时读取浏览器：", style="Card.TLabel").pack(
            side=tk.LEFT, padx=(16, 0)
        )
        combo = ttk.Combobox(
            row2,
            textvariable=self.cookies_var,
            values=list(self._vd.COOKIE_BROWSERS),
            width=10,
            state="readonly",
        )
        combo.pack(side=tk.LEFT)
        combo.bind(
            "<<ComboboxSelected>>",
            lambda e: set_video_cookies_browser_config(self.cookies_var.get()),
        )
        row3 = ttk.Frame(opt_fr, style="Card.TFrame")
        row3.pack(fill=tk.X, pady=(6, 0))
        ttk.Label(row3, textvariable=self.tool_var, style="Muted.TLabel").pack(
            side=tk.LEFT, fill=tk.X, expand=True
        )
        self._install_btn = ttk.Button(
            row3, text="安装 gallery-dl", command=lambda: self._pip_gdl(upgrade=False)
        )
        self._update_btn = ttk.Button(
            row3, text="更新 gallery-dl", command=lambda: self._pip_gdl(upgrade=True)
        )
        self._update_btn.pack(side=tk.RIGHT, padx=2)

        ck_outer, ck_fr, self._cookies_title_var, self._set_cookies_expanded = app._make_collapsible_section(
            root, "Cookies（原图需要登录；与「视频下载」共用）", expanded=False
        )
        ck_outer.pack(fill=tk.X, **pad)
        self._cookies = CookiesStoreFrame(ck_fr, app, log=self._log, hint=self._cookies_hint, height=2)
        self._cookies.pack(fill=tk.X)

        run_outer, run_fr = app._make_section(root, "下载", export=True)
        run_outer.pack(fill=tk.BOTH, expand=True, **pad)
        brow = ttk.Frame(run_fr, style="Card.TFrame")
        brow.pack(fill=tk.X, pady=(0, 6))
        self._download_btn = ttk.Button(
            brow, text="开始下载", command=self._start_download, style="Primary.TButton"
        )
        self._download_btn.pack(side=tk.LEFT, padx=(0, 6))
        self._cancel_btn = ttk.Button(
            brow, text="取消", command=self._cancel, state=tk.DISABLED
        )
        self._cancel_btn.pack(side=tk.LEFT, padx=4)
        self._make_progress(run_fr)
        self._make_log(run_fr)

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self._download_btn.configure(state=tk.DISABLED if busy else tk.NORMAL)
        self._cancel_btn.configure(state=tk.NORMAL if busy else tk.DISABLED)
        st = tk.DISABLED if busy else tk.NORMAL
        self._update_btn.configure(state=st)
        self._install_btn.configure(state=st)

    def _prefill_from_clipboard(self) -> None:
        clip = self._read_clipboard()
        urls = self._gf.split_urls(clip)
        if urls:
            self.url_text.insert("1.0", "\n".join(urls) + "\n")

    def _paste(self) -> None:
        clip = self._read_clipboard()
        urls = self._gf.split_urls(clip)
        if not urls:
            messagebox.showinfo("提示", "剪贴板里没有 http(s) 链接。", parent=self)
            return
        existing = self._gf.split_urls(self.url_text.get("1.0", tk.END))
        new = [u for u in urls if u not in existing]
        cur = self.url_text.get("1.0", "end-1c")
        prefix = "\n" if cur.strip() and not cur.endswith("\n") else ""
        if new:
            self.url_text.insert(tk.END, prefix + "\n".join(new) + "\n")
        self.url_text.see(tk.END)

    def _clear_urls(self) -> None:
        self.url_text.delete("1.0", tk.END)

    def _current_out_dir(self) -> Path:
        raw = (self.out_dir_var.get() or "").strip()
        return Path(raw).expanduser() if raw else self._gf.default_download_dir()

    def _choose_dir(self) -> None:
        cur = self._current_out_dir()
        chosen = filedialog.askdirectory(
            title="选择图集保存文件夹",
            initialdir=str(cur) if cur.is_dir() else str(Path.home()),
            parent=self,
        )
        if not chosen:
            return
        out = set_gallery_download_dir_config(chosen)
        self.out_dir_var.set(str(out))

    def _cookies_hint(self, items) -> str:
        vd = self._vd
        sites = "、".join(it.site for it in items) if items else "（暂无）"
        tv = getattr(self, "_cookies_title_var", None)
        if tv is not None:
            has_eh = any("hentai" in it.site for it in items)
            tag = "已有 E 站 Cookies ✓" if has_eh else "未导入 E 站 Cookies（只能下预览图）"
            tv.set(f"Cookies（原图需要登录；与「视频下载」共用）· {tag}")
        return (
            f"原图需要登录：导入 e-hentai.org / exhentai.org 的 Cookies（与「视频下载」共用 "
            f"{vd.tool_cookies_dir()}）。未登录时多为预览 webp，可勾选上方自动转 jpg。"
            f"已存：{sites}。"
        )

    def _open_dir(self) -> None:
        d = self._current_out_dir()
        try:
            d.mkdir(parents=True, exist_ok=True)
            open_folder_in_explorer(d)
        except Exception as e:
            messagebox.showerror("打开失败", str(e), parent=self)

    def _probe_tools_async(self) -> None:
        gf = self._gf

        def worker() -> None:
            try:
                info = gf.probe_tools()
            except Exception as e:  # pragma: no cover
                info = {"gallery_dl": None, "gallery_dl_version": None, "error": str(e)}
            self._emit(("tools", info))

        threading.Thread(target=worker, daemon=True, name="gdl-probe").start()

    def _apply_tools(self, info: dict) -> None:
        self._gdl_base = info.get("gallery_dl")  # type: ignore[assignment]
        if self._gdl_base:
            how = "PATH" if len(self._gdl_base) == 1 else "python -m gallery_dl"
            ver = info.get("gallery_dl_version") or "版本未知"
            self.tool_var.set(f"gallery-dl {ver}（{how}）")
            self._install_btn.pack_forget()
        else:
            self.tool_var.set("未找到 gallery-dl")
            if not self._install_btn.winfo_manager():
                self._install_btn.pack(side=tk.RIGHT, padx=2)
            self._log("未找到 gallery-dl。点「安装 gallery-dl」可一键 pip install gallery-dl。")
            if not self._busy and not self._asked_install:
                self._asked_install = True
                if messagebox.askyesno(
                    "未找到 gallery-dl",
                    "没有找到 gallery-dl。\n现在用 pip 安装吗？（pip install gallery-dl）",
                    parent=self,
                ):
                    self._pip_gdl(upgrade=False)

    def _pip_gdl(self, upgrade: bool) -> None:
        if self._busy:
            return
        gf = self._gf
        cmd = gf.pip_install_command(upgrade=upgrade)
        self._set_busy(True)
        self._pip_cancel.clear()
        self.progress_text_var.set("正在更新 gallery-dl…" if upgrade else "正在安装 gallery-dl…")
        self._log("> " + subprocess.list2cmdline(cmd))

        def worker() -> None:
            try:
                rc = gf.stream_command(
                    cmd, lambda line: self._emit(("log", line)), self._pip_cancel
                )
            except Exception as e:
                self._emit(("log", f"pip 失败：{e}"))
                rc = -1
            self._emit(("pip_done", rc, upgrade))

        threading.Thread(target=worker, daemon=True, name="gdl-pip").start()

    def _start_download(self) -> None:
        if self._busy:
            return
        gf = self._gf
        urls = gf.split_urls(self.url_text.get("1.0", tk.END))
        if not urls:
            messagebox.showwarning("提示", "请先粘贴图集链接（http/https，每行一个）。", parent=self)
            return
        if not self._gdl_base:
            if messagebox.askyesno(
                "未找到 gallery-dl", "没有找到 gallery-dl，现在用 pip 安装吗？", parent=self
            ):
                self._pip_gdl(upgrade=False)
            return
        out_dir = self._current_out_dir()
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            messagebox.showerror("目录错误", f"无法创建保存目录：{e}", parent=self)
            return
        set_gallery_download_dir_config(out_dir)
        set_gallery_convert_webp_config(bool(self.convert_webp_var.get()))
        cookies = set_video_cookies_browser_config(self.cookies_var.get())

        self._runner = gf.DownloadRunner(
            self._gdl_base,
            urls,
            out_dir,
            cookies_browser=cookies,
            cookies_dir=self._vd.tool_cookies_dir(),
            convert_webp=bool(self.convert_webp_var.get()),
            on_event=self._emit,
        )
        self._last_file = None
        self._converted_n = 0
        self.progress_var.set(0.0)
        self.progress_text_var.set(f"准备下载 {len(urls)} 个图集…")
        self._set_busy(True)
        self._log(f"开始下载 {len(urls)} 个图集 → {out_dir}")
        runner = self._runner

        def worker() -> None:
            try:
                runner.run()
            except Exception as e:
                self._emit(("log", f"下载出错：{e}"))
                self._emit(("finished", 0, len(urls), runner.cancelled))

        threading.Thread(target=worker, daemon=True, name="gdl-download").start()
        self.app._set_status(f"图集下载中（{len(urls)} 个链接）…")

    def _cancel(self) -> None:
        if not self._busy:
            return
        self.progress_text_var.set("正在取消…")
        self._pip_cancel.set()
        runner = self._runner
        if runner is not None:
            threading.Thread(target=runner.cancel, daemon=True, name="gdl-cancel").start()

    def _handle_event(self, ev: tuple) -> None:
        kind = ev[0]
        if kind == "log":
            self._log(str(ev[1]))
        elif kind == "tools":
            self._apply_tools(ev[1])
        elif kind == "start":
            _, idx, n, url = ev
            self.progress_var.set(0.0)
            self.progress_text_var.set(f"[{idx}/{n}] 正在解析…")
            self._log(f"—— [{idx}/{n}] {url}")
        elif kind == "progress":
            _, idx, n, info = ev
            self.progress_var.set(float(info.get("percent") or 0.0))
            self.progress_text_var.set(f"[{idx}/{n}] {self._gf.format_progress(info)}")
        elif kind == "file":
            self._last_file = str(ev[3])
            name = Path(str(ev[3])).name
            self.progress_text_var.set(f"[{ev[1]}/{ev[2]}] {name}")
        elif kind == "converted":
            self._converted_n += 1
            if self._converted_n == 1 or self._converted_n % 20 == 0:
                self._log(f"已转换 {self._converted_n} 张 webp→jpg（最新：{Path(str(ev[3])).name}）")
        elif kind == "item_done":
            _, idx, n, url, rc = ev
            if rc == 0:
                self.progress_var.set(100.0)
                self._log(f"✓ [{idx}/{n}] 完成")
            elif self._runner is not None and self._runner.cancelled:
                self._log(f"✗ [{idx}/{n}] 已取消")
            else:
                self._log(f"✗ [{idx}/{n}] 失败（退出码 {rc}）")
        elif kind == "finished":
            _, ok, failed, cancelled = ev
            self._runner = None
            self._set_busy(False)
            extra = f"；已转 jpg {self._converted_n} 张" if self._converted_n else ""
            if cancelled:
                msg = f"已取消。成功 {ok} 个，未完成 {failed} 个{extra}。"
            else:
                msg = f"下载结束：成功 {ok} 个，失败 {failed} 个{extra}。"
            self.progress_text_var.set(msg)
            self._log(msg)
            self.app._set_status(f"图集{msg}")
            self.app.refresh_cookies_views()
        elif kind == "pip_done":
            _, rc, upgrade = ev
            self._set_busy(False)
            what = "更新" if upgrade else "安装"
            if rc == 0:
                self.progress_text_var.set(f"gallery-dl {what}完成")
                self._log(f"gallery-dl {what}完成，重新检测…")
            else:
                self.progress_text_var.set(f"gallery-dl {what}失败（{rc}）")
                self._log(f"gallery-dl {what}失败（退出码 {rc}）")
            self.tool_var.set("正在检测 gallery-dl…")
            self._probe_tools_async()

    def _cancel_jobs(self) -> None:
        self._pip_cancel.set()
        runner = self._runner
        if runner is not None:
            threading.Thread(target=runner.cancel, daemon=True, name="gdl-cancel").start()


GalleryDownloadDialog = GalleryDownloadPanel


# ---------------------------------------------------------------- video compress


def get_video_compress_encoder_config() -> str:
    import video_compress as vc

    raw = load_config().get("video_compress_encoder")
    return vc.normalize_encoder_choice(raw if isinstance(raw, str) else None)


def set_video_compress_encoder_config(value: str) -> str:
    import video_compress as vc

    key = vc.normalize_encoder_choice(value)
    data = load_config()
    data["video_compress_encoder"] = key
    save_config(data)
    return key


def get_video_compress_quality_config() -> str:
    import video_compress as vc

    raw = load_config().get("video_compress_quality")
    return vc.normalize_quality_choice(raw if isinstance(raw, str) else None)


def set_video_compress_quality_config(value: str) -> str:
    import video_compress as vc

    key = vc.normalize_quality_choice(value)
    data = load_config()
    data["video_compress_quality"] = key
    save_config(data)
    return key


def get_video_compress_cq_config() -> int:
    import video_compress as vc

    raw = load_config().get("video_compress_cq")
    return vc.clamp_cq(raw if raw is not None else vc.quality_cq(get_video_compress_quality_config()))


def set_video_compress_cq_config(value) -> int:
    import video_compress as vc

    flag = vc.clamp_cq(value)
    data = load_config()
    data["video_compress_cq"] = flag
    save_config(data)
    return flag


def get_video_compress_delete_source_config() -> bool:
    """Return persisted ``video_compress_delete_source`` (default False)."""
    raw = load_config().get("video_compress_delete_source")
    if raw is None:
        return False
    if isinstance(raw, str):
        return raw.strip().lower() in ("1", "true", "yes", "on")
    return bool(raw)


def set_video_compress_delete_source_config(value: bool) -> bool:
    flag = bool(value)
    data = load_config()
    data["video_compress_delete_source"] = flag
    save_config(data)
    return flag


def get_video_compress_skip_if_not_smaller_config() -> bool:
    """Return persisted ``video_compress_skip_if_not_smaller`` (default True)."""
    raw = load_config().get("video_compress_skip_if_not_smaller")
    if raw is None:
        return True
    if isinstance(raw, str):
        return raw.strip().lower() in ("1", "true", "yes", "on")
    return bool(raw)


def set_video_compress_skip_if_not_smaller_config(value: bool) -> bool:
    flag = bool(value)
    data = load_config()
    data["video_compress_skip_if_not_smaller"] = flag
    save_config(data)
    return flag


class VideoCompressPanel(ToolPanel):
    """「视频压缩」标签页：NVENC 视觉无损压缩大体积成片（如 Topaz 4K 导出）。

    后台线程只往 ``self._events`` 放元组；Tk 只在主线程经 ``after()`` 轮询处理。
    """

    TAB_TITLE = "视频压缩"
    ENCODER_LABELS = (
        ("hevc", "H.265（兼容较好，推荐）"),
        ("av1", "AV1（体积更小，部分老设备可能无法播放）"),
    )
    QUALITY_LABELS = (
        ("extreme", "极高画质"),
        ("high", "高画质·推荐"),
        ("balanced", "均衡"),
        ("custom", "自定义"),
    )

    def __init__(self, master, app: "App") -> None:
        super().__init__(master, app)
        import video_compress as vc

        self._vc = vc
        self._tools: dict = {}
        self._files: List[Path] = []

        self.encoder_var = tk.StringVar(value=get_video_compress_encoder_config())
        self.quality_var = tk.StringVar(value=get_video_compress_quality_config())
        self.cq_var = tk.IntVar(value=get_video_compress_cq_config())
        self.delete_source_var = tk.BooleanVar(value=get_video_compress_delete_source_config())
        self.skip_var = tk.BooleanVar(value=get_video_compress_skip_if_not_smaller_config())
        self.tool_var = tk.StringVar(value="正在检测 ffmpeg / 硬件编码器…")

        self._build()
        self._sync_cq_state()
        self._start_polling()
        self._probe_tools_async()

    def drop_targets(self) -> list:
        """Widgets that should accept dropped video files / folders."""
        return [w for w in (self, getattr(self, "file_list", None)) if w is not None]

    def add_dropped(self, paths: Sequence[Path]) -> int:
        """Add dropped files / folders (top-level videos of a folder). Returns #videos found."""
        found = self._vc.collect_video_files(paths)
        if found:
            self._add_paths(found)
        return len(found)

    def _build(self) -> None:
        app = self.app
        vc = self._vc
        pad = {"padx": 10, "pady": (8, 0)}
        root = ttk.Frame(self)
        root.pack(fill=tk.BOTH, expand=True, padx=6, pady=(2, 8))

        files_outer, files_fr = app._make_section(root, "视频文件（按顺序压缩；可把视频或文件夹拖到这里）")
        files_outer.pack(fill=tk.X, **pad)
        list_row = ttk.Frame(files_fr, style="Card.TFrame")
        list_row.pack(fill=tk.X)
        self.file_list = tk.Listbox(list_row, height=6, selectmode=tk.EXTENDED, exportselection=False)
        app.style_listbox(self.file_list)
        scroll = ttk.Scrollbar(list_row, orient=tk.VERTICAL, command=self.file_list.yview)
        self.file_list.configure(yscrollcommand=scroll.set)
        self.file_list.pack(side=tk.LEFT, fill=tk.X, expand=True)
        scroll.pack(side=tk.LEFT, fill=tk.Y)
        btns = ttk.Frame(list_row, style="Card.TFrame")
        btns.pack(side=tk.LEFT, fill=tk.Y, padx=(8, 0))
        ttk.Button(btns, text="添加文件…", command=self._add_files).pack(fill=tk.X, pady=(0, 4))
        ttk.Button(btns, text="添加文件夹…", command=self._add_folder).pack(fill=tk.X, pady=(0, 4))
        ttk.Button(btns, text="移除选中", command=self._remove_selected).pack(fill=tk.X, pady=(0, 4))
        ttk.Button(btns, text="清空", command=self._clear_files).pack(fill=tk.X)

        opt_outer, opt_fr = app._make_section(root, "选项")
        opt_outer.pack(fill=tk.X, **pad)

        row1 = ttk.Frame(opt_fr, style="Card.TFrame")
        row1.pack(fill=tk.X)
        ttk.Label(row1, text="编码器：", style="Card.TLabel").pack(side=tk.LEFT)
        enc_values = [lab for _k, lab in self.ENCODER_LABELS]
        self._encoder_combo = ttk.Combobox(row1, values=enc_values, width=36, state="readonly")
        self._encoder_combo.pack(side=tk.LEFT)
        self._encoder_combo.set(dict(self.ENCODER_LABELS).get(self.encoder_var.get(), enc_values[0]))
        self._encoder_combo.bind("<<ComboboxSelected>>", self._on_encoder_change)

        ttk.Label(row1, text="画质：", style="Card.TLabel").pack(side=tk.LEFT, padx=(16, 0))
        q_values = [lab for _k, lab in self.QUALITY_LABELS]
        self._quality_combo = ttk.Combobox(row1, values=q_values, width=14, state="readonly")
        self._quality_combo.pack(side=tk.LEFT)
        self._quality_combo.set(dict(self.QUALITY_LABELS).get(self.quality_var.get(), q_values[1]))
        self._quality_combo.bind("<<ComboboxSelected>>", self._on_quality_change)

        ttk.Label(row1, text="CQ：", style="Card.TLabel").pack(side=tk.LEFT, padx=(16, 0))
        self._cq_spin = ttk.Spinbox(
            row1,
            from_=vc.MIN_CQ,
            to=vc.MAX_CQ,
            increment=1,
            width=5,
            textvariable=self.cq_var,
            command=self._on_cq_change,
        )
        self._cq_spin.pack(side=tk.LEFT)
        self._cq_spin.bind("<FocusOut>", self._on_cq_change)
        self._cq_spin.bind("<Return>", self._on_cq_change)

        row2 = ttk.Frame(opt_fr, style="Card.TFrame")
        row2.pack(fill=tk.X, pady=(6, 0))
        ttk.Checkbutton(
            row2,
            text="压缩成功后删除原文件",
            variable=self.delete_source_var,
            command=self._on_delete_toggle,
        ).pack(side=tk.LEFT)
        ttk.Checkbutton(
            row2,
            text="压缩后未变小则保留原文件",
            variable=self.skip_var,
            command=self._on_skip_toggle,
        ).pack(side=tk.LEFT, padx=(16, 0))

        row3 = ttk.Frame(opt_fr, style="Card.TFrame")
        row3.pack(fill=tk.X, pady=(6, 0))
        ttk.Label(row3, textvariable=self.tool_var, style="Muted.TLabel", wraplength=760, justify=tk.LEFT).pack(
            side=tk.LEFT, fill=tk.X, expand=True
        )

        run_outer, run_fr = app._make_section(root, "压缩", export=True)
        run_outer.pack(fill=tk.BOTH, expand=True, **pad)
        brow = ttk.Frame(run_fr, style="Card.TFrame")
        brow.pack(fill=tk.X, pady=(0, 6))
        self._start_btn = ttk.Button(brow, text="开始压缩", command=self._start, style="Primary.TButton")
        self._start_btn.pack(side=tk.LEFT, padx=(0, 6))
        self._cancel_btn = ttk.Button(brow, text="取消", command=self._cancel, state=tk.DISABLED)
        self._cancel_btn.pack(side=tk.LEFT, padx=4)
        self._open_dir_btn = ttk.Button(brow, text="打开所在文件夹", command=self._open_dir)
        self._open_dir_btn.pack(side=tk.LEFT, padx=4)
        self._make_progress(run_fr)
        self._make_log(run_fr)

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self._start_btn.configure(state=tk.DISABLED if busy else tk.NORMAL)
        self._cancel_btn.configure(state=tk.NORMAL if busy else tk.DISABLED)
        st = tk.DISABLED if busy else "readonly"
        try:
            self._encoder_combo.configure(state=st)
            self._quality_combo.configure(state=st)
        except tk.TclError:
            pass
        self._sync_cq_state()

    def _refresh_file_list(self) -> None:
        self.file_list.delete(0, tk.END)
        for p in self._files:
            self.file_list.insert(tk.END, str(p))

    def _add_paths(self, paths: Sequence[Path]) -> None:
        existing = {str(p).lower() for p in self._files}
        added = 0
        for p in paths:
            if not p.is_file() or not self._vc.is_video_file(p):
                continue
            key = str(p).lower()
            if key in existing:
                continue
            self._files.append(p)
            existing.add(key)
            added += 1
        self._refresh_file_list()
        if added:
            self._log(f"已添加 {added} 个视频")

    def _add_files(self) -> None:
        vc = self._vc
        patterns = " ".join(f"*{ext}" for ext in vc.VIDEO_EXTS)
        chosen = filedialog.askopenfilenames(
            title="选择要压缩的视频",
            filetypes=[("视频", patterns), ("所有文件", "*.*")],
            parent=self,
        )
        if chosen:
            self._add_paths([Path(p) for p in chosen])

    def _add_folder(self) -> None:
        chosen = filedialog.askdirectory(title="选择包含视频的文件夹", parent=self)
        if not chosen:
            return
        found = self._vc.collect_video_files([Path(chosen)])
        if not found:
            messagebox.showinfo("提示", "这个文件夹里没有常见视频文件。", parent=self)
            return
        self._add_paths(found)

    def _remove_selected(self) -> None:
        sel = list(self.file_list.curselection())
        if not sel:
            return
        for i in reversed(sel):
            if 0 <= i < len(self._files):
                del self._files[i]
        self._refresh_file_list()

    def _clear_files(self) -> None:
        self._files.clear()
        self._refresh_file_list()

    def _on_encoder_change(self, _evt=None) -> None:
        label = self._encoder_combo.get()
        key = next((k for k, lab in self.ENCODER_LABELS if lab == label), "hevc")
        self.encoder_var.set(set_video_compress_encoder_config(key))

    def _on_quality_change(self, _evt=None) -> None:
        import video_compress as vc

        label = self._quality_combo.get()
        key = next((k for k, lab in self.QUALITY_LABELS if lab == label), vc.DEFAULT_QUALITY)
        self.quality_var.set(set_video_compress_quality_config(key))
        if key != vc.QUALITY_CUSTOM:
            cq = vc.quality_cq(key)
            self.cq_var.set(cq)
            set_video_compress_cq_config(cq)
        self._sync_cq_state()

    def _on_cq_change(self, _evt=None) -> None:
        import video_compress as vc

        try:
            cq = set_video_compress_cq_config(self.cq_var.get())
        except (tk.TclError, TypeError, ValueError):
            cq = set_video_compress_cq_config(vc.DEFAULT_CQ)
            self.cq_var.set(cq)
            return
        self.cq_var.set(cq)
        # editing CQ switches the preset to 自定义 unless it still matches one
        matched = next((k for k, (_lab, v) in vc.QUALITY_PRESETS.items() if v == cq), vc.QUALITY_CUSTOM)
        if matched != self.quality_var.get():
            self.quality_var.set(set_video_compress_quality_config(matched))
            self._quality_combo.set(dict(self.QUALITY_LABELS)[matched])
        self._sync_cq_state()

    def _sync_cq_state(self) -> None:
        custom = self.quality_var.get() == "custom" or not self._busy
        # CQ spinbox stays editable so the user can pick a custom value; disable only while busy
        try:
            self._cq_spin.configure(state=tk.DISABLED if self._busy else tk.NORMAL)
        except (tk.TclError, AttributeError):
            pass

    def _on_delete_toggle(self) -> None:
        set_video_compress_delete_source_config(bool(self.delete_source_var.get()))

    def _on_skip_toggle(self) -> None:
        set_video_compress_skip_if_not_smaller_config(bool(self.skip_var.get()))

    def _open_dir(self) -> None:
        if self._files:
            d = self._files[0].parent
        else:
            messagebox.showinfo("打开文件夹", "输出在源文件同目录。请先添加一个视频。", parent=self)
            return
        try:
            d.mkdir(parents=True, exist_ok=True)
            open_folder_in_explorer(d)
        except Exception as e:
            messagebox.showerror("打开失败", str(e), parent=self)

    def _probe_tools_async(self) -> None:
        vc = self._vc

        def worker() -> None:
            try:
                info = vc.probe_tools()
            except Exception as e:  # pragma: no cover
                info = {"error": str(e), "ffmpeg": None, "ffprobe": None, "encoders": []}
            self._emit(("tools", info))

        threading.Thread(target=worker, daemon=True, name="vcompress-probe").start()

    def _apply_tools(self, info: dict) -> None:
        self._tools = info or {}
        ffmpeg = info.get("ffmpeg")
        ffprobe = info.get("ffprobe")
        parts = []
        if ffmpeg and ffprobe:
            parts.append("已找到 ffmpeg / ffprobe")
            names = []
            if info.get("has_hevc_nvenc"):
                names.append("H.265")
            if info.get("has_av1_nvenc"):
                names.append("AV1")
            if names:
                parts.append("NVIDIA 硬件编码：" + " / ".join(names) + " 可用")
            elif info.get("has_libx265"):
                parts.append("未检测到 NVENC，将回退为 libx265（CPU，较慢）")
            else:
                parts.append("未检测到 hevc_nvenc / av1_nvenc / libx265")
        else:
            parts.append("未找到 ffmpeg / ffprobe，无法压缩。可执行：winget install Gyan.FFmpeg")
        if info.get("error"):
            parts.append(str(info["error"]))
        self.tool_var.set(" · ".join(parts))

    def _start(self) -> None:
        if self._busy:
            return
        if not self._files:
            messagebox.showinfo("提示", "请先添加要压缩的视频。", parent=self)
            return
        ffmpeg = self._tools.get("ffmpeg")
        ffprobe = self._tools.get("ffprobe")
        if not ffmpeg or not ffprobe:
            messagebox.showerror("未找到 ffmpeg", self._vc.missing_ffmpeg_hint(), parent=self)
            self._probe_tools_async()
            return
        self._on_encoder_change()
        self._on_quality_change()
        self._on_cq_change()
        encoder = get_video_compress_encoder_config()
        quality = get_video_compress_quality_config()
        cq = get_video_compress_cq_config()
        delete_source = set_video_compress_delete_source_config(bool(self.delete_source_var.get()))
        skip = set_video_compress_skip_if_not_smaller_config(bool(self.skip_var.get()))
        encoders = list(self._tools.get("encoders") or [])
        self._runner = self._vc.CompressRunner(
            list(self._files),
            ffmpeg=ffmpeg,
            ffprobe=ffprobe,
            encoder=encoder,
            encoders=encoders,
            quality=quality,
            cq=cq,
            delete_source=delete_source,
            skip_if_not_smaller=skip,
            on_event=self._emit,
        )
        self.progress_var.set(0.0)
        self.progress_text_var.set(f"准备压缩 {len(self._files)} 个文件…")
        self._set_busy(True)

        def worker() -> None:
            try:
                self._runner.run()
            except Exception as e:  # pragma: no cover
                self._emit(("log", f"压缩线程异常：{e}"))
                self._emit(("finished", 0, len(self._files), False))

        threading.Thread(target=worker, daemon=True, name="video-compress").start()
        self.app._set_status(f"视频压缩中（{len(self._files)} 个文件）…")

    def _cancel(self) -> None:
        runner = self._runner
        if runner is not None:
            self._log("正在取消…")
            threading.Thread(target=runner.cancel, daemon=True, name="vcompress-cancel").start()

    def _handle_event(self, ev: tuple) -> None:
        if not ev:
            return
        kind = ev[0]
        if kind == "log":
            self._log(str(ev[1]))
        elif kind == "tools":
            self._apply_tools(ev[1] if len(ev) > 1 else {})
        elif kind == "start":
            _, idx, n, path = ev
            self.progress_text_var.set(f"[{idx}/{n}] {Path(path).name}")
        elif kind == "progress":
            _, idx, n, info = ev
            overall = float((info or {}).get("overall") or (info or {}).get("percent") or 0.0)
            self.progress_var.set(max(0.0, min(100.0, overall)))
            text = (info or {}).get("text") or ""
            pct = (info or {}).get("percent")
            label = f"[{idx}/{n}]"
            if pct is not None:
                label += f" {float(pct):.0f}%"
            if text:
                label += f" {text}"
            self.progress_text_var.set(label)
        elif kind == "source_deleted":
            path = ev[1]
            self._files = [p for p in self._files if p != path]
            self._refresh_file_list()
        elif kind == "item_done":
            _, idx, n, path, rc, out_path = ev
            if rc == 0 and out_path:
                self._log(f"✓ [{idx}/{n}] 完成 → {out_path}")
            elif self._runner is not None and self._runner.cancelled:
                self._log(f"✗ [{idx}/{n}] 已取消")
            else:
                self._log(f"✗ [{idx}/{n}] 失败（退出码 {rc}）")
        elif kind == "finished":
            _, ok, failed, cancelled = ev
            self._runner = None
            self._set_busy(False)
            if cancelled:
                msg = f"已取消。成功 {ok} 个，未完成 {failed} 个。"
            else:
                msg = f"压缩结束：成功 {ok} 个，失败 {failed} 个。"
            self.progress_text_var.set(msg)
            self._log(msg)
            self.app._set_status(f"视频{msg}")

    def _cancel_jobs(self) -> None:
        runner = self._runner
        if runner is not None:
            threading.Thread(target=runner.cancel, daemon=True, name="vcompress-cancel").start()


VideoCompressDialog = VideoCompressPanel




def get_video_translate_target_language_config() -> str:
    """Return persisted ``video_translate_target_language`` (default zh-Hans)."""
    import video_translate as vt

    raw = load_config().get("video_translate_target_language")
    return vt.normalize_target_language(raw if isinstance(raw, str) else None)


def set_video_translate_target_language_config(value: str) -> str:
    import video_translate as vt

    key = vt.normalize_target_language(value)
    data = load_config()
    data["video_translate_target_language"] = key
    save_config(data)
    return key


def get_video_translate_keep_srt_config() -> bool:
    """Return persisted ``video_translate_keep_srt`` (default False)."""
    raw = load_config().get("video_translate_keep_srt")
    if raw is None:
        return False
    if isinstance(raw, str):
        return raw.strip().lower() in ("1", "true", "yes", "on")
    return bool(raw)


def set_video_translate_keep_srt_config(value: bool) -> bool:
    flag = bool(value)
    data = load_config()
    data["video_translate_keep_srt"] = flag
    save_config(data)
    return flag


class VideoTranslatePanel(ToolPanel):
    """「视频翻译」标签页：转录 + 翻译 + 把字幕硬烧进画面。

    后台线程只往 ``self._events`` 放元组；Tk 只在主线程经 ``after()`` 轮询处理。
    """

    TAB_TITLE = "视频翻译"

    def __init__(self, master, app: "App") -> None:
        super().__init__(master, app)
        import video_translate as vt

        self._vt = vt
        self._install_cancel = threading.Event()
        self._tools: dict = {}
        self._files: List[Path] = []

        self.target_var = tk.StringVar(value=get_video_translate_target_language_config())
        self.keep_srt_var = tk.BooleanVar(value=get_video_translate_keep_srt_config())
        self.tool_var = tk.StringVar(value="正在检测 videocaptioner / ffmpeg…")

        self._build()
        self._start_polling()
        self._probe_tools_async()

    def drop_targets(self) -> list:
        """Widgets that should accept dropped video files / folders."""
        return [w for w in (self, getattr(self, "file_list", None)) if w is not None]

    def add_dropped(self, paths: Sequence[Path]) -> int:
        """Add dropped files / folders (top-level videos of a folder). Returns #videos found."""
        found: List[Path] = []
        for p in paths:
            try:
                if p.is_dir():
                    for c in sorted(p.iterdir(), key=lambda q: natural_key(q.name)):
                        if c.is_file() and self._vt.is_video_file(c):
                            found.append(c)
                elif p.is_file() and self._vt.is_video_file(p):
                    found.append(p)
            except OSError:
                continue
        if found:
            self._add_paths(found)
        return len(found)

    def _build(self) -> None:
        app = self.app
        vt = self._vt
        pad = {"padx": 10, "pady": (8, 0)}
        root = ttk.Frame(self)
        root.pack(fill=tk.BOTH, expand=True, padx=6, pady=(2, 8))

        files_outer, files_fr = app._make_section(root, "视频文件（按顺序翻译；可把视频或文件夹拖到这里）")
        files_outer.pack(fill=tk.X, **pad)
        list_row = ttk.Frame(files_fr, style="Card.TFrame")
        list_row.pack(fill=tk.X)
        self.file_list = tk.Listbox(list_row, height=6, selectmode=tk.EXTENDED, exportselection=False)
        app.style_listbox(self.file_list)
        scroll = ttk.Scrollbar(list_row, orient=tk.VERTICAL, command=self.file_list.yview)
        self.file_list.configure(yscrollcommand=scroll.set)
        self.file_list.pack(side=tk.LEFT, fill=tk.X, expand=True)
        scroll.pack(side=tk.LEFT, fill=tk.Y)
        btns = ttk.Frame(list_row, style="Card.TFrame")
        btns.pack(side=tk.LEFT, fill=tk.Y, padx=(8, 0))
        ttk.Button(btns, text="添加文件…", command=self._add_files).pack(fill=tk.X, pady=(0, 4))
        ttk.Button(btns, text="添加文件夹…", command=self._add_folder).pack(fill=tk.X, pady=(0, 4))
        ttk.Button(btns, text="移除选中", command=self._remove_selected).pack(fill=tk.X, pady=(0, 4))
        ttk.Button(btns, text="清空", command=self._clear_files).pack(fill=tk.X)

        opt_outer, opt_fr = app._make_section(root, "选项")
        opt_outer.pack(fill=tk.X, **pad)

        row1 = ttk.Frame(opt_fr, style="Card.TFrame")
        row1.pack(fill=tk.X)
        ttk.Label(row1, text="目标语言：", style="Card.TLabel").pack(side=tk.LEFT)
        lang_values = [lab for _k, lab in vt.TARGET_LANGUAGES]
        cur = self.target_var.get()
        if vt.language_label(cur) not in lang_values:
            lang_values = lang_values + [vt.language_label(cur)]
        self._lang_combo = ttk.Combobox(row1, values=lang_values, width=24, state="readonly")
        self._lang_combo.pack(side=tk.LEFT)
        self._lang_combo.set(vt.language_label(cur))
        self._lang_combo.bind("<<ComboboxSelected>>", self._on_lang_change)
        ttk.Checkbutton(
            row1,
            text="同时在视频旁边保留字幕文件（.srt）",
            variable=self.keep_srt_var,
            command=self._on_keep_srt_toggle,
        ).pack(side=tk.LEFT, padx=(16, 0))

        row2 = ttk.Frame(opt_fr, style="Card.TFrame")
        row2.pack(fill=tk.X, pady=(6, 0))
        ttk.Label(row2, textvariable=self.tool_var, style="Muted.TLabel", wraplength=620, justify=tk.LEFT).pack(
            side=tk.LEFT, fill=tk.X, expand=True
        )
        self._install_btn = ttk.Button(row2, text="安装 videocaptioner", command=self._install_videocaptioner)
        self._ffmpeg_btn = ttk.Button(row2, text="安装 ffmpeg", command=self._install_ffmpeg)

        run_outer, run_fr = app._make_section(root, "翻译", export=True)
        run_outer.pack(fill=tk.BOTH, expand=True, **pad)
        brow = ttk.Frame(run_fr, style="Card.TFrame")
        brow.pack(fill=tk.X, pady=(0, 6))
        self._start_btn = ttk.Button(brow, text="开始翻译", command=self._start, style="Primary.TButton")
        self._start_btn.pack(side=tk.LEFT, padx=(0, 6))
        self._cancel_btn = ttk.Button(brow, text="取消", command=self._cancel, state=tk.DISABLED)
        self._cancel_btn.pack(side=tk.LEFT, padx=4)
        self._open_dir_btn = ttk.Button(brow, text="打开所在文件夹", command=self._open_dir)
        self._open_dir_btn.pack(side=tk.LEFT, padx=4)
        self._make_progress(run_fr)
        self._make_log(run_fr)

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self._start_btn.configure(state=tk.DISABLED if busy else tk.NORMAL)
        self._cancel_btn.configure(state=tk.NORMAL if busy else tk.DISABLED)
        st = tk.DISABLED if busy else tk.NORMAL
        self._install_btn.configure(state=st)
        self._ffmpeg_btn.configure(state=st)

    def _refresh_file_list(self) -> None:
        self.file_list.delete(0, tk.END)
        for p in self._files:
            self.file_list.insert(tk.END, str(p))

    def _add_paths(self, paths: Sequence[Path]) -> None:
        existing = {str(p).lower() for p in self._files}
        added = 0
        for p in paths:
            if not p.is_file() or not self._vt.is_video_file(p):
                continue
            key = str(p).lower()
            if key in existing:
                continue
            self._files.append(p)
            existing.add(key)
            added += 1
        self._refresh_file_list()
        if added:
            self._log(f"已添加 {added} 个视频")

    def _add_files(self) -> None:
        vt = self._vt
        patterns = " ".join(f"*{ext}" for ext in vt.VIDEO_EXTS)
        chosen = filedialog.askopenfilenames(
            title="选择要翻译的视频",
            filetypes=[("视频", patterns), ("所有文件", "*.*")],
            parent=self,
        )
        if chosen:
            self._add_paths([Path(p) for p in chosen])

    def _add_folder(self) -> None:
        chosen = filedialog.askdirectory(title="选择包含视频的文件夹", parent=self)
        if not chosen:
            return
        root = Path(chosen)
        found = []
        try:
            for p in sorted(root.iterdir()):
                if p.is_file() and self._vt.is_video_file(p):
                    found.append(p)
        except OSError as e:
            messagebox.showerror("读取失败", str(e), parent=self)
            return
        if not found:
            messagebox.showinfo("提示", "这个文件夹里没有常见视频文件。", parent=self)
            return
        self._add_paths(found)

    def _remove_selected(self) -> None:
        sel = list(self.file_list.curselection())
        if not sel:
            return
        for i in reversed(sel):
            if 0 <= i < len(self._files):
                del self._files[i]
        self._refresh_file_list()

    def _clear_files(self) -> None:
        self._files.clear()
        self._refresh_file_list()

    def _on_lang_change(self, _evt=None) -> None:
        label = self._lang_combo.get()
        key = next((k for k, lab in self._vt.TARGET_LANGUAGES if lab == label), label)
        self.target_var.set(set_video_translate_target_language_config(key))

    def _on_keep_srt_toggle(self) -> None:
        set_video_translate_keep_srt_config(bool(self.keep_srt_var.get()))

    def _open_dir(self) -> None:
        if self._files:
            d = self._files[0].parent
        else:
            messagebox.showinfo("打开文件夹", "输出在源文件同目录。请先添加一个视频。", parent=self)
            return
        try:
            d.mkdir(parents=True, exist_ok=True)
            open_folder_in_explorer(d)
        except Exception as e:
            messagebox.showerror("打开失败", str(e), parent=self)

    def _probe_tools_async(self) -> None:
        vt = self._vt

        def worker() -> None:
            try:
                info = vt.probe_tools()
            except Exception as e:  # pragma: no cover
                info = {"error": str(e), "videocaptioner": None, "ffmpeg": None}
            self._emit(("tools", info))

        threading.Thread(target=worker, daemon=True, name="vtrans-probe").start()

    def _apply_tools(self, info: dict) -> None:
        self._tools = info or {}
        vc = info.get("videocaptioner")
        ffmpeg = info.get("ffmpeg")
        parts = []
        if vc:
            ver = info.get("videocaptioner_version") or ""
            parts.append(f"videocaptioner 可用" + (f"（{ver}）" if ver else f"（{Path(str(vc)).name}）"))
            self._install_btn.pack_forget()
        else:
            parts.append("未找到 videocaptioner")
            if not self._install_btn.winfo_manager():
                self._install_btn.pack(side=tk.RIGHT, padx=2)
            self._log(self._vt.missing_videocaptioner_hint())
        if ffmpeg:
            parts.append("ffmpeg 可用")
            self._ffmpeg_btn.pack_forget()
        else:
            parts.append("未找到 ffmpeg")
            if not self._ffmpeg_btn.winfo_manager():
                self._ffmpeg_btn.pack(side=tk.RIGHT, padx=2)
            self._log(self._vt.missing_ffmpeg_hint())
        self.tool_var.set("；".join(parts))

    def _install_videocaptioner(self) -> None:
        if self._busy:
            return
        vt = self._vt
        cmd = vt.build_install_videocaptioner_command()
        if not messagebox.askyesno(
            "安装 videocaptioner",
            "将执行：\n"
            + " ".join(cmd)
            + "\n\n会安装到本工具使用的 Python 中，需要联网。装好后会自动重新检测。继续吗？",
            parent=self,
        ):
            return
        import video_dl

        self._set_busy(True)
        self._install_cancel.clear()
        self.progress_text_var.set("正在安装 videocaptioner…")
        self._log("> " + subprocess.list2cmdline(cmd))

        def worker() -> None:
            try:
                rc = video_dl.stream_command(cmd, lambda line: self._emit(("log", line)), self._install_cancel)
            except Exception as e:
                self._emit(("log", f"安装失败：{e}"))
                rc = -1
            self._emit(("install_done", rc, "videocaptioner"))

        threading.Thread(target=worker, daemon=True, name="vtrans-install").start()

    def _install_ffmpeg(self) -> None:
        if self._busy:
            return
        import video_dl

        hint = video_dl.FFMPEG_INSTALL_HINT
        if not messagebox.askyesno(
            "安装 ffmpeg",
            f"将执行：\n{hint}\n\n需要联网，装好后会自动重新检测。继续吗？",
            parent=self,
        ):
            return
        cmd = [
            "winget",
            "install",
            "--accept-package-agreements",
            "--accept-source-agreements",
            "Gyan.FFmpeg",
        ]
        self._set_busy(True)
        self._install_cancel.clear()
        self.progress_text_var.set("正在安装 ffmpeg…")
        self._log("> " + subprocess.list2cmdline(cmd))

        def worker() -> None:
            try:
                rc = video_dl.stream_command(cmd, lambda line: self._emit(("log", line)), self._install_cancel)
            except Exception as e:
                self._emit(("log", f"winget 失败：{e}"))
                rc = -1
            self._emit(("install_done", rc, "ffmpeg"))

        threading.Thread(target=worker, daemon=True, name="vtrans-ffmpeg").start()

    def _start(self) -> None:
        if self._busy:
            return
        vt = self._vt
        if not self._files:
            messagebox.showwarning("提示", "请先添加要翻译的视频文件。", parent=self)
            return
        vc = self._tools.get("videocaptioner")
        ffmpeg = self._tools.get("ffmpeg")
        if not vc:
            if messagebox.askyesno("未找到 videocaptioner", "没有找到 videocaptioner，现在安装到本工具的 Python 吗？", parent=self):
                self._install_videocaptioner()
            return
        if not ffmpeg:
            messagebox.showwarning(
                "未找到 ffmpeg",
                "烧录字幕需要 ffmpeg。\n可点「安装 ffmpeg」或先执行 winget install Gyan.FFmpeg。",
                parent=self,
            )
            return
        target = set_video_translate_target_language_config(self.target_var.get())
        keep_srt = set_video_translate_keep_srt_config(bool(self.keep_srt_var.get()))

        self._runner = vt.TranslateRunner(
            self._files,
            vc=str(vc),
            ffmpeg=str(ffmpeg),
            target_language=target,
            keep_srt=keep_srt,
            on_event=self._emit,
        )
        self.progress_var.set(0.0)
        self.progress_text_var.set(f"准备翻译 {len(self._files)} 个视频…")
        self._set_busy(True)
        self._log(f"开始翻译 {len(self._files)} 个视频 → 源文件同目录（{target}）")
        runner = self._runner

        def worker() -> None:
            try:
                runner.run()
            except Exception as e:
                self._emit(("log", f"翻译出错：{e}"))
                self._emit(("finished", 0, len(self._files), runner.cancelled))

        threading.Thread(target=worker, daemon=True, name="video-translate").start()
        self.app._set_status(f"视频翻译中（{len(self._files)} 个文件）…")

    def _cancel(self) -> None:
        if not self._busy:
            return
        self.progress_text_var.set("正在取消…")
        self._install_cancel.set()
        runner = self._runner
        if runner is not None:
            threading.Thread(target=runner.cancel, daemon=True, name="vtrans-cancel").start()

    def _handle_event(self, ev: tuple) -> None:
        kind = ev[0]
        if kind == "log":
            self._log(str(ev[1]))
        elif kind == "tools":
            self._apply_tools(ev[1])
        elif kind == "start":
            _, idx, n, path = ev
            self.progress_var.set(0.0)
            self.progress_text_var.set(f"[{idx}/{n}] {Path(str(path)).name}")
            self._log(f"—— [{idx}/{n}] {path}")
        elif kind == "progress":
            _, idx, n, info = ev
            self.progress_var.set(float(info.get("percent") or 0.0))
            text = info.get("text") or ""
            self.progress_text_var.set(f"[{idx}/{n}] {text} {int(float(info.get('percent') or 0.0))}%")
        elif kind == "item_done":
            _, idx, n, path, rc, out_path = ev
            if rc == 0:
                self.progress_var.set(100.0)
                self._log(f"✓ [{idx}/{n}] 完成 → {out_path}")
            elif self._runner is not None and self._runner.cancelled:
                self._log(f"✗ [{idx}/{n}] 已取消")
            else:
                self._log(f"✗ [{idx}/{n}] 失败（退出码 {rc}）")
        elif kind == "finished":
            _, ok, failed, cancelled = ev
            self._runner = None
            self._set_busy(False)
            if cancelled:
                msg = f"已取消。成功 {ok} 个，未完成 {failed} 个。"
            else:
                msg = f"翻译结束：成功 {ok} 个，失败 {failed} 个。"
            self.progress_text_var.set(msg)
            self._log(msg)
            self.app._set_status(f"视频{msg}")
        elif kind == "install_done":
            _, rc, what = ev
            self._set_busy(False)
            label = "videocaptioner" if what == "videocaptioner" else "ffmpeg"
            if rc == 0:
                self.progress_text_var.set(f"{label}安装完成")
                self._log(f"{label}安装完成，重新检测…")
            else:
                self.progress_text_var.set(f"{label}安装失败（{rc}）")
                self._log(f"{label}安装失败（退出码 {rc}）")
            self.tool_var.set("正在检测 videocaptioner / ffmpeg…")
            self._probe_tools_async()

    def _cancel_jobs(self) -> None:
        self._install_cancel.set()
        runner = self._runner
        if runner is not None:
            threading.Thread(target=runner.cancel, daemon=True, name="vtrans-cancel").start()


VideoTranslateDialog = VideoTranslatePanel


def _init_novel_tts_panel():
    """Bind the 「小说朗读」panel to this module's Tk helpers (no torch import)."""
    import novel_tts_panel as _ntp

    _ntp.bind({
        "tk": tk,
        "ttk": ttk,
        "filedialog": filedialog,
        "messagebox": messagebox,
        "ToolPanel": ToolPanel,
        "resolve_novel_tts_ollama_model_choice": resolve_novel_tts_ollama_model_choice,
        "list_ollama_models_for_ui": list_ollama_models_for_ui,
        "set_novel_tts_ollama_model_config": set_novel_tts_ollama_model_config,
        "DEFAULT_OLLAMA_MODEL": DEFAULT_OLLAMA_MODEL,
        "open_folder_in_explorer": open_folder_in_explorer,
        "get_tts_root_config": get_tts_root_config,
        "set_tts_root_config": set_tts_root_config,
        "get_tts_output_dir_config": get_tts_output_dir_config,
        "set_tts_output_dir_config": set_tts_output_dir_config,
        "get_tts_export_wav_config": get_tts_export_wav_config,
        "set_tts_export_wav_config": set_tts_export_wav_config,
        "get_tts_preset_refs_config": get_tts_preset_refs_config,
        "set_tts_preset_refs_config": set_tts_preset_refs_config,
        "get_tts_engine_config": get_tts_engine_config,
        "set_tts_engine_config": set_tts_engine_config,
        "get_indextts_root_config": get_indextts_root_config,
        "set_indextts_root_config": set_indextts_root_config,
    })
    return _ntp.init_panel()


NovelTtsPanel = _init_novel_tts_panel()
NovelTtsDialog = NovelTtsPanel



class App(tk.Tk if tk is not None else object):  # type: ignore[misc]
    """桌面 GUI：分区操作、列表/缩略图视图、多页 PDF 导出与本地翻译。"""

    VIEW_LIST = "list"
    VIEW_THUMB = "thumb"
    THUMB_PX = 128
    THUMB_PAD = 8
    THUMB_COLS_MIN = 2

    WIN_MIN_W = 720
    WIN_MIN_H = 480
    WIN_FLOOR_W = 1180
    WIN_FLOOR_H = 880
    WIN_SAVED_MIN_W = 900
    WIN_SAVED_MIN_H = 700

    def __init__(self) -> None:
        set_app_user_model_id()
        super().__init__()
        self.title("PDF 工具箱 — 图片转 PDF · OCR 翻译 · 视频 / 图集下载 · 视频压缩 · 视频翻译")
        apply_window_icon(self)
        self._theme_key = get_ui_theme_config()
        self._font_size = UI_FONT_SIZES.get(get_ui_font_size_config(), 10)
        self._apply_palette(self._theme_key)
        self.minsize(self.WIN_MIN_W, self.WIN_MIN_H)
        # 先隐藏，等界面建好、算好大小后再显示，避免先小后大闪一下。
        self.withdraw()

        self.paths: List[Path] = []
        self.source_folder: Optional[Path] = None
        self._exporting = False
        self._export_btn: Optional[ttk.Button] = None
        self._translate_export_btn: Optional[ttk.Button] = None
        self._ocr_export_btn: Optional[ttk.Button] = None
        self._ocr_import_btn: Optional[ttk.Button] = None
        self._ocr_translate_btn: Optional[ttk.Button] = None
        self._last_ocr_en_txt: Optional[Path] = None
        # Tabbed UI
        self._notebook: Optional[ttk.Notebook] = None
        self._tab_frames: Dict[str, ttk.Frame] = {}
        self._tab_scrolls: Dict[str, "ui_scroll.ScrollFrame"] = {}
        self._tab_bodies: Dict[str, ttk.Frame] = {}
        self._panels: Dict[str, "ToolPanel"] = {}
        self._cookies_views: List["CookiesStoreFrame"] = []
        self._job_tab: Optional[str] = None
        self._jobs_var: Optional[tk.StringVar] = None
        self._cancel_btns: List[ttk.Button] = []
        self._settings_win: Optional[tk.Toplevel] = None
        self._tkdnd_on_drop = None
        self._closing = False
        self.output_dir: Path = ensure_default_output_dir()
        self.direct_export_var: Optional[tk.BooleanVar] = None
        self.translate_then_export_var: Optional[tk.BooleanVar] = None
        self.include_subfolders_var: Optional[tk.BooleanVar] = None
        self.output_dir_label_var: Optional[tk.StringVar] = None
        self.ollama_model_var: Optional[tk.StringVar] = None
        self._ollama_model_combo: Optional[ttk.Combobox] = None
        self.ocr_engine_var: Optional[tk.StringVar] = None
        self._ocr_engine_combo: Optional[ttk.Combobox] = None
        self.ocr_downscale_var: Optional[tk.BooleanVar] = None
        self.ocr_downscale_max_var: Optional[tk.StringVar] = None
        self._ocr_downscale_entry: Optional[ttk.Entry] = None

        self.view_mode_var: Optional[tk.StringVar] = None
        self._selected: Set[int] = set()
        self._sel_anchor: Optional[int] = None
        self._thumb_cache: Dict[str, "ImageTk.PhotoImage"] = {}
        self._thumb_widgets: List[dict] = []
        self._thumb_load_job: Optional[str] = None
        self._thumb_pending: List[int] = []
        self._placeholder_photo: Optional["ImageTk.PhotoImage"] = None
        self._pdf_placeholder_photo: Optional["ImageTk.PhotoImage"] = None

        self.listbox: Optional[tk.Listbox] = None
        self._list_frame: Optional[ttk.Frame] = None
        self._thumb_outer: Optional[ttk.Frame] = None
        self._thumb_canvas: Optional[tk.Canvas] = None
        self._thumb_inner: Optional[ttk.Frame] = None
        self._thumb_scroll: Optional[ttk.Scrollbar] = None
        self._view_container: Optional[ttk.Frame] = None
        self._count_var: Optional[tk.StringVar] = None
        self.move_pos_var: Optional[tk.StringVar] = None
        self.move_pos_entry: Optional[ttk.Entry] = None
        self.status: Optional[tk.StringVar] = None

        self._ui_queue: "queue.Queue[tuple]" = queue.Queue()
        self._cancel_event = threading.Event()
        self._worker_thread: Optional[threading.Thread] = None
        self._cancel_btn: Optional[ttk.Button] = None
        self._heartbeat_job: Optional[str] = None
        self._status_base: str = ""
        self._job_started_monotonic: float = 0.0

        self._build_ui()
        self._refresh_output_dir_label()
        self.protocol("WM_DELETE_WINDOW", self._on_app_close)
        self.select_tab(get_ui_last_tab_config())
        self._apply_initial_geometry()
        self.after(800, self._refresh_jobs_indicator)
        # Do NOT block Tk startup with Ollama HTTP or translate_local import.
        self.after(150, self._refresh_ollama_model_combo_async)
        self.after(200, self._poll_ui_queue)
        apply_ocr_engine_to_runtime(resolve_ocr_engine_choice())
        apply_ocr_downscale_to_runtime()
        self._update_count_label()
        self._set_status(
            "请添加图片、PDF 或文件夹，也可拖放到文件列表。添加后可切换「列表 / 缩略图」视图；"
            "用「移到第…位」或双击调整顺序。"
            f" 默认导出目录：{self.output_dir}"
        )

    # ------------------------------------------------------------------ UI
    # Palette defaults (light); real values come from UI_THEMES via _apply_palette.
    UI_BG = "#f3f5f9"
    UI_CARD = "#ffffff"
    UI_HEADER_BG = "#eaf1fd"
    UI_ACCENT = "#3b73d1"
    UI_ACCENT_SOFT = "#5b8fa8"
    UI_MUTED = "#5f6b7a"
    UI_BORDER = "#d9e0ea"
    UI_EXPORT_BG = "#e7f5ee"
    UI_EXPORT_ACCENT = "#2f8a65"
    UI_HINT_BG = "#eef2f7"
    UI_TEXT = "#1f2933"
    UI_FIELD = "#ffffff"
    UI_SELECT = "#3b73d1"
    UI_TOPBAR = "#ffffff"
    UI_THUMB_BG = "#eef2f7"
    UI_THUMB_CELL = "#e4e9f0"
    UI_THUMB_IMG = "#f5f7fa"
    UI_ACCENT_HOVER = "#2f5fb0"
    UI_ACCENT_TEXT = "#ffffff"
    UI_DISABLED = "#a9b4c2"
    FONT_FAMILY = "Microsoft YaHei UI"

    def _apply_palette(self, theme: str) -> None:
        pal = UI_THEMES.get(theme) or UI_THEMES["light"]
        for k, v in pal.items():
            setattr(self, f"UI_{k}", v)

    def _pick_font_family(self) -> str:
        try:
            from tkinter import font as tkfont

            fams = {f.lower(): f for f in tkfont.families(self)}
        except Exception:
            return "TkDefaultFont"
        for cand in ("Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", "Noto Sans CJK SC", "DejaVu Sans"):
            if cand.lower() in fams:
                return fams[cand.lower()]
        return "TkDefaultFont"

    def _font(self, delta: int = 0, weight: str = "normal"):
        return (self.FONT_FAMILY, self._font_size + delta, weight)

    def _apply_ttk_theme(self) -> None:
        """clam + one consistent palette, readable YaHei fonts, primary buttons."""
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        self.FONT_FAMILY = self._pick_font_family()
        try:
            from tkinter import font as tkfont

            for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont", "TkCaptionFont"):
                try:
                    tkfont.nametofont(name).configure(family=self.FONT_FAMILY, size=self._font_size)
                except tk.TclError:
                    pass
            try:
                tkfont.nametofont("TkSmallCaptionFont").configure(
                    family=self.FONT_FAMILY, size=max(8, self._font_size - 1)
                )
            except tk.TclError:
                pass
        except Exception:
            pass

        bg, card, text = self.UI_BG, self.UI_CARD, self.UI_TEXT
        accent, muted, border = self.UI_ACCENT, self.UI_MUTED, self.UI_BORDER
        field = self.UI_FIELD
        self.configure(background=bg)
        # Classic tk widgets (Listbox / Text / Combobox dropdown) follow the palette too.
        self.option_add("*TCombobox*Listbox.background", field)
        self.option_add("*TCombobox*Listbox.foreground", text)
        self.option_add("*TCombobox*Listbox.selectBackground", self.UI_SELECT)
        self.option_add("*TCombobox*Listbox.selectForeground", "#ffffff")
        self.option_add("*TCombobox*Listbox.font", self._font())

        style.configure(".", background=bg, foreground=text, font=self._font(),
                        bordercolor=border, lightcolor=card, darkcolor=border,
                        troughcolor=self.UI_HINT_BG, focuscolor=accent,
                        selectbackground=self.UI_SELECT, selectforeground="#ffffff",
                        fieldbackground=field, insertcolor=text)
        style.map(".", foreground=[("disabled", self.UI_DISABLED)])
        style.configure("TFrame", background=bg)
        style.configure("Card.TFrame", background=card)
        style.configure("Topbar.TFrame", background=self.UI_TOPBAR)
        style.configure("TLabel", background=bg, foreground=text)
        style.configure("Card.TLabel", background=card, foreground=text)
        style.configure("Muted.TLabel", background=card, foreground=muted, font=self._font(-1))
        style.configure("Hint.TLabel", background=self.UI_HINT_BG, foreground=muted, font=self._font(-1))
        style.configure("Header.TLabel", background=self.UI_HEADER_BG, foreground=accent,
                        font=self._font(0, "bold"), padding=(10, 6))
        style.configure("HeaderExport.TLabel", background=self.UI_EXPORT_BG,
                        foreground=self.UI_EXPORT_ACCENT, font=self._font(0, "bold"), padding=(10, 6))
        style.configure("AppTitle.TLabel", background=self.UI_TOPBAR, foreground=text,
                        font=self._font(3, "bold"))
        style.configure("AppSub.TLabel", background=self.UI_TOPBAR, foreground=muted, font=self._font(-1))
        style.configure("Status.TLabel", background=self.UI_HEADER_BG, foreground=text,
                        font=self._font(-1), padding=(8, 5))
        style.configure("StatusJobs.TLabel", background=self.UI_HEADER_BG, foreground=accent,
                        font=self._font(-1, "bold"), padding=(8, 5))
        style.configure("Count.TLabel", background=card, foreground=accent, font=self._font(0, "bold"))

        # Notebook tabs
        style.configure("TNotebook", background=bg, borderwidth=0, tabmargins=(10, 6, 10, 0))
        style.configure("TNotebook.Tab", background=self.UI_HINT_BG, foreground=muted,
                        padding=(18, 8), font=self._font(1), borderwidth=0)
        style.map("TNotebook.Tab",
                  background=[("selected", card), ("active", self.UI_HEADER_BG)],
                  foreground=[("selected", accent), ("active", text)],
                  font=[("selected", self._font(1, "bold"))],
                  expand=[("selected", (0, 2, 0, 0))])

        # Buttons
        style.configure("TButton", padding=(12, 5), background=card, foreground=text,
                        bordercolor=border, focuscolor=card, font=self._font())
        style.map("TButton", background=[("disabled", card), ("pressed", self.UI_HEADER_BG),
                                         ("active", self.UI_HEADER_BG)],
                  bordercolor=[("active", accent)])
        style.configure("Primary.TButton", padding=(18, 7), background=accent,
                        foreground=self.UI_ACCENT_TEXT, bordercolor=accent,
                        lightcolor=accent, darkcolor=accent, focuscolor=accent,
                        font=self._font(1, "bold"))
        style.map("Primary.TButton",
                  background=[("disabled", self.UI_HINT_BG), ("pressed", self.UI_ACCENT_HOVER),
                              ("active", self.UI_ACCENT_HOVER)],
                  foreground=[("disabled", self.UI_DISABLED)],
                  bordercolor=[("disabled", border)],
                  lightcolor=[("disabled", self.UI_HINT_BG), ("active", self.UI_ACCENT_HOVER)],
                  darkcolor=[("disabled", self.UI_HINT_BG), ("active", self.UI_ACCENT_HOVER)])
        style.configure("Topbar.TButton", padding=(12, 5), background=self.UI_TOPBAR)
        style.map("Topbar.TButton", background=[("active", self.UI_HEADER_BG)])

        style.configure("TCheckbutton", background=card, foreground=text, indicatorbackground=field,
                        indicatorforeground="#ffffff", indicatormargin=(0, 0, 6, 0))
        style.map("TCheckbutton", background=[("active", card)],
                  indicatorbackground=[("selected", accent), ("pressed", self.UI_HEADER_BG)],
                  indicatorforeground=[("selected", "#ffffff")])
        style.configure("TRadiobutton", background=card, foreground=text, indicatorbackground=field,
                        indicatorforeground="#ffffff", indicatormargin=(0, 0, 6, 0))
        style.map("TRadiobutton", background=[("active", card)],
                  indicatorbackground=[("selected", accent)])
        style.configure("TEntry", padding=4, fieldbackground=field, foreground=text)
        style.configure("TCombobox", padding=3, fieldbackground=field, foreground=text,
                        arrowcolor=text, background=card)
        style.map("TCombobox", fieldbackground=[("readonly", field)],
                  foreground=[("readonly", text)],
                  selectbackground=[("readonly", field)], selectforeground=[("readonly", text)])
        style.configure("Treeview", background=field, fieldbackground=field, foreground=text,
                        rowheight=max(24, self._font_size * 2 + 6), bordercolor=border)
        style.map("Treeview", background=[("selected", self.UI_SELECT)],
                  foreground=[("selected", "#ffffff")])
        style.configure("Treeview.Heading", background=self.UI_HEADER_BG, foreground=text,
                        font=self._font(-1, "bold"), relief="flat", padding=(6, 4))
        style.configure("Accent.Horizontal.TProgressbar", background=accent,
                        troughcolor=self.UI_HINT_BG, bordercolor=border,
                        lightcolor=accent, darkcolor=accent, thickness=14)
        style.configure("TScrollbar", background=card, troughcolor=bg, bordercolor=border,
                        arrowcolor=muted)
        # 标签页外层的滚动条：更宽、滑块用主题色，一眼能看到「这里还能滚动」。
        for _orient in ("Vertical", "Horizontal"):
            _sb = f"Tab.{_orient}.TScrollbar"
            style.configure(_sb, background=accent, troughcolor=self.UI_HEADER_BG, bordercolor=border,
                            arrowcolor=self.UI_ACCENT_TEXT, arrowsize=20, gripcount=0, relief="flat")
            style.map(_sb, background=[("active", self.UI_ACCENT_HOVER), ("pressed", self.UI_ACCENT_HOVER)])
        style.configure("Horizontal.TScale", background=card, troughcolor=self.UI_HINT_BG)
        style.configure("TLabelframe", background=card, bordercolor=border, relief="solid", borderwidth=1)
        style.configure("TLabelframe.Label", background=card, foreground=accent,
                        font=self._font(-1, "bold"))

    def style_text_widget(self, w, *, log: bool = False) -> None:
        """Apply the palette to a classic ``tk.Text``."""
        try:
            w.configure(
                background=self.UI_FIELD,
                foreground=self.UI_TEXT,
                insertbackground=self.UI_TEXT,
                selectbackground=self.UI_SELECT,
                selectforeground="#ffffff",
                relief=tk.FLAT,
                borderwidth=0,
                highlightthickness=1,
                highlightbackground=self.UI_BORDER,
                highlightcolor=self.UI_ACCENT,
                padx=6,
                pady=4,
                font=self._font(-1) if log else self._font(),
            )
        except tk.TclError:
            pass

    def style_listbox(self, lb) -> None:
        try:
            lb.configure(
                background=self.UI_FIELD,
                foreground=self.UI_TEXT,
                selectbackground=self.UI_SELECT,
                selectforeground="#ffffff",
                highlightthickness=1,
                highlightbackground=self.UI_BORDER,
                highlightcolor=self.UI_ACCENT,
                relief=tk.FLAT,
                borderwidth=0,
                activestyle="none",
                font=self._font(),
            )
        except tk.TclError:
            pass

    def _make_section(
        self,
        parent,
        title: str,
        *,
        export: bool = False,
    ):
        """Card with colored header strip + content frame (easier to scan)."""
        outer = tk.Frame(parent, background=self.UI_BORDER, highlightthickness=0)
        inner = ttk.Frame(outer, style="Card.TFrame")
        inner.pack(fill=tk.BOTH, expand=True, padx=1, pady=1)
        header_bg = self.UI_EXPORT_BG if export else self.UI_HEADER_BG
        accent = self.UI_EXPORT_ACCENT if export else self.UI_ACCENT
        head = tk.Frame(inner, background=header_bg, highlightthickness=0)
        head.pack(fill=tk.X)
        tk.Frame(head, background=accent, width=4).pack(side=tk.LEFT, fill=tk.Y)
        hdr_style = "HeaderExport.TLabel" if export else "Header.TLabel"
        ttk.Label(head, text=title, style=hdr_style).pack(side=tk.LEFT, fill=tk.X, expand=True)
        body = ttk.Frame(inner, style="Card.TFrame", padding=(12, 10, 12, 10))
        body.pack(fill=tk.BOTH, expand=True)
        return outer, body

    def _make_collapsible_section(self, parent, title: str, *, expanded: bool = False):
        """Like ``_make_section`` but the body can be folded away (saves vertical space).

        Returns ``(outer, body, title_var, set_expanded)``; click the header to toggle.
        """
        outer = tk.Frame(parent, background=self.UI_BORDER, highlightthickness=0)
        inner = ttk.Frame(outer, style="Card.TFrame")
        inner.pack(fill=tk.BOTH, expand=True, padx=1, pady=1)
        head = tk.Frame(inner, background=self.UI_HEADER_BG, highlightthickness=0, cursor="hand2")
        head.pack(fill=tk.X)
        tk.Frame(head, background=self.UI_ACCENT, width=4).pack(side=tk.LEFT, fill=tk.Y)
        title_var = tk.StringVar(value=title)
        lbl = ttk.Label(head, textvariable=title_var, style="Header.TLabel", cursor="hand2")
        lbl.pack(side=tk.LEFT, fill=tk.X, expand=True)
        toggle_var = tk.StringVar(value="")
        tog = ttk.Label(head, textvariable=toggle_var, style="Header.TLabel", cursor="hand2")
        tog.pack(side=tk.RIGHT)
        body = ttk.Frame(inner, style="Card.TFrame", padding=(12, 10, 12, 10))
        state = {"open": False}

        def set_expanded(value: bool) -> None:
            state["open"] = bool(value)
            if state["open"]:
                body.pack(fill=tk.BOTH, expand=True)
                toggle_var.set("收起 ▴")
            else:
                body.pack_forget()
                toggle_var.set("展开 ▾")

        for w in (head, lbl, tog):
            w.bind("<Button-1>", lambda e: set_expanded(not state["open"]))
        set_expanded(expanded)
        return outer, body, title_var, set_expanded

    def _build_ui(self) -> None:
        self._apply_ttk_theme()

        # --- top bar: title + 设定 ---
        top = ttk.Frame(self, style="Topbar.TFrame", padding=(16, 10, 12, 8))
        top.pack(fill=tk.X, side=tk.TOP)
        # 「设定」按钮先 pack：窗口再窄也不会被副标题挤掉。
        ttk.Button(top, text="⚙ 设定", style="Topbar.TButton", command=self.open_settings).pack(side=tk.RIGHT)
        ttk.Label(top, text="PDF 工具箱", style="AppTitle.TLabel").pack(side=tk.LEFT)
        sub = ttk.Label(
            top,
            text="图片转 PDF · OCR 翻译 · 视频下载 · 图集下载 · 视频压缩 · 视频翻译 · 小说朗读",
            style="AppSub.TLabel",
        )
        sub.pack(side=tk.LEFT, padx=(12, 0), pady=(4, 0))
        # 窗口窄到放不下副标题时直接隐藏它（标题 + 设定始终可见）。
        top.bind("<Configure>", lambda e, s=sub, t=top: self._fit_topbar_subtitle(t, s), add="+")
        tk.Frame(self, background=self.UI_BORDER, height=1).pack(fill=tk.X, side=tk.TOP)

        # --- status bar (packed before the notebook so it always stays visible) ---
        self.status = tk.StringVar(value="")
        self._jobs_var = tk.StringVar(value="")
        status_fr = tk.Frame(self, background=self.UI_HEADER_BG)
        status_fr.pack(fill=tk.X, side=tk.BOTTOM)
        tk.Frame(status_fr, background=self.UI_ACCENT, width=4).pack(side=tk.LEFT, fill=tk.Y)
        ttk.Label(status_fr, textvariable=self._jobs_var, style="StatusJobs.TLabel").pack(side=tk.RIGHT)
        ttk.Label(status_fr, textvariable=self.status, style="Status.TLabel", anchor=tk.W).pack(
            side=tk.LEFT, fill=tk.X, expand=True
        )
        tk.Frame(self, background=self.UI_BORDER, height=1).pack(fill=tk.X, side=tk.BOTTOM)

        # --- notebook ---
        nb = ttk.Notebook(self)
        nb.pack(fill=tk.BOTH, expand=True, padx=8, pady=(6, 6))
        self._notebook = nb
        ui_scroll.install_wheel_dispatch(self)
        for key in UI_TAB_KEYS:
            # 每个标签页 = 可滚动容器：窗口够大时内容铺满，窗口小时出现滚动条，按钮永远够得着。
            sf = ui_scroll.ScrollFrame(nb, background=self.UI_BG)
            nb.add(sf, text=UI_TAB_TITLES[key])
            self._tab_frames[key] = sf
            self._tab_scrolls[key] = sf
            self._tab_bodies[key] = sf.inner
        self._build_pdf_tab(self._tab_bodies["pdf"])
        self._build_ocr_tab(self._tab_bodies["ocr"])
        nb.bind("<<NotebookTabChanged>>", self._on_tab_changed)

        self._setup_file_drop()

    # ---------------------------------------------------------- tab: 图片转 PDF
    def _build_pdf_tab(self, tab) -> None:
        pad = {"padx": 10, "pady": (8, 0)}
        root = ttk.Frame(tab)
        root.pack(fill=tk.BOTH, expand=True, padx=6, pady=(2, 8))

        # toolbar: add + view + count
        add_outer, add_fr = self._make_section(root, "添加文件（也可以把图片 / PDF / 文件夹直接拖进来）")
        add_outer.pack(fill=tk.X, **pad)
        ttk.Button(add_fr, text="＋ 添加图片…", command=self.add_images).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(add_fr, text="＋ 添加 PDF…", command=self.add_pdfs).pack(side=tk.LEFT, padx=4)
        ttk.Button(add_fr, text="＋ 添加文件夹…", command=self.add_folder).pack(side=tk.LEFT, padx=4)
        self.include_subfolders_var = tk.BooleanVar(value=get_include_subfolders_config())
        ttk.Checkbutton(
            add_fr,
            text="包含子文件夹",
            variable=self.include_subfolders_var,
            command=self._on_include_subfolders_toggle,
        ).pack(side=tk.LEFT, padx=(10, 4))
        self._count_var = tk.StringVar(value="共 0 项")
        ttk.Label(add_fr, textvariable=self._count_var, style="Count.TLabel").pack(side=tk.RIGHT, padx=(10, 0))
        self.view_mode_var = tk.StringVar(value=self.VIEW_LIST)
        ttk.Radiobutton(
            add_fr, text="缩略图", value=self.VIEW_THUMB, variable=self.view_mode_var,
            command=self._on_view_mode_change,
        ).pack(side=tk.RIGHT, padx=4)
        ttk.Radiobutton(
            add_fr, text="列表", value=self.VIEW_LIST, variable=self.view_mode_var,
            command=self._on_view_mode_change,
        ).pack(side=tk.RIGHT, padx=4)
        ttk.Label(add_fr, text="视图：", style="Card.TLabel").pack(side=tk.RIGHT, padx=(10, 0))

        body = ttk.Frame(root)
        body.pack(fill=tk.BOTH, expand=True, **pad)

        # --- right sidebar: 排序 + 导出 ---
        side = ttk.Frame(body, width=270)
        side.pack(side=tk.RIGHT, fill=tk.Y, padx=(10, 0))

        sort_outer, sort_fr = self._make_section(side, "排序")
        sort_outer.pack(fill=tk.X)
        sort_fr.columnconfigure(0, weight=1, uniform="s")
        sort_fr.columnconfigure(1, weight=1, uniform="s")
        ttk.Button(sort_fr, text="▲ 上移", command=lambda: self.move_selected(-1)).grid(
            row=0, column=0, sticky="ew", padx=(0, 3), pady=2
        )
        ttk.Button(sort_fr, text="▼ 下移", command=lambda: self.move_selected(1)).grid(
            row=0, column=1, sticky="ew", padx=(3, 0), pady=2
        )
        self.move_pos_var = tk.StringVar(value="1")
        self.move_pos_entry = ttk.Entry(sort_fr, width=6, textvariable=self.move_pos_var, justify=tk.CENTER)
        self.move_pos_entry.grid(row=1, column=0, sticky="ew", padx=(0, 3), pady=2)
        ttk.Button(sort_fr, text="移到第…位", command=self.move_selected_to_position).grid(
            row=1, column=1, sticky="ew", padx=(3, 0), pady=2
        )
        ttk.Button(sort_fr, text="移除选中", command=self.remove_selected).grid(
            row=2, column=0, sticky="ew", padx=(0, 3), pady=2
        )
        ttk.Button(sort_fr, text="清空列表", command=self.clear_list).grid(
            row=2, column=1, sticky="ew", padx=(3, 0), pady=2
        )
        ttk.Label(
            sort_fr, text="双击条目可输入新位置；支持 Ctrl / Shift 多选。",
            style="Muted.TLabel", wraplength=230, justify=tk.LEFT,
        ).grid(row=3, column=0, columnspan=2, sticky="w", pady=(4, 0))

        export_outer, export_fr = self._make_section(side, "导出 PDF", export=True)
        export_outer.pack(fill=tk.X, pady=(8, 0))
        self._export_btn = ttk.Button(
            export_fr, text="生成 PDF…", command=self.export_pdf, style="Primary.TButton"
        )
        self._export_btn.pack(fill=tk.X, pady=(0, 8))
        self.direct_export_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            export_fr, text="直接导出到默认文件夹", variable=self.direct_export_var
        ).pack(anchor=tk.W, pady=1)
        self.translate_then_export_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            export_fr, text="先本地翻译再导出（EN→ZH）", variable=self.translate_then_export_var
        ).pack(anchor=tk.W, pady=1)
        cancel = ttk.Button(export_fr, text="取消当前任务", command=self.cancel_export, state=tk.DISABLED)
        cancel.pack(fill=tk.X, pady=(6, 0))
        self._cancel_btns.append(cancel)
        self._cancel_btn = cancel
        ttk.Label(export_fr, text="默认导出文件夹：", style="Muted.TLabel").pack(anchor=tk.W, pady=(8, 0))
        self.output_dir_label_var = tk.StringVar(value="")
        ttk.Label(
            export_fr, textvariable=self.output_dir_label_var, style="Card.TLabel",
            wraplength=230, justify=tk.LEFT,
        ).pack(anchor=tk.W, fill=tk.X)
        dir_btns = ttk.Frame(export_fr, style="Card.TFrame")
        dir_btns.pack(fill=tk.X, pady=(4, 0))
        ttk.Button(dir_btns, text="更改…", command=self.set_default_output_folder).pack(side=tk.LEFT)
        ttk.Button(dir_btns, text="打开", command=self.open_output_folder).pack(side=tk.LEFT, padx=(6, 0))


        # --- file list / thumbnails ---
        list_outer, list_body = self._make_section(body, "文件列表（顺序 = PDF 页序）")
        list_outer.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        ttk.Label(
            list_body,
            text="图片各占一页（JPEG 尽量原样嵌入），PDF 直接合并页。OCR / 翻译在「OCR 翻译」标签页。",
            style="Muted.TLabel",
        ).pack(side=tk.BOTTOM, anchor=tk.W, pady=(6, 0))
        self._view_container = ttk.Frame(list_body, style="Card.TFrame")
        self._view_container.pack(fill=tk.BOTH, expand=True)

        self._list_frame = ttk.Frame(self._view_container, style="Card.TFrame")
        self.listbox = tk.Listbox(self._list_frame, selectmode=tk.EXTENDED)
        self.style_listbox(self.listbox)
        self.listbox.configure(activestyle="dotbox")
        list_scroll = ttk.Scrollbar(self._list_frame, orient=tk.VERTICAL, command=self.listbox.yview)
        self.listbox.configure(yscrollcommand=list_scroll.set)
        self.listbox.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        list_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.listbox.bind("<Double-Button-1>", self._on_list_double_click)
        self.listbox.bind("<<ListboxSelect>>", self._on_listbox_select)

        self._thumb_outer = ttk.Frame(self._view_container, style="Card.TFrame")
        self._thumb_canvas = tk.Canvas(
            self._thumb_outer, highlightthickness=0, background=self.UI_THUMB_BG
        )
        self._thumb_scroll = ttk.Scrollbar(
            self._thumb_outer, orient=tk.VERTICAL, command=self._thumb_canvas.yview
        )
        self._thumb_inner = tk.Frame(self._thumb_canvas, background=self.UI_THUMB_BG)
        self._thumb_inner.bind(
            "<Configure>",
            lambda e: self._thumb_canvas.configure(scrollregion=self._thumb_canvas.bbox("all")),
        )
        self._thumb_window = self._thumb_canvas.create_window((0, 0), window=self._thumb_inner, anchor="nw")
        self._thumb_canvas.configure(yscrollcommand=self._thumb_scroll.set)
        self._thumb_canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self._thumb_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self._thumb_canvas.bind("<Configure>", self._on_thumb_canvas_configure)
        self._thumb_canvas._wheel_handler = self._on_thumb_mousewheel  # type: ignore[attr-defined]
        self._thumb_canvas.bind("<Enter>", self._bind_thumb_wheel)
        self._thumb_canvas.bind("<Leave>", self._unbind_thumb_wheel)
        self._thumb_inner._wheel_handler = self._on_thumb_mousewheel  # type: ignore[attr-defined]
        self._thumb_inner.bind("<Enter>", self._bind_thumb_wheel)
        self._thumb_inner.bind("<Leave>", self._unbind_thumb_wheel)

        self._show_list_view()

    # ---------------------------------------------------------- tab: OCR 翻译
    def _build_ocr_tab(self, tab) -> None:
        pad = {"padx": 10, "pady": (8, 0)}
        root = ttk.Frame(tab)
        root.pack(fill=tk.BOTH, expand=True, padx=6, pady=(2, 8))

        src_outer, src_fr = self._make_section(root, "要处理的文件")
        src_outer.pack(fill=tk.X, **pad)
        ttk.Label(
            src_fr, text="使用「图片转 PDF」标签页里的文件列表：", style="Card.TLabel"
        ).pack(side=tk.LEFT)
        ttk.Label(src_fr, textvariable=self._count_var, style="Count.TLabel").pack(side=tk.LEFT, padx=(4, 0))
        ttk.Button(src_fr, text="去管理文件列表 →", command=lambda: self.select_tab("pdf")).pack(side=tk.RIGHT)
        ttk.Button(src_fr, text="＋ 添加文件夹…", command=self.add_folder).pack(side=tk.RIGHT, padx=6)

        set_outer, set_fr = self._make_section(root, "OCR 与翻译设定")
        set_outer.pack(fill=tk.X, **pad)
        set_fr.columnconfigure(2, weight=1)
        ttk.Label(set_fr, text="Ollama 模型：", style="Card.TLabel").grid(row=0, column=0, sticky="w", pady=3)
        self.ollama_model_var = tk.StringVar(value=resolve_ollama_model_choice())
        self._ollama_model_combo = ttk.Combobox(
            set_fr, textvariable=self.ollama_model_var, width=30, state="readonly"
        )
        self._ollama_model_combo.grid(row=0, column=1, sticky="w", pady=3)
        self._ollama_model_combo.bind("<<ComboboxSelected>>", self._on_ollama_model_selected)
        ttk.Button(set_fr, text="刷新模型列表", command=self._refresh_ollama_model_combo_async).grid(
            row=0, column=2, sticky="w", padx=8, pady=3
        )
        ttk.Label(set_fr, text="OCR 引擎：", style="Card.TLabel").grid(row=1, column=0, sticky="w", pady=3)
        self.ocr_engine_var = tk.StringVar(value=resolve_ocr_engine_choice())
        self._ocr_engine_combo = ttk.Combobox(
            set_fr, textvariable=self.ocr_engine_var, values=["paddle", "easyocr"], width=12, state="readonly"
        )
        self._ocr_engine_combo.grid(row=1, column=1, sticky="w", pady=3)
        self._ocr_engine_combo.bind("<<ComboboxSelected>>", self._on_ocr_engine_selected)
        ttk.Label(set_fr, text="默认 paddle，失败时自动回退 easyocr", style="Muted.TLabel").grid(
            row=1, column=2, sticky="w", padx=8, pady=3
        )
        ds_row = ttk.Frame(set_fr, style="Card.TFrame")
        ds_row.grid(row=2, column=0, columnspan=3, sticky="w", pady=3)
        self.ocr_downscale_var = tk.BooleanVar(value=get_ocr_downscale_enabled_config())
        ttk.Checkbutton(
            ds_row, text="OCR 前降采样，最长边：", variable=self.ocr_downscale_var,
            command=self._on_ocr_downscale_toggle,
        ).pack(side=tk.LEFT)
        self.ocr_downscale_max_var = tk.StringVar(value=str(get_ocr_downscale_max_long_side_config()))
        self._ocr_downscale_entry = ttk.Entry(ds_row, width=7, textvariable=self.ocr_downscale_max_var)
        self._ocr_downscale_entry.pack(side=tk.LEFT, padx=(4, 4))
        self._ocr_downscale_entry.bind("<FocusOut>", self._on_ocr_downscale_max_commit)
        self._ocr_downscale_entry.bind("<Return>", self._on_ocr_downscale_max_commit)
        ttk.Label(ds_row, text="像素（默认关；大图 OCR 更快，默认 1600）", style="Muted.TLabel").pack(side=tk.LEFT)
        self._sync_ocr_downscale_entry_state()

        act_outer, act_fr = self._make_section(root, "一键翻译并导出", export=True)
        act_outer.pack(fill=tk.X, **pad)
        self._translate_export_btn = ttk.Button(
            act_fr, text="本地翻译后导出 PDF…", command=self.export_pdf_translated, style="Primary.TButton"
        )
        self._translate_export_btn.pack(side=tk.LEFT)
        ttk.Label(
            act_fr,
            text="OCR 识别英文 → Ollama 翻译成中文 → 写入 translated_zh/（不覆盖原图，跳过 PDF/GIF）→ 生成 PDF",
            style="Muted.TLabel", wraplength=560, justify=tk.LEFT,
        ).pack(side=tk.LEFT, padx=(12, 0), fill=tk.X, expand=True)

        step_outer, step_fr = self._make_section(root, "分步处理（可以在中间手动修改或用外部工具翻译）")
        step_outer.pack(fill=tk.X, **pad)
        steps = ttk.Frame(step_fr, style="Card.TFrame")
        steps.pack(fill=tk.X)
        for c in range(3):
            steps.columnconfigure(c, weight=1, uniform="step")
        self._ocr_export_btn = ttk.Button(steps, text="① 导出英文 OCR 文本", command=self.export_ocr_english_txt)
        self._ocr_export_btn.grid(row=0, column=0, sticky="ew", padx=(0, 4))
        self._ocr_translate_btn = ttk.Button(steps, text="② 本地翻译 OCR 文本", command=self.translate_ocr_english_txt)
        self._ocr_translate_btn.grid(row=0, column=1, sticky="ew", padx=4)
        self._ocr_import_btn = ttk.Button(steps, text="③ 导入译文并生成图 / PDF", command=self.import_translated_txt)
        self._ocr_import_btn.grid(row=0, column=2, sticky="ew", padx=(4, 0))
        ttk.Label(
            step_fr,
            text="TXT 里每页以 ===PAGE NNN=== 分隔；第 ② 步也可以换成任意外部翻译，再在第 ③ 步导入。",
            style="Muted.TLabel", wraplength=900, justify=tk.LEFT,
        ).pack(anchor=tk.W, pady=(8, 0))
        cancel = ttk.Button(step_fr, text="取消当前任务", command=self.cancel_export, state=tk.DISABLED)
        cancel.pack(anchor=tk.W, pady=(8, 0))
        self._cancel_btns.append(cancel)

    # ---------------------------------------------------------- tabs: plumbing
    PANEL_CLASSES = {"video": "VideoDownloadPanel", "gallery": "GalleryDownloadPanel", "compress": "VideoCompressPanel", "translate": "VideoTranslatePanel", "tts": "NovelTtsPanel"}

    def _current_tab_key(self) -> str:
        nb = self._notebook
        if nb is None:
            return "pdf"
        try:
            cur = nb.select()
        except tk.TclError:
            return "pdf"
        for key, fr in self._tab_frames.items():
            if str(fr) == str(cur):
                return key
        return "pdf"

    def select_tab(self, key: str) -> None:
        if self._notebook is None or key not in self._tab_frames:
            return
        try:
            self._notebook.select(self._tab_frames[key])
        except tk.TclError:
            return
        # <<NotebookTabChanged>> does not fire when the tab is already selected.
        self._on_tab_changed()

    def _on_tab_changed(self, _event=None) -> None:
        key = self._current_tab_key()
        if key in self.PANEL_CLASSES:
            panel = self._ensure_panel(key)
            if panel is not None:
                panel.on_shown()
        try:
            set_ui_last_tab_config(key)
        except Exception:
            pass

    def _ensure_panel(self, key: str) -> Optional["ToolPanel"]:
        """Build a tool tab on first use (keeps startup fast; no install prompts until opened)."""
        panel = self._panels.get(key)
        if panel is not None:
            return panel
        tab = self._tab_bodies.get(key)
        if tab is None:
            return None
        cls = globals()[self.PANEL_CLASSES[key]]
        try:
            panel = cls(tab, self)
        except Exception as e:
            traceback.print_exc()
            for child in tab.winfo_children():
                child.destroy()
            ttk.Label(
                tab, text=f"无法打开「{UI_TAB_TITLES[key]}」：{type(e).__name__}: {e}",
                wraplength=800, justify=tk.LEFT,
            ).pack(padx=20, pady=20, anchor=tk.W)
            self._set_status(f"无法打开「{UI_TAB_TITLES[key]}」：{e}")
            return None
        panel.pack(fill=tk.BOTH, expand=True)
        self._panels[key] = panel
        if key in ("video", "compress", "translate", "tts"):
            self._register_extra_drop_targets(panel.drop_targets())
        return panel

    # cookies views shared by 视频下载 / 图集下载
    def register_cookies_view(self, view) -> None:
        self._cookies_views.append(view)

    def refresh_cookies_views(self) -> None:
        alive = []
        for v in self._cookies_views:
            try:
                if v.winfo_exists():
                    v.refresh()
                    alive.append(v)
            except tk.TclError:
                continue
        self._cookies_views = alive

    def _running_jobs(self) -> List[str]:
        jobs: List[str] = []
        if self._exporting:
            where = UI_TAB_TITLES.get(self._job_tab or "pdf", "导出")
            jobs.append(f"{where}：处理中")
        for key in UI_TAB_KEYS:
            panel = self._panels.get(key)
            if panel is not None and panel.is_busy():
                jobs.append(panel.job_summary() or f"{UI_TAB_TITLES[key]}：运行中")
        return jobs

    def _refresh_jobs_indicator(self) -> None:
        """Status bar (right) + tab titles show which tabs still have jobs running."""
        if self._closing:
            return
        try:
            jobs = self._running_jobs()
            if self._jobs_var is not None:
                self._jobs_var.set(("● " + "   ● ".join(jobs)) if jobs else "")
            nb = self._notebook
            if nb is not None:
                for key, fr in self._tab_frames.items():
                    panel = self._panels.get(key)
                    busy = (panel is not None and panel.is_busy()) or (
                        self._exporting and key == (self._job_tab or "pdf")
                    )
                    title = UI_TAB_TITLES[key] + ("  ●" if busy else "")
                    if nb.tab(fr, "text") != title:
                        nb.tab(fr, text=title)
        except tk.TclError:
            return
        except Exception:
            traceback.print_exc()
        try:
            self.after(800, self._refresh_jobs_indicator)
        except tk.TclError:
            pass

    # ---------------------------------------------------------- window state
    def _fit_topbar_subtitle(self, top, sub) -> None:
        try:
            need = sub.winfo_reqwidth() + 360
            if top.winfo_width() < need:
                if sub.winfo_manager():
                    sub.pack_forget()
            elif not sub.winfo_manager():
                sub.pack(side=tk.LEFT, padx=(12, 0), pady=(4, 0))
        except tk.TclError:
            pass

    def _apply_initial_geometry(self) -> None:
        """启动时决定窗口大小/位置，然后显示窗口。

        * 有上次保存的大小：按「工作区（扣掉任务栏）+ 所有显示器」校正后使用；
        * 没有：用当前标签页内容所需大小（实测窗口外框占用后计算），不小于 1180x880，
          不超过工作区，并在工作区居中。
        """
        geom, zoomed = get_ui_window_config()
        try:
            self.update_idletasks()
            area = ui_scroll.work_area(self)
            virt = ui_scroll.virtual_screen(self)
            g = parse_geometry(geom) if geom else None
            if g is not None and (g[0] < self.WIN_SAVED_MIN_W or g[1] < self.WIN_SAVED_MIN_H):
                g = None  # 上次保存的窗口太小（会遮住按钮）就不沿用，改按内容自动算大小
            if g is not None:
                w, h, x, y = g
            else:
                w, h = self._measure_default_size(area)
                x = y = None
            w, h, x, y = ui_scroll.fit_geometry_to_area(w, h, x, y, area, virt, self.WIN_MIN_W, self.WIN_MIN_H)
            self.geometry(f"{w}x{h}+{x}+{y}")
        except tk.TclError:
            self.geometry(f"{self.WIN_FLOOR_W}x{self.WIN_FLOOR_H}")
        try:
            self.attributes("-alpha", 1.0)
        except tk.TclError:
            pass
        self.deiconify()
        if zoomed and sys.platform == "win32":
            try:
                self.state("zoomed")
            except tk.TclError:
                pass

    def _measure_default_size(self, area) -> Tuple[int, int]:
        """透明地先显示一次，量出窗口外框占用，再算出能装下当前标签页内容的大小。"""
        sf = self._tab_scrolls.get(self._current_tab_key())
        pw = min(self.WIN_FLOOR_W, area[2])
        ph = min(self.WIN_FLOOR_H, area[3])
        chrome_w, chrome_h = 60, 200
        try:
            self.attributes("-alpha", 0.0)
            self.geometry(f"{pw}x{ph}+{area[0]}+{area[1]}")
            self.deiconify()
            self.update()
            if sf is not None:
                chrome_w = self.winfo_width() - sf.winfo_width() + sf.vsb.winfo_reqwidth()
                chrome_h = self.winfo_height() - sf.winfo_height() + sf.hsb.winfo_reqheight()
            self.withdraw()
        except tk.TclError:
            pass
        req_w = (sf.inner.winfo_reqwidth() if sf else 0) + max(0, chrome_w)
        req_h = (sf.inner.winfo_reqheight() if sf else 0) + max(0, chrome_h)
        return ui_scroll.compute_default_size(
            req_w, req_h, area[2], area[3], self.WIN_MIN_W, self.WIN_MIN_H,
            self.WIN_FLOOR_W, self.WIN_FLOOR_H,
        )

    def _save_window_state(self) -> None:
        try:
            zoomed = self.state() == "zoomed"
            geom = None if zoomed else self.wm_geometry()
            set_ui_window_config(geom, zoomed)
            set_ui_last_tab_config(self._current_tab_key())
        except Exception:
            traceback.print_exc()

    def _on_app_close(self) -> None:
        jobs = self._running_jobs()
        if jobs:
            if not messagebox.askyesno(
                "仍有任务在运行",
                "以下任务还没完成：\n\n" + "\n".join(f"• {j}" for j in jobs)
                + "\n\n退出会取消这些任务（视频压缩 / 小说朗读下次可从已完成的分段继续）。确定退出吗？",
                parent=self,
            ):
                return
        self._closing = True
        self._save_window_state()
        if self._exporting:
            self._cancel_event.set()
        for panel in list(self._panels.values()):
            try:
                panel.shutdown()
            except Exception:
                traceback.print_exc()
        # give cancel threads (taskkill) a moment without freezing forever
        deadline = time.monotonic() + 3.0
        for t in threading.enumerate():
            if t.name.endswith("-cancel") and t.is_alive():
                t.join(timeout=max(0.0, deadline - time.monotonic()))
        self.destroy()

    # ---------------------------------------------------------- 设定 (global settings)
    def open_output_folder(self) -> None:
        try:
            self.output_dir.mkdir(parents=True, exist_ok=True)
            open_folder_in_explorer(self.output_dir)
        except Exception as e:
            messagebox.showerror("打开失败", str(e), parent=self)

    def open_settings(self) -> None:
        win = self._settings_win
        if win is not None:
            try:
                if win.winfo_exists():
                    win.deiconify()
                    win.lift()
                    win.focus_set()
                    return
            except tk.TclError:
                pass
        import video_dl

        win = tk.Toplevel(self)
        self._settings_win = win
        win.title("设定")
        win.transient(self)
        win.configure(background=self.UI_BG)
        win.resizable(False, False)
        root = ttk.Frame(win, padding=(8, 8, 8, 8))
        root.pack(fill=tk.BOTH, expand=True)
        pad = {"padx": 6, "pady": (6, 0)}

        out_outer, out_fr = self._make_section(root, "默认导出文件夹（生成 PDF / 翻译结果）")
        out_outer.pack(fill=tk.X, **pad)
        ttk.Label(out_fr, textvariable=self.output_dir_label_var, style="Card.TLabel", wraplength=480).pack(
            side=tk.LEFT, fill=tk.X, expand=True
        )
        ttk.Button(out_fr, text="打开", command=self.open_output_folder).pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Button(out_fr, text="更改…", command=self.set_default_output_folder).pack(side=tk.RIGHT)

        ck_outer, ck_fr = self._make_section(root, "Cookies 文件夹（视频下载 / 图集下载共用）")
        ck_outer.pack(fill=tk.X, **pad)
        ck_dir = video_dl.tool_cookies_dir()
        ttk.Label(ck_fr, text=str(ck_dir), style="Card.TLabel", wraplength=480).pack(side=tk.LEFT, fill=tk.X, expand=True)

        def _open_ck() -> None:
            try:
                ck_dir.mkdir(parents=True, exist_ok=True)
                open_folder_in_explorer(ck_dir)
            except Exception as e:
                messagebox.showerror("打开失败", str(e), parent=win)

        ttk.Button(ck_fr, text="打开", command=_open_ck).pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Button(ck_fr, text="管理 Cookies…", command=lambda: (self.select_tab("video"), win.destroy())).pack(
            side=tk.RIGHT
        )


        tts_outer, tts_fr = self._make_section(root, "小说朗读（IndexTTS2 / CosyVoice2）")
        tts_outer.pack(fill=tk.X, **pad)
        tts_root_var = tk.StringVar(value=str(get_tts_root_config()))
        tts_out_var = tk.StringVar(value=str(get_tts_output_dir_config()))
        tts_wav_var = tk.BooleanVar(value=bool(get_tts_export_wav_config()))

        r_root = ttk.Frame(tts_fr, style="Card.TFrame")
        r_root.pack(fill=tk.X)
        ttk.Label(r_root, text="CosyVoice 目录：", style="Card.TLabel", width=14).pack(side=tk.LEFT)
        ttk.Label(r_root, textvariable=tts_root_var, style="Card.TLabel", wraplength=340).pack(
            side=tk.LEFT, fill=tk.X, expand=True
        )

        def _pick_tts_root() -> None:
            d = filedialog.askdirectory(
                parent=win, title="选择 CosyVoice / TTS 根目录", initialdir=tts_root_var.get()
            )
            if d:
                tts_root_var.set(str(set_tts_root_config(Path(d))))
                _refresh_tts_panel()

        def _open_tts_root() -> None:
            try:
                p = get_tts_root_config()
                p.mkdir(parents=True, exist_ok=True)
                open_folder_in_explorer(p)
            except Exception as e:
                messagebox.showerror("打开失败", str(e), parent=win)

        ttk.Button(r_root, text="打开", command=_open_tts_root).pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Button(r_root, text="更改…", command=_pick_tts_root).pack(side=tk.RIGHT)

        itts_root_var = tk.StringVar(value=str(get_indextts_root_config()))
        r_itts = ttk.Frame(tts_fr, style="Card.TFrame")
        r_itts.pack(fill=tk.X, pady=(6, 0))
        ttk.Label(r_itts, text="IndexTTS2 目录：", style="Card.TLabel", width=14).pack(side=tk.LEFT)
        ttk.Label(r_itts, textvariable=itts_root_var, style="Card.TLabel", wraplength=340).pack(
            side=tk.LEFT, fill=tk.X, expand=True
        )

        def _pick_itts_root() -> None:
            d = filedialog.askdirectory(
                parent=win, title="选择 IndexTTS2 目录", initialdir=itts_root_var.get()
            )
            if d:
                itts_root_var.set(str(set_indextts_root_config(Path(d))))
                _refresh_tts_panel()

        def _open_itts_root() -> None:
            try:
                open_folder_in_explorer(get_indextts_root_config())
            except Exception as e:
                messagebox.showerror("打开失败", str(e), parent=win)

        ttk.Button(r_itts, text="打开", command=_open_itts_root).pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Button(r_itts, text="更改…", command=_pick_itts_root).pack(side=tk.RIGHT)

        r_out = ttk.Frame(tts_fr, style="Card.TFrame")
        r_out.pack(fill=tk.X, pady=(6, 0))
        ttk.Label(r_out, text="朗读输出目录：", style="Card.TLabel", width=14).pack(side=tk.LEFT)
        ttk.Label(r_out, textvariable=tts_out_var, style="Card.TLabel", wraplength=340).pack(
            side=tk.LEFT, fill=tk.X, expand=True
        )

        def _pick_tts_out() -> None:
            d = filedialog.askdirectory(
                parent=win, title="选择小说朗读输出目录", initialdir=tts_out_var.get()
            )
            if d:
                tts_out_var.set(str(set_tts_output_dir_config(Path(d))))
                _refresh_tts_panel()

        def _open_tts_out() -> None:
            try:
                p = get_tts_output_dir_config()
                p.mkdir(parents=True, exist_ok=True)
                open_folder_in_explorer(p)
            except Exception as e:
                messagebox.showerror("打开失败", str(e), parent=win)

        def _refresh_tts_panel() -> None:
            panel = self._panels.get("tts")
            if panel is not None and hasattr(panel, "refresh_from_config"):
                panel.refresh_from_config()

        ttk.Button(r_out, text="打开", command=_open_tts_out).pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Button(r_out, text="更改…", command=_pick_tts_out).pack(side=tk.RIGHT)

        r_wav = ttk.Frame(tts_fr, style="Card.TFrame")
        r_wav.pack(fill=tk.X, pady=(6, 0))
        ttk.Checkbutton(
            r_wav, text="同时导出 wav", variable=tts_wav_var,
            command=lambda: (set_tts_export_wav_config(bool(tts_wav_var.get())), _refresh_tts_panel()),
        ).pack(side=tk.LEFT)
        ttk.Label(
            r_wav, text="Ollama 模型在「小说朗读」或「OCR 翻译」页选择，两边共用。",
            style="Muted.TLabel", wraplength=420,
        ).pack(side=tk.LEFT, padx=(12, 0))

        look_outer, look_fr = self._make_section(root, "外观（重新打开程序后生效）")
        look_outer.pack(fill=tk.X, **pad)
        theme_var = tk.StringVar(value=get_ui_theme_config())
        size_var = tk.StringVar(value=get_ui_font_size_config())
        r1 = ttk.Frame(look_fr, style="Card.TFrame")
        r1.pack(fill=tk.X)
        ttk.Label(r1, text="主题：", style="Card.TLabel", width=6).pack(side=tk.LEFT)
        for val, lab in (("light", "浅色"), ("dark", "深色")):
            ttk.Radiobutton(
                r1, text=lab, value=val, variable=theme_var,
                command=lambda: set_ui_theme_config(theme_var.get()),
            ).pack(side=tk.LEFT, padx=(0, 12))
        r2 = ttk.Frame(look_fr, style="Card.TFrame")
        r2.pack(fill=tk.X, pady=(6, 0))
        ttk.Label(r2, text="字号：", style="Card.TLabel", width=6).pack(side=tk.LEFT)
        for val, lab in (("normal", "标准"), ("large", "大")):
            ttk.Radiobutton(
                r2, text=lab, value=val, variable=size_var,
                command=lambda: set_ui_font_size_config(size_var.get()),
            ).pack(side=tk.LEFT, padx=(0, 12))

        misc_outer, misc_fr = self._make_section(root, "其他")
        misc_outer.pack(fill=tk.X, **pad)
        ttk.Button(misc_fr, text="创建桌面快捷方式", command=self.create_shortcut).pack(side=tk.LEFT)
        ttk.Label(
            misc_fr, text=f"配置文件：{config_path()}", style="Muted.TLabel", wraplength=360
        ).pack(side=tk.LEFT, padx=(12, 0))

        btns = ttk.Frame(root)
        btns.pack(fill=tk.X, padx=6, pady=(10, 2))
        ttk.Button(btns, text="关闭", command=win.destroy, style="Primary.TButton").pack(side=tk.RIGHT)
        win.bind("<Escape>", lambda e: win.destroy())
        win.update_idletasks()
        try:
            x = self.winfo_rootx() + max(0, (self.winfo_width() - win.winfo_reqwidth()) // 2)
            y = self.winfo_rooty() + max(0, (self.winfo_height() - win.winfo_reqheight()) // 3)
            win.geometry(f"+{x}+{y}")
        except tk.TclError:
            pass

    def _update_count_label(self) -> None:
        if self._count_var is None:
            return
        n = len(self.paths)
        n_img = sum(1 for p in self.paths if is_image(p))
        n_pdf = sum(1 for p in self.paths if is_pdf(p))
        self._count_var.set(f"共 {n} 项（图 {n_img} / PDF {n_pdf}）")

    # ---------------------------------------------------------- view modes
    def _current_view(self) -> str:
        if self.view_mode_var is None:
            return self.VIEW_LIST
        return self.view_mode_var.get() or self.VIEW_LIST

    def _on_view_mode_change(self) -> None:
        # Radio already updated view_mode_var; sync selection from the panel still mapped.
        if self._list_frame is not None and self._list_frame.winfo_ismapped():
            if self.listbox is not None:
                try:
                    self._selected = set(self.listbox.curselection())
                except tk.TclError:
                    pass
        if self._current_view() == self.VIEW_THUMB:
            self._show_thumb_view()
        else:
            self._show_list_view()
        self._refresh_view(keep_selection=True)
        mode_zh = "缩略图" if self._current_view() == self.VIEW_THUMB else "列表"
        self._set_status(f"已切换到「{mode_zh}」视图，共 {len(self.paths)} 项。")

    def _show_list_view(self) -> None:
        if self._thumb_outer is not None:
            self._thumb_outer.pack_forget()
        if self._list_frame is not None:
            self._list_frame.pack(fill=tk.BOTH, expand=True)

    def _show_thumb_view(self) -> None:
        if self._list_frame is not None:
            self._list_frame.pack_forget()
        if self._thumb_outer is not None:
            self._thumb_outer.pack(fill=tk.BOTH, expand=True)

    def _get_selection(self) -> List[int]:
        if self._current_view() == self.VIEW_LIST and self.listbox is not None:
            try:
                return list(self.listbox.curselection())
            except tk.TclError:
                return sorted(self._selected)
        return sorted(i for i in self._selected if 0 <= i < len(self.paths))

    def _set_selection(
        self, indices: Sequence[int], *, see: Optional[int] = None
    ) -> None:
        valid = {i for i in indices if isinstance(i, int) and 0 <= i < len(self.paths)}
        self._selected = valid
        if self.listbox is not None:
            self.listbox.selection_clear(0, tk.END)
            for idx in valid:
                self.listbox.selection_set(idx)
            if see is not None and 0 <= see < len(self.paths):
                self.listbox.see(see)
        self._paint_thumb_selection()
        if see is not None and self._current_view() == self.VIEW_THUMB:
            self._thumb_see(see)

    def _on_listbox_select(self, _event=None) -> None:
        if self.listbox is None:
            return
        try:
            self._selected = set(self.listbox.curselection())
        except tk.TclError:
            pass

    def _refresh_list(self, keep_selection: bool = False) -> None:
        """兼容旧名：刷新当前视图。"""
        self._refresh_view(keep_selection=keep_selection)

    def _refresh_view(self, keep_selection: bool = False) -> None:
        if keep_selection:
            sel = self._get_selection()
            if not sel:
                sel = sorted(self._selected)
        else:
            sel = sorted(i for i in self._selected if 0 <= i < len(self.paths))
        if self.listbox is not None:
            self.listbox.delete(0, tk.END)
            for i, path in enumerate(self.paths, start=1):
                kind = "PDF" if is_pdf(path) else "图"
                self.listbox.insert(tk.END, f"{i}. [{kind}] {path.name}  —  {path}")
        if self._current_view() == self.VIEW_THUMB:
            self._rebuild_thumb_grid()
        self._set_selection(sel)
        self._update_count_label()

    # ------------------------------------------------------- thumbnails
    def _ensure_placeholders(self) -> None:
        if self._placeholder_photo is not None:
            return
        if ImageTk is None or ImageDraw is None:
            raise RuntimeError("缩略图需要 Pillow 的 ImageTk / ImageDraw 支持。")
        size = self.THUMB_PX
        # Generic image placeholder
        img = Image.new("RGB", (size, size), (230, 230, 230))
        draw = ImageDraw.Draw(img)
        draw.rectangle([4, 4, size - 5, size - 5], outline=(160, 160, 160), width=2)
        draw.line([(20, size - 30), (size // 2, 40), (size - 20, size - 30)], fill=(160, 160, 160), width=2)
        self._placeholder_photo = ImageTk.PhotoImage(img)
        # PDF placeholder
        pdf = Image.new("RGB", (size, size), (245, 235, 230))
        d2 = ImageDraw.Draw(pdf)
        d2.rectangle([12, 8, size - 12, size - 8], fill=(255, 255, 255), outline=(180, 60, 60), width=2)
        try:
            font = ImageFont.load_default()
        except Exception:
            font = None
        text = "PDF"
        if font is not None:
            bbox = d2.textbbox((0, 0), text, font=font)
            tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
            d2.text(((size - tw) / 2, (size - th) / 2), text, fill=(180, 60, 60), font=font)
        else:
            d2.text((size // 2 - 10, size // 2 - 5), text, fill=(180, 60, 60))
        self._pdf_placeholder_photo = ImageTk.PhotoImage(pdf)

    def _thumb_cache_key(self, path: Path) -> str:
        try:
            st = path.stat()
            return f"{path.resolve()}|{st.st_mtime_ns}|{st.st_size}|{self.THUMB_PX}"
        except OSError:
            return f"{path}|missing|{self.THUMB_PX}"

    def _make_thumb_image(self, path: Path) -> "ImageTk.PhotoImage":
        self._ensure_placeholders()
        key = self._thumb_cache_key(path)
        cached = self._thumb_cache.get(key)
        if cached is not None:
            return cached
        if is_pdf(path):
            assert self._pdf_placeholder_photo is not None
            self._thumb_cache[key] = self._pdf_placeholder_photo
            return self._pdf_placeholder_photo
        if not is_image(path):
            assert self._placeholder_photo is not None
            self._thumb_cache[key] = self._placeholder_photo
            return self._placeholder_photo
        try:
            with Image.open(path) as im:
                im.load()
                im = im.convert("RGB") if im.mode not in ("RGB", "L") else im.convert("RGB")
                im.thumbnail((self.THUMB_PX, self.THUMB_PX), getattr(Image, "Resampling", Image).LANCZOS)
                canvas = Image.new("RGB", (self.THUMB_PX, self.THUMB_PX), (245, 245, 245))
                ox = (self.THUMB_PX - im.width) // 2
                oy = (self.THUMB_PX - im.height) // 2
                canvas.paste(im, (ox, oy))
                photo = ImageTk.PhotoImage(canvas)
        except Exception:
            assert self._placeholder_photo is not None
            photo = self._placeholder_photo
        self._thumb_cache[key] = photo
        # Bound cache size
        if len(self._thumb_cache) > 400:
            # drop arbitrary older keys (keep placeholders)
            drop = [k for k in self._thumb_cache if k not in (key,)]
            for k in drop[:100]:
                self._thumb_cache.pop(k, None)
        return photo

    def _on_thumb_canvas_configure(self, event) -> None:
        if self._thumb_canvas is None:
            return
        self._thumb_canvas.itemconfigure(self._thumb_window, width=event.width)
        # Re-flow columns when width changes
        if self._current_view() == self.VIEW_THUMB and self._thumb_widgets:
            self._reflow_thumb_grid()

    def _thumb_cols(self) -> int:
        if self._thumb_canvas is None:
            return self.THUMB_COLS_MIN
        w = max(self._thumb_canvas.winfo_width(), 200)
        cell = self.THUMB_PX + 24 + self.THUMB_PAD * 2
        return max(self.THUMB_COLS_MIN, w // cell)

    def _rebuild_thumb_grid(self) -> None:
        if self._thumb_inner is None:
            return
        self._cancel_thumb_loads()
        for child in self._thumb_inner.winfo_children():
            child.destroy()
        self._thumb_widgets = []
        self._ensure_placeholders()
        assert self._placeholder_photo is not None
        for i, path in enumerate(self.paths):
            cell = tk.Frame(self._thumb_inner, background=self.UI_THUMB_BG, padx=4, pady=4)
            border = tk.Frame(cell, bd=2, relief=tk.GROOVE, background=self.UI_THUMB_CELL)
            border.pack(fill=tk.BOTH, expand=True)
            img_lbl = tk.Label(
                border,
                image=self._placeholder_photo
                if not is_pdf(path)
                else self._pdf_placeholder_photo,
                background=self.UI_THUMB_IMG,
                width=self.THUMB_PX,
                height=self.THUMB_PX,
            )
            img_lbl.pack(padx=2, pady=2)
            kind = "PDF" if is_pdf(path) else "图"
            name = path.name
            if len(name) > 22:
                name = name[:10] + "…" + name[-9:]
            caption = f"{i + 1}. [{kind}] {name}"
            cap_lbl = tk.Label(
                border,
                text=caption,
                wraplength=self.THUMB_PX + 8,
                justify=tk.CENTER,
                background=self.UI_THUMB_CELL,
                foreground=self.UI_TEXT,
                font=self._font(-2),
            )
            cap_lbl.pack(fill=tk.X, padx=2, pady=(0, 2))
            for w in (cell, border, img_lbl, cap_lbl):
                w.bind("<Button-1>", lambda e, idx=i: self._on_thumb_click(e, idx))
                w.bind("<Double-Button-1>", lambda e, idx=i: self._on_thumb_double_click(idx))
                w.bind("<Control-Button-1>", lambda e, idx=i: self._on_thumb_click(e, idx))
                w.bind("<Shift-Button-1>", lambda e, idx=i: self._on_thumb_click(e, idx))
            self._thumb_widgets.append(
                {
                    "index": i,
                    "path": path,
                    "cell": cell,
                    "border": border,
                    "img_lbl": img_lbl,
                    "cap_lbl": cap_lbl,
                    "loaded": False,
                }
            )
        self._reflow_thumb_grid()
        self._paint_thumb_selection()
        self._thumb_pending = list(range(len(self.paths)))
        self._schedule_thumb_loads()

    def _reflow_thumb_grid(self) -> None:
        if not self._thumb_widgets:
            return
        cols = self._thumb_cols()
        for i, info in enumerate(self._thumb_widgets):
            r, c = divmod(i, cols)
            info["cell"].grid(row=r, column=c, padx=self.THUMB_PAD, pady=self.THUMB_PAD, sticky="n")
        if self._thumb_canvas is not None:
            self._thumb_canvas.update_idletasks()
            self._thumb_canvas.configure(scrollregion=self._thumb_canvas.bbox("all"))

    def _paint_thumb_selection(self) -> None:
        for info in self._thumb_widgets:
            idx = info["index"]
            border: tk.Frame = info["border"]
            cap: tk.Label = info["cap_lbl"]
            if idx in self._selected:
                border.configure(background=self.UI_SELECT, bd=3, relief=tk.SOLID)
                cap.configure(background=self.UI_SELECT, foreground="#ffffff")
            else:
                border.configure(background=self.UI_THUMB_CELL, bd=2, relief=tk.GROOVE)
                cap.configure(background=self.UI_THUMB_CELL, foreground=self.UI_TEXT)

    def _on_thumb_click(self, event, idx: int) -> None:
        if self._exporting:
            return
        ctrl = bool(event.state & 0x0004) or bool(event.state & 0x0008)  # Control / Command
        shift = bool(event.state & 0x0001)
        if shift and self._sel_anchor is not None:
            a, b = sorted((self._sel_anchor, idx))
            self._selected = set(range(a, b + 1))
        elif ctrl:
            if idx in self._selected:
                self._selected.discard(idx)
            else:
                self._selected.add(idx)
            self._sel_anchor = idx
        else:
            self._selected = {idx}
            self._sel_anchor = idx
        self._set_selection(self._selected, see=idx)

    def _on_thumb_double_click(self, idx: int) -> None:
        if self._exporting:
            return
        self._selected = {idx}
        self._sel_anchor = idx
        self._set_selection(self._selected)
        # Temporarily ensure listbox also has selection for dialog flow
        self._on_list_double_click()

    def _thumb_see(self, idx: int) -> None:
        if not (0 <= idx < len(self._thumb_widgets)) or self._thumb_canvas is None:
            return
        cell = self._thumb_widgets[idx]["cell"]
        self._thumb_canvas.update_idletasks()
        y = cell.winfo_y()
        h = max(self._thumb_inner.winfo_height(), 1) if self._thumb_inner else 1
        ch = max(self._thumb_canvas.winfo_height(), 1)
        # fraction so cell is in view
        top = max(0.0, (y - 10) / max(h - ch, 1))
        self._thumb_canvas.yview_moveto(top)

    def _cancel_thumb_loads(self) -> None:
        if self._thumb_load_job is not None:
            try:
                self.after_cancel(self._thumb_load_job)
            except Exception:
                pass
            self._thumb_load_job = None
        self._thumb_pending = []

    def _schedule_thumb_loads(self) -> None:
        if self._thumb_load_job is not None:
            return
        self._thumb_load_job = self.after(10, self._load_next_thumbs)

    def _load_next_thumbs(self) -> None:
        self._thumb_load_job = None
        if self._current_view() != self.VIEW_THUMB:
            return
        batch = 6
        loaded_any = False
        while batch > 0 and self._thumb_pending:
            idx = self._thumb_pending.pop(0)
            batch -= 1
            if idx >= len(self._thumb_widgets):
                continue
            info = self._thumb_widgets[idx]
            if info.get("loaded"):
                continue
            path = info["path"]
            photo = self._make_thumb_image(path)
            try:
                info["img_lbl"].configure(image=photo)
                info["img_lbl"].image = photo  # keep ref
                info["loaded"] = True
                loaded_any = True
            except tk.TclError:
                pass
        if self._thumb_pending:
            self._thumb_load_job = self.after(15, self._load_next_thumbs)
        elif loaded_any:
            pass

    def _on_thumb_mousewheel(self, event) -> None:
        if self._thumb_canvas is None:
            return
        if getattr(event, "num", None) == 4 or getattr(event, "delta", 0) > 0:
            self._thumb_canvas.yview_scroll(-1, "units")
        elif getattr(event, "num", None) == 5 or getattr(event, "delta", 0) < 0:
            self._thumb_canvas.yview_scroll(1, "units")

    def _bind_thumb_wheel(self, _event=None) -> None:
        # 滚轮由 ui_scroll.install_wheel_dispatch 统一分发：鼠标在缩略图区域时调用 _wheel_handler。
        # （不再 bind_all / unbind_all，避免把整个窗口的滚轮分发顶掉。）
        return

    def _unbind_thumb_wheel(self, _event=None) -> None:
        return

    # ----------------------------------------------------------- status
    def _set_status(self, msg: str) -> None:
        if self.status is not None:
            self.status.set(msg)
        self.update_idletasks()

    def _update_source_folder_from_paths(self) -> None:
        """根据当前列表推断 source_folder（同一目录则视为该文件夹）。"""
        if not self.paths:
            self.source_folder = None
            return
        parents = {p.resolve().parent for p in self.paths}
        if len(parents) == 1:
            self.source_folder = next(iter(parents))
        else:
            self.source_folder = None


    def _setup_file_drop(self) -> None:
        """Enable Windows shell drag-and-drop onto the file list / window.

        Prefer ``tkinterdnd2`` (OLE IDropTarget via tkdnd) when installed —
        callbacks run inside Tcl and are safe. Fallback: subclass HWND with
        WM_DROPFILES, but never call Tk from the WndProc (enqueue only; a
        poller started here drains onto the Tk thread). Calling ``after`` from
        WndProc aborts the process under real Explorer drops.
        """
        if sys.platform != "win32":
            return

        self._drop_path_queue: queue.Queue = queue.Queue()

        def _poll_drop_queue() -> None:
            try:
                while True:
                    paths = self._drop_path_queue.get_nowait()
                    self._safe_add_dropped_paths(paths)
            except queue.Empty:
                pass
            except Exception:
                log_drop_exception("poll_drop_queue")
            try:
                self.after(100, _poll_drop_queue)
            except Exception:
                pass

        if self._try_setup_tkdnd_drop():
            return

        def _callback(files) -> None:
            # WndProc context: enqueue only — never touch Tk here.
            try:
                self._drop_path_queue.put(list(files) if files else [])
            except Exception:
                log_drop_exception("drop_queue_put")

        # Hook classic tk HWNDs only (ttk Frames are unnecessary and riskier).
        targets = []
        for w in (
            self,
            self.listbox,
            getattr(self, "_thumb_canvas", None),
        ):
            if w is not None and w not in targets:
                targets.append(w)

        hooked = 0
        for w in targets:
            try:
                if hook_win_dropfiles(w, _callback):
                    hooked += 1
            except Exception:
                log_drop_exception("_setup_file_drop_target")
        if hooked == 0:
            try:
                path = drop_error_log_path()
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("a", encoding="utf-8") as fh:
                    fh.write(
                        "\n--- %s [hook_win_dropfiles: no targets hooked] ---\n"
                        % time.strftime("%Y-%m-%d %H:%M:%S")
                    )
            except Exception:
                pass
            return

        self.after(100, _poll_drop_queue)

    def _try_setup_tkdnd_drop(self) -> bool:
        """Register OLE drop targets via tkinterdnd2/tkdnd if available."""
        try:
            from tkinterdnd2 import TkinterDnD, DND_FILES
        except ImportError:
            return False
        try:
            TkinterDnD._require(self)
        except Exception:
            log_drop_exception("tkdnd_require")
            return False

        def on_drop(event):
            try:
                data = getattr(event, "data", None) or ""
                paths = list(self.tk.splitlist(data)) if data else []
                # <<Drop>> runs inside Tcl — after() is safe here.
                self.after(0, lambda p=paths: self._safe_add_dropped_paths(p))
            except Exception:
                log_drop_exception("tkdnd_drop")
            return "copy"

        self._tkdnd_on_drop = on_drop
        targets = []
        for w in (
            self,
            self._notebook,
            getattr(self, "_view_container", None),
            getattr(self, "_list_frame", None),
            self.listbox,
            getattr(self, "_thumb_canvas", None),
            getattr(self, "_thumb_outer", None),
        ):
            if w is not None and w not in targets:
                targets.append(w)

        hooked = 0
        for w in targets:
            try:
                w.drop_target_register(DND_FILES)
                w.dnd_bind("<<Drop>>", on_drop)
                hooked += 1
            except Exception:
                log_drop_exception("tkdnd_register_target")
        if hooked == 0:
            return False
        try:
            self._tkdnd_drop_hooked = hooked  # type: ignore[attr-defined]
        except Exception:
            pass
        return True


    def _safe_add_dropped_paths(self, dropped) -> None:
        """Tk-thread wrapper: never let drop handling kill the process."""
        try:
            self.route_dropped_paths(dropped)
        except Exception:
            log_drop_exception("add_dropped_paths")
            try:
                self._set_status(
                    "拖放处理失败，详见 %APPDATA%/img-stitch-pdf/drop_errors.log"
                )
            except Exception:
                pass

    def route_dropped_paths(self, dropped) -> str:
        """Send a drop to the right tab. Returns the tab key that handled it.

        「视频压缩」tab → video files / folders go to the compress list.
        「视频翻译」tab → video files / folders go to the translate list.
        「视频下载」tab → .ts files / folders of .ts go to the TS converter;
        other video files still open「视频压缩」(unchanged).
        「小说朗读」tab → .txt files stay here and are imported.
        「图片转 PDF」/「OCR 翻译」→ image / PDF list (unchanged behaviour).
        Other tabs: drops made only of videos open「视频压缩」, anything else
        switches to「图片转 PDF」.
        """
        key = self._current_tab_key()
        paths: List[Path] = []
        for raw in dropped or ():
            try:
                paths.append(Path(decode_drop_path(raw)))
            except Exception:
                continue
        try:
            import video_compress as _vc

            is_video = _vc.is_video_file
        except Exception:
            is_video = lambda p: False  # noqa: E731
        only_videos = bool(paths) and all(p.is_file() and is_video(p) for p in paths)
        only_txt = bool(paths) and all(p.is_file() and p.suffix.lower() == ".txt" for p in paths)
        if key == "translate":
            panel = self._ensure_panel("translate")
            if panel is not None:
                n = panel.add_dropped(paths)
                self._set_status(
                    f"拖放到「视频翻译」：加入 {n} 个视频。" if n else "拖放的内容里没有常见视频文件。"
                )
            return "translate"
        if key == "tts" and only_txt:
            panel = self._ensure_panel("tts")
            if panel is not None:
                n = panel.add_dropped(paths)
                self._set_status(
                    f"拖放到「小说朗读」：导入 {n} 个 txt。" if n else "拖放的内容里没有 .txt 文件。"
                )
            return "tts"
        if key == "video":
            try:
                import ts_convert as _tc

                ts_found = _tc.collect_ts_files(paths)
            except Exception:
                ts_found = []
            non_ts_videos = [
                p
                for p in paths
                if p.is_file() and is_video(p) and p.suffix.lower() != ".ts"
            ]
            if ts_found and not non_ts_videos:
                panel = self._ensure_panel("video")
                if panel is not None:
                    n = panel.add_dropped(paths)
                    self._set_status(
                        f"拖放到「视频下载」：加入 {n} 个 TS，可用于转 MP4。"
                        if n
                        else "拖放的内容里没有 .ts 文件。"
                    )
                return "video"
        if key == "compress" or (key in ("video", "gallery") and only_videos):
            if key != "compress":
                self.select_tab("compress")
            panel = self._ensure_panel("compress")
            if panel is not None:
                n = panel.add_dropped(paths)
                self._set_status(
                    f"拖放到「视频压缩」：加入 {n} 个视频。" if n else "拖放的内容里没有常见视频文件。"
                )
            return "compress"
        if key not in ("pdf", "ocr"):
            self.select_tab("pdf")
            key = "pdf"
        self.add_dropped_paths(dropped)
        return key

    def _register_extra_drop_targets(self, widgets) -> None:
        """Register late-built widgets (e.g. 视频压缩 file list) with tkdnd when it is active."""
        on_drop = self._tkdnd_on_drop
        if on_drop is None:
            return  # native WM_DROPFILES hook on the toplevel already covers children
        try:
            from tkinterdnd2 import DND_FILES
        except ImportError:
            return
        for w in widgets:
            try:
                w.drop_target_register(DND_FILES)
                w.dnd_bind("<<Drop>>", on_drop)
            except Exception:
                log_drop_exception("tkdnd_register_extra")

    def add_dropped_paths(self, dropped) -> None:
        """Add image/PDF files and folder contents from a Windows file drop."""
        if self._exporting:
            return
        recurse = True
        if self.include_subfolders_var is not None:
            recurse = bool(self.include_subfolders_var.get())
            set_include_subfolders_config(recurse)
        items = resolve_dropped_paths(dropped, recurse=recurse)
        if not items:
            scope = "含所有子目录" if recurse else "仅顶层"
            self._set_status(
                f"拖放未加入任何图片或 PDF（文件夹按「包含子文件夹」={scope} 扫描）。"
            )
            return
        added = 0
        for path in items:
            if path not in self.paths:
                self.paths.append(path)
                added += 1
        # If every drop root that was a folder is a common ancestor, prefer it.
        folder_roots: List[Path] = []
        for raw in dropped or ():
            try:
                p = Path(decode_drop_path(raw))
                if p.is_dir():
                    folder_roots.append(p.resolve())
            except OSError:
                continue
        if len(folder_roots) == 1:
            root = folder_roots[0]

            def _under_root(p: Path) -> bool:
                try:
                    p.resolve().relative_to(root)
                    return True
                except ValueError:
                    return False

            if self.paths and all(_under_root(p) for p in self.paths):
                self.source_folder = root
            else:
                self._update_source_folder_from_paths()
        else:
            self._update_source_folder_from_paths()
        self._refresh_view()
        scope = "含所有子目录" if recurse else "仅顶层"
        self._set_status(
            f"拖放添加了 {added} 项（图片+PDF；文件夹扫描：{scope}），"
            f"当前共 {len(self.paths)} 项。"
        )

    def add_images(self) -> None:

        if self._exporting:
            return
        files = filedialog.askopenfilenames(
            title="选择图片",
            filetypes=[
                ("图片文件", "*.png *.jpg *.jpeg *.bmp *.tif *.tiff *.webp"),
                ("所有文件", "*.*"),
            ],
        )
        if not files:
            return
        added = 0
        for f in files:
            path = Path(f)
            if path.suffix.lower() not in IMAGE_EXTS:
                continue
            if path not in self.paths:
                self.paths.append(path)
                added += 1
        self._update_source_folder_from_paths()
        self._refresh_view()
        self._set_status(f"已添加 {added} 张图片，当前共 {len(self.paths)} 项。可切换「列表 / 缩略图」。")

    def add_pdfs(self) -> None:
        if self._exporting:
            return
        files = filedialog.askopenfilenames(
            title="选择 PDF",
            filetypes=[
                ("PDF 文件", "*.pdf"),
                ("所有文件", "*.*"),
            ],
        )
        if not files:
            return
        added = 0
        for f in files:
            path = Path(f)
            if not is_pdf(path):
                continue
            if path not in self.paths:
                self.paths.append(path)
                added += 1
        self._update_source_folder_from_paths()
        self._refresh_view()
        self._set_status(f"已添加 {added} 个 PDF，当前共 {len(self.paths)} 项。可切换「列表 / 缩略图」。")

    def _on_include_subfolders_toggle(self) -> None:
        if self.include_subfolders_var is None:
            return
        set_include_subfolders_config(bool(self.include_subfolders_var.get()))

    def add_folder(self) -> None:
        if self._exporting:
            return
        folder = filedialog.askdirectory(title="选择文件夹（图片与 PDF）")
        if not folder:
            return
        folder_path = Path(folder)
        recurse = True
        if self.include_subfolders_var is not None:
            recurse = bool(self.include_subfolders_var.get())
            set_include_subfolders_config(recurse)
        items = list_images_in_folder(folder_path, recurse=recurse)
        if not items:
            scope = "（含所有子目录）" if recurse else "（仅顶层）"
            messagebox.showwarning(
                "提示",
                f"该文件夹{scope}内没有常见格式的图片或 PDF：\n{folder_path}",
            )
            self._set_status("文件夹内未找到图片或 PDF。")
            return
        added = 0
        for path in items:
            if path not in self.paths:
                self.paths.append(path)
                added += 1
        root = folder_path.resolve()

        def _under_root(p: Path) -> bool:
            try:
                p.resolve().relative_to(root)
                return True
            except ValueError:
                return False

        if self.paths and all(_under_root(p) for p in self.paths):
            self.source_folder = root
        else:
            self._update_source_folder_from_paths()
        self._refresh_view()
        scope = "含所有子目录" if recurse else "仅顶层"
        self._set_status(
            f"从文件夹（{scope}）添加了 {added} 项（图片+PDF，自然排序），"
            f"当前共 {len(self.paths)} 项。"
            f"默认 PDF 名：{default_pdf_name(self.paths, self.source_folder)}"
            " 可切换「列表 / 缩略图」。"
        )

    def move_selected(self, delta: int) -> None:
        if self._exporting:
            return
        sel = self._get_selection()
        if len(sel) != 1:
            self._set_status("请只选择一项再上下移动；多选请用「移到第…位」。")
            return
        i = sel[0]
        j = i + delta
        if j < 0 or j >= len(self.paths):
            return
        self.paths[i], self.paths[j] = self.paths[j], self.paths[i]
        self._selected = {j}
        self._sel_anchor = j
        self._refresh_view(keep_selection=True)
        self._set_selection([j], see=j)
        self._set_status("已调整顺序。")

    def move_selected_to_position(self, target_1based: Optional[int] = None) -> None:
        """将当前选中项移到指定 1-based 位置（支持多选，保持相对顺序）。"""
        if self._exporting:
            return
        sel = self._get_selection()
        if not sel:
            self._set_status("请先选择要移动的项。")
            return
        if target_1based is None:
            raw = (self.move_pos_var.get() if self.move_pos_var else "") or ""
            raw = raw.strip()
            try:
                target_1based = int(raw)
            except ValueError:
                messagebox.showwarning("提示", "请输入有效的目标位置（正整数）。")
                self._set_status("目标位置无效。")
                return
        try:
            self.paths = move_items_to_index(self.paths, sel, target_1based)
        except ValueError as e:
            messagebox.showwarning("提示", str(e))
            self._set_status(str(e))
            return
        n = len(self.paths)
        start = max(0, min(int(target_1based) - 1, n - len(sel)))
        new_sel = list(range(start, start + len(sel)))
        self._selected = set(new_sel)
        self._sel_anchor = start if new_sel else None
        self._refresh_view(keep_selection=True)
        self._set_selection(new_sel, see=start if new_sel else None)
        self._set_status(f"已移到第 {start + 1} 位起（共 {len(sel)} 项）。")

    def _on_list_double_click(self, _event=None) -> None:
        """双击：弹出对话框输入新的序号。"""
        if self._exporting:
            return
        sel = self._get_selection()
        if not sel:
            return
        current = sel[0] + 1
        dialog = tk.Toplevel(self)
        dialog.title("调整顺序")
        dialog.transient(self)
        dialog.grab_set()
        ttk.Label(
            dialog, text=f"当前第 {current} 位，移到第几位？（1–{len(self.paths)}）"
        ).pack(padx=12, pady=(12, 4))
        var = tk.StringVar(value=str(current))
        entry = ttk.Entry(dialog, width=8, textvariable=var)
        entry.pack(padx=12, pady=4)
        entry.select_range(0, tk.END)
        entry.focus_set()

        def apply() -> None:
            raw = (var.get() or "").strip()
            try:
                target = int(raw)
            except ValueError:
                messagebox.showwarning("提示", "请输入有效的正整数。", parent=dialog)
                return
            dialog.destroy()
            if self.move_pos_var is not None:
                self.move_pos_var.set(str(target))
            self.move_selected_to_position(target)

        def cancel() -> None:
            dialog.destroy()

        btns = ttk.Frame(dialog)
        btns.pack(pady=8)
        ttk.Button(btns, text="确定", command=apply).pack(side=tk.LEFT, padx=4)
        ttk.Button(btns, text="取消", command=cancel).pack(side=tk.LEFT, padx=4)
        dialog.bind("<Return>", lambda e: apply())
        dialog.bind("<Escape>", lambda e: cancel())
        dialog.update_idletasks()
        dialog.geometry(f"+{self.winfo_rootx() + 80}+{self.winfo_rooty() + 120}")

    def remove_selected(self) -> None:
        if self._exporting:
            return
        sel = sorted(self._get_selection(), reverse=True)
        if not sel:
            self._set_status("请先选中要移除的项。")
            return
        for i in sel:
            del self.paths[i]
        self._selected.clear()
        self._sel_anchor = None
        self._update_source_folder_from_paths()
        self._refresh_view()
        self._set_status(f"已移除，当前共 {len(self.paths)} 项。")

    def clear_list(self) -> None:
        if self._exporting:
            return
        self.paths.clear()
        self.source_folder = None
        self._selected.clear()
        self._sel_anchor = None
        self._cancel_thumb_loads()
        self._thumb_cache.clear()
        self._refresh_view()
        self._set_status("列表已清空。")

    def _refresh_output_dir_label(self) -> None:
        if self.output_dir_label_var is not None:
            self.output_dir_label_var.set(str(self.output_dir))

    def set_default_output_folder(self) -> None:
        """弹出目录选择，持久化默认导出文件夹。"""
        if self._exporting:
            return
        initial = str(self.output_dir) if self.output_dir.is_dir() else str(Path.home())
        chosen = filedialog.askdirectory(
            title="设定默认导出文件夹",
            initialdir=initial,
        )
        if not chosen:
            self._set_status("未更改默认导出目录。")
            return
        self.output_dir = set_output_dir(chosen)
        try:
            self.output_dir.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            messagebox.showwarning("提示", f"目录已保存，但创建失败：{e}")
        self._refresh_output_dir_label()
        self._set_status(f"默认导出目录已设为：{self.output_dir}")

    def _export_initial_dir(self) -> str:
        """保存对话框的初始目录：优先已配置的默认导出文件夹。"""
        if self.output_dir is not None:
            try:
                self.output_dir.mkdir(parents=True, exist_ok=True)
            except OSError:
                pass
            if self.output_dir.is_dir():
                return str(self.output_dir)
        if self.source_folder and self.source_folder.is_dir():
            return str(self.source_folder)
        if self.paths:
            return str(self.paths[0].parent)
        return str(Path.home())

    def _post_ui(self, fn, *args, **kwargs) -> None:
        """Enqueue a callable to run on the Tk main thread (thread-safe)."""
        self._ui_queue.put((fn, args, kwargs))

    def _poll_ui_queue(self) -> None:
        """Drain background→UI messages; never call Tk from worker threads."""
        try:
            while True:
                fn, args, kwargs = self._ui_queue.get_nowait()
                try:
                    fn(*args, **kwargs)
                except Exception:
                    traceback.print_exc()
        except queue.Empty:
            pass
        try:
            self.after(100, self._poll_ui_queue)
        except tk.TclError:
            pass

    def _set_status_threadsafe(self, msg: str) -> None:
        self._post_ui(self._set_status_from_worker, msg)

    def _set_status_from_worker(self, msg: str) -> None:
        self._status_base = msg
        self._set_status(msg)

    def _start_heartbeat(self) -> None:
        self._job_started_monotonic = time.monotonic()
        self._schedule_heartbeat()

    def _schedule_heartbeat(self) -> None:
        if not self._exporting:
            return
        elapsed = int(time.monotonic() - self._job_started_monotonic)
        base = self._status_base or "处理中"
        # Heartbeat keeps Windows from marking the app Not Responding during
        # long Ollama waits (e.g. qwen2.5:32b).
        if elapsed > 0:
            self._set_status(f"{base} · 已运行 {elapsed}s")
        try:
            self.after(3000, self._schedule_heartbeat)
        except tk.TclError:
            pass

    def cancel_export(self) -> None:
        """Request cancel of the running OCR/translate/PDF worker."""
        if not self._exporting:
            return
        self._cancel_event.set()
        self._status_base = "正在取消…"
        self._set_status("正在取消…（等待当前步骤结束）")

    def _cancelled(self) -> bool:
        return self._cancel_event.is_set()

    def _refresh_ollama_model_combo_async(self) -> None:
        """Fetch Ollama tags on a background thread; apply on UI thread."""
        self._set_status("正在刷新 Ollama 模型列表…")

        def worker() -> None:
            try:
                names = list_ollama_models_for_ui()
            except Exception:
                names = []
            self._post_ui(self._apply_ollama_model_names, names)

        threading.Thread(target=worker, daemon=True, name="ollama-tags").start()

    def _apply_ollama_model_names(self, names: List[str]) -> None:
        """UI-thread: fill combobox from background-fetched names."""
        chosen = resolve_ollama_model_choice(names)
        values = list(names)
        if chosen and chosen not in values:
            values = [chosen] + values
        if not values:
            values = [chosen or DEFAULT_OLLAMA_MODEL]
        if self._ollama_model_combo is not None:
            self._ollama_model_combo["values"] = values
        if self.ollama_model_var is not None:
            self.ollama_model_var.set(chosen)
        set_ollama_model_config(chosen)
        self._set_status(f"Ollama 模型：{chosen}（共 {len(names)} 个可用）")

    def _refresh_ollama_model_combo(self) -> None:
        """Compat wrapper — prefer async to avoid blocking Tk."""
        self._refresh_ollama_model_combo_async()

    def _on_ollama_model_selected(self, _event=None) -> None:
        if self.ollama_model_var is None:
            return
        name = (self.ollama_model_var.get() or "").strip()
        if not name:
            return
        # Persist only — do not block UI with another /api/tags round-trip.
        set_ollama_model_config(name)
        self._set_status(f"已选择 Ollama 模型：{name}（已写入配置）")

    def _on_ocr_engine_selected(self, _event=None) -> None:
        if self.ocr_engine_var is None:
            return
        name = (self.ocr_engine_var.get() or "").strip().lower()
        if not name:
            return
        apply_ocr_engine_to_runtime(name)
        self._set_status(f"已选择 OCR 引擎：{name}（已写入配置）")


    def _sync_ocr_downscale_entry_state(self) -> None:
        """Enable max-long-side entry only when downscale checkbox is on."""
        if self._ocr_downscale_entry is None or self.ocr_downscale_var is None:
            return
        state = tk.NORMAL if bool(self.ocr_downscale_var.get()) else tk.DISABLED
        self._ocr_downscale_entry.configure(state=state)

    def _on_ocr_downscale_toggle(self) -> None:
        if self.ocr_downscale_var is None:
            return
        enabled = bool(self.ocr_downscale_var.get())
        side = self._parse_ocr_downscale_max()
        apply_ocr_downscale_to_runtime(enabled, side)
        self._sync_ocr_downscale_entry_state()
        if enabled:
            self._set_status(
                f"已开启 OCR 降采样（最长边 {side}，已写入配置）"
            )
        else:
            self._set_status("已关闭 OCR 降采样（已写入配置）")

    def _parse_ocr_downscale_max(self) -> int:
        raw = ""
        if self.ocr_downscale_max_var is not None:
            raw = (self.ocr_downscale_max_var.get() or "").strip()
        try:
            side = max(1, int(raw))
        except (TypeError, ValueError):
            side = get_ocr_downscale_max_long_side_config()
        if self.ocr_downscale_max_var is not None:
            self.ocr_downscale_max_var.set(str(side))
        return side

    def _on_ocr_downscale_max_commit(self, _event=None) -> None:
        enabled = (
            bool(self.ocr_downscale_var.get())
            if self.ocr_downscale_var is not None
            else get_ocr_downscale_enabled_config()
        )
        side = self._parse_ocr_downscale_max()
        apply_ocr_downscale_to_runtime(enabled, side)
        self._set_status(f"OCR 降采样最长边已设为 {side}（已写入配置）")

    def export_ocr_english_txt(self) -> None:

        """OCR all listed images → one UTF-8 .txt with ===PAGE NNN=== keys."""
        if self._exporting:
            return
        if not self.paths:
            messagebox.showwarning("提示", "请先添加至少一张图片。")
            self._set_status("导出列表为空。")
            return
        try:
            tl = _ensure_translate_local()
        except ImportError:
            messagebox.showerror(
                "缺少模块",
                "未找到 translate_local.py。请确认项目文件完整。",
            )
            return

        image_count = sum(
            1
            for p in self.paths
            if is_image(p) and not tl.is_already_translated_name(p)
        )
        if image_count == 0:
            messagebox.showwarning(
                "提示",
                "当前列表没有可 OCR 的图片（PDF/GIF/译图会跳过）。",
            )
            return

        default_name = "ocr_english.txt"
        if self.source_folder is not None and self.source_folder.name.strip():
            default_name = f"{self.source_folder.name.strip()}_ocr_en.txt"
        out = filedialog.asksaveasfilename(
            title="保存英文 OCR 文本",
            defaultextension=".txt",
            filetypes=[("文本文件", "*.txt"), ("所有文件", "*.*")],
            initialfile=default_name,
            initialdir=self._export_initial_dir(),
        )
        if not out:
            self._set_status("已取消 OCR 文本导出。")
            return
        out_path = Path(out)

        paths_snapshot = list(self.paths)
        root = self.source_folder
        ocr_choice = (
            (self.ocr_engine_var.get() or "").strip()
            if self.ocr_engine_var is not None
            else ""
        )
        self._set_exporting(True)
        self._status_base = f"准备 OCR 导出… 0/{image_count}"
        self._set_status(self._status_base)

        def worker() -> None:
            note = ""
            try:
                tl = _ensure_translate_local()

                def on_dep(msg: str) -> None:
                    self._set_status_threadsafe(msg)

                if self._cancelled():
                    raise tl.CancelledError("已取消")
                if ocr_choice:
                    apply_ocr_engine_to_runtime(ocr_choice)
                else:
                    apply_ocr_engine_to_runtime()
                apply_ocr_downscale_to_runtime(
                    bool(self.ocr_downscale_var.get())
                    if self.ocr_downscale_var is not None
                    else None,
                    self._parse_ocr_downscale_max()
                    if self.ocr_downscale_max_var is not None
                    else None,
                )
                # OCR-only export: still use ensure_deps (keeps Ollama path intact
                # for the separate「本地翻译后导出」button).
                tl.ensure_deps(progress_callback=on_dep)
                if self._cancelled():
                    raise tl.CancelledError("已取消")
                try:
                    tl._ocr_backend.preload_ocr(
                        tl.get_ocr_engine(), progress_callback=on_dep
                    )
                except Exception as warm_err:
                    on_dep(f"OCR 预加载提示：{warm_err}")
                if self._cancelled():
                    raise tl.CancelledError("已取消")

                def on_tr(i: int, n: int, msg: str) -> None:
                    self._set_status_threadsafe(f"OCR 导出 {i}/{n}：{msg}")

                text_body, image_paths, warnings = tl.export_ocr_text_for_paths(
                    paths_snapshot,
                    root=root,
                    progress_callback=on_tr,
                    cancel_check=self._cancelled,
                )
                if self._cancelled():
                    raise tl.CancelledError("已取消")
                if not image_paths:
                    raise RuntimeError(
                        "没有可 OCR 的图片。"
                        + (" ".join(warnings) if warnings else "")
                    )
                out_path.write_text(text_body, encoding="utf-8")
                note_parts = [
                    f"已写入 {len(image_paths)} 页 OCR 文本（UTF-8，===PAGE NNN===）"
                ]
                if warnings:
                    note_parts.append("；".join(warnings[:5]))
                note = "。".join(note_parts)
            except Exception as e:
                traceback.print_exc()
                is_cancel = type(e).__name__ == "CancelledError" or (
                    self._cancelled()
                )
                if is_cancel:
                    self._post_ui(self._on_export_cancelled, str(e))
                else:
                    self._post_ui(self._on_export_error, e)
            else:
                def done() -> None:
                    self._set_exporting(False)
                    self._last_ocr_en_txt = out_path
                    self._set_status(f"OCR 文本已保存：{out_path} — {note}")
                    messagebox.showinfo(
                        "完成",
                        f"已导出英文 OCR 文本：\n{out_path}\n\n{note}\n\n"
                        "可点「本地翻译OCR文本」用 Ollama 翻成中文 TXT，"
                        "或自行翻译后使用「导入译文并生成图/PDF」。"
                        "请保留 ===PAGE NNN=== 与 path: 行。",
                    )

                self._post_ui(done)

        threading.Thread(target=worker, daemon=True, name="ocr-export-txt").start()

    def translate_ocr_english_txt(self) -> None:
        """Pick EN OCR TXT (===PAGE NNN===) → Ollama EN→ZH → save ZH TXT for import."""
        if self._exporting:
            return
        try:
            tl = _ensure_translate_local()
        except ImportError:
            messagebox.showerror(
                "缺少模块",
                "未找到 translate_local.py。请确认项目文件完整。",
            )
            return

        initial = self._export_initial_dir()
        if self._last_ocr_en_txt is not None and self._last_ocr_en_txt.is_file():
            use_last = messagebox.askyesno(
                "本地翻译 OCR 文本",
                f"使用最近导出的英文 OCR 文本？\n{self._last_ocr_en_txt}\n\n"
                "选「否」可重新选择文件。",
            )
            if use_last:
                src_path = self._last_ocr_en_txt
            else:
                src = filedialog.askopenfilename(
                    title="选择英文 OCR 文本（含 ===PAGE NNN===）",
                    filetypes=[("文本文件", "*.txt"), ("所有文件", "*.*")],
                    initialdir=str(self._last_ocr_en_txt.parent),
                )
                if not src:
                    self._set_status("已取消本地翻译。")
                    return
                src_path = Path(src)
        else:
            src = filedialog.askopenfilename(
                title="选择英文 OCR 文本（含 ===PAGE NNN===）",
                filetypes=[("文本文件", "*.txt"), ("所有文件", "*.*")],
                initialdir=initial,
            )
            if not src:
                self._set_status("已取消本地翻译。")
                return
            src_path = Path(src)

        try:
            preview = src_path.read_text(encoding="utf-8")
            blocks = tl.parse_ocr_export_text(preview)
        except Exception as e:
            messagebox.showerror("解析失败", f"无法解析 OCR 文本：\n{e}")
            self._set_status(f"解析 OCR 文本失败：{e}")
            return
        if not blocks:
            messagebox.showwarning("提示", "文件没有有效页块。")
            return

        default_name = src_path.stem
        if default_name.endswith("_ocr_en"):
            default_name = default_name[: -len("_ocr_en")] + "_ocr_zh"
        elif default_name.endswith("_en"):
            default_name = default_name[: -len("_en")] + "_zh"
        else:
            default_name = default_name + "_zh"
        default_name = default_name + ".txt"
        out = filedialog.asksaveasfilename(
            title="保存中文 OCR 译文文本",
            defaultextension=".txt",
            filetypes=[("文本文件", "*.txt"), ("所有文件", "*.*")],
            initialfile=default_name,
            initialdir=str(src_path.parent),
        )
        if not out:
            self._set_status("已取消保存译文。")
            return
        out_path = Path(out)

        model_choice = (
            (self.ollama_model_var.get() or "").strip()
            if self.ollama_model_var is not None
            else ""
        )
        page_n = len(blocks)
        self._set_exporting(True)
        self._status_base = f"本地翻译 OCR 文本：0/{page_n}"
        self._set_status(self._status_base)

        def worker() -> None:
            note = ""
            try:
                tl = _ensure_translate_local()

                def on_dep(msg: str) -> None:
                    self._set_status_threadsafe(msg)

                if self._cancelled():
                    raise tl.CancelledError("已取消")
                if model_choice:
                    set_ollama_model_config(model_choice)
                else:
                    apply_ollama_model_to_runtime()
                # TXT→TXT needs MT only (Ollama preferred).
                tl.ensure_deps(progress_callback=on_dep)
                if self._cancelled():
                    raise tl.CancelledError("已取消")
                _get = getattr(tl, "_get_translator", None)
                if callable(_get):
                    _get()
                backend = getattr(tl, "_mt_backend", None) or "unknown"
                if getattr(tl, "_translate_fn", None) is None:
                    raise RuntimeError(
                        f"翻译器未就绪（backend={backend}）。"
                        "请确认 Ollama 正在运行（ollama serve）且已 pull 所选模型，"
                        "或已安装 Argos en→zh 语言包。"
                    )

                def on_tr(i: int, n: int, msg: str) -> None:
                    self._set_status_threadsafe(f"本地翻译 {i}/{n}：{msg}")

                dst, zh_blocks, warnings = tl.translate_ocr_export_file(
                    src_path,
                    out_path,
                    progress_callback=on_tr,
                    cancel_check=self._cancelled,
                )
                if self._cancelled():
                    raise tl.CancelledError("已取消")
                note_parts = [
                    f"已写入 {len(zh_blocks)} 页中文 TXT（UTF-8，===PAGE NNN===）：{dst}"
                ]
                if warnings:
                    note_parts.append("；".join(warnings[:5]))
                note = " · ".join(note_parts)
            except Exception as e:
                traceback.print_exc()
                is_cancel = type(e).__name__ == "CancelledError" or (
                    self._cancelled()
                )
                if is_cancel:
                    self._post_ui(self._on_export_cancelled, str(e))
                else:
                    self._post_ui(self._on_export_error, e)
            else:
                def done() -> None:
                    self._set_exporting(False)
                    self._last_ocr_en_txt = src_path
                    self._set_status(note)
                    messagebox.showinfo(
                        "完成",
                        f"{note}\n\n"
                        "下一步：点「导入译文并生成图/PDF」选择该中文 TXT"
                        "（列表顺序须与导出时一致）。",
                    )

                self._post_ui(done)

        threading.Thread(
            target=worker, daemon=True, name="ocr-translate-txt"
        ).start()

    def import_translated_txt(self) -> None:
        """Import translated .txt with ===PAGE NNN=== → caption images; optional PDF."""
        if self._exporting:
            return
        if not self.paths:
            messagebox.showwarning(
                "提示",
                "请先添加至少一张图片（顺序须与导出 OCR 文本时一致）。",
            )
            self._set_status("导入列表为空。")
            return
        try:
            tl = _ensure_translate_local()
        except ImportError:
            messagebox.showerror(
                "缺少模块",
                "未找到 translate_local.py。请确认项目文件完整。",
            )
            return

        txt = filedialog.askopenfilename(
            title="选择译文文本（须含 ===PAGE NNN===）",
            filetypes=[("文本文件", "*.txt"), ("所有文件", "*.*")],
            initialdir=self._export_initial_dir(),
        )
        if not txt:
            self._set_status("已取消导入译文。")
            return
        txt_path = Path(txt)
        try:
            content = txt_path.read_text(encoding="utf-8")
            blocks = tl.parse_ocr_export_text(content)
        except Exception as e:
            messagebox.showerror("解析失败", f"无法解析译文文件：\n{e}")
            self._set_status(f"解析译文失败：{e}")
            return
        if not blocks:
            messagebox.showwarning("提示", "译文文件没有有效页块。")
            return

        want_pdf = messagebox.askyesno(
            "导入译文",
            f"已解析 {len(blocks)} 个页块（===PAGE NNN===）。\n\n"
            "将按页序号映射到当前列表中的图片，在下方追加中文译文条，"
            "写入 translated_zh/（不覆盖原图）。\n\n"
            "是否在完成后额外导出多页 PDF？",
        )

        out_path: Optional[Path] = None
        if want_pdf:
            out_path = self._ask_pdf_out_path(
                default_name=default_pdf_name(self.paths, self.source_folder)
            )
            if out_path is None:
                want_pdf = False

        paths_snapshot = list(self.paths)
        self._set_exporting(True)
        self._status_base = f"导入译文并生成图… 0/{len(blocks)}"
        self._set_status(self._status_base)

        def worker() -> None:
            note = ""
            try:
                tl = _ensure_translate_local()

                def on_tr(i: int, n: int, msg: str) -> None:
                    self._set_status_threadsafe(f"写译文图 {i}/{n}：{msg}")

                if self._cancelled():
                    raise tl.CancelledError("已取消")
                translated, warnings = tl.apply_translated_captions(
                    paths_snapshot,
                    blocks,
                    progress_callback=on_tr,
                    cancel_check=self._cancelled,
                )
                if self._cancelled():
                    raise tl.CancelledError("已取消")
                if not translated:
                    raise RuntimeError(
                        "没有生成任何译文图。"
                        + (" ".join(warnings) if warnings else "")
                    )

                page_count = 0
                if want_pdf and out_path is not None:
                    def on_progress(i: int, n: int) -> None:
                        self._set_status_threadsafe(f"正在导出 PDF {i}/{n}…")

                    page_count = items_to_multipage_pdf(
                        translated, out_path, progress_callback=on_progress
                    )

                note_parts = [
                    f"已生成 {len(translated)} 张译文图（translated_zh/）"
                ]
                if want_pdf and out_path is not None:
                    note_parts.append(f"并导出 PDF {page_count} 页：{out_path}")
                if warnings:
                    note_parts.append("；".join(warnings[:5]))
                note = "。".join(note_parts)
            except Exception as e:
                traceback.print_exc()
                is_cancel = type(e).__name__ == "CancelledError" or (
                    self._cancelled()
                )
                if is_cancel:
                    self._post_ui(self._on_export_cancelled, str(e))
                else:
                    self._post_ui(self._on_export_error, e)
            else:
                def done() -> None:
                    self._set_exporting(False)
                    self._set_status(note)
                    detail = note
                    if want_pdf and out_path is not None:
                        detail = f"{detail}\n\nPDF：{out_path}"
                    messagebox.showinfo("完成", detail)

                self._post_ui(done)

        threading.Thread(target=worker, daemon=True, name="ocr-import-txt").start()


    def open_video_download(self) -> None:
        """切换到「视频下载」标签页（旧版是独立窗口）。"""
        self.select_tab("video")

    def open_gallery_download(self) -> None:
        """切换到「图集下载」标签页。"""
        self.select_tab("gallery")

    def open_video_compress(self) -> None:
        """切换到「视频压缩」标签页。"""
        self.select_tab("compress")

    def open_video_translate(self) -> None:
        """切换到「视频翻译」标签页。"""
        self.select_tab("translate")

    def create_shortcut(self) -> None:
        try:
            lnk = create_desktop_shortcut(PROJECT_DIR)
        except Exception as e:
            traceback.print_exc()
            messagebox.showerror("创建失败", str(e))
            self._set_status(f"创建快捷方式失败：{e}")
            return
        self._set_status(f"已创建或更新桌面快捷方式：{lnk}")
        messagebox.showinfo(
            "完成",
            f"已创建或更新桌面快捷方式：\n{lnk}\n（如已有快捷方式，会保留你改过的名称）",
        )

    def export_pdf(self) -> None:
        """普通导出；若勾选「本地翻译后导出」则走翻译管线。"""
        if self._exporting:
            return
        translate = bool(
            self.translate_then_export_var is not None
            and self.translate_then_export_var.get()
        )
        if translate:
            self.export_pdf_translated()
            return
        self._start_pdf_export(list(self.paths), translate_note=None)

    def export_pdf_translated(self) -> None:
        """本地 EN→ZH 翻译图片到 translated_zh/ 子文件夹，再导出多页 PDF（后台线程）。"""
        if self._exporting:
            return
        if not self.paths:
            messagebox.showwarning("提示", "请先添加至少一张图片。")
            self._set_status("导出列表为空。")
            return
        try:
            _ensure_translate_local()
        except ImportError:
            messagebox.showerror(
                "缺少模块",
                "未找到 translate_local.py。请确认项目文件完整。",
            )
            return

        image_count = sum(1 for p in self.paths if is_image(p))
        pdf_count = sum(1 for p in self.paths if is_pdf(p))
        if image_count == 0:
            messagebox.showwarning(
                "提示",
                "翻译模式只处理图片，当前列表没有可翻译的图片。\n"
                "PDF 不会被翻译；请添加 jpg/png 等图片后再试。",
            )
            self._set_status("翻译模式：无可用图片。")
            return
        if pdf_count:
            ok = messagebox.askokcancel(
                "翻译模式",
                f"列表中有 {pdf_count} 个 PDF，翻译模式将跳过它们，"
                f"仅翻译 {image_count} 张图片后导出 PDF。\n\n是否继续？",
            )
            if not ok:
                self._set_status("已取消翻译导出。")
                return

        out_path = self._ask_pdf_out_path(
            default_name=default_pdf_name(self.paths, self.source_folder)
        )
        if out_path is None:
            return

        paths_snapshot = list(self.paths)
        model_choice = (
            (self.ollama_model_var.get() or "").strip()
            if self.ollama_model_var is not None
            else ""
        )
        ocr_choice = (
            (self.ocr_engine_var.get() or "").strip()
            if self.ocr_engine_var is not None
            else ""
        )
        self._set_exporting(True)
        self._status_base = f"检查/安装翻译依赖后开始本地翻译… 0/{image_count}"
        self._set_status(self._status_base)

        def worker() -> None:
            page_count = 0
            note = ""
            try:
                tl = _ensure_translate_local()

                def on_dep(msg: str) -> None:
                    self._set_status_threadsafe(msg)

                if self._cancelled():
                    raise tl.CancelledError("已取消")
                if model_choice:
                    set_ollama_model_config(model_choice)
                else:
                    apply_ollama_model_to_runtime()
                if ocr_choice:
                    apply_ocr_engine_to_runtime(ocr_choice)
                else:
                    apply_ocr_engine_to_runtime()
                apply_ocr_downscale_to_runtime(
                    bool(self.ocr_downscale_var.get())
                    if self.ocr_downscale_var is not None
                    else None,
                    self._parse_ocr_downscale_max()
                    if self.ocr_downscale_max_var is not None
                    else None,
                )
                tl.ensure_deps(progress_callback=on_dep)
                if self._cancelled():
                    raise tl.CancelledError("已取消")
                on_dep("正在准备 OCR / 翻译模型（首次可能下载）…")
                try:
                    tl.preload_models(progress_callback=on_dep)
                except Exception as warm_err:
                    on_dep(f"模型预加载提示：{warm_err}")
                if self._cancelled():
                    raise tl.CancelledError("已取消")

                def on_tr(i: int, n: int, msg: str) -> None:
                    self._set_status_threadsafe(f"本地翻译 {i}/{n}：{msg}")

                translated, skipped_pdfs, warnings = tl.translate_image_paths(
                    paths_snapshot,
                    progress_callback=on_tr,
                    cancel_check=self._cancelled,
                )
                if self._cancelled():
                    raise tl.CancelledError("已取消")
                if not translated:
                    raise RuntimeError(
                        "没有成功翻译任何图片。"
                        + (" ".join(warnings) if warnings else "")
                    )

                def on_progress(i: int, n: int) -> None:
                    self._set_status_threadsafe(f"正在导出 {i}/{n}…")

                page_count = items_to_multipage_pdf(
                    translated, out_path, progress_callback=on_progress
                )
                note_parts = [
                    f"已生成 {len(translated)} 张译图（写入 translated_zh/ 子文件夹，未覆盖原图）",
                ]
                if skipped_pdfs:
                    note_parts.append(f"跳过 PDF {len(skipped_pdfs)} 个")
                if warnings:
                    note_parts.append("；".join(warnings[:5]))
                note = "。".join(note_parts)
            except Exception as e:
                is_cancel = type(e).__name__ == "CancelledError" or (
                    translate_local is not None
                    and isinstance(e, getattr(translate_local, "CancelledError", ()))
                )
                if is_cancel:
                    self._post_ui(self._on_export_cancelled, str(e))
                    return
                traceback.print_exc()
                self._post_ui(self._on_export_error, e)
            else:
                self._post_ui(
                    self._on_export_success, out_path, page_count, note
                )

        self._worker_thread = threading.Thread(
            target=worker, daemon=True, name="translate-export"
        )
        self._worker_thread.start()

    def _ask_pdf_out_path(self, default_name: str) -> Optional[Path]:
        """Resolve output PDF path via direct-export flag or save dialog."""
        initial_dir = self._export_initial_dir()
        direct = bool(
            self.direct_export_var is not None and self.direct_export_var.get()
        )
        if direct:
            out_path = Path(initial_dir) / default_name
            if out_path.suffix.lower() != ".pdf":
                out_path = out_path.with_suffix(".pdf")
            return out_path
        out = filedialog.asksaveasfilename(
            title="保存 PDF",
            defaultextension=".pdf",
            filetypes=[("PDF 文件", "*.pdf")],
            initialfile=default_name,
            initialdir=initial_dir,
        )
        if not out:
            self._set_status("已取消导出。")
            return None
        return Path(out)

    def _start_pdf_export(
        self, paths_snapshot: List[Path], translate_note: Optional[str]
    ) -> None:
        if not paths_snapshot:
            messagebox.showwarning("提示", "请先添加至少一张图片或一个 PDF。")
            self._set_status("导出列表为空。")
            return
        out_path = self._ask_pdf_out_path(
            default_name=default_pdf_name(paths_snapshot, self.source_folder)
        )
        if out_path is None:
            return
        self._set_exporting(True)
        self._status_base = f"正在导出多页 PDF：0/{len(paths_snapshot)}…"
        self._set_status(self._status_base)

        def worker() -> None:
            page_count = 0
            try:
                def on_progress(i: int, n: int) -> None:
                    if self._cancelled():
                        raise RuntimeError("已取消导出")
                    self._set_status_threadsafe(f"正在导出 {i}/{n}…")

                page_count = items_to_multipage_pdf(
                    paths_snapshot, out_path, progress_callback=on_progress
                )
                if self._cancelled():
                    raise RuntimeError("已取消导出")
            except Exception as e:
                if "已取消" in str(e):
                    self._post_ui(self._on_export_cancelled, str(e))
                    return
                traceback.print_exc()
                self._post_ui(self._on_export_error, e)
            else:
                self._post_ui(
                    self._on_export_success, out_path, page_count, translate_note
                )

        self._worker_thread = threading.Thread(
            target=worker, daemon=True, name="pdf-export"
        )
        self._worker_thread.start()

    def _set_exporting(self, running: bool) -> None:
        self._exporting = running
        state = tk.DISABLED if running else tk.NORMAL
        if self._export_btn is not None:
            self._export_btn.configure(state=state)
        if self._translate_export_btn is not None:
            self._translate_export_btn.configure(state=state)
        if self._ocr_export_btn is not None:
            self._ocr_export_btn.configure(state=state)
        if self._ocr_import_btn is not None:
            self._ocr_import_btn.configure(state=state)
        if self._ocr_translate_btn is not None:
            self._ocr_translate_btn.configure(state=state)
        for btn in self._cancel_btns or ([self._cancel_btn] if self._cancel_btn is not None else []):
            btn.configure(state=tk.NORMAL if running else tk.DISABLED)
        if running:
            cur = self._current_tab_key()
            self._job_tab = cur if cur in ("pdf", "ocr") else "pdf"
        else:
            self._job_tab = None
        if running:
            self._cancel_event.clear()
            self._start_heartbeat()
        else:
            self._cancel_event.clear()

    def _on_export_success(
        self, out_path: Path, page_count: int, extra: Optional[str] = None
    ) -> None:
        self._set_exporting(False)
        msg = f"导出成功：{out_path}（{page_count} 页）"
        if extra:
            msg = f"{msg} — {extra}"
        self._set_status(msg)
        detail = f"已导出多页 PDF（{page_count} 页）：\n{out_path}"
        if extra:
            detail = f"{detail}\n\n{extra}"
        messagebox.showinfo("完成", detail)

    def _on_export_cancelled(self, detail: str = "") -> None:
        self._set_exporting(False)
        msg = (detail or "").strip() or "已取消"
        self._set_status(msg)
        messagebox.showinfo("已取消", msg)

    def _on_export_error(self, err: BaseException) -> None:
        self._set_exporting(False)
        self._set_status(f"失败：{err}")
        messagebox.showerror("导出失败", f"{err}")


def main() -> None:
    try:
        import video_dl as _vd

        _vd.configure_stdio()
    except Exception:
        pass
    if tk is None:
        raise SystemExit("需要 tkinter 才能启动界面。请安装 python3-tk 或使用带 Tk 的 Python。")
    set_app_user_model_id()
    app = App()
    app.mainloop()


if __name__ == "__main__":
    main()
