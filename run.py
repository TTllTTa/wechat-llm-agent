from __future__ import annotations

import argparse
import ctypes
import sys
from pathlib import Path


def _enable_dpi_awareness() -> None:
    """必须在任何窗口/坐标操作之前调用。

    多显示器且缩放不同（笔记本 200% + 外接 100%）时，未声明 DPI 感知的进程
    拿到的是被虚拟化的坐标，点击会落到错误的位置——实测表现为 open_chat 失败、
    搜索词被粘进聊天输入框。声明按物理像素工作后，UIA 返回的矩形和
    pyautogui 的点击坐标才会一致。
    """
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # PER_MONITOR_DPI_AWARE
        return
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


_enable_dpi_awareness()

from app.bridge import (  # noqa: E402
    doctor,
    list_chats,
    preview,
    prompt_for_key,
    run_bridge,
    show_growth,
    show_memory,
    test_key,
)
from app.config import load_config  # noqa: E402
from app.instance_lock import AlreadyRunningError, SingleInstance  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="DeepSeek 控制的个人微信小号")
    parser.add_argument("--config", default="config.json", help="配置文件路径")
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("configure-key", help="安全地在本机保存 DeepSeek API Key")
    sub.add_parser("test-key", help="验证已保存的 DeepSeek API Key")
    list_parser = sub.add_parser("list-chats", help="只读列出微信会话")
    list_parser.add_argument("--limit", type=int, default=50)
    preview_parser = sub.add_parser("preview", help="生成一条预览回复，不发送")
    preview_parser.add_argument("contact")
    run_parser = sub.add_parser("run", help="监听白名单联系人")
    run_parser.add_argument(
        "--send",
        action="store_true",
        help="真正发送；仍要求 config.json 中 safety.dry_run=false",
    )
    sub.add_parser("doctor", help="检查微信账号和数据库是否可读")
    sub.add_parser("show-growth", help="查看小助手的成长记录")
    memory_parser = sub.add_parser("show-memory", help="查看某个联系人的长期记忆")
    memory_parser.add_argument("contact")
    return parser


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except AttributeError:
        pass
    args = build_parser().parse_args()
    config_path = Path(args.config).resolve()

    try:
        if args.command == "configure-key":
            prompt_for_key(config_path)
        elif args.command == "test-key":
            test_key(load_config(config_path))
        elif args.command == "list-chats":
            list_chats(load_config(config_path), args.limit)
        elif args.command == "preview":
            preview(load_config(config_path), args.contact)
        elif args.command == "run":
            try:
                with SingleInstance():
                    run_bridge(load_config(config_path), actual_send=args.send)
            except AlreadyRunningError as exc:
                print(f"提示：{exc}")
        elif args.command == "doctor":
            doctor(load_config(config_path))
        elif args.command == "show-growth":
            show_growth(load_config(config_path))
        elif args.command == "show-memory":
            show_memory(load_config(config_path), args.contact)
        else:
            build_parser().print_help()
    except KeyboardInterrupt:
        print("\n已停止。")
        return 130
    except Exception as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

