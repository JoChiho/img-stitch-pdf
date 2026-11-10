# -*- coding: utf-8 -*-
"""视频放大（Real-ESRGAN ncnn-vulkan）核心逻辑 — 无 Tk 依赖，便于单元测试。

长视频按时间分段处理：抽帧 → 放大 → 编码该段 → 删除帧，从而限制临时磁盘占用。
已完成的分段可跳过（断点续跑）。最后拼接视频并保留原音轨与帧率。

引擎为官方 Windows 便携包 ``realesrgan-ncnn-vulkan``（Vulkan，无需 CUDA/PyTorch），
安装到项目下已 gitignore 的 ``tools/`` 目录。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Tuple
from urllib.parse import urlparse

import video_dl as _vd

find_ffmpeg = _vd.find_ffmpeg
popen_kwargs = _vd.popen_kwargs
kill_process_tree = _vd.kill_process_tree
run_capture = _vd.run_capture
stream_command = _vd.stream_command
remove_file_quietly = _vd.remove_file_quietly

EventCallback = Callable[[tuple], None]

PROJECT_DIR = Path(__file__).resolve().parent
TOOLS_DIRNAME = "tools"
ENGINE_EXENAME = "realesrgan-ncnn-vulkan.exe"
ENGINE_BIN_UNIX = "realesrgan-ncnn-vulkan"
GITHUB_RELEASES_API = "https://api.github.com/repos/xinntao/Real-ESRGAN/releases"
OFFICIAL_ZIP_FALLBACK = (
    "https://github.com/xinntao/Real-ESRGAN/releases/download/"
    "v0.2.5.0/realesrgan-ncnn-vulkan-20220424-windows.zip"
)
# Official 20220424 zip predates general-x4v3; fetch ncnn weights (same names as -n).
EXTRA_MODEL_FILES = (
    "realesr-general-x4v3.bin",
    "realesr-general-x4v3.param",
    "realesr-general-wdn-x4v3.bin",
    "realesr-general-wdn-x4v3.param",
)
EXTRA_MODEL_BASE = (
    "https://github.com/TransparentLC/realesrgan-gui/releases/download/additional-models/"
)
USER_AGENT = "img-stitch-pdf-video-upscale"

TARGET_PRESETS: Dict[str, Tuple[int, int]] = {
    "1080p": (1920, 1080),
    "2K": (2560, 1440),
    "4K": (3840, 2160),
}
DEFAULT_TARGET = "2K"
DEFAULT_MODEL = "realesr-general-x4v3"
DEFAULT_DENOISE = 0.3
DEFAULT_SEGMENT_SECONDS = 8.0
ENCODER_H264 = "h264"
ENCODER_HEVC = "hevc"
DEFAULT_ENCODER = ENCODER_H264
ENCODER_CHOICES = (ENCODER_H264, ENCODER_HEVC)
ENCODER_H264_NVENC = "h264_nvenc"
ENCODER_NVENC = "hevc_nvenc"
ENCODER_X264 = "libx264"
ENCODER_X265 = "libx265"
NVENC_CQ = 21
NVENC_CQ_H264 = 19
X264_CRF = 18

# (id, native scales or None=x4-only, supports denoise blend, label)
MODEL_INFO: Dict[str, Dict[str, object]] = {
    "realesr-general-x4v3": {
        "scales": (4,),
        "denoise": True,
        "label": "通用（真人/实拍，可调降噪）",
    },
    "realesrgan-x4plus": {
        "scales": (4,),
        "denoise": False,
        "label": "通用增强（x4plus）",
    },
    "realesr-animevideov3": {
        "scales": (2, 3, 4),
        "denoise": False,
        "label": "动漫（animevideov3）",
    },
}
MODEL_CHOICES = tuple(MODEL_INFO.keys())
WDN_MODEL = "realesr-general-wdn-x4v3"
VIDEO_EXTS = (".mp4", ".mkv", ".webm", ".mov", ".avi", ".m4v", ".wmv", ".ts", ".flv")
AUDIO_COPY_CODECS = {"aac", "mp3", "opus", "ac3", "eac3", "alac", "flac", "pcm_s16le"}

_PERCENT_RE = re.compile(r"(?<!\d)(?P<pct>\d{1,3}(?:\.\d+)?)\s*%")
_FFMPEG_FRAME_RE = re.compile(r"frame=\s*(?P<n>\d+)")
_FFMPEG_FPS_RE = re.compile(r"fps=\s*(?P<fps>\d+(?:\.\d+)?)")
_FFMPEG_SPEED_RE = re.compile(r"speed=\s*(?P<speed>\S+)")


# ---------------------------------------------------------------- paths / tools


def project_dir(override=None) -> Path:
    return Path(override) if override is not None else PROJECT_DIR


def tools_dir(root=None) -> Path:
    return project_dir(root) / TOOLS_DIRNAME


def engine_exe_name() -> str:
    return ENGINE_EXENAME if sys.platform == "win32" else ENGINE_BIN_UNIX


def find_realesrgan(
    which: Callable[[str], Optional[str]] = shutil.which,
    root=None,
) -> Optional[Path]:
    """Locate realesrgan-ncnn-vulkan: PATH first, then ``<project>/tools/**``."""
    name = engine_exe_name()
    # also accept the windows name on wine / mixed layouts
    names = (name, ENGINE_EXENAME, ENGINE_BIN_UNIX)
    for n in names:
        hit = which(n)
        if hit:
            p = Path(hit)
            if p.is_file():
                return p
    base = tools_dir(root)
    if not base.is_dir():
        return None
    for n in names:
        direct = base / n
        if direct.is_file():
            return direct
        nested = base / "realesrgan-ncnn-vulkan" / n
        if nested.is_file():
            return nested
    try:
        for n in names:
            for p in base.rglob(n):
                if p.is_file():
                    return p
    except OSError:
        return None
    return None


def models_dir_for(exe) -> Optional[Path]:
    if not exe:
        return None
    d = Path(exe).resolve().parent / "models"
    return d if d.is_dir() else Path(exe).resolve().parent / "models"


def find_ffprobe(
    ffmpeg: Optional[str] = None,
    which: Callable[[str], Optional[str]] = shutil.which,
) -> Optional[str]:
    """ffprobe next to ffmpeg, else PATH."""
    if ffmpeg:
        cand = Path(ffmpeg).with_name("ffprobe.exe" if sys.platform == "win32" else "ffprobe")
        if cand.is_file():
            return str(cand)
        # windows: ffmpeg.exe → ffprobe.exe already handled; also try no-suffix sibling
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
        # " V....D hevc_nvenc           NVIDIA NVENC hevc encoder"
        parts = s.split()
        if len(parts) >= 2 and len(parts[0]) >= 5 and parts[0][0] in "VAS":
            found.append(parts[1])
        elif len(parts) >= 1 and parts[0] in (
            ENCODER_H264_NVENC,
            ENCODER_NVENC,
            ENCODER_X264,
            ENCODER_X265,
        ):
            found.append(parts[0])
    return found


def ffmpeg_has_encoder(encoders: Sequence[str], name: str) -> bool:
    return name in set(encoders)


def normalize_encoder_choice(value: Optional[str]) -> str:
    """Map UI / config / CLI aliases to ``h264`` or ``hevc``."""
    pref = (value or DEFAULT_ENCODER).strip().lower()
    if pref in {ENCODER_HEVC, ENCODER_NVENC, "h265", ENCODER_X265}:
        return ENCODER_HEVC
    if pref in {ENCODER_H264, ENCODER_H264_NVENC, ENCODER_X264, "x264", "avc", "avc1", "auto"}:
        return ENCODER_H264
    return DEFAULT_ENCODER


def is_hevc_encoder(name: Optional[str]) -> bool:
    n = (name or "").strip().lower()
    return n in {ENCODER_HEVC, ENCODER_NVENC, ENCODER_X265, "h265"}


def select_encoder(preference: Optional[str], encoders: Sequence[str]) -> str:
    """Resolve a family (``h264`` / ``hevc``) to a concrete ffmpeg encoder.

    H.264 prefers ``h264_nvenc``, then ``libx264``.
    HEVC prefers ``hevc_nvenc``, then ``libx265``, then ``libx264``.
    """
    family = normalize_encoder_choice(preference)
    if family == ENCODER_H264:
        if ffmpeg_has_encoder(encoders, ENCODER_H264_NVENC):
            return ENCODER_H264_NVENC
        return ENCODER_X264
    if ffmpeg_has_encoder(encoders, ENCODER_NVENC):
        return ENCODER_NVENC
    if ffmpeg_has_encoder(encoders, ENCODER_X265):
        return ENCODER_X265
    return ENCODER_X264


def probe_engine_help(exe, run=run_capture) -> str:
    if not exe:
        return ""
    _rc, out = run([str(exe)], timeout=30)
    # some builds print usage on rc!=0
    return out or ""


def engine_supports_dn(help_text: Optional[str]) -> bool:
    if not help_text:
        return False
    return bool(re.search(r"(?:^|\s)-dn\b", help_text))


def list_model_files(models_dir) -> List[str]:
    d = Path(models_dir) if models_dir else None
    if d is None or not d.is_dir():
        return []
    names = set()
    for p in d.iterdir():
        if p.suffix.lower() in {".bin", ".param"}:
            names.add(p.stem)
    return sorted(names)


def probe_tools(root=None) -> Dict[str, object]:
    """Locate engine, models, ffmpeg/ffprobe, encoders. Safe from a worker thread."""
    exe = find_realesrgan(root=root)
    models = models_dir_for(exe) if exe else (tools_dir(root) / "realesrgan-ncnn-vulkan" / "models")
    help_text = probe_engine_help(exe) if exe else ""
    ffmpeg = find_ffmpeg()
    ffprobe = find_ffprobe(ffmpeg)
    encoders: List[str] = []
    if ffmpeg:
        rc, out = run_capture([ffmpeg, "-hide_banner", "-encoders"], timeout=30)
        if rc == 0:
            encoders = parse_encoder_list(out)
    return {
        "realesrgan": str(exe) if exe else None,
        "models_dir": str(models) if models else None,
        "models": list_model_files(models),
        "supports_dn": engine_supports_dn(help_text),
        "ffmpeg": ffmpeg,
        "ffprobe": ffprobe,
        "encoders": encoders,
        "encoder": select_encoder(DEFAULT_ENCODER, encoders),
    }


# ---------------------------------------------------------------- resolution / naming


def even_dim(n: int) -> int:
    """Next even integer >= 2 (yuv420p requires even width/height)."""
    n = int(n)
    if n < 2:
        return 2
    return n if n % 2 == 0 else n + 1


def normalize_target(name: Optional[str]) -> str:
    if not name:
        return DEFAULT_TARGET
    key = str(name).strip()
    aliases = {
        "1440p": "2K",
        "2k": "2K",
        "2560x1440": "2K",
        "1080": "1080p",
        "1920x1080": "1080p",
        "4k": "4K",
        "2160p": "4K",
        "3840x2160": "4K",
    }
    if key in TARGET_PRESETS:
        return key
    return aliases.get(key.lower(), DEFAULT_TARGET if key not in TARGET_PRESETS else key)


def target_size(name: Optional[str]) -> Tuple[int, int]:
    return TARGET_PRESETS[normalize_target(name)]


def compute_output_size(
    src_w: int, src_h: int, target: Optional[str] = DEFAULT_TARGET
) -> Tuple[int, int, float]:
    """Scale so height matches the target's height; preserve aspect ratio.

    1280x720 + 2K → (2560, 1440, 2.0). Dimensions are even.
    """
    if src_w <= 0 or src_h <= 0:
        raise ValueError(f"invalid source size: {src_w}x{src_h}")
    _tw, th = target_size(target)
    scale = th / float(src_h)
    out_w = even_dim(int(round(src_w * scale)))
    out_h = even_dim(int(round(src_h * scale)))
    return out_w, out_h, scale


def choose_inference_scale(model: Optional[str], needed_scale: float) -> int:
    """Pick ``-s`` for the model. x4-only models always use 4 (then ffmpeg downscales).

    animevideov3: smallest of 2/3/4 that is >= needed_scale, else 4.
    If needed_scale <= 1, still return the model's minimum native scale (caller may skip AI).
    """
    info = MODEL_INFO.get(model or DEFAULT_MODEL) or MODEL_INFO[DEFAULT_MODEL]
    scales: Sequence[int] = tuple(info["scales"])  # type: ignore[arg-type]
    if needed_scale <= 1:
        return int(min(scales))
    for s in sorted(int(x) for x in scales):
        if s + 1e-9 >= needed_scale:
            return s
    return int(max(scales))


def output_path(src, target: Optional[str] = DEFAULT_TARGET, out_dir=None) -> Path:
    """``<name>_2K.mp4`` beside the source, or under *out_dir*."""
    src_p = Path(src)
    dest_dir = Path(out_dir) if out_dir else src_p.parent
    key = normalize_target(target)
    return dest_dir / f"{src_p.stem}_{key}.mp4"


def work_dir_for(src, out_dir=None) -> Path:
    src_p = Path(src)
    dest_dir = Path(out_dir) if out_dir else src_p.parent
    return dest_dir / f".upscale_work_{src_p.stem}"


def is_video_file(path) -> bool:
    return Path(path).suffix.lower() in VIDEO_EXTS


# ---------------------------------------------------------------- denoise


def clamp_denoise(value: Optional[float]) -> float:
    try:
        v = float(value) if value is not None else DEFAULT_DENOISE
    except (TypeError, ValueError):
        v = DEFAULT_DENOISE
    return max(0.0, min(1.0, v))


def resolve_denoise(
    model: Optional[str],
    denoise: Optional[float],
    *,
    supports_dn: bool = False,
) -> Tuple[str, Optional[str], Optional[float], Optional[float]]:
    """Return ``(model_name, blend_model, blend_alpha, dn_flag)``.

    *dn_flag* is set only when the binary supports ``-dn``.
    *blend_model* + *blend_alpha* (0=primary, 1=wdn) when we must blend two outputs.
    """
    name = model or DEFAULT_MODEL
    if name not in MODEL_INFO:
        name = DEFAULT_MODEL
    info = MODEL_INFO[name]
    if not info.get("denoise"):
        return name, None, None, None
    dn = clamp_denoise(denoise)
    if dn <= 0.01:
        return name, None, None, (0.0 if supports_dn else None)
    if dn >= 0.99:
        return WDN_MODEL, None, None, (1.0 if supports_dn else None)
    if supports_dn:
        return name, None, None, dn
    return name, WDN_MODEL, dn, None


# ---------------------------------------------------------------- segments


@dataclass(frozen=True)
class Segment:
    index: int
    start: float
    duration: float

    @property
    def end(self) -> float:
        return self.start + self.duration

    def filename(self) -> str:
        return f"seg_{self.index:04d}.mp4"


def plan_segments(
    duration: float, segment_seconds: float = DEFAULT_SEGMENT_SECONDS
) -> List[Segment]:
    """Split *duration* into chunks. A tiny leftover tail is merged into the previous chunk."""
    dur = float(duration)
    seg = float(segment_seconds)
    if dur <= 0 or seg <= 0:
        return []
    out: List[Segment] = []
    t = 0.0
    i = 0
    while t < dur - 1e-9:
        d = min(seg, dur - t)
        if d < 0.08 and out:
            prev = out[-1]
            out[-1] = Segment(prev.index, prev.start, prev.duration + d)
            break
        out.append(Segment(i, t, d))
        t += d
        i += 1
    return out


def segment_duration_ok(
    actual: Optional[float],
    expected: float,
    *,
    abs_tol: float = 0.25,
    rel_tol: float = 0.1,
) -> bool:
    if actual is None or actual <= 0 or expected <= 0:
        return False
    tol = max(abs_tol, rel_tol * expected)
    return abs(actual - expected) <= tol


# ---------------------------------------------------------------- parsing / format


def parse_frame_rate(value: Optional[str]) -> Tuple[str, float]:
    """``'30000/1001'`` → that string plus 29.97…; invalid → ``('30', 30.0)``."""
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


def format_seconds(t: float) -> str:
    return f"{max(0.0, float(t)):.6f}"


def format_eta(seconds: Optional[float]) -> str:
    if seconds is None or seconds < 0 or seconds == float("inf"):
        return "--"
    s = int(round(seconds))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    if h:
        return f"{h}:{m:02d}:{sec:02d}"
    return f"{m}:{sec:02d}"


def format_progress(info: Dict[str, object]) -> str:
    parts = []
    if info.get("percent") is not None:
        parts.append(f"{float(info['percent']):.1f}%")
    if info.get("segment"):
        parts.append(str(info["segment"]))
    if info.get("frames"):
        parts.append(f"帧 {info['frames']}")
    if info.get("speed"):
        parts.append(f"速度 {info['speed']}")
    if info.get("eta"):
        parts.append(f"剩余 {info['eta']}")
    return " · ".join(parts) if parts else ""


def parse_realesrgan_progress(line: str) -> Optional[float]:
    """Parse a percent from engine output (e.g. ``25.00%``)."""
    if not line:
        return None
    clean = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", line)
    m = _PERCENT_RE.search(clean)
    if not m:
        return None
    try:
        pct = float(m.group("pct"))
    except ValueError:
        return None
    if pct < 0 or pct > 100:
        return None
    return pct


def parse_ffmpeg_stats(line: str) -> Optional[Dict[str, object]]:
    if not line or "frame=" not in line:
        return None
    out: Dict[str, object] = {}
    m = _FFMPEG_FRAME_RE.search(line)
    if m:
        out["frame"] = int(m.group("n"))
    m = _FFMPEG_FPS_RE.search(line)
    if m:
        out["fps"] = float(m.group("fps"))
    m = _FFMPEG_SPEED_RE.search(line)
    if m:
        out["speed"] = m.group("speed")
    return out or None


# ---------------------------------------------------------------- commands


def build_upscale_command(
    exe,
    inp,
    out,
    *,
    model: str = DEFAULT_MODEL,
    scale: int = 4,
    models_dir=None,
    fmt: str = "jpg",
    denoise: Optional[float] = None,
    supports_dn: bool = False,
    verbose: bool = True,
) -> List[str]:
    if not exe:
        raise ValueError("realesrgan command is empty")
    cmd = [
        str(exe),
        "-i",
        str(inp),
        "-o",
        str(out),
        "-n",
        model,
        "-s",
        str(int(scale)),
        "-f",
        fmt,
    ]
    if models_dir:
        cmd += ["-m", str(models_dir)]
    if supports_dn and denoise is not None:
        cmd += ["-dn", f"{clamp_denoise(denoise):.2f}"]
    if verbose:
        cmd.append("-v")
    return cmd


def build_extract_command(
    ffmpeg: str,
    src,
    start: float,
    duration: float,
    frame_pattern,
) -> List[str]:
    """Accurate seek (``-ss`` after ``-i``) so concat stays in sync."""
    return [
        str(ffmpeg),
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-stats",
        "-i",
        str(src),
        "-ss",
        format_seconds(start),
        "-t",
        format_seconds(duration),
        "-vsync",
        "0",
        "-q:v",
        "2",
        str(frame_pattern),
    ]


def build_encode_command(
    ffmpeg: str,
    frame_pattern,
    fps_str: str,
    out_w: int,
    out_h: int,
    dest,
    encoder: str,
    *,
    cq: int = NVENC_CQ,
    crf: int = X264_CRF,
) -> List[str]:
    vf = (
        f"scale={int(out_w)}:{int(out_h)}:flags=lanczos:"
        f"in_range=pc:out_range=tv,format=yuv420p"
    )
    cmd = [
        str(ffmpeg),
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-stats",
        "-framerate",
        fps_str,
        "-i",
        str(frame_pattern),
        "-vf",
        vf,
        "-r",
        fps_str,
        "-an",
        "-pix_fmt",
        "yuv420p",
        "-color_range",
        "tv",
    ]
    enc = (encoder or "").strip().lower()
    if enc == ENCODER_H264_NVENC:
        h264_cq = NVENC_CQ_H264 if cq == NVENC_CQ else cq
        cmd += [
            "-c:v",
            ENCODER_H264_NVENC,
            "-preset",
            "p5",
            "-profile:v",
            "high",
            "-level",
            "5.1",
            "-rc",
            "vbr",
            "-cq",
            str(int(h264_cq)),
            "-b:v",
            "0",
            "-tag:v",
            "avc1",
        ]
    elif enc == ENCODER_NVENC:
        cmd += [
            "-c:v",
            ENCODER_NVENC,
            "-preset",
            "p5",
            "-rc",
            "vbr",
            "-cq",
            str(int(cq)),
            "-b:v",
            "0",
            "-tag:v",
            "hvc1",
        ]
    elif enc == ENCODER_X265:
        cmd += [
            "-c:v",
            ENCODER_X265,
            "-preset",
            "medium",
            "-crf",
            str(int(crf)),
            "-tag:v",
            "hvc1",
        ]
    else:
        cmd += [
            "-c:v",
            ENCODER_X264,
            "-preset",
            "medium",
            "-profile:v",
            "high",
            "-level",
            "5.1",
            "-crf",
            str(int(crf)),
            "-tag:v",
            "avc1",
        ]
    cmd += ["-movflags", "+faststart"]
    cmd.append(str(dest))
    return cmd


def build_concat_list(paths: Sequence, list_file) -> Path:
    dest = Path(list_file)
    dest.parent.mkdir(parents=True, exist_ok=True)
    lines = []
    for p in paths:
        # concat demuxer: escape single quotes, use forward slashes
        s = Path(p).name.replace("'", "'\\''")
        lines.append(f"file '{s}'")
    dest.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return dest


def build_mux_command(
    ffmpeg: str,
    concat_list,
    src,
    dest,
    *,
    has_audio: bool,
    audio_codec: Optional[str] = None,
    duration: Optional[float] = None,
    encoder: Optional[str] = None,
) -> List[str]:
    cmd = [
        str(ffmpeg),
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-stats",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        str(concat_list),
    ]
    if has_audio:
        cmd += ["-i", str(src), "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy"]
        copyable = (audio_codec or "").lower() in AUDIO_COPY_CODECS
        if copyable:
            cmd += ["-c:a", "copy"]
        else:
            cmd += ["-c:a", "aac", "-b:a", "192k"]
    else:
        cmd += ["-map", "0:v:0", "-c:v", "copy"]
    if duration and duration > 0:
        cmd += ["-t", format_seconds(duration)]
    enc = (encoder or "").strip().lower()
    if is_hevc_encoder(enc):
        cmd += ["-tag:v", "hvc1"]
    else:
        cmd += ["-tag:v", "avc1"]
    cmd += ["-movflags", "+faststart"]
    cmd.append(str(dest))
    return cmd


def build_blend_command(ffmpeg: str, img_a, img_b, dest, alpha: float) -> List[str]:
    """``out = (1-a)*A + a*B`` (A=general, B=wdn)."""
    a = clamp_denoise(alpha)
    expr = f"blend=all_expr='A*({1.0 - a:.6f})+B*{a:.6f}'"
    return [
        str(ffmpeg),
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(img_a),
        "-i",
        str(img_b),
        "-filter_complex",
        expr,
        str(dest),
    ]


# ---------------------------------------------------------------- media probe


@dataclass
class VideoInfo:
    path: Path
    width: int
    height: int
    fps_str: str
    fps: float
    duration: float
    has_audio: bool
    audio_codec: Optional[str] = None
    nb_frames: Optional[int] = None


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
    return VideoInfo(
        path=Path(path),
        width=width,
        height=height,
        fps_str=fps_str,
        fps=fps,
        duration=duration,
        has_audio=a is not None,
        audio_codec=(a.get("codec_name") if a else None),
        nb_frames=nb_frames,
    )


def probe_video(ffprobe: str, path, run=run_capture) -> VideoInfo:
    cmd = [
        str(ffprobe),
        "-v",
        "error",
        "-show_entries",
        "stream=codec_type,codec_name,width,height,r_frame_rate,avg_frame_rate,duration,nb_frames",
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


# ---------------------------------------------------------------- install engine


def discover_windows_zip_url(releases: Sequence[dict]) -> Optional[str]:
    """Pick the newest xinntao/Real-ESRGAN asset named like *ncnn-vulkan*windows*.zip."""
    for rel in releases or []:
        for asset in rel.get("assets") or []:
            name = (asset.get("name") or "").lower()
            url = asset.get("browser_download_url") or ""
            if not url:
                continue
            if "ncnn" in name and "vulkan" in name and "windows" in name and name.endswith(".zip"):
                return url
    return None


def _http_open(url: str, timeout: float = 60):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    return urllib.request.urlopen(req, timeout=timeout)


def download_file(
    url: str,
    dest,
    *,
    on_progress: Optional[Callable[[int, Optional[int]], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    timeout: float = 60,
) -> Path:
    dest_p = Path(dest)
    dest_p.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest_p.with_suffix(dest_p.suffix + ".part")
    try:
        with _http_open(url, timeout=timeout) as resp:
            total = resp.headers.get("Content-Length")
            try:
                total_n: Optional[int] = int(total) if total else None
            except ValueError:
                total_n = None
            got = 0
            with open(tmp, "wb") as f:
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        raise RuntimeError("已取消")
                    chunk = resp.read(1024 * 256)
                    if not chunk:
                        break
                    f.write(chunk)
                    got += len(chunk)
                    if on_progress:
                        on_progress(got, total_n)
        os.replace(tmp, dest_p)
    except Exception:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
        raise
    return dest_p


def _unwrap_extracted(root: Path) -> Path:
    """If the zip contains a single top-level folder, return that; else *root*."""
    try:
        entries = [p for p in root.iterdir() if p.name not in {".", ".."}]
    except OSError:
        return root
    dirs = [p for p in entries if p.is_dir()]
    files = [p for p in entries if p.is_file()]
    if len(dirs) == 1 and not files:
        return dirs[0]
    return root


def extract_zip(zip_path, dest_dir) -> Path:
    dest = Path(dest_dir)
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path) as zf:
        zf.extractall(dest)
    return _unwrap_extracted(dest)


def install_engine(
    *,
    root=None,
    on_log: Optional[Callable[[str], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    zip_url: Optional[str] = None,
    releases: Optional[Sequence[dict]] = None,
    session_opener=None,
) -> Path:
    """Download official Windows ncnn-vulkan zip into ``tools/`` and add general-x4v3 models.

    *session_opener* / *releases* / *zip_url* are injectable for tests.
    Returns the path to the executable.
    """
    log = on_log or (lambda _s: None)
    root_p = project_dir(root)
    tdir = tools_dir(root_p)
    tdir.mkdir(parents=True, exist_ok=True)
    url = zip_url
    if not url and releases is not None:
        url = discover_windows_zip_url(releases)
    if not url:
        log("正在查询 GitHub 发行版…")
        try:
            with _http_open(GITHUB_RELEASES_API, timeout=30) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            url = discover_windows_zip_url(payload)
        except Exception as e:
            log(f"查询发行版失败（{e}），改用备用地址。")
            url = None
    url = url or OFFICIAL_ZIP_FALLBACK
    log(f"下载放大引擎：{url}")
    zip_dest = tdir / "realesrgan-ncnn-vulkan-windows.zip"

    def _prog(got: int, total: Optional[int]) -> None:
        if total:
            log(f"下载中 {got * 100 / total:.0f}%（{got // 1024} / {total // 1024} KB）")

    # throttle logs: download_file may call often; install uses on_progress every chunk
    last = [0.0]

    def prog(got: int, total: Optional[int]) -> None:
        now = time.time()
        if total and got < total and now - last[0] < 0.8:
            return
        last[0] = now
        _prog(got, total)

    download_file(url, zip_dest, on_progress=prog, cancel_event=cancel_event, timeout=120)
    log("正在解压…")
    extracted = extract_zip(zip_dest, tdir / "realesrgan-ncnn-vulkan")
    # If unwrap pointed inside dest, extracted is the folder containing the exe.
    # Normalize: keep tools/realesrgan-ncnn-vulkan/ as the home of the exe.
    home = tdir / "realesrgan-ncnn-vulkan"
    if extracted.resolve() != home.resolve():
        # move contents up if extract created a nested unique folder already at home
        if not any(home.iterdir()) if home.exists() else True:
            pass
        else:
            # extracted is a child of home — move its files to home if exe not at home
            exe_deep = None
            for n in (ENGINE_EXENAME, ENGINE_BIN_UNIX):
                hits = list(extracted.rglob(n)) if extracted.is_dir() else []
                if hits:
                    exe_deep = hits[0]
                    break
            if exe_deep and exe_deep.parent.resolve() != home.resolve():
                for item in extracted.iterdir():
                    target = home / item.name
                    if item.resolve() == target.resolve():
                        continue
                    if target.exists():
                        continue
                    shutil.move(str(item), str(target))
    try:
        zip_dest.unlink()
    except OSError:
        pass
    exe = find_realesrgan(which=lambda _n: None, root=root_p)
    if exe is None:
        raise FileNotFoundError("解压后未找到 realesrgan-ncnn-vulkan 可执行文件")
    models = Path(exe).resolve().parent / "models"
    models.mkdir(parents=True, exist_ok=True)
    for name in EXTRA_MODEL_FILES:
        dest = models / name
        if dest.is_file() and dest.stat().st_size > 0:
            continue
        log(f"下载模型 {name}…")
        download_file(
            EXTRA_MODEL_BASE + name,
            dest,
            cancel_event=cancel_event,
            timeout=120,
        )
    log(f"放大引擎已安装：{exe}")
    return exe


# ---------------------------------------------------------------- runner helpers


def _rmtree(path) -> None:
    p = Path(path)
    if p.is_dir():
        shutil.rmtree(p, ignore_errors=True)
    elif p.is_file():
        remove_file_quietly(p)


def _count_frames(folder, pattern_glob: str = "*.jpg") -> int:
    d = Path(folder)
    if not d.is_dir():
        return 0
    return sum(1 for _ in d.glob(pattern_glob))


def _frame_pattern(folder) -> str:
    return str(Path(folder) / "%08d.jpg")


class UpscaleRunner:
    """Sequential video-upscale queue for a worker thread.

    Events:

    - ``("log", text)``
    - ``("start", idx, n, path)``
    - ``("progress", idx, n, info_dict)``
    - ``("item_done", idx, n, path, returncode, out_path)``
    - ``("finished", ok, failed, cancelled)``
    """

    def __init__(
        self,
        paths: Sequence,
        *,
        exe,
        ffmpeg: str,
        ffprobe: str,
        out_dir=None,
        target: str = DEFAULT_TARGET,
        model: str = DEFAULT_MODEL,
        denoise: float = DEFAULT_DENOISE,
        encoder: str = DEFAULT_ENCODER,
        encoders: Optional[Sequence[str]] = None,
        supports_dn: bool = False,
        models_dir=None,
        segment_seconds: float = DEFAULT_SEGMENT_SECONDS,
        on_event: EventCallback,
    ) -> None:
        self.paths = [Path(p) for p in paths]
        self.exe = Path(exe) if exe else None
        self.ffmpeg = ffmpeg
        self.ffprobe = ffprobe
        self.out_dir = Path(out_dir) if out_dir else None
        self.target = normalize_target(target)
        self.model = model if model in MODEL_INFO else DEFAULT_MODEL
        self.denoise = clamp_denoise(denoise)
        self.encoders = list(encoders or [])
        self.encoder = select_encoder(encoder, self.encoders)
        self.supports_dn = bool(supports_dn)
        self.models_dir = Path(models_dir) if models_dir else models_dir_for(self.exe)
        self.segment_seconds = float(segment_seconds)
        self.on_event = on_event
        self._cancel = threading.Event()
        self._lock = threading.Lock()
        self._proc = None  # type: Optional[object]

    def cancel(self) -> None:
        self._cancel.set()
        with self._lock:
            proc = self._proc
        kill_process_tree(proc)  # type: ignore[arg-type]

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def run(self) -> Tuple[int, int, bool]:
        ok = failed = 0
        n = len(self.paths)
        if n == 0:
            self.on_event(("finished", 0, 0, False))
            return 0, 0, False
        for idx, src in enumerate(self.paths, start=1):
            if self.cancelled:
                break
            self.on_event(("start", idx, n, str(src)))
            out_path = output_path(src, self.target, self.out_dir)
            try:
                rc = self._run_one(src, out_path, idx, n)
            except Exception as e:
                self.on_event(("log", f"放大失败：{e}"))
                rc = -1
            self.on_event(("item_done", idx, n, str(src), rc, str(out_path) if rc == 0 else ""))
            if rc == 0 and not self.cancelled:
                ok += 1
            else:
                failed += 1
        cancelled = self.cancelled
        if cancelled:
            failed = n - ok
        self.on_event(("finished", ok, failed, cancelled))
        return ok, failed, cancelled

    def _log(self, msg: str) -> None:
        self.on_event(("log", msg))

    def _progress(self, idx: int, n: int, info: Dict[str, object]) -> None:
        self.on_event(("progress", idx, n, info))

    def _run_cmd(self, cmd: List[str], on_line: Optional[Callable[[str], None]] = None) -> int:
        import subprocess

        if self.cancelled:
            return -1
        try:
            proc = subprocess.Popen(cmd, **popen_kwargs())
        except (OSError, ValueError) as e:
            self._log(f"启动失败：{e}")
            return -1
        with self._lock:
            self._proc = proc
        if self.cancelled:
            kill_process_tree(proc)
        try:
            assert proc.stdout is not None
            for raw in proc.stdout:
                if self.cancelled:
                    kill_process_tree(proc)
                    break
                line = raw.rstrip("\r\n")
                if line and on_line:
                    on_line(line)
        finally:
            try:
                rc = proc.wait()
            except Exception:
                rc = -1
            with self._lock:
                self._proc = None
        if self.cancelled:
            return -1
        return rc

    def _run_one(self, src: Path, dest: Path, idx: int, n: int) -> int:
        if not src.is_file():
            self._log(f"找不到文件：{src}")
            return -1
        dest.parent.mkdir(parents=True, exist_ok=True)
        info = probe_video(self.ffprobe, src)
        if info.width <= 0 or info.height <= 0 or info.duration <= 0:
            self._log(f"无法读取视频信息：{src.name}（{info.width}x{info.height}, {info.duration}s）")
            return -1
        out_w, out_h, needed = compute_output_size(info.width, info.height, self.target)
        inf_scale = choose_inference_scale(self.model, needed)
        model, blend_model, blend_alpha, dn_flag = resolve_denoise(
            self.model, self.denoise, supports_dn=self.supports_dn
        )
        segments = plan_segments(info.duration, self.segment_seconds)
        work = work_dir_for(src, dest.parent)
        work.mkdir(parents=True, exist_ok=True)
        self._log(
            f"{src.name}：{info.width}x{info.height} @ {info.fps_str} fps，"
            f"{info.duration:.2f}s → {out_w}x{out_h}（{self.target}），"
            f"模型 {model} -s {inf_scale}，编码器 {self.encoder}，分段 {len(segments)}"
        )
        if dn_flag is not None:
            self._log(f"降噪强度 -dn {dn_flag:.2f}")
        elif blend_model is not None and blend_alpha is not None:
            self._log(
                f"本引擎不支持 -dn，将按强度 {blend_alpha:.2f} 混合 {model} 与 {blend_model}（较慢）"
            )
        t0 = time.time()
        done_segs = 0
        total_frames_hint = int(round(info.fps * info.duration)) or 1

        def overall_pct(seg_i: int, inner: float) -> float:
            if not segments:
                return 0.0
            return 100.0 * (seg_i + max(0.0, min(1.0, inner))) / len(segments)

        for seg in segments:
            if self.cancelled:
                return -1
            seg_path = work / seg.filename()
            actual = probe_duration(self.ffprobe, seg_path) if seg_path.is_file() else None
            if segment_duration_ok(actual, seg.duration):
                done_segs += 1
                self._log(f"跳过已完成分段 [{seg.index + 1}/{len(segments)}] {seg.filename()}")
                self._progress(
                    idx,
                    n,
                    {
                        "percent": overall_pct(seg.index + 1, 0.0),
                        "segment": f"分段 {seg.index + 1}/{len(segments)}（续跑跳过）",
                        "eta": format_eta((time.time() - t0) / max(done_segs, 1) * (len(segments) - done_segs)),
                    },
                )
                continue
            if seg_path.exists():
                remove_file_quietly(seg_path)
            rc = self._process_segment(
                src,
                info,
                seg,
                seg_path,
                work,
                out_w,
                out_h,
                inf_scale,
                model,
                blend_model,
                blend_alpha,
                dn_flag,
                idx,
                n,
                overall_pct,
                t0,
                done_segs,
                len(segments),
                total_frames_hint,
            )
            if rc != 0:
                return rc
            done_segs += 1

        if self.cancelled:
            return -1
        list_file = work / "concat.txt"
        build_concat_list([work / s.filename() for s in segments], list_file)
        tmp_out = work / "muxed.mp4"
        mux = build_mux_command(
            self.ffmpeg,
            list_file,
            src,
            tmp_out,
            has_audio=info.has_audio,
            audio_codec=info.audio_codec,
            duration=info.duration,
            encoder=self.encoder,
        )
        import subprocess

        self._log("> " + subprocess.list2cmdline(mux))
        rc = self._run_cmd(mux)
        if rc != 0 or not tmp_out.is_file():
            self._log(f"拼接失败（退出码 {rc}）")
            return rc if rc != 0 else -1
        try:
            os.replace(tmp_out, dest)
        except OSError:
            shutil.copy2(tmp_out, dest)
        _rmtree(work)
        elapsed = time.time() - t0
        fps_eff = (total_frames_hint / elapsed) if elapsed > 0 else 0.0
        self._log(
            f"完成：{dest}（{out_w}x{out_h}，用时 {elapsed:.1f}s，约 {fps_eff:.2f} fps）"
        )
        return 0

    def _process_segment(
        self,
        src: Path,
        info: VideoInfo,
        seg: Segment,
        seg_path: Path,
        work: Path,
        out_w: int,
        out_h: int,
        inf_scale: int,
        model: str,
        blend_model: Optional[str],
        blend_alpha: Optional[float],
        dn_flag: Optional[float],
        idx: int,
        n: int,
        overall_pct,
        t0: float,
        done_segs: int,
        nseg: int,
        total_frames_hint: int,
    ) -> int:
        frames_in = work / f"in_{seg.index:04d}"
        frames_a = work / f"out_a_{seg.index:04d}"
        frames_b = work / f"out_b_{seg.index:04d}"
        frames_out = work / f"out_{seg.index:04d}"
        for d in (frames_in, frames_a, frames_b, frames_out):
            _rmtree(d)
            d.mkdir(parents=True, exist_ok=True)

        def emit(inner: float, label: str, extra: Optional[Dict[str, object]] = None) -> None:
            elapsed = time.time() - t0
            done_frac = (done_segs + max(0.0, min(1.0, inner))) / max(nseg, 1)
            remain = (elapsed / done_frac - elapsed) if done_frac > 1e-6 else None
            payload = {
                "percent": overall_pct(seg.index, inner),
                "segment": f"分段 {seg.index + 1}/{nseg} {label}",
                "eta": format_eta(remain),
            }
            if extra:
                payload.update(extra)
            self._progress(idx, n, payload)

        # --- extract ---
        pattern_in = _frame_pattern(frames_in)
        ext = build_extract_command(self.ffmpeg, src, seg.start, seg.duration, pattern_in)
        import subprocess

        self._log("> " + subprocess.list2cmdline(ext))
        emit(0.02, "抽帧")

        def on_ext(line: str) -> None:
            st = parse_ffmpeg_stats(line)
            if st and st.get("frame"):
                emit(0.05, "抽帧", {"frames": str(st["frame"])})
            elif line:
                self._log(line)

        rc = self._run_cmd(ext, on_ext)
        nframes = _count_frames(frames_in)
        if rc != 0 or nframes == 0:
            self._log(f"抽帧失败（退出码 {rc}，帧数 {nframes}）")
            return rc if rc != 0 else -1

        def run_upscale(dest_dir: Path, model_name: str, phase_from: float, phase_to: float, tag: str) -> int:
            dest_dir.mkdir(parents=True, exist_ok=True)
            cmd = build_upscale_command(
                self.exe,
                frames_in,
                dest_dir,
                model=model_name,
                scale=inf_scale,
                models_dir=self.models_dir,
                fmt="jpg",
                denoise=dn_flag,
                supports_dn=self.supports_dn and dn_flag is not None and model_name != WDN_MODEL,
            )
            self._log("> " + subprocess.list2cmdline(cmd))

            def on_up(line: str) -> None:
                pct = parse_realesrgan_progress(line)
                if pct is not None:
                    inner = phase_from + (phase_to - phase_from) * (pct / 100.0)
                    done = _count_frames(dest_dir)
                    emit(inner, tag, {"frames": f"{done}/{nframes}", "speed": f"{pct:.0f}%"})
                elif line and not line.strip().endswith("%"):
                    # keep logs modest
                    if "error" in line.lower() or "failed" in line.lower():
                        self._log(line)

            rc_u = self._run_cmd(cmd, on_up)
            got = _count_frames(dest_dir)
            if rc_u != 0 or got == 0:
                self._log(f"{tag}失败（退出码 {rc_u}，输出 {got} 帧）")
                return rc_u if rc_u != 0 else -1
            return 0

        if blend_model and blend_alpha is not None:
            rc = run_upscale(frames_a, model, 0.08, 0.44, f"放大 {model}")
            if rc != 0:
                return rc
            if self.cancelled:
                return -1
            rc = run_upscale(frames_b, blend_model, 0.44, 0.80, f"放大 {blend_model}")
            if rc != 0:
                return rc
            frames_out.mkdir(parents=True, exist_ok=True)
            names = sorted(p.name for p in frames_a.glob("*.jpg"))
            for i, name in enumerate(names, start=1):
                if self.cancelled:
                    return -1
                a = frames_a / name
                b = frames_b / name
                if not b.is_file():
                    # fallback to A if a frame is missing in B
                    shutil.copy2(a, frames_out / name)
                    continue
                blend = build_blend_command(self.ffmpeg, a, b, frames_out / name, blend_alpha)
                rc = self._run_cmd(blend)
                if rc != 0:
                    self._log(f"混合帧失败：{name}")
                    return rc
                if i == 1 or i % 30 == 0:
                    emit(0.80 + 0.08 * (i / max(len(names), 1)), "混合降噪", {"frames": f"{i}/{len(names)}"})
            _rmtree(frames_a)
            _rmtree(frames_b)
        else:
            rc = run_upscale(frames_out, model, 0.08, 0.88, "放大")
            if rc != 0:
                return rc

        if self.cancelled:
            return -1
        # --- encode ---
        # realesrgan keeps filenames; use generic %08d if numbered, else glob via concat
        pattern_out = _frame_pattern(frames_out)
        # if files are not 00000001.jpg style, still try — engine usually preserves %08d
        if not list(frames_out.glob("*.jpg")):
            self._log("放大后没有输出帧")
            return -1
        # If names aren't zero-padded sequential starting at 1, rename for ffmpeg
        _ensure_numbered_frames(frames_out)
        enc = build_encode_command(
            self.ffmpeg, pattern_out, info.fps_str, out_w, out_h, seg_path, self.encoder
        )
        self._log("> " + subprocess.list2cmdline(enc))

        def on_enc(line: str) -> None:
            st = parse_ffmpeg_stats(line)
            if st and st.get("frame"):
                emit(0.92, "编码", {"frames": str(st["frame"]), "speed": str(st.get("fps") or st.get("speed") or "")})

        rc = self._run_cmd(enc, on_enc)
        _rmtree(frames_in)
        _rmtree(frames_out)
        _rmtree(frames_a)
        _rmtree(frames_b)
        if rc != 0 or not seg_path.is_file():
            self._log(f"分段编码失败（退出码 {rc}）")
            return rc if rc != 0 else -1
        actual = probe_duration(self.ffprobe, seg_path)
        if not segment_duration_ok(actual, seg.duration, abs_tol=0.4, rel_tol=0.15):
            self._log(
                f"警告：分段 {seg.filename()} 时长 {actual}s，预期 {seg.duration:.3f}s（仍继续）"
            )
        emit(1.0, "完成")
        return 0


def _ensure_numbered_frames(folder: Path) -> None:
    """Rename jpg frames to ``00000001.jpg``… so ffmpeg ``%08d.jpg`` works."""
    files = sorted(p for p in folder.glob("*.jpg") if p.is_file())
    if not files:
        return
    expected = folder / f"{1:08d}.jpg"
    if expected.is_file() and len(files) >= 1:
        # already looks numbered from 1
        return
    tmp_map = []
    for i, p in enumerate(files, start=1):
        tmp = folder / f".tmp_{i:08d}.jpg"
        p.rename(tmp)
        tmp_map.append((tmp, folder / f"{i:08d}.jpg"))
    for tmp, dest in tmp_map:
        if dest.exists() and dest != tmp:
            dest.unlink()
        tmp.rename(dest)


# ---------------------------------------------------------------- CLI (smoke / manual)


def _cli(argv: Optional[Sequence[str]] = None) -> int:
    import argparse

    _vd.configure_stdio()

    p = argparse.ArgumentParser(description="用 Real-ESRGAN ncnn-vulkan 放大视频")
    p.add_argument("-i", "--input", required=True, help="输入视频")
    p.add_argument("-o", "--out-dir", default=None, help="输出目录（默认与源文件同目录）")
    p.add_argument("--target", default=DEFAULT_TARGET, choices=list(TARGET_PRESETS))
    p.add_argument("--model", default=DEFAULT_MODEL, choices=list(MODEL_CHOICES))
    p.add_argument("--denoise", type=float, default=DEFAULT_DENOISE)
    p.add_argument(
        "--encoder",
        default=DEFAULT_ENCODER,
        type=normalize_encoder_choice,
        help="h264（默认，兼容最好）或 hevc（体积更小）",
    )
    p.add_argument("--segment-seconds", type=float, default=DEFAULT_SEGMENT_SECONDS)
    p.add_argument("--install", action="store_true", help="仅安装放大引擎")
    args = p.parse_args(list(argv) if argv is not None else None)

    def log(msg: str) -> None:
        try:
            print(msg, flush=True)
        except UnicodeEncodeError:
            enc = getattr(sys.stdout, "encoding", None) or "utf-8"
            buf = getattr(sys.stdout, "buffer", None)
            if buf is not None:
                buf.write((msg + "\n").encode(enc, errors="replace"))
                buf.flush()

    if args.install:
        try:
            install_engine(on_log=log)
        except Exception as e:
            log(f"安装失败：{e}")
            return 1
        return 0

    tools = probe_tools()
    if not tools.get("realesrgan"):
        log("未找到放大引擎，正在安装…")
        try:
            install_engine(on_log=log)
        except Exception as e:
            log(f"安装失败：{e}")
            return 1
        tools = probe_tools()
    if not tools.get("ffmpeg") or not tools.get("ffprobe"):
        log("未找到 ffmpeg / ffprobe")
        return 1
    events = []

    def on_event(ev):
        events.append(ev)
        if ev[0] == "log":
            log(ev[1])
        elif ev[0] == "progress":
            log(format_progress(ev[3]))
        elif ev[0] == "item_done":
            log(f"item_done rc={ev[4]} out={ev[5]}")

    runner = UpscaleRunner(
        [args.input],
        exe=tools["realesrgan"],
        ffmpeg=tools["ffmpeg"],
        ffprobe=tools["ffprobe"],
        out_dir=args.out_dir,
        target=args.target,
        model=args.model,
        denoise=args.denoise,
        encoder=args.encoder,
        encoders=tools.get("encoders") or [],
        supports_dn=bool(tools.get("supports_dn")),
        models_dir=tools.get("models_dir"),
        segment_seconds=args.segment_seconds,
        on_event=on_event,
    )
    ok, failed, cancelled = runner.run()
    return 0 if ok and not failed and not cancelled else 1


if __name__ == "__main__":
    raise SystemExit(_cli())
