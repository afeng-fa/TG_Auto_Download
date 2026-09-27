from typing import NamedTuple, Optional, Union
from urllib.parse import parse_qs, urlparse


class ParsedLink(NamedTuple):
    chat_id: Union[int, str]
    msg_id: int
    comment_id: Optional[int]


def parse_telegram_link(link: str) -> ParsedLink:
    parsed = urlparse(link.strip())
    path_parts = [part for part in parsed.path.split("/") if part]

    if len(path_parts) < 2:
        raise ValueError("无效的链接格式")

    try:
        msg_id = int(path_parts[-1])
    except ValueError as exc:
        raise ValueError("无效的消息 ID") from exc

    if path_parts[0] == "c":
        if len(path_parts) < 3:
            raise ValueError("无效的私有频道链接格式")
        chat_id: Union[int, str] = int(f"-100{path_parts[1]}")
    else:
        chat_id = path_parts[-2]

    comment_id: Optional[int] = None
    raw_comment = (parse_qs(parsed.query).get("comment") or [None])[0]
    if raw_comment:
        try:
            comment_id = int(raw_comment)
        except ValueError as exc:
            raise ValueError("无效的评论 ID") from exc

    return ParsedLink(chat_id=chat_id, msg_id=msg_id, comment_id=comment_id)
