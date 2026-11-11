# -*- coding: utf-8 -*-
"""CosyVoice2 instruct2 worker. Run with the TTS venv, not the app's Python.

    {tts_root}/venv/Scripts/python.exe novel_tts_worker.py --job job.json
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import traceback
from pathlib import Path

# Allow "import novel_tts" when launched from any cwd.
_APP_ROOT = Path(__file__).resolve().parent
if str(_APP_ROOT) not in sys.path:
    sys.path.insert(0, str(_APP_ROOT))

import novel_tts  # noqa: E402


def _log(progress_file: Path, log_path: Path, msg: str, **extra) -> None:
    line = msg
    print(line, flush=True)
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass
    payload = {"message": msg, "ts": time.time()}
    payload.update(extra)
    try:
        # Merge with existing progress so the UI can keep counters.
        data = {}
        if progress_file.is_file():
            try:
                data = json.loads(progress_file.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                data = {}
        data.update(payload)
        novel_tts.write_json(progress_file, data)
    except OSError:
        pass


def _cancelled(cancel_file: Path) -> bool:
    return Path(cancel_file).is_file()


def _silence(seconds: float, sr: int, torch):
    n = max(1, int(sr * seconds))
    return torch.zeros(1, n)


def _pause_after(seg: dict) -> float:
    text = seg.get("text") or ""
    typ = seg.get("type")
    if novel_tts.is_scene_break(text):
        return 1.15
    if typ == "narration" and seg.get("emotion") == "引题":
        return 0.75
    if typ == "narration" and (seg.get("tts_text") or "").strip() in {"完", "全文完", "终"}:
        return 0.4
    if typ == "dialogue":
        tts = seg.get("tts_text") or ""
        return 0.18 if len(tts) <= 6 else 0.28
    return 0.38


def _find_ffmpeg(tts_root: Path) -> Path:
    candidates = [
        Path(r"D:\ffmpeg\bin\ffmpeg.exe"),
        Path(r"C:\ffmpeg\bin\ffmpeg.exe"),
        tts_root / "tools" / "ffmpeg" / "ffmpeg.exe",
        tts_root / "ffmpeg" / "bin" / "ffmpeg.exe",
    ]
    for c in candidates:
        if c.is_file():
            return c
    from shutil import which
    w = which("ffmpeg")
    if w:
        return Path(w)
    raise FileNotFoundError("未找到 ffmpeg，无法导出 mp3。")


def _load_cosy(tts_root: Path, model_dir: Path):
    cosy_root = tts_root / "CosyVoice"
    sys.path.insert(0, str(cosy_root))
    sys.path.insert(0, str(cosy_root / "third_party" / "Matcha-TTS"))
    os.chdir(str(cosy_root))
    from cosyvoice.cli.cosyvoice import AutoModel  # type: ignore
    return AutoModel(model_dir=str(model_dir))


def run_job(job: dict) -> int:
    tts_root = Path(job["tts_root"])
    script = job["script"] if isinstance(job.get("script"), dict) else novel_tts.read_json(Path(job["script"]))
    paths = novel_tts.output_paths(Path(job["output_dir"]), script.get("title") or "未命名")
    # Allow the job to override the resolved folder (UI may already have created it).
    if job.get("folder"):
        folder = Path(job["folder"])
        paths["folder"] = folder
        paths["mp3"] = folder / paths["mp3"].name
        paths["wav"] = folder / paths["wav"].name
        paths["script"] = folder / "script.json"
        paths["progress"] = folder / "progress.json"
        paths["cancel"] = folder / "cancel.flag"
        paths["segments"] = folder / "segments"
        paths["log"] = folder / "synth.log"
    folder = paths["folder"]
    folder.mkdir(parents=True, exist_ok=True)
    paths["segments"].mkdir(parents=True, exist_ok=True)
    progress_file = paths["progress"]
    cancel_file = Path(job.get("cancel_file") or paths["cancel"])
    log_path = paths["log"]
    export_mp3 = bool(job.get("export_mp3", True))
    export_wav = bool(job.get("export_wav", False))

    novel_tts.write_json(paths["script"], script)
    segs = list(script.get("segments") or [])
    pending = novel_tts.pending_segments(segs, paths["segments"])
    total = sum(
        1
        for s in segs
        if not novel_tts.is_scene_break(str(s.get("text") or ""))
        and (s.get("tts_text") or "").strip()
    )
    done = total - len(pending)
    _log(
        progress_file, log_path,
        f"准备合成：共 {total} 段，已完成 {done}，待合成 {len(pending)}",
        status="starting", total=total, done=done, pending=len(pending),
        percent=round(100.0 * done / total, 2) if total else 100.0,
    )
    if _cancelled(cancel_file):
        _log(progress_file, log_path, "已取消。", status="cancelled", total=total, done=done, percent=round(100.0 * done / max(total, 1), 2))
        return 2

    import torch
    import torchaudio

    model_dir = Path(job.get("model_dir") or novel_tts.default_model_dir(tts_root))
    t0 = time.perf_counter()
    _log(progress_file, log_path, f"加载 CosyVoice2（{model_dir}）…", status="loading", total=total, done=done)
    cosy = _load_cosy(tts_root, model_dir)
    sr = int(getattr(cosy, "sample_rate", 24000) or 24000)
    _log(progress_file, log_path, f"模型加载完成 {time.perf_counter()-t0:.1f}s  sr={sr}", status="running", total=total, done=done)

    default_prompt = novel_tts.default_prompt_wav(tts_root)
    if not default_prompt.is_file():
        raise FileNotFoundError(f"未找到参考音频：{default_prompt}")

    for seg in pending:
        if _cancelled(cancel_file):
            _log(progress_file, log_path, "已取消。", status="cancelled", total=total, done=done,
                 percent=round(100.0 * done / max(total, 1), 2))
            return 2
        tts = (seg.get("tts_text") or "").strip()
        preset = novel_tts.normalize_preset_id(seg.get("preset") or novel_tts.DEFAULT_NARRATOR_PRESET)
        inst = novel_tts.build_instruct(preset, seg.get("emotion") or "")
        prompt = novel_tts.preset_ref_wav(preset, script, tts_root)
        if not Path(prompt).is_file():
            prompt = default_prompt
        out_wav = novel_tts.segment_wav_path(paths["segments"], seg)
        t1 = time.perf_counter()
        chunks = list(cosy.inference_instruct2(tts, inst, str(prompt), stream=False))
        wav = None
        if chunks:
            wav = torch.cat([c["tts_speech"] for c in chunks], dim=1)
            if wav.numel() == 0 or float(wav.abs().sum().item()) == 0:
                wav = None
        if wav is None:
            sil = float(seg.get("silence_s") or novel_tts.DEFAULT_ELLIPSIS_SILENCE_S)
            _log(
                progress_file, log_path,
                f"警告：片段 {seg.get('id')} 没有生成音频（{tts!r}），改插入 {sil:.1f}s 静音",
                status="running", total=total, done=done,
            )
            wav = _silence(sil, sr, torch)
        if wav.dim() == 1:
            wav = wav.unsqueeze(0)
        torchaudio.save(str(out_wav), wav.cpu(), sr)
        dt = time.perf_counter() - t1
        dur = wav.shape[-1] / float(sr)
        done += 1
        _log(
            progress_file, log_path,
            f"[{seg['id']:04d}/{len(segs)}] {preset}  {dt:.2f}s / {dur:.2f}s  {tts[:40]}",
            status="running", total=total, done=done,
            percent=round(100.0 * done / max(total, 1), 2),
            current_id=seg["id"],
        )

    if _cancelled(cancel_file):
        _log(progress_file, log_path, "已取消（未拼接）。", status="cancelled", total=total, done=done,
             percent=round(100.0 * done / max(total, 1), 2))
        return 2

    _log(progress_file, log_path, "正在拼接…", status="concat", total=total, done=done, percent=100.0)
    pieces = []
    for seg in segs:
        if novel_tts.is_scene_break(str(seg.get("text") or "")):
            pieces.append(_silence(_pause_after(seg), sr, torch))
            continue
        tts = (seg.get("tts_text") or "").strip()
        if not tts:
            sil = float(seg.get("silence_s") or novel_tts.DEFAULT_ELLIPSIS_SILENCE_S)
            pieces.append(_silence(sil, sr, torch))
            continue
        wav_path = novel_tts.segment_wav_path(paths["segments"], seg)
        if not wav_path.is_file():
            raise FileNotFoundError(f"缺少片段音频：{wav_path}")
        wav, file_sr = torchaudio.load(str(wav_path))
        if file_sr != sr:
            wav = torchaudio.functional.resample(wav, file_sr, sr)
        if wav.dim() == 1:
            wav = wav.unsqueeze(0)
        if wav.shape[0] > 1:
            wav = wav.mean(dim=0, keepdim=True)
        pieces.append(wav)
        pieces.append(_silence(_pause_after(seg), sr, torch))
    if not pieces:
        raise RuntimeError("没有可拼接的音频片段。")
    full = torch.cat(pieces, dim=1)
    peak = float(full.abs().max().item())
    if peak > 1.0:
        full = full / peak * 0.99
    duration = full.shape[-1] / float(sr)
    torchaudio.save(str(paths["wav"]), full, sr)
    if export_mp3:
        ffmpeg = _find_ffmpeg(tts_root)
        cmd = [str(ffmpeg), "-y", "-i", str(paths["wav"]), "-codec:a", "libmp3lame", "-q:a", "2", str(paths["mp3"])]
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError(f"ffmpeg 转 mp3 失败：{r.stderr[-800:]}")
    if not export_wav:
        try:
            paths["wav"].unlink()
        except OSError:
            pass

    _log(
        progress_file, log_path,
        f"完成：{duration:.1f} 秒  → {paths['mp3'] if export_mp3 else paths['wav']}",
        status="done", total=total, done=done, percent=100.0,
        duration_s=round(duration, 3),
        mp3=str(paths["mp3"]) if export_mp3 and paths["mp3"].is_file() else "",
        wav=str(paths["wav"]) if paths["wav"].is_file() else "",
    )
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="CosyVoice2 novel TTS worker")
    parser.add_argument("--job", required=True, help="Path to job.json")
    args = parser.parse_args(argv)
    job_path = Path(args.job)
    job = json.loads(job_path.read_text(encoding="utf-8"))
    try:
        return run_job(job)
    except Exception as e:
        # Best-effort progress update
        try:
            folder = Path(job.get("folder") or ".")
            progress = Path(job.get("progress_file") or folder / "progress.json")
            log_path = folder / "synth.log"
            _log(progress, log_path, f"失败：{type(e).__name__}: {e}", status="error")
        except Exception:
            pass
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    sys.exit(main())
