"""Step ③c: lyrics that fit the hummed phrases.

Each sung Chinese character is one syllable, so we aim for one character per hummed note.
For now lyrics come from a small hand-written, kid-safe bank (no LLM yet); an LLM writer
can replace `write_lyrics` later, and its output must go through the safety check (⑤).
"""

from __future__ import annotations

from .transcribe import Transcription

# Short kid-safe lines grouped by length (characters = syllables), per theme.
BANK: dict[str, dict[int, list[str]]] = {
    "star": {
        3: ["亮晶晶", "眨眼睛", "小星星"],
        4: ["天上星星", "闪闪发光", "晚安月亮"],
        5: ["小星星亮晶", "挂在天空上", "陪我进梦乡"],
        6: ["一闪一闪亮晶", "满天都是星星", "月亮笑眯眯地"],
        7: ["一闪一闪亮晶晶", "好像许多小眼睛", "轻轻唱歌给你听"],
        8: ["小小星星挂在天上", "每天晚上陪我睡觉"],
    },
    "animal": {
        3: ["小兔子", "跳一跳", "汪汪汪"],
        4: ["小猫喵喵", "小狗汪汪", "一起玩耍"],
        5: ["小兔蹦蹦跳", "小鸭嘎嘎叫", "大家一起笑"],
        6: ["森林里的朋友", "小熊爱吃蜂蜜", "一起去郊游吧"],
        7: ["小猫小狗做朋友", "动物园里真热闹", "大象鼻子长又长"],
        8: ["我们一起唱歌跳舞", "小鸟飞到大树上面"],
    },
}


def _line(theme: str, n: int, i: int) -> str:
    bank = BANK.get(theme, BANK["star"])
    if n in bank:
        opts = bank[n]
        return opts[i % len(opts)]
    # nearest available length, padded with "啦" or trimmed
    k = min(bank, key=lambda L: abs(L - n))
    s = bank[k][i % len(bank[k])]
    return (s + "啦" * n)[:n]


def write_lyrics(tr: Transcription, theme: str = "star", repeats: int = 2) -> str:
    """Verse = one line per hummed phrase; chorus repeats the verse melody shape."""
    counts = [max(3, min(8, len(p))) for p in tr.phrases] or [5]
    verse = [_line(theme, c, i) for i, c in enumerate(counts)]
    chorus = [_line(theme, c, i + 1) for i, c in enumerate(counts)]
    parts = ["[Verse]", *verse, "", "[Chorus]", *chorus]
    if repeats > 1:
        parts += ["", "[Verse]", *verse]
    return "\n".join(parts)
