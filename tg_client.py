import os
import asyncio
import threading
from telethon import TelegramClient
from telethon.errors import AuthKeyDuplicatedError, FloodWaitError
from telethon.utils import get_peer_id
from dotenv import load_dotenv
from comment_utils import collect_comment_messages
from link_utils import parse_telegram_link
from media_utils import infer_extension
from telegram_config import (
    ensure_session_dir,
    get_session_dir,
    get_session_file_path,
    get_session_pool_paths,
    load_telegram_config,
)

try:
    import fcntl
except ImportError:  # Windows 下无 fcntl，跳过实例锁
    fcntl = None

load_dotenv()

ALBUM_SCAN_BATCH_SIZE = int(os.getenv("ALBUM_SCAN_BATCH_SIZE", "10"))
ALBUM_SCAN_MAX_MESSAGES = int(os.getenv("ALBUM_SCAN_MAX_MESSAGES", "50"))
COMMENT_SCAN_LIMIT = int(os.getenv("COMMENT_SCAN_LIMIT", "100"))
COMMENT_INCLUDE_NESTED = os.getenv("COMMENT_INCLUDE_NESTED", "true").lower() == "true"
# 连接阶段对"session 被两个 IP 同时使用"的瞬时冲突（如代理出口 IP 切换瞬间）
# 做断连 + 短退避重试；与 telegram-mcp 启动期容忍冲突的策略一致。
CONNECT_MAX_ATTEMPTS = max(2, int(os.getenv("TG_CONNECT_MAX_ATTEMPTS", "4")))
CONFLICT_RETRY_DELAY_CAP = 15
# 后台健康巡检：空闲期主动发现并重建死连接，避免用户请求时才触发恢复风暴。
HEALTH_CHECK_INTERVAL = int(os.getenv("TG_HEALTH_CHECK_INTERVAL", "120"))
DISCONNECT_TIMEOUT = 10.0
CLIENT_RETRY_KEYWORDS = (
    "disconnect",
    "connection",
    "timeout",
    "reset",
    "broken pipe",
    "transport",
    "closed",
)

client = None
client_lock = asyncio.Lock()

_session_pool_paths = None
_session_pool_index = 0
_session_lock_handle = None
_health_monitor_task = None

telethon_loop = asyncio.new_event_loop()


class TelegramOperationError(Exception):
    def __init__(self, message, error_type="telegram_error", retryable=False):
        super().__init__(message)
        self.message = message
        self.error_type = error_type
        self.retryable = retryable


def start_telethon_loop(loop):
    asyncio.set_event_loop(loop)
    loop.run_forever()


threading.Thread(target=start_telethon_loop, args=(telethon_loop,), daemon=True).start()


def run_async_in_thread(coro):
    future = asyncio.run_coroutine_threadsafe(coro, telethon_loop)
    return future.result()


def get_api_credentials():
    config = load_telegram_config()
    if not config:
        return None, None, None
    return config["api_id"], config["api_hash"], config.get("path")


def get_session_pool():
    global _session_pool_paths
    if _session_pool_paths is None:
        _session_pool_paths = get_session_pool_paths()
    return _session_pool_paths


def _session_pool_index_path():
    return os.path.join(get_session_dir(), ".session_pool_index")


def _load_session_pool_index():
    """跨进程记住当前使用的池下标（bootstrap 预检查轮转过的主服务也要沿用）。"""
    try:
        with open(_session_pool_index_path(), "r", encoding="utf-8") as f:
            return max(0, int(f.read().strip() or 0))
    except Exception:
        return 0


def _save_session_pool_index(index):
    try:
        with open(_session_pool_index_path(), "w", encoding="utf-8") as f:
            f.write(str(index))
    except Exception:
        pass


def current_session_path():
    pool = get_session_pool()
    index = min(max(_session_pool_index, 0), len(pool) - 1)
    return pool[index]


def rotate_session_pool(reason):
    """切换到下一份备用 session；全部用尽时返回 None。"""
    global _session_pool_index
    pool = get_session_pool()
    if len(pool) <= 1 or _session_pool_index >= len(pool) - 1:
        return None
    _session_pool_index += 1
    _save_session_pool_index(_session_pool_index)
    print(f"切换到备用 session（{reason}）：{current_session_path()}")
    return current_session_path()


def _acquire_session_lock():
    """同机多进程防抢：flock 独占，进程退出自动释放，无残留锁文件问题。"""
    global _session_lock_handle
    if _session_lock_handle is not None or fcntl is None:
        return
    lock_path = os.path.join(get_session_dir(), ".instance.lock")
    handle = open(lock_path, "a+")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        raise TelegramOperationError(
            "同一 session 文件已被本机另一个进程占用（可能重复启动了实例）。"
            "请先停掉旧进程，或为每个实例配置独立的 session 文件。",
            error_type="instance_busy",
        )
    try:
        handle.seek(0)
        handle.truncate()
        handle.write(f"pid={os.getpid()}\n")
        handle.flush()
    except OSError:
        pass
    _session_lock_handle = handle


def release_session_lock():
    global _session_lock_handle
    if _session_lock_handle is not None:
        try:
            _session_lock_handle.close()
        except Exception:
            pass
        _session_lock_handle = None


def create_client():
    ensure_session_dir()
    api_id, api_hash, _ = get_api_credentials()
    session_path = current_session_path()
    session_dir = os.path.dirname(session_path)
    if session_dir:
        os.makedirs(session_dir, exist_ok=True)
    _acquire_session_lock()
    return TelegramClient(
        session_path,
        api_id,
        api_hash,
        device_model="TG Auto Downloader",
        system_version="Windows",
        app_version="1.0.0"
    )


async def _disconnect_client(active_client, timeout=DISCONNECT_TIMEOUT):
    """确认旧连接彻底关闭后再建新连接，避免两条连接同时持有同一个 auth key。"""
    if active_client is None:
        return
    try:
        await asyncio.wait_for(active_client.disconnect(), timeout=timeout)
    except asyncio.TimeoutError:
        print(f"关闭旧客户端超过 {timeout:.0f} 秒，放弃等待。")
    except Exception as exc:
        print(f"关闭旧客户端失败: {exc}")
    finally:
        session_close = getattr(getattr(active_client, "session", None), "close", None)
        if callable(session_close):
            try:
                session_close()
            except Exception:
                pass


async def rebuild_client():
    global client

    old_client = client
    client = None

    await _disconnect_client(old_client)

    client = create_client()
    return client


_session_pool_index = _load_session_pool_index()


async def ensure_client_ready(interactive=False, force_recreate=False):
    api_id, api_hash, _ = get_api_credentials()
    if not api_id or not api_hash:
        session_dir = os.path.dirname(get_session_file_path()) or "."
        return False, TelegramOperationError(
            f"未检测到 Telegram API 配置，请先运行 generate_session.py 完成初始化。"
            f" 配置文件会保存到 `{session_dir}`。",
            error_type="session_invalid",
        )

    async with client_lock:
        return await ensure_client_ready_locked(interactive=interactive, force_recreate=force_recreate)


async def ensure_client_ready_smart(interactive=False):
    """带 session 池轮换：当前 session 永久不可用（冲突/未授权）时自动切换备份重试。"""
    pool = get_session_pool()
    error = None
    for _ in range(len(pool)):
        ready, error = await ensure_client_ready(interactive=interactive, force_recreate=True)
        if ready:
            return True, None
        error_type = getattr(error, "error_type", None)
        if error_type in {"session_conflict", "session_invalid"} and rotate_session_pool(error_type or "session 不可用"):
            continue
        return False, error
    return False, error


async def ensure_client_ready_locked(interactive=False, force_recreate=False):
    global client

    for attempt in range(CONNECT_MAX_ATTEMPTS):
        try:
            if client is None or force_recreate or attempt > 0:
                await rebuild_client()

            if interactive:
                await client.start()
            else:
                if not client.is_connected():
                    await client.connect()

            me = await client.get_me()
            if me is None:
                await _disconnect_client(client)
                client = None
                return False, TelegramOperationError(
                    "当前 Telegram session 未授权，请重新生成 session 文件。",
                    error_type="session_invalid",
                )

            print(f"Telegram Client Ready: {me.username or me.first_name}")
            _schedule_health_monitor()
            return True, None
        except AuthKeyDuplicatedError as exc:
            # 同一 session 被两个 IP 同时使用（常见于代理出口 IP 切换瞬间）。
            # 断开旧连接后短退避重试，等服务器端旧连接记录失效；这是瞬时冲突的正常恢复路径。
            if attempt >= CONNECT_MAX_ATTEMPTS - 1:
                print(f"Telegram session 冲突持续未恢复: {exc}")
                return False, TelegramOperationError(
                    "Telegram session 冲突：同一 session 正被两个不同 IP 同时使用，多次重试仍未恢复。"
                    "请检查是否有重复实例或其他设备在使用同一 session；必要时重新生成 session 文件。",
                    error_type="session_conflict",
                )
            delay = min(2 ** (attempt + 1), CONFLICT_RETRY_DELAY_CAP)
            print(
                f"Telegram session 冲突（出口 IP 可能刚切换），{delay} 秒后重试"
                f"（第 {attempt + 1}/{CONNECT_MAX_ATTEMPTS} 次）: {exc}"
            )
            await _disconnect_client(client)
            client = None
            await asyncio.sleep(delay)
        except TelegramOperationError as exc:
            if exc.error_type == "instance_busy" or attempt >= CONNECT_MAX_ATTEMPTS - 1:
                return False, exc
            delay = min(2 ** attempt, 3)
            print(
                f"Telegram 客户端状态异常，{delay} 秒后重建重试"
                f"（第 {attempt + 1}/{CONNECT_MAX_ATTEMPTS} 次）: {exc.message}"
            )
            await _disconnect_client(client)
            client = None
            await asyncio.sleep(delay)
        except Exception as exc:
            if attempt >= CONNECT_MAX_ATTEMPTS - 1:
                print(f"Telegram 客户端初始化失败: {exc}")
                # 网络类失败（DNS/超时/断连）不代表 session 本身有问题，
                # 避免 ensure_client_ready_smart 因此白白轮换新 session。
                error_type = "network_error" if should_retry(exc) else "session_invalid"
                return False, TelegramOperationError(
                    f"Telegram 客户端初始化失败: {exc}",
                    error_type=error_type,
                    retryable=error_type == "network_error",
                )

            delay = min(2 ** attempt, 3)
            print(
                f"Telegram 客户端状态异常，{delay} 秒后重建重试"
                f"（第 {attempt + 1}/{CONNECT_MAX_ATTEMPTS} 次）: {exc}"
            )
            await _disconnect_client(client)
            client = None
            await asyncio.sleep(delay)


def _schedule_health_monitor():
    global _health_monitor_task
    if HEALTH_CHECK_INTERVAL <= 0:
        return
    if _health_monitor_task is not None and not _health_monitor_task.done():
        return
    try:
        _health_monitor_task = asyncio.ensure_future(_health_monitor_loop())
    except RuntimeError:
        pass


async def _health_monitor_loop():
    """空闲期巡检：连接死了尽早重建，避免用户提交下载时才撞上死连接。"""
    while True:
        await asyncio.sleep(HEALTH_CHECK_INTERVAL)
        async with client_lock:
            active = client
            if active is None:
                continue
            try:
                if not active.is_connected():
                    raise ConnectionError("客户端未连接")
                await asyncio.wait_for(active.get_me(), timeout=20)
            except Exception as exc:
                print(f"健康巡检失败，正在重建客户端: {exc}")
                try:
                    await rebuild_client()
                    if not client.is_connected():
                        await client.connect()
                    await asyncio.wait_for(client.get_me(), timeout=20)
                    print("健康巡检重建成功。")
                except Exception as exc2:
                    print(f"健康巡检重建失败，等待下次巡检或用户请求时恢复: {exc2}")
                    await _disconnect_client(client)
                    client = None


async def init_client(interactive=False):
    ready, error = await ensure_client_ready_smart(interactive=interactive)
    if ready:
        return True

    print(getattr(error, "message", error))
    return False


async def close_client():
    global client

    async with client_lock:
        active = client
        client = None
        await _disconnect_client(active)
        release_session_lock()


def should_retry(exc):
    if isinstance(exc, (ConnectionError, TimeoutError, asyncio.TimeoutError, OSError)):
        return True

    exc_msg = str(exc).lower()
    return any(keyword in exc_msg for keyword in CLIENT_RETRY_KEYWORDS)


def classify_operation_exception(exc, action_name):
    if isinstance(exc, TelegramOperationError):
        return exc

    if isinstance(exc, ValueError):
        return TelegramOperationError(str(exc), error_type="invalid_link")

    if isinstance(exc, FloodWaitError):
        wait_seconds = getattr(exc, "seconds", 0)
        if wait_seconds > 0:
            message = f"Telegram 限流，请等待 {wait_seconds} 秒后再试。"
        else:
            message = "Telegram 当前限流，请稍后再试。"
        return TelegramOperationError(message, error_type="rate_limited")

    if isinstance(exc, AuthKeyDuplicatedError):
        return TelegramOperationError(
            "Telegram session 冲突：同一 session 被两个不同 IP 同时使用，正在自动重试；"
            "若持续出现请检查重复实例，或重新生成 session 文件。",
            error_type="session_conflict",
            retryable=True,
        )

    exc_name = type(exc).__name__
    if exc_name in {"ChannelPrivateError", "ChatAdminRequiredError", "UserNotParticipantError"}:
        return TelegramOperationError(
            "当前账号无权访问该消息，请确认已加入对应频道或群组。",
            error_type="no_permission",
        )

    if exc_name in {"MsgIdInvalidError", "MessageIdInvalidError"}:
        return TelegramOperationError(
            "消息不存在或链接已失效，请检查消息链接是否正确。",
            error_type="message_not_found",
        )

    if exc_name in {
        "AuthKeyUnregisteredError",
        "AuthKeyInvalidError",
        "SessionRevokedError",
        "UnauthorizedError",
        "UserDeactivatedError",
        "UserDeactivatedBanError",
    }:
        return TelegramOperationError(
            "当前 Telegram session 已失效，请重新生成 session 文件。",
            error_type="session_invalid",
        )

    if exc_name in {
        "UsernameInvalidError",
        "UsernameNotOccupiedError",
        "InviteHashInvalidError",
        "InviteHashExpiredError",
    }:
        return TelegramOperationError(
            "Telegram 链接格式不正确，或频道/群组地址无效。",
            error_type="invalid_link",
        )

    if should_retry(exc):
        return TelegramOperationError(
            f"{action_name}时 Telegram 连接异常，请稍后重试。",
            error_type="network_error",
            retryable=True,
        )

    return TelegramOperationError(
        f"{action_name}失败: {exc}",
        error_type="telegram_error",
    )


async def call_with_recovery(operation, action_name):
    ready, error = await ensure_client_ready_smart(interactive=False)
    if not ready:
        raise error if isinstance(error, TelegramOperationError) else TelegramOperationError(
            error, error_type="session_invalid"
        )

    conflict_retry_done = False
    for attempt in range(3):
        try:
            return await operation(client)
        except Exception as exc:
            classified_error = classify_operation_exception(exc, action_name)
            if classified_error.error_type == "session_conflict" and not conflict_retry_done:
                # 冲突在 ensure_client_ready 内部已重试多次；这里再给一次重建机会，
                # 仍失败则轮换到备用 session 后整体重试一次。
                conflict_retry_done = True
                await asyncio.sleep(1)
                ready, error = await ensure_client_ready_smart(interactive=False)
                if ready:
                    try:
                        return await operation(client)
                    except Exception:
                        pass  # 再次失败则落入下方统一的重试/轮换/报错逻辑
                else:
                    raise error if isinstance(error, TelegramOperationError) else classified_error

            if not classified_error.retryable or attempt == 2:
                if classified_error.error_type in {"session_conflict", "session_invalid"}:
                    if rotate_session_pool(classified_error.error_type):
                        await asyncio.sleep(1)
                        return await call_with_recovery(operation, action_name)
                raise classified_error

            wait_seconds = min(2 ** attempt, 3)
            print(f"{action_name} 失败，{wait_seconds} 秒后重建客户端并重试: {exc}")
            await asyncio.sleep(wait_seconds)
            ready, error = await ensure_client_ready(interactive=False, force_recreate=True)
            if not ready:
                raise error if isinstance(error, TelegramOperationError) else TelegramOperationError(
                    error, error_type="session_invalid"
                )


async def collect_grouped_messages(active_client, chat_id, anchor_message):
    grouped_id = getattr(anchor_message, "grouped_id", None)
    if not grouped_id:
        return [anchor_message]

    messages_by_id = {anchor_message.id: anchor_message}

    async def scan_older():
        cursor_id = anchor_message.id
        while len(messages_by_id) < ALBUM_SCAN_MAX_MESSAGES:
            batch = []
            async for batch_message in active_client.iter_messages(
                chat_id,
                limit=ALBUM_SCAN_BATCH_SIZE,
                max_id=cursor_id,
            ):
                batch.append(batch_message)

            if not batch:
                break

            found_matching = False
            for batch_message in batch:
                if batch_message.grouped_id == grouped_id:
                    messages_by_id[batch_message.id] = batch_message
                    cursor_id = min(cursor_id, batch_message.id)
                    found_matching = True
                    if len(messages_by_id) >= ALBUM_SCAN_MAX_MESSAGES:
                        return
                    continue

                if found_matching:
                    return

                return

            if not found_matching:
                return

    async def scan_newer():
        cursor_id = anchor_message.id
        while len(messages_by_id) < ALBUM_SCAN_MAX_MESSAGES:
            batch = []
            async for batch_message in active_client.iter_messages(
                chat_id,
                limit=ALBUM_SCAN_BATCH_SIZE,
                min_id=cursor_id,
                reverse=True,
            ):
                batch.append(batch_message)

            if not batch:
                break

            found_matching = False
            for batch_message in batch:
                if batch_message.grouped_id == grouped_id:
                    messages_by_id[batch_message.id] = batch_message
                    cursor_id = max(cursor_id, batch_message.id)
                    found_matching = True
                    if len(messages_by_id) >= ALBUM_SCAN_MAX_MESSAGES:
                        return
                    continue

                if found_matching:
                    return

                return

            if not found_matching:
                return

    await scan_older()
    await scan_newer()
    return sorted(messages_by_id.values(), key=lambda item: item.id)


def _document_attribute_kinds(document):
    kinds = []
    for attr in document.attributes:
        name = type(attr).__name__
        if name == "DocumentAttributeVideo":
            kinds.append("video")
        elif name == "DocumentAttributeAudio":
            kinds.append("voice" if getattr(attr, "voice", False) else "audio")
        elif name == "DocumentAttributeAnimated":
            kinds.append("animated")
        elif name == "DocumentAttributeSticker":
            kinds.append("sticker")
    return kinds


def build_media_item(message, index, total, album_text, raw_chat_id, source="post", comment_id=None):
    file_ext = "bin"
    original_name = "unknown"
    file_size = 0
    duration_str = ""

    if hasattr(message.media, "document"):
        doc = message.media.document
        file_size = doc.size
        file_name = None
        for attr in getattr(doc, "attributes", []):
            if hasattr(attr, "file_name"):
                file_name = attr.file_name
            if hasattr(attr, "duration"):
                duration = attr.duration
                if duration > 0:
                    mins, secs = divmod(int(duration), 60)
                    hours, mins = divmod(mins, 60)
                    duration_str = f"{hours}:{mins:02d}:{secs:02d}" if hours > 0 else f"{mins:02d}:{secs:02d}"
        file_ext = infer_extension(
            file_name=file_name,
            mime_type=getattr(doc, "mime_type", None),
            attribute_kinds=_document_attribute_kinds(doc),
        )
        original_name = file_name or f"media_{message.id}.{file_ext}"
    elif hasattr(message.media, "photo"):
        file_ext = "jpg"
        original_name = f"photo_{message.id}.jpg"
        sizes = []
        for size_item in getattr(message.media.photo, "sizes", []):
            if hasattr(size_item, "size"):
                sizes.append(size_item.size)
            elif hasattr(size_item, "sizes"):
                sizes.append(max(size_item.sizes) if isinstance(size_item.sizes, list) else 0)
        file_size = max(sizes) if sizes else 0
    else:
        file_ext = infer_extension()

    size_mb = f"{file_size / (1024 * 1024):.1f} MB" if file_size else "Unknown"
    msg_text = message.text or album_text or ""
    safe_text = "".join(
        [c for c in msg_text if c.isalnum() or c in (' ', '_', '-', '，', '。', '！', '？', '\n')]
    ).strip()
    safe_text = safe_text.replace('\n', ' ')

    message_name = f"{safe_text}.{file_ext}" if safe_text else f"media_{message.id}.{file_ext}"
    if total > 1:
        name_without_ext = message_name.rsplit('.', 1)[0] if '.' in message_name else message_name
        message_name = f"{name_without_ext}_{index}.{file_ext}"

    item_id = f"tg_comment_{message.id}" if source == "comment" else f"tg_{message.id}"
    return {
        "id": item_id,
        "original_name": original_name,
        "message_name": message_name,
        "type": file_ext,
        "size": size_mb,
        "duration": duration_str,
        "raw_msg_id": message.id,
        "raw_chat_id": raw_chat_id,
        "source": source,
        "comment_id": comment_id,
    }


async def resolve_discussion_peer(active_client, message):
    replies = getattr(message, "replies", None)
    channel_id = getattr(replies, "channel_id", None) if replies else None
    if channel_id:
        try:
            return await active_client.get_entity(channel_id)
        except Exception as exc:
            print(f"获取讨论群失败: {exc}")

    try:
        from telethon.tl.functions.channels import GetFullChannelRequest
        full = await active_client(GetFullChannelRequest(message.peer_id))
        linked_chat_id = getattr(full.full_chat, "linked_chat_id", None)
        if linked_chat_id:
            return await active_client.get_entity(linked_chat_id)
    except Exception as exc:
        print(f"通过 full channel 获取讨论群失败: {exc}")

    return None


async def parse_message(link: str, include_comments: bool = False):
    try:
        parsed = parse_telegram_link(link)
        chat_id, msg_id, comment_id = parsed.chat_id, parsed.msg_id, parsed.comment_id

        async def fetch_messages(active_client):
            print(f"Fetching message: chat_id={chat_id}, msg_id={msg_id}, comment_id={comment_id}")
            message = await active_client.get_messages(chat_id, ids=msg_id)

            if not message:
                return {"status": "error", "message": "无法获取消息，可能无权访问或链接错误", "error_type": "message_not_found"}

            messages_to_process = [message]
            if message.grouped_id:
                try:
                    messages_to_process = await collect_grouped_messages(
                        active_client,
                        chat_id,
                        message,
                    )
                except Exception as exc:
                    print(f"获取相册消息失败: {exc}")

            media_list = []
            album_text = ""
            for album_message in messages_to_process:
                if album_message.text:
                    album_text = album_message.text
                    break

            for index, current_msg in enumerate(messages_to_process, start=1):
                if not current_msg.media:
                    continue
                media_list.append(build_media_item(
                    current_msg, index, len(messages_to_process), album_text, chat_id, source="post"))

            warning = None
            if comment_id is not None or include_comments:
                discussion_peer = await resolve_discussion_peer(active_client, message)
                if discussion_peer is None:
                    if comment_id is not None:
                        return {"status": "error", "message": "该消息没有可访问的评论区", "error_type": "no_discussion"}
                else:
                    discussion_chat_id = get_peer_id(discussion_peer)
                    try:
                        if comment_id is not None:
                            comment_msg = await active_client.get_messages(discussion_peer, ids=comment_id)
                            if comment_msg and comment_msg.media:
                                media_list.append(build_media_item(
                                    comment_msg, 1, 1, album_text, discussion_chat_id,
                                    source="comment", comment_id=comment_id))
                            elif comment_msg is None:
                                warning = "未找到该评论，可能已删除"
                        else:
                            comments = await collect_comment_messages(
                                active_client, discussion_peer, msg_id,
                                limit=COMMENT_SCAN_LIMIT, include_nested=COMMENT_INCLUDE_NESTED)
                            for comment_msg in comments:
                                media_list.append(build_media_item(
                                    comment_msg, 1, 1, album_text, discussion_chat_id,
                                    source="comment", comment_id=comment_msg.id))
                    except FloodWaitError as exc:
                        warning = f"获取评论被限流，请稍后再试（{getattr(exc, 'seconds', 0)} 秒）"
                    except Exception as exc:
                        print(f"获取评论失败: {exc}")
                        warning = "部分评论获取失败"

            if not media_list:
                return {
                    "status": "error",
                    "message": "该消息或相册中不包含任何受支持的媒体文件",
                    "error_type": "no_media",
                }

            result = {"status": "success", "media": media_list}
            if warning:
                result["warning"] = warning
            return result

        return await call_with_recovery(fetch_messages, "解析消息")

    except TelegramOperationError as exc:
        return {"status": "error", "message": exc.message, "error_type": exc.error_type}
    except ValueError as exc:
        return {"status": "error", "message": str(exc), "error_type": "invalid_link"}
    except Exception as exc:
        print(f"解析失败: {exc}")
        return {"status": "error", "message": f"解析失败: {exc}", "error_type": "server_error"}


async def download_media(chat_id, msg_id, save_path, progress_callback=None):
    try:
        async def do_download(active_client):
            message = await active_client.get_messages(chat_id, ids=msg_id)
            if not message or not message.media:
                raise TelegramOperationError("未找到媒体，消息可能已失效或已被删除。", error_type="message_not_found")

            async def internal_progress(current, total):
                if progress_callback:
                    await progress_callback(current, total)

            await active_client.download_media(
                message,
                file=save_path,
                progress_callback=internal_progress
            )

        await call_with_recovery(do_download, "下载媒体")
        return True, ""
    except TelegramOperationError as exc:
        print(f"下载失败: {exc.message}")
        return False, exc.message
    except Exception as exc:
        print(f"下载失败: {exc}")
        return False, f"下载失败: {exc}"
