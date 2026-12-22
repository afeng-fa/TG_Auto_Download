import json
import os
import re
import sqlite3


CONTAINER_SESSION_FILE = "/app/session/session.session"
LOCAL_SESSION_FILE = "session/session.session"
DEFAULT_CONFIG_FILE_NAME = "telegram_config.json"
SESSION_LOGIN_LOCK_FILE_NAME = ".session_login_in_progress"


def inspect_session_sqlite(path=None):
    session_path = os.path.abspath(path or get_session_file_path())
    if not os.path.isfile(session_path):
        return {
            "path": session_path,
            "exists": False,
            "is_sqlite": False,
            "can_open": False,
        }

    try:
        with open(session_path, "rb") as f:
            header = f.read(16)
        if not header.startswith(b"SQLite format 3\x00"):
            return {
                "path": session_path,
                "exists": True,
                "is_sqlite": False,
                "can_open": False,
            }

        conn = sqlite3.connect(f"file:{session_path}?mode=ro", uri=True)
        try:
            conn.execute("select name from sqlite_master where type='table' limit 1")
        finally:
            conn.close()

        return {
            "path": session_path,
            "exists": True,
            "is_sqlite": True,
            "can_open": True,
        }
    except Exception:
        return {
            "path": session_path,
            "exists": True,
            "is_sqlite": True,
            "can_open": False,
        }


def get_session_file_path():
    configured = (os.getenv("SESSION_FILE") or "").strip()
    if configured:
        return os.path.abspath(configured)

    default_path = CONTAINER_SESSION_FILE if os.path.isdir("/app") else LOCAL_SESSION_FILE
    return os.path.abspath(default_path)


def get_session_pool_paths():
    """主 session 在前，SESSION_FILE_POOL 里的备用 session 在后（去重）。

    同一账号的每份 session 文件是一次独立授权（独立 auth key），
    Telegram 只要求"同一个 auth key"不能同时从两个 IP 使用，
    因此多份 session 可以互为备份：当前这份烧掉时切换到下一份。
    """
    primary = get_session_file_path()
    paths = [primary]
    raw = (os.getenv("SESSION_FILE_POOL") or "").strip()
    if raw:
        for token in re.split(r"[\s,;]+", raw):
            token = token.strip()
            if not token:
                continue
            path = os.path.abspath(token)
            if path not in paths:
                paths.append(path)
    return paths


def ensure_session_dir():
    session_path = get_session_file_path()
    session_dir = os.path.dirname(session_path)
    if session_dir:
        os.makedirs(session_dir, exist_ok=True)
    return session_path


def get_session_dir():
    session_path = ensure_session_dir()
    return os.path.dirname(session_path) or "."


def get_session_login_lock_path():
    return os.path.join(get_session_dir(), SESSION_LOGIN_LOCK_FILE_NAME)


def get_temp_session_file_path():
    session_path = ensure_session_dir()
    session_dir = os.path.dirname(session_path) or "."
    session_name = os.path.basename(session_path)

    if session_name.endswith(".session"):
        temp_name = f"{session_name[:-8]}.tmp.session"
    else:
        temp_name = f"{session_name}.tmp.session"

    return os.path.join(session_dir, temp_name)


def get_config_file_path():
    configured_path = os.getenv("TELEGRAM_CONFIG_FILE", "").strip()
    if configured_path:
        return os.path.abspath(configured_path)

    session_path = ensure_session_dir()
    session_dir = os.path.dirname(session_path) or "."
    return os.path.join(session_dir, DEFAULT_CONFIG_FILE_NAME)


def load_telegram_config():
    env_api_id = (os.getenv("API_ID") or "").strip()
    env_api_hash = (os.getenv("API_HASH") or "").strip()
    if env_api_id and env_api_hash:
        return {
            "api_id": env_api_id,
            "api_hash": env_api_hash,
            "source": "env",
        }

    config_path = get_config_file_path()
    if not os.path.isfile(config_path):
        return None

    with open(config_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    api_id = str(data.get("api_id", "")).strip()
    api_hash = str(data.get("api_hash", "")).strip()
    if not api_id or not api_hash:
        return None

    return {
        "api_id": api_id,
        "api_hash": api_hash,
        "source": "file",
        "path": config_path,
    }


def save_telegram_config(api_id, api_hash):
    config_path = get_config_file_path()
    config_dir = os.path.dirname(config_path)
    if config_dir:
        os.makedirs(config_dir, exist_ok=True)

    payload = {
        "api_id": str(api_id).strip(),
        "api_hash": str(api_hash).strip(),
    }
    with open(config_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=True, indent=2)
        f.write("\n")
    return config_path
