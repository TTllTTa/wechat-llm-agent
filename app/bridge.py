from __future__ import annotations

import getpass
import logging
import random
import re
import threading
import time
from datetime import datetime
from pathlib import Path

try:
    import comtypes.gen  # noqa: F401
except Exception:
    pass

from wechatauto.db import Listener, WeChatDB
from wechatauto.media import MediaDownloader

from .config import AppConfig, GroupProfileConfig, get_api_key, load_config
from . import background_send
from .deepseek import DeepSeekResponder, validate_api_key
from .deferred import DeferredSender, PendingReply
from .fullscreen import desktop_blocked
from .growth import GrowthManager
from .memory import BridgeDB
from .stickers import Sticker, StickerLibrary, extract_sticker_md5
from .weather import WeatherService, extract_city, has_weather_intent


LOG = logging.getLogger("wechat-deepseek")


def _is_self_message(msg: dict, self_username: str) -> bool:
    return bool(self_username) and str(msg.get("sender_username") or "") == self_username


def _contains_trigger(content: str, names: tuple[str, ...]) -> bool:
    text = (content or "").casefold()
    return any(name.casefold() in text for name in names if name)


def _requests_sticker(content: str) -> bool:
    text = (content or "").strip()
    if not text:
        return False
    if any(
        negative in text
        for negative in ("发不了", "不能发", "没法发", "不要发", "别发", "没实现")
    ):
        return False
    if not any(verb in text for verb in ("发", "来", "试", "测试", "尝试")):
        return False
    return "表情" in text or "贴纸" in text


def configure_logging(log_path: Path) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[
            logging.StreamHandler(),
            logging.FileHandler(log_path, encoding="utf-8"),
        ],
    )


def _inside_quiet_hours(config: AppConfig, now: datetime | None = None) -> bool:
    quiet = config.safety.quiet_hours
    if not quiet:
        return False
    now = now or datetime.now()
    start = datetime.strptime(quiet[0], "%H:%M").time()
    end = datetime.strptime(quiet[1], "%H:%M").time()
    current = now.time()
    if start == end:
        return False
    if start < end:
        return start <= current < end
    return current >= start or current < end


def _resolve_contact(db: WeChatDB, value: str) -> str:
    value = value.strip()
    sessions = db.get_sessions(limit=500)
    usernames = {str(s["username"]) for s in sessions if s.get("username")}
    if value in usernames:
        return value
    hits = db.search_contact(value)
    exact = [
        hit for hit in hits
        if value in {str(hit.get("nick_name", "")), str(hit.get("remark", "")), str(hit.get("username", ""))}
    ]
    if len(exact) == 1:
        return str(exact[0]["username"])
    if len(hits) == 1:
        return str(hits[0]["username"])
    raise ValueError(f"无法唯一识别联系人“{value}”，请先运行 list-chats")


def _open_wechat_db(config: AppConfig) -> WeChatDB:
    return WeChatDB(
        db_dir=str(config.wechat.data_dir) if config.wechat.data_dir else None,
        account=config.wechat.account,
    )


def _resolve_identifiers(db: WeChatDB, values: tuple[str, ...]) -> set[str]:
    resolved: set[str] = set()
    for value in values:
        try:
            resolved.add(_resolve_contact(db, value))
        except ValueError:
            resolved.add(value)
    return resolved


def _group_name_from_messages(messages: list[dict]) -> str:
    for message in messages:
        if str(message.get("type")) != "系统消息":
            continue
        content = str(message.get("content") or "")
        remark = re.search(
            r'<link\s+name="remark"[^>]*>.*?<plain><!\[CDATA\[(.*?)\]\]></plain>',
            content,
            flags=re.DOTALL,
        )
        if remark:
            name = remark.group(1).strip()
            if name:
                return name
        names = re.findall(
            r"修改群名为[“\"]([^”\"]+)[”\"]",
            content,
        )
        for name in reversed(names):
            name = name.strip()
            if name and not name.startswith("$"):
                return name
    return ""


def _conversation_label(db: WeChatDB, username: str) -> str:
    if username.endswith("@chatroom"):
        name = db.group_id_to_name(username)
        if name and name != username:
            return str(name)
        return _group_name_from_messages(db.get_messages(username, limit=200))
    return db.get_nickname(username)


def _sender_label(db: WeChatDB, username: str) -> str:
    return db.get_nickname(username) if username else "未知成员"


def _format_relevant_history(
    messages: list[dict[str, object]],
    max_chars: int,
) -> str:
    lines: list[str] = []
    used = 0
    for message in messages:
        speaker = str(message.get("speaker") or "")
        if not speaker:
            speaker = "小助手" if message.get("direction") == "assistant" else "对方"
        try:
            stamp = datetime.fromtimestamp(float(message.get("created_at") or 0)).strftime("%Y-%m-%d")
        except (TypeError, ValueError, OSError):
            stamp = "历史"
        line = f"[{stamp}] {speaker}：{str(message.get('content') or '').strip()}"
        if not line.strip() or used + len(line) > max_chars:
            continue
        lines.append(line)
        used += len(line) + 1
    return "\n".join(lines)


def _group_profile_entry(
    config: AppConfig,
    group_label: str,
    group_username: str = "",
) -> GroupProfileConfig | None:
    identifiers = (group_label or "", group_username or "")
    for item in config.group_profiles:
        if (
            any(match in identifier for match in item.matches for identifier in identifiers)
            and item.profile.exists()
        ):
            return item
    return None


def _group_profile(config: AppConfig, group_label: str, group_username: str = "") -> str:
    item = _group_profile_entry(config, group_label, group_username)
    return item.profile.read_text(encoding="utf-8").strip() if item else ""


def _sanitize_group_reply(
    config: AppConfig,
    group_label: str,
    group_username: str,
    segments: list[str],
    sender_is_master: bool = False,
) -> list[str]:
    elder_profile = bool(_group_profile(config, group_label, group_username))
    if sender_is_master and not elder_profile and segments:
        result = list(segments)
        if not any("管理员" in segment for segment in result):
            result[0] = f"管理员，{result[0]}"
        return result
    sanitized: list[str] = []
    for segment in segments:
        clean = segment.replace("管理员", "你")
        if elder_profile:
            clean = re.sub(r"^(?:哼|啧)[，,。！!\s]*", "", clean)
            clean = re.sub(r"(你|您)\1+", r"\1", clean)
        if clean != segment:
            LOG.warning("群聊回复已清理“管理员”称呼")
        sanitized.append(clean)
    return sanitized


def list_chats(config: AppConfig, limit: int = 50) -> None:
    db = _open_wechat_db(config)
    self_info = db.get_self_info()
    print(f"当前账号：{self_info.get('nick_name') or self_info.get('username')}")
    for index, session in enumerate(db.get_sessions(limit=limit), start=1):
        username = str(session.get("username", ""))
        label = _conversation_label(db, username) or "(未命名群聊)"
        summary = str(session.get("summary", "")).replace("\n", " ")[:50]
        print(f"{index:>2}. {label} | {username} | {summary}")


def _run_bridge(config: AppConfig, actual_send: bool) -> None:
    if not config.safety.allowed_contacts:
        raise RuntimeError("allowed_contacts 为空。先运行 list-chats，再把要回复的联系人写入 config.json")
    if actual_send and config.safety.dry_run:
        raise RuntimeError("config.json 的 safety.dry_run 仍为 true。确认白名单后再手动改为 false")

    api_key = get_api_key(config)
    responder = DeepSeekResponder(config, api_key, config.paths.persona, config.paths.style_examples)
    growth = GrowthManager(config, responder)
    stickers = StickerLibrary(config.paths.stickers)
    weather = WeatherService()
    db = _open_wechat_db(config)
    media = MediaDownloader(db, save_dir=str(config.paths.incoming_images))
    media_lock = threading.Lock()

    # The UIA helper otherwise auto-detects a DB and can select an old account.
    # Bind its search keywords to the same account used by the listener.
    from wechatauto.uia_driver import WeChatUIA

    def resolve_uia_keywords(keyword: str) -> list[str]:
        candidates = [keyword]
        try:
            for hit in db.search_contact(keyword):
                for value in (hit.get("remark"), hit.get("nick_name")):
                    if value and value not in candidates:
                        candidates.append(str(value))
        except Exception:
            LOG.debug("UIA 联系人解析失败", exc_info=True)
        return candidates

    WeChatUIA._resolve_search_keyword = staticmethod(resolve_uia_keywords)

    bridge_db = BridgeDB(config.paths.database)
    self_info = db.get_self_info()
    self_username = str(self_info.get("username") or "")
    LOG.info("微信账号：%s；模式：%s", self_info.get("nick_name") or self_info.get("username"),
             "发送" if actual_send else "演练")
    LOG.info("已加载表情包：%d 个", len(stickers.stickers))

    master_usernames = _resolve_identifiers(db, config.safety.master_contacts)
    priority_usernames = _resolve_identifiers(db, config.safety.priority_contacts)
    ignored_usernames = _resolve_identifiers(db, config.safety.ignored_contacts)
    all_direct = "*" in config.safety.allowed_contacts
    resolved: list[tuple[str, str]] = []
    if not all_direct:
        for raw in config.safety.allowed_contacts:
            username = _resolve_contact(db, raw)
            label = _conversation_label(db, username) or username
            if username.endswith("@chatroom") and not config.safety.allow_groups:
                raise RuntimeError(f"{label} 是群聊，但 safety.allow_groups=false")
            resolved.append((username, label))
            LOG.info("白名单：%s -> %s", label, username)
    LOG.info("管理员：%s", ", ".join(db.get_nickname(item) for item in master_usernames) or "未配置")
    LOG.info("必须回复：%s", ", ".join(db.get_nickname(item) for item in priority_usernames) or "无")
    LOG.info("忽略账号：%s", ", ".join(sorted(ignored_usernames)) or "无")

    send_lock = threading.Lock()

    def reply_landed(username: str, segment: str, sent_after: float, tries: int = 12) -> bool:
        """回读微信库，确认这条内容真的落到该会话里了。"""
        for _ in range(tries):
            recent = db.get_messages(username, limit=12)
            if any(
                _is_self_message(msg, self_username)
                and str(msg.get("content") or "").strip() == segment.strip()
                and float(msg.get("create_time") or 0) >= sent_after - 2
                for msg in recent
            ):
                return True
            time.sleep(1)
        return False

    def deliver_reply(
        username: str,
        label: str,
        segments: list[str],
        sticker: Sticker | None = None,
        *,
        bypass_queue: bool = False,
    ) -> str:
        """发送一条已定稿的回复，返回 sent / deferred / drafted / failed。

        发送优先级：
        1. 目标会话已经开着 → 后台通道（UIA 写值 + PostMessage 回车），完全不抢前台，
           全屏游戏里也能发，而且键鼠不会落进游戏；
        2. 会话没开着且前台被独占全屏占住 → 排队，等桌面恢复再补发；
        3. 其余情况 → 原来的 GUI 通道（真实点击 + 剪贴板 + 回车）。
        """
        if actual_send and not bypass_queue and sticker is None:
            try:
                if background_send.try_send_when_open(
                    label,
                    segments,
                    lambda segment, started: reply_landed(username, segment, started),
                ):
                    LOG.info("后台通道已发送给 %s（未抢前台）", label)
                    return "sent"
            except Exception:
                LOG.debug("后台通道不可用，回退 GUI", exc_info=True)

        if (
            actual_send
            and not bypass_queue
            and config.reply.defer_while_fullscreen
            and desktop_blocked()
        ):
            deferred.submit(
                PendingReply(
                    username=username,
                    label=label,
                    segments=list(segments),
                    sticker=sticker,
                )
            )
            return "deferred"

        from wechatauto.guia import WeChatGUI
        import pyautogui
        import uiautomation as auto

        gui = WeChatGUI()

        def send_sticker_via_picker(path: Path) -> bool:
            if not gui.open_chat(label):
                LOG.error("无法打开表情包发送会话：%s", label)
                return False
            time.sleep(0.8)
            left, top, right, bottom = gui.render_rect
            click_x = left + round((right - left) * 0.504)
            click_y = bottom - 32
            pyautogui.click(click_x, click_y)
            dialog = auto.WindowControl(searchDepth=1, ClassName="#32770", Name="选择文件")
            if not dialog.Exists(0, 8):
                LOG.error("微信文件选择器未打开")
                return False
            edit = auto.EditControl(AutomationId="1148", searchFromControl=dialog)
            open_button = auto.ButtonControl(AutomationId="1", searchFromControl=dialog)
            if not edit.Exists(0, 3) or not open_button.Exists(0, 3):
                LOG.error("微信文件选择器控件不完整")
                return False
            edit.GetValuePattern().SetValue(str(path))
            open_button.GetInvokePattern().Invoke()
            for _ in range(30):
                if not dialog.Exists(0, 0.2):
                    break
                time.sleep(0.2)
            if dialog.Exists(0, 0.2):
                LOG.error("微信文件选择器未关闭")
                return False
            time.sleep(2)
            pyautogui.press("enter")
            for _ in range(12):
                recent = db.get_messages(username, limit=12)
                if any(
                    _is_self_message(message, self_username)
                    and str(message.get("type") or "") in {"动画表情", "图片"}
                    and float(message.get("create_time") or 0) >= sent_at - 2
                    for message in recent
                ):
                    return True
                time.sleep(1)
            LOG.error("表情包已操作发送，但数据库未回读确认")
            return False

        def verify_sent(segment: str, sent_after: float) -> bool:
            return reply_landed(username, segment, sent_after)

        with send_lock:
            succeeded = 0
            for index, segment in enumerate(segments):
                if index:
                    time.sleep(random.uniform(*config.reply.segment_delay_seconds))
                if not actual_send:
                    LOG.info("[演练] 发给 %s：%s", username, segment)
                    succeeded += 1
                    continue
                sent_after = time.time()
                try:
                    response = gui.send_msg(segment, label, verify=False)
                except Exception:
                    LOG.exception("调用微信 UI 发送失败；不自动重试，避免重复消息")
                    break
                if not response.is_success:
                    LOG.error("发送失败 %s：%s", username, response.to_dict())
                    break
                if not verify_sent(segment, sent_after):
                    LOG.error("UI 显示成功，但数据库未回读到消息；为避免重复发送，不再重试")
                    break
                succeeded += 1
                LOG.info("已发送给 %s：%s", username, segment)
            text_sent = succeeded == len(segments)
            if text_sent and sticker is not None:
                if not actual_send:
                    LOG.info("[演练] 发送表情包给 %s：%s", username, sticker.description)
                else:
                    try:
                        sent_at = time.time()
                        sent_sticker = send_sticker_via_picker(sticker.path)
                    except Exception:
                        LOG.exception("表情包发送失败")
                        sent_sticker = False
                    else:
                        if sent_sticker:
                            bridge_db.record_sticker_send(username, sticker.id)
                            LOG.info("已发送表情包给 %s：%s", username, sticker.description)
                        else:
                            LOG.error("表情包发送失败：%s", sticker.path)
            if not actual_send:
                return "drafted"
            return "sent" if text_sent else "failed"

    deferred = DeferredSender(
        deliver=lambda item: deliver_reply(
            item.username,
            item.label,
            item.segments,
            sticker=item.sticker,  # type: ignore[arg-type]
            bypass_queue=True,
        ),
        blocked=desktop_blocked,
        max_age_seconds=config.reply.defer_max_seconds,
        log=lambda level, message: LOG.log(
            {
                "info": logging.INFO,
                "warning": logging.WARNING,
                "error": logging.ERROR,
            }.get(level, logging.INFO),
            message,
        ),
    )

    def handle_message(
        msg: dict,
        listener: Listener,
        explicit_username: str | None = None,
        max_age_seconds: int | None = None,
    ) -> None:
        username = explicit_username or str(msg.get("username") or "")
        if not username:
            return
        if username in ignored_usernames:
            return
        is_group = username.endswith("@chatroom")
        conversation_label = _conversation_label(db, username)
        if is_group and not conversation_label:
            LOG.warning("群聊 %s 尚未命名，跳过自动回复", username)
            return
        sender_username = str(msg.get("sender_username") or "")
        sender_is_master = (
            sender_username in master_usernames
            or (not is_group and username in master_usernames)
        )
        sender_is_priority = (
            sender_username in priority_usernames
            or (not is_group and username in priority_usernames)
        )
        if is_group and not config.safety.allow_groups:
            return
        if _is_self_message(msg, self_username):
            return
        msg_type = str(msg.get("type") or "")
        raw_content = str(msg.get("content") or "").strip()
        image_message = False
        if msg_type == "文本":
            content = raw_content
        elif msg_type == "动画表情":
            matched_sticker = stickers.match_md5(extract_sticker_md5(raw_content))
            if matched_sticker is None:
                return
            content = f"[表情包：{matched_sticker.description}]"
        elif msg_type == "图片":
            image_message = True
            content = "[对方发来一张图片]"
        else:
            return
        if not content:
            return
        if is_group and sender_username:
            prefix = f"{sender_username}:\n"
            if content.startswith(prefix):
                content = content[len(prefix):].strip()
        if not content:
            return
        master_named = _contains_trigger(content, config.safety.master_reply_names)
        must_reply = (sender_is_master and master_named) or sender_is_priority
        prefer_reply = sender_is_master and not must_reply
        addressed_to_bot = _contains_trigger(content, config.safety.group_trigger_names)
        force_sticker = (
            (sender_is_master or sender_is_priority)
            and _requests_sticker(content)
        )
        if is_group and not sender_is_master and not sender_is_priority:
            addressed = addressed_to_bot
            profile_entry = _group_profile_entry(config, conversation_label, username)
            inferred = bool(
                profile_entry
                and _contains_trigger(content, profile_entry.directed_terms)
            )
            consider_unaddressed = bool(
                profile_entry and profile_entry.consider_without_trigger
            )
            normal_group_consider_all = bool(
                profile_entry is None
                and config.safety.normal_group_consider_without_trigger
            )
            if (
                not addressed
                and not inferred
                and not consider_unaddressed
                and not normal_group_consider_all
            ):
                return
            if (
                not addressed
                and inferred
                and profile_entry
                and random.random() > profile_entry.inferred_reply_probability
            ):
                LOG.info("长辈群推断消息未命中回复概率，跳过")
                return
        if config.reply.trigger_prefix and not must_reply:
            if not content.startswith(config.reply.trigger_prefix):
                return
            content = content[len(config.reply.trigger_prefix):].strip()
        if not content:
            return

        created = float(msg.get("create_time") or time.time())
        age_limit = (
            max_age_seconds
            if max_age_seconds is not None
            else config.safety.max_message_age_seconds
        )
        if time.time() - created > age_limit:
            LOG.info("跳过过期消息：%s", username)
            return
        if not must_reply and _inside_quiet_hours(config):
            LOG.info("处于静默时段，跳过：%s", username)
            return

        event_id = f"{username}:{msg.get('shard', '')}:{msg.get('local_id')}:{msg.get('sort_seq')}"
        speaker = _sender_label(db, sender_username) if sender_username else "对方"
        if not bridge_db.claim_event(event_id, username, content, created, speaker=speaker):
            LOG.info("跳过重复事件：%s", event_id)
            return

        if not must_reply:
            last_at = bridge_db.last_assistant_reply_at(username)
            if (
                not addressed_to_bot
                and last_at
                and time.time() - last_at < config.reply.min_seconds_between_replies
            ):
                bridge_db.finish_event(event_id, "rate_limited")
                return
            if (
                bridge_db.assistant_reply_count_since(username, time.time() - 3600)
                >= config.reply.max_replies_per_hour
            ):
                bridge_db.finish_event(event_id, "hourly_limit")
                return

        try:
            label = (
                f"{conversation_label or username} / {_sender_label(db, sender_username)}"
                if is_group
                else db.get_nickname(username)
            )
            history = bridge_db.history(
                username,
                config.reply.history_limit,
                exclude_event_id=event_id,
                include_speaker=True,
            )
            relevant_history = ""
            if config.long_term_memory.enabled:
                excluded_ids = bridge_db.recent_event_ids(
                    username, config.reply.history_limit
                )
                excluded_ids.add(event_id)
                related = bridge_db.search_memory(
                    username,
                    content,
                    limit=config.long_term_memory.relevant_history_limit,
                    exclude_event_ids=excluded_ids,
                )
                relevant_history = _format_relevant_history(
                    related,
                    config.long_term_memory.max_relevant_chars,
                )
            weather_context = ""
            if has_weather_intent(content):
                city = extract_city(content)
                if not city:
                    city = next(
                        (
                            found
                            for item in reversed(history)
                            if item.get("role") == "user"
                            and (found := extract_city(str(item.get("content") or "")))
                        ),
                        "",
                    )
                if city:
                    try:
                        weather_context = weather.lookup(city)
                    except Exception:
                        LOG.exception("实时天气查询失败：%s", city)
            delay = random.uniform(*config.reply.reply_delay_seconds)
            LOG.info("收到 %s 的消息，%.1f 秒后回复", label, delay)
            time.sleep(delay)
            active_group_profile = (
                _group_profile(config, conversation_label, username) if is_group else ""
            )
            sticker_catalog = (
                "、".join(stickers.tag_catalog())
                if config.expression.stickers_enabled
                and not active_group_profile
                and stickers.stickers
                else ""
            )
            image_paths: list[Path] = []
            if image_message:
                try:
                    with media_lock:
                        image_path = media.download_image(
                            username,
                            int(msg.get("local_id") or 0),
                            save_dir=str(config.paths.incoming_images),
                            tier="best",
                            shard=msg.get("shard"),
                        )
                    if image_path:
                        image_paths = [Path(image_path)]
                    else:
                        content = "[对方发来一张图片，但本地读取失败]"
                except Exception:
                    LOG.exception("图片解密失败")
                    content = "[对方发来一张图片，但本地读取失败]"
            emoji_allowed = (
                config.expression.enabled
                and not active_group_profile
                and random.random() < config.expression.emoji_probability
            )
            reply = responder.generate(
                label,
                history,
                content,
                must_reply=must_reply,
                prefer_reply=prefer_reply,
                long_term_memory=bridge_db.get_contact_memory(username),
                relevant_history=relevant_history,
                growth_notes=growth.read(),
                group_profile=active_group_profile,
                emoji_allowed=emoji_allowed,
                sender_is_master=sender_is_master,
                image_paths=image_paths,
                sticker_catalog=sticker_catalog,
                group_proactive=bool(is_group and not active_group_profile),
                weather_context=weather_context,
            )
            segments = reply.segments
            if not segments and not force_sticker:
                bridge_db.finish_event(event_id, "empty")
                return
            if is_group:
                segments = _sanitize_group_reply(
                    config,
                    conversation_label,
                    username,
                    segments,
                    sender_is_master=sender_is_master,
                )
            send_target = conversation_label if is_group else label
            if not send_target:
                raise RuntimeError("群聊还没有名称，无法安全定位发送目标；请先在微信中给群设置名称")
            sticker = None
            if (
                config.expression.stickers_enabled
                and not active_group_profile
                and stickers.stickers
                and (force_sticker or reply.sticker_tag)
            ):
                context = f"{content}\n" + "\n".join(segments)
                excluded = bridge_db.recent_sticker_ids(username, 5)
                if reply.sticker_tag:
                    sticker = stickers.choose_by_tag(
                        reply.sticker_tag,
                        context=context,
                        excluded_ids=excluded,
                    )
                if force_sticker and sticker is None:
                    sticker = stickers.choose(context, excluded_ids=excluded, min_score=0)
            status = deliver_reply(username, send_target, segments, sticker=sticker)
            bridge_db.finish_event(
                event_id,
                "deferred" if status == "deferred" else status,
                "\n--\n".join(segments),
            )
            if status == "sent":
                growth.maybe_update(bridge_db, username, label)
        except Exception as exc:
            LOG.exception("处理消息失败")
            bridge_db.finish_event(event_id, "failed", error=f"{type(exc).__name__}: {exc}")

    listener = Listener(
        db,
        interval=1.0,
        watermark_file=str(config.paths.listener_watermark),
    )
    if all_direct:
        listener.add_all(handle_message, discover=True)
        LOG.info("监听所有私聊；群聊受 safety.allow_groups 控制")
    else:
        for username, label in resolved:
            listener.add_listener(
                username,
                lambda msg, current_listener, current_username=username: handle_message(
                    msg, current_listener, current_username
                ),
            )
            LOG.info("开始监听 %s（%s）", label, username)

    catchup_minutes = config.safety.startup_unread_catchup_minutes
    if catchup_minutes > 0:
        now = time.time()
        catchup_limit = catchup_minutes * 60
        processed_sessions = 0
        for session in db.get_sessions(limit=200):
            if int(session.get("unread") or 0) <= 0:
                continue
            last_time = float(session.get("last_time") or 0)
            if not last_time or now - last_time > catchup_limit:
                continue
            session_username = str(session.get("username") or "")
            if not session_username or session_username in ignored_usernames:
                continue
            recent = db.get_messages(session_username, limit=30)
            candidate = next(
                (
                    item
                    for item in recent
                    if not _is_self_message(item, self_username)
                    and str(item.get("type") or "") in {"文本", "动画表情"}
                ),
                None,
            )
            if candidate is None:
                continue
            LOG.info("补看启动前未读：%s", session_username)
            handle_message(
                candidate,
                listener,
                explicit_username=session_username,
                max_age_seconds=catchup_limit,
            )
            processed_sessions += 1
            if processed_sessions >= 5:
                break

    listener.start()
    print("监听已启动。按 Ctrl+C 停止。")
    try:
        while True:
            try:
                deferred.tick()
            except Exception:
                LOG.exception("补发队列处理失败")
            time.sleep(1)
    finally:
        listener.stop()


def preview(config: AppConfig, contact: str) -> None:
    api_key = get_api_key(config)
    responder = DeepSeekResponder(config, api_key, config.paths.persona, config.paths.style_examples)
    db = _open_wechat_db(config)
    self_username = str(db.get_self_info().get("username") or "")
    username = _resolve_contact(db, contact)
    conversation_label = _conversation_label(db, username)
    recent = db.get_messages(username, limit=config.reply.history_limit)
    if not recent:
        raise RuntimeError("该会话没有可预览的消息")
    ordered = list(reversed(recent))
    incoming_index = next(
        (
            index
            for index in range(len(ordered) - 1, -1, -1)
            if not _is_self_message(ordered[index], self_username)
            and str(ordered[index].get("type")) == "文本"
        ),
        None,
    )
    if incoming_index is None:
        raise RuntimeError("该会话最近没有可回复的文字消息")
    latest_incoming = ordered[incoming_index]
    latest_text = str(latest_incoming.get("content", "")).strip()
    sender_username = str(latest_incoming.get("sender_username") or "")
    master_ids = _resolve_identifiers(db, config.safety.master_contacts)
    sender_is_master = (
        sender_username in master_ids
        or (not username.endswith("@chatroom") and username in master_ids)
    )
    priority_ids = _resolve_identifiers(db, config.safety.priority_contacts)
    sender_is_priority = (
        sender_username in priority_ids
        or (not username.endswith("@chatroom") and username in priority_ids)
    )
    master_named = _contains_trigger(latest_text, config.safety.master_reply_names)
    must_reply = (sender_is_master and master_named) or sender_is_priority
    prefer_reply = sender_is_master and not must_reply
    history = [
        {
            "role": "assistant" if _is_self_message(m, self_username) else "user",
            "content": str(m.get("content", "")),
            "speaker": (
                "小助手"
                if _is_self_message(m, self_username)
                else _sender_label(db, str(m.get("sender_username") or ""))
            ),
        }
        for m in ordered[:incoming_index]
        if str(m.get("type")) == "文本"
    ]
    relevant_history = ""
    if config.long_term_memory.enabled:
        memory_db = BridgeDB(config.paths.database)
        related = memory_db.search_memory(
            username,
            latest_text,
            limit=config.long_term_memory.relevant_history_limit,
            exclude_event_ids=memory_db.recent_event_ids(
                username, config.reply.history_limit
            ),
        )
        relevant_history = _format_relevant_history(
            related,
            config.long_term_memory.max_relevant_chars,
        )
    weather_context = ""
    if has_weather_intent(latest_text):
        city = extract_city(latest_text)
        if not city:
            city = next(
                (
                    found
                    for item in reversed(history)
                    if (found := extract_city(str(item.get("content") or "")))
                ),
                "",
            )
        if city:
            try:
                weather_context = WeatherService().lookup(city)
            except Exception:
                LOG.exception("实时天气查询失败：%s", city)
    active_group_profile = (
        _group_profile(config, conversation_label, username)
        if username.endswith("@chatroom")
        else ""
    )
    emoji_allowed = (
        config.expression.enabled
        and not active_group_profile
        and random.random() < config.expression.emoji_probability
    )
    sticker_catalog = (
        "、".join(StickerLibrary(config.paths.stickers).tag_catalog())
        if config.expression.stickers_enabled and not active_group_profile
        else ""
    )
    reply = responder.generate(
        conversation_label or db.get_nickname(username),
        history,
        latest_text,
        must_reply=must_reply,
        prefer_reply=prefer_reply,
        relevant_history=relevant_history,
        group_profile=active_group_profile,
        emoji_allowed=emoji_allowed,
        sender_is_master=sender_is_master,
        sticker_catalog=sticker_catalog,
        group_proactive=bool(username.endswith("@chatroom") and not active_group_profile),
        weather_context=weather_context,
    )
    segments = reply.segments
    if not segments:
        print("小助手本轮选择不回复（不会发送）。")
        return
    if username.endswith("@chatroom"):
        segments = _sanitize_group_reply(
            config,
            conversation_label,
            username,
            segments,
            sender_is_master=sender_is_master,
        )
    print("预览回复（不会发送）：")
    for segment in segments:
        print(f"\n{segment}")
    if reply.sticker_tag:
        print(f"\n拟配表情包标签：{reply.sticker_tag}（预览不发送）")


def doctor(config: AppConfig) -> None:
    db = _open_wechat_db(config)
    info = db.get_self_info()
    sessions = db.get_sessions(limit=5)
    print(f"微信账号：{info.get('nick_name') or info.get('username')}")
    print(f"可读取会话：{len(sessions)} 个（当前只显示数量）")


def show_growth(config: AppConfig) -> None:
    text = config.paths.growth.read_text(encoding="utf-8").strip() if config.paths.growth.exists() else ""
    print(text or "暂未形成成长记录")


def show_memory(config: AppConfig, contact: str) -> None:
    db = _open_wechat_db(config)
    username = _resolve_contact(db, contact)
    memory = BridgeDB(config.paths.database).get_contact_memory(username)
    print(memory or "该联系人暂无长期记忆")


def run_bridge(config: AppConfig, actual_send: bool = False) -> None:
    configure_logging(config.paths.log)
    _run_bridge(config, actual_send=actual_send)


def prompt_for_key(config_path: Path) -> None:
    config = load_config(config_path)
    print("请在本机输入 DeepSeek API Key。")
    key = getpass.getpass("Key：").strip()
    if not key:
        raise ValueError("API Key 不能为空")
    print("正在验证 Key……")
    validate_api_key(config, key)
    env_path = config_path.parent / ".env"
    env_path.write_text(f"DEEPSEEK_API_KEY={key}\n", encoding="utf-8")
    print(f"验证并保存成功：{env_path}")


def test_key(config: AppConfig) -> None:
    validate_api_key(config, get_api_key(config))
    print("DeepSeek API Key 验证成功")

