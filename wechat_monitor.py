"""
Read new WeChat desktop messages and write parsed trade signals for MT5.

Usage:
    python wechat_monitor.py
"""

import json
import logging
import os
import sys
import threading

from parser import SignalParser
from signal_writer import SignalWriter

try:
    from ai_parser import AISignalParser, AI_AVAILABLE, resolve_ai_api_key
except ImportError:
    AI_AVAILABLE = False
    AISignalParser = None

    def resolve_ai_api_key(ai_config):
        return ai_config.get("api_key", "") or os.environ.get("GROQ_API_KEY", "")


logger = logging.getLogger(__name__)


def setup_logging(config):
    log_config = config.get("logging", {})
    level = getattr(logging, str(log_config.get("level", "INFO")).upper(), logging.INFO)
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def _deep_merge(base, overlay):
    result = dict(base)
    for key, value in overlay.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def load_config(config_path="config.json", extra_config_paths=None):
    merged = {}
    paths = [config_path]
    if extra_config_paths:
        paths.extend(extra_config_paths)

    for path in paths:
        if not path or not os.path.exists(path):
            continue
        with open(path, "r", encoding="utf-8") as f:
            merged = _deep_merge(merged, json.load(f))
    return merged


def resolve_chat_username(db, chat_name):
    """Resolve a displayed chat name to the database username used by wechatauto."""
    normalized = chat_name.strip().casefold()
    if normalized in {"file transfer", "文件传输助手", "filehelper"}:
        return "filehelper"
    if normalized.startswith("wxid_") or normalized.endswith("@chatroom"):
        return chat_name.strip()

    matches = db.search_contact(chat_name)
    if not matches:
        raise ValueError(f"No WeChat chat matched {chat_name!r}")

    exact_matches = []
    for match in matches:
        values = (
            match.get("nickname"),
            match.get("remark"),
            match.get("username"),
            match.get("name"),
        )
        if any(isinstance(value, str) and value.strip().casefold() == normalized for value in values):
            exact_matches.append(match)

    candidates = exact_matches or matches
    if len(candidates) != 1:
        raise ValueError(
            f"WeChat chat name {chat_name!r} is ambiguous; configure its username instead"
        )

    username = candidates[0].get("username")
    if not username:
        raise ValueError(f"WeChat chat {chat_name!r} has no database username")
    return username


class WeChatMonitor:
    def __init__(self, config):
        self.config = config
        wechat_config = config.get("wechat", {})
        group_names = wechat_config.get("group_names")
        if group_names is None:
            group_names = wechat_config.get("group_name")
        if isinstance(group_names, str):
            group_names = [group_names]
        self.group_names = [
            str(name).strip() for name in (group_names or []) if str(name).strip()
        ]
        self.poll_interval = float(wechat_config.get("poll_interval_seconds", 3))

        sf_config = config["signal_file"]
        self.signal_output_path = sf_config["output_path"]
        self.signal_processed_path = sf_config.get(
            "processed_path",
            os.path.splitext(self.signal_output_path)[0] + ".processed.txt",
        )
        self.clear_signal_queue_on_startup = bool(
            wechat_config.get("clear_signal_queue_on_startup", False)
        )

        p_config = config.get("parser", {})
        regex_parser = SignalParser(
            symbol_aliases=p_config.get("symbol_aliases"),
            default_symbol=p_config.get("default_symbol", "XAUUSD"),
            min_confidence=p_config.get("min_confidence", 0.4),
            pip_value=p_config.get("pip_value", 1.0),
            max_limit_sl_distance=p_config.get("max_limit_sl_distance", 10.0),
            limit_sl_cap_distance=p_config.get("limit_sl_cap_distance", 7.0),
        )
        self.parser = regex_parser if p_config.get("enabled", True) else None
        self.parser_source = "regex" if self.parser else "disabled"

        ai_config = config.get("ai_parser", {})
        resolved_api_key = resolve_ai_api_key(ai_config)
        if (
            self.parser
            and ai_config.get("enabled", False)
            and AI_AVAILABLE
            and resolved_api_key not in ("", "YOUR_GROQ_API_KEY_HERE")
        ):
            try:
                self.parser = AISignalParser(
                    api_key=resolved_api_key,
                    model=ai_config.get("model", "llama-3.3-70b-versatile"),
                    base_url=ai_config.get("base_url", "https://api.groq.com/openai/v1"),
                    fallback_parser=regex_parser,
                )
                self.parser_source = "AI"
            except Exception:
                logger.error("Failed to initialize AI parser; falling back to regex.", exc_info=True)

        self.writer = SignalWriter(
            output_path=self.signal_output_path,
            max_signals=sf_config.get("max_signals_in_file", 50),
            temp_suffix=sf_config.get("temp_suffix", ".tmp"),
            encoding=sf_config.get("encoding", "utf-8"),
            processed_path=self.signal_processed_path,
        )
        self.db = None
        self.listener = None
        self.stop_event = threading.Event()

    @staticmethod
    def _on_text_message(message, chat_name, parser, writer):
        message_type = str(message.get("type", "")).strip().casefold()
        sender = str(message.get("sender_id") or "unknown")
        text = message.get("content")
        if isinstance(text, str) and text.strip():
            logger.info(
                "Read WeChat message | chat=%s | sender=%s | type=%s\n%s",
                chat_name,
                sender,
                message_type or "unknown",
                text,
            )
        else:
            logger.info(
                "Read WeChat message | chat=%s | sender=%s | type=%s | no text content",
                chat_name,
                sender,
                message_type or "unknown",
            )

        if message_type not in {"文本", "text"}:
            return
        if not isinstance(text, str) or not text.strip():
            return
        if parser is None:
            return

        try:
            signal = parser.parse(text, sender)
        except Exception as exc:
            logger.error("Could not parse a new message from %s: %s", chat_name, exc)
            raise

        if signal is None:
            return

        logger.info(
            "Signal detected from %s: %s %s Entry: %s-%s SL: %s TPs: %s",
            chat_name,
            signal.side,
            signal.symbol,
            signal.entry_min,
            signal.entry_max,
            signal.stop_loss,
            signal.take_profits,
        )
        if writer.write_signal(signal):
            logger.info("Signal written to file: %s", signal.signal_id)
        elif writer.is_duplicate(signal):
            logger.debug("Duplicate signal skipped: %s", signal.signal_id)
        else:
            raise RuntimeError(f"Could not write signal {signal.signal_id}")

    def start(self):
        if not self.group_names:
            raise ValueError("No WeChat chats configured. Add wechat.group_names to config.local.json.")

        try:
            from wechatauto import WeChatDB
            from wechatauto.db import Listener
        except ImportError as exc:
            raise RuntimeError(
                "The WeChat database reader is not installed. "
                "Install dependencies with: python -m pip install -r requirements.txt"
            ) from exc

        self.db = WeChatDB()
        wechat_config = self.config.get("wechat", {})
        watermark_path = wechat_config.get("watermark_path")
        if not watermark_path:
            watermark_path = os.path.join(
                os.path.dirname(self.signal_output_path) or ".",
                "wechat_listener_watermark.json",
            )
        self.listener = Listener(
            self.db,
            interval=self.poll_interval,
            watermark_file=watermark_path,
        )

        resolved_chats = {}
        for chat_name in self.group_names:
            username = resolve_chat_username(self.db, chat_name)
            if username in resolved_chats:
                logger.warning(
                    "Skipping duplicate WeChat chat configuration: %s",
                    chat_name,
                )
                continue
            resolved_chats[username] = chat_name
            callback = lambda message, listener, name=chat_name: self._on_text_message(
                message, name, self.parser, self.writer
            )
            self.listener.add_listener(username, callback)

        if not resolved_chats:
            raise ValueError("No WeChat chats could be registered for listening")

        logger.info(
            "Connected to WeChat local message database for: %s",
            ", ".join(resolved_chats.values()),
        )
        return True

    def monitor_loop(self):
        logger.info("Starting read-only WeChat message listener")
        logger.info("Polling every %s seconds", self.poll_interval)
        logger.info("Signal file: %s", self.signal_output_path)

        if self.clear_signal_queue_on_startup:
            logger.info("Clearing stale queued signals before monitoring.")
            self.writer.clear()

        self.listener.start()
        try:
            while not self.stop_event.wait(1):
                pass
        except KeyboardInterrupt:
            logger.info("WeChat monitoring stopped by user (Ctrl+C)")
        finally:
            self.listener.stop()


def main():
    config_path = sys.argv[1] if len(sys.argv) > 1 else "config.json"
    local_config_path = os.path.join(os.path.dirname(os.path.abspath(config_path)), "config.local.json")
    config = load_config(config_path, [local_config_path] if os.path.exists(local_config_path) else [])
    setup_logging(config)

    if not config.get("wechat", {}).get("enabled", True):
        logger.info("WeChat monitoring is disabled (wechat.enabled=false).")
        return

    monitor = None
    try:
        monitor = WeChatMonitor(config)
        monitor.start()
        monitor.monitor_loop()
    except KeyboardInterrupt:
        logger.info("Shutting down WeChat monitor.")
    except Exception as exc:
        logger.error("WeChat monitor failed: %s", exc)
        sys.exit(1)


if __name__ == "__main__":
    main()
