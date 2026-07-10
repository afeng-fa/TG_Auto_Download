import asyncio
import os

from dotenv import load_dotenv
from telethon import TelegramClient
from telegram_config import (
    ensure_session_dir,
    get_config_file_path,
    get_session_login_lock_path,
    get_temp_session_file_path,
    load_telegram_config,
    save_telegram_config,
)

load_dotenv()


def cleanup_session_artifacts(session_path):
    for path in (
        session_path,
        f"{session_path}-journal",
        f"{session_path}-shm",
        f"{session_path}-wal",
    ):
        if os.path.exists(path):
            os.remove(path)


def prompt_api_config():
    existing = load_telegram_config()
    if existing:
        config_source = "环境变量" if existing.get("source") == "env" else existing.get("path", get_config_file_path())
        print(f"检测到现有 Telegram API 配置来源：{config_source}")
        reuse = input("是否直接复用当前配置？[Y/n]: ").strip().lower()
        if reuse in ("", "y", "yes"):
            return existing["api_id"], existing["api_hash"], existing.get("path")

    while True:
        api_id = input("请输入 Telegram API_ID: ").strip()
        api_hash = input("请输入 Telegram API_HASH: ").strip()

        if not api_id or not api_hash:
            print("API_ID 和 API_HASH 都不能为空，请重试。")
            continue

        if not api_id.isdigit():
            print("API_ID 必须是纯数字，请重试。")
            continue

        config_path = save_telegram_config(api_id, api_hash)
        print(f"Telegram API 配置已保存到: {config_path}")
        return api_id, api_hash, config_path


async def main():
    api_id, api_hash, _ = prompt_api_config()
    session_path = ensure_session_dir()
    temp_session_path = get_temp_session_file_path()
    lock_path = get_session_login_lock_path()
    verify_client = None
    cleanup_session_artifacts(temp_session_path)

    with open(lock_path, "w", encoding="utf-8") as f:
        f.write("interactive login in progress\n")

    client = TelegramClient(
        temp_session_path,
        api_id,
        api_hash,
        device_model="TG Auto Downloader",
        system_version="Windows",
        app_version="1.0.0"
    )

    try:
        print("正在启动 Telegram 登录流程...")
        await client.start()
        client.session.save()
        me = await client.get_me()
        if me is None:
            raise RuntimeError("登录流程已结束，但当前 session 仍未授权。")

        if not os.path.isfile(temp_session_path) or os.path.getsize(temp_session_path) <= 0:
            raise RuntimeError(f"临时 session 文件未成功写入: {temp_session_path}")

        await client.disconnect()
        client = None

        verify_client = TelegramClient(
            temp_session_path,
            api_id,
            api_hash,
            device_model="TG Auto Downloader",
            system_version="Windows",
            app_version="1.0.0"
        )
        try:
            await verify_client.connect()
            verify_me = await verify_client.get_me()
            if verify_me is None:
                raise RuntimeError("session 文件已写入，但重新打开后仍未授权。")
        finally:
            await verify_client.disconnect()
            verify_client = None

        os.replace(temp_session_path, session_path)

        print(f"Session 生成成功，当前账号: {me.username or me.first_name}")
        print(f"Session 文件位置: {session_path}")
    finally:
        cleanup_session_artifacts(temp_session_path)
        if os.path.exists(lock_path):
            os.remove(lock_path)
        if verify_client is not None:
            await verify_client.disconnect()
        if client is not None:
            await client.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
