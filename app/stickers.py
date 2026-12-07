from __future__ import annotations

import json
import random
import re
from dataclasses import dataclass
from pathlib import Path


CUE_KEYWORDS: dict[str, tuple[str, ...]] = {
    "开心": ("开心", "高兴", "哈哈", "好耶", "谢谢", "喜欢", "不错", "棒"),
    "得意": ("厉害", "当然", "最强", "得意", "自信", "服了吧"),
    "无语": ("无语", "离谱", "算了", "看不懂", "嫌弃", "随便"),
    "吐槽": ("吐槽", "离谱", "搞笑", "臭", "离谱"),
    "震惊": ("震惊", "居然", "天哪", "没想到", "什么"),
    "疑惑": ("为什么", "不懂", "怎么", "疑惑", "压力"),
    "着急": ("着急", "快", "来不及", "赶", "崩溃"),
    "心虚": ("心虚", "糊弄", "编一个", "紧张", "应付"),
    "拒绝": ("不要", "不行", "拒绝", "别看", "别给"),
    "慌张": ("慌", "糟糕", "害怕", "对不起", "抱歉", "错了"),
    "道歉": ("对不起", "抱歉", "错了", "原谅"),
    "吃饭": ("吃饭", "饿了", "宵夜", "token", "投喂"),
    "睡觉": ("睡觉", "困了", "晚安", "休息", "累了"),
    "学习": ("学习", "上课", "作业", "复习", "考试"),
    "认真": ("认真", "解释", "回答", "问题", "帮忙"),
    "打招呼": ("你好", "嗨", "早上好", "晚上好", "在吗"),
    "开心": ("开心", "高兴", "哈哈", "好呀", "谢谢", "喜欢"),
}

CORE_TAGS = (
    "开心",
    "得意",
    "无语",
    "吐槽",
    "震惊",
    "疑惑",
    "着急",
    "拒绝",
    "慌张",
    "道歉",
    "吃饭",
    "睡觉",
    "学习",
    "认真",
    "打招呼",
)


@dataclass(frozen=True)
class Sticker:
    id: str
    path: Path
    description: str
    tags: tuple[str, ...]


class StickerLibrary:
    def __init__(self, library_path: str | Path):
        self.path = Path(library_path)
        self.root = self.path.parent
        self.stickers: list[Sticker] = []
        if not self.path.exists():
            return
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        for item in raw.get("stickers", []):
            sticker_id = str(item.get("id") or "").strip()
            relative_file = str(item.get("file") or "").strip()
            if not sticker_id or not relative_file:
                continue
            file_path = (self.root / relative_file).resolve()
            if not file_path.is_file():
                continue
            self.stickers.append(
                Sticker(
                    id=sticker_id.lower(),
                    path=file_path,
                    description=str(item.get("description") or ""),
                    tags=tuple(str(tag) for tag in item.get("tags", []) if str(tag)),
                )
            )

    def match_md5(self, md5: str) -> Sticker | None:
        wanted = (md5 or "").lower()
        return next((sticker for sticker in self.stickers if sticker.id == wanted), None)

    def tag_catalog(self) -> list[str]:
        available = {tag for sticker in self.stickers for tag in sticker.tags}
        return [tag for tag in CORE_TAGS if tag in available]

    def choose_by_tag(
        self,
        tag: str,
        context: str = "",
        excluded_ids: set[str] | None = None,
    ) -> Sticker | None:
        wanted = (tag or "").strip().casefold()
        excluded = {item.lower() for item in (excluded_ids or set())}
        candidates = [
            sticker
            for sticker in self.stickers
            if sticker.id not in excluded
            and any(tag.casefold() == wanted or wanted in tag.casefold() for tag in sticker.tags)
        ]
        if not candidates:
            return None
        if context:
            scored = []
            for sticker in candidates:
                score = sum(
                    2
                    for cue in CUE_KEYWORDS.get(tag, ())
                    if cue.casefold() in context.casefold()
                )
                scored.append((score, random.random(), sticker))
            scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
            return scored[0][2]
        return random.choice(candidates)

    def choose(
        self,
        context: str,
        excluded_ids: set[str] | None = None,
        min_score: int = 2,
    ) -> Sticker | None:
        text = (context or "").casefold()
        excluded = {item.lower() for item in (excluded_ids or set())}
        ranked: list[tuple[int, float, Sticker]] = []
        for sticker in self.stickers:
            if sticker.id in excluded:
                continue
            score = 0
            for tag in sticker.tags:
                if tag.casefold() in text:
                    score += 3
                for cue in CUE_KEYWORDS.get(tag, ()):
                    if cue.casefold() in text:
                        score += 2
            if score >= min_score:
                ranked.append((score, random.random(), sticker))
        if not ranked:
            return None
        ranked.sort(key=lambda item: (item[0], item[1]), reverse=True)
        return ranked[0][2]


def extract_sticker_md5(content: str) -> str:
    match = re.search(r'\bmd5\s*=\s*["\']([0-9a-fA-F]{32})["\']', content or "")
    return match.group(1).lower() if match else ""

