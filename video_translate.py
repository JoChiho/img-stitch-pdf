"""视频翻译：转录 + 翻译 + 硬烧录字幕（videocaptioner + ffmpeg）。

复现手工流程（无需 API Key）：

    videocaptioner transcribe <video> --asr jianying -o subtitle.srt
    videocaptioner subtitle subtitle.srt --translator google --target-language zh-Hans --no-optimize -o translated.srt
    ffmpeg -i <video> -vf subtitles=translated.srt -c:v libx264 -crf 23 -c:a aac <output>

输出写在源视频同目录：``原文件名_字幕版.<原扩展名>``。中间 SRT 放在系统临时目录；
可选把译好的 SRT 复制到源视频旁边。无 Tk 依赖，可供单元测试。
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Optional

DEFAULT_TARGET_LANGUAGE = "zh-Hans"
DEFAULT_ASR = "jianying"
DEFAULT_TRANSLATOR = "google"
DEFAULT_CRF = 23

VIDEO_EXTS: frozenset[str] = frozenset(
    {".mp4", ".mkv", ".mov", ".avi", ".webm", ".flv", ".m4v", ".wmv", ".ts"}
)

# Shown in the tab combobox; values are BCP 47 tags that videocaptioner accepts.
TARGET_LANGUAGES: tuple[tuple[str, str], ...] = (
    ("zh-Hans", "简体中文（zh-Hans）"),
    ("zh-Hant", "繁体中文（zh-Hant）"),
    ("en", "英语（en）"),
    ("ja", "日语（ja）"),
    ("ko", "韩语（ko）"),
    ("fr", "法语（fr）"),
    ("de", "德语（de）"),
    ("es", "西班牙语（es）"),
    ("ru", "俄语（ru）"),
    ("vi", "越南语（vi）"),
    ("th", "泰语（th）"),
    ("id", "印尼语（id）"),
)

_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_TIME_RE = re.compile(r"time=(\d+):(\d+):(\d+(?:\.\d+)?)")


def is_video_file(path) -> bool:
    try:
        return Path(path).suffix.lower() in VIDEO_EXTS
    except (TypeError, ValueError):
        return False


def normalize_target_language(value: Optional[str]) -> str:
    text = (value or "").strip()
    return text or DEFAULT_TARGET_LANGUAGE


def language_label(code: str) -> str:
    code = normalize_target_language(code)
    for key, label in TARGET_LANGUAGES:
        if key.lower() == code.lower():
            return label
    return code


def build_output_path(video: Path, output_dir: Optional[Path] = None) -> Path:
    """``{stem}_字幕版{suffix}`` in *output_dir*, or beside the source if omitted."""
    dest = Path(output_dir) if output_dir is not None else Path(video).parent
    suffix = video.suffix if video.suffix else ".mp4"
    return dest / f"{video.stem}_字幕版{suffix}"


def build_srt_output_path(video: Path, output_dir: Optional[Path] = None) -> Path:
    dest = Path(output_dir) if output_dir is not None else Path(video).parent
    return dest / f"{video.stem}_字幕版.srt"


def ffmpeg_subtitles_filter(srt: Path) -> str:
    """Windows-safe ffmpeg ``subtitles`` filter (escape ``:`` and ``'``)."""
    resolved = Path(srt).resolve()
    path_str = resolved.as_posix().replace("\\", "/")
    path_str = path_str.replace(":", r"\:")
    path_str = path_str.replace("'", r"\'")
    return f"subtitles='{path_str}'"


def tool_python_executable(executable: Optional[str] = None) -> str:
    """``python.exe`` next to ``pythonw.exe`` when the GUI was launched without a console."""
    exe = Path(executable or sys.executable)
    if exe.name.lower() == "pythonw.exe":
        cand = exe.with_name("python.exe")
        if cand.is_file():
            return str(cand)
    return str(exe)


def find_videocaptioner(which: Optional[Callable[[str], Optional[str]]] = None) -> Optional[str]:
    """Locate videocaptioner: PATH first, then Scripts next to this process's Python."""
    locate = which or shutil.which
    hit = locate("videocaptioner")
    if hit:
        return hit
    names = ["videocaptioner.exe", "videocaptioner"] if sys.platform == "win32" else ["videocaptioner"]
    roots = []
    exe = Path(sys.executable)
    roots.append(exe.parent / "Scripts")
    roots.append(exe.parent / "bin")
    if exe.name.lower() == "pythonw.exe":
        sibling = exe.with_name("python.exe")
        roots.append(sibling.parent / "Scripts")
    seen: set[str] = set()
    for root in roots:
        key = str(root).lower()
        if key in seen:
            continue
        seen.add(key)
        for name in names:
            cand = root / name
            if cand.is_file():
                return str(cand)
    return None


def find_ffmpeg() -> Optional[str]:
    """Reuse the ffmpeg locator already used by 视频下载 / 视频压缩."""
    import video_dl as _vd

    return _vd.find_ffmpeg()


def probe_tools() -> dict:
    """Locate videocaptioner and ffmpeg. Safe to call from a worker thread."""
    vc = find_videocaptioner()
    version = None
    if vc:
        import video_dl as _vd

        rc, out = _vd.run_capture([vc, "--version"], timeout=30)
        if rc == 0 and out:
            version = out.splitlines()[-1].strip()
        elif rc == 127:
            vc = None
    return {"videocaptioner": vc, "videocaptioner_version": version, "ffmpeg": find_ffmpeg()}


def build_transcribe_command(
    vc: str,
    video,
    srt,
    asr: str = DEFAULT_ASR,
) -> list[str]:
    return [str(vc), "transcribe", str(video), "--asr", asr, "-o", str(srt)]


def build_translate_command(
    vc: str,
    subtitle_srt,
    translated_srt,
    *,
    translator: str = DEFAULT_TRANSLATOR,
    target_language: str = DEFAULT_TARGET_LANGUAGE,
) -> list[str]:
    return [
        str(vc),
        "subtitle",
        str(subtitle_srt),
        "--translator",
        translator,
        "--target-language",
        normalize_target_language(target_language),
        "--no-optimize",
        "-o",
        str(translated_srt),
    ]


def build_burn_command(
    ffmpeg: str,
    video,
    srt,
    output,
    crf: int = DEFAULT_CRF,
) -> list[str]:
    return [
        str(ffmpeg),
        "-y",
        "-hide_banner",
        "-i",
        str(video),
        "-vf",
        ffmpeg_subtitles_filter(Path(srt)),
        "-c:v",
        "libx264",
        "-crf",
        str(int(crf)),
        "-c:a",
        "aac",
        str(output),
    ]


def build_install_videocaptioner_command(python_exe: Optional[str] = None) -> list[str]:
    return [tool_python_executable(python_exe), "-m", "pip", "install", "videocaptioner"]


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


def burn_progress_percent(time_s: float, duration_s: Optional[float], *, base: float = 55.0, span: float = 45.0) -> float:
    """Map burn-in time into the 55–100% window of a single file."""
    if duration_s and duration_s > 0:
        local = max(0.0, min(1.0, time_s / duration_s))
    else:
        local = 0.0
    return base + span * local


class TranslateRunner:
    """Sequential transcribe → translate → burn queue for a worker thread.

    Events passed to ``on_event`` (caller should push them into a queue for Tk):

    - ``("log", text)``
    - ``("start", idx, n, path)``
    - ``("progress", idx, n, info_dict)``  info has ``percent`` and ``text``
    - ``("item_done", idx, n, path, returncode, out_path_or_None)``
    - ``("finished", ok, failed, cancelled)``
    """

    def __init__(
        self,
        files: Sequence[Path],
        *,
        vc: str,
        ffmpeg: str,
        target_language: str = DEFAULT_TARGET_LANGUAGE,
        keep_srt: bool = False,
        asr: str = DEFAULT_ASR,
        translator: str = DEFAULT_TRANSLATOR,
        crf: int = DEFAULT_CRF,
        on_event: Callable[[tuple], None],
    ) -> None:
        self.files = [Path(p) for p in files]
        self.vc = str(vc)
        self.ffmpeg = str(ffmpeg)
        self.target_language = normalize_target_language(target_language)
        self.keep_srt = bool(keep_srt)
        self.asr = asr or DEFAULT_ASR
        self.translator = translator or DEFAULT_TRANSLATOR
        self.crf = int(crf)
        self.on_event = on_event
        self._cancel = threading.Event()
        self._proc: Optional[subprocess.Popen] = None
        self._lock = threading.Lock()
        self.cancelled = False

    def cancel(self) -> None:
        self.cancelled = True
        self._cancel.set()
        with self._lock:
            proc = self._proc
        if proc is not None:
            _kill_process_tree(proc)

    def run(self) -> None:
        ok = 0
        failed = 0
        n = len(self.files)
        if n == 0:
            self.on_event(("log", "队列为空，无文件可处理。"))
            self.on_event(("finished", 0, 0, False))
            return

        for index, src in enumerate(self.files, start=1):
            if self._cancel.is_set():
                for remaining in self.files[index - 1 :]:
                    self.on_event(("item_done", index, n, remaining, -1, None))
                    index += 1
                    failed += 1
                break
            self.on_event(("start", index, n, src))
            self._emit_progress(index, n, "准备中", 0.0)
            out_path, rc = self._process_one(src, index, n)
            if rc == 0:
                ok += 1
            else:
                failed += 1
            self.on_event(("item_done", index, n, src, rc, out_path))
            if self._cancel.is_set():
                for remaining in self.files[index:]:
                    self.on_event(("item_done", index + 1, n, remaining, -1, None))
                    index += 1
                    failed += 1
                break

        self.on_event(("finished", ok, failed, self.cancelled))

    def _emit_progress(self, idx: int, n: int, text: str, percent: float) -> None:
        pct = max(0.0, min(100.0, float(percent)))
        self.on_event(("progress", idx, n, {"percent": pct, "text": text}))

    def _process_one(self, video: Path, idx: int, n: int) -> tuple[Optional[Path], int]:
        log = lambda msg: self.on_event(("log", msg))  # noqa: E731
        video = Path(video)
        if not video.is_file():
            log(f"文件不存在: {video}")
            return None, 1
        if self._cancel.is_set():
            return None, -1

        out_path = build_output_path(video)
        try:
            with tempfile.TemporaryDirectory(prefix="vtr_") as tmp:
                temp_root = Path(tmp)
                subtitle_srt = temp_root / "subtitle.srt"
                translated_srt = temp_root / "translated.srt"

                self._emit_progress(idx, n, "转录中", 5.0)
                log(f"开始转录: {video.name}")
                code = self._run_cmd(
                    build_transcribe_command(self.vc, video, subtitle_srt, self.asr)
                )
                if self._cancel.is_set() or code == -1:
                    log("转录已取消")
                    return None, -1
                if code != 0 or not subtitle_srt.is_file():
                    log(f"转录失败（退出码 {code}）")
                    return None, code if code else 1
                log("转录完成")

                self._emit_progress(idx, n, "翻译中", 40.0)
                log(f"开始翻译 → {self.target_language}（{self.translator}）")
                code = self._run_cmd(
                    build_translate_command(
                        self.vc,
                        subtitle_srt,
                        translated_srt,
                        translator=self.translator,
                        target_language=self.target_language,
                    )
                )
                if self._cancel.is_set() or code == -1:
                    log("翻译已取消")
                    return None, -1
                if code != 0 or not translated_srt.is_file():
                    log(f"翻译失败（退出码 {code}）")
                    return None, code if code else 1
                log("翻译完成")

                self._emit_progress(idx, n, "烧录中", 55.0)
                log(f"开始烧录字幕 → {out_path.name}")
                duration: Optional[float] = None

                def on_burn_line(line: str) -> None:
                    nonlocal duration
                    dur = parse_ffmpeg_duration(line)
                    if dur is not None:
                        duration = dur
                    t = parse_ffmpeg_time(line)
                    if t is not None:
                        pct = burn_progress_percent(t, duration)
                        self._emit_progress(idx, n, "烧录中", pct)

                code = self._run_cmd(build_burn_command(self.ffmpeg, video, translated_srt, out_path, self.crf), on_line=on_burn_line)
                if self._cancel.is_set() or code == -1:
                    log("烧录已取消")
                    return None, -1
                if code != 0 or not out_path.is_file():
                    log(f"烧录失败（退出码 {code}）")
                    return None, code if code else 1

                if self.keep_srt:
                    srt_out = build_srt_output_path(video)
                    try:
                        shutil.copy2(translated_srt, srt_out)
                        log(f"已保留字幕: {srt_out}")
                    except OSError as exc:
                        log(f"保留 SRT 失败: {exc}")

                self._emit_progress(idx, n, "完成", 100.0)
                log(f"处理成功: {out_path}")
                return out_path, 0
        except OSError as exc:
            log(f"处理异常: {exc}")
            return None, 1

    def _run_cmd(self, cmd: Sequence[str], on_line: Optional[Callable[[str], None]] = None) -> int:
        self.on_event(("log", "$ " + _format_cmd(cmd)))
        try:
            proc = subprocess.Popen(list(cmd), **_popen_kwargs())
        except OSError as exc:
            self.on_event(("log", f"无法启动进程: {exc}"))
            return 1

        with self._lock:
            self._proc = proc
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
                        if on_line is not None:
                            on_line(text)
                    continue
                if proc.poll() is not None:
                    rest = proc.stdout.read()
                    if rest:
                        for part in rest.splitlines():
                            if part:
                                self.on_event(("log", part))
                                if on_line is not None:
                                    on_line(part)
                    break
                time.sleep(0.02)
            return int(proc.returncode if proc.returncode is not None else 1)
        finally:
            with self._lock:
                if self._proc is proc:
                    self._proc = None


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


def missing_videocaptioner_hint() -> str:
    return (
        "未找到 videocaptioner。点「安装 videocaptioner」会把它装进本工具使用的 Python"
        "（无需 API Key；用剪映免费语音识别 + Google 翻译，再把字幕烧进画面）。"
    )


def missing_ffmpeg_hint() -> str:
    try:
        import video_dl as _vd

        return _vd.ffmpeg_missing_message()
    except Exception:
        return "未找到 ffmpeg。烧录字幕需要 ffmpeg。安装方法（PowerShell）：winget install Gyan.FFmpeg"


if __name__ == "__main__":  # pragma: no cover
    info = probe_tools()
    print("videocaptioner:", info.get("videocaptioner"), info.get("videocaptioner_version"))
    print("ffmpeg:", info.get("ffmpeg"))
