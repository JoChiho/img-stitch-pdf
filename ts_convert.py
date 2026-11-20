# -*- coding: utf-8 -*-
"""TS → MP4 转换（ffmpeg 无损封装，必要时回退重编码）。无 Tk 依赖，便于单元测试。

优先尝试::

    ffmpeg -y -hide_banner -i <input.ts> -c copy -bsf:a aac_adtstoasc -movflags +faststart <out.mp4>

若失败再试不带 ``-bsf:a aac_adtstoasc`` 的 ``-c copy``；若封装仍因编码不兼容失败，
则自动回退为 ``-c:v libx264 -crf 20 -preset medium -c:a aac -movflags +faststart``。

输出写到临时 ``*.part.mp4``，成功后再原子替换为目标文件；取消或失败会清掉不完整输出。
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable, List, Optional, Sequence, Set, Tuple

DEFAULT_CRF = 20
DEFAULT_PRESET = "medium"
TS_EXTS = (".ts",)

_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_TIME_RE = re.compile(r"time=(\d+):(\d+):(\d+(?:\.\d+)?)")
_NATURAL_SPLIT = re.compile(r"(\d+)")


def natural_key(name: str):
    parts = _NATURAL_SPLIT.split(name.lower())
    return [int(p) if p.isdigit() else p for p in parts]


def is_ts_file(path) -> bool:
    try:
        return Path(path).suffix.lower() in TS_EXTS
    except (TypeError, ValueError):
        return False


def collect_ts_files(paths: Sequence) -> List[Path]:
    """Keep dropped ``.ts`` files and top-level ``.ts`` in dropped folders.

    Order follows the drop list; files inside a folder are naturally sorted.
    Duplicates (same resolved path) are skipped.
    """
    found: List[Path] = []
    seen: Set[str] = set()

    def _add(p: Path) -> None:
        try:
            key = str(p.resolve()).lower()
        except OSError:
            key = str(p).lower()
        if key in seen:
            return
        seen.add(key)
        found.append(p)

    for raw in paths or ():
        try:
            p = Path(raw)
            if p.is_dir():
                try:
                    children = [c for c in p.iterdir() if c.is_file() and is_ts_file(c)]
                except OSError:
                    continue
                for c in sorted(children, key=lambda q: natural_key(q.name)):
                    _add(c)
            elif p.is_file() and is_ts_file(p):
                _add(p)
        except OSError:
            continue
    return found


def unique_output_path(dest: Path, reserved: Optional[Sequence[Path]] = None) -> Path:
    """Return *dest*, or ``stem_1.suffix`` / ``stem_2.suffix`` / … if it is taken."""
    dest = Path(dest)
    taken = {str(Path(p)).lower() for p in (reserved or ())}

    def _busy(p: Path) -> bool:
        return p.exists() or str(p).lower() in taken

    if not _busy(dest):
        return dest
    stem, suffix = dest.stem, dest.suffix
    n = 1
    while True:
        cand = dest.with_name(f"{stem}_{n}{suffix}")
        if not _busy(cand):
            return cand
        n += 1


def build_output_path(src, reserved: Optional[Sequence[Path]] = None) -> Path:
    """``foo.ts`` → ``foo.mp4`` beside the source; never overwrite an existing file."""
    src = Path(src)
    return unique_output_path(src.with_suffix(".mp4"), reserved)


def build_merge_output_path(sources: Sequence, reserved: Optional[Sequence[Path]] = None) -> Path:
    """Merged MP4 sits beside the first source, named after its stem."""
    if not sources:
        raise ValueError("sources must not be empty")
    return build_output_path(sources[0], reserved)


def partial_path(dest: Path) -> Path:
    """Temporary sibling written during conversion (``foo.part.mp4``).

    The name still ends with ``.mp4`` so ffmpeg can detect the muxer.
    """
    dest = Path(dest)
    return dest.with_name(dest.stem + ".part" + dest.suffix)


def build_remux_command(
    ffmpeg: str,
    src,
    dest,
    *,
    adts_bitstream_filter: bool = True,
) -> List[str]:
    cmd = [
        str(ffmpeg),
        "-y",
        "-hide_banner",
        "-i",
        str(src),
        "-c",
        "copy",
    ]
    if adts_bitstream_filter:
        cmd += ["-bsf:a", "aac_adtstoasc"]
    cmd += ["-movflags", "+faststart", "-f", "mp4", str(dest)]
    return cmd


def build_reencode_command(
    ffmpeg: str,
    src,
    dest,
    *,
    crf: int = DEFAULT_CRF,
    preset: str = DEFAULT_PRESET,
) -> List[str]:
    return [
        str(ffmpeg),
        "-y",
        "-hide_banner",
        "-i",
        str(src),
        "-c:v",
        "libx264",
        "-crf",
        str(int(crf)),
        "-preset",
        str(preset),
        "-c:a",
        "aac",
        "-movflags",
        "+faststart",
        "-f",
        "mp4",
        str(dest),
    ]


def ffmpeg_concat_line(path) -> str:
    """One ``file '…'`` line for the ffmpeg concat demuxer (absolute, quoted)."""
    s = Path(path).resolve().as_posix().replace("\\", "/")
    s = s.replace("'", r"'\''")
    return f"file '{s}'"


def write_concat_list(paths: Sequence, list_file) -> Path:
    dest = Path(list_file)
    dest.parent.mkdir(parents=True, exist_ok=True)
    lines = [ffmpeg_concat_line(p) for p in paths]
    dest.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return dest


def build_concat_command(
    ffmpeg: str,
    concat_list,
    dest,
    *,
    adts_bitstream_filter: bool = True,
    reencode: bool = False,
    crf: int = DEFAULT_CRF,
    preset: str = DEFAULT_PRESET,
) -> List[str]:
    cmd = [
        str(ffmpeg),
        "-y",
        "-hide_banner",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        str(concat_list),
    ]
    if reencode:
        cmd += [
            "-c:v",
            "libx264",
            "-crf",
            str(int(crf)),
            "-preset",
            str(preset),
            "-c:a",
            "aac",
        ]
    else:
        cmd += ["-c", "copy"]
        if adts_bitstream_filter:
            cmd += ["-bsf:a", "aac_adtstoasc"]
    cmd += ["-movflags", "+faststart", "-f", "mp4", str(dest)]
    return cmd


def _hms_to_seconds(h: str, m: str, s: str) -> float:
    return int(h) * 3600 + int(m) * 60 + float(s)


def parse_ffmpeg_duration(line: str) -> Optional[float]:
    m = _DURATION_RE.search(line or "")
    if not m:
        return None
    return _hms_to_seconds(*m.groups())


def parse_ffmpeg_time(line: str) -> Optional[float]:
    m = _TIME_RE.search(line or "")
    if not m:
        return None
    return _hms_to_seconds(*m.groups())


def find_ffmpeg() -> Optional[str]:
    import video_dl as _vd

    return _vd.find_ffmpeg()


def missing_ffmpeg_hint() -> str:
    try:
        import video_dl as _vd

        hint = _vd.FFMPEG_INSTALL_HINT
    except Exception:
        hint = "winget install Gyan.FFmpeg"
    return (
        "未找到 ffmpeg：TS 转 MP4 需要 ffmpeg。\n"
        f"安装方法（PowerShell）：{hint}  （装好后重开本程序）"
    )


def _format_cmd(cmd: Sequence[str]) -> str:
    try:
        if sys.platform == "win32":
            return subprocess.list2cmdline(list(cmd))
    except Exception:
        pass
    return " ".join(str(x) for x in cmd)


def _popen_kwargs() -> dict:
    try:
        import video_dl as _vd

        return _vd.popen_kwargs()
    except Exception:
        kw = dict(
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        if sys.platform == "win32":
            kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        return kw


def _kill_process_tree(proc: Optional[subprocess.Popen]) -> None:
    try:
        import video_dl as _vd

        _vd.kill_process_tree(proc)
        return
    except Exception:
        pass
    if proc is None or proc.poll() is not None:
        return
    try:
        if sys.platform == "win32":
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
                timeout=15,
            )
        else:
            proc.terminate()
        proc.wait(timeout=5)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def output_is_valid(path) -> bool:
    """True when *path* is an existing non-empty file."""
    try:
        p = Path(path)
        return p.is_file() and p.stat().st_size > 0
    except (OSError, TypeError, ValueError):
        return False


def delete_source_after_success(
    sources: Sequence,
    dest,
    *,
    on_log=None,
) -> List[Path]:
    """Delete source ``.ts`` files only after *dest* is a non-empty output.

    Never raises: a locked or missing source is logged and skipped.
    Returns the paths that were actually removed.
    """
    log = on_log if on_log is not None else (lambda _m: None)
    dest_p = Path(dest)
    if not output_is_valid(dest_p):
        return []
    try:
        dest_key = str(dest_p.resolve()).lower()
    except OSError:
        dest_key = str(dest_p).lower()
    deleted: List[Path] = []
    for raw in sources:
        src = Path(raw)
        if not is_ts_file(src):
            continue
        try:
            src_key = str(src.resolve()).lower()
        except OSError:
            src_key = str(src).lower()
        if src_key == dest_key:
            log(f"跳过删除源文件（与输出是同一路径）：{src}")
            continue
        if not src.exists():
            continue
        try:
            src.unlink()
        except OSError as exc:
            log(f"删除源文件失败（转换已成功）：{src}（{exc}）")
            continue
        if src.exists():
            log(f"删除源文件失败（转换已成功）：{src}（文件仍存在）")
            continue
        log(f"已删除源文件：{src}")
        deleted.append(src)
    return deleted


def remove_quietly(path) -> None:
    if path is None:
        return
    try:
        Path(path).unlink(missing_ok=True)
    except OSError:
        pass


def _finalize_output(partial: Path, dest: Path) -> bool:
    try:
        if not partial.is_file() or partial.stat().st_size <= 0:
            remove_quietly(partial)
            return False
    except OSError:
        remove_quietly(partial)
        return False
    try:
        os.replace(partial, dest)
        return dest.is_file() and dest.stat().st_size > 0
    except OSError:
        remove_quietly(partial)
        return False


class ConvertRunner:
    """Convert ``.ts`` files to ``.mp4`` (optionally concat) on a worker thread.

    Events passed to ``on_event`` (caller should push them into a queue for Tk):

    - ``("log", text)``
    - ``("start", idx, n, path)``
    - ``("progress", idx, n, info_dict)``  info has ``percent`` and ``text``
    - ``("item_done", idx, n, path, returncode, out_path_or_None)``
    - ``("source_deleted", path)``  only when delete_source removed a ``.ts``
    - ``("finished", ok, failed, cancelled)``
    """

    def __init__(
        self,
        files: Sequence[Path],
        ffmpeg: str,
        *,
        merge: bool = False,
        delete_source: bool = False,
        on_event: Callable[[tuple], None],
        crf: int = DEFAULT_CRF,
        preset: str = DEFAULT_PRESET,
    ) -> None:
        self.files = [Path(p) for p in files]
        self.ffmpeg = str(ffmpeg)
        self.merge = bool(merge) and len(self.files) >= 2
        self.delete_source = bool(delete_source)
        self.on_event = on_event
        self.crf = int(crf)
        self.preset = str(preset)
        self._cancel = threading.Event()
        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen] = None
        self.cancelled = False

    def cancel(self) -> None:
        self.cancelled = True
        self._cancel.set()
        with self._lock:
            proc = self._proc
        if proc is not None:
            _kill_process_tree(proc)

    def run(self) -> Tuple[int, int, bool]:
        if self.merge:
            ok, failed = self._run_merge()
        else:
            ok, failed = self._run_each()
        cancelled = self.cancelled or self._cancel.is_set()
        self.cancelled = cancelled
        self.on_event(("finished", ok, failed, cancelled))
        return ok, failed, cancelled

    def _run_each(self) -> Tuple[int, int]:
        n = len(self.files)
        ok = 0
        failed = 0
        reserved: List[Path] = []
        for i, src in enumerate(self.files, start=1):
            if self._cancel.is_set():
                self.cancelled = True
                for j, src2 in enumerate(self.files[i - 1 :], start=i):
                    self.on_event(("item_done", j, n, src2, -1, None))
                    failed += 1
                break
            dest = build_output_path(src, reserved)
            reserved.append(dest)
            out, rc = self._convert_one(src, dest, i, n)
            if rc == 0 and out is not None:
                ok += 1
                self._delete_sources([src], out)
            else:
                failed += 1
                if dest in reserved:
                    reserved.remove(dest)
            self.on_event(("item_done", i, n, src, rc, out))
            if self._cancel.is_set() and i < n:
                self.cancelled = True
                for j, src2 in enumerate(self.files[i:], start=i + 1):
                    self.on_event(("item_done", j, n, src2, -1, None))
                    failed += 1
                break
        return ok, failed

    def _run_merge(self) -> Tuple[int, int]:
        n = 1
        srcs = self.files
        first = srcs[0]
        self.on_event(("start", 1, n, first))
        self.on_event(("log", f"合并 {len(srcs)} 个 TS → 一个 MP4（按列表顺序）"))
        if self._cancel.is_set():
            self.cancelled = True
            self.on_event(("item_done", 1, n, first, -1, None))
            return 0, 1
        missing = [p for p in srcs if not p.is_file()]
        if missing:
            for p in missing:
                self.on_event(("log", f"文件不存在：{p}"))
            self.on_event(("item_done", 1, n, first, 1, None))
            return 0, 1
        dest = build_merge_output_path(srcs)
        out, rc = self._convert_merge(srcs, dest, 1, n)
        if rc == 0 and out is not None:
            self._delete_sources(srcs, out)
        self.on_event(("item_done", 1, n, first, rc, out))
        return (1, 0) if rc == 0 and out is not None else (0, 1)

    def _delete_sources(self, sources: Sequence[Path], dest: Path) -> None:
        if not self.delete_source:
            return
        deleted = delete_source_after_success(
            sources,
            dest,
            on_log=lambda m: self.on_event(("log", m)),
        )
        for p in deleted:
            self.on_event(("source_deleted", p))

    def _convert_one(self, src: Path, dest: Path, idx: int, n: int) -> Tuple[Optional[Path], int]:
        self.on_event(("start", idx, n, src))
        self.on_event(("log", f"转换：{src} → {dest.name}"))
        if self._cancel.is_set():
            self.cancelled = True
            return None, -1
        if not src.is_file():
            self.on_event(("log", f"文件不存在：{src}"))
            return None, 1
        partial = partial_path(dest)
        attempts = [
            (
                "无损封装（aac_adtstoasc）",
                build_remux_command(self.ffmpeg, src, partial, adts_bitstream_filter=True),
            ),
            (
                "无损封装",
                build_remux_command(self.ffmpeg, src, partial, adts_bitstream_filter=False),
            ),
            (
                "重编码 H.264/AAC",
                build_reencode_command(
                    self.ffmpeg, src, partial, crf=self.crf, preset=self.preset
                ),
            ),
        ]
        return self._run_attempts(attempts, dest, partial, idx, n)

    def _convert_merge(
        self, srcs: Sequence[Path], dest: Path, idx: int, n: int
    ) -> Tuple[Optional[Path], int]:
        partial = partial_path(dest)
        tmp_dir = None
        concat_list = None
        try:
            tmp_dir = tempfile.TemporaryDirectory(prefix="ts2mp4_")
            concat_list = Path(tmp_dir.name) / "concat.txt"
            write_concat_list(srcs, concat_list)
            self.on_event(("log", f"合并输出：{dest}"))
            attempts = [
                (
                    "无损合并（aac_adtstoasc）",
                    build_concat_command(
                        self.ffmpeg,
                        concat_list,
                        partial,
                        adts_bitstream_filter=True,
                        reencode=False,
                    ),
                ),
                (
                    "无损合并",
                    build_concat_command(
                        self.ffmpeg,
                        concat_list,
                        partial,
                        adts_bitstream_filter=False,
                        reencode=False,
                    ),
                ),
                (
                    "重编码合并 H.264/AAC",
                    build_concat_command(
                        self.ffmpeg,
                        concat_list,
                        partial,
                        reencode=True,
                        crf=self.crf,
                        preset=self.preset,
                    ),
                ),
            ]
            return self._run_attempts(attempts, dest, partial, idx, n)
        except OSError as exc:
            self.on_event(("log", f"准备合并列表失败：{exc}"))
            remove_quietly(partial)
            return None, 1
        finally:
            if tmp_dir is not None:
                try:
                    tmp_dir.cleanup()
                except Exception:
                    pass

    def _run_attempts(
        self,
        attempts: Sequence[Tuple[str, List[str]]],
        dest: Path,
        partial: Path,
        idx: int,
        n: int,
    ) -> Tuple[Optional[Path], int]:
        last_rc = 1
        for i, (label, cmd) in enumerate(attempts):
            if self._cancel.is_set():
                self.cancelled = True
                remove_quietly(partial)
                self.on_event(("log", "已取消转换"))
                return None, -1
            remove_quietly(partial)
            if i == 0:
                self.on_event(("log", f"尝试{label}…"))
            else:
                self.on_event(("log", f"上一方式失败，改试{label}…"))
            self.on_event(("progress", idx, n, {"percent": 0.0, "text": label}))
            rc = self._run_cmd(cmd, idx, n, label)
            last_rc = rc
            if self._cancel.is_set():
                self.cancelled = True
                remove_quietly(partial)
                remove_quietly(dest)  # should not exist yet, but be safe if replace happened
                self.on_event(("log", "已取消转换"))
                return None, -1
            if rc == 0 and _finalize_output(partial, dest):
                self.on_event(("progress", idx, n, {"percent": 100.0, "text": "完成"}))
                self.on_event(("log", f"转换成功（{label}）：{dest}"))
                return dest, 0
            remove_quietly(partial)
            if rc == 0:
                self.on_event(("log", f"{label}未生成有效输出"))
        self.on_event(("log", f"转换失败（退出码 {last_rc}）"))
        return None, last_rc if last_rc else 1

    def _run_cmd(self, cmd: Sequence[str], idx: int, n: int, label: str) -> int:
        self.on_event(("log", "$ " + _format_cmd(cmd)))
        duration: Optional[float] = None
        try:
            proc = subprocess.Popen(list(cmd), **_popen_kwargs())
        except OSError as exc:
            self.on_event(("log", f"无法启动进程: {exc}"))
            return 1

        with self._lock:
            self._proc = proc
        if self._cancel.is_set():
            _kill_process_tree(proc)
        assert proc.stdout is not None
        try:
            while True:
                if self._cancel.is_set():
                    _kill_process_tree(proc)
                    self.on_event(("log", "（已请求取消，正在终止子进程…）"))
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        pass
                    return -1
                line = proc.stdout.readline()
                if line:
                    text = line.rstrip("\r\n")
                    if text:
                        self.on_event(("log", text))
                        d = parse_ffmpeg_duration(text)
                        if d:
                            duration = d
                        t = parse_ffmpeg_time(text)
                        if t is not None:
                            if duration and duration > 0:
                                pct = max(0.0, min(99.0, 100.0 * t / duration))
                            else:
                                pct = 0.0
                            self.on_event(
                                ("progress", idx, n, {"percent": pct, "text": label})
                            )
                    continue
                if proc.poll() is not None:
                    rest = proc.stdout.read()
                    if rest:
                        for part in rest.splitlines():
                            if part:
                                self.on_event(("log", part))
                    break
                time.sleep(0.02)
            return int(proc.returncode if proc.returncode is not None else 1)
        finally:
            with self._lock:
                if self._proc is proc:
                    self._proc = None
