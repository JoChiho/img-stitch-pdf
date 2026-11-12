# -*- coding: utf-8 -*-
"""Novel TTS pipeline helpers (no torch / no CosyVoice imports).

Qwen (via local Ollama) splits a novel into narration / dialogue segments;
rule-based post-processing fixes speaker attribution, maps roles onto
voice presets, and prepares text for TTS. Synthesis runs in
``novel_tts_worker.py`` under the engine's own venv: IndexTTS2 (default,
reference-clip voice library) or CosyVoice2 instruct2 (fallback).
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
import urllib.error
import urllib.request
from collections import Counter
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

DEFAULT_TTS_ROOT = Path(r"D:\workspace\king\tts")
DEFAULT_OUTPUT_DIR = Path(r"D:\workspace\king\tts\output")
DEFAULT_OLLAMA_HOST = "http://127.0.0.1:11434"
DEFAULT_OLLAMA_MODEL = "qwen2.5:14b"
DEFAULT_PROMPT_WAV = "CosyVoice/asset/zero_shot_prompt.wav"
DEFAULT_MODEL_DIR = "pretrained_models/CosyVoice2-0.5B"

# Soft cap for one Ollama request (characters). Longer books are chunked.
QWEN_CHUNK_CHARS = 2800

EMOJI_RE = re.compile(
    r"[❤♡♥♪♫♬💕💖💗💘💝💞💓❤︎❥�-��-��-��-�]+"
)
# Trailing decorative symbols often stuck to dialogue.
DECORATION_RE = re.compile(r"[❤♡♥♪♫♬]+")

CHAPTER_SPLIT_RE = re.compile(
    r"(?m)^(?:"
    r"\s*[☆★＊*](?:\s*[☆★＊*]){1,}\s*"
    r"|第[零〇一二三四五六七八九十百千0-9]+[章节回幕卷部]"
    r"|Chapter\s+\d+"
    r")\s*$"
)
INVALID_FS_RE = re.compile(r'[\\/:*?"<>|\r\n\t]+')

# Punctuation-only gasps that TTS would misread.
GASP_MAP = {
    "！？": "啊？",
    "!?": "啊？",
    "?!": "啊？",
    "？！": "啊？",
    "…？": "嗯？",
    "……？": "嗯？",
    "...?": "嗯？",
    "…?": "嗯？",
}

VOICE_PRESETS: Dict[str, Dict[str, str]] = {
    "narrator_calm": {
        "label": "沉稳旁白",
        "description": "冷静、节奏平稳、吐字清楚",
        "gender": "中性",
        "age": "成年",
        "instruct": "用沉稳冷静的旁白语气，节奏平稳，吐字清楚，不夸张。<|endofprompt|>",
    },
    "narrator_storyteller": {
        "label": "温和说书",
        "description": "稍慢、沉稳、讲述感",
        "gender": "中性",
        "age": "成年",
        "instruct": "用温和沉稳的讲述语气，稍微慢一点，像说书先生讲故事。<|endofprompt|>",
    },
    "female_mature": {
        "label": "御姐女声",
        "description": "成熟、偏低、慵懒、略带调侃",
        "gender": "女",
        "age": "成熟",
        "instruct": "请用成熟御姐的女声：声音偏低、冷静从容，带一点慵懒和若有若无的调侃，性感但不夸张。<|endofprompt|>",
    },
    "female_gentle": {
        "label": "温柔女声",
        "description": "柔和、亲切、从容",
        "gender": "女",
        "age": "成年",
        "instruct": "请用温柔的女声，声音柔和亲切，语气从容，带着体贴和温度。<|endofprompt|>",
    },
    "female_lively": {
        "label": "活泼少女",
        "description": "清亮、语速快、俏皮",
        "gender": "女",
        "age": "年轻",
        "instruct": "请用偏年轻活泼的女声，语气轻快，带点俏皮和生机。<|endofprompt|>",
    },
    "female_cool": {
        "label": "清冷少女",
        "description": "偏冷、克制、语速不急",
        "gender": "女",
        "age": "年轻",
        "instruct": "请用清冷的年轻女声，声音偏冷而克制，语速不急，情绪内收。<|endofprompt|>",
    },
    "male_boy": {
        "label": "少年",
        "description": "清亮、年轻、未完全低沉",
        "gender": "男",
        "age": "少年",
        "instruct": "请用少年的声音，清亮一些，带着年轻和还未完全低沉的清脆感，不要过于低沉。<|endofprompt|>",
    },
    "male_young": {
        "label": "青年男声",
        "description": "清朗、自然、有冲劲",
        "gender": "男",
        "age": "年轻",
        "instruct": "请用年轻男性的声音，语气自然有冲劲，声音清朗。<|endofprompt|>",
    },
    "male_deep": {
        "label": "低沉男声",
        "description": "浑厚、沉稳、语速慢",
        "gender": "男",
        "age": "成年",
        "instruct": "请用低沉的男性声音，稳重有磁性，语速稍慢。<|endofprompt|>",
    },
    "male_middle": {
        "label": "中年男声",
        "description": "厚实、稳重、有阅历",
        "gender": "男",
        "age": "中年",
        "instruct": "请用中年男性的声音，沉稳厚实，略带阅历。<|endofprompt|>",
    },
    "male_elder": {
        "label": "老人",
        "description": "沙哑、偏年长、沉稳",
        "gender": "男",
        "age": "年长",
        "instruct": "请用偏年长的男性声音，沉稳，略显疲惫和沙哑。<|endofprompt|>",
    },
    "child": {
        "label": "孩童",
        "description": "更嫩、清亮、稚气",
        "gender": "中性",
        "age": "孩童",
        "instruct": "请用孩童的声音，更清亮、更嫩，语调自然，不要用成人音色。<|endofprompt|>",
    },
    "crowd": {
        "label": "群众/路人",
        "description": "短促、普通、少个性",
        "gender": "混声",
        "age": "不定",
        "instruct": "请用普通路人的短促嗓音，像人群中突然发出的一声，不要太有个性。<|endofprompt|>",
    },
}

PRESET_IDS: Tuple[str, ...] = tuple(VOICE_PRESETS.keys())
DEFAULT_NARRATOR_PRESET = "narrator_storyteller"
DEFAULT_ELLIPSIS_SILENCE_S = 0.6
TITLE_MAX_CHARS = 20

# Old rain-story preset ids → generic ids (config, saved scripts, tests).
LEGACY_PRESET_IDS: Dict[str, str] = {
    "narrator": "narrator_storyteller",
    "goddess": "female_mature",
    "partner": "female_lively",
    "villager_elder": "male_elder",
    "villager_youth": "male_young",
    "villager_woman": "female_gentle",
    "crowd": "crowd",
}


def preset_choice_label(preset_id: str) -> str:
    """Dropdown / table label: 「御姐女声 — 成熟、偏低、慵懒、略带调侃」."""
    pid = normalize_preset_id(preset_id)
    info = VOICE_PRESETS.get(pid) or VOICE_PRESETS[DEFAULT_NARRATOR_PRESET]
    label = info.get("label") or pid
    desc = (info.get("description") or "").strip()
    return f"{label} — {desc}" if desc else label


def normalize_preset_id(preset_id: str, default: str = DEFAULT_NARRATOR_PRESET) -> str:
    """Map a preset id (including legacy names) onto a current VOICE_PRESETS key."""
    raw = (preset_id or "").strip()
    if raw in VOICE_PRESETS:
        return raw
    mapped = LEGACY_PRESET_IDS.get(raw) or LEGACY_PRESET_IDS.get(raw.lower())
    if mapped and mapped in VOICE_PRESETS:
        return mapped
    return default if default in VOICE_PRESETS else DEFAULT_NARRATOR_PRESET


def migrate_preset_refs(refs: Optional[Dict[str, Any]] = None) -> Dict[str, str]:
    """Rewrite a preset→ref_wav mapping so legacy keys land on the new ids.

    If both an old key and its new id are present, the new id wins.
    """
    out: Dict[str, str] = {}
    for key, val in (refs or {}).items():
        if not val:
            continue
        nid = normalize_preset_id(str(key))
        # A current-id entry overrides a legacy alias for the same destination.
        if nid in out and str(key) not in VOICE_PRESETS:
            continue
        out[nid] = str(val)
    return out

EMOTION_SUFFIX: Dict[str, str] = {
    "焦虑": "语气带着忧虑。",
    "绝望": "语气绝望、疲惫。",
    "坚定": "语气坚定、有决断。",
    "恐惧": "语气恐惧、发颤。",
    "急迫": "语气急促、焦急。",
    "无奈": "语气无奈、低沉。",
    "恳求": "语气恳求、认真。",
    "慵懒": "语气慵懒从容，略带笑意。",
    "惊讶": "短促、惊讶。",
    "疑惑": "困惑、疑惑。",
    "狂喜": "惊喜、激动。",
    "敬畏": "小声、充满敬畏。",
    "从容": "冷静从容，不紧不慢。",
    "俏皮": "语气俏皮、轻松。",
    "挑逗": "语气轻佻、带着调侃。",
    "慌乱": "慌乱、急促。",
    "旖旎": "声音柔软、带着鼻音和享受。",
    "满足": "心满意足，带着笑意。",
    "调侃": "嗔怪里带着笑。",
    "宠溺": "温柔宠溺。",
    "亲昵": "很轻很亲昵。",
    "引题": "像在读故事标题，稍慢、清楚。",
    "停顿": "只作间隔。",
    "收束": "轻轻收束。",
    "平静": "",
    "愤怒": "语气急促、带着怒意。",
}

# ---------------------------------------------------------------------------
# Text I/O and titles
# ---------------------------------------------------------------------------


def read_text_file(path: Path) -> str:
    """Read a .txt file, trying UTF-8 first and then GBK / GB18030."""
    data = Path(path).read_bytes()
    if data.startswith(b"\xef\xbb\xbf"):
        return data.decode("utf-8-sig")
    for enc in ("utf-8", "gb18030", "gbk", "utf-16", "utf-16-le", "utf-16-be"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def first_nonempty_line(text: str) -> str:
    for line in (text or "").splitlines():
        s = line.strip()
        if s:
            return s
    return ""


def title_from_text(text: str, fallback: str = "未命名", max_len: int = TITLE_MAX_CHARS) -> str:
    """Short title from the first line, safe to use as a folder / file name stem."""
    title = first_nonempty_line(text)
    if not title or title in {"完", "全文完", "终"}:
        return fallback
    title = unicodedata.normalize("NFKC", title).strip()
    trail = "，,。．.、；;：:！!？?…—–-· "
    if len(title) > max_len:
        cut = title[:max_len]
        best = -1
        for i, ch in enumerate(cut):
            if ch in "，,。．.、；;：:！!？?":
                if i >= 4:
                    best = i
        if best > 0:
            cut = cut[:best]
        title = cut
    title = title.rstrip(trail).strip()
    return title or fallback

def safe_filename(name: str, fallback: str = "untitled") -> str:
    s = unicodedata.normalize("NFKC", name or "").strip()
    s = INVALID_FS_RE.sub("_", s)
    s = re.sub(r"\s+", " ", s).strip(" ._")
    s = s.rstrip(".")
    return s or fallback


def output_paths(output_dir: Path, title: str) -> Dict[str, Path]:
    folder = Path(output_dir) / safe_filename(title)
    return {
        "folder": folder,
        "mp3": folder / f"{safe_filename(title)}.mp3",
        "wav": folder / f"{safe_filename(title)}.wav",
        "script": folder / "script.json",
        "progress": folder / "progress.json",
        "cancel": folder / "cancel.flag",
        "segments": folder / "segments",
        "log": folder / "synth.log",
    }


# ---------------------------------------------------------------------------
# Chunking
# ---------------------------------------------------------------------------


def _paragraphs(text: str) -> List[str]:
    parts = re.split(r"\n\s*\n", text.replace("\r\n", "\n").replace("\r", "\n"))
    return [p.strip("\n") for p in parts if p.strip()]


def _split_oversized(text: str, max_chars: int) -> List[str]:
    """Hard-split a paragraph/line that exceeds *max_chars*, preferring sentence ends."""
    text = text or ""
    if len(text) <= max_chars:
        return [text] if text else []
    bits = re.split(r"(?<=[。！？!?；;…])", text)
    if len(bits) == 1 and len(bits[0]) > max_chars:
        return [text[i:i + max_chars] for i in range(0, len(text), max_chars)]
    parts: List[str] = []
    buf = ""
    for bit in bits:
        if not bit:
            continue
        if buf and len(buf) + len(bit) > max_chars:
            parts.append(buf)
            buf = bit
        else:
            buf += bit
        while len(buf) > max_chars:
            parts.append(buf[:max_chars])
            buf = buf[max_chars:]
    if buf:
        parts.append(buf)
    return parts


def chunk_text_for_qwen(text: str, max_chars: int = QWEN_CHUNK_CHARS) -> List[str]:
    """Split a long novel into chapter/paragraph chunks under *max_chars*."""
    raw = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not raw:
        return []
    if len(raw) <= max_chars:
        return [raw]

    # Keep chapter / ☆☆☆ markers attached to the following block when possible.
    pieces: List[str] = []
    last = 0
    for m in CHAPTER_SPLIT_RE.finditer(raw):
        if m.start() > last:
            head = raw[last:m.start()].strip()
            if head:
                pieces.append(head)
        # marker + following text until next split is handled by advancing last
        # to the marker start so the marker starts the next piece.
        if m.start() > last:
            last = m.start()
        # if marker is at last already, leave it
        if m.start() == last:
            continue
    tail = raw[last:].strip()
    if tail:
        pieces.append(tail)
    if len(pieces) <= 1 and len(raw) > max_chars:
        pieces = _paragraphs(raw)

    chunks: List[str] = []
    buf = ""
    for piece in pieces:
        if not piece.strip():
            continue
        if buf and len(buf) + 2 + len(piece) > max_chars:
            chunks.append(buf.strip())
            buf = ""
        if len(piece) <= max_chars:
            buf = piece if not buf else buf + "\n\n" + piece
            continue
        # piece itself is too long: split by paragraphs, then by lines.
        if buf:
            chunks.append(buf.strip())
            buf = ""
        for para in _paragraphs(piece) or [piece]:
            if len(para) <= max_chars:
                if buf and len(buf) + 2 + len(para) > max_chars:
                    chunks.append(buf.strip())
                    buf = para
                else:
                    buf = para if not buf else buf + "\n\n" + para
                continue
            if buf:
                chunks.append(buf.strip())
                buf = ""
            lines = para.split("\n")
            acc = ""
            for ln in lines:
                pieces = _split_oversized(ln, max_chars) or [ln]
                for piece in pieces:
                    if acc and len(acc) + 1 + len(piece) > max_chars:
                        chunks.append(acc)
                        acc = piece
                    elif len(piece) > max_chars:
                        if acc:
                            chunks.append(acc)
                        chunks.extend(_split_oversized(piece, max_chars))
                        acc = ""
                    else:
                        acc = piece if not acc else acc + "\n" + piece
            if acc:
                buf = acc
    if buf.strip():
        chunks.append(buf.strip())
    return chunks or [raw[:max_chars]]


# ---------------------------------------------------------------------------
# Quote / tts text helpers
# ---------------------------------------------------------------------------


def strip_wrapping_quotes(text: str) -> str:
    t = (text or "").strip()
    if len(t) >= 2 and (
        (t[0] == "「" and t[-1] == "」")
        or (t[0] == "『" and t[-1] == "』")
        or (t[0] == "“" and t[-1] == "”")
        or (t[0] == '"' and t[-1] == '"')
    ):
        return t[1:-1].strip()
    return t


def quote_kind(text: str) -> Optional[str]:
    """Return 'corner' for 「」, 'book' for 『』, else None."""
    t = (text or "").strip()
    if t.startswith("「") and t.endswith("」"):
        return "corner"
    if t.startswith("『") and t.endswith("』"):
        return "book"
    return None


def is_scene_break(text: str) -> bool:
    t = re.sub(r"\s+", "", text or "")
    if not t:
        return False
    if re.fullmatch(r"[☆★＊*·•.。．]{2,}", t):
        return True
    if CHAPTER_SPLIT_RE.match((text or "").strip()):
        return True
    return False


def is_choral_or_gasp(text: str) -> bool:
    inner = strip_wrapping_quotes(text)
    compact = re.sub(r"\s+", "", inner)
    if compact in GASP_MAP or compact in {"！？", "…？", "……？", "!?", "?!"}:
        return True
    if len(compact) <= 4 and re.fullmatch(r"[！？!?…\.]{1,6}", compact or ""):
        return True
    return False


def tts_text(text: str, typ: str = "dialogue") -> str:
    """Prepare a segment for CosyVoice: drop emoji / wrapping quotes, fix gasps."""
    t = (text or "").strip()
    t = EMOJI_RE.sub("", t)
    t = DECORATION_RE.sub("", t)
    if typ == "dialogue" or quote_kind(t):
        t = strip_wrapping_quotes(t)
    t = EMOJI_RE.sub("", t).strip()
    if t in GASP_MAP:
        return GASP_MAP[t]
    return t.strip()


_SPEAKABLE_RE = re.compile(
    r"[0-9A-Za-z０-９Ａ-Ｚａ-ｚ"
    r"\u3400-\u9FFF\uF900-\uFAFF"
    r"\u3040-\u30FF\uAC00-\uD7AF]"
)


def speakable_chars(text: str) -> str:
    """CJK / letters / digits left after stripping punctuation, dashes, emoji."""
    t = EMOJI_RE.sub("", text or "")
    t = DECORATION_RE.sub("", t)
    return "".join(_SPEAKABLE_RE.findall(t))


def has_speakable_text(text: str) -> bool:
    """True if *text* still has something CosyVoice can reasonably pronounce."""
    return bool(speakable_chars(text))


def build_instruct(preset_id: str, emotion: str = "") -> str:
    preset = VOICE_PRESETS.get(normalize_preset_id(preset_id)) or VOICE_PRESETS[DEFAULT_NARRATOR_PRESET]
    base = preset["instruct"]
    suf = EMOTION_SUFFIX.get(emotion or "", "")
    if suf:
        return base.replace("<|endofprompt|>", suf + "<|endofprompt|>")
    return base


# ---------------------------------------------------------------------------
# Role → preset mapping
# ---------------------------------------------------------------------------

_NARRATOR_NAMES = {
    "narrator", "旁白", "叙述", "叙述者", "解说", "旁白者", "作者", "说书人",
}
_CROWD_NAMES = {
    "crowd", "人群", "众人", "群众", "村民们", "人群惊呼", "齐声", "路人", "路人们",
}
_PLACEHOLDER_SPEAKERS = {
    "角色名", "character", "char", "unknown", "unk", "speaker", "name", "角色",
}
_ELDER_HINTS = ("中年", "老年", "年长", "偏上", "mature", "elder", "old", "大叔", "老爷", "老人")
_MIDDLE_HINTS = ("中年", "大叔", "middle")
_YOUTH_HINTS = ("青年", "年轻", "young", "小伙", "大学")
_BOY_HINTS = ("少年", "高中", "初中", "boy", "teen")
_CHILD_HINTS = ("孩", "儿童", "小孩", "幼", "child", "kids")
_MATURE_F_HINTS = ("成熟", "御姐", "adult", "女王", "女帝", "女皇")
_LIVELY_HINTS = ("可爱", "俏皮", "cute", "少女", "活泼", "兴致", "明朗")
_GENTLE_HINTS = ("温柔", "柔和", "体贴", "温和")
_COOL_HINTS = ("清冷", "冷淡", "冰冷", "高冷", "淡漠")
_DEEP_HINTS = ("低沉", "磁性", "低音")
_CALM_NARRATOR_HINTS = ("冷静", "沉稳", "平稳")

_FEMALE_PRESETS = ("female_mature", "female_gentle", "female_lively", "female_cool")
_MALE_PRESETS = ("male_boy", "male_young", "male_deep", "male_middle", "male_elder")
# Unnamed passersby / 群众 lines that are real sentences rotate across these.
_PASSERBY_CYCLE = ("male_middle", "male_young", "female_gentle")


def _norm_name(name: str) -> str:
    return re.sub(r"\s+", "", (name or "").strip())


def canonical_speaker_name(name: str, typ: str = "narration") -> str:
    """Stable display name: 旁白 / 群众, otherwise the given name."""
    key = _norm_name(name)
    low = key.lower()
    if (not key) or low in _NARRATOR_NAMES or key in _NARRATOR_NAMES:
        return "旁白" if typ != "dialogue" else (key or "旁白")
    if low in _CROWD_NAMES or key in _CROWD_NAMES:
        return "群众"
    return name.strip() or "旁白"


def _is_narrator_key(name: str) -> bool:
    key = _norm_name(name)
    return (not key) or key.lower() in _NARRATOR_NAMES or key in _NARRATOR_NAMES


def _is_crowd_key(name: str) -> bool:
    key = _norm_name(name)
    return key.lower() in _CROWD_NAMES or key in _CROWD_NAMES


def role_alias_map(segments: Sequence[Dict[str, Any]]) -> Dict[str, str]:
    """Map whatever Qwen called a speaker onto 旁白 / 群众 / 角色1, 角色2, …"""
    alias: Dict[str, str] = {}
    n = 0
    for seg in segments:
        text = str(seg.get("text") or "")
        typ = seg.get("type") or ("dialogue" if quote_kind(text) else "narration")
        if is_scene_break(text) or (typ == "narration" and not quote_kind(text)):
            for key in (_norm_name(str(seg.get("speaker") or "旁白")), "旁白", "narrator"):
                alias.setdefault(key, "旁白")
            continue
        sp = str(seg.get("speaker") or "")
        key = _norm_name(sp)
        if key in alias or sp in alias:
            continue
        if _is_narrator_key(sp):
            alias[key] = "旁白"
            alias[sp] = "旁白"
            continue
        if _is_crowd_key(sp) or (is_choral_or_gasp(text) and (not key or _is_crowd_key(sp))):
            alias[key] = "群众"
            if sp:
                alias[sp] = "群众"
            continue
        n += 1
        rid = f"角色{n}"
        alias[key] = rid
        if sp:
            alias[sp] = rid
    alias.setdefault("旁白", "旁白")
    alias.setdefault("narrator", "旁白")
    alias.setdefault("群众", "群众")
    alias.setdefault("crowd", "群众")
    return alias


def role_display_name(name: str, gender: str = "", age: str = "") -> str:
    """「角色1（女，年轻）」; 旁白 / 群众 stay plain."""
    if name in {"旁白", "群众"}:
        return name
    bits = [b for b in ((gender or "").strip(), (age or "").strip()) if b and b not in {"不定", "混声"}]
    return f"{name}（{'，'.join(bits)}）" if bits else name


def first_spoken_line(segments: Sequence[Dict[str, Any]], speaker: str) -> str:
    for seg in segments:
        if str(seg.get("speaker") or "") != speaker:
            continue
        if is_scene_break(str(seg.get("text") or "")):
            continue
        text = strip_wrapping_quotes(str(seg.get("text") or ""))
        if text:
            return text
    return ""


def _is_female(gender: str, blob: str) -> bool:
    g = gender or ""
    if g in {"女", "female", "f", "F"} or "女" in g:
        return True
    return any(k in blob for k in ("女", "female", "小姐", "姑娘"))


def _is_male(gender: str, blob: str) -> bool:
    g = gender or ""
    if g in {"男", "male", "m", "M"} or "男" in g:
        return True
    return any(k in blob for k in ("男", "male", "小伙", "大叔"))


def _prefer_preset(preferred: str, alternatives: Sequence[str], used: set) -> str:
    if preferred not in used:
        return preferred
    for alt in alternatives:
        if alt not in used:
            return alt
    return preferred


def suggest_preset(
    speaker: str,
    *,
    gender: str = "",
    age: str = "",
    personality: str = "",
    already: Optional[Dict[str, str]] = None,
) -> str:
    """Map a named role onto a generic voice preset, consistently within a book."""
    already = already or {}
    key = _norm_name(speaker) or "旁白"
    if key in already:
        return normalize_preset_id(already[key])
    if speaker in already:
        return normalize_preset_id(already[speaker])
    low = key.lower()
    blob = f"{key}{gender}{age}{personality}"
    used = {normalize_preset_id(v) for v in already.values()}

    if low in _NARRATOR_NAMES or key in _NARRATOR_NAMES or "旁白" in key:
        if any(h in (personality + key) for h in _CALM_NARRATOR_HINTS) and "沉稳" in (personality + key + age):
            return "narrator_calm"
        # 沉稳旁白 vs 温和说书: 冷静/沉稳 without 说书 → calm
        if any(h in (personality + key) for h in _CALM_NARRATOR_HINTS) and "说书" not in (personality + key):
            return "narrator_calm"
        return DEFAULT_NARRATOR_PRESET
    if low in _CROWD_NAMES or any(k in key for k in ("人群", "众人", "群众", "路人")):
        return "crowd"

    female = _is_female(gender, blob)
    male = _is_male(gender, blob)
    childlike = any(h in (age + personality + key) for h in _CHILD_HINTS)
    older = any(h in (age + personality + key) for h in _ELDER_HINTS)
    middle = any(h in (age + personality + key) for h in _MIDDLE_HINTS)
    younger = any(h in (age + personality + key) for h in _YOUTH_HINTS)
    boyish = any(h in (age + personality + key) for h in _BOY_HINTS)

    if childlike and not older:
        return "child"

    if female:
        if any(h in blob for h in _COOL_HINTS):
            preferred = "female_cool"
        elif any(h in blob for h in _MATURE_F_HINTS) or (older and not younger):
            preferred = "female_mature"
        elif any(h in blob for h in _GENTLE_HINTS) and not any(h in blob for h in _LIVELY_HINTS):
            preferred = "female_gentle"
        elif any(h in blob for h in _LIVELY_HINTS) or younger or boyish:
            preferred = "female_lively"
        else:
            preferred = "female_gentle"
        return _prefer_preset(preferred, _FEMALE_PRESETS, used)

    if male or (not female and (boyish or younger or older or middle)):
        if older and not middle and not any(h in (age + key) for h in ("中年",)):
            # 老年 / 年长 → elder; 中年 handled below
            if any(h in (age + personality + key) for h in ("老年", "年长", "老人", "老爷", "elder", "old")):
                preferred = "male_elder"
            elif middle:
                preferred = "male_middle"
            else:
                preferred = "male_elder"
        elif middle or (older and any(h in (age + key) for h in ("中年", "大叔"))):
            preferred = "male_middle"
        elif any(h in blob for h in _DEEP_HINTS):
            preferred = "male_deep"
        elif boyish and not younger:
            preferred = "male_boy"
        elif boyish:
            preferred = "male_boy"
        elif younger:
            preferred = "male_young"
        else:
            preferred = "male_young"
        return _prefer_preset(preferred, _MALE_PRESETS, used)

    return DEFAULT_NARRATOR_PRESET if (not speaker or key in _NARRATOR_NAMES) else "male_young"


def map_roles_to_presets(characters: Sequence[Dict[str, Any]]) -> Dict[str, str]:
    """Assign presets to every character, first-seen wins (stable within a book)."""
    mapping: Dict[str, str] = {}
    ordered = list(characters)
    ordered.sort(key=lambda c: 0 if _norm_name(str(c.get("id") or c.get("name") or "")) in _NARRATOR_NAMES else 1)
    for ch in ordered:
        name = str(ch.get("id") or ch.get("name") or "").strip()
        if not name:
            continue
        preset = suggest_preset(
            name,
            gender=str(ch.get("gender") or ""),
            age=str(ch.get("age") or ""),
            personality=str(ch.get("personality") or ch.get("hints") or ""),
            already=mapping,
        )
        mapping[_norm_name(name)] = preset
        mapping[name] = preset
        canon = canonical_speaker_name(name)
        mapping[_norm_name(canon)] = preset
        mapping[canon] = preset
    return mapping

# ---------------------------------------------------------------------------
# Post-processing
# ---------------------------------------------------------------------------



def _speaker_key(seg: Dict[str, Any]) -> str:
    return _norm_name(str(seg.get("speaker") or "旁白"))


def postprocess_segments(
    segments: Sequence[Dict[str, Any]],
    *,
    role_presets: Optional[Dict[str, str]] = None,
    character_meta: Optional[Dict[str, Dict[str, Any]]] = None,
    out_meta: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Normalize speakers, map generic voice presets, prepare TTS text / silences.

    Speaking roles are rewritten to 旁白 / 角色1 / 角色2 / 群众, numbered
    in order of first appearance. Character gender/age hints in
    *character_meta* (keyed by the original speaker id) drive the default
    preset; remapped metadata is written to *out_meta* if given.
    """
    notes: List[str] = []
    segs = [dict(s) for s in segments]
    presets = {k: normalize_preset_id(v) for k, v in dict(role_presets or {}).items()}
    character_meta = character_meta or {}

    for i, seg in enumerate(segs):
        text = str(seg.get("text") or "")
        typ = seg.get("type") or ("dialogue" if quote_kind(text) else "narration")
        if typ not in ("narration", "dialogue"):
            typ = "dialogue" if quote_kind(text) else "narration"
        kind = quote_kind(text)
        if kind and typ == "narration":
            typ = "dialogue"
        if is_scene_break(text):
            typ = "narration"
        seg["type"] = typ

        raw_speaker = str(seg.get("speaker") or "")
        if typ == "narration" or (not kind and typ != "dialogue"):
            if typ == "narration" and not kind:
                speaker = "旁白"
            else:
                speaker = canonical_speaker_name(raw_speaker, typ)
        else:
            speaker = canonical_speaker_name(raw_speaker, typ)
            if _norm_name(speaker).lower() in _PLACEHOLDER_SPEAKERS or speaker in _PLACEHOLDER_SPEAKERS:
                notes.append(f"台词「{strip_wrapping_quotes(text)[:12]}」的说话人是占位名「{raw_speaker}」，请检查角色分析")
            if typ == "dialogue" and speaker == "旁白" and kind:
                # Quoted speech should not stay on the narrator.
                if is_choral_or_gasp(text):
                    speaker = "群众"
                else:
                    speaker = "路人"
                    notes.append(f"「{strip_wrapping_quotes(text)[:12]}」原标成旁白，暂归为路人")

        if is_scene_break(text):
            seg["type"] = "narration"
            seg["speaker"] = "旁白"
            seg["preset"] = DEFAULT_NARRATOR_PRESET
            presets.setdefault("旁白", DEFAULT_NARRATOR_PRESET)
            presets.setdefault("narrator", DEFAULT_NARRATOR_PRESET)
            seg["emotion"] = seg.get("emotion") or "停顿"
            seg["tts_text"] = ""
            seg["silence_s"] = 0.0
            seg["id"] = i + 1
            continue

        key = _norm_name(speaker)
        preset = presets.get(key) or presets.get(speaker)
        if preset:
            preset = normalize_preset_id(preset)

        if typ == "narration" and not kind:
            speaker, preset = "旁白", presets.get("旁白") or presets.get("narrator") or DEFAULT_NARRATOR_PRESET
            preset = normalize_preset_id(preset)
            if not seg.get("emotion"):
                if i == 0:
                    seg["emotion"] = "引题"
                elif strip_wrapping_quotes(text) in {"完", "全文完", "终"}:
                    seg["emotion"] = "收束"
                else:
                    seg["emotion"] = "平静"
        elif is_choral_or_gasp(text) and (not preset or speaker in {"群众", "路人"} or key in _CROWD_NAMES):
            speaker, preset = "群众", "crowd"
        elif key in _CROWD_NAMES or speaker == "群众":
            speaker = "群众"
            preset = preset or "crowd"

        if not preset:
            preset = suggest_preset(speaker, already=presets)

        presets[_norm_name(speaker)] = preset
        presets[speaker] = preset
        seg["speaker"] = speaker
        seg["preset"] = preset
        seg["emotion"] = seg.get("emotion") or "平静"
        cleaned = tts_text(text, typ)
        if not has_speakable_text(cleaned):
            seg["tts_text"] = ""
            seg["silence_s"] = DEFAULT_ELLIPSIS_SILENCE_S
        else:
            seg["tts_text"] = cleaned
            seg["silence_s"] = 0.0
        seg["id"] = i + 1

    # Number speaking roles as 角色1, 角色2, … in first-appearance order.
    alias = role_alias_map(segs)
    remapped_meta: Dict[str, Dict[str, Any]] = {}
    for old, new in alias.items():
        src = (character_meta or {}).get(old) or (character_meta or {}).get(_norm_name(old)) or {}
        if src and new not in remapped_meta:
            remapped_meta[new] = dict(src)
            remapped_meta[new]["id"] = new
            remapped_meta[new]["name"] = new
    remapped_presets: Dict[str, str] = {}
    for old, preset in presets.items():
        new = alias.get(_norm_name(old)) or alias.get(old) or old
        remapped_presets.setdefault(new, normalize_preset_id(preset))

    already: Dict[str, str] = {}
    if remapped_presets.get("旁白"):
        already["旁白"] = remapped_presets["旁白"]
    for seg in segs:
        if is_scene_break(str(seg.get("text") or "")):
            seg["speaker"] = "旁白"
            seg["preset"] = remapped_presets.get("旁白") or DEFAULT_NARRATOR_PRESET
            continue
        old = str(seg.get("speaker") or "旁白")
        new = alias.get(_norm_name(old)) or alias.get(old) or (
            "旁白" if seg.get("type") == "narration" else old
        )
        seg["speaker"] = new
        if new == "旁白":
            preset = remapped_presets.get("旁白") or DEFAULT_NARRATOR_PRESET
        elif new == "群众":
            preset = "crowd"
        elif new in remapped_presets:
            preset = remapped_presets[new]
        elif new in already:
            preset = already[new]
        else:
            meta = remapped_meta.get(new) or {}
            preset = suggest_preset(
                new,
                gender=str(meta.get("gender") or ""),
                age=str(meta.get("age") or ""),
                personality=str(meta.get("personality") or meta.get("hints") or ""),
                already=already,
            )
        already[new] = normalize_preset_id(preset)
        remapped_presets[new] = already[new]
        presets[new] = already[new]
        presets[_norm_name(new)] = already[new]
        seg["preset"] = already[new]

    # Expose remapped metadata to the caller.
    if out_meta is not None:
        out_meta.clear()
        out_meta.update(remapped_meta)

    for i, seg in enumerate(segs, 1):
        seg["id"] = i
        seg["preset"] = normalize_preset_id(str(seg.get("preset") or DEFAULT_NARRATOR_PRESET))
        if "tts_text" not in seg:
            cleaned = tts_text(str(seg.get("text") or ""), str(seg.get("type") or "narration"))
            if not has_speakable_text(cleaned):
                seg["tts_text"] = ""
                seg["silence_s"] = float(seg.get("silence_s") or DEFAULT_ELLIPSIS_SILENCE_S)
            else:
                seg["tts_text"] = cleaned
                seg["silence_s"] = 0.0

    return segs, notes

def build_character_table(
    segments: Sequence[Dict[str, Any]],
    *,
    presets: Optional[Dict[str, str]] = None,
    extra_meta: Optional[Dict[str, Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    presets = {k: normalize_preset_id(v) for k, v in (presets or {}).items()}
    extra_meta = extra_meta or {}
    counts: Counter = Counter()
    first_preset: Dict[str, str] = {}
    for seg in segments:
        if is_scene_break(str(seg.get("text") or "")):
            continue
        sp = str(seg.get("speaker") or "旁白")
        counts[sp] += 1
        first_preset.setdefault(
            sp,
            normalize_preset_id(str(seg.get("preset") or presets.get(_norm_name(sp)) or DEFAULT_NARRATOR_PRESET)),
        )
    rows: List[Dict[str, Any]] = []
    order = list(first_preset.keys())

    def sort_key(name: str) -> Tuple[int, int]:
        if name == "旁白":
            return (0, 0)
        m = re.fullmatch(r"角色(\d+)", name)
        if m:
            return (1, int(m.group(1)))
        if name == "群众":
            return (2, 0)
        return (3, order.index(name) if name in order else 99)

    for name in sorted(first_preset, key=sort_key):
        preset = normalize_preset_id(first_preset[name])
        info = VOICE_PRESETS.get(preset, {})
        meta = extra_meta.get(name) or extra_meta.get(_norm_name(name)) or {}
        gender = str(meta.get("gender") or "")
        age = str(meta.get("age") or "")
        # Don't copy a preset's own gender/age onto 角色N; those hints must
        # come from the role analysis. 旁白/群众 may fall back to the preset.
        if not gender and name in {"旁白", "群众"}:
            gender = str(info.get("gender") or "")
        if not age and name in {"旁白", "群众"}:
            age = str(info.get("age") or "")
        display = role_display_name(name, gender, age)
        first_line = first_spoken_line(segments, name)
        rows.append({
            "id": name,
            "name": name,
            "display_name": display,
            "gender": gender,
            "age": age,
            "personality": meta.get("personality") or "",
            "preset": preset,
            "preset_label": preset_choice_label(preset),
            "first_line": first_line,
            "line_count": counts.get(name, 0),
            "ref_wav": meta.get("ref_wav") or "",
        })
    return rows


def apply_role_presets(
    segments: Sequence[Dict[str, Any]],
    role_presets: Dict[str, str],
) -> List[Dict[str, Any]]:
    """Re-apply an edited role→preset table to segments (user edits)."""
    out = []
    for seg in segments:
        s = dict(seg)
        key = _norm_name(str(s.get("speaker") or ""))
        preset = None
        if key in role_presets:
            preset = role_presets.get(key)
        elif str(s.get("speaker")) in role_presets:
            preset = role_presets.get(str(s.get("speaker")))
        if preset:
            s["preset"] = normalize_preset_id(preset)
        elif s.get("preset"):
            s["preset"] = normalize_preset_id(str(s.get("preset")))
        out.append(s)
    return out

# ---------------------------------------------------------------------------
# Qwen / Ollama
# ---------------------------------------------------------------------------

SYSTEM_PROMPT = """你是中文有声书脚本标注器。只输出一个 JSON 对象，不要 markdown，不要解释。
格式：
{"characters":[{"id":"角色1","gender":"男或女或中性","age":"少年/青年/成年/中年/老年/孩童或空","personality":"短评"}],"segments":[{"type":"narration或dialogue","speaker":"旁白或角色1","text":"原文句子","emotion":"情绪词"}]}

硬性规则：
1. 保留原文，不要改写、不要合并不同引号里的台词，也不要漏句、不要省略叙述或拟声。标题和末尾的“完”可作为 narration。分隔符（如☆☆☆、第X章）单独一条 narration，speaker 为「旁白」，text 保持原样。只有省略号、破折号或标点、没有可发音字的片段也要保留为独立 segment，不要丢弃。
2. type=narration：旁白、叙述、场景描写、未出声的心理活动。speaker 一律为「旁白」。
3. type=dialogue：带引号的台词、呼喊、对白。说话人只用「角色1」「角色2」……按第一次开口的顺序编号，全书保持一致。不要使用人物真名，也不要使用「角色名」、goddess、villager、partner、crowd、narrator 这类占位词或英文名。
4. 只要能听出是不同的人在说话，就分别编号；同一人必须始终用同一个编号。第一人称「我」若只是叙述视角，叙述仍归「旁白」；「我」开口说话时，给这个视角人物单独一个角色编号。
5. characters 只列出开过口的角色（不要包含旁白），id 必须是「角色1」「角色2」这种编号，并尽量标注 gender、age、personality，供默认配音使用。齐声/人群短呼可用 id=「群众」。
6. emotion 用简短中文，如 焦虑、绝望、坚定、犹豫、恳求、惊讶、狂喜、敬畏、疑惑、挑逗、慌乱、恐惧、满足、俏皮、嗔怪、温柔、平静。
7. 拟声词（嗯啊、唔呣、哧溜、啾等）保留在 text 里。
"""


def ollama_chat_json(
    prompt: str,
    *,
    model: str = DEFAULT_OLLAMA_MODEL,
    host: str = DEFAULT_OLLAMA_HOST,
    system: str = SYSTEM_PROMPT,
    timeout: int = 300,
    temperature: float = 0.1,
) -> Dict[str, Any]:
    url = host.rstrip("/") + "/api/chat"
    payload = {
        "model": model,
        "stream": False,
        "format": "json",
        "options": {"temperature": temperature, "num_ctx": 8192},
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": prompt},
        ],
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    data = json.loads(raw.decode("utf-8"))
    content = data.get("message", {}).get("content") or "{}"
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", content, re.S)
        if not m:
            raise
        parsed = json.loads(m.group(0))
    if not isinstance(parsed, dict):
        raise ValueError("Ollama JSON was not an object")
    return parsed


def _normalize_qwen_segments(raw_segs: Sequence[Any]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for item in raw_segs or []:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        typ = item.get("type") or ("dialogue" if quote_kind(text) else "narration")
        if typ not in ("narration", "dialogue"):
            typ = "dialogue" if quote_kind(text) else "narration"
        out.append({
            "type": typ,
            "speaker": str(item.get("speaker") or ("旁白" if typ == "narration" else "群众")),
            "text": text,
            "emotion": str(item.get("emotion") or ""),
        })
    return out


def analyze_text(
    text: str,
    *,
    title: Optional[str] = None,
    model: str = DEFAULT_OLLAMA_MODEL,
    host: str = DEFAULT_OLLAMA_HOST,
    on_progress: Optional[Callable[[str], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> Dict[str, Any]:
    """Run Qwen over *text* (chunked) and return a script dict (post-processed)."""
    def log(msg: str) -> None:
        if on_progress:
            on_progress(msg)

    if cancel_check and cancel_check():
        raise RuntimeError("cancelled")

    title = title or title_from_text(text)
    chunks = chunk_text_for_qwen(text)
    log(f"共 {len(chunks)} 段交给 {model} 分析")
    all_segs: List[Dict[str, Any]] = []
    characters: List[Dict[str, Any]] = []
    seen_char = set()

    for i, chunk in enumerate(chunks, 1):
        if cancel_check and cancel_check():
            raise RuntimeError("cancelled")
        log(f"分析第 {i}/{len(chunks)} 段（{len(chunk)} 字）…")
        seen = "、".join(str(c.get("id") or c.get("name") or "") for c in characters if c) 
        user = (
            "请把下面这篇（或其中一段）完整切成 segments。"
            "说话人只用「旁白」「角色1」「角色2」……按首次开口顺序编号，不要用人物真名。"
            "若这是长文的一段，同一人必须沿用已出现的编号，不要重复已出现的标题。"
        )
        if seen:
            user += f"已出现的角色：{seen}。\n"
        user += "\n" + chunk
        parsed = ollama_chat_json(user, model=model, host=host)
        for ch in parsed.get("characters") or []:
            if not isinstance(ch, dict):
                continue
            cid = str(ch.get("id") or ch.get("name") or "").strip()
            if cid and cid not in seen_char:
                seen_char.add(cid)
                characters.append(ch)
        all_segs.extend(_normalize_qwen_segments(parsed.get("segments") or []))

    extra = {str(c.get("id") or c.get("name")): c for c in characters}
    presets = map_roles_to_presets(
        [{"id": "旁白", "gender": "中性", "age": "成年", "personality": "说书人"}] + characters
    )
    remapped: Dict[str, Dict[str, Any]] = {}
    segs, notes = postprocess_segments(
        all_segs, role_presets=presets, character_meta=extra, out_meta=remapped
    )
    for s in segs:
        presets[_norm_name(str(s.get("speaker") or ""))] = normalize_preset_id(
            str(s.get("preset") or DEFAULT_NARRATOR_PRESET)
        )
    table = build_character_table(segs, presets=presets, extra_meta=remapped)
    script = {
        "title": title,
        "model_used": model,
        "source_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "source_chars": len(text),
        "attribution_notes": notes,
        "characters": table,
        "role_presets": {row["id"]: row["preset"] for row in table},
        "segments": segs,
    }
    log(f"分析完成：{len(segs)} 个片段，{len(table)} 个角色")
    return script


def script_from_parts(
    text: str,
    segments: Sequence[Dict[str, Any]],
    *,
    title: Optional[str] = None,
    characters: Optional[Sequence[Dict[str, Any]]] = None,
    model_used: str = "",
) -> Dict[str, Any]:
    """Build a script dict from already-split segments (tests / resume)."""
    title = title or title_from_text(text)
    extra = {str(c.get("id") or c.get("name")): c for c in (characters or [])}
    presets = map_roles_to_presets(list(characters or []) + [
        {"id": "旁白", "gender": "中性", "age": "成年", "personality": "说书人"}
    ])
    remapped: Dict[str, Dict[str, Any]] = {}
    segs, notes = postprocess_segments(
        segments, role_presets=presets, character_meta=extra, out_meta=remapped
    )
    for s in segs:
        presets[_norm_name(str(s.get("speaker") or ""))] = normalize_preset_id(
            str(s.get("preset") or DEFAULT_NARRATOR_PRESET)
        )
    table = build_character_table(segs, presets=presets, extra_meta=remapped)
    return {
        "title": title,
        "model_used": model_used,
        "source_sha256": hashlib.sha256((text or "").encode("utf-8")).hexdigest(),
        "source_chars": len(text or ""),
        "attribution_notes": notes,
        "characters": table,
        "role_presets": {row["id"]: row["preset"] for row in table},
        "segments": segs,
    }


# ---------------------------------------------------------------------------
# Resume / progress helpers (used by the worker and the UI)
# ---------------------------------------------------------------------------


def segment_wav_path(segments_dir: Path, seg: Dict[str, Any]) -> Path:
    return Path(segments_dir) / f"{int(seg['id']):04d}.wav"


def pending_segments(
    segments: Sequence[Dict[str, Any]], segments_dir: Path
) -> List[Dict[str, Any]]:
    """Segments that still need synthesis (skip scene-breaks and existing wavs)."""
    pending = []
    for seg in segments:
        if is_scene_break(str(seg.get("text") or "")):
            continue
        if not (seg.get("tts_text") or "").strip():
            continue
        wav = segment_wav_path(segments_dir, seg)
        if wav.is_file() and wav.stat().st_size > 44:
            continue
        pending.append(seg)
    return pending


def write_json(path: Path, obj: Any) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def read_json(path: Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def tts_python(tts_root: Path) -> Path:
    root = Path(tts_root)
    win = root / "venv" / "Scripts" / "python.exe"
    if win.is_file():
        return win
    nix = root / "venv" / "bin" / "python"
    if nix.is_file():
        return nix
    raise FileNotFoundError(f"未找到 TTS 虚拟环境的 Python：{win}")


def default_prompt_wav(tts_root: Path) -> Path:
    return Path(tts_root) / DEFAULT_PROMPT_WAV


def default_model_dir(tts_root: Path) -> Path:
    return Path(tts_root) / DEFAULT_MODEL_DIR


def preset_ref_wav(preset_id: str, script: Dict[str, Any], tts_root: Path) -> Path:
    """Resolve the reference wav for a preset (custom if set, else bundled prompt)."""
    for row in script.get("characters") or []:
        if row.get("preset") == preset_id and row.get("ref_wav"):
            p = Path(str(row["ref_wav"]))
            if p.is_file():
                return p
    refs = migrate_preset_refs(script.get("preset_refs") or {})
    pid = normalize_preset_id(preset_id)
    if refs.get(pid):
        p = Path(str(refs[pid]))
        if p.is_file():
            return p
    # also try the raw id in case a custom key was stored as-is
    if refs.get(preset_id):
        p = Path(str(refs[preset_id]))
        if p.is_file():
            return p
    return default_prompt_wav(tts_root)


# ---------------------------------------------------------------------------
# IndexTTS2 engine: voice library of reference clips (no torch here)
# ---------------------------------------------------------------------------

ENGINE_INDEXTTS2 = "indextts2"
ENGINE_COSYVOICE2 = "cosyvoice2"
DEFAULT_ENGINE = ENGINE_INDEXTTS2
ENGINE_LABELS: Dict[str, str] = {
    ENGINE_INDEXTTS2: "IndexTTS2（克隆声线库，推荐）",
    ENGINE_COSYVOICE2: "CosyVoice2（旧版预设声线）",
}
DEFAULT_INDEXTTS_ROOT = Path(r"D:\workspace\king\indextts2")
INDEXTTS_VOICES_SUBDIR = Path("samples") / "voices"
VOICE_PROMPT_SUFFIX = "_prompt"
VOICES_JSON = "voices.json"
PROMPT_CLIP_SECONDS = 13.0
DEFAULT_NARRATOR_VOICE = "御姐音1"
# Keep IndexTTS2 (~9.5 GB peak) well clear of the 16 GB card.
VRAM_GUARD_MIB = 13 * 1024
SOURCE_AUDIO_EXTS = (".wav", ".mp3", ".m4a", ".flac", ".ogg", ".aac", ".mp4", ".mkv", ".webm", ".mov")

# Neutral, name-based descriptions for the clips that already exist.
SEED_VOICE_DESCRIPTIONS: Dict[str, Dict[str, str]] = {
    "御姐音1": {"description": "成熟御姐女声", "gender": "女"},
    "混响御姐音": {"description": "御姐女声，原音频带混响，克隆后略闷", "gender": "女"},
    "轻声少女音": {"description": "轻柔少女声", "gender": "女"},
    "蜘蛛女": {"description": "角色风格女声（蜘蛛女）", "gender": "女"},
    "坏心眼JK": {"description": "角色风格女声（坏心眼 JK）", "gender": "女"},
    "山里魅魔": {"description": "角色风格女声（山里魅魔）", "gender": "女"},
}


def normalize_engine(engine: Optional[str]) -> str:
    raw = (engine or "").strip().lower()
    if raw in ENGINE_LABELS:
        return raw
    if raw in {"index", "indextts", "index-tts", "index_tts2", "indextts-2"}:
        return ENGINE_INDEXTTS2
    if raw in {"cosy", "cosyvoice", "cosyvoice-2", "cosyvoice_2"}:
        return ENGINE_COSYVOICE2
    return DEFAULT_ENGINE


def indextts_voices_dir(indextts_root: Path) -> Path:
    return Path(indextts_root) / INDEXTTS_VOICES_SUBDIR


def indextts_python(indextts_root: Path) -> Path:
    root = Path(indextts_root)
    win = root / ".venv" / "Scripts" / "python.exe"
    if win.is_file():
        return win
    nix = root / ".venv" / "bin" / "python"
    if nix.is_file():
        return nix
    raise FileNotFoundError(f"未找到 IndexTTS2 虚拟环境的 Python：{win}")


def ensure_voices_json(voices_dir: Path) -> Path:
    """Create voices.json with seed descriptions for clips that exist, if missing.

    Existing files are never overwritten; a broken file is left for the user.
    """
    voices_dir = Path(voices_dir)
    path = voices_dir / VOICES_JSON
    if path.exists() or not voices_dir.is_dir():
        return path
    data: Dict[str, Any] = {}
    for clip in sorted(voices_dir.glob(f"*{VOICE_PROMPT_SUFFIX}.wav")):
        name = clip.stem[: -len(VOICE_PROMPT_SUFFIX)]
        if name in SEED_VOICE_DESCRIPTIONS:
            data[name] = dict(SEED_VOICE_DESCRIPTIONS[name])
    try:
        write_json(path, data)
    except OSError:
        pass
    return path


def load_voice_descriptions(voices_dir: Path) -> Dict[str, Dict[str, str]]:
    """voices.json → {name: {"description": ..., "gender": ...}}.

    Values may be a plain string (description only) or an object.
    """
    path = Path(voices_dir) / VOICES_JSON
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return {}
    out: Dict[str, Dict[str, str]] = {}
    if not isinstance(raw, dict):
        return out
    for key, val in raw.items():
        name = str(key).strip()
        if not name:
            continue
        if isinstance(val, str):
            out[name] = {"description": val.strip(), "gender": ""}
        elif isinstance(val, dict):
            out[name] = {
                "description": str(val.get("description") or val.get("desc") or "").strip(),
                "gender": str(val.get("gender") or "").strip(),
            }
    return out


def discover_voices(voices_dir: Path) -> List[Dict[str, str]]:
    """Every ``*_prompt.wav`` in *voices_dir*, sorted, with descriptions."""
    voices_dir = Path(voices_dir)
    if not voices_dir.is_dir():
        return []
    desc = load_voice_descriptions(voices_dir)
    voices = []
    for clip in voices_dir.glob(f"*{VOICE_PROMPT_SUFFIX}.wav"):
        if not clip.is_file():
            continue
        name = clip.stem[: -len(VOICE_PROMPT_SUFFIX)]
        if not name:
            continue
        meta = desc.get(name) or SEED_VOICE_DESCRIPTIONS.get(name) or {}
        voices.append({
            "name": name,
            "path": str(clip),
            "description": str(meta.get("description") or ""),
            "gender": str(meta.get("gender") or ""),
        })

    def key(v: Dict[str, str]) -> Tuple[int, str]:
        return (0 if v["name"] == DEFAULT_NARRATOR_VOICE else 1, v["name"])

    voices.sort(key=key)
    return voices


def untrimmed_voice_sources(voices_dir: Path) -> List[Path]:
    """Audio/video files dropped in *voices_dir* that have no ``*_prompt.wav`` yet."""
    voices_dir = Path(voices_dir)
    if not voices_dir.is_dir():
        return []
    out = []
    for p in sorted(voices_dir.iterdir()):
        if not p.is_file() or p.suffix.lower() not in SOURCE_AUDIO_EXTS:
            continue
        if p.stem.endswith(VOICE_PROMPT_SUFFIX):
            continue
        if (voices_dir / f"{p.stem}{VOICE_PROMPT_SUFFIX}.wav").exists():
            continue
        out.append(p)
    return out


def prompt_clip_start(duration_s: float, clip_s: float = PROMPT_CLIP_SECONDS) -> float:
    """Where to cut a reference clip: skip intros on long files, else from 0."""
    d = max(0.0, float(duration_s or 0.0))
    if d <= clip_s + 2:
        return 0.0
    # Long recordings usually open with music / intro; take ~1/4 in.
    start = d * 0.25 if d > 60 else min(2.0, d - clip_s)
    return round(max(0.0, min(start, d - clip_s)), 1)


def make_voice_prompt(src: Path, ffmpeg: Path, ffprobe: Optional[Path] = None,
                      clip_s: float = PROMPT_CLIP_SECONDS) -> Path:
    """Cut a mono 48 kHz 16-bit ``<stem>_prompt.wav`` from *src* (hidden ffmpeg)."""
    import subprocess
    import os as _os
    src = Path(src)
    dst = src.with_name(f"{src.stem}{VOICE_PROMPT_SUFFIX}.wav")
    kw: Dict[str, Any] = {}
    if _os.name == "nt":
        kw["creationflags"] = subprocess.CREATE_NO_WINDOW  # type: ignore[attr-defined]
    duration = 0.0
    probe = ffprobe or Path(ffmpeg).with_name("ffprobe" + Path(ffmpeg).suffix)
    try:
        r = subprocess.run(
            [str(probe), "-v", "error", "-show_entries", "format=duration", "-of",
             "default=noprint_wrappers=1:nokey=1", str(src)],
            capture_output=True, text=True, timeout=60, **kw,
        )
        duration = float((r.stdout or "0").strip() or 0)
    except (OSError, ValueError, subprocess.SubprocessError):
        duration = 0.0
    ss = prompt_clip_start(duration, clip_s)
    cmd = [str(ffmpeg), "-y", "-hide_banner", "-loglevel", "error",
           "-ss", str(ss), "-t", str(clip_s), "-i", str(src),
           "-vn", "-ac", "1", "-ar", "48000", "-sample_fmt", "s16", str(dst)]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=300, **kw)
    if r.returncode != 0 or not dst.is_file():
        raise RuntimeError(f"截取参考音频失败：{src.name} {(r.stderr or '')[-300:]}")
    return dst


def voice_choice_label(voice: Dict[str, str]) -> str:
    """「御姐音1 — 成熟御姐女声」."""
    name = str(voice.get("name") or "")
    desc = str(voice.get("description") or "").strip()
    return f"{name} — {desc}" if desc else name


def _row_is_female(row: Dict[str, Any]) -> bool:
    preset = normalize_preset_id(str(row.get("preset") or ""))
    return _is_female(str(row.get("gender") or ""), "") or preset in _FEMALE_PRESETS


def _row_is_male(row: Dict[str, Any]) -> bool:
    preset = normalize_preset_id(str(row.get("preset") or ""))
    return _is_male(str(row.get("gender") or ""), "") or preset in _MALE_PRESETS


def default_role_voices(
    characters: Sequence[Dict[str, Any]],
    voices: Sequence[Dict[str, str]],
    keep: Optional[Dict[str, str]] = None,
) -> Dict[str, str]:
    """Role id → voice name. 旁白 → 御姐音1; female roles cycle other female voices.

    Male roles use a voice marked 男 in voices.json if any; otherwise they fall
    back to the narrator voice (the user picks one in the table). Entries in
    *keep* that still exist win.
    """
    names = [v["name"] for v in voices]
    if not names:
        return {}
    keep = {k: v for k, v in (keep or {}).items() if v in names}
    narrator = DEFAULT_NARRATOR_VOICE if DEFAULT_NARRATOR_VOICE in names else names[0]
    female = [v["name"] for v in voices if "女" in (v.get("gender") or "") and v["name"] != narrator]
    male = [v["name"] for v in voices if "男" in (v.get("gender") or "")]
    others = [n for n in names if n != narrator]
    fi = mi = oi = 0
    out: Dict[str, str] = {}
    for row in characters:
        rid = str(row.get("id") or row.get("name") or "")
        if not rid:
            continue
        if rid in keep:
            out[rid] = keep[rid]
            continue
        if rid == "旁白":
            out[rid] = narrator
        elif _row_is_male(row) and not _row_is_female(row):
            if male:
                out[rid] = male[mi % len(male)]
                mi += 1
            else:
                out[rid] = narrator
        elif _row_is_female(row) and female:
            out[rid] = female[fi % len(female)]
            fi += 1
        elif others:
            out[rid] = others[oi % len(others)]
            oi += 1
        else:
            out[rid] = narrator
    return out


def apply_role_voices(
    segments: Sequence[Dict[str, Any]], role_voices: Dict[str, str]
) -> List[Dict[str, Any]]:
    """Stamp ``voice`` on each segment from the role → voice table."""
    narrator = role_voices.get("旁白") or ""
    out = []
    for seg in segments:
        s = dict(seg)
        sp = str(s.get("speaker") or "旁白")
        s["voice"] = role_voices.get(sp) or role_voices.get(_norm_name(sp)) or narrator
        out.append(s)
    return out


def resolve_voice_path(
    voice_name: str, voice_paths: Dict[str, str], fallback: str = ""
) -> str:
    p = voice_paths.get(voice_name or "") or voice_paths.get(fallback or "") or ""
    if p:
        return p
    for val in voice_paths.values():
        if val:
            return val
    return ""


def segment_signature(engine: str, seg: Dict[str, Any], ref: str = "") -> str:
    """Identity of a synthesized segment, so resume redoes it after voice changes."""
    blob = json.dumps(
        [normalize_engine(engine), str(seg.get("tts_text") or ""), str(ref or seg.get("voice") or seg.get("preset") or "")],
        ensure_ascii=False,
    )
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()[:16]


def invalidate_changed_segments(
    segments: Sequence[Dict[str, Any]], segments_dir: Path,
    expected: Dict[str, str], sig_file_name: str = "signatures.json",
) -> int:
    """Delete segment wavs whose stored signature differs from *expected*.

    Segment wavs without a stored signature (older runs) are redone too.
    *expected* is keyed by str(seg id).
    """
    segments_dir = Path(segments_dir)
    sig_path = segments_dir / sig_file_name
    stored: Dict[str, str] = {}
    if sig_path.is_file():
        try:
            stored = json.loads(sig_path.read_text(encoding="utf-8")) or {}
        except (OSError, json.JSONDecodeError):
            stored = {}
    removed = 0
    for seg in segments:
        sid = str(seg.get("id"))
        if sid not in expected:
            continue
        wav = segment_wav_path(segments_dir, seg)
        if wav.is_file() and stored.get(sid) != expected[sid]:
            try:
                wav.unlink()
                removed += 1
            except OSError:
                pass
    return removed


def save_segment_signature(segments_dir: Path, seg_id: Any, sig: str,
                           sig_file_name: str = "signatures.json") -> None:
    sig_path = Path(segments_dir) / sig_file_name
    data: Dict[str, str] = {}
    if sig_path.is_file():
        try:
            data = json.loads(sig_path.read_text(encoding="utf-8")) or {}
        except (OSError, json.JSONDecodeError):
            data = {}
    data[str(seg_id)] = sig
    write_json(sig_path, data)


def ollama_loaded_models(host: str = DEFAULT_OLLAMA_HOST, timeout: float = 5.0) -> List[str]:
    try:
        with urllib.request.urlopen(host.rstrip("/") + "/api/ps", timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except (OSError, ValueError, urllib.error.URLError):
        return []
    return [str(m.get("name") or m.get("model")) for m in data.get("models") or [] if m.get("name") or m.get("model")]


def ollama_unload_all(host: str = DEFAULT_OLLAMA_HOST, timeout: float = 30.0) -> List[str]:
    """Ask Ollama to drop every loaded model from VRAM (keep_alive=0)."""
    unloaded = []
    for name in ollama_loaded_models(host):
        payload = json.dumps({"model": name, "keep_alive": 0}).encode("utf-8")
        req = urllib.request.Request(
            host.rstrip("/") + "/api/generate", data=payload,
            headers={"Content-Type": "application/json"}, method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                resp.read()
            unloaded.append(name)
        except (OSError, urllib.error.URLError):
            pass
    return unloaded
