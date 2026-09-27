import asyncio
import unittest

from comment_utils import collect_comment_messages


class FakeMessage:
    def __init__(self, message_id, media=None):
        self.id = message_id
        self.media = media


class FakeClient:
    """按 reply_to 返回预置的评论消息列表。"""

    def __init__(self, replies_by_root):
        self.replies_by_root = replies_by_root
        self.calls = []

    def iter_messages(self, peer, reply_to=None, limit=None):
        self.calls.append((peer, reply_to, limit))

        async def generator():
            for message in self.replies_by_root.get(reply_to, []):
                yield message

        return generator()


def run(coro):
    return asyncio.run(coro)


class CollectCommentMessagesTest(unittest.TestCase):
    def test_keeps_only_messages_with_media(self):
        client = FakeClient({
            100: [FakeMessage(1, media="video"), FakeMessage(2, media=None)],
        })
        result = run(collect_comment_messages(client, "discussion", 100, limit=50))
        self.assertEqual([m.id for m in result], [1])

    def test_includes_nested_replies(self):
        client = FakeClient({
            100: [FakeMessage(1, media="video")],
            1: [FakeMessage(2, media="photo")],
        })
        result = run(collect_comment_messages(
            client, "discussion", 100, limit=50, include_nested=True))
        self.assertEqual(sorted(m.id for m in result), [1, 2])

    def test_skips_nested_when_disabled(self):
        client = FakeClient({
            100: [FakeMessage(1, media="video")],
            1: [FakeMessage(2, media="photo")],
        })
        result = run(collect_comment_messages(
            client, "discussion", 100, limit=50, include_nested=False))
        self.assertEqual([m.id for m in result], [1])

    def test_respects_limit(self):
        client = FakeClient({
            100: [FakeMessage(i, media="video") for i in range(1, 11)],
        })
        result = run(collect_comment_messages(client, "discussion", 100, limit=3))
        self.assertEqual(len(result), 3)

    def test_deduplicates_visited_ids(self):
        client = FakeClient({
            100: [FakeMessage(1, media="video")],
            1: [FakeMessage(1, media="video")],
        })
        result = run(collect_comment_messages(client, "discussion", 100, limit=50))
        self.assertEqual([m.id for m in result], [1])


if __name__ == "__main__":
    unittest.main()
