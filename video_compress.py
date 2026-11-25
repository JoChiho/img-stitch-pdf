# -*- coding: utf-8 -*-
"""视频压缩核心逻辑 — 无 Tk 依赖，便于单元测试。

把体积很大的成片（例如 Topaz 导出的 4K）用 NVIDIA NVENC 压到视觉无损的大小，
保持分辨率和帧率不变。优先 ``hevc_nvenc`` / ``av1_nvenc``，没有硬件编码时回退
``libx265``（CRF）。音频默认 ``copy``，无法封装进 MP4 时再转 AAC 320k。

输出写到临时 ``*.part.mp4``，成功后再原子替换为目标文件；取消或失败会清掉不完整输出。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

import video_dl as _vd

find_ffmpeg = _vd.find_ffmpeg
popen_kwargs = _vd.popen_kwargs
kill_process_tree = _vd.kill_process_tree
run_capture = _vd.run_capture
remove_file_quietly = _vd.remove_file_quietly

EventCallback = Callable[[tuple], None]

ENCODER_HEVC = "hevc"
ENCODER_AV1 = "av1"
DEFAULT_ENCODER = ENCODER_HEVC
ENCODER_CHOICES = (ENCODER_HEVC, ENCODER_AV1)

ENCODER_HEVC_NVENC = "hevc_nvenc"
ENCODER_AV1_NVENC = "av1_nvenc"
ENCODER_X265 = "libx265"

NVENC_PRESET = "p7"
NVENC_TUNE = "hq"
LIBX265_PRESET = "slow"

QUALITY_EXTREME = "extreme"
QUALITY_HIGH = "high"
QUALITY_BALANCED = "balanced"
QUALITY_CUSTOM = "custom"
DEFAULT_QUALITY = QUALITY_HIGH
DEFAULT_CQ = 20
MIN_CQ = 0
MAX_CQ = 51

QUALITY_PRESETS: Dict[str, Tuple[str, Optional[int]]] = {
    QUALITY_EXTREME: ("极高画质", 18),
    QUALITY_HIGH: ("高画质·推荐", 20),
    QUALITY_BALANCED: ("均衡", 23),
    QUALITY_CUSTOM: ("自定义", None),
}

DURATION_TOLERANCE = 1.0

VIDEO_EXTS = (".mp4", ".mkv", ".webm", ".mov", ".avi", ".m4v", ".wmv", ".ts", ".flv")
OUTPUT_SUFFIX = "_压缩"
AAC_BITRATE = "320k"

_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_TIME_RE = re.compile(r"time=(\d+):(\d+):(\d+(?:\.\d+)?)")
_NATURAL_SPLIT = re.compile(r"(\d+)")
_TEN_BIT_FMT_RE = re.compile(
    r"(?:p010|p210|p012|p016|p216|yuv\w*10|yuv\w*12|yuv\w*16|\b10le\b|\b10be\b)",
    re.I,
)


# ---------------------------------------------------------------- paths / tools


def find_ffprobe(
    ffmpeg: Optional[str] = None,
    which: Callable[[str], Optional[str]] = shutil.which,
) -> Optional[str]:
    """ffprobe next to ffmpeg, else PATH."""
    if ffmpeg:
        cand = Path(ffmpeg).with_name("ffprobe.exe" if sys.platform == "win32" else "ffprobe")
        if cand.is_file():
            return str(cand)
        alt = Path(ffmpeg).parent / ("ffprobe.exe" if Path(ffmpeg).suffix.lower() == ".exe" else "ffprobe")
        if alt.is_file():
            return str(alt)
    return which("ffprobe")


def parse_encoder_list(text: str) -> List[str]:
    """Extract encoder names from ``ffmpeg -encoders`` output."""
    found: List[str] = []
    for line in (text or "").splitlines():
        s = line.strip()
        if not s or s.startswith("-") or s.startswith("Encoders") or s.startswith("------"):
            continue
        parts = s.split()
        if len(parts) >= 2 and len(parts[0]) >= 5 and parts[0][0] in "VAS":
            found.append(parts[1])
        elif len(parts) >= 1 and parts[0] in (
            ENCODER_HEVC_NVENC,
            ENCODER_AV1_NVENC,
            ENCODER_X265,
        ):
            found.append(parts[0])
    return found


def ffmpeg_has_encoder(encoders: Sequence[str], name: str) -> bool:
    return name in set(encoders)


def list_ffmpeg_encoders(ffmpeg: str, run=run_capture) -> List[str]:
    rc, out = run([str(ffmpeg), "-hide_banner", "-encoders"], timeout=30)
    return parse_encoder_list(out or "")


def normalize_encoder_choice(value: Optional[str]) -> str:
    """Map UI / config aliases to ``hevc`` or ``av1``."""
    pref = (value or DEFAULT_ENCODER).strip().lower().replace("-", "_")
    if pref in {ENCODER_AV1, ENCODER_AV1_NVENC, "av01", "av1_nvenc", "libsvtav1", "libaom_av1"}:
        return ENCODER_AV1
    if pref in {ENCODER_HEVC, ENCODER_HEVC_NVENC, "h265", "x265", ENCODER_X265, "hvc1", "hev1"}:
        return ENCODER_HEVC
    return DEFAULT_ENCODER


def select_encoder(preference: Optional[str], encoders: Sequence[str]) -> Tuple[str, bool, str]:
    """Resolve a family (``hevc`` / ``av1``) to a concrete ffmpeg encoder.

    Returns ``(encoder_name, used_fallback, note)``. Falls back to ``libx265``
    when the preferred NVENC encoder is missing.
    """
    family = normalize_encoder_choice(preference)
    wanted = ENCODER_HEVC_NVENC if family == ENCODER_HEVC else ENCODER_AV1_NVENC
    if ffmpeg_has_encoder(encoders, wanted):
        return wanted, False, ""
    if ffmpeg_has_encoder(encoders, ENCODER_X265):
        note = f"未找到 {wanted}，改用 {ENCODER_X265}（CPU 编码，速度较慢）"
        return ENCODER_X265, True, note
    note = f"未找到 {wanted} 或 {ENCODER_X265}，将无法压缩"
    return wanted, True, note


def clamp_cq(value) -> int:
    try:
        n = int(round(float(value)))
    except (TypeError, ValueError):
        n = DEFAULT_CQ
    return max(MIN_CQ, min(MAX_CQ, n))


def normalize_quality_choice(value: Optional[str]) -> str:
    raw = (value or DEFAULT_QUALITY).strip().lower()
    aliases = {
        "extreme": QUALITY_EXTREME,
        "极高画质": QUALITY_EXTREME,
        "max": QUALITY_EXTREME,
        "high": QUALITY_HIGH,
        "高画质": QUALITY_HIGH,
        "高画质·推荐": QUALITY_HIGH,
        "recommended": QUALITY_HIGH,
        "default": QUALITY_HIGH,
        "balanced": QUALITY_BALANCED,
        "均衡": QUALITY_BALANCED,
        "medium": QUALITY_BALANCED,
        "custom": QUALITY_CUSTOM,
        "自定义": QUALITY_CUSTOM,
    }
    return aliases.get(raw, DEFAULT_QUALITY if raw not in QUALITY_PRESETS else raw)


def quality_cq(quality: Optional[str], custom_cq: Optional[int] = None) -> int:
    key = normalize_quality_choice(quality)
    if key == QUALITY_CUSTOM:
        return clamp_cq(custom_cq if custom_cq is not None else DEFAULT_CQ)
    _label, cq = QUALITY_PRESETS[key]
    return clamp_cq(cq if cq is not None else DEFAULT_CQ)


def quality_label(quality: Optional[str]) -> str:
    key = normalize_quality_choice(quality)
    return QUALITY_PRESETS[key][0]


def is_video_file(path) -> bool:
    try:
        return Path(path).suffix.lower() in VIDEO_EXTS
    except (TypeError, ValueError):
        return False


def natural_key(name: str):
    parts = _NATURAL_SPLIT.split(name.lower())
    return [int(p) if p.isdigit() else p for p in parts]


def collect_video_files(paths: Sequence) -> List[Path]:
    """Keep dropped video files and top-level videos in dropped folders."""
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
                    children = [c for c in p.iterdir() if c.is_file() and is_video_file(c)]
                except OSError:
                    continue
                for c in sorted(children, key=lambda q: natural_key(q.name)):
                    _add(c)
            elif p.is_file() and is_video_file(p):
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
    """``foo.mp4`` → ``foo_压缩.mp4`` beside the source; never overwrite an existing file."""
    src = Path(src)
    return unique_output_path(src.with_name(f"{src.stem}{OUTPUT_SUFFIX}.mp4"), reserved)


def partial_path(dest: Path) -> Path:
    """Temporary sibling written during conversion (``foo_压缩.part.mp4``)."""
    dest = Path(dest)
    return dest.with_name(dest.stem + ".part" + dest.suffix)


# ---------------------------------------------------------------- media info


def is_10bit(pix_fmt: Optional[str] = None, bits_per_raw_sample: Optional[int] = None) -> bool:
    if bits_per_raw_sample is not None:
        try:
            if int(bits_per_raw_sample) >= 10:
                return True
        except (TypeError, ValueError):
            pass
    fmt = (pix_fmt or "").strip().lower()
    if not fmt:
        return False
    return bool(_TEN_BIT_FMT_RE.search(fmt))


def parse_frame_rate(value: Optional[str]) -> Tuple[str, float]:
    raw = (value or "").strip()
    if not raw:
        return "30", 30.0
    if "/" in raw:
        a, b = raw.split("/", 1)
        try:
            num, den = float(a), float(b)
            if den == 0 or num <= 0:
                return "30", 30.0
            return raw, num / den
        except ValueError:
            return "30", 30.0
    try:
        fps = float(raw)
    except ValueError:
        return "30", 30.0
    if fps <= 0:
        return "30", 30.0
    if fps == int(fps):
        return str(int(fps)), fps
    return raw, fps


@dataclass
class VideoInfo:
    path: Path
    width: int = 0
    height: int = 0
    fps_str: str = "30"
    fps: float = 30.0
    duration: float = 0.0
    has_audio: bool = False
    audio_codec: Optional[str] = None
    pix_fmt: Optional[str] = None
    bits_per_raw_sample: Optional[int] = None
    nb_frames: Optional[int] = None

    @property
    def ten_bit(self) -> bool:
        return is_10bit(self.pix_fmt, self.bits_per_raw_sample)


def _json_loads(text: str):
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None


def parse_ffprobe_json(data: dict, path) -> VideoInfo:
    streams = data.get("streams") or []
    fmt = data.get("format") or {}
    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    a = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if not v:
        raise ValueError("没有视频流")
    width = int(v.get("width") or 0)
    height = int(v.get("height") or 0)
    fps_str, fps = parse_frame_rate(v.get("avg_frame_rate") or v.get("r_frame_rate"))
    dur_s = v.get("duration") or fmt.get("duration")
    try:
        duration = float(dur_s) if dur_s is not None else 0.0
    except (TypeError, ValueError):
        duration = 0.0
    nb = v.get("nb_frames")
    try:
        nb_frames = int(nb) if nb not in (None, "N/A", "") else None
    except (TypeError, ValueError):
        nb_frames = None
    if duration <= 0 and nb_frames and fps:
        duration = nb_frames / fps
    bits = v.get("bits_per_raw_sample")
    try:
        bits_i = int(bits) if bits not in (None, "N/A", "") else None
    except (TypeError, ValueError):
        bits_i = None
    return VideoInfo(
        path=Path(path),
        width=width,
        height=height,
        fps_str=fps_str,
        fps=fps,
        duration=duration,
        has_audio=a is not None,
        audio_codec=(a.get("codec_name") if a else None),
        pix_fmt=v.get("pix_fmt") or None,
        bits_per_raw_sample=bits_i,
        nb_frames=nb_frames,
    )


def probe_video(ffprobe: str, path, run=run_capture) -> VideoInfo:
    cmd = [
        str(ffprobe),
        "-v",
        "error",
        "-show_entries",
        "stream=codec_type,codec_name,width,height,r_frame_rate,avg_frame_rate,"
        "duration,nb_frames,pix_fmt,bits_per_raw_sample",
        "-show_entries",
        "format=duration",
        "-of",
        "json",
        str(path),
    ]
    rc, out = run(cmd, timeout=60)
    if rc != 0 or not out:
        raise ValueError(f"ffprobe 失败（{rc}）：{out[:400] if out else '无输出'}")
    data = _json_loads(out)
    if not data:
        raise ValueError("ffprobe 输出不是 JSON")
    return parse_ffprobe_json(data, path)


def probe_duration(ffprobe: str, path, run=run_capture) -> Optional[float]:
    try:
        info = probe_video(ffprobe, path, run=run)
    except Exception:
        return None
    return info.duration if info.duration > 0 else None


def durations_match(
    src_dur: Optional[float],
    out_dur: Optional[float],
    tolerance: float = DURATION_TOLERANCE,
) -> bool:
    if src_dur is None or out_dur is None:
        return False
    try:
        s, o = float(src_dur), float(out_dur)
    except (TypeError, ValueError):
        return False
    if s <= 0 or o <= 0:
        return False
    return abs(s - o) <= float(tolerance)


def file_size(path) -> int:
    try:
        p = Path(path)
        if p.is_file():
            return int(p.stat().st_size)
    except OSError:
        return 0
    return 0


def output_is_valid(path) -> bool:
    try:
        p = Path(path)
        return p.is_file() and p.stat().st_size > 0
    except (OSError, TypeError, ValueError):
        return False


def format_bytes(n: int) -> str:
    n = max(0, int(n))
    for unit, size in (("GB", 1024 ** 3), ("MB", 1024 ** 2), ("KB", 1024)):
        if n >= size or unit == "KB" and n >= 1024:
            val = n / size
            if val >= 10:
                return f"{val:.1f} {unit}"
            return f"{val:.2f} {unit}"
    return f"{n} B"


def format_size_ratio(src_size: int, out_size: int) -> str:
    if src_size <= 0:
        return f"输出 {format_bytes(out_size)}"
    pct = 100.0 * out_size / src_size
    return f"{format_bytes(src_size)} → {format_bytes(out_size)}（为原来的 {pct:.1f}%）"


# ---------------------------------------------------------------- ffmpeg progress / commands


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


def build_compress_command(
    ffmpeg: str,
    src,
    dest,
    *,
    encoder: str,
    cq: int = DEFAULT_CQ,
    ten_bit: bool = False,
    audio_copy: bool = True,
) -> List[str]:
    """Build an ffmpeg command that keeps resolution and frame rate unchanged."""
    encoder = (encoder or ENCODER_HEVC_NVENC).strip()
    cq_i = clamp_cq(cq)
    cmd: List[str] = [
        str(ffmpeg),
        "-y",
        "-hide_banner",
        "-i",
        str(src),
        "-c:v",
        encoder,
    ]
    if encoder in {ENCODER_HEVC_NVENC, ENCODER_AV1_NVENC}:
        cmd += [
            "-preset",
            NVENC_PRESET,
            "-tune",
            NVENC_TUNE,
            "-rc",
            "vbr",
            "-cq",
            str(cq_i),
            "-b:v",
            "0",
        ]
    else:
        # libx265 (or any other software fallback)
        cmd += ["-preset", LIBX265_PRESET, "-crf", str(cq_i)]

    if encoder in {ENCODER_HEVC_NVENC, ENCODER_X265}:
        cmd += ["-tag:v", "hvc1"]
    elif encoder == ENCODER_AV1_NVENC:
        cmd += ["-tag:v", "av01"]

    if ten_bit:
        if encoder in {ENCODER_HEVC_NVENC, ENCODER_AV1_NVENC}:
            cmd += ["-pix_fmt", "p010le", "-profile:v", "main10"]
        else:
            cmd += ["-pix_fmt", "yuv420p10le", "-profile:v", "main10"]

    if audio_copy:
        cmd += ["-c:a", "copy"]
    else:
        cmd += ["-c:a", "aac", "-b:a", AAC_BITRATE]

    cmd += ["-map_metadata", "0", "-movflags", "+faststart", "-f", "mp4", str(dest)]
    return cmd


def missing_ffmpeg_hint() -> str:
    try:
        hint = _vd.FFMPEG_INSTALL_HINT
    except Exception:
        hint = "winget install Gyan.FFmpeg"
    return (
        "未找到 ffmpeg / ffprobe：视频压缩需要 ffmpeg。\n"
        f"安装方法（PowerShell）：{hint}  （装好后重开本程序）"
    )


def probe_tools() -> dict:
    ffmpeg = find_ffmpeg()
    ffprobe = find_ffprobe(ffmpeg)
    encoders: List[str] = []
    error = None
    if ffmpeg:
        try:
            encoders = list_ffmpeg_encoders(ffmpeg)
        except Exception as exc:
            error = str(exc)
    return {
        "ffmpeg": ffmpeg,
        "ffprobe": ffprobe,
        "encoders": encoders,
        "has_hevc_nvenc": ffmpeg_has_encoder(encoders, ENCODER_HEVC_NVENC),
        "has_av1_nvenc": ffmpeg_has_encoder(encoders, ENCODER_AV1_NVENC),
        "has_libx265": ffmpeg_has_encoder(encoders, ENCODER_X265),
        "error": error,
    }


def _format_cmd(cmd: Sequence[str]) -> str:
    try:
        if sys.platform == "win32":
            return subprocess.list2cmdline(list(cmd))
    except Exception:
        pass
    return " ".join(str(x) for x in cmd)


def _popen_kwargs() -> dict:
    try:
        return popen_kwargs()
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
        kill_process_tree(proc)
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


def remove_quietly(path) -> None:
    if path is None:
        return
    try:
        Path(path).unlink(missing_ok=True)
    except OSError:
        pass


def delete_source_after_success(
    sources: Sequence,
    dest,
    *,
    src_duration: Optional[float] = None,
    out_duration: Optional[float] = None,
    on_log=None,
) -> List[Path]:
    """Delete source files only after *dest* is a non-empty, duration-matched output.

    Never raises: a locked or missing source is logged and skipped.
    Returns the paths that were actually removed.
    """
    log = on_log if on_log is not None else (lambda _m: None)
    dest_p = Path(dest)
    if not output_is_valid(dest_p):
        log("未删除源文件：压缩输出无效或为空")
        return []
    if not durations_match(src_duration, out_duration):
        log(
            "未删除源文件：输出时长与源文件相差超过 1 秒"
            f"（源 {src_duration if src_duration is not None else '未知'} 秒，"
            f"输出 {out_duration if out_duration is not None else '未知'} 秒）"
        )
        return []
    try:
        dest_key = str(dest_p.resolve()).lower()
    except OSError:
        dest_key = str(dest_p).lower()
    deleted: List[Path] = []
    for raw in sources:
        src = Path(raw)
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
            log(f"删除源文件失败（压缩已成功）：{src}（{exc}）")
            continue
        if src.exists():
            log(f"删除源文件失败（压缩已成功）：{src}（文件仍存在）")
            continue
        log(f"已删除源文件：{src}")
        deleted.append(src)
    return deleted


# ---------------------------------------------------------------- runner


class CompressRunner:
    """Sequential video-compress queue for a worker thread.

    Events passed to ``on_event`` (caller should push them into a queue for Tk):

    - ``("log", text)``
    - ``("start", idx, n, path)``
    - ``("progress", idx, n, info_dict)``  info has ``percent`` / ``overall`` / ``text``
    - ``("item_done", idx, n, path, returncode, out_path_or_None)``
    - ``("source_deleted", path)``
    - ``("finished", ok, failed, cancelled)``
    """

    def __init__(
        self,
        paths: Sequence,
        ffmpeg: str,
        ffprobe: str,
        *,
        encoder: str = DEFAULT_ENCODER,
        encoders: Optional[Sequence[str]] = None,
        quality: str = DEFAULT_QUALITY,
        cq: Optional[int] = None,
        delete_source: bool = False,
        skip_if_not_smaller: bool = True,
        on_event: EventCallback,
    ) -> None:
        self.paths = [Path(p) for p in paths]
        self.ffmpeg = str(ffmpeg)
        self.ffprobe = str(ffprobe)
        self.family = normalize_encoder_choice(encoder)
        self.encoders = list(encoders) if encoders is not None else None
        self.quality = normalize_quality_choice(quality)
        self.cq = quality_cq(self.quality, cq)
        self.delete_source = bool(delete_source)
        self.skip_if_not_smaller = bool(skip_if_not_smaller)
        self.on_event = on_event
        self._cancel = threading.Event()
        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen] = None
        self.cancelled = False
        self.concrete_encoder = ""
        self.encoder_note = ""

    def cancel(self) -> None:
        self.cancelled = True
        self._cancel.set()
        with self._lock:
            proc = self._proc
        if proc is not None:
            _kill_process_tree(proc)

    def _log(self, text: str) -> None:
        self.on_event(("log", text))

    def _resolve_encoder(self) -> Optional[str]:
        encoders = self.encoders
        if encoders is None:
            try:
                encoders = list_ffmpeg_encoders(self.ffmpeg)
            except Exception as exc:
                self._log(f"检测编码器失败：{exc}")
                encoders = []
            self.encoders = list(encoders)
        name, fallback, note = select_encoder(self.family, encoders or [])
        self.concrete_encoder = name
        self.encoder_note = note
        if fallback and note:
            self._log(note)
        if name not in (encoders or []) and name != ENCODER_X265:
            # still try; ffmpeg will error if missing
            pass
        if not name:
            return None
        if fallback and not ffmpeg_has_encoder(encoders or [], ENCODER_X265) and not ffmpeg_has_encoder(
            encoders or [], name
        ):
            self._log(f"没有可用的编码器（需要 {ENCODER_HEVC_NVENC} / {ENCODER_AV1_NVENC} 或 {ENCODER_X265}）")
            return None
        return name

    def run(self) -> Tuple[int, int, bool]:
        n = len(self.paths)
        ok = 0
        failed = 0
        encoder = self._resolve_encoder()
        if encoder is None and n:
            for i, src in enumerate(self.paths, start=1):
                self.on_event(("item_done", i, n, src, 1, None))
            failed = n
            self.on_event(("finished", ok, failed, self.cancelled))
            return ok, failed, self.cancelled

        label = "AV1" if self.family == ENCODER_AV1 else "H.265"
        if encoder:
            self._log(
                f"编码器：{encoder}（{label}，{quality_label(self.quality)} CQ/CRF {self.cq}）"
            )
        reserved: List[Path] = []
        for i, src in enumerate(self.paths, start=1):
            if self._cancel.is_set():
                self.cancelled = True
                for j, src2 in enumerate(self.paths[i - 1 :], start=i):
                    self.on_event(("item_done", j, n, src2, -1, None))
                    failed += 1
                break
            dest = build_output_path(src, reserved)
            reserved.append(dest)
            out, rc = self._compress_one(src, dest, i, n, encoder or ENCODER_HEVC_NVENC)
            if rc == 0 and out is not None:
                ok += 1
            else:
                failed += 1
                if dest in reserved:
                    reserved.remove(dest)
            self.on_event(("item_done", i, n, src, rc, out))
            if self._cancel.is_set() and i < n:
                self.cancelled = True
                for j, src2 in enumerate(self.paths[i:], start=i + 1):
                    self.on_event(("item_done", j, n, src2, -1, None))
                    failed += 1
                break
        cancelled = self.cancelled or self._cancel.is_set()
        self.cancelled = cancelled
        self.on_event(("finished", ok, failed, cancelled))
        return ok, failed, cancelled

    def _compress_one(
        self, src: Path, dest: Path, idx: int, n: int, encoder: str
    ) -> Tuple[Optional[Path], int]:
        self.on_event(("start", idx, n, src))
        self._log(f"压缩：{src} → {dest.name}")
        if self._cancel.is_set():
            self.cancelled = True
            return None, -1
        if not src.is_file():
            self._log(f"文件不存在：{src}")
            return None, 1

        try:
            info = probe_video(self.ffprobe, src)
        except Exception as exc:
            self._log(f"读取源视频信息失败：{exc}")
            return None, 1
        src_size = file_size(src)
        src_dur = info.duration if info.duration > 0 else None
        ten_bit = info.ten_bit
        dur_txt = f"时长 {src_dur:.2f} 秒" if src_dur is not None else "时长未知"
        bits_txt = "，10-bit" if ten_bit else ""
        self._log(
            f"源信息：{info.width}×{info.height} {info.fps_str} fps，"
            f"{dur_txt}，{format_bytes(src_size)}{bits_txt}"
        )

        partial = partial_path(dest)
        attempts = [
            ("音频复制", True),
        ]
        if info.has_audio:
            attempts.append(("音频转 AAC 320k", False))

        last_rc = 1
        for i, (label, audio_copy) in enumerate(attempts):
            if self._cancel.is_set():
                self.cancelled = True
                remove_quietly(partial)
                remove_quietly(dest)
                self._log("已取消压缩")
                return None, -1
            remove_quietly(partial)
            if i == 0:
                self._log(f"开始编码（{label}）…")
            else:
                self._log(f"上一方式失败，改试{label}…")
            cmd = build_compress_command(
                self.ffmpeg,
                src,
                partial,
                encoder=encoder,
                cq=self.cq,
                ten_bit=ten_bit,
                audio_copy=audio_copy,
            )
            self.on_event(("progress", idx, n, self._progress_info(idx, n, 0.0, label)))
            rc = self._run_cmd(cmd, idx, n, label, src_dur)
            last_rc = rc
            if self._cancel.is_set():
                self.cancelled = True
                remove_quietly(partial)
                remove_quietly(dest)
                self._log("已取消压缩")
                return None, -1
            if rc == 0 and _finalize_output(partial, dest):
                break
            remove_quietly(partial)
            if rc == 0:
                self._log(f"{label}未生成有效输出")
        else:
            self._log(f"压缩失败（退出码 {last_rc}）")
            return None, last_rc if last_rc else 1

        out_size = file_size(dest)
        out_info = None
        try:
            out_info = probe_video(self.ffprobe, dest)
        except Exception as exc:
            self._log(f"读取输出信息失败：{exc}")
        out_dur = out_info.duration if out_info and out_info.duration > 0 else None

        if out_info is not None:
            if info.width and out_info.width and (out_info.width, out_info.height) != (info.width, info.height):
                self._log(
                    f"警告：输出分辨率变为 {out_info.width}×{out_info.height}"
                    f"（源为 {info.width}×{info.height}）"
                )
            if info.fps and out_info.fps and abs(info.fps - out_info.fps) > 0.05:
                self._log(
                    f"警告：输出帧率变为 {out_info.fps_str}（源为 {info.fps_str}）"
                )

        if self.skip_if_not_smaller and src_size > 0 and out_size >= src_size:
            self._log(
                f"压缩后未变小（{format_size_ratio(src_size, out_size)}），"
                "已丢弃压缩结果并保留原文件"
            )
            remove_quietly(dest)
            return None, 1

        self._log(f"压缩成功：{format_size_ratio(src_size, out_size)} → {dest}")
        self.on_event(("progress", idx, n, self._progress_info(idx, n, 100.0, "完成")))
        self._delete_source(src, dest, src_dur, out_dur)
        return dest, 0

    def _progress_info(self, idx: int, n: int, percent: float, text: str) -> dict:
        n = max(1, int(n))
        overall = ((idx - 1) + max(0.0, min(100.0, percent)) / 100.0) / n * 100.0
        return {"percent": percent, "overall": overall, "text": text}

    def _delete_source(
        self,
        src: Path,
        dest: Path,
        src_dur: Optional[float],
        out_dur: Optional[float],
    ) -> None:
        if not self.delete_source:
            return
        deleted = delete_source_after_success(
            [src],
            dest,
            src_duration=src_dur,
            out_duration=out_dur,
            on_log=self._log,
        )
        for p in deleted:
            self.on_event(("source_deleted", p))

    def _run_cmd(
        self,
        cmd: Sequence[str],
        idx: int,
        n: int,
        label: str,
        duration: Optional[float],
    ) -> int:
        self._log("$ " + _format_cmd(cmd))
        known = duration if duration and duration > 0 else None
        try:
            proc = subprocess.Popen(list(cmd), **_popen_kwargs())
        except OSError as exc:
            self._log(f"无法启动进程: {exc}")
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
                    self._log("（已请求取消，正在终止子进程…）")
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        pass
                    return -1
                line = proc.stdout.readline()
                if line:
                    text = line.rstrip("\r\n")
                    if text:
                        # keep the log readable: only emit ffmpeg progress lines occasionally
                        if "time=" in text or "Duration:" in text or "error" in text.lower():
                            if "time=" not in text:
                                self._log(text)
                        d = parse_ffmpeg_duration(text)
                        if d:
                            known = d
                        t = parse_ffmpeg_time(text)
                        if t is not None:
                            if known and known > 0:
                                pct = max(0.0, min(99.0, 100.0 * t / known))
                            else:
                                pct = 0.0
                            self.on_event(
                                ("progress", idx, n, self._progress_info(idx, n, pct, label))
                            )
                    continue
                if proc.poll() is not None:
                    rest = proc.stdout.read()
                    if rest:
                        for part in rest.splitlines():
                            if part and ("error" in part.lower() or "Duration:" in part):
                                self._log(part)
                    break
                time.sleep(0.02)
            return int(proc.returncode if proc.returncode is not None else 1)
        finally:
            with self._lock:
                if self._proc is proc:
                    self._proc = None
