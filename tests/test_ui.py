"""Tabbed UI: preferences helpers + a quick GUI smoke test (skipped without a display)."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import main  # noqa: E402


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "config_dir", lambda: tmp_path / "cfg")
    return tmp_path


# ------------------------------------------------------------------ geometry helpers


def test_parse_geometry_variants():
    assert main.parse_geometry("1200x800") == (1200, 800, None, None)
    assert main.parse_geometry("1200x800+10+20") == (1200, 800, 10, 20)
    assert main.parse_geometry("1200x800+-8+-8") == (1200, 800, -8, -8)
    assert main.parse_geometry("1200x800-10-20") == (1200, 800, -10, -20)
    for bad in (None, "", "abc", "0x100", "100", 123, "100x"):
        assert main.parse_geometry(bad) is None


def test_clamp_geometry_keeps_window_on_screen():
    # fits → unchanged
    assert main.clamp_geometry("1100x760+50+40", 1920, 1080) == "1100x760+50+40"
    # too big → clamped to screen
    assert main.clamp_geometry("4000x3000+0+0", 1920, 1080) == "1920x1080+0+0"
    # too small → raised to the minimum
    assert main.clamp_geometry("300x200+10+10", 1920, 1080) == "960x640+10+10"
    # off-screen (monitor unplugged) → centred again
    g = main.parse_geometry(main.clamp_geometry("1000x700+3000+1500", 1920, 1080))
    assert g == (1000, 700, 460, 190)
    # Windows maximised-style slight negative offset stays allowed for x
    assert main.clamp_geometry("1000x700+-8+0", 1920, 1080) == "1000x700+-8+0"
    assert main.clamp_geometry("1000x700", 1920, 1080) == "1000x700"
    assert main.clamp_geometry("garbage", 1920, 1080) is None


# ------------------------------------------------------------------ config roundtrips


def test_ui_tab_and_window_config_roundtrip(cfg):
    assert main.get_ui_last_tab_config() == "pdf"
    assert main.set_ui_last_tab_config("compress") == "compress"
    assert main.get_ui_last_tab_config() == "compress"
    # legacy tab key from older config.json
    main.save_config({**main.load_config(), "ui_last_tab": "upscale"})
    assert main.get_ui_last_tab_config() == "compress"
    assert main.set_ui_last_tab_config("nope") == "pdf"
    assert main.get_ui_window_config() == (None, False)
    main.set_ui_window_config("1200x800+5+6", zoomed=False)
    assert main.get_ui_window_config() == ("1200x800+5+6", False)
    # zoomed keeps the last normal geometry
    main.set_ui_window_config(None, zoomed=True)
    assert main.get_ui_window_config() == ("1200x800+5+6", True)
    # other settings survive
    main.set_include_subfolders_config(False)
    main.set_ui_last_tab_config("video")
    assert main.get_include_subfolders_config() is False


def test_video_compress_config_defaults_and_aliases(cfg):
    assert main.get_video_compress_encoder_config() == "hevc"
    assert main.set_video_compress_encoder_config("av1_nvenc") == "av1"
    assert main.get_video_compress_encoder_config() == "av1"
    assert main.set_video_compress_encoder_config("hevc_nvenc") == "hevc"
    assert main.set_video_compress_encoder_config("nope") == "hevc"
    assert main.get_video_compress_quality_config() == "high"
    assert main.set_video_compress_quality_config("均衡") == "balanced"
    assert main.get_video_compress_quality_config() == "balanced"
    assert main.set_video_compress_cq_config(18) == 18
    assert main.get_video_compress_cq_config() == 18
    assert main.set_video_compress_cq_config(99) == 51
    assert main.get_video_compress_delete_source_config() is False
    assert main.set_video_compress_delete_source_config(True) is True
    assert main.get_video_compress_delete_source_config() is True
    assert main.get_video_compress_skip_if_not_smaller_config() is True
    assert main.set_video_compress_skip_if_not_smaller_config(False) is False
    labels = dict(main.VideoCompressPanel.ENCODER_LABELS)
    assert labels["hevc"] == "H.265（兼容较好，推荐）"
    assert labels["av1"] == "AV1（体积更小，部分老设备可能无法播放）"
    assert list(labels) == ["hevc", "av1"]


def test_ui_theme_and_font_config(cfg):
    assert main.get_ui_theme_config() == "light"
    assert main.set_ui_theme_config("dark") == "dark"
    assert main.get_ui_theme_config() == "dark"
    assert main.set_ui_theme_config("neon") == "light"
    assert main.get_ui_font_size_config() == "normal"
    assert main.set_ui_font_size_config("large") == "large"
    assert main.get_ui_font_size_config() == "large"


def test_themes_define_the_same_keys():
    keys = {k for k in main.UI_THEMES["light"]}
    for name, pal in main.UI_THEMES.items():
        assert set(pal) == keys, name
        for k in keys:
            assert hasattr(main.App, f"UI_{k}") or main.tk is None, k


def test_video_translate_config_defaults_and_roundtrip(cfg):
    assert main.get_video_translate_target_language_config() == "zh-Hans"
    assert main.get_video_translate_keep_srt_config() is False
    assert main.set_video_translate_target_language_config(" ja ") == "ja"
    assert main.get_video_translate_target_language_config() == "ja"
    assert main.set_video_translate_keep_srt_config(True) is True
    assert main.get_video_translate_keep_srt_config() is True
    main.set_ui_last_tab_config("translate")
    assert main.get_ui_last_tab_config() == "translate"
    assert main.get_video_translate_target_language_config() == "ja"


def test_tab_keys_and_titles():
    assert main.UI_TAB_KEYS == ("pdf", "ocr", "video", "gallery", "compress", "translate", "tts")
    assert [main.UI_TAB_TITLES[k] for k in main.UI_TAB_KEYS] == [
        "图片转 PDF", "OCR 翻译", "视频下载", "图集下载", "视频压缩", "视频翻译", "小说朗读",
    ]


def test_dialog_names_are_kept_as_aliases():
    if main.tk is None:
        pytest.skip("no tkinter")
    assert main.VideoDownloadDialog is main.VideoDownloadPanel
    assert main.GalleryDownloadDialog is main.GalleryDownloadPanel
    assert main.VideoCompressDialog is main.VideoCompressPanel
    assert main.VideoTranslateDialog is main.VideoTranslatePanel
    assert main.NovelTtsDialog is main.NovelTtsPanel
    for cls in (main.VideoDownloadPanel, main.GalleryDownloadPanel, main.VideoCompressPanel, main.VideoTranslatePanel, main.NovelTtsPanel):
        assert issubclass(cls, main.ToolPanel)



def test_tts_config_defaults_and_roundtrip(cfg):
    assert main.get_tts_root_config() == main.DEFAULT_TTS_ROOT
    assert main.get_tts_output_dir_config() == main.DEFAULT_TTS_OUTPUT_DIR
    assert main.get_tts_export_wav_config() is False
    assert main.get_tts_preset_refs_config() == {}
    root = cfg / "tts-root"
    out = cfg / "tts-out"
    assert main.set_tts_root_config(root) == root
    assert main.get_tts_root_config() == root
    assert main.set_tts_output_dir_config(out) == out
    assert main.get_tts_output_dir_config() == out
    assert main.set_tts_export_wav_config(True) is True
    assert main.get_tts_export_wav_config() is True
    refs = main.set_tts_preset_refs_config({"goddess": str(cfg / "g.wav"), "narrator": ""})
    # legacy goddess key is migrated to the generic 御姐 preset
    assert refs == {"female_mature": str(cfg / "g.wav")}
    assert main.get_tts_preset_refs_config() == refs
    # other settings survive
    main.set_ui_last_tab_config("tts")
    assert main.get_ui_last_tab_config() == "tts"
    assert main.get_tts_root_config() == root



# ------------------------------------------------------------------ GUI smoke test


def _can_open_display() -> bool:
    if main.tk is None:
        return False
    if sys.platform != "win32" and not os.environ.get("DISPLAY"):
        return False
    try:
        r = main.tk.Tk()
        r.destroy()
        return True
    except Exception:
        return False


@pytest.mark.skipif(not _can_open_display(), reason="needs a display for Tk")
def test_app_builds_every_tab_and_routes_drops(cfg, monkeypatch):
    from tkinter import messagebox

    for name in ("askyesno", "showinfo", "showwarning", "showerror"):
        monkeypatch.setattr(messagebox, name, lambda *a, **k: False)
    monkeypatch.setattr(main, "migrate_video_cookies_store", lambda *a, **k: [])
    monkeypatch.setattr(main, "list_ollama_models_for_ui", lambda: [])
    out = cfg / "out"
    out.mkdir()
    main.set_output_dir(out)
    main.set_ui_last_tab_config("gallery")

    app = main.App()
    try:
        app.withdraw()
        app.update()
        # last tab restored and built lazily
        assert app._current_tab_key() == "gallery"
        assert "gallery" in app._panels
        for key in main.UI_TAB_KEYS:
            app.select_tab(key)
            app.update()
            assert app._current_tab_key() == key
            assert main.get_ui_last_tab_config() == key
        assert set(app._panels) == {"video", "gallery", "compress", "translate", "tts"}
        for panel in app._panels.values():
            assert panel.winfo_exists()
            assert panel.is_busy() is False
        # both cookies views registered and refreshable
        assert len(app._cookies_views) == 2
        app.refresh_cookies_views()

        vid = cfg / "clip.mp4"
        vid.write_bytes(b"x")
        img = cfg / "a.png"
        from PIL import Image

        Image.new("RGB", (8, 8)).save(img)

        # video dropped on 视频下载 → goes to 视频压缩
        app.select_tab("video")
        assert app.route_dropped_paths([str(vid)]) == "compress"
        assert app._current_tab_key() == "compress"
        assert app._panels["compress"]._files == [vid]
        # folder dropped on 视频压缩 → its videos are added (no duplicates)
        assert app.route_dropped_paths([str(cfg)]) == "compress"
        assert app._panels["compress"]._files == [vid]
        # image dropped on 图集下载 → switches to 图片转 PDF list
        app.select_tab("gallery")
        assert app.route_dropped_paths([str(img)]) == "pdf"
        assert app._current_tab_key() == "pdf"
        assert app.paths == [img]
        # OCR tab keeps its own tab but adds to the shared list
        app.select_tab("ocr")
        img2 = cfg / "b.png"
        Image.new("RGB", (8, 8)).save(img2)
        assert app.route_dropped_paths([str(img2)]) == "ocr"
        assert app.paths == [img, img2]

        # .txt dropped on 小说朗读 stays on that tab and is imported
        novel = cfg / "story.txt"
        novel.write_text("春天的故事\n\n很久很久以前。", encoding="utf-8")
        app.select_tab("tts")
        assert app.route_dropped_paths([str(novel)]) == "tts"
        assert app._current_tab_key() == "tts"
        body = app._panels["tts"]._get_text()
        assert "春天的故事" in body
        assert app._panels["tts"].title_var.get().startswith("春天")

        # video dropped on 视频翻译 stays on that tab
        app.select_tab("translate")
        assert app.route_dropped_paths([str(vid)]) == "translate"
        assert app._current_tab_key() == "translate"
        assert app._panels["translate"]._files == [vid]

        # .ts dropped on 视频下载 stays on that tab (TS 转 MP4), not 视频压缩
        app.select_tab("video")
        ts = cfg / "seg.ts"
        ts.write_bytes(b"x")
        assert app.route_dropped_paths([str(ts)]) == "video"
        assert app._current_tab_key() == "video"
        assert app._panels["video"]._ts_files == [ts]
        ts_dir = cfg / "tsbag"
        ts_dir.mkdir()
        ts2 = ts_dir / "more.ts"
        ts2.write_bytes(b"x")
        assert app.route_dropped_paths([str(ts_dir)]) == "video"
        assert app._current_tab_key() == "video"
        assert app._panels["video"]._ts_files == [ts, ts2]

        # busy panel shows in the status bar + tab title
        up = app._panels["compress"]
        up._busy = True
        up.progress_text_var.set("[1/1] 37%")
        assert any("视频压缩" in j for j in app._running_jobs())
        app._refresh_jobs_indicator()
        assert "●" in app._notebook.tab(app._tab_frames["compress"], "text")
        up._busy = False

        app.open_settings()
        app.update()
        assert app._settings_win is not None and app._settings_win.winfo_exists()
        app._settings_win.destroy()
    finally:
        app._on_app_close()
    geom, _zoomed = main.get_ui_window_config()
    assert main.parse_geometry(geom) is not None


def test_tts_engine_and_indextts_root_config(cfg):
    assert main.get_tts_engine_config() == "indextts2"
    assert main.set_tts_engine_config("cosyvoice2") == "cosyvoice2"
    assert main.get_tts_engine_config() == "cosyvoice2"
    assert main.set_tts_engine_config("nonsense") == "indextts2"
    assert main.get_indextts_root_config() == main.DEFAULT_INDEXTTS_ROOT
    root = cfg / "itts"
    assert main.set_indextts_root_config(root) == root
    assert main.get_indextts_root_config() == root


@pytest.mark.skipif(not _can_open_display(), reason="needs a display for Tk")
def test_tts_panel_voice_library_and_engine_switch(cfg, monkeypatch):
    from tkinter import messagebox
    import novel_tts as nt

    for name in ("askyesno", "showinfo", "showwarning", "showerror"):
        monkeypatch.setattr(messagebox, name, lambda *a, **k: False)
    monkeypatch.setattr(main, "migrate_video_cookies_store", lambda *a, **k: [])
    monkeypatch.setattr(main, "list_ollama_models_for_ui", lambda: [])
    root = cfg / "itts"
    vdir = root / "samples" / "voices"
    vdir.mkdir(parents=True)
    for n in ("御姐音1", "轻声少女音", "蜘蛛女"):
        (vdir / f"{n}_prompt.wav").write_bytes(b"RIFF" + b"\0" * 60)
    main.set_indextts_root_config(root)
    main.set_ui_last_tab_config("tts")
    app = main.App()
    try:
        app.withdraw()
        app.update()
        p = app._panels["tts"]
        assert p._engine == "indextts2"
        assert [v["name"] for v in p._voices][0] == "御姐音1"
        assert (vdir / "voices.json").is_file()
        script = nt.script_from_parts(
            "夜深了。「走吧。」",
            [
                {"type": "narration", "speaker": "旁白", "text": "夜深了。"},
                {"type": "dialogue", "speaker": "女孩", "text": "「走吧。」"},
            ],
            title="测试",
            characters=[{"id": "女孩", "gender": "女", "age": "年轻"}],
        )
        p._apply_script(script, "夜深了。「走吧。」")
        app.update()
        labels = [r["var"].get() for r in p._role_rows]
        assert labels[0].startswith("御姐音1 — 成熟御姐女声")
        assert labels[1] == nt.voice_choice_label(p._voices[1])  # first other female voice
        picked = p._voices[2]["name"]
        p._role_rows[1]["var"].set(nt.voice_choice_label(p._voices[2]))
        prepared = p._prepared_script()
        assert prepared["engine"] == "indextts2"
        assert prepared["role_voices"]["角色1"] == picked
        assert {s["voice"] for s in prepared["segments"] if s["speaker"] == "角色1"} == {picked}
        # switch to CosyVoice → preset dropdowns; back → user pick kept
        p.engine_var.set(nt.ENGINE_LABELS["cosyvoice2"])
        p._on_engine_selected()
        app.update()
        assert main.get_tts_engine_config() == "cosyvoice2"
        assert "—" in p._role_rows[0]["var"].get()
        assert p._prepared_script()["engine"] == "cosyvoice2"
        p.engine_var.set(nt.ENGINE_LABELS["indextts2"])
        p._on_engine_selected()
        app.update()
        assert p._role_rows[1]["var"].get().startswith(picked)
        # a new clip shows up after refresh
        (vdir / "新声音_prompt.wav").write_bytes(b"RIFF" + b"\0" * 60)
        p._refresh_voices()
        app.update()
        assert "新声音" in [v["name"] for v in p._voices]
    finally:
        app._on_app_close()


@pytest.mark.skipif(not _can_open_display(), reason="needs a display for Tk")
def test_tts_analysis_stops_for_voice_assignment(cfg, monkeypatch):
    from tkinter import messagebox
    import novel_tts as nt

    for name in ("askyesno", "showinfo", "showwarning", "showerror"):
        monkeypatch.setattr(messagebox, name, lambda *a, **k: False)
    monkeypatch.setattr(main, "migrate_video_cookies_store", lambda *a, **k: [])
    monkeypatch.setattr(main, "list_ollama_models_for_ui", lambda: [])
    main.set_ui_last_tab_config("tts")
    app = main.App()
    try:
        app.withdraw()
        app.update()
        p = app._panels["tts"]
        assert not hasattr(p, "_start_oneclick")
        assert str(p._synth_btn.cget("text")) == "开始生成"
        assert str(p._synth_btn.cget("state")) == "disabled"
        calls = []
        monkeypatch.setattr(p, "_run_synth", lambda: calls.append(1))
        text = "夜深了。「走吧。」"
        p._set_text(text)
        script = nt.script_from_parts(
            text,
            [
                {"type": "narration", "speaker": "旁白", "text": "夜深了。"},
                {"type": "dialogue", "speaker": "女孩", "text": "「走吧。」"},
            ],
            title="测试",
            characters=[{"id": "女孩", "gender": "女", "age": "年轻"}],
        )
        p._set_busy(True, "analyze")
        p._handle_event(("analyzed", script, text))
        app.update()
        assert calls == []  # never auto-starts synthesis
        assert p._busy is False
        assert "开始生成" in p.progress_text_var.get()
        assert str(p._synth_btn.cget("state")) == "normal"
        assert p._role_rows  # role table shown with pre-filled voices
        assert all(r["var"].get() for r in p._role_rows)
        p._start_synth()
        assert calls == [1]
        # text edited after analysis → asks first (declined here)
        p._set_text(text + "又下雨了。")
        p._start_synth()
        assert calls == [1]
    finally:
        app._on_app_close()
