from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from app.bridge import (
    _contains_trigger,
    _group_name_from_messages,
    _is_self_message,
    _requests_sticker,
    _sanitize_group_reply,
)
from app.config import load_config
from app.deepseek import DeepSeekResponder, GeneratedReply, sanitize_emoji, split_reply
from app.memory import BridgeDB, build_fts_query
from app.stickers import StickerLibrary, extract_sticker_md5
from app.weather import clothing_advice, extract_city, has_weather_intent

ROOT = Path(__file__).resolve().parent.parent
STICKER_LIBRARY = ROOT / "assets" / "stickers_wechat" / "library.json"
GROUP_PROFILE = ROOT / "profiles" / "example-group.md"


def load_example_config():
    """用仓库里的示例配置构造 AppConfig，并挂一个示例群规则。

    `config.json` 属于个人配置、不进仓库，所以测试统一从这里取。
    """
    raw = json.loads((ROOT / "config.example.json").read_text(encoding="utf-8"))
    raw["group_profiles"] = [
        {
            "matches": ["长辈群"],
            "profile": str(GROUP_PROFILE),
            "consider_without_trigger": False,
            "directed_terms": ["你"],
            "inferred_reply_probability": 0.9,
        }
    ]
    tmpdir = Path(tempfile.mkdtemp())
    path = tmpdir / "config.json"
    path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    return load_config(path)


class ReplyParsingTests(unittest.TestCase):
    def test_splits_segments_and_strips_markdown(self) -> None:
        result = split_reply("**先这样。**\n--\n# 明天再聊", max_segments=2, max_chars=100)
        self.assertEqual(result, ["先这样。", "明天再聊"])

    def test_limits_segments(self) -> None:
        result = split_reply("一\n--\n二\n--\n三", max_segments=2, max_chars=100)
        self.assertEqual(result, ["一", "二"])

    def test_preserves_csharp_text(self) -> None:
        result = split_reply("我会 C#，也会 Python。", max_segments=1, max_chars=100)
        self.assertEqual(result, ["我会 C#，也会 Python。"])

    def test_emoji_policy_limits_or_removes_emoji(self) -> None:
        self.assertEqual(sanitize_emoji("好吧😤😅", False, 1), "好吧")
        self.assertEqual(sanitize_emoji("好吧😤😅", True, 1), "好吧😤")
        self.assertEqual(sanitize_emoji("好吧❤️", True, 1), "好吧")

    @unittest.skipUnless(STICKER_LIBRARY.exists(), "需要本地微信表情库（不随仓库分发）")
    def test_existing_wechat_sticker_library(self) -> None:
        config = load_example_config()
        library = StickerLibrary(config.paths.stickers)
        self.assertEqual(len(library.stickers), 26)
        sticker = library.match_md5("5cf4ace5d02dc75310eb65a88e901fee")
        self.assertIsNotNone(sticker)
        self.assertIn("拒绝", sticker.tags)
        chosen = library.choose("我真的很无语，不要给我看这个")
        self.assertIsNotNone(chosen)
        self.assertTrue({"无语", "拒绝", "嫌弃"}.intersection(chosen.tags))

    def test_extracts_sticker_md5_from_xml(self) -> None:
        md5 = extract_sticker_md5('<emoji md5="5cf4ace5d02dc75310eb65a88e901fee" />')
        self.assertEqual(md5, "5cf4ace5d02dc75310eb65a88e901fee")

    def test_extracts_city_from_weather_question(self) -> None:
        text = "小助手，南京今天温度如何，去南京建议穿什么！"
        self.assertTrue(has_weather_intent(text))
        self.assertEqual(extract_city(text), "南京")
        self.assertIn("外套", clothing_advice(8, 16, 60))

    def test_sticker_marker_is_removed_and_returned(self) -> None:
        responder = DeepSeekResponder.__new__(DeepSeekResponder)
        responder.config = load_example_config()
        responder._request = lambda *args, **kwargs: "好吧\n[[STICKER:开心]]"
        reply = responder.generate("朋友", [], "嗨", emoji_allowed=False)
        self.assertIsInstance(reply, GeneratedReply)
        self.assertEqual(reply.segments, ["好吧"])
        self.assertEqual(reply.sticker_tag, "开心")

    @unittest.skipUnless(STICKER_LIBRARY.exists(), "需要本地微信表情库（不随仓库分发）")
    def test_choose_sticker_by_tag(self) -> None:
        config = load_example_config()
        library = StickerLibrary(config.paths.stickers)
        sticker = library.choose_by_tag("睡觉")
        self.assertIsNotNone(sticker)
        self.assertIn("睡觉", sticker.tags)

    def test_self_message_uses_username_not_numeric_id(self) -> None:
        self.assertTrue(
            _is_self_message(
                {"sender_id": 1, "sender_username": "wxid_self"},
                "wxid_self",
            )
        )
        self.assertFalse(
            _is_self_message(
                {"sender_id": 1, "sender_username": "wxid_other"},
                "wxid_self",
            )
        )

    def test_trigger_detection(self) -> None:
        names = ("小助手",)
        self.assertTrue(_contains_trigger("@小助手 出来", names))
        self.assertTrue(_contains_trigger("小助手在吗", names))
        self.assertFalse(_contains_trigger("管理员今天吃什么", names))

    def test_explicit_sticker_request_detection(self) -> None:
        self.assertTrue(_requests_sticker("先随便发一个表情包就行"))
        self.assertTrue(_requests_sticker("尝试一下表情包"))
        self.assertFalse(_requests_sticker("表情包功能没实现"))
        self.assertFalse(_requests_sticker("发不了表情包"))

    def test_extracts_latest_group_name_from_system_messages(self) -> None:
        messages = [
            {
                "type": "系统消息",
                "content": (
                    '<template><![CDATA["$username$"修改群名为“$remark$”]]></template>'
                    '<link name="remark"><plain><![CDATA[新群名]]></plain></link>'
                ),
            },
            {"type": "系统消息", "content": '"张三"修改群名为“旧群名”'},
        ]
        self.assertEqual(_group_name_from_messages(messages), "新群名")

    def test_elder_group_forbids_master_title(self) -> None:
        config = load_example_config()
        result = _sanitize_group_reply(
            config,
            "长辈群",
            "1234567890@chatroom",
            ["哼，管理员回来了吗？", "管理员，您吃饭了吗？", "你你叫我干嘛"],
        )
        self.assertEqual(result, ["你回来了吗？", "你，您吃饭了吗？", "你叫我干嘛"])

    def test_normal_group_also_removes_master_title(self) -> None:
        config = load_example_config()
        result = _sanitize_group_reply(
            config,
            "朋友群",
            "0987654321@chatroom",
            ["管理员，我来了"],
        )
        self.assertEqual(result, ["你，我来了"])

    def test_normal_group_requires_master_title_for_owner(self) -> None:
        config = load_example_config()
        result = _sanitize_group_reply(
            config,
            "朋友群",
            "0987654321@chatroom",
            ["我来了"],
            sender_is_master=True,
        )
        self.assertEqual(result, ["管理员，我来了"])


class MemoryTests(unittest.TestCase):
    def test_deduplicates_events_and_records_reply(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = BridgeDB(Path(tmp) / "test.sqlite3")
            self.assertTrue(db.claim_event("e1", "wxid_a", "你好", 100.0))
            self.assertFalse(db.claim_event("e1", "wxid_a", "你好", 100.0))
            db.finish_event("e1", "sent", "嗨")
            history = db.history("wxid_a")
            self.assertEqual(
                history,
                [
                    {"role": "user", "content": "你好"},
                    {"role": "assistant", "content": "嗨"},
                ],
            )

    def test_history_preserves_group_speaker(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = BridgeDB(Path(tmp) / "test.sqlite3")
            db.claim_event("e1", "group", "我被封号了", 100.0, speaker="群友甲")
            db.finish_event("e1", "sent", "怎么弄的")
            history = db.history("group", include_speaker=True)
            self.assertEqual(history[0]["speaker"], "群友甲")
            self.assertEqual(history[1]["speaker"], "小助手")

    def test_long_term_search_uses_chinese_index_and_excludes_recent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = BridgeDB(Path(tmp) / "test.sqlite3")
            db.claim_event(
                "old",
                "wxid_a",
                "上次我们一起去公园看了樱花",
                100.0,
                speaker="张三",
            )
            db.finish_event("old", "sent", "记得")
            db.claim_event("recent", "wxid_a", "今天天气不错", 200.0)
            results = db.search_memory(
                "wxid_a",
                "还记得公园里的樱花吗",
                exclude_event_ids={"recent"},
            )
            self.assertTrue(any("樱花" in str(item["content"]) for item in results))
            self.assertNotIn("recent", {item["event_id"] for item in results})

    def test_fts_query_handles_cjk(self) -> None:
        self.assertIn("小助手", build_fts_query("小助手今天吃什么"))


if __name__ == "__main__":
    unittest.main()


