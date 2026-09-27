import unittest

from link_utils import parse_telegram_link


class ParseTelegramLinkTest(unittest.TestCase):
    def test_public_channel_link(self):
        parsed = parse_telegram_link("https://t.me/somechannel/123")
        self.assertEqual(parsed.chat_id, "somechannel")
        self.assertEqual(parsed.msg_id, 123)
        self.assertIsNone(parsed.comment_id)

    def test_private_channel_link(self):
        parsed = parse_telegram_link("https://t.me/c/1234567890/55")
        self.assertEqual(parsed.chat_id, -1001234567890)
        self.assertEqual(parsed.msg_id, 55)
        self.assertIsNone(parsed.comment_id)

    def test_comment_link_sets_comment_id(self):
        parsed = parse_telegram_link("https://t.me/somechannel/123?comment=987")
        self.assertEqual(parsed.chat_id, "somechannel")
        self.assertEqual(parsed.msg_id, 123)
        self.assertEqual(parsed.comment_id, 987)

    def test_private_comment_link(self):
        parsed = parse_telegram_link("https://t.me/c/1234567890/55?comment=66")
        self.assertEqual(parsed.chat_id, -1001234567890)
        self.assertEqual(parsed.msg_id, 55)
        self.assertEqual(parsed.comment_id, 66)

    def test_invalid_link_raises(self):
        with self.assertRaises(ValueError):
            parse_telegram_link("https://t.me/onlychannel")

    def test_invalid_comment_raises(self):
        with self.assertRaises(ValueError):
            parse_telegram_link("https://t.me/somechannel/123?comment=abc")


if __name__ == "__main__":
    unittest.main()
