import unittest
from types import SimpleNamespace

from wechat_monitor import WeChatMonitor, resolve_chat_username


class FakeDatabase:
    def __init__(self, matches):
        self.matches = matches

    def search_contact(self, _query):
        return self.matches


class WeChatMonitorTests(unittest.TestCase):
    def test_file_transfer_resolves_to_builtin_chat_id(self):
        self.assertEqual(resolve_chat_username(FakeDatabase([]), "File Transfer"), "filehelper")

    def test_exact_chat_name_resolves_even_with_fuzzy_matches(self):
        db = FakeDatabase([
            {"username": "room_one@chatroom", "nickname": "Trading Room"},
            {"username": "room_two@chatroom", "nickname": "Trading Room VIP"},
        ])
        self.assertEqual(resolve_chat_username(db, "Trading Room"), "room_one@chatroom")

    def test_ambiguous_chat_name_fails_instead_of_selecting_wrong_chat(self):
        db = FakeDatabase([
            {"username": "room_one@chatroom", "nickname": "Signals"},
            {"username": "room_two@chatroom", "nickname": "Signals"},
        ])
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            resolve_chat_username(db, "Signals")

    def test_non_text_messages_are_ignored(self):
        class Parser:
            def parse(self, *_args):
                raise AssertionError("non-text messages must not be parsed")

        class Writer:
            def write_signal(self, _signal):
                raise AssertionError("non-text messages must not be written")

        WeChatMonitor._on_text_message(
            {"type": "图片", "content": "BUY GOLD @ 2350"},
            "File Transfer",
            Parser(),
            Writer(),
        )

    def test_every_message_is_logged_with_content_when_available(self):
        class Parser:
            def parse(self, *_args):
                raise AssertionError("non-text messages must not be parsed")

        class Writer:
            def write_signal(self, _signal):
                raise AssertionError("non-text messages must not be written")

        with self.assertLogs("wechat_monitor", level="INFO") as captured:
            WeChatMonitor._on_text_message(
                {"type": "图片", "content": "chart.png", "sender_id": "sender-1"},
                "File Transfer",
                Parser(),
                Writer(),
            )
        self.assertIn("Read WeChat message", captured.output[0])
        self.assertIn("chart.png", captured.output[0])

    def test_text_signal_is_parsed_and_written(self):
        signal = SimpleNamespace(
            signal_id="signal-1",
            side="BUY",
            symbol="XAUUSD",
            entry_min=2350.0,
            entry_max=2350.0,
            stop_loss=2345.0,
            take_profits=[2360.0],
        )

        class Parser:
            def parse(self, text, sender):
                self.args = (text, sender)
                return signal

        class Writer:
            def __init__(self):
                self.written = []

            def write_signal(self, value):
                self.written.append(value)
                return True

            def is_duplicate(self, _value):
                return False

        parser = Parser()
        writer = Writer()
        WeChatMonitor._on_text_message(
            {"type": "文本", "content": "BUY GOLD @ 2350 SL 2345 TP 2360", "sender_id": "sender-1"},
            "File Transfer",
            parser,
            writer,
        )
        self.assertEqual(parser.args, ("BUY GOLD @ 2350 SL 2345 TP 2360", "sender-1"))
        self.assertEqual(writer.written, [signal])


if __name__ == "__main__":
    unittest.main()
