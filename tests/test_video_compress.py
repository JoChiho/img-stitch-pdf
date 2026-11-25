# -*- coding: utf-8 -*-
"""video_compress：命令构建、10-bit、命名、删除源安全、未变小处理、取消清理。"""

from __future__ import annotations

import io
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import video_compress as vc


def test_is_video_file_and_collect(tmp_path: Path):
    a = tmp_path / "a.mp4"
    b = tmp_path / "b.mkv"
    c = tmp_path / "note.txt"
    a.write_bytes(b"x")
    b.write_bytes(b"x")
    c.write_bytes(b"x")
    nested = tmp_path / "sub"
    nested.mkdir()
    (nested / "hidden.mp4").write_bytes(b"x")
    assert vc.is_video_file(a)
    assert not vc.is_video_file(c)
    found = vc.collect_video_files([a, tmp_path, b])
    names = [p.name for p in found]
    assert names == ["a.mp4", "b.mkv"]  # folder is top-level only; no duplicates


def test_unique_output_path_and_naming(tmp_path: Path):
    src = tmp_path / "clip.mp4"
    src.write_bytes(b"x")
    dest = vc.build_output_path(src)
    assert dest == tmp_path / "clip_压缩.mp4"
    dest.write_bytes(b"y")
    dest2 = vc.build_output_path(src)
    assert dest2 == tmp_path / "clip_压缩_1.mp4"
    reserved = [tmp_path / "clip_压缩_1.mp4"]
    dest3 = vc.build_output_path(src, reserved)
    assert dest3 == tmp_path / "clip_压缩_2.mp4"
    part = vc.partial_path(dest)
    assert part.name == "clip_压缩.part.mp4"
    assert part.suffix == ".mp4"


def test_quality_presets_and_cq_clamp():
    assert vc.quality_cq("extreme") == 18
    assert vc.quality_cq("high") == 20
    assert vc.quality_cq("balanced") == 23
    assert vc.quality_cq("高画质·推荐") == 20
    assert vc.quality_cq("custom", 19) == 19
    assert vc.quality_cq("custom", None) == vc.DEFAULT_CQ
    assert vc.clamp_cq(-3) == 0
    assert vc.clamp_cq(99) == 51
    assert vc.normalize_quality_choice("均衡") == "balanced"
    assert vc.normalize_quality_choice("nope") == vc.DEFAULT_QUALITY


def test_normalize_encoder_choice():
    assert vc.normalize_encoder_choice("hevc_nvenc") == "hevc"
    assert vc.normalize_encoder_choice("H265") == "hevc"
    assert vc.normalize_encoder_choice("av1_nvenc") == "av1"
    assert vc.normalize_encoder_choice("nope") == "hevc"


def test_select_encoder_prefers_nvenc_then_libx265():
    name, fallback, note = vc.select_encoder("hevc", ["hevc_nvenc", "av1_nvenc", "libx265"])
    assert name == "hevc_nvenc" and fallback is False
    name, fallback, note = vc.select_encoder("av1", ["hevc_nvenc", "av1_nvenc"])
    assert name == "av1_nvenc" and fallback is False
    name, fallback, note = vc.select_encoder("av1", ["libx265"])
    assert name == "libx265" and fallback is True
    assert "av1_nvenc" in note and "libx265" in note
    name, fallback, note = vc.select_encoder("hevc", ["libx264"])
    assert name == "hevc_nvenc" and fallback is True


def test_is_10bit_detection():
    assert vc.is_10bit("yuv420p10le") is True
    assert vc.is_10bit("p010le") is True
    assert vc.is_10bit("yuv420p", 10) is True
    assert vc.is_10bit("yuv420p", 8) is False
    assert vc.is_10bit("yuv420p") is False
    assert vc.is_10bit(None) is False


def test_build_compress_command_hevc_default(tmp_path: Path):
    src, dest = tmp_path / "in.mp4", tmp_path / "out.part.mp4"
    cmd = vc.build_compress_command("ffmpeg", src, dest, encoder="hevc_nvenc", cq=20)
    assert cmd[:6] == ["ffmpeg", "-y", "-hide_banner", "-i", str(src), "-c:v"]
    assert "hevc_nvenc" in cmd
    assert cmd[cmd.index("-preset") + 1] == "p7"
    assert cmd[cmd.index("-tune") + 1] == "hq"
    assert cmd[cmd.index("-rc") + 1] == "vbr"
    assert cmd[cmd.index("-cq") + 1] == "20"
    assert cmd[cmd.index("-b:v") + 1] == "0"
    assert cmd[cmd.index("-tag:v") + 1] == "hvc1"
    assert cmd[cmd.index("-c:a") + 1] == "copy"
    assert cmd[cmd.index("-map_metadata") + 1] == "0"
    assert "+faststart" in cmd
    assert "-crf" not in cmd
    assert "-pix_fmt" not in cmd
    assert cmd[-2:] == ["-f", "mp4"] or cmd[-1] == str(dest)
    assert cmd[-1] == str(dest)


def test_build_compress_command_av1_and_presets(tmp_path: Path):
    src, dest = tmp_path / "in.mp4", tmp_path / "out.mp4"
    cmd = vc.build_compress_command(
        "ffmpeg", src, dest, encoder="av1_nvenc", cq=vc.quality_cq("extreme")
    )
    assert "av1_nvenc" in cmd
    assert cmd[cmd.index("-cq") + 1] == "18"
    assert cmd[cmd.index("-tag:v") + 1] == "av01"
    cmd2 = vc.build_compress_command(
        "ffmpeg", src, dest, encoder="av1_nvenc", cq=vc.quality_cq("balanced")
    )
    assert cmd2[cmd2.index("-cq") + 1] == "23"


def test_build_compress_command_10bit_and_audio_fallback(tmp_path: Path):
    src, dest = tmp_path / "in.mp4", tmp_path / "out.mp4"
    cmd = vc.build_compress_command(
        "ffmpeg", src, dest, encoder="hevc_nvenc", cq=20, ten_bit=True
    )
    assert cmd[cmd.index("-pix_fmt") + 1] == "p010le"
    assert cmd[cmd.index("-profile:v") + 1] == "main10"
    cmd_sw = vc.build_compress_command(
        "ffmpeg", src, dest, encoder="libx265", cq=20, ten_bit=True, audio_copy=False
    )
    assert "libx265" in cmd_sw
    assert cmd_sw[cmd_sw.index("-crf") + 1] == "20"
    assert cmd_sw[cmd_sw.index("-preset") + 1] == "slow"
    assert cmd_sw[cmd_sw.index("-pix_fmt") + 1] == "yuv420p10le"
    assert cmd_sw[cmd_sw.index("-c:a") + 1] == "aac"
    assert cmd_sw[cmd_sw.index("-b:a") + 1] == "320k"
    assert "-cq" not in cmd_sw


def test_parse_ffmpeg_progress():
    assert vc.parse_ffmpeg_duration("  Duration: 00:01:05.50, start: 0.000000") == 65.5
    assert vc.parse_ffmpeg_time("frame=  12 fps=25 time=00:00:01.00 bitrate=100kB/s") == 1.0
    assert vc.parse_ffmpeg_time("nope") is None


def test_durations_match():
    assert vc.durations_match(10.0, 10.4)
    assert vc.durations_match(10.0, 11.0)
    assert not vc.durations_match(10.0, 11.01)
    assert not vc.durations_match(None, 10.0)
    assert not vc.durations_match(0, 0)


def test_format_size_ratio():
    text = vc.format_size_ratio(10 * 1024 * 1024, 4 * 1024 * 1024)
    assert "10.0 MB" in text or "10.00 MB" in text
    assert "40.0%" in text


def test_parse_ffprobe_json_10bit(tmp_path: Path):
    data = {
        "streams": [
            {
                "codec_type": "video",
                "codec_name": "hevc",
                "width": 3840,
                "height": 2160,
                "avg_frame_rate": "30/1",
                "duration": "3.0",
                "pix_fmt": "yuv420p10le",
                "bits_per_raw_sample": "10",
                "nb_frames": "90",
            },
            {"codec_type": "audio", "codec_name": "aac"},
        ],
        "format": {"duration": "3.0"},
    }
    info = vc.parse_ffprobe_json(data, tmp_path / "a.mp4")
    assert info.width == 3840 and info.height == 2160
    assert info.fps == 30.0 and info.duration == 3.0
    assert info.has_audio and info.ten_bit
    assert info.pix_fmt == "yuv420p10le"


def test_delete_source_after_success_safety(tmp_path: Path):
    src = tmp_path / "clip.mp4"
    dest = tmp_path / "clip_压缩.mp4"
    src.write_bytes(b"source-bytes")
    logs: list[str] = []
    # dest missing
    assert vc.delete_source_after_success([src], dest, src_duration=3, out_duration=3) == []
    assert src.exists()
    dest.write_bytes(b"")
    assert vc.delete_source_after_success([src], dest, src_duration=3, out_duration=3) == []
    dest.write_bytes(b"ok-output")
    # duration mismatch / unknown
    assert (
        vc.delete_source_after_success(
            [src], dest, src_duration=10, out_duration=12, on_log=logs.append
        )
        == []
    )
    assert src.exists()
    assert any("时长" in m for m in logs)
    logs.clear()
    assert (
        vc.delete_source_after_success(
            [src], dest, src_duration=None, out_duration=3, on_log=logs.append
        )
        == []
    )
    assert src.exists()
    # same path
    logs.clear()
    assert vc.delete_source_after_success(
        [dest], dest, src_duration=3, out_duration=3, on_log=logs.append
    ) == []
    assert dest.exists()
    # happy path
    logs.clear()
    got = vc.delete_source_after_success(
        [src], dest, src_duration=3.0, out_duration=3.2, on_log=logs.append
    )
    assert got == [src]
    assert not src.exists()
    assert dest.exists()
    assert any("已删除源文件" in m for m in logs)


# ---------------------------------------------------------------------- runner


def _info(path, duration=2.0, width=3840, height=2160, fps=30.0, has_audio=True, ten_bit=False):
    return vc.VideoInfo(
        path=Path(path),
        width=width,
        height=height,
        fps_str="30",
        fps=fps,
        duration=duration,
        has_audio=has_audio,
        audio_codec="aac" if has_audio else None,
        pix_fmt="p010le" if ten_bit else "yuv420p",
        bits_per_raw_sample=10 if ten_bit else 8,
    )


class _FakePopen:
    """Minimal Popen stand-in. Writes the command's output (.part) path on success."""

    mode = "ok"
    popens: list["_FakePopen"] = []
    write_size = 40
    cancel_after = 0

    def __init__(self, cmd, **_kw):
        self.cmd = list(cmd)
        self.pid = 4242
        type(self).popens.append(self)
        lines = [
            "  Duration: 00:00:02.00, start: 0.000000",
            "frame=  12 fps=25 time=00:00:01.00 bitrate=100kB/s",
            "frame=  25 fps=25 time=00:00:02.00 bitrate=100kB/s",
        ]
        if type(self).mode == "all_fail":
            rc = 7
        elif type(self).mode == "copy_fail_then_aac":
            rc = 3 if "copy" in self.cmd else 0
        elif type(self).mode == "ok":
            rc = 0
        else:
            rc = 1
        if rc == 0:
            Path(self.cmd[-1]).write_bytes(b"O" * int(type(self).write_size))
        self.returncode = rc
        self.stdout = io.StringIO("\n".join(lines) + "\n")

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return self.returncode


def _collect(monkeypatch, tmp_path: Path, mode: str = "ok", write_size: int = 40, duration: float = 2.0):
    events: list[tuple] = []
    _FakePopen.popens = []
    _FakePopen.mode = mode
    _FakePopen.write_size = write_size
    monkeypatch.setattr(vc.subprocess, "Popen", _FakePopen)
    monkeypatch.setattr(vc, "_kill_process_tree", lambda proc: None)

    def _probe(_ffprobe, path, run=None):
        return _info(path, duration=duration)

    monkeypatch.setattr(vc, "probe_video", _probe)
    return events


def _runner(tmp_path: Path, events, **kw) -> vc.CompressRunner:
    src = kw.pop("src", None)
    if src is None:
        src = tmp_path / "clip.mp4"
        if not src.exists():
            src.write_bytes(b"S" * 200)
    files = kw.pop("files", [src])
    encoders = kw.pop("encoders", ["hevc_nvenc", "av1_nvenc", "libx265"])
    return vc.CompressRunner(
        files,
        ffmpeg="ffmpeg",
        ffprobe="ffprobe",
        encoders=encoders,
        on_event=events.append,
        **kw,
    )


def test_runner_writes_beside_source_and_reports_ratio(tmp_path: Path, monkeypatch):
    src = tmp_path / "clip.mp4"
    src.write_bytes(b"S" * 200)
    events = _collect(monkeypatch, tmp_path, write_size=40)
    r = _runner(tmp_path, events, src=src)
    ok, failed, cancelled = r.run()
    assert (ok, failed, cancelled) == (1, 0, False)
    dest = tmp_path / "clip_压缩.mp4"
    assert dest.is_file() and dest.stat().st_size == 40
    assert not (tmp_path / "clip_压缩.part.mp4").exists()
    assert src.exists()
    logs = [e[1] for e in events if e[0] == "log"]
    assert any("压缩成功" in m and "20.0%" in m for m in logs)
    cmd = _FakePopen.popens[0].cmd
    assert "hevc_nvenc" in cmd and "-tag:v" in cmd and "hvc1" in cmd
    assert events[-1][0] == "finished"


def test_runner_av1_and_existing_name(tmp_path: Path, monkeypatch):
    src = tmp_path / "clip.mp4"
    src.write_bytes(b"S" * 200)
    taken = tmp_path / "clip_压缩.mp4"
    taken.write_bytes(b"old")
    events = _collect(monkeypatch, tmp_path, write_size=40)
    r = _runner(tmp_path, events, src=src, encoder="av1")
    ok, failed, cancelled = r.run()
    assert (ok, failed, cancelled) == (1, 0, False)
    assert taken.read_bytes() == b"old"
    assert (tmp_path / "clip_压缩_1.mp4").is_file()
    assert "av1_nvenc" in _FakePopen.popens[0].cmd


def test_runner_audio_copy_fails_then_aac(tmp_path: Path, monkeypatch):
    src = tmp_path / "clip.mp4"
    src.write_bytes(b"S" * 200)
    events = _collect(monkeypatch, tmp_path, mode="copy_fail_then_aac", write_size=40)
    r = _runner(tmp_path, events, src=src)
    ok, failed, cancelled = r.run()
    assert (ok, failed, cancelled) == (1, 0, False)
    kinds = []
    for p in _FakePopen.popens:
        if "copy" in p.cmd:
            kinds.append("copy")
        elif "aac" in p.cmd:
            kinds.append("aac")
    assert kinds == ["copy", "aac"]
    assert (tmp_path / "clip_压缩.mp4").is_file()


def test_runner_all_fail_cleans_partial(tmp_path: Path, monkeypatch):
    src = tmp_path / "clip.mp4"
    src.write_bytes(b"S" * 200)
    events = _collect(monkeypatch, tmp_path, mode="all_fail")
    r = _runner(tmp_path, events, src=src)
    ok, failed, cancelled = r.run()
    assert (ok, failed, cancelled) == (0, 1, False)
    assert not (tmp_path / "clip_压缩.mp4").exists()
    assert not (tmp_path / "clip_压缩.part.mp4").exists()


def test_runner_not_smaller_drops_output_keeps_source(tmp_path: Path, monkeypatch):
    src = tmp_path / "clip.mp4"
    src.write_bytes(b"S" * 50)
    events = _collect(monkeypatch, tmp_path, write_size=80)
    r = _runner(tmp_path, events, src=src, skip_if_not_smaller=True)
    ok, failed, cancelled = r.run()
    assert (ok, failed, cancelled) == (0, 1, False)
    assert src.exists()
    assert not (tmp_path / "clip_压缩.mp4").exists()
    logs = [e[1] for e in events if e[0] == "log"]
    assert any("未变小" in m for m in logs)


def test_runner_keep_larger_output_when_option_off(tmp_path: Path, monkeypatch):
    src = tmp_path / "clip.mp4"
    src.write_bytes(b"S" * 50)
    events = _collect(monkeypatch, tmp_path, write_size=80)
    r = _runner(tmp_path, events, src=src, skip_if_not_smaller=False)
    ok, failed, cancelled = r.run()
    assert (ok, failed, cancelled) == (1, 0, False)
    assert src.exists()
    assert (tmp_path / "clip_压缩.mp4").is_file()


def test_runner_delete_source_true_on_success(tmp_path: Path, monkeypatch):
    src = tmp_path / "clip.mp4"
    src.write_bytes(b"S" * 200)
    events = _collect(monkeypatch, tmp_path, write_size=40, duration=2.0)
    r = _runner(tmp_path, events, src=src, delete_source=True)
    ok, failed, cancelled = r.run()
    assert (ok, failed, cancelled) == (1, 0, False)
    assert not src.exists()
    assert (tmp_path / "clip_压缩.mp4").is_file()
    assert ("source_deleted", src) in events


def test_runner_delete_source_keeps_on_duration_mismatch(tmp_path: Path, monkeypatch):
    src = tmp_path / "clip.mp4"
    src.write_bytes(b"S" * 200)
    events: list[tuple] = []
    _FakePopen.popens = []
    _FakePopen.mode = "ok"
    _FakePopen.write_size = 40
    monkeypatch.setattr(vc.subprocess, "Popen", _FakePopen)
    monkeypatch.setattr(vc, "_kill_process_tree", lambda proc: None)

    def _probe(_ffprobe, path, run=None):
        # output looks much shorter than the source
        dur = 2.0 if Path(path).name == "clip.mp4" else 8.0
        return _info(path, duration=dur)

    monkeypatch.setattr(vc, "probe_video", _probe)
    r = _runner(tmp_path, events, src=src, delete_source=True)
    ok, failed, cancelled = r.run()
    assert (ok, failed, cancelled) == (1, 0, False)
    assert src.exists()
    assert (tmp_path / "clip_压缩.mp4").is_file()
    assert not any(e[0] == "source_deleted" for e in events)
    logs = [e[1] for e in events if e[0] == "log"]
    assert any("未删除源文件" in m for m in logs)


def test_runner_delete_source_false_keeps_source(tmp_path: Path, monkeypatch):
    src = tmp_path / "clip.mp4"
    src.write_bytes(b"S" * 200)
    events = _collect(monkeypatch, tmp_path, write_size=40)
    r = _runner(tmp_path, events, src=src, delete_source=False)
    ok, failed, cancelled = r.run()
    assert (ok, failed, cancelled) == (1, 0, False)
    assert src.exists()
    assert not any(e[0] == "source_deleted" for e in events)


def test_runner_delete_source_keeps_on_failure(tmp_path: Path, monkeypatch):
    src = tmp_path / "clip.mp4"
    src.write_bytes(b"S" * 200)
    events = _collect(monkeypatch, tmp_path, mode="all_fail")
    r = _runner(tmp_path, events, src=src, delete_source=True)
    ok, failed, cancelled = r.run()
    assert (ok, failed, cancelled) == (0, 1, False)
    assert src.exists()
    assert not any(e[0] == "source_deleted" for e in events)


def test_runner_cancel_cleans_partial(tmp_path: Path, monkeypatch):
    src = tmp_path / "clip.mp4"
    other = tmp_path / "b.mp4"
    src.write_bytes(b"S" * 200)
    other.write_bytes(b"S" * 200)
    events: list[tuple] = []
    _FakePopen.popens = []
    _FakePopen.mode = "ok"
    _FakePopen.write_size = 40

    class _CancelPopen(_FakePopen):
        def __init__(self, cmd, **kw):
            # leave a leftover part as if ffmpeg was interrupted mid-write
            super().__init__(cmd, **kw)
            self._runner.cancel()

    monkeypatch.setattr(vc, "_kill_process_tree", lambda proc: None)

    def _probe(_ffprobe, path, run=None):
        return _info(path, duration=2.0)

    monkeypatch.setattr(vc, "probe_video", _probe)

    r = vc.CompressRunner(
        [src, other],
        ffmpeg="ffmpeg",
        ffprobe="ffprobe",
        encoders=["hevc_nvenc"],
        on_event=events.append,
    )

    def _popen(cmd, **kw):
        inst = _FakePopen(cmd, **kw)
        r.cancel()
        return inst

    monkeypatch.setattr(vc.subprocess, "Popen", _popen)
    ok, failed, cancelled = r.run()
    assert cancelled is True
    assert not (tmp_path / "clip_压缩.mp4").exists()
    assert not (tmp_path / "clip_压缩.part.mp4").exists()
    assert not (tmp_path / "b_压缩.mp4").exists()
    assert src.exists() and other.exists()
    # remaining item marked cancelled
    assert any(e[0] == "item_done" and e[4] == -1 for e in events)


def test_runner_fallback_logs_when_nvenc_missing(tmp_path: Path, monkeypatch):
    src = tmp_path / "clip.mp4"
    src.write_bytes(b"S" * 200)
    events = _collect(monkeypatch, tmp_path, write_size=40)
    r = _runner(tmp_path, events, src=src, encoder="hevc", encoders=["libx265"])
    ok, failed, cancelled = r.run()
    assert (ok, failed, cancelled) == (1, 0, False)
    logs = [e[1] for e in events if e[0] == "log"]
    assert any("libx265" in m and "hevc_nvenc" in m for m in logs)
    assert "libx265" in _FakePopen.popens[0].cmd
    assert _FakePopen.popens[0].cmd[_FakePopen.popens[0].cmd.index("-crf") + 1] == "20"


def test_runner_missing_source(tmp_path: Path, monkeypatch):
    events = _collect(monkeypatch, tmp_path)
    missing = tmp_path / "gone.mp4"
    r = _runner(tmp_path, events, files=[missing])
    ok, failed, cancelled = r.run()
    assert (ok, failed, cancelled) == (0, 1, False)
    assert _FakePopen.popens == []


def test_missing_ffmpeg_hint_mentions_install():
    hint = vc.missing_ffmpeg_hint()
    assert "ffmpeg" in hint and "winget" in hint.lower()
