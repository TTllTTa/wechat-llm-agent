from __future__ import annotations

import getpass
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class WeChatConfig:
    data_dir: Path | None
    account: str | None


@dataclass(frozen=True)
class DeepSeekConfig:
    api_key_env: str
    base_url: str
    model: str
    temperature: float
    timeout_seconds: int


@dataclass(frozen=True)
class SafetyConfig:
    dry_run: bool
    allowed_contacts: tuple[str, ...]
    master_contacts: tuple[str, ...]
    priority_contacts: tuple[str, ...]
    master_reply_names: tuple[str, ...]
    ignored_contacts: tuple[str, ...]
    allow_groups: bool
    group_trigger_names: tuple[str, ...]
    normal_group_consider_without_trigger: bool
    max_message_age_seconds: int
    startup_unread_catchup_minutes: int
    quiet_hours: tuple[str, str] | None


@dataclass(frozen=True)
class ReplyConfig:
    trigger_prefix: str
    history_limit: int
    reply_delay_seconds: tuple[float, float]
    segment_delay_seconds: tuple[float, float]
    max_segments: int
    max_chars_per_segment: int
    min_seconds_between_replies: int
    max_replies_per_hour: int
    defer_while_fullscreen: bool
    defer_max_seconds: int


@dataclass(frozen=True)
class LongTermMemoryConfig:
    enabled: bool
    relevant_history_limit: int
    max_relevant_chars: int


@dataclass(frozen=True)
class ExpressionConfig:
    enabled: bool
    emoji_probability: float
    max_emojis_per_reply: int
    stickers_enabled: bool


@dataclass(frozen=True)
class GrowthConfig:
    enabled: bool
    update_every_sent: int
    history_limit: int
    max_journal_chars: int
    max_contact_memory_chars: int


@dataclass(frozen=True)
class GroupProfileConfig:
    matches: tuple[str, ...]
    profile: Path
    consider_without_trigger: bool
    directed_terms: tuple[str, ...]
    inferred_reply_probability: float


@dataclass(frozen=True)
class PathConfig:
    persona: Path
    style_examples: Path
    growth: Path
    stickers: Path
    incoming_images: Path
    database: Path
    listener_watermark: Path
    log: Path


@dataclass(frozen=True)
class AppConfig:
    source_path: Path
    wechat: WeChatConfig
    deepseek: DeepSeekConfig
    safety: SafetyConfig
    reply: ReplyConfig
    long_term_memory: LongTermMemoryConfig
    expression: ExpressionConfig
    growth: GrowthConfig
    group_profiles: tuple[GroupProfileConfig, ...]
    paths: PathConfig


def _resolve(path: str | Path, config_path: Path) -> Path:
    value = Path(path)
    return value if value.is_absolute() else (config_path.parent / value).resolve()


def _pair(value: Any, name: str) -> tuple[float, float]:
    if not isinstance(value, list) or len(value) != 2:
        raise ValueError(f"{name} 必须是两个数字构成的数组")
    low, high = float(value[0]), float(value[1])
    if low < 0 or high < low:
        raise ValueError(f"{name} 的范围无效")
    return low, high


def load_config(path: str | Path = PROJECT_ROOT / "config.json") -> AppConfig:
    config_path = Path(path).resolve()
    raw = json.loads(config_path.read_text(encoding="utf-8"))

    wechat_raw = raw.get("wechat", {})
    wechat = WeChatConfig(
        data_dir=(
            _resolve(wechat_raw["data_dir"], config_path)
            if wechat_raw.get("data_dir")
            else None
        ),
        account=str(wechat_raw["account"]).strip() if wechat_raw.get("account") else None,
    )
    deepseek = DeepSeekConfig(**raw["deepseek"])
    safety_raw = raw["safety"]
    reply_raw = raw["reply"]
    memory_raw = raw.get("long_term_memory", {})
    expression_raw = raw.get("expression", {})
    growth_raw = raw.get("growth", {})
    group_profiles = tuple(
        GroupProfileConfig(
            matches=tuple(
                str(match).strip() for match in item.get("matches", []) if str(match).strip()
            ),
            profile=_resolve(item["profile"], config_path),
            consider_without_trigger=bool(item.get("consider_without_trigger", False)),
            directed_terms=tuple(
                str(term).strip()
                for term in item.get("directed_terms", [])
                if str(term).strip()
            ),
            inferred_reply_probability=min(
                1.0,
                max(0.0, float(item.get("inferred_reply_probability", 0.9))),
            ),
        )
        for item in raw.get("group_profiles", [])
        if item.get("matches") and item.get("profile")
    )
    paths_raw = raw["paths"]

    quiet = safety_raw.get("quiet_hours")
    if quiet is not None:
        if not isinstance(quiet, list) or len(quiet) != 2:
            raise ValueError("quiet_hours 必须是 [开始时间, 结束时间]")
        quiet = (str(quiet[0]), str(quiet[1]))

    safety = SafetyConfig(
        dry_run=bool(safety_raw["dry_run"]),
        allowed_contacts=tuple(
            str(item).strip() for item in safety_raw.get("allowed_contacts", []) if str(item).strip()
        ),
        master_contacts=tuple(
            str(item).strip() for item in safety_raw.get("master_contacts", []) if str(item).strip()
        ),
        priority_contacts=tuple(
            str(item).strip()
            for item in safety_raw.get("priority_contacts", [])
            if str(item).strip()
        ),
        master_reply_names=tuple(
            str(item).strip()
            for item in safety_raw.get("master_reply_names", [])
            if str(item).strip()
        ),
        ignored_contacts=tuple(
            str(item).strip() for item in safety_raw.get("ignored_contacts", []) if str(item).strip()
        ),
        allow_groups=bool(safety_raw.get("allow_groups", False)),
        group_trigger_names=tuple(
            str(item).strip()
            for item in safety_raw.get("group_trigger_names", [])
            if str(item).strip()
        ),
        normal_group_consider_without_trigger=bool(
            safety_raw.get("normal_group_consider_without_trigger", True)
        ),
        max_message_age_seconds=int(safety_raw.get("max_message_age_seconds", 180)),
        startup_unread_catchup_minutes=max(
            0, int(safety_raw.get("startup_unread_catchup_minutes", 30))
        ),
        quiet_hours=quiet,
    )
    reply = ReplyConfig(
        trigger_prefix=str(reply_raw.get("trigger_prefix", "")),
        history_limit=int(reply_raw.get("history_limit", 12)),
        reply_delay_seconds=_pair(reply_raw.get("reply_delay_seconds", [3, 8]), "reply_delay_seconds"),
        segment_delay_seconds=_pair(
            reply_raw.get("segment_delay_seconds", [1, 2]), "segment_delay_seconds"
        ),
        max_segments=max(1, int(reply_raw.get("max_segments", 2))),
        max_chars_per_segment=max(40, int(reply_raw.get("max_chars_per_segment", 240))),
        min_seconds_between_replies=max(0, int(reply_raw.get("min_seconds_between_replies", 20))),
        max_replies_per_hour=max(1, int(reply_raw.get("max_replies_per_hour", 12))),
        defer_while_fullscreen=bool(reply_raw.get("defer_while_fullscreen", True)),
        defer_max_seconds=max(30, int(reply_raw.get("defer_max_seconds", 300))),
    )
    long_term_memory = LongTermMemoryConfig(
        enabled=bool(memory_raw.get("enabled", True)),
        relevant_history_limit=max(1, int(memory_raw.get("relevant_history_limit", 8))),
        max_relevant_chars=max(400, int(memory_raw.get("max_relevant_chars", 1800))),
    )
    expression = ExpressionConfig(
        enabled=bool(expression_raw.get("enabled", True)),
        emoji_probability=min(
            1.0, max(0.0, float(expression_raw.get("emoji_probability", 0.25)))
        ),
        max_emojis_per_reply=max(0, int(expression_raw.get("max_emojis_per_reply", 1))),
        stickers_enabled=bool(expression_raw.get("stickers_enabled", True)),
    )
    growth = GrowthConfig(
        enabled=bool(growth_raw.get("enabled", True)),
        update_every_sent=max(1, int(growth_raw.get("update_every_sent", 8))),
        history_limit=max(10, int(growth_raw.get("history_limit", 30))),
        max_journal_chars=max(500, int(growth_raw.get("max_journal_chars", 3000))),
        max_contact_memory_chars=max(
            200, int(growth_raw.get("max_contact_memory_chars", 1200))
        ),
    )
    paths = PathConfig(
        persona=_resolve(paths_raw["persona"], config_path),
        style_examples=_resolve(paths_raw["style_examples"], config_path),
        growth=_resolve(paths_raw["growth"], config_path),
        stickers=_resolve(
            paths_raw.get("stickers", "assets/stickers_wechat/library.json"),
            config_path,
        ),
        incoming_images=_resolve(
            paths_raw.get("incoming_images", "data/incoming_images"),
            config_path,
        ),
        database=_resolve(paths_raw["database"], config_path),
        listener_watermark=_resolve(paths_raw["listener_watermark"], config_path),
        log=_resolve(paths_raw["log"], config_path),
    )
    return AppConfig(
        config_path,
        wechat,
        deepseek,
        safety,
        reply,
        long_term_memory,
        expression,
        growth,
        group_profiles,
        paths,
    )


def _read_dotenv(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        values[key.strip()] = value.strip().strip("\"'")
    return values


def get_api_key(config: AppConfig) -> str:
    env_path = config.source_path.parent / ".env"
    value = os.environ.get(config.deepseek.api_key_env, "").strip()
    if value:
        return value
    return _read_dotenv(env_path).get(config.deepseek.api_key_env, "").strip()


def configure_api_key(config_path: str | Path = PROJECT_ROOT / "config.json") -> Path:
    config = load_config(config_path)
    key = getpass.getpass("输入 DeepSeek API Key（输入内容不会显示）：").strip()
    if not key:
        raise ValueError("API Key 不能为空")
    if any(ch in key for ch in "\r\n"):
        raise ValueError("API Key 不能包含换行")

    env_path = config.source_path.parent / ".env"
    env_path.write_text(
        "# 本地私密配置。不要提交或分享这个文件。\n"
        f"{config.deepseek.api_key_env}={key}\n",
        encoding="utf-8",
    )
    return env_path

