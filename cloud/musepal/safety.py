"""Local screening for MusePal titles, lyrics and vocal transcripts."""

import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class SafetyResult:
    ok: bool
    reasons: list[str]


MAX_CHARS = 2000
_WORDS = Path(__file__).with_name("safety_words")
_ALLOWED = re.compile(r"""[a-zA-Z0-9\u3400-\u9fff\s.,!?:;'"/()\[\]@#%&+_—…\-，。！？、；：“”‘’《》]*""")
_SEPARATOR = r"[\W_]*"
_PRIVATE = re.compile(
    r"[\w.%+-]+@[\w.-]+\.[a-z]{2,}|https?://|www\.|[a-z0-9-]+\.(?:com|org|net|edu|io|cn)(?![a-z0-9])"
    r"|(?<!\d)(?:\d[\s().-]*){6,14}\d(?!\d)"
    r"|[零〇一二两三四五六七八九幺](?:[ \-、]*[零〇一二两三四五六七八九幺]){6,}"
    r"|(?<![a-z0-9])\d{1,6}\s+(?:(?:[a-z]+|\d+(?:st|nd|rd|th))\s+){1,4}"
    r"(?:street|st|avenue|ave|road|rd|lane|ln|boulevard|blvd|drive|dr|court|ct)(?![a-z0-9])"
    r"|[\u3400-\u9fff]{1,20}(?:路|街|巷|大道|弄)\s*[零〇一二两三四五六七八九十百千\d]+\s*[号號]"
    r"|(?:微信号|微信號|加我微信|我的微信|qq号|qq號|我的qq)"
    r"\s*(?:是|叫|为|為)?\s*[:：]?\s*@?[a-z0-9][a-z0-9_.-]{2,}"
    r"|(?<![a-z])(?:wechat|telegram|instagram|discord)\s*(?:id|handle|username)?\s*"
    r"(?:[:=]\s*@?|@)[a-z0-9][a-z0-9_.-]{2,}",
    re.I,
)


def _pattern(phrases):
    patterns = []
    for phrase in phrases.split("|"):
        letters = phrase.replace(" ", "")
        pattern = _SEPARATOR.join(re.escape(c) for c in letters)
        if letters.isascii():
            pattern = rf"(?<![a-z]){pattern}(?![a-z])"
        patterns.append(pattern)
    return re.compile("|".join(patterns), re.I)


def _load_rules():
    rules = []
    for language in ("en", "zh"):
        for line in (_WORDS / f"{language}.txt").read_text(encoding="utf-8").splitlines():
            if not line.strip() or line.startswith("#"):
                continue
            category, phrases = line.split(maxsplit=1)
            rules.append((category, _pattern(phrases)))
    return rules


_RULES = _load_rules()
# Distinguish the slur from the verb in phrases such as "retard growth".
_RULES.append(("hate", re.compile(
    r"^\W*retards?\W*$|(?<![a-z])(?:a|you|these|those|that|the)\s+retards?(?![a-z])"
    r"|(?:个|個|是|像)\s*retards?(?![a-z])", re.I)))
_SOFTEN = []
for line in (_WORDS / "soften.txt").read_text(encoding="utf-8").splitlines():
    if line.strip() and not line.startswith("#"):
        replacement, phrases = line.split(maxsplit=1)
        _SOFTEN.append((replacement, _pattern(phrases)))
_FULLWIDTH = str.maketrans({c: c - 0xFEE0 for c in range(0xFF01, 0xFF5F)})
# Standalone Chinese exclamations; leave 体操, 操场 and 我操控 intact.
_SOFTEN.append(("哎呀", re.compile(r"(?<!\w)(?:我操|操)(?!\w)")))


def check_text(text: str) -> SafetyResult:
    if len(text) > MAX_CHARS:
        return SafetyResult(False, ["too_long"])
    normalized = unicodedata.normalize("NFKC", text).lower()
    reasons = []
    if not normalized.strip():
        reasons.append("empty")
    if not _ALLOWED.fullmatch(normalized):
        reasons.append("unsupported_character")
    if _PRIVATE.search(normalized):
        reasons.append("personal_info")
    for category, pattern in _RULES:
        if category not in reasons and pattern.search(normalized):
            reasons.append(category)
    if any(pattern.search(normalized) for _, pattern in _SOFTEN):
        reasons.append("profanity")
    return SafetyResult(not reasons, reasons)


def prepare_lyric_line(text: str) -> str | None:
    """Return approved words to sing, or None if the line needs a safe fallback."""
    result = check_text(text)
    if result.ok:
        return text
    if result.reasons != ["profanity"]:
        return None
    # Match full-width Latin spellings without changing punctuation or names elsewhere.
    for replacement, pattern in _SOFTEN:
        for match in reversed(list(pattern.finditer(text.translate(_FULLWIDTH)))):
            text = text[:match.start()] + replacement + text[match.end():]
    return text if check_text(text).ok else None


def prepare_lyrics(draft: str) -> str:
    """Preserve the song structure and replace blocked lines with a safe lyric."""
    lines = draft.split("\n")
    for index, line in enumerate(lines):
        if line.strip() and line not in ("[Verse]", "[Chorus]", "[Instrumental]"):
            lines[index] = prepare_lyric_line(line) or "小星星眨眼睛"
    return "\n".join(lines)
