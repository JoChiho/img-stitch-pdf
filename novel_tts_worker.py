# -*- coding: utf-8 -*-
"""Novel TTS worker. Run with the engine's venv, not the app's Python.

    IndexTTS2 (default):  {indextts_root}/.venv/Scripts/python.exe novel_tts_worker.py --job job.json
    CosyVoice2:           {tts_root}/venv/Scripts/python.exe novel_tts_worker.py --job job.json

The model is loaded once per job and every pending segment is synthesized in
this one process.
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


def _hidden_kw() -> dict:
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NO_WINDOW}  # type: ignore[attr-defined]
    return {}


def _vram_used_mib() -> int:
    """Used MiB on GPU 0 via nvidia-smi; -1 if unavailable."""
    try:
        out = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
            text=True, timeout=15, **_hidden_kw(),
        )
        return int(out.strip().splitlines()[0].strip())
    except Exception:
        return -1


def _total_for(segs) -> int:
    return sum(
        1 for s in segs
        if not novel_tts.is_scene_break(str(s.get("text") or "")) and (s.get("tts_text") or "").strip()
    )


def _run_indextts(job: dict, script: dict, segs: list, paths: dict) -> int:
    """IndexTTS2: clone each role's reference clip. numpy/soundfile only for I/O."""
    import numpy as np
    import soundfile as sf

    root = Path(job.get("indextts_root") or novel_tts.DEFAULT_INDEXTTS_ROOT)
    progress_file = paths["progress"]
    cancel_file = Path(job.get("cancel_file") or paths["cancel"])
    log_path = paths["log"]
    export_mp3 = bool(job.get("export_mp3", True))
    export_wav = bool(job.get("export_wav", False))
    guard = int(job.get("vram_guard_mib") or novel_tts.VRAM_GUARD_MIB)
    voice_paths = {str(k): str(v) for k, v in (job.get("voice_paths") or {}).items() if v and Path(str(v)).is_file()}
    if not voice_paths:
        for v in novel_tts.discover_voices(novel_tts.indextts_voices_dir(root)):
            voice_paths[v["name"]] = v["path"]
    if not voice_paths:
        raise FileNotFoundError(f"声线库是空的：{novel_tts.indextts_voices_dir(root)} 里没有 *_prompt.wav")
    role_voices = dict(script.get("role_voices") or {})
    narrator_voice = role_voices.get("旁白") or novel_tts.DEFAULT_NARRATOR_VOICE

    def ref_for(seg: dict) -> str:
        return novel_tts.resolve_voice_path(str(seg.get("voice") or ""), voice_paths, narrator_voice)

    expected = {
        str(s["id"]): novel_tts.segment_signature(novel_tts.ENGINE_INDEXTTS2, s, Path(ref_for(s)).name)
        for s in segs if (s.get("tts_text") or "").strip()
    }
    redo = novel_tts.invalidate_changed_segments(segs, paths["segments"], expected)
    pending = novel_tts.pending_segments(segs, paths["segments"])
    total = _total_for(segs)
    done = total - len(pending)

    def pct() -> float:
        return round(100.0 * done / max(total, 1), 2)

    _log(progress_file, log_path,
         f"准备合成（IndexTTS2）：共 {total} 段，已完成 {done}，待合成 {len(pending)}"
         + (f"（声线变了，重做 {redo} 段）" if redo else ""),
         status="starting", total=total, done=done, pending=len(pending), percent=pct())
    if _cancelled(cancel_file):
        _log(progress_file, log_path, "已取消。", status="cancelled", total=total, done=done, percent=pct())
        return 2

    sr = 22050
    peak = {"mib": _vram_used_mib()}

    def check_vram(tag: str) -> None:
        used = _vram_used_mib()
        if used > peak["mib"]:
            peak["mib"] = used
        if used > guard:
            raise RuntimeError(
                f"显存占用 {used} MiB 超过安全上限 {guard} MiB（{tag}），已停止以免卡死；"
                "已合成的片段会保留。请关掉占显存的程序后再点「生成语音」续跑。"
            )

    if pending:
        # Ollama (qwen) must not share VRAM with IndexTTS2.
        try:
            dropped = novel_tts.ollama_unload_all(str(job.get("ollama_host") or novel_tts.DEFAULT_OLLAMA_HOST))
            if dropped:
                _log(progress_file, log_path, f"已从显存卸载 Ollama 模型：{', '.join(dropped)}",
                     status="loading", total=total, done=done)
        except Exception:
            pass
        baseline_limit = guard - 9728  # leave room for the ~9.5 GB model
        for _ in range(20):
            used = _vram_used_mib()
            if used < 0 or used <= baseline_limit:
                break
            time.sleep(1.0)
        used = _vram_used_mib()
        if used > baseline_limit:
            raise RuntimeError(
                f"加载前显存已占用 {used} MiB，IndexTTS2 还需要约 9.5 GB，会超过 {guard} MiB 安全上限。"
                "请先关掉其他占显存的程序（或等 Ollama 释放）再试。"
            )

        os.environ.setdefault("HF_HOME", str(job.get("hf_home") or r"D:\workspace\king\hf-cache"))
        os.environ.setdefault("HF_HUB_CACHE", str(Path(os.environ["HF_HOME"]) / "hub"))
        os.environ.setdefault("MODELSCOPE_CACHE", str(job.get("modelscope_cache") or r"D:\workspace\king\tts\modelscope-cache"))
        if str(root) not in sys.path:
            sys.path.insert(0, str(root))
        os.chdir(str(root))
        t0 = time.perf_counter()
        _log(progress_file, log_path, "加载 IndexTTS2（fp16）…", status="loading", total=total, done=done)
        from indextts.infer_v2 import IndexTTS2  # type: ignore

        tts = IndexTTS2(
            cfg_path=str(root / "checkpoints_2" / "config.yaml"),
            model_dir=str(root / "checkpoints_2"),
            use_fp16=True,
            use_cuda_kernel=False,
            use_deepspeed=False,
            use_qwen_emo=False,
        )
        check_vram("加载后")
        _log(progress_file, log_path, f"模型加载完成 {time.perf_counter()-t0:.1f}s", status="running",
             total=total, done=done, percent=pct())

        for seg in pending:
            if _cancelled(cancel_file):
                _log(progress_file, log_path, "已取消。", status="cancelled", total=total, done=done, percent=pct())
                return 2
            text = (seg.get("tts_text") or "").strip()
            ref = ref_for(seg)
            out_wav = novel_tts.segment_wav_path(paths["segments"], seg)
            t1 = time.perf_counter()
            ok = False
            if novel_tts.has_speakable_text(text):
                try:
                    tts.infer(spk_audio_prompt=ref, text=text, output_path=str(out_wav), verbose=False)
                    ok = out_wav.is_file() and out_wav.stat().st_size > 44
                except Exception as e:  # one bad line shouldn't kill a book
                    _log(progress_file, log_path, f"警告：片段 {seg.get('id')} 合成出错（{type(e).__name__}: {e}），改插入静音",
                         status="running", total=total, done=done)
            if ok:
                data, file_sr = sf.read(str(out_wav), dtype="float32", always_2d=False)
                sr = int(file_sr)
                if data.size == 0 or float(np.abs(data).sum()) == 0.0:
                    ok = False
            if not ok:
                sil = float(seg.get("silence_s") or novel_tts.DEFAULT_ELLIPSIS_SILENCE_S)
                _log(progress_file, log_path,
                     f"警告：片段 {seg.get('id')} 没有生成音频（{text!r}），改插入 {sil:.1f}s 静音",
                     status="running", total=total, done=done)
                sf.write(str(out_wav), np.zeros(max(1, int(sr * sil)), dtype="float32"), sr, subtype="PCM_16")
            novel_tts.save_segment_signature(paths["segments"], seg["id"], expected.get(str(seg["id"]), ""))
            check_vram(f"片段 {seg.get('id')}")
            dt = time.perf_counter() - t1
            dur = sf.info(str(out_wav)).duration
            done += 1
            _log(progress_file, log_path,
                 f"[{seg['id']:04d}/{len(segs)}] {seg.get('voice') or narrator_voice}  {dt:.2f}s / {dur:.2f}s  {text[:40]}",
                 status="running", total=total, done=done, percent=pct(), current_id=seg["id"],
                 vram_peak_mib=peak["mib"])
        try:
            import torch
            del tts
            torch.cuda.empty_cache()
        except Exception:
            pass

    if _cancelled(cancel_file):
        _log(progress_file, log_path, "已取消（未拼接）。", status="cancelled", total=total, done=done, percent=pct())
        return 2

    _log(progress_file, log_path, "正在拼接…", status="concat", total=total, done=done, percent=100.0)
    # Use the sample rate of the first real segment (IndexTTS2 writes 22.05 kHz).
    for seg in segs:
        w = novel_tts.segment_wav_path(paths["segments"], seg)
        if (seg.get("tts_text") or "").strip() and w.is_file():
            sr = int(sf.info(str(w)).samplerate)
            break

    def silence(sec: float):
        return np.zeros(max(1, int(sr * sec)), dtype="float32")

    pieces = []
    for seg in segs:
        if novel_tts.is_scene_break(str(seg.get("text") or "")):
            pieces.append(silence(_pause_after(seg)))
            continue
        if not (seg.get("tts_text") or "").strip():
            pieces.append(silence(float(seg.get("silence_s") or novel_tts.DEFAULT_ELLIPSIS_SILENCE_S)))
            continue
        w = novel_tts.segment_wav_path(paths["segments"], seg)
        if not w.is_file():
            raise FileNotFoundError(f"缺少片段音频：{w}")
        data, file_sr = sf.read(str(w), dtype="float32", always_2d=True)
        data = data.mean(axis=1)
        if int(file_sr) != sr and data.size:
            n = int(round(data.size * sr / float(file_sr)))
            data = np.interp(np.linspace(0, data.size - 1, n), np.arange(data.size), data).astype("float32")
        pieces.append(data)
        pieces.append(silence(_pause_after(seg)))
    if not pieces:
        raise RuntimeError("没有可拼接的音频片段。")
    full = np.concatenate(pieces)
    top = float(np.abs(full).max()) if full.size else 0.0
    if top > 1.0:
        full = full / top * 0.99
    duration = full.size / float(sr)
    sf.write(str(paths["wav"]), full, sr, subtype="PCM_16")
    if export_mp3:
        ffmpeg = _find_ffmpeg(Path(job.get("tts_root") or novel_tts.DEFAULT_TTS_ROOT))
        cmd = [str(ffmpeg), "-y", "-i", str(paths["wav"]), "-codec:a", "libmp3lame", "-q:a", "2", str(paths["mp3"])]
        r = subprocess.run(cmd, capture_output=True, text=True, **_hidden_kw())
        if r.returncode != 0:
            raise RuntimeError(f"ffmpeg 转 mp3 失败：{r.stderr[-800:]}")
    if not export_wav:
        try:
            paths["wav"].unlink()
        except OSError:
            pass
    _log(progress_file, log_path,
         f"完成：{duration:.1f} 秒  → {paths['mp3'] if export_mp3 else paths['wav']}  （显存峰值 {peak['mib']} MiB）",
         status="done", total=total, done=done, percent=100.0, duration_s=round(duration, 3),
         vram_peak_mib=peak["mib"],
         mp3=str(paths["mp3"]) if export_mp3 and paths["mp3"].is_file() else "",
         wav=str(paths["wav"]) if paths["wav"].is_file() else "")
    return 0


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
    engine = novel_tts.normalize_engine(job.get("engine") or novel_tts.ENGINE_COSYVOICE2)
    if engine == novel_tts.ENGINE_INDEXTTS2:
        return _run_indextts(job, script, segs, paths)
    expected = {
        str(s["id"]): novel_tts.segment_signature(engine, s, novel_tts.normalize_preset_id(s.get("preset") or ""))
        for s in segs if (s.get("tts_text") or "").strip()
    }
    novel_tts.invalidate_changed_segments(segs, paths["segments"], expected)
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
        novel_tts.save_segment_signature(paths["segments"], seg["id"], expected.get(str(seg["id"]), ""))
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
        r = subprocess.run(cmd, capture_output=True, text=True, **_hidden_kw())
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
    parser = argparse.ArgumentParser(description="Novel TTS worker (IndexTTS2 / CosyVoice2)")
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
