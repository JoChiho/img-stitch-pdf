# -*- coding: utf-8 -*-
"""ts_convert：路径命名、命令构建与（mock 子进程）转换 / 合并 / 回退 / 取消。"""

from __future__ import annotations

import io
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import ts_convert as tc  # noqa: E402


# ------------------------------------------------------------------ paths / commands


def test_is_ts_file_and_collect(tmp_path: Path):
    assert tc.is_ts_file(tmp_path / "a.ts")
    assert tc.is_ts_file(tmp_path / "B.TS")
    assert not tc.is_ts_file(tmp_path / "a.mp4")
    assert not tc.is_ts_file(tmp_path / "a.txt")
    assert not tc.is_ts_file(None)

    a = tmp_path / "a.ts"
    b = tmp_path / "b.mp4"
    a.write_bytes(b"x")
    b.write_bytes(b"x")
    sub = tmp_path / "folder"
    sub.mkdir()
    c10 = sub / "clip10.ts"
    c2 = sub / "clip2.ts"
    skip = sub / "note.txt"
    c10.write_bytes(b"x")
    c2.write_bytes(b"x")
    skip.write_text("no", encoding="utf-8")

    got = tc.collect_ts_files([a, b, sub, a])
    assert got == [a, c2, c10]


def test_unique_output_path_avoids_overwrite(tmp_path: Path):
    src = tmp_path / "foo.ts"
    src.write_bytes(b"x")
    assert tc.build_output_path(src) == tmp_path / "foo.mp4"

    (tmp_path / "foo.mp4").write_bytes(b"old")
    assert tc.build_output_path(src) == tmp_path / "foo_1.mp4"

    (tmp_path / "foo_1.mp4").write_bytes(b"old")
    assert tc.build_output_path(src) == tmp_path / "foo_2.mp4"

    reserved = [tmp_path / "bar.mp4", tmp_path / "bar_1.mp4"]
    assert tc.unique_output_path(tmp_path / "bar.mp4", reserved) == tmp_path / "bar_2.mp4"

    first = tmp_path / "part.ts"
    first.write_bytes(b"x")
    assert tc.build_merge_output_path([first, src]) == tmp_path / "part.mp4"


def test_build_commands_and_concat_list(tmp_path: Path):
    src = tmp_path / "clip.ts"
    dest = tmp_path / "clip.mp4"
    remux = tc.build_remux_command("ffmpeg", src, dest)
    assert remux[0] == "ffmpeg"
    assert remux[-1] == str(dest)
    assert "-y" in remux and "-c" in remux and "copy" in remux
    assert "-bsf:a" in remux and "aac_adtstoasc" in remux
    assert "-movflags" in remux and "+faststart" in remux
    assert "-f" in remux and remux[remux.index("-f") + 1] == "mp4"
    plain = tc.build_remux_command("ffmpeg", src, dest, adts_bitstream_filter=False)
    assert "aac_adtstoasc" not in plain
    assert "-c" in plain and "copy" in plain

    enc = tc.build_reencode_command("ffmpeg", src, dest, crf=20, preset="medium")
    assert "-c:v" in enc and "libx264" in enc
    assert "-crf" in enc and "20" in enc
    assert "-preset" in enc and "medium" in enc
    assert "-c:a" in enc and "aac" in enc
    assert "+faststart" in enc

    src.write_bytes(b"x")
    lst = tmp_path / "concat.txt"
    tc.write_concat_list([src], lst)
    text = lst.read_text(encoding="utf-8")
    assert text.startswith("file '")
    assert src.resolve().as_posix().replace("\\", "/") in text.replace("\\", "/")
    assert text.endswith("\n")

    concat = tc.build_concat_command("ffmpeg", lst, dest, adts_bitstream_filter=True)
    assert "-f" in concat and "concat" in concat and "-safe" in concat
    assert "-c" in concat and "copy" in concat and "aac_adtstoasc" in concat
    rec = tc.build_concat_command("ffmpeg", lst, dest, reencode=True)
    assert "libx264" in rec and "aac" in rec
    assert "aac_adtstoasc" not in rec


def test_concat_line_escapes_quotes(tmp_path: Path):
    weird = tmp_path / "o'brien.ts"
    weird.write_bytes(b"x")
    line = tc.ffmpeg_concat_line(weird)
    assert r"'\''" in line
    assert line.startswith("file '") and line.endswith("'")


def test_parse_ffmpeg_progress():
    assert tc.parse_ffmpeg_duration("  Duration: 00:01:10.50, start: 0.000") == 70.5
    assert tc.parse_ffmpeg_duration("nope") is None
    assert tc.parse_ffmpeg_time("frame= 12 time=00:00:05.25 bitrate=100") == 5.25
    assert tc.parse_ffmpeg_time("speed=1x") is None


def test_missing_ffmpeg_hint_mentions_install():
    hint = tc.missing_ffmpeg_hint()
    assert "ffmpeg" in hint.lower()
    assert "TS 转 MP4" in hint
    assert "winget install" in hint


# ------------------------------------------------------------------ runner (mocked subprocess)


class _FakePopen:
    """Minimal Popen stand-in. Writes the command's output (.part) path on success."""

    mode = "remux_ok"  # remux_ok | remux_fail_then_encode | all_fail | error_on_bsf
    popens: list["_FakePopen"] = []

    def __init__(self, cmd, **_kw):
        self.cmd = list(cmd)
        self.pid = 4242
        type(self).popens.append(self)
        lines = [
            "  Duration: 00:00:02.00, start: 0.000000",
            "frame=  12 fps=25 time=00:00:01.00 bitrate=100kB/s",
            "frame=  25 fps=25 time=00:00:02.00 bitrate=100kB/s",
        ]
        rc = 0
        kind = self._kind()
        if type(self).mode == "all_fail":
            rc = 7
        elif type(self).mode == "remux_fail_then_encode":
            if kind != "reencode":
                rc = 3
        elif type(self).mode == "error_on_bsf":
            if kind == "remux_bsf":
                rc = 2
        elif type(self).mode == "remux_ok":
            rc = 0 if kind in {"remux_bsf", "remux", "reencode"} else 1
        else:
            rc = 1
        if rc == 0:
            Path(self.cmd[-1]).write_bytes(b"mp4data")
        self.returncode = rc
        self.stdout = io.StringIO("\n".join(lines) + "\n")

    def _kind(self) -> str:
        if "libx264" in self.cmd:
            return "reencode"
        if "aac_adtstoasc" in self.cmd:
            return "remux_bsf"
        if "copy" in self.cmd:
            return "remux"
        return "other"

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return self.returncode


def _collect(monkeypatch, mode: str = "remux_ok"):
    events: list[tuple] = []
    _FakePopen.popens = []
    _FakePopen.mode = mode
    monkeypatch.setattr(tc.subprocess, "Popen", _FakePopen)
    monkeypatch.setattr(tc, "_kill_process_tree", lambda proc: None)
    return events


def _runner(tmp_path: Path, events, **kw) -> tc.ConvertRunner:
    src = kw.pop("src", None)
    if src is None:
        src = tmp_path / "clip.ts"
        src.write_bytes(b"x")
    files = kw.pop("files", [src])
    return tc.ConvertRunner(
        files,
        ffmpeg="ffmpeg",
        on_event=events.append,
        **kw,
    )


def test_runner_single_remux_writes_beside_source(tmp_path: Path, monkeypatch):
    events = _collect(monkeypatch, "remux_ok")
    src = tmp_path / "demo.ts"
    src.write_bytes(b"x")
    r = _runner(tmp_path, events, src=src)
    ok, failed, cancelled = r.run()
    out = tmp_path / "demo.mp4"
    assert ok == 1 and failed == 0 and cancelled is False
    assert out.is_file()
    assert out.read_bytes() == b"mp4data"
    assert not (tmp_path / "demo.part.mp4").exists()
    kinds = [e[0] for e in events]
    assert kinds[0] == "start"
    assert "progress" in kinds
    assert ("item_done", 1, 1, src, 0, out) in events
    assert events[-1] == ("finished", 1, 0, False)
    assert len(_FakePopen.popens) == 1
    cmd = _FakePopen.popens[0].cmd
    assert "copy" in cmd and "aac_adtstoasc" in cmd
    percents = [e[3]["percent"] for e in events if e[0] == "progress"]
    assert any(abs(p - 50.0) < 0.01 for p in percents)  # 1s of 2s, capped < 100 mid-run
    assert percents[-1] == 100.0


def test_runner_skips_existing_mp4_name(tmp_path: Path, monkeypatch):
    events = _collect(monkeypatch, "remux_ok")
    src = tmp_path / "demo.ts"
    src.write_bytes(b"x")
    existing = tmp_path / "demo.mp4"
    existing.write_bytes(b"keep-me")
    r = _runner(tmp_path, events, src=src)
    r.run()
    assert existing.read_bytes() == b"keep-me"
    out = tmp_path / "demo_1.mp4"
    assert out.is_file()
    assert ("item_done", 1, 1, src, 0, out) in events


def test_runner_fallback_copy_then_reencode(tmp_path: Path, monkeypatch):
    events = _collect(monkeypatch, "remux_fail_then_encode")
    src = tmp_path / "demo.ts"
    src.write_bytes(b"x")
    r = _runner(tmp_path, events, src=src)
    ok, failed, cancelled = r.run()
    assert ok == 1 and failed == 0 and cancelled is False
    assert (tmp_path / "demo.mp4").is_file()
    assert not (tmp_path / "demo.part.mp4").exists()
    kinds = [_FakePopen._kind(p) for p in _FakePopen.popens]
    assert kinds == ["remux_bsf", "remux", "reencode"]
    logs = [e[1] for e in events if e[0] == "log"]
    assert any("改试无损封装" in str(x) for x in logs)
    assert any("重编码" in str(x) for x in logs)
    assert any("转换成功（重编码 H.264/AAC）" in str(x) for x in logs)


def test_runner_bsf_fail_then_plain_copy(tmp_path: Path, monkeypatch):
    events = _collect(monkeypatch, "error_on_bsf")
    src = tmp_path / "demo.ts"
    src.write_bytes(b"x")
    r = _runner(tmp_path, events, src=src)
    r.run()
    assert (tmp_path / "demo.mp4").is_file()
    kinds = [_FakePopen._kind(p) for p in _FakePopen.popens]
    assert kinds == ["remux_bsf", "remux"]


def test_runner_all_fail_cleans_partial(tmp_path: Path, monkeypatch):
    events = _collect(monkeypatch, "all_fail")
    src = tmp_path / "demo.ts"
    src.write_bytes(b"x")
    r = _runner(tmp_path, events, src=src)
    ok, failed, cancelled = r.run()
    assert ok == 0 and failed == 1 and cancelled is False
    assert not (tmp_path / "demo.mp4").exists()
    assert not (tmp_path / "demo.part.mp4").exists()
    done = [e for e in events if e[0] == "item_done"]
    assert done == [("item_done", 1, 1, src, 7, None)]
    assert any("转换失败" in str(e[1]) for e in events if e[0] == "log")


def test_runner_merge_concat_beside_first(tmp_path: Path, monkeypatch):
    events = _collect(monkeypatch, "remux_ok")
    a = tmp_path / "a.ts"
    b = tmp_path / "b.ts"
    a.write_bytes(b"x")
    b.write_bytes(b"x")
    (tmp_path / "a.mp4").write_bytes(b"keep")
    r = _runner(tmp_path, events, files=[a, b], merge=True)
    ok, failed, cancelled = r.run()
    assert ok == 1 and failed == 0 and cancelled is False
    out = tmp_path / "a_1.mp4"
    assert out.is_file()
    assert (tmp_path / "a.mp4").read_bytes() == b"keep"
    assert ("item_done", 1, 1, a, 0, out) in events
    cmd = _FakePopen.popens[0].cmd
    assert "-f" in cmd and "concat" in cmd and "-safe" in cmd
    assert "copy" in cmd and "aac_adtstoasc" in cmd
    # concat list is cleaned up with the TemporaryDirectory
    leftovers = list(tmp_path.glob("**/concat.txt"))
    assert leftovers == []


def test_runner_merge_ignored_for_single_file(tmp_path: Path, monkeypatch):
    events = _collect(monkeypatch, "remux_ok")
    src = tmp_path / "only.ts"
    src.write_bytes(b"x")
    r = _runner(tmp_path, events, files=[src], merge=True)
    assert r.merge is False
    r.run()
    cmd = _FakePopen.popens[0].cmd
    assert "concat" not in cmd
    assert (tmp_path / "only.mp4").is_file()


def test_runner_cancel_skips_remaining_and_cleans(tmp_path: Path, monkeypatch):
    events = _collect(monkeypatch, "remux_ok")
    a = tmp_path / "a.ts"
    b = tmp_path / "b.ts"
    a.write_bytes(b"x")
    b.write_bytes(b"x")
    r = _runner(tmp_path, events, files=[a, b])
    orig = r._run_cmd

    def run_cmd(cmd, idx, n, label):
        r.cancel()
        return orig(cmd, idx, n, label)

    r._run_cmd = run_cmd  # type: ignore[method-assign]
    ok, failed, cancelled = r.run()
    assert cancelled is True
    assert events[-1][0] == "finished"
    assert events[-1][3] is True
    done = [e for e in events if e[0] == "item_done"]
    assert len(done) == 2
    assert all(e[4] == -1 and e[5] is None for e in done)
    assert not (tmp_path / "a.mp4").exists()
    assert not (tmp_path / "b.mp4").exists()
    assert not (tmp_path / "a.part.mp4").exists()
    assert not (tmp_path / "b.part.mp4").exists()
    assert ok == 0
    assert failed == 2


def test_runner_missing_source(tmp_path: Path, monkeypatch):
    events = _collect(monkeypatch, "remux_ok")
    missing = tmp_path / "nope.ts"
    r = _runner(tmp_path, events, files=[missing])
    r.run()
    assert events[-1][1:] == (0, 1, False)
    assert any("文件不存在" in str(e[1]) for e in events if e[0] == "log")
    assert _FakePopen.popens == []


def test_runner_empty_queue(tmp_path: Path, monkeypatch):
    events = _collect(monkeypatch, "remux_ok")
    r = _runner(tmp_path, events, files=[])
    ok, failed, cancelled = r.run()
    assert (ok, failed, cancelled) == (0, 0, False)
    assert events[-1] == ("finished", 0, 0, False)


def test_runner_merge_missing_source(tmp_path: Path, monkeypatch):
    events = _collect(monkeypatch, "remux_ok")
    a = tmp_path / "a.ts"
    b = tmp_path / "b.ts"
    a.write_bytes(b"x")
    r = _runner(tmp_path, events, files=[a, b], merge=True)
    r.run()
    assert events[-1][1:] == (0, 1, False)
    assert any("文件不存在" in str(e[1]) for e in events if e[0] == "log")
    assert _FakePopen.popens == []



def test_delete_source_after_success_safety(tmp_path: Path):
    src = tmp_path / "a.ts"
    src.write_bytes(b"ts")
    dest = tmp_path / "a.mp4"
    assert tc.delete_source_after_success([src], dest) == []
    assert src.exists()
    dest.write_bytes(b"")
    assert tc.delete_source_after_success([src], dest) == []
    assert src.exists()
    dest.write_bytes(b"mp4data")
    logs: list[str] = []
    got = tc.delete_source_after_success([src], dest, on_log=logs.append)
    assert got == [src]
    assert not src.exists()
    assert dest.exists()
    assert any("已删除源文件" in m for m in logs)

    other = tmp_path / "note.mp4"
    other.write_bytes(b"x")
    assert tc.delete_source_after_success([other], dest) == []
    assert other.exists()


def test_delete_source_after_success_unlink_error(tmp_path: Path, monkeypatch):
    src = tmp_path / "a.ts"
    dest = tmp_path / "a.mp4"
    src.write_bytes(b"ts")
    dest.write_bytes(b"mp4data")
    logs: list[str] = []

    def boom(self, *a, **k):
        raise OSError("locked")

    monkeypatch.setattr(Path, "unlink", boom)
    got = tc.delete_source_after_success([src], dest, on_log=logs.append)
    assert got == []
    assert src.exists()
    assert any("删除源文件失败" in m and "locked" in m for m in logs)


def test_runner_delete_source_true_removes_ts_on_success(tmp_path: Path, monkeypatch):
    events = _collect(monkeypatch, "remux_ok")
    src = tmp_path / "demo.ts"
    src.write_bytes(b"x")
    r = _runner(tmp_path, events, src=src, delete_source=True)
    ok, failed, cancelled = r.run()
    assert (ok, failed, cancelled) == (1, 0, False)
    out = tmp_path / "demo.mp4"
    assert out.is_file()
    assert not src.exists()
    assert ("source_deleted", src) in events
    assert any("已删除源文件" in str(e[1]) for e in events if e[0] == "log")


def test_runner_delete_source_false_keeps_ts(tmp_path: Path, monkeypatch):
    events = _collect(monkeypatch, "remux_ok")
    src = tmp_path / "demo.ts"
    src.write_bytes(b"x")
    r = _runner(tmp_path, events, src=src)
    assert r.delete_source is False
    r.run()
    assert src.exists()
    assert (tmp_path / "demo.mp4").is_file()
    assert not any(e[0] == "source_deleted" for e in events)


def test_runner_delete_source_keeps_ts_on_failure(tmp_path: Path, monkeypatch):
    events = _collect(monkeypatch, "all_fail")
    src = tmp_path / "demo.ts"
    src.write_bytes(b"x")
    r = _runner(tmp_path, events, src=src, delete_source=True)
    ok, failed, cancelled = r.run()
    assert (ok, failed, cancelled) == (0, 1, False)
    assert src.exists()
    assert not (tmp_path / "demo.mp4").exists()
    assert not any(e[0] == "source_deleted" for e in events)


def test_runner_delete_source_keeps_ts_on_cancel(tmp_path: Path, monkeypatch):
    events = _collect(monkeypatch, "remux_ok")
    a = tmp_path / "a.ts"
    b = tmp_path / "b.ts"
    a.write_bytes(b"x")
    b.write_bytes(b"x")
    r = _runner(tmp_path, events, files=[a, b], delete_source=True)
    orig = r._run_cmd

    def run_cmd(cmd, idx, n, label):
        r.cancel()
        return orig(cmd, idx, n, label)

    r._run_cmd = run_cmd  # type: ignore[method-assign]
    ok, failed, cancelled = r.run()
    assert cancelled is True
    assert ok == 0 and failed == 2
    assert a.exists() and b.exists()
    assert not (tmp_path / "a.mp4").exists()
    assert not (tmp_path / "b.mp4").exists()
    assert not any(e[0] == "source_deleted" for e in events)


def test_runner_merge_delete_source_removes_all_on_success(tmp_path: Path, monkeypatch):
    events = _collect(monkeypatch, "remux_ok")
    a = tmp_path / "a.ts"
    b = tmp_path / "b.ts"
    a.write_bytes(b"x")
    b.write_bytes(b"x")
    r = _runner(tmp_path, events, files=[a, b], merge=True, delete_source=True)
    ok, failed, cancelled = r.run()
    assert (ok, failed, cancelled) == (1, 0, False)
    out = tmp_path / "a.mp4"
    assert out.is_file()
    assert not a.exists() and not b.exists()
    deleted = [e[1] for e in events if e[0] == "source_deleted"]
    assert deleted == [a, b]


def test_runner_merge_delete_source_keeps_on_failure(tmp_path: Path, monkeypatch):
    events = _collect(monkeypatch, "all_fail")
    a = tmp_path / "a.ts"
    b = tmp_path / "b.ts"
    a.write_bytes(b"x")
    b.write_bytes(b"x")
    r = _runner(tmp_path, events, files=[a, b], merge=True, delete_source=True)
    ok, failed, cancelled = r.run()
    assert (ok, failed, cancelled) == (0, 1, False)
    assert a.exists() and b.exists()
    assert not (tmp_path / "a.mp4").exists()
    assert not any(e[0] == "source_deleted" for e in events)


def test_runner_delete_source_unlink_error_still_succeeds(tmp_path: Path, monkeypatch):
    events = _collect(monkeypatch, "remux_ok")
    src = tmp_path / "demo.ts"
    src.write_bytes(b"x")
    r = _runner(tmp_path, events, src=src, delete_source=True)

    orig = Path.unlink

    def boom(self, *a, **k):
        if self.suffix.lower() == ".ts":
            raise OSError("locked")
        return orig(self, *a, **k)

    monkeypatch.setattr(Path, "unlink", boom)
    ok, failed, cancelled = r.run()
    assert (ok, failed, cancelled) == (1, 0, False)
    assert (tmp_path / "demo.mp4").is_file()
    assert src.exists()
    assert not any(e[0] == "source_deleted" for e in events)
    assert any("删除源文件失败" in str(e[1]) for e in events if e[0] == "log")
