from __future__ import annotations

import logging
import threading
from datetime import datetime
from pathlib import Path

from .config import AppConfig
from .deepseek import DeepSeekResponder
from .memory import BridgeDB


LOG = logging.getLogger("wechat-deepseek.growth")


class GrowthManager:
    def __init__(self, config: AppConfig, responder: DeepSeekResponder):
        self.config = config
        self.responder = responder
        self.path = config.paths.growth
        self._lock = threading.Lock()

    def read(self) -> str:
        if not self.path.exists():
            return ""
        return self.path.read_text(encoding="utf-8").strip()

    def _append(self, note: str) -> None:
        note = note.strip()
        if not note:
            return
        current = self.read()
        if note in current:
            return
        entry = f"- {datetime.now():%Y-%m-%d}: {note}"
        combined = f"{current}\n{entry}\n" if current else f"# 小助手的成长记录\n\n## 成长记录\n\n{entry}\n"
        if len(combined) > self.config.growth.max_journal_chars:
            lines = combined.splitlines()
            keep: list[str] = []
            total = 0
            for line in reversed(lines):
                total += len(line) + 1
                if total > self.config.growth.max_journal_chars:
                    break
                keep.append(line)
            combined = "\n".join(reversed(keep)).strip() + "\n"
        self.path.write_text(combined, encoding="utf-8")

    def maybe_update(self, bridge_db: BridgeDB, contact: str, label: str) -> None:
        if not self.config.growth.enabled:
            return
        sent_count = bridge_db.assistant_reply_count_since(contact, 0)
        if sent_count == 0 or sent_count % self.config.growth.update_every_sent != 0:
            return
        with self._lock:
            history = bridge_db.history(
                contact,
                self.config.growth.history_limit,
                include_speaker=True,
            )
            if not history:
                return
            try:
                result = self.responder.reflect(
                    label,
                    history,
                    bridge_db.get_contact_memory(contact),
                    self.read(),
                    self.config.growth.max_contact_memory_chars,
                )
            except Exception:
                LOG.exception("长期记忆更新失败")
                return
            memory = result.get("contact_memory", "").strip()
            growth_note = result.get("growth_note", "").strip()
            if memory:
                bridge_db.set_contact_memory(contact, memory)
            self._append(growth_note)
            LOG.info(
                "成长记录已更新：contact=%s memory_chars=%d growth=%s",
                contact,
                len(memory),
                "yes" if growth_note else "no-change",
            )
