import json
import os


CONTAINER_SESSION_FILE = "/app/session/session.session"
LOCAL_SESSION_FILE = "session/session.session"
DEFAULT_CONFIG_FILE_NAME = "telegram_config.json"


def get_session_file_path():
    configured = (os.getenv("SESSION_FILE") or "").strip()
    if configured:
        return os.path.abspath(configured)

    default_path = CONTAINER_SESSION_FILE if os.path.isdir("/app") else LOCAL_SESSION_FILE
    return os.path.abspath(default_path)


def ensure_session_dir():
    session_path = get_session_file_path()
    session_dir = os.path.dirname(session_path)
    if session_dir:
        os.makedirs(session_dir, exist_ok=True)
    return session_path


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
