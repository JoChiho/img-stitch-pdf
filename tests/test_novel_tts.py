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
    """Simulate a slightly messy Qwen output for the rain excerpt."""
    return [
        {"type": "narration", "speaker": "narrator", "text": "饱受旱灾折磨的世界向女神大人祈雨的故事", "emotion": ""},
        {"type": "dialogue", "speaker": "villager_elder", "text": "「这干旱要持续到什么时候啊…」", "emotion": "焦虑"},
        {"type": "dialogue", "speaker": "villager_woman", "text": "「这样下去庄稼长不出来…我们全都会饿死的啊…」", "emotion": "绝望"},
        {"type": "narration", "speaker": "narrator", "text": "某个世界的某个国家。", "emotion": ""},
        {"type": "dialogue", "speaker": "villager_youth", "text": "「看来只能举行祈雨仪式了！」", "emotion": "坚定"},
        {"type": "dialogue", "speaker": "villager_woman", "text": "「可、可是传说那是禁忌…」", "emotion": "恐惧"},
        # Intentionally wrong: human quotes tagged as goddess
        {"type": "dialogue", "speaker": "goddess", "text": "「刚、刚才的声音是！？」", "emotion": "疑惑"},
        {"type": "dialogue", "speaker": "crowd", "text": "「！？」", "emotion": "惊讶"},
        {"type": "dialogue", "speaker": "goddess", "text": "『…既然你们都这么诚心请求了，那就没办法了呢。』", "emotion": "宠溺"},
        {"type": "dialogue", "speaker": "goddess", "text": "『所以？你们是为了祈雨才呼唤我的，没错吧？』", "emotion": "从容"},
        {"type": "dialogue", "speaker": "goddess", "text": "『刚才还在跟人舌吻，所以可能会有点黏糊糊的…哎，算啦。』", "emotion": "俏皮"},
        {"type": "dialogue", "speaker": "crowd", "text": "「…？」", "emotion": "疑惑"},
        {"type": "dialogue", "speaker": "goddess", "text": "『那么，要来咯～嗯，唔呣唔呣…』", "emotion": "挑逗"},
        {"type": "dialogue", "speaker": "goddess", "text": "『嗯啊…呵呵❤整个大陆都变得黏糊糊的了…不过这样一来水分应该够了吧♡』", "emotion": "满足"},
        {"type": "narration", "speaker": "narrator", "text": "☆　☆　☆", "emotion": ""},
        # Epilogue: Qwen marks everyone as goddess
        {"type": "dialogue", "speaker": "goddess", "text": "『欸，怎么样？我扮演“女神大人”的风范♪』", "emotion": "俏皮"},
        {"type": "dialogue", "speaker": "goddess", "text": "『超级色哦…不过刚才那些，有一半左右都是我的口水吧？』", "emotion": "嗔怪"},
        {"type": "dialogue", "speaker": "goddess", "text": "『啊哈，好像是呢❤那下次我们两个人一边亲亲，一边去弄坏别的世界吧❤❤』", "emotion": "挑逗"},
        {"type": "dialogue", "speaker": "goddess", "text": "『你那“回应祈雨”的借口去哪了？』", "emotion": "疑惑"},
        {"type": "dialogue", "speaker": "goddess", "text": "『诶嘿❤』", "emotion": "俏皮"},
        {"type": "dialogue", "speaker": "goddess", "text": "『…真拿你没办法。看在你可爱的份上就原谅你啦。啾❤』", "emotion": "宠溺"},
        {"type": "dialogue", "speaker": "goddess", "text": "『啾～❤』", "emotion": "亲昵"},
        {"type": "narration", "speaker": "narrator", "text": "完", "emotion": ""},
        # Individual line dumped on crowd (should be rotated)
        {"type": "dialogue", "speaker": "crowd", "text": "「快通知居民逃跑…」", "emotion": "恐惧"},
        {"type": "dialogue", "speaker": "crowd", "text": "「怎么可能来得及啊…！！」", "emotion": "恐惧"},
        {"type": "dialogue", "speaker": "crowd", "text": "「难道我们注定要灭亡吗…」", "emotion": "绝望"},
    ]


def test_title_from_text():
    assert nt.title_from_text(RAIN).startswith("饱受旱灾")
    assert nt.title_from_text("\n\n完\n") == "未命名"
    assert nt.title_from_text("") == "未命名"


def test_safe_filename_strips_invalid():
    assert ":" not in nt.safe_filename("A:B/C*|?<>")
    assert nt.safe_filename("   ") == "untitled"
    assert nt.safe_filename("好  故事") == "好 故事"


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
    # Short texts stay in one request — chapter split only kicks in when over the cap.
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


def test_quote_kind_and_scene_break():
    assert nt.quote_kind("「你好」") == "corner"
    assert nt.quote_kind("『你好』") == "book"
    assert nt.quote_kind("某个国家。") is None
    assert nt.is_scene_break("☆　☆　☆")
    assert nt.is_scene_break("第12章")
    assert not nt.is_scene_break("某个世界的某个国家。")
    assert nt.is_choral_or_gasp("「！？」")
    assert not nt.is_choral_or_gasp("「快通知居民逃跑…」")


def test_suggest_preset_by_gender_age_and_is_stable():
    already = {}
    assert nt.suggest_preset("旁白", already=already) == "narrator"
    already["旁白"] = "narrator"
    assert nt.suggest_preset("女神大人", gender="女", age="成熟", already=already) == "goddess"
    already["女神大人"] = "goddess"
    assert nt.suggest_preset("搭档", gender="女", already=already) == "partner"
    already["搭档"] = "partner"
    assert nt.suggest_preset("老村长", gender="男", age="年长", already=already) == "villager_elder"
    assert nt.suggest_preset("小伙子", gender="男", age="青年", already=already) == "villager_youth"
    assert nt.suggest_preset("姑娘", gender="女", age="青年", already=already) == "villager_woman"
    assert nt.suggest_preset("人群", already=already) == "crowd"
    # consistency: same name always wins
    already["老村长"] = "villager_elder"
    assert nt.suggest_preset("老村长", gender="女", already=already) == "villager_elder"


def test_postprocess_fixes_quotes_epilogue_and_rotates_crowd():
    chars = [
        {"id": "narrator", "gender": "中性"},
        {"id": "goddess", "gender": "女", "age": "成熟", "personality": "御姐"},
        {"id": "partner", "gender": "女", "age": "年轻", "personality": "俏皮"},
    ]
    presets = nt.map_roles_to_presets(chars)
    segs, notes = nt.postprocess_segments(_qwen_like_rain_segments(), role_presets=presets)
    by_text = {nt.strip_wrapping_quotes(s["text"])[:8]: s for s in segs}

    # 「」 must not stay on goddess
    stammer = next(s for s in segs if "刚才的声音" in s["text"])
    assert stammer["preset"] in nt._VILLAGER_CYCLE or stammer["preset"] == "crowd"
    assert stammer["preset"] != "goddess"

    # gasps stay crowd
    gasp = next(s for s in segs if s["text"].strip() in {"「！？」", "「…？」"} or nt.strip_wrapping_quotes(s["text"]) in {"！？", "…？"})
    # there are two gasps; both crowd
    for s in segs:
        if nt.is_choral_or_gasp(s["text"]) and nt.quote_kind(s["text"]) == "corner":
            assert s["preset"] == "crowd", s

    # pre-break book quotes are goddess
    grant = next(s for s in segs if "诚心请求" in s["text"])
    assert grant["preset"] == "goddess"

    # epilogue alternation: 1 goddess, 2 partner, 3 goddess, 4 partner, 5 goddess, 6 partner, 7 goddess
    epi = [s for s in segs if "☆" not in s["text"] and nt.quote_kind(s["text"]) == "book"]
    # include pre-break book quotes too; isolate after scene break
    idx = next(i for i, s in enumerate(segs) if nt.is_scene_break(s["text"]))
    epi = [s for s in segs[idx + 1 :] if nt.quote_kind(s.get("text") or "") == "book"]
    assert len(epi) == 7
    expected = ["goddess", "partner", "goddess", "partner", "goddess", "partner", "goddess"]
    assert [s["preset"] for s in epi] == expected
    assert "真拿你没办法" in epi[5]["text"]
    assert epi[5]["preset"] == "partner"

    # emoji stripped for TTS, 拟声 retained
    gooey = next(s for s in segs if "水分应该够了" in s["text"])
    assert "❤" in gooey["text"] and "♡" in gooey["text"]
    assert "❤" not in gooey["tts_text"] and "♡" not in gooey["tts_text"]
    assert "嗯啊" in gooey["tts_text"]

    # crowd rotation for the three long lines at the end (cycle may already
    # have started earlier when a mis-tagged 「」 line consumed a villager slot)
    rotated = [s for s in segs if "快通知居民" in s["text"] or "来得及" in s["text"] or "注定要灭亡" in s["text"]]
    assert len(rotated) == 3
    order = [s["preset"] for s in rotated]
    assert all(p in nt._VILLAGER_CYCLE for p in order)
    assert len(set(order)) == 3
    start = nt._VILLAGER_CYCLE.index(order[0])
    assert order == [nt._VILLAGER_CYCLE[(start + i) % 3] for i in range(3)]

    # scene break has empty tts_text
    br = next(s for s in segs if nt.is_scene_break(s["text"]))
    assert br["tts_text"] == ""
    assert br["type"] == "narration"

    # 完 is narrator / 收束
    end = next(s for s in segs if s["text"].strip() == "完")
    assert end["preset"] == "narrator"
    assert end["emotion"] == "收束"

    table = nt.build_character_table(segs, presets=presets)
    ids = {r["id"] for r in table}
    assert "goddess" in ids or any(r["preset"] == "goddess" for r in table)
    assert any(r["preset"] == "partner" for r in table)


def test_apply_role_presets_respects_user_edits():
    segs = [
        {"id": 1, "type": "dialogue", "speaker": "林姐", "text": "『过来。』", "preset": "goddess", "tts_text": "过来。"},
        {"id": 2, "type": "dialogue", "speaker": "小妹", "text": "『好呀。』", "preset": "partner", "tts_text": "好呀。"},
    ]
    out = nt.apply_role_presets(segs, {"林姐": "partner", "小妹": "villager_woman"})
    assert out[0]["preset"] == "partner"
    assert out[1]["preset"] == "villager_woman"
    # original list not mutated
    assert segs[0]["preset"] == "goddess"


def test_pending_segments_skips_existing_and_breaks(tmp_path):
    segs = [
        {"id": 1, "text": "☆　☆　☆", "type": "narration", "tts_text": ""},
        {"id": 2, "text": "「你好」", "type": "dialogue", "tts_text": "你好"},
        {"id": 3, "text": "「再见」", "type": "dialogue", "tts_text": "再见"},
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
    inst = nt.build_instruct("goddess", "挑逗")
    assert "御姐" in inst
    assert "轻佻" in inst
    assert inst.endswith("<|endofprompt|>")
    assert nt.build_instruct("narrator", "平静").endswith("<|endofprompt|>")


def test_script_from_parts_roundtrip():
    script = nt.script_from_parts(
        RAIN,
        _qwen_like_rain_segments(),
        title=None,
        characters=[{"id": "goddess", "gender": "女", "age": "成熟"}],
        model_used="qwen2.5:14b",
    )
    assert script["title"].startswith("饱受旱灾")
    assert script["segments"]
    assert script["role_presets"]
    # coverage: every source paragraph need not match this messy fixture;
    # but json is serializable and ids are unique.
    json.dumps(script, ensure_ascii=False)
    ids = [s["id"] for s in script["segments"]]
    assert ids == list(range(1, len(ids) + 1))
