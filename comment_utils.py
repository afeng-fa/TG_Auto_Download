MAX_COMMENT_DEPTH = 3


async def collect_comment_messages(client, discussion_peer, post_id, limit=100, include_nested=True):
    """拉取 post 的评论，只返回带媒体的消息；可选包含嵌套回复，受 limit 约束。"""
    media_messages = []
    seen = set()
    visited = [0]

    async def walk(root_id, depth):
        if visited[0] >= limit:
            return
        async for message in client.iter_messages(discussion_peer, reply_to=root_id, limit=limit):
            if visited[0] >= limit:
                return
            message_id = getattr(message, "id", None)
            if message_id is None or message_id in seen:
                continue
            seen.add(message_id)
            visited[0] += 1
            if getattr(message, "media", None):
                media_messages.append(message)
            if include_nested and depth < MAX_COMMENT_DEPTH:
                await walk(message_id, depth + 1)

    await walk(post_id, 0)
    return media_messages
