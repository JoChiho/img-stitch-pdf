"""video_translate：命令构建、路径转义、工具定位与（mock 子进程）流水线。"""

from __future__ import annotations

import io
import sys
from pathlib import Path
from typing import Optional

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import video_translate as vt  # noqa: E402


# ------------------------------------------------------------------ paths / commands


def test_is_video_file_and_output_paths(tmp_path: Path):
    assert vt.is_video_file(tmp_path / "a.mp4")
    assert vt.is_video_file(tmp_path / "b.MKV")
    assert not vt.is_video_file(tmp_path / "c.txt")
    assert not vt.is_video_file(None)

    src = tmp_path / "假期.MOV"
    src.write_bytes(b"x")
    out = vt.build_output_path(src)
    assert out == tmp_path / "假期_字幕版.MOV"
    other = tmp_path / "out"
    other.mkdir()
    assert vt.build_output_path(src, other) == other / "假期_字幕版.MOV"
    bare = tmp_path / "noext"
    assert vt.build_output_path(bare).name == "noext_字幕版.mp4"
    assert vt.build_srt_output_path(src) == tmp_path / "假期_字幕版.srt"


def test_normalize_target_language():
    assert vt.normalize_target_language(None) == "zh-Hans"
    assert vt.normalize_target_language("  ") == "zh-Hans"
    assert vt.normalize_target_language("ja") == "ja"
    assert vt.language_label("zh-Hans").startswith("简体中文")
    assert vt.language_label("xx-YY") == "xx-YY"


def test_ffmpeg_subtitles_filter_escapes_colon_and_quotes(monkeypatch):
    class _Resolved:
        def as_posix(self) -> str:
            return "C:/Users/o'brien/t.srt"

    monkeypatch.setattr(Path, "resolve", lambda self, *a, **k: _Resolved())
    vf = vt.ffmpeg_subtitles_filter(Path("dummy.srt"))
    assert vf == "subtitles='C\\:/Users/o\\'brien/t.srt'"


def test_build_commands(tmp_path: Path):
    video = tmp_path / "clip.mp4"
    sub = tmp_path / "subtitle.srt"
    trans = tmp_path / "translated.srt"
    out = tmp_path / "clip_字幕版.mp4"
    sub.write_text("x", encoding="utf-8")

    tr = vt.build_transcribe_command("videocaptioner", video, sub)
    assert tr == ["videocaptioner", "transcribe", str(video), "--asr", "jianying", "-o", str(sub)]

    subc = vt.build_translate_command("videocaptioner", sub, trans, target_language=" ja ")
    assert subc[:3] == ["videocaptioner", "subtitle", str(sub)]
    assert "--translator" in subc and "google" in subc
    assert "--target-language" in subc and "ja" in subc
    assert "--no-optimize" in subc
    assert subc[-2:] == ["-o", str(trans)]

    # Avoid resolve() on a missing translated file: write it so the filter can run.
    trans.write_text("x", encoding="utf-8")
    burn = vt.build_burn_command("ffmpeg", video, trans, out, crf=23)
    assert burn[0] == "ffmpeg"
    assert "-y" in burn and "-i" in burn and str(video) in burn
    assert "-c:v" in burn and "libx264" in burn
    assert "-c:a" in burn and "aac" in burn
    assert "-crf" in burn and "23" in burn
    vf = burn[burn.index("-vf") + 1]
    assert vf.startswith("subtitles='")
    assert str(out) == burn[-1]


def test_install_and_tool_python(tmp_path: Path, monkeypatch):
    pyw = tmp_path / "pythonw.exe"
    py = tmp_path / "python.exe"
    py.write_text("", encoding="utf-8")
    pyw.write_text("", encoding="utf-8")
    assert vt.tool_python_executable(str(pyw)) == str(py)
    assert vt.tool_python_executable(str(py)) == str(py)
    cmd = vt.build_install_videocaptioner_command(str(pyw))
    assert cmd == [str(py), "-m", "pip", "install", "videocaptioner"]


def test_find_videocaptioner_which_and_scripts(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(vt.shutil, "which", lambda n: None)
    exe = tmp_path / "python.exe"
    scripts = tmp_path / "Scripts"
    scripts.mkdir()
    vc = scripts / "videocaptioner.exe"
    vc.write_text("", encoding="utf-8")
    monkeypatch.setattr(vt.sys, "executable", str(exe))
    monkeypatch.setattr(vt.sys, "platform", "win32")
    assert vt.find_videocaptioner(which=lambda n: None) == str(vc)

    assert vt.find_videocaptioner(which=lambda n: r"C:\bin\videocaptioner.exe" if n == "videocaptioner" else None) == r"C:\bin\videocaptioner.exe"


def test_parse_ffmpeg_progress():
    assert vt.parse_ffmpeg_duration("  Duration: 00:01:10.50, start: 0.000") == 70.5
    assert vt.parse_ffmpeg_duration("nope") is None
    assert vt.parse_ffmpeg_time("frame= 12 time=00:00:05.25 bitrate=100") == 5.25
    assert vt.parse_ffmpeg_time("speed=1x") is None
    assert vt.burn_progress_percent(5, 10) == 55.0 + 45.0 * 0.5
    assert vt.burn_progress_percent(100, 10) == 100.0
    assert vt.burn_progress_percent(1, None) == 55.0


# ------------------------------------------------------------------ runner (mocked subprocess)


class _FakePopen:
    """Minimal Popen stand-in. Creates the command's output file and streams a few lines."""

    fail_transcribe = False
    fail_translate = False
    fail_burn = False
    popens: list["_FakePopen"] = []

    def __init__(self, cmd, **_kw):
        self.cmd = list(cmd)
        self.pid = 4242
        type(self).popens.append(self)
        lines = ["ok"]
        rc = 0
        kind = self._kind()
        if kind == "transcribe":
            if self.fail_transcribe:
                rc = 2
            else:
                Path(self.cmd[self.cmd.index("-o") + 1]).write_text("1\n00:00:00,000 --> 00:00:01,000\nhi\n", encoding="utf-8")
        elif kind == "subtitle":
            if self.fail_translate:
                rc = 3
            else:
                Path(self.cmd[self.cmd.index("-o") + 1]).write_text("1\n00:00:00,000 --> 00:00:01,000\n你好\n", encoding="utf-8")
        elif kind == "ffmpeg":
            if self.fail_burn:
                rc = 4
            else:
                Path(self.cmd[-1]).write_bytes(b"mp4")
                lines = [
                    "  Duration: 00:00:10.00, start: 0.000000",
                    "frame=  10 fps=25 time=00:00:05.00 bitrate=100kB/s",
                    "frame=  20 fps=25 time=00:00:10.00 bitrate=100kB/s",
                ]
        else:
            rc = 1
        self.returncode = rc
        self.stdout = io.StringIO("\n".join(lines) + "\n")

    def _kind(self) -> str:
        if "transcribe" in self.cmd:
            return "transcribe"
        if "subtitle" in self.cmd:
            return "subtitle"
        name = Path(str(self.cmd[0])).name.lower()
        if "ffmpeg" in name:
            return "ffmpeg"
        return "other"

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return self.returncode


def _collect(monkeypatch):
    events: list[tuple] = []
    _FakePopen.popens = []
    _FakePopen.fail_transcribe = False
    _FakePopen.fail_translate = False
    _FakePopen.fail_burn = False
    monkeypatch.setattr(vt.subprocess, "Popen", _FakePopen)
    monkeypatch.setattr(vt, "_kill_process_tree", lambda proc: None)
    return events


def _runner(tmp_path: Path, events, **kw) -> vt.TranslateRunner:
    src = kw.pop("src", None)
    if src is None:
        src = tmp_path / "clip.mp4"
        src.write_bytes(b"x")
    files = kw.pop("files", [src])
    return vt.TranslateRunner(
        files,
        vc="videocaptioner",
        ffmpeg="ffmpeg",
        on_event=events.append,
        **kw,
    )


def test_runner_success_writes_output_beside_source(tmp_path: Path, monkeypatch):
    events = _collect(monkeypatch)
    src = tmp_path / "demo.mp4"
    src.write_bytes(b"x")
    r = _runner(tmp_path, events, src=src)
    r.run()
    out = tmp_path / "demo_字幕版.mp4"
    assert out.is_file()
    assert not (tmp_path / "demo_字幕版.srt").exists()
    kinds = [e[0] for e in events]
    assert kinds[0] == "start"
    assert "progress" in kinds
    assert ("item_done", 1, 1, src, 0, out) in events
    assert events[-1][0] == "finished"
    assert events[-1][1:] == (1, 0, False)
    # transcribe + translate + ffmpeg
    assert len(_FakePopen.popens) == 3
    burn_logs = [e[1] for e in events if e[0] == "progress" and "烧录" in e[3]["text"]]
    assert burn_logs
    # ffmpeg time=5s of 10s → 77.5%
    percents = [e[3]["percent"] for e in events if e[0] == "progress"]
    assert any(abs(p - 77.5) < 0.01 for p in percents)
    assert percents[-1] == 100.0


def test_runner_keep_srt_copies_beside_video(tmp_path: Path, monkeypatch):
    events = _collect(monkeypatch)
    src = tmp_path / "demo.mp4"
    src.write_bytes(b"x")
    r = _runner(tmp_path, events, src=src, keep_srt=True)
    r.run()
    srt = tmp_path / "demo_字幕版.srt"
    assert srt.is_file()
    assert "你好" in srt.read_text(encoding="utf-8")
    assert any("已保留字幕" in str(e[1]) for e in events if e[0] == "log")


def test_runner_continues_after_transcribe_failure(tmp_path: Path, monkeypatch):
    events = _collect(monkeypatch)
    a = tmp_path / "a.mp4"
    b = tmp_path / "b.mp4"
    a.write_bytes(b"x")
    b.write_bytes(b"x")

    real_init = _FakePopen.__init__

    def init(self, cmd, **kw):
        # Fail only the first transcribe
        if "transcribe" in list(cmd) and str(a) in list(cmd):
            type(self).fail_transcribe = True
        else:
            type(self).fail_transcribe = False
        real_init(self, cmd, **kw)

    monkeypatch.setattr(_FakePopen, "__init__", init)
    r = _runner(tmp_path, events, files=[a, b])
    r.run()
    assert not (tmp_path / "a_字幕版.mp4").exists()
    assert (tmp_path / "b_字幕版.mp4").is_file()
    done = [e for e in events if e[0] == "item_done"]
    assert done[0][3] == a and done[0][4] == 2
    assert done[1][3] == b and done[1][4] == 0
    assert events[-1][1:] == (1, 1, False)


def test_runner_cancel_skips_remaining(tmp_path: Path, monkeypatch):
    events = _collect(monkeypatch)
    a = tmp_path / "a.mp4"
    b = tmp_path / "b.mp4"
    a.write_bytes(b"x")
    b.write_bytes(b"x")
    r = _runner(tmp_path, events, files=[a, b])

    orig = r._run_cmd

    def run_cmd(cmd, on_line=None):
        r.cancel()
        return orig(cmd, on_line=on_line)

    r._run_cmd = run_cmd  # type: ignore[method-assign]
    r.run()
    assert events[-1][0] == "finished"
    assert events[-1][3] is True
    done = [e for e in events if e[0] == "item_done"]
    assert len(done) == 2
    assert all(e[4] == -1 for e in done)
    assert not (tmp_path / "a_字幕版.mp4").exists()
    assert not (tmp_path / "b_字幕版.mp4").exists()


def test_runner_missing_source(tmp_path: Path, monkeypatch):
    events = _collect(monkeypatch)
    missing = tmp_path / "nope.mp4"
    r = _runner(tmp_path, events, files=[missing])
    r.run()
    assert events[-1][1:] == (0, 1, False)
    assert any("文件不存在" in str(e[1]) for e in events if e[0] == "log")


def test_runner_empty_queue(tmp_path: Path, monkeypatch):
    events = _collect(monkeypatch)
    r = _runner(tmp_path, events, files=[])
    r.run()
    assert events[-1] == ("finished", 0, 0, False)


def test_missing_hints():
    assert "videocaptioner" in vt.missing_videocaptioner_hint()
    assert "安装" in vt.missing_videocaptioner_hint()
    hint = vt.missing_ffmpeg_hint()
    assert "ffmpeg" in hint.lower()
