import os
import asyncio
import threading
from urllib.parse import urlparse
from telethon import TelegramClient
from telethon.errors import FloodWaitError
from dotenv import load_dotenv
from telegram_config import ensure_session_dir, get_session_file_path, load_telegram_config

load_dotenv()

ALBUM_SCAN_BATCH_SIZE = int(os.getenv("ALBUM_SCAN_BATCH_SIZE", "10"))
ALBUM_SCAN_MAX_MESSAGES = int(os.getenv("ALBUM_SCAN_MAX_MESSAGES", "50"))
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


def create_client():
    ensure_session_dir()
    api_id, api_hash, _ = get_api_credentials()
    return TelegramClient(
        get_session_file_path(),
        api_id,
        api_hash,
        device_model="TG Auto Downloader",
        system_version="Windows",
        app_version="1.0.0"
    )


async def rebuild_client():
    global client

    old_client = client
    client = None

    if old_client is not None:
        try:
            await old_client.disconnect()
        except Exception as exc:
            print(f"关闭旧客户端失败: {exc}")

    client = create_client()
    return client


async def ensure_client_ready(interactive=False, force_recreate=False):
    api_id, api_hash, config_path = get_api_credentials()
    if not api_id or not api_hash:
        session_dir = os.path.dirname(get_session_file_path()) or "."
        return False, (
            f"未检测到 Telegram API 配置，请先运行 generate_session.py 完成初始化。"
            f" 配置文件会保存到 `{session_dir}`。"
        )

    async with client_lock:
        return await ensure_client_ready_locked(interactive=interactive, force_recreate=force_recreate)


async def ensure_client_ready_locked(interactive=False, force_recreate=False):
    global client

    if client is None or force_recreate:
        await rebuild_client()

    for attempt in range(3):
        try:
            if interactive:
                await client.start()
            else:
                if not client.is_connected():
                    await client.connect()

                if not await client.is_user_authorized():
                    await client.disconnect()
                    return False, (
                        f"未检测到有效 session，请先运行 generate_session.py 生成 `{get_session_file_path()}`。"
                    )

            me = await client.get_me()
            if me is None:
                return False, "当前 Telegram session 未授权，请重新生成 session 文件。"

            print(f"Telegram Client Ready: {me.username or me.first_name}")
            return True, None
        except Exception as exc:
            if attempt == 2:
                print(f"Telegram 客户端初始化失败: {exc}")
                return False, f"Telegram 客户端初始化失败: {exc}"

            print(f"Telegram 客户端状态异常，正在重建后重试: {exc}")
            await asyncio.sleep(min(2 ** attempt, 3))
            await rebuild_client()


async def init_client(interactive=False):
    ready, error = await ensure_client_ready(interactive=interactive)
    if ready:
        return True

    print(error)
    return False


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
    ready, error = await ensure_client_ready(interactive=False)
    if not ready:
        raise TelegramOperationError(error, error_type="session_invalid")

    for attempt in range(3):
        try:
            return await operation(client)
        except Exception as exc:
            classified_error = classify_operation_exception(exc, action_name)
            if not classified_error.retryable or attempt == 2:
                raise classified_error

            wait_seconds = min(2 ** attempt, 3)
            print(f"{action_name} 失败，{wait_seconds} 秒后重建客户端并重试: {exc}")
            await asyncio.sleep(wait_seconds)
            ready, error = await ensure_client_ready(interactive=False, force_recreate=True)
            if not ready:
                raise TelegramOperationError(error, error_type="session_invalid")


def parse_telegram_link(link: str):
    parsed = urlparse(link.strip())
    path_parts = [part for part in parsed.path.split('/') if part]

    if len(path_parts) < 2:
        raise ValueError("无效的链接格式")

    try:
        msg_id = int(path_parts[-1])
    except ValueError as exc:
        raise ValueError("无效的消息 ID") from exc

    if path_parts[0] == 'c':
        if len(path_parts) < 3:
            raise ValueError("无效的私有频道链接格式")
        chat_id = int(f"-100{path_parts[1]}")
    else:
        chat_id = path_parts[-2]

    return chat_id, msg_id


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

async def parse_message(link: str):
    try:
        chat_id, msg_id = parse_telegram_link(link)

        async def fetch_messages(active_client):
            print(f"Fetching message: chat_id={chat_id}, msg_id={msg_id}")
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

            if not message.media:
                return {"status": "error", "message": "该消息不包含任何媒体文件", "error_type": "no_media"}

            media_list = []
            album_text = ""
            for album_message in messages_to_process:
                if album_message.text:
                    album_text = album_message.text
                    break

            for index, current_msg in enumerate(messages_to_process, start=1):
                if not current_msg.media:
                    continue

                file_ext = "unknown"
                original_name = "unknown"
                file_size = 0
                duration_str = ""

                if hasattr(current_msg.media, 'document'):
                    doc = current_msg.media.document
                    file_size = doc.size
                    for attr in doc.attributes:
                        if hasattr(attr, 'file_name'):
                            original_name = attr.file_name
                            if '.' in original_name:
                                file_ext = original_name.split('.')[-1]
                        if hasattr(attr, 'duration'):
                            duration = attr.duration
                            if duration > 0:
                                mins, secs = divmod(int(duration), 60)
                                hours, mins = divmod(mins, 60)
                                if hours > 0:
                                    duration_str = f"{hours}:{mins:02d}:{secs:02d}"
                                else:
                                    duration_str = f"{mins:02d}:{secs:02d}"
                elif hasattr(current_msg.media, 'photo'):
                    file_ext = "jpg"
                    original_name = f"photo_{current_msg.id}.jpg"
                    if hasattr(current_msg.media.photo, 'sizes'):
                        sizes = []
                        for size_item in current_msg.media.photo.sizes:
                            if hasattr(size_item, 'size'):
                                sizes.append(size_item.size)
                            elif hasattr(size_item, 'sizes'):
                                sizes.append(max(size_item.sizes) if isinstance(size_item.sizes, list) else 0)
                        file_size = max(sizes) if sizes else 0

                size_mb = f"{file_size / (1024 * 1024):.1f} MB" if file_size else "Unknown"
                msg_text = current_msg.text or album_text or ""
                safe_text = "".join(
                    [c for c in msg_text if c.isalnum() or c in (' ', '_', '-', '，', '。', '！', '？', '\n')]
                ).strip()
                safe_text = safe_text.replace('\n', ' ')

                message_name = f"{safe_text}.{file_ext}" if safe_text else f"media_{current_msg.id}.{file_ext}"

                if len(messages_to_process) > 1:
                    name_without_ext = message_name.rsplit('.', 1)[0] if '.' in message_name else message_name
                    message_name = f"{name_without_ext}_{index}.{file_ext}"

                media_list.append({
                    "id": f"tg_{current_msg.id}",
                    "original_name": original_name,
                    "message_name": message_name,
                    "type": file_ext,
                    "size": size_mb,
                    "duration": duration_str,
                    "raw_msg_id": current_msg.id,
                    "raw_chat_id": chat_id
                })

            if not media_list:
                return {
                    "status": "error",
                    "message": "该消息或相册中不包含任何受支持的媒体文件",
                    "error_type": "no_media",
                }

            return {"status": "success", "media": media_list}

        return await call_with_recovery(fetch_messages, "解析消息")

    except TelegramOperationError as exc:
        return {"status": "error", "message": exc.message, "error_type": exc.error_type}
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
