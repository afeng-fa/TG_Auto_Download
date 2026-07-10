import asyncio

from dotenv import load_dotenv
from telethon import TelegramClient
from telegram_config import (
    ensure_session_dir,
    get_config_file_path,
    get_session_file_path,
    load_telegram_config,
    save_telegram_config,
)

load_dotenv()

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
    client = TelegramClient(
        get_session_file_path(),
        api_id,
        api_hash,
        device_model="TG Auto Downloader",
        system_version="Windows",
        app_version="1.0.0"
    )

    try:
        print("正在启动 Telegram 登录流程...")
        await client.start()
        me = await client.get_me()
        print(f"Session 生成成功，当前账号: {me.username or me.first_name}")
        print(f"Session 文件位置: {session_path}")
    finally:
        await client.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
