# -*- coding: utf-8 -*-
"""Unit tests for novel TTS parsing / post-processing (no GPU, no Ollama)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import novel_tts as nt  # noqa: E402


RAIN = """饱受旱灾折磨的世界向女神大人祈雨的故事


「这干旱要持续到什么时候啊…」

「这样下去庄稼长不出来…我们全都会饿死的啊…」

某个世界的某个国家。

「看来只能举行祈雨仪式了！」

「可、可是传说那是禁忌…」

『…既然你们都这么诚心请求了，那就没办法了呢。』

「！？」

「刚、刚才的声音是！？」

『所以？你们是为了祈雨才呼唤我的，没错吧？』

『刚才还在跟人舌吻，所以可能会有点黏糊糊的…哎，算啦。』

「…？」

『那么，要来咯～嗯，唔呣唔呣…』

『嗯啊…呵呵❤整个大陆都变得黏糊糊的了…不过这样一来水分应该够了吧♡』


☆　☆　☆


『欸，怎么样？我扮演“女神大人”的风范♪』

『超级色哦…不过刚才那些，有一半左右都是我的口水吧？』

『啊哈，好像是呢❤那下次我们两个人一边亲亲，一边去弄坏别的世界吧❤❤』

『你那“回应祈雨”的借口去哪了？』

『诶嘿❤』

『…真拿你没办法。看在你可爱的份上就原谅你啦。啾❤』

『啾～❤』

完
"""


def _qwen_like_rain_segments():
    """Simulate a slightly messy Qwen output for the rain excerpt, with real names."""
    return [
        {"type": "narration", "speaker": "旁白", "text": "饱受旱灾折磨的世界向女神大人祈雨的故事", "emotion": ""},
        {"type": "dialogue", "speaker": "老村长", "text": "「这干旱要持续到什么时候啊…」", "emotion": "焦虑"},
        {"type": "dialogue", "speaker": "农妇", "text": "「这样下去庄稼长不出来…我们全都会饿死的啊…」", "emotion": "绝望"},
        {"type": "narration", "speaker": "旁白", "text": "某个世界的某个国家。", "emotion": ""},
        {"type": "dialogue", "speaker": "小伙子", "text": "「看来只能举行祈雨仪式了！」", "emotion": "坚定"},
        {"type": "dialogue", "speaker": "农妇", "text": "「可、可是传说那是禁忌…」", "emotion": "恐惧"},
        {"type": "dialogue", "speaker": "小伙子", "text": "「刚、刚才的声音是！？」", "emotion": "疑惑"},
        {"type": "dialogue", "speaker": "群众", "text": "「！？」", "emotion": "惊讶"},
        {"type": "dialogue", "speaker": "女神大人", "text": "『…既然你们都这么诚心请求了，那就没办法了呢。』", "emotion": "宠溺"},
        {"type": "dialogue", "speaker": "女神大人", "text": "『所以？你们是为了祈雨才呼唤我的，没错吧？』", "emotion": "从容"},
        {"type": "dialogue", "speaker": "女神大人", "text": "『刚才还在跟人舌吻，所以可能会有点黏糊糊的…哎，算啦。』", "emotion": "俏皮"},
        {"type": "dialogue", "speaker": "群众", "text": "「…？」", "emotion": "疑惑"},
        {"type": "dialogue", "speaker": "女神大人", "text": "『那么，要来咯～嗯，唔呣唔呣…』", "emotion": "挑逗"},
        {"type": "dialogue", "speaker": "女神大人", "text": "『嗯啊…呵呵❤整个大陆都变得黏糊糊的了…不过这样一来水分应该够了吧♡』", "emotion": "满足"},
        {"type": "narration", "speaker": "旁白", "text": "☆　☆　☆", "emotion": ""},
        {"type": "dialogue", "speaker": "女神大人", "text": "『欸，怎么样？我扮演“女神大人”的风范♪』", "emotion": "俏皮"},
        {"type": "dialogue", "speaker": "搭档", "text": "『超级色哦…不过刚才那些，有一半左右都是我的口水吧？』", "emotion": "嗔怪"},
        {"type": "dialogue", "speaker": "女神大人", "text": "『啊哈，好像是呢❤那下次我们两个人一边亲亲，一边去弄坏别的世界吧❤❤』", "emotion": "挑逗"},
        {"type": "dialogue", "speaker": "搭档", "text": "『你那“回应祈雨”的借口去哪了？』", "emotion": "疑惑"},
        {"type": "dialogue", "speaker": "女神大人", "text": "『诶嘿❤』", "emotion": "俏皮"},
        {"type": "dialogue", "speaker": "搭档", "text": "『…真拿你没办法。看在你可爱的份上就原谅你啦。啾❤』", "emotion": "宠溺"},
        {"type": "dialogue", "speaker": "女神大人", "text": "『啾～❤』", "emotion": "亲昵"},
        {"type": "narration", "speaker": "旁白", "text": "完", "emotion": ""},
        {"type": "dialogue", "speaker": "群众", "text": "「快通知居民逃跑…」", "emotion": "恐惧"},
        {"type": "dialogue", "speaker": "群众", "text": "「怎么可能来得及啊…！！」", "emotion": "恐惧"},
        {"type": "dialogue", "speaker": "群众", "text": "「难道我们注定要灭亡吗…」", "emotion": "绝望"},
    ]


def test_title_from_text():
    assert nt.title_from_text(RAIN).startswith("饱受旱灾")
    assert nt.title_from_text("\n\n完\n") == "未命名"
    assert nt.title_from_text("") == "未命名"
    long_line = "伴随着恶梦般的声音，天花板整体被光芒包围。"
    title = nt.title_from_text(long_line)
    assert title == "伴随着恶梦般的声音"
    assert len(title) <= 20
    assert "，" not in title
    # already short
    assert nt.title_from_text("短标题") == "短标题"
    # no mid-punctuation: hard trim and strip trailing punct
    long = "这是一段没有逗号的超长标题文字还在继续往后写"
    trimmed = nt.title_from_text(long)
    assert len(trimmed) <= 20
    assert trimmed.startswith("这是一段没有逗号")
    # Windows-illegal characters are handled by safe_filename, not the title itself
    assert ":" not in nt.safe_filename(nt.title_from_text("章节: 禁忌仪式？"))


def test_safe_filename_strips_invalid():
    assert ":" not in nt.safe_filename("A:B/C*|?<>")
    assert "?" not in nt.safe_filename("A:B/C*|?<>")
    assert nt.safe_filename("   ") == "untitled"
    assert nt.safe_filename("好  故事") == "好 故事"
    assert nt.safe_filename("hello.") == "hello"


def test_read_text_file_utf8_and_gbk(tmp_path):
    p = tmp_path / "a.txt"
    p.write_text("你好", encoding="utf-8")
    assert nt.read_text_file(p) == "你好"
    g = tmp_path / "b.txt"
    g.write_bytes("你好世界".encode("gbk"))
    assert nt.read_text_file(g) == "你好世界"
    bom = tmp_path / "c.txt"
    bom.write_bytes(b"\xef\xbb\xbf" + "标题".encode("utf-8"))
    assert nt.read_text_file(bom) == "标题"


def test_chunk_text_splits_chapters_and_long_paragraphs():
    short_pair = "前言一段。\n\n☆　☆　☆\n\n后记一段。"
    assert nt.chunk_text_for_qwen(short_pair, max_chars=200) == [short_pair.strip()]

    pre = "前言一段。" * 8
    post = "后记一段。" * 8
    text = pre + "\n\n☆　☆　☆\n\n" + post
    chunks = nt.chunk_text_for_qwen(text, max_chars=40)
    assert len(chunks) >= 2
    assert any("前言" in c for c in chunks)
    assert any("后记" in c or "☆" in c for c in chunks)

    long = "第1章\n\n" + ("啊。" * 200) + "\n\n第2章\n\n" + ("哦。" * 200)
    parts = nt.chunk_text_for_qwen(long, max_chars=80)
    assert len(parts) >= 2
    assert all(len(p) <= 80 + 40 for p in parts)
    short = "很短的文章。"
    assert nt.chunk_text_for_qwen(short) == [short]


def test_tts_text_strips_emoji_quotes_and_gasps():
    assert nt.tts_text("『嗯啊…呵呵❤整个大陆♡』") == "嗯啊…呵呵整个大陆"
    assert "♪" not in nt.tts_text("『欸，怎么样？风范♪』")
    assert nt.tts_text("「！？」") == "啊？"
    assert nt.tts_text("「…？」") == "嗯？"
    assert nt.tts_text("某个世界的某个国家。", typ="narration") == "某个世界的某个国家。"


def test_has_speakable_text_keeps_interjections_skips_ellipsis():
    assert nt.has_speakable_text("嘿——……")
    assert nt.has_speakable_text("「嘿——……」")
    assert nt.has_speakable_text("好可爱呢")
    assert not nt.has_speakable_text("………")
    assert not nt.has_speakable_text("「………♡」")
    assert not nt.has_speakable_text("——…")
    assert not nt.has_speakable_text("♪♡…")
    # gasp map turns ！？ into 啊？, which is speakable after tts_text
    assert nt.has_speakable_text(nt.tts_text("「！？」"))
    assert not nt.has_speakable_text(nt.tts_text("「………♡」"))


def test_quote_kind_and_scene_break():
    assert nt.quote_kind("「你好」") == "corner"
    assert nt.quote_kind("『你好』") == "book"
    assert nt.quote_kind("某个国家。") is None
    assert nt.is_scene_break("☆　☆　☆")
    assert nt.is_scene_break("第12章")
    assert not nt.is_scene_break("某个世界的某个国家。")
    assert nt.is_choral_or_gasp("「！？」")
    assert not nt.is_choral_or_gasp("「快通知居民逃跑…」")


def test_preset_choice_label_includes_description():
    label = nt.preset_choice_label("female_mature")
    assert label.startswith("御姐女声")
    assert "—" in label
    assert "慵懒" in label or "调侃" in label
    # legacy id
    assert "御姐" in nt.preset_choice_label("goddess")
    assert "浑厚" in nt.preset_choice_label("male_deep") or "沉稳" in nt.preset_choice_label("male_deep")


def test_normalize_and_migrate_legacy_presets():
    assert nt.normalize_preset_id("goddess") == "female_mature"
    assert nt.normalize_preset_id("partner") == "female_lively"
    assert nt.normalize_preset_id("narrator") == "narrator_storyteller"
    assert nt.normalize_preset_id("villager_elder") == "male_elder"
    assert nt.normalize_preset_id("villager_youth") == "male_young"
    assert nt.normalize_preset_id("villager_woman") == "female_gentle"
    assert nt.normalize_preset_id("female_cool") == "female_cool"
    assert nt.normalize_preset_id("") == "narrator_storyteller"
    refs = nt.migrate_preset_refs({
        "goddess": "D:/a.wav",
        "narrator": "",
        "female_mature": "D:/new.wav",
        "villager_youth": "D:/b.wav",
    })
    assert refs == {"female_mature": "D:/new.wav", "male_young": "D:/b.wav"}


def test_suggest_preset_by_gender_age_and_is_stable():
    already = {}
    assert nt.suggest_preset("旁白", already=already) == "narrator_storyteller"
    already["旁白"] = "narrator_storyteller"
    assert nt.suggest_preset("女神大人", gender="女", age="成熟", already=already) == "female_mature"
    already["女神大人"] = "female_mature"
    assert nt.suggest_preset("搭档", gender="女", age="年轻", personality="俏皮", already=already) == "female_lively"
    already["搭档"] = "female_lively"
    assert nt.suggest_preset("老村长", gender="男", age="年长", already=already) == "male_elder"
    assert nt.suggest_preset("小伙子", gender="男", age="青年", already=already) == "male_young"
    assert nt.suggest_preset("高中生少年", gender="男", age="少年", already=already) == "male_boy"
    assert nt.suggest_preset("女大学生", gender="女", age="青年", personality="兴致勃勃", already=already) in {
        "female_lively", "female_gentle", "female_cool"
    }
    assert nt.suggest_preset("清冷的少女", gender="女", age="少女", personality="清冷", already=already) == "female_cool"
    assert nt.suggest_preset("人群", already=already) == "crowd"
    assert nt.suggest_preset("小孩", gender="女", age="孩童", already=already) == "child"
    already["老村长"] = "male_elder"
    assert nt.suggest_preset("老村长", gender="女", already=already) == "male_elder"


def test_postprocess_numbers_roles_in_first_appearance_order():
    chars = [
        {"id": "旁白", "gender": "中性"},
        {"id": "女神大人", "gender": "女", "age": "成熟", "personality": "御姐"},
        {"id": "搭档", "gender": "女", "age": "年轻", "personality": "俏皮"},
        {"id": "老村长", "gender": "男", "age": "年长"},
        {"id": "农妇", "gender": "女", "age": "青年"},
        {"id": "小伙子", "gender": "男", "age": "青年"},
    ]
    extra = {c["id"]: c for c in chars}
    presets = nt.map_roles_to_presets(chars)
    remapped = {}
    segs, notes = nt.postprocess_segments(
        _qwen_like_rain_segments(), role_presets=presets, character_meta=extra, out_meta=remapped
    )

    # Speakers become 旁白 / 角色N / 群众 — never raw names or legacy ids.
    speakers = {s["speaker"] for s in segs if not nt.is_scene_break(s["text"])}
    assert "旁白" in speakers
    assert "角色1" in speakers
    assert "女神大人" not in speakers
    assert "老村长" not in speakers
    assert "goddess" not in speakers
    assert not any(str(s).startswith("villager_") for s in speakers)

    # First-appearance order from the fixture: 老村长, 农妇, 小伙子, 女神大人, 搭档.
    firsts = []
    seen = set()
    for s in segs:
        sp = s["speaker"]
        if sp in {"旁白", "群众"} or nt.is_scene_break(s["text"]):
            continue
        if sp not in seen:
            seen.add(sp)
            firsts.append((sp, s["preset"], s["text"]))
    assert [sp for sp, _, _ in firsts] == ["角色1", "角色2", "角色3", "角色4", "角色5"]
    by_id = {sp: preset for sp, preset, _ in firsts}
    assert by_id["角色1"] == "male_elder"       # 老村长 / 年长
    assert by_id["角色2"] in {"female_lively", "female_gentle"}  # 农妇 / 青年女
    assert by_id["角色3"] == "male_young"       # 小伙子
    assert by_id["角色4"] == "female_mature"    # 女神大人 / 成熟御姐
    assert by_id["角色5"] == "female_lively"    # 搭档 / 年轻俏皮

    grant = next(s for s in segs if "诚心请求" in s["text"])
    assert grant["speaker"] == "角色4"
    assert grant["preset"] == "female_mature"

    partner = next(s for s in segs if "真拿你没办法" in s["text"])
    assert partner["speaker"] == "角色5"
    assert partner["preset"] == "female_lively"

    # gasps stay on 群众 / crowd
    for s in segs:
        if nt.is_choral_or_gasp(s["text"]) and nt.quote_kind(s["text"]) == "corner":
            assert s["preset"] == "crowd", s
            assert s["speaker"] == "群众"

    # emoji stripped for TTS, 拟声 retained
    gooey = next(s for s in segs if "水分应该够了" in s["text"])
    assert "❤" in gooey["text"] and "♡" in gooey["text"]
    assert "❤" not in gooey["tts_text"] and "♡" not in gooey["tts_text"]
    assert "嗯啊" in gooey["tts_text"]

    # Distinct 群众 sentences stay 群众 (one crowd voice), not 路人_N.
    crowd_lines = [s for s in segs if "快通知居民" in s["text"] or "来得及" in s["text"] or "注定要灭亡" in s["text"]]
    assert len(crowd_lines) == 3
    assert all(s["speaker"] == "群众" and s["preset"] == "crowd" for s in crowd_lines)

    br = next(s for s in segs if nt.is_scene_break(s["text"]))
    assert br["tts_text"] == ""
    assert br["type"] == "narration"
    assert br["speaker"] == "旁白"

    end = next(s for s in segs if s["text"].strip() == "完")
    assert end["preset"] == "narrator_storyteller"
    assert end["speaker"] == "旁白"
    assert end["emotion"] == "收束"

    table = nt.build_character_table(segs, presets=presets, extra_meta=remapped)
    ids = [r["id"] for r in table]
    assert ids[0] == "旁白"
    assert "角色1" in ids and "角色4" in ids
    row4 = next(r for r in table if r["id"] == "角色4")
    assert row4["display_name"] == "角色4（女，成熟）"
    assert "诚心请求" in row4["first_line"] or "没办法" in (next(r for r in table if r["id"] == "角色5")["first_line"])
    assert "—" in row4["preset_label"] and "御姐" in row4["preset_label"]
    assert all(r["preset"] in nt.VOICE_PRESETS for r in table)


def test_postprocess_ellipsis_becomes_silence_keeps_short_interjections():
    segs, _ = nt.postprocess_segments([
        {"type": "dialogue", "speaker": "女大学生", "text": "「嘿——……」", "emotion": "兴致勃勃"},
        {"type": "dialogue", "speaker": "女大学生", "text": "「………♡」", "emotion": "享受"},
        {"type": "dialogue", "speaker": "女大学生", "text": "「………」", "emotion": "平静"},
        {"type": "narration", "speaker": "旁白", "text": "伴随着绝望感。", "emotion": "绝望"},
    ], role_presets={"女大学生": "female_lively", "旁白": "narrator_storyteller"})
    interjection = next(s for s in segs if "嘿" in s["text"])
    assert interjection["tts_text"] == "嘿——……"
    assert not interjection.get("silence_s")

    silent = [s for s in segs if "………" in s["text"]]
    assert len(silent) == 2
    for s in silent:
        assert s["tts_text"] == ""
        assert s["silence_s"] == pytest.approx(0.6)

    # pending_segments must skip silence-only and still include the interjection
    pending = nt.pending_segments(segs, Path("/tmp/does-not-exist-segments"))
    texts = [s["tts_text"] for s in pending]
    assert "嘿——……" in texts
    assert "伴随着绝望感。" in texts
    assert all(t.strip() for t in texts)


def test_apply_role_presets_respects_user_edits_and_legacy_ids():
    segs = [
        {"id": 1, "type": "dialogue", "speaker": "林姐", "text": "『过来。』", "preset": "female_mature", "tts_text": "过来。"},
        {"id": 2, "type": "dialogue", "speaker": "小妹", "text": "『好呀。』", "preset": "female_lively", "tts_text": "好呀。"},
    ]
    out = nt.apply_role_presets(segs, {"林姐": "female_lively", "小妹": "villager_woman"})
    assert out[0]["preset"] == "female_lively"
    assert out[1]["preset"] == "female_gentle"
    assert segs[0]["preset"] == "female_mature"


def test_pending_segments_skips_existing_and_breaks(tmp_path):
    segs = [
        {"id": 1, "text": "☆　☆　☆", "type": "narration", "tts_text": ""},
        {"id": 2, "text": "「你好」", "type": "dialogue", "tts_text": "你好"},
        {"id": 3, "text": "「再见」", "type": "dialogue", "tts_text": "再见"},
        {"id": 4, "text": "「………」", "type": "dialogue", "tts_text": "", "silence_s": 0.6},
    ]
    d = tmp_path / "segments"
    d.mkdir()
    (d / "0002.wav").write_bytes(b"RIFF" + b"\x00" * 60)
    pending = nt.pending_segments(segs, d)
    assert [s["id"] for s in pending] == [3]


def test_output_paths_and_build_instruct():
    paths = nt.output_paths(Path("D:/out"), "我的故事")
    assert paths["mp3"].name == "我的故事.mp3"
    assert paths["script"].name == "script.json"
    inst = nt.build_instruct("female_mature", "挑逗")
    assert "御姐" in inst
    assert "轻佻" in inst
    assert inst.endswith("<|endofprompt|>")
    # legacy id still builds the same 御姐 instruct
    assert "御姐" in nt.build_instruct("goddess", "挑逗")
    assert nt.build_instruct("narrator_storyteller", "平静").endswith("<|endofprompt|>")
    assert nt.build_instruct("narrator", "平静").endswith("<|endofprompt|>")


def test_script_from_parts_roundtrip():
    script = nt.script_from_parts(
        RAIN,
        _qwen_like_rain_segments(),
        title=None,
        characters=[
            {"id": "女神大人", "gender": "女", "age": "成熟", "personality": "御姐"},
            {"id": "搭档", "gender": "女", "age": "年轻", "personality": "俏皮"},
        ],
        model_used="qwen2.5:14b",
    )
    assert script["title"].startswith("饱受旱灾")
    assert len(script["title"]) <= 20
    assert script["segments"]
    assert script["role_presets"]
    assert "goddess" not in script["role_presets"]
    assert "女神大人" not in script["role_presets"]
    # 女神大人 is the 4th speaking role in the fixture
    assert script["role_presets"].get("角色4") == "female_mature"
    row = next(r for r in script["characters"] if r["id"] == "角色4")
    assert "（女" in row["display_name"]
    assert "—" in row["preset_label"]
    json.dumps(script, ensure_ascii=False)
    ids = [s["id"] for s in script["segments"]]
    assert ids == list(range(1, len(ids) + 1))


# ---------------------------------------------------------------------------
# IndexTTS2 voice library / engine config
# ---------------------------------------------------------------------------


def _touch_wav(path):
    path.write_bytes(b"RIFF" + b"\0" * 60)
    return path


def test_normalize_engine_defaults_to_indextts2():
    assert nt.normalize_engine(None) == nt.ENGINE_INDEXTTS2
    assert nt.normalize_engine("") == nt.ENGINE_INDEXTTS2
    assert nt.normalize_engine("cosyvoice2") == nt.ENGINE_COSYVOICE2
    assert nt.normalize_engine("CosyVoice") == nt.ENGINE_COSYVOICE2
    assert nt.normalize_engine("IndexTTS") == nt.ENGINE_INDEXTTS2
    assert nt.normalize_engine("bogus") == nt.ENGINE_INDEXTTS2
    assert set(nt.ENGINE_LABELS) == {nt.ENGINE_INDEXTTS2, nt.ENGINE_COSYVOICE2}


def test_discover_voices_lists_prompt_wavs_with_descriptions(tmp_path):
    vdir = tmp_path / "voices"
    vdir.mkdir()
    for name in ("御姐音1", "轻声少女音", "新声音"):
        _touch_wav(vdir / f"{name}_prompt.wav")
    (vdir / "御姐音1.mp3").write_bytes(b"x")  # source next to its prompt: ignored
    (vdir / "notes.txt").write_text("x", encoding="utf-8")
    path = nt.ensure_voices_json(vdir)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["御姐音1"]["description"] == "成熟御姐女声"
    assert "新声音" not in data  # no invented description for unknown clips
    voices = nt.discover_voices(vdir)
    names = [v["name"] for v in voices]
    assert names[0] == "御姐音1"  # default narrator first
    assert set(names) == {"御姐音1", "轻声少女音", "新声音"}
    by = {v["name"]: v for v in voices}
    assert by["轻声少女音"]["description"] == "轻柔少女声"
    assert by["新声音"]["description"] == ""
    assert nt.voice_choice_label(by["御姐音1"]) == "御姐音1 — 成熟御姐女声"
    assert nt.voice_choice_label(by["新声音"]) == "新声音"


def test_voices_json_user_edits_win_and_are_not_overwritten(tmp_path):
    vdir = tmp_path / "voices"
    vdir.mkdir()
    _touch_wav(vdir / "御姐音1_prompt.wav")
    _touch_wav(vdir / "大叔_prompt.wav")
    (vdir / "voices.json").write_text(
        json.dumps({"御姐音1": "我自己的描述", "大叔": {"description": "低沉男声", "gender": "男"}},
                   ensure_ascii=False),
        encoding="utf-8",
    )
    nt.ensure_voices_json(vdir)
    assert json.loads((vdir / "voices.json").read_text(encoding="utf-8"))["御姐音1"] == "我自己的描述"
    by = {v["name"]: v for v in nt.discover_voices(vdir)}
    assert by["御姐音1"]["description"] == "我自己的描述"
    assert by["大叔"]["gender"] == "男"


def test_broken_voices_json_falls_back_to_seed(tmp_path):
    vdir = tmp_path / "voices"
    vdir.mkdir()
    _touch_wav(vdir / "蜘蛛女_prompt.wav")
    (vdir / "voices.json").write_text("{not json", encoding="utf-8")
    by = {v["name"]: v for v in nt.discover_voices(vdir)}
    assert "蜘蛛女" in by["蜘蛛女"]["description"]
    assert nt.discover_voices(tmp_path / "missing") == []


def test_untrimmed_voice_sources_and_clip_start(tmp_path):
    vdir = tmp_path / "voices"
    vdir.mkdir()
    (vdir / "已截.mp3").write_bytes(b"x")
    _touch_wav(vdir / "已截_prompt.wav")
    (vdir / "新的.mp4").write_bytes(b"x")
    (vdir / "新的2.wav").write_bytes(b"x")
    (vdir / "readme.txt").write_text("x", encoding="utf-8")
    names = [p.name for p in nt.untrimmed_voice_sources(vdir)]
    assert names == ["新的.mp4", "新的2.wav"]
    assert nt.prompt_clip_start(10) == 0.0
    assert nt.prompt_clip_start(20) == 2.0
    assert nt.prompt_clip_start(120) == 30.0
    s = nt.prompt_clip_start(700)
    assert 0 < s <= 700 - nt.PROMPT_CLIP_SECONDS


def _voices(*specs):
    return [{"name": n, "path": f"/v/{n}_prompt.wav", "description": "", "gender": g} for n, g in specs]


def test_default_role_voices_narrator_female_cycle_and_male_fallback():
    voices = _voices(("御姐音1", "女"), ("轻声少女音", "女"), ("蜘蛛女", "女"))
    chars = [
        {"id": "旁白", "preset": "narrator_storyteller"},
        {"id": "角色1", "gender": "女", "preset": "female_mature"},
        {"id": "角色2", "gender": "女", "preset": "female_lively"},
        {"id": "角色3", "gender": "女"},
        {"id": "角色4", "gender": "男", "preset": "male_young"},
    ]
    m = nt.default_role_voices(chars, voices)
    assert m["旁白"] == "御姐音1"
    assert m["角色1"] == "轻声少女音"
    assert m["角色2"] == "蜘蛛女"
    assert m["角色3"] == "轻声少女音"  # cycles
    assert m["角色4"] == "御姐音1"  # no male voice → narrator, user picks
    # user edits are kept; stale names are dropped
    m2 = nt.default_role_voices(chars, voices, keep={"角色1": "蜘蛛女", "角色2": "已删除"})
    assert m2["角色1"] == "蜘蛛女" and m2["角色2"] == "轻声少女音"
    # a voice marked 男 in voices.json is used for male roles
    m3 = nt.default_role_voices(chars, voices + _voices(("大叔", "男")))
    assert m3["角色4"] == "大叔"
    assert nt.default_role_voices(chars, []) == {}


def test_apply_role_voices_and_resolve_path():
    segs = [
        {"id": 0, "speaker": "旁白", "tts_text": "a"},
        {"id": 1, "speaker": "角色1", "tts_text": "b"},
        {"id": 2, "speaker": "角色9", "tts_text": "c"},
    ]
    out = nt.apply_role_voices(segs, {"旁白": "御姐音1", "角色1": "蜘蛛女"})
    assert [s["voice"] for s in out] == ["御姐音1", "蜘蛛女", "御姐音1"]
    assert "voice" not in segs[0]  # input untouched
    paths = {"御姐音1": "/a.wav", "蜘蛛女": "/b.wav"}
    assert nt.resolve_voice_path("蜘蛛女", paths) == "/b.wav"
    assert nt.resolve_voice_path("没有", paths, "御姐音1") == "/a.wav"
    assert nt.resolve_voice_path("没有", paths, "也没有") in {"/a.wav", "/b.wav"}


def test_segment_signatures_redo_changed_voices(tmp_path):
    segdir = tmp_path / "segments"
    segdir.mkdir()
    segs = [{"id": 0, "tts_text": "你好", "voice": "A"}, {"id": 1, "tts_text": "再见", "voice": "A"}]
    sig = {str(s["id"]): nt.segment_signature("indextts2", s, s["voice"]) for s in segs}
    for s in segs:
        nt.segment_wav_path(segdir, s).write_bytes(b"R" * 100)
        nt.save_segment_signature(segdir, s["id"], sig[str(s["id"])])
    assert nt.invalidate_changed_segments(segs, segdir, sig) == 0
    changed = dict(sig)
    changed["1"] = nt.segment_signature("indextts2", segs[1], "B")
    assert changed["1"] != sig["1"]
    assert nt.segment_signature("cosyvoice2", segs[1], "A") != sig["1"]
    assert nt.invalidate_changed_segments(segs, segdir, changed) == 1
    assert nt.segment_wav_path(segdir, segs[0]).is_file()
    assert not nt.segment_wav_path(segdir, segs[1]).is_file()
    assert [s["id"] for s in nt.pending_segments(segs, segdir)] == [1]


def test_indextts_python_and_voice_dir(tmp_path):
    with pytest.raises(FileNotFoundError):
        nt.indextts_python(tmp_path)
    py = tmp_path / ".venv" / "bin" / "python"
    py.parent.mkdir(parents=True)
    py.write_text("", encoding="utf-8")
    assert nt.indextts_python(tmp_path) == py
    assert nt.indextts_voices_dir(tmp_path) == tmp_path / "samples" / "voices"


def test_ollama_unload_all_without_server_is_quiet():
    assert nt.ollama_unload_all("http://127.0.0.1:9") == []
