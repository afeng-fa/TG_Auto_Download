#!/usr/bin/env python3
import os
import subprocess
import sys
import time
from telegram_config import get_config_file_path, get_session_file_path, load_telegram_config


BOOTSTRAP_RETRY_SECONDS = int(os.getenv("BOOTSTRAP_RETRY_SECONDS", "15"))
CONTAINER_NAME = os.getenv("CONTAINER_NAME", "tg-downloader")


def log(message):
    print(f"[bootstrap] {message}", flush=True)


def session_file_ready():
    session_file = get_session_file_path()
    return os.path.isfile(session_file) and os.path.getsize(session_file) > 0


def config_file_ready():
    config = load_telegram_config()
    return bool(config and config.get("api_id") and config.get("api_hash"))


def wait_for_prerequisites():
    config_path = get_config_file_path()
    session_file = get_session_file_path()

    while True:
        if not config_file_ready():
            log(f"未检测到 Telegram API 配置文件：{config_path}")
            log("请手动进入当前容器执行一次交互初始化：")
            log(f"docker exec -it {CONTAINER_NAME} python generate_session.py")
            log("脚本会依次提示输入 API_ID、API_HASH、手机号、验证码等信息。")
            time.sleep(BOOTSTRAP_RETRY_SECONDS)
            continue

        if not session_file_ready():
            log(f"未检测到可用 session 文件：{session_file}")
            log("请手动进入当前容器执行一次交互登录：")
            log(f"docker exec -it {CONTAINER_NAME} python generate_session.py")
            log("生成成功后，本容器会自动检测到 session 文件并继续启动 Web 服务。")
            time.sleep(BOOTSTRAP_RETRY_SECONDS)
            continue

        log(f"检测到 Telegram 配置和 session 文件，开始启动 Web 服务。")
        return


def run_web_service():
    while True:
        process = subprocess.run([sys.executable, "main.py"], check=False)
        if process.returncode == 0:
            return 0

        log(f"Web 服务异常退出，退出码：{process.returncode}")
        log("如果日志里提示 session 无效，请在容器里重新执行一次交互登录：")
        log(f"docker exec -it {CONTAINER_NAME} python generate_session.py")
        time.sleep(BOOTSTRAP_RETRY_SECONDS)


def main():
    wait_for_prerequisites()
    raise SystemExit(run_web_service())


if __name__ == "__main__":
    main()
