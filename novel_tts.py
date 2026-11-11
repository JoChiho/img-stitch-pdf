# -*- coding: utf-8 -*-
"""Novel TTS pipeline helpers (no torch / no CosyVoice imports).

Qwen (via local Ollama) splits a novel into narration / dialogue segments;
rule-based post-processing fixes speaker attribution, maps roles onto
voice presets, and prepares text for CosyVoice2 instruct2. The actual
synthesis runs in ``novel_tts_worker.py`` under the TTS venv.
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
    "narrator": {
        "label": "旁白（说书）",
        "gender": "中性",
        "age": "成年",
        "instruct": "用温和沉稳的讲述语气，稍微慢一点，像说书先生讲故事。<|endofprompt|>",
    },
    "goddess": {
        "label": "御姐女声（主角）",
        "gender": "女",
        "age": "成熟",
        "instruct": "请用成熟御姐的女声：声音偏低、冷静从容，带一点慵懒和若有若无的调侃，性感但不夸张。<|endofprompt|>",
    },
    "partner": {
        "label": "可爱女声（搭档）",
        "gender": "女",
        "age": "年轻",
        "instruct": "请用偏年轻可爱的女声，语气轻快一些，带点俏皮和嗔怪，和御姐声形成反差。<|endofprompt|>",
    },
    "villager_elder": {
        "label": "年长男声（村民）",
        "gender": "男",
        "age": "年长",
        "instruct": "请用偏年长的男性声音，沉稳，略显疲惫和沙哑。<|endofprompt|>",
    },
    "villager_youth": {
        "label": "年轻男声（村民）",
        "gender": "男",
        "age": "年轻",
        "instruct": "请用年轻男性的声音，语气比较急、有冲劲。<|endofprompt|>",
    },
    "villager_woman": {
        "label": "年轻女声（村民）",
        "gender": "女",
        "age": "年轻",
        "instruct": "请用年轻女性的声音，带着惊慌或敬畏，声音可以略紧。<|endofprompt|>",
    },
    "crowd": {
        "label": "人群短呼",
        "gender": "混声",
        "age": "不定",
        "instruct": "请用男性嗓音，像人群中突然发出的短促惊呼。<|endofprompt|>",
    },
}

PRESET_IDS: Tuple[str, ...] = tuple(VOICE_PRESETS.keys())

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


def title_from_text(text: str, fallback: str = "未命名") -> str:
    title = first_nonempty_line(text)
    if not title or title in {"完", "全文完", "终"}:
        return fallback
    if len(title) > 60:
        title = title[:60].rstrip("，,。．.、；;：:")
    return title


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


def build_instruct(preset_id: str, emotion: str = "") -> str:
    preset = VOICE_PRESETS.get(preset_id) or VOICE_PRESETS["narrator"]
    base = preset["instruct"]
    suf = EMOTION_SUFFIX.get(emotion or "", "")
    if suf:
        return base.replace("<|endofprompt|>", suf + "<|endofprompt|>")
    return base


# ---------------------------------------------------------------------------
# Role → preset mapping
# ---------------------------------------------------------------------------

_NARRATOR_NAMES = {"narrator", "旁白", "叙述", "叙述者", "解说", "旁白者", "作者"}
_CROWD_NAMES = {"crowd", "人群", "众人", "群众", "村民们", "人群惊呼", "齐声"}
_GODDESS_HINTS = ("goddess", "女神", "御姐", "女帝", "女王", "女皇", "女主")
_PARTNER_HINTS = ("partner", "搭档", "同伴", "伴侣", "女伴")
_ELDER_HINTS = ("中年", "老年", "年长", "偏上", "mature", "elder", "old", "大叔", "老爷")
_YOUTH_HINTS = ("青年", "年轻", "少年", "young", "小伙")
_MATURE_F_HINTS = ("成熟", "御姐", "adult", "二十")
_CUTE_HINTS = ("可爱", "俏皮", "cute", "少女")


def _norm_name(name: str) -> str:
    return re.sub(r"\s+", "", (name or "").strip())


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


def suggest_preset(
    speaker: str,
    *,
    gender: str = "",
    age: str = "",
    personality: str = "",
    already: Optional[Dict[str, str]] = None,
) -> str:
    """Map a named role onto a voice preset, consistently within a book."""
    already = already or {}
    key = _norm_name(speaker) or "旁白"
    if key in already:
        return already[key]
    low = key.lower()
    blob = f"{key}{gender}{age}{personality}"

    if low in _NARRATOR_NAMES or key in _NARRATOR_NAMES or "旁白" in key:
        return "narrator"
    if low in _CROWD_NAMES or any(k in key for k in ("人群", "众人", "群众")):
        return "crowd"
    if any(h in low or h in key for h in _GODDESS_HINTS):
        return "goddess"
    if any(h in low or h in key for h in _PARTNER_HINTS):
        return "partner"

    female = _is_female(gender, blob)
    male = _is_male(gender, blob)
    older = any(h in (age + personality + key) for h in _ELDER_HINTS)
    younger = any(h in (age + personality + key) for h in _YOUTH_HINTS)
    mature_f = any(h in (age + personality + key) for h in _MATURE_F_HINTS)
    cute = any(h in (age + personality + key) for h in _CUTE_HINTS)

    used = set(already.values())
    if female and (mature_f or older or any(h in blob for h in _GODDESS_HINTS)):
        return "goddess" if "goddess" not in used else "partner"
    if female and cute and "goddess" in used:
        return "partner"
    if female and younger:
        return "villager_woman" if "goddess" in used or "partner" in used else "partner"
    if female:
        # First unnamed female lead tends to be the 御姐 if no goddess yet
        # and personality sounds like a main character; otherwise villager.
        if "goddess" not in used and any(k in blob for k in ("主", "大人", "陛下")):
            return "goddess"
        return "villager_woman"
    if male and older:
        return "villager_elder"
    if male:
        return "villager_youth"
    return "narrator" if not speaker else "villager_youth"


def map_roles_to_presets(characters: Sequence[Dict[str, Any]]) -> Dict[str, str]:
    """Assign presets to every character, first-seen wins (stable within a book)."""
    mapping: Dict[str, str] = {}
    # narrator first if present, then others in listed order
    ordered = list(characters)
    ordered.sort(key=lambda c: 0 if _norm_name(str(c.get("id") or c.get("name") or "")) in _NARRATOR_NAMES else 1)
    for ch in ordered:
        name = str(ch.get("id") or ch.get("name") or "").strip()
        if not name:
            continue
        mapping[_norm_name(name)] = suggest_preset(
            name,
            gender=str(ch.get("gender") or ""),
            age=str(ch.get("age") or ""),
            personality=str(ch.get("personality") or ch.get("hints") or ""),
            already=mapping,
        )
        # also record raw name
        mapping[name] = mapping[_norm_name(name)]
    return mapping


# ---------------------------------------------------------------------------
# Post-processing
# ---------------------------------------------------------------------------

_VILLAGER_CYCLE = ("villager_elder", "villager_youth", "villager_woman")


def _speaker_key(seg: Dict[str, Any]) -> str:
    return _norm_name(str(seg.get("speaker") or "旁白"))


def postprocess_segments(
    segments: Sequence[Dict[str, Any]],
    *,
    role_presets: Optional[Dict[str, str]] = None,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Apply quote heuristics, crowd rotation, tts cleanup. Returns (segs, notes)."""
    notes: List[str] = []
    segs = [dict(s) for s in segments]
    presets = dict(role_presets or {})

    # 1) Ensure ids / types / quote-based speaker repairs.
    special_lead = None
    special_partner = None
    for name, preset in presets.items():
        if preset == "goddess" and special_lead is None:
            special_lead = name
        elif preset == "partner" and special_partner is None:
            special_partner = name

    # Infer special names from existing assignments if mapping is empty.
    if special_lead is None:
        for s in segs:
            if quote_kind(str(s.get("text") or "")) == "book":
                special_lead = _speaker_key(s)
                if special_lead and special_lead not in _NARRATOR_NAMES:
                    presets.setdefault(_norm_name(special_lead), "goddess")
                    break
        special_lead = special_lead or "goddess"
    if special_partner is None:
        for name, preset in presets.items():
            if preset == "partner":
                special_partner = name
                break
        if special_partner is None:
            special_partner = "partner"
            presets.setdefault("partner", "partner")

    in_epilogue = False
    book_index_after_break = 0
    villager_i = 0

    def next_villager() -> str:
        nonlocal villager_i
        p = _VILLAGER_CYCLE[villager_i % 3]
        villager_i += 1
        return p

    # Pre-count book-quote lines after the first scene break, to decide alternation.
    saw_break = False
    epilogue_book_lines = 0
    for s in segs:
        if is_scene_break(str(s.get("text") or "")):
            saw_break = True
            continue
        if saw_break and quote_kind(str(s.get("text") or "")) == "book":
            epilogue_book_lines += 1

    for i, seg in enumerate(segs):
        text = str(seg.get("text") or "")
        typ = seg.get("type") or ("dialogue" if quote_kind(text) else "narration")
        if typ not in ("narration", "dialogue"):
            typ = "dialogue" if quote_kind(text) else "narration"
        seg["type"] = typ
        if is_scene_break(text):
            in_epilogue = True
            seg["type"] = "narration"
            seg["speaker"] = "narrator"
            presets.setdefault("narrator", "narrator")
            seg["preset"] = "narrator"
            seg["emotion"] = seg.get("emotion") or "停顿"
            seg["tts_text"] = ""
            seg["id"] = i + 1
            continue

        kind = quote_kind(text)
        speaker = str(seg.get("speaker") or ("narrator" if typ == "narration" else "crowd"))
        key = _norm_name(speaker)
        preset = presets.get(key) or presets.get(speaker)

        if typ == "narration" or (not kind and typ != "dialogue"):
            # narration should stay narrator unless it's clearly a spoken line
            if typ == "narration":
                speaker = "narrator"
                preset = "narrator"
        elif kind == "corner":
            # Humans / townspeople. Never goddess / partner.
            if preset in {"goddess", "partner", "narrator", None}:
                if is_choral_or_gasp(text):
                    speaker, preset = "crowd", "crowd"
                else:
                    # keep named villager if already a villager preset
                    if preset not in _VILLAGER_CYCLE:
                        speaker, preset = f"villager_{villager_i}", next_villager()
                        # if it had a proper name, bind that name to the villager preset
                        if key and key not in _NARRATOR_NAMES and key not in _GODDESS_HINTS:
                            presets[key] = preset
                            speaker = key or speaker
                notes.append(f"「」台词「{strip_wrapping_quotes(text)[:12]}」归入村民/人群（原 {seg.get('speaker')}）")
            elif is_choral_or_gasp(text):
                speaker, preset = "crowd", "crowd"
        elif kind == "book":
            # Special / non-human layer (goddess etc.)
            if in_epilogue and epilogue_book_lines >= 2:
                # 1-based: odd → lead, even → partner (matches 2nd/4th/6th = partner)
                book_index_after_break += 1
                if book_index_after_break % 2 == 1:
                    speaker, preset = special_lead, "goddess"
                else:
                    speaker, preset = special_partner, "partner"
            else:
                if preset not in {"goddess", "partner"}:
                    speaker, preset = special_lead, "goddess"
                    notes.append(f"『』台词归入特殊声线 {speaker}")
                else:
                    speaker = special_lead if preset == "goddess" else special_partner

        if typ == "narration" and not kind:
            speaker, preset = "narrator", "narrator"
            if not seg.get("emotion"):
                if i == 0:
                    seg["emotion"] = "引题"
                elif strip_wrapping_quotes(text) in {"完", "全文完", "终"}:
                    seg["emotion"] = "收束"
                else:
                    seg["emotion"] = "平静"

        presets[_norm_name(speaker)] = preset or "narrator"
        seg["speaker"] = speaker
        seg["preset"] = preset or presets.get(_norm_name(speaker), "narrator")
        seg["emotion"] = seg.get("emotion") or "平静"
        seg["tts_text"] = tts_text(text, typ)
        seg["id"] = i + 1

    # 2) Rotate individual lines that Qwen dumped on "crowd".
    rotated = 0
    for seg in segs:
        if seg.get("preset") != "crowd":
            continue
        text = str(seg.get("text") or "")
        if is_scene_break(text) or is_choral_or_gasp(text):
            continue
        if quote_kind(text) == "book":
            continue
        # Individual spoken line mis-tagged as crowd.
        preset = next_villager()
        name = _speaker_key(seg)
        if name in _CROWD_NAMES or name == "crowd":
            name = f"villager_{rotated + 1}"
        seg["speaker"] = name
        seg["preset"] = preset
        presets[_norm_name(name)] = preset
        rotated += 1
    if rotated:
        notes.append(f"将 {rotated} 句被标成人群的单人台词轮换到年长/年轻/女性村民声线。")

    # 3) Re-number after any empty drops? keep all, including pause-only.
    for i, seg in enumerate(segs, 1):
        seg["id"] = i
        if "tts_text" not in seg:
            seg["tts_text"] = tts_text(str(seg.get("text") or ""), str(seg.get("type") or "narration"))

    return segs, notes


def build_character_table(
    segments: Sequence[Dict[str, Any]],
    *,
    presets: Optional[Dict[str, str]] = None,
    extra_meta: Optional[Dict[str, Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    presets = presets or {}
    extra_meta = extra_meta or {}
    counts: Counter = Counter()
    first_preset: Dict[str, str] = {}
    for seg in segments:
        if is_scene_break(str(seg.get("text") or "")):
            continue
        sp = str(seg.get("speaker") or "narrator")
        counts[sp] += 1
        first_preset.setdefault(sp, str(seg.get("preset") or presets.get(_norm_name(sp)) or "narrator"))
    rows: List[Dict[str, Any]] = []
    # stable order: narrator, goddess, partner, then others by first appearance
    order = list(first_preset.keys())
    def sort_key(name: str) -> Tuple[int, int]:
        p = first_preset.get(name, "narrator")
        try:
            return (PRESET_IDS.index(p) if p in PRESET_IDS else 99, order.index(name))
        except ValueError:
            return (99, 0)

    for name in sorted(first_preset, key=sort_key):
        preset = first_preset[name]
        info = VOICE_PRESETS.get(preset, {})
        meta = extra_meta.get(name) or extra_meta.get(_norm_name(name)) or {}
        rows.append({
            "id": name,
            "name": meta.get("name") or name,
            "gender": meta.get("gender") or info.get("gender") or "",
            "age": meta.get("age") or info.get("age") or "",
            "personality": meta.get("personality") or "",
            "preset": preset,
            "preset_label": info.get("label") or preset,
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
        if key in role_presets or str(s.get("speaker")) in role_presets:
            preset = role_presets.get(key) or role_presets.get(str(s.get("speaker")))
            if preset in VOICE_PRESETS:
                s["preset"] = preset
        out.append(s)
    return out


# ---------------------------------------------------------------------------
# Qwen / Ollama
# ---------------------------------------------------------------------------

SYSTEM_PROMPT = """你是中文有声书脚本标注器。只输出一个 JSON 对象，不要 markdown，不要解释。
格式：
{"characters":[{"id":"角色名","gender":"男或女或中性","age":"大致年龄或空","personality":"短评"}],"segments":[{"type":"narration或dialogue","speaker":"角色名","text":"原文句子","emotion":"情绪词"}]}

硬性规则：
1. 保留原文，不要改写、不要合并不同引号里的台词，也不要漏句。标题和末尾的“完”可作为 narration。分隔符（如☆☆☆、第X章）单独一条 narration，speaker 为 narrator，text 保持原样。
2. type=narration：旁白、叙述、场景描写。speaker 一律为 narrator。
3. type=dialogue：带引号的台词或呼喊。
4. 引号约定（若正文使用了这些引号）：
   - 「」是人类/村民/人群的台词，不要标成神或旁白。
   - 『』是特殊声线（神、内心、非人类等）。若出现分隔符☆☆☆，在此之前的『』属于同一位“主神/主角（特殊）”；之后的『』是两位角色对谈：第1、3、5、7…句仍是那位主神/扮演者，第2、4、6…句是其搭档。
5. characters 列出旁白之外所有说过话的角色，并尽量标注 gender / age，便于配音。人群用 id=crowd。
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
            "speaker": str(item.get("speaker") or ("narrator" if typ == "narration" else "crowd")),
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
        user = "请把下面这篇（或其中一段）完整切成 segments。若这是长文的一段，不要重复已出现的标题。\n\n" + chunk
        parsed = ollama_chat_json(user, model=model, host=host)
        for ch in parsed.get("characters") or []:
            if not isinstance(ch, dict):
                continue
            cid = str(ch.get("id") or ch.get("name") or "").strip()
            if cid and cid not in seen_char:
                seen_char.add(cid)
                characters.append(ch)
        all_segs.extend(_normalize_qwen_segments(parsed.get("segments") or []))

    presets = map_roles_to_presets(
        [{"id": "narrator", "gender": "中性", "age": "成年", "personality": "说书人"}] + characters
    )
    segs, notes = postprocess_segments(all_segs, role_presets=presets)
    # refresh presets from final segments
    for s in segs:
        presets[_norm_name(str(s.get("speaker") or ""))] = str(s.get("preset") or "narrator")
    extra = {str(c.get("id") or c.get("name")): c for c in characters}
    table = build_character_table(segs, presets=presets, extra_meta=extra)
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
    presets = map_roles_to_presets(list(characters or []) + [
        {"id": "narrator", "gender": "中性", "age": "成年"}
    ])
    segs, notes = postprocess_segments(segments, role_presets=presets)
    for s in segs:
        presets[_norm_name(str(s.get("speaker") or ""))] = str(s.get("preset") or "narrator")
    extra = {str(c.get("id") or c.get("name")): c for c in (characters or [])}
    table = build_character_table(segs, presets=presets, extra_meta=extra)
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
    refs = script.get("preset_refs") or {}
    if refs.get(preset_id):
        p = Path(str(refs[preset_id]))
        if p.is_file():
            return p
    return default_prompt_wav(tts_root)
