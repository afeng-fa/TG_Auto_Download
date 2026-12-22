#!/usr/bin/env python3
import os
import signal
import subprocess
import sys
import time
from telegram_config import (
    get_config_file_path,
    get_session_login_lock_path,
    get_session_file_path,
    inspect_session_sqlite,
    load_telegram_config,
)


BOOTSTRAP_RETRY_SECONDS = int(os.getenv("BOOTSTRAP_RETRY_SECONDS", "15"))
CONTAINER_NAME = os.getenv("CONTAINER_NAME", "tg-downloader")
_child_process = None


def log(message):
    print(f"[bootstrap] {message}", flush=True)


def session_file_ready():
    session_file = get_session_file_path()
    return os.path.isfile(session_file) and os.path.getsize(session_file) > 0


def config_file_ready():
    config = load_telegram_config()
    return bool(config and config.get("api_id") and config.get("api_hash"))


def session_file_valid():
    session_info = inspect_session_sqlite(get_session_file_path())
    return bool(session_info.get("exists") and session_info.get("is_sqlite") and session_info.get("can_open"))


def telegram_client_ready():
    try:
        from tg_client import close_client, ensure_client_ready_smart, run_async_in_thread

        try:
            ready, error = run_async_in_thread(ensure_client_ready_smart(interactive=False))
        finally:
            run_async_in_thread(close_client())
        return ready, error
    except Exception as exc:
        return False, f"Telegram 客户端预检查异常: {exc}"


def interactive_login_in_progress():
    return os.path.exists(get_session_login_lock_path())


def wait_for_prerequisites():
    config_path = get_config_file_path()
    session_file = get_session_file_path()

    while True:
        login_in_progress = interactive_login_in_progress()
        ready, error = (False, None)
        if config_file_ready() and session_file_ready() and session_file_valid() and not login_in_progress:
            ready, error = telegram_client_ready()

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

        if login_in_progress:
            log("检测到交互登录正在进行，等待 session 完成授权并写入。")
            time.sleep(BOOTSTRAP_RETRY_SECONDS)
            continue

        if not session_file_valid():
            log(f"session 文件存在，但不是可读的 Telethon SQLite 会话：{session_file}")
            log("请重新执行交互登录以覆盖旧文件：")
            log(f"docker exec -it {CONTAINER_NAME} python generate_session.py")
            time.sleep(BOOTSTRAP_RETRY_SECONDS)
            continue

        if not ready:
            log(f"Telegram 会话预检查未通过：{error}")
            log("请确认 session 已完成授权；如果刚执行完登录，等待几秒后容器会自动重试。")
            time.sleep(BOOTSTRAP_RETRY_SECONDS)
            continue

        log("检测到 Telegram 配置和 session 文件，开始启动 Web 服务。")
        return


def _forward_signal(signum, _frame):
    """把 SIGTERM/SIGINT 转发给 Web 服务子进程，让它先断开 Telegram 连接再退出。

    否则容器被直接杀死时，Telegram 服务器端会残留"该 auth key 绑定在旧 IP"的记录，
    重启后若出口 IP 已变化（代理切换节点），新连接就会触发 auth_key_duplicated。
    """
    global _child_process
    if _child_process is not None and _child_process.poll() is None:
        log(f"收到信号 {signum}，转发给 Web 服务进程，等待其优雅退出...")
        try:
            _child_process.send_signal(signum)
        except Exception as exc:
            log(f"转发信号失败: {exc}")
    else:
        raise SystemExit(0)


def run_web_service():
    global _child_process
    signal.signal(signal.SIGTERM, _forward_signal)
    signal.signal(signal.SIGINT, _forward_signal)

    while True:
        process = subprocess.Popen([sys.executable, "main.py"])
        _child_process = process
        returncode = process.wait()
        _child_process = None
        if returncode == 0:
            return 0

        log(f"Web 服务异常退出，退出码：{returncode}")
        log("如果日志里提示 session 无效，请在容器里重新执行一次交互登录：")
        log(f"docker exec -it {CONTAINER_NAME} python generate_session.py")
        time.sleep(BOOTSTRAP_RETRY_SECONDS)


def main():
    wait_for_prerequisites()
    raise SystemExit(run_web_service())


if __name__ == "__main__":
    main()
