import asyncio
import hashlib
import hmac
import os
import secrets
import signal
import threading
import time
import uuid
from functools import wraps

from flask import (
    Flask,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

from database import (
    add_task,
    clear_all_tasks,
    clear_auth_attempt,
    clear_expired_auth_attempts,
    get_all_tasks,
    get_auth_attempt,
    get_auth_settings,
    init_db,
    upsert_auth_attempt,
    upsert_auth_settings,
    update_task_progress,
    update_task_status,
)
from tg_client import download_media, init_client, parse_message

DEFAULT_SESSION_SECRET = "change-this-session-secret"
COMPOSE_PLACEHOLDER_SESSION_SECRET = "please-change-this-compose-secret-to-a-random-long-string"
RAW_SESSION_SECRET = (os.getenv("SESSION_SECRET") or "").strip()
SESSION_SECRET_IS_EPHEMERAL = RAW_SESSION_SECRET in ("", DEFAULT_SESSION_SECRET, COMPOSE_PLACEHOLDER_SESSION_SECRET)
SESSION_SECRET = RAW_SESSION_SECRET if not SESSION_SECRET_IS_EPHEMERAL else secrets.token_hex(32)

app = Flask(__name__, template_folder="templates", static_folder="static")
app.secret_key = SESSION_SECRET
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = os.getenv("SESSION_COOKIE_SAMESITE", "Lax")
app.config["SESSION_COOKIE_SECURE"] = os.getenv("SESSION_COOKIE_SECURE", "false").lower() == "true"
app.config["SESSION_COOKIE_NAME"] = os.getenv("SESSION_COOKIE_NAME", "tg_downloader_session")

init_db()

DEBUG_MOCK_MODE = os.getenv("DEBUG_MOCK_MODE", "false").lower() == "true"
TRUST_PROXY_HEADERS = os.getenv("TRUST_PROXY_HEADERS", "false").lower() == "true"
DOWNLOAD_DIR = os.getenv("DOWNLOAD_DIR", "downloads")
DOWNLOAD_ROOT = os.path.abspath(DOWNLOAD_DIR)
os.makedirs(DOWNLOAD_ROOT, exist_ok=True)

INVALID_FILENAME_CHARS = '<>:"/\\|?*'
download_name_lock = threading.Lock()
reserved_download_paths = set()

AUTH_PASSWORD_MIN_LENGTH = int(os.getenv("AUTH_PASSWORD_MIN_LENGTH", "8"))
AUTH_PASSWORD_ITERATIONS = int(os.getenv("AUTH_PASSWORD_ITERATIONS", "200000"))
AUTH_FAILURE_WINDOW_SECONDS = int(os.getenv("AUTH_FAILURE_WINDOW_SECONDS", "3600"))
AUTH_FAILURE_LIMIT = int(os.getenv("AUTH_FAILURE_LIMIT", "5"))

try:
    loop = asyncio.get_running_loop()
except RuntimeError:
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

def run_async_task(coro):
    from tg_client import run_async_in_thread
    def background_run():
        run_async_in_thread(coro)
    threading.Thread(target=background_run, daemon=True).start()

def login_user():
    session.clear()
    session.permanent = False
    session["authenticated"] = True
    session["auth_method"] = "password"
    session["_csrf_token"] = secrets.token_urlsafe(32)


def logout_user():
    session.clear()


def is_authenticated():
    return session.get("authenticated") is True


def request_wants_json():
    return request.path.startswith("/api/")


def unauthorized_response():
    if request_wants_json():
        return jsonify({
            "status": "error",
            "message": "登录状态已失效，请重新登录。",
            "error_type": "auth_required",
        }), 401
    return redirect(url_for("login_page"))


def get_client_ip():
    forwarded_for = request.headers.get("X-Forwarded-For", "")
    if TRUST_PROXY_HEADERS and forwarded_for:
        return forwarded_for.split(",")[0].strip()
    return request.remote_addr or "unknown"


def get_csrf_token():
    token = session.get("_csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["_csrf_token"] = token
    return token


def csrf_error_response():
    if request_wants_json():
        return jsonify({
            "status": "error",
            "message": "请求校验失败，请刷新页面后重试。",
            "error_type": "csrf_failed",
        }), 403
    return redirect(url_for("login_page"))


def get_password_settings():
    settings = get_auth_settings()
    if not settings:
        return None
    if not settings.get("password_salt") or not settings.get("password_verifier"):
        return None
    return settings


def is_password_configured():
    return get_password_settings() is not None


def get_auth_attempt_status(ip_address):
    now_ts = int(time.time())
    clear_expired_auth_attempts(now_ts)
    attempt = get_auth_attempt(ip_address)
    if not attempt:
        return {
            "fail_count": 0,
            "locked": False,
            "retry_after_seconds": 0,
            "remaining_attempts": AUTH_FAILURE_LIMIT,
        }

    first_fail_at = attempt.get("first_fail_at") or 0
    if first_fail_at and now_ts - first_fail_at >= AUTH_FAILURE_WINDOW_SECONDS:
        clear_auth_attempt(ip_address)
        return {
            "fail_count": 0,
            "locked": False,
            "retry_after_seconds": 0,
            "remaining_attempts": AUTH_FAILURE_LIMIT,
        }

    locked_until = attempt.get("locked_until") or 0
    if locked_until and locked_until <= now_ts:
        clear_auth_attempt(ip_address)
        return {
            "fail_count": 0,
            "locked": False,
            "retry_after_seconds": 0,
            "remaining_attempts": AUTH_FAILURE_LIMIT,
        }

    fail_count = int(attempt.get("fail_count") or 0)
    retry_after_seconds = max(0, locked_until - now_ts) if locked_until else 0
    return {
        "fail_count": fail_count,
        "locked": retry_after_seconds > 0,
        "retry_after_seconds": retry_after_seconds,
        "remaining_attempts": max(0, AUTH_FAILURE_LIMIT - fail_count),
    }


def register_failed_auth_attempt(ip_address):
    now_ts = int(time.time())
    status = get_auth_attempt_status(ip_address)
    fail_count = status["fail_count"] + 1

    attempt = get_auth_attempt(ip_address)
    first_fail_at = now_ts
    if attempt and attempt.get("first_fail_at") and now_ts - int(attempt["first_fail_at"]) < AUTH_FAILURE_WINDOW_SECONDS:
        first_fail_at = int(attempt["first_fail_at"])

    locked_until = None
    if fail_count >= AUTH_FAILURE_LIMIT:
        locked_until = first_fail_at + AUTH_FAILURE_WINDOW_SECONDS

    upsert_auth_attempt(ip_address, fail_count, first_fail_at, locked_until)
    return get_auth_attempt_status(ip_address)


def derive_password_verifier(password, salt_hex, iterations):
    return hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        bytes.fromhex(salt_hex),
        iterations,
        dklen=32,
    ).hex()


def build_auth_state():
    lock_status = get_auth_attempt_status(get_client_ip())
    settings = get_password_settings()
    return {
        "configured": settings is not None,
        "setup_required": settings is None,
        "failure_limit": AUTH_FAILURE_LIMIT,
        "min_password_length": AUTH_PASSWORD_MIN_LENGTH,
        "password_iterations": int(settings["password_iterations"]) if settings else AUTH_PASSWORD_ITERATIONS,
        "remaining_attempts": lock_status["remaining_attempts"],
        "locked": lock_status["locked"],
        "retry_after_seconds": lock_status["retry_after_seconds"],
        "csrf_token": get_csrf_token(),
        "session_secret_ephemeral": SESSION_SECRET_IS_EPHEMERAL,
    }

def requires_auth(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not is_authenticated():
            return unauthorized_response()
        return f(*args, **kwargs)
    return decorated


@app.before_request
def enforce_csrf_protection():
    if request.method in {"GET", "HEAD", "OPTIONS"}:
        return None
    if request.endpoint == "static":
        return None

    expected_token = session.get("_csrf_token")
    provided_token = request.headers.get("X-CSRF-Token") or request.form.get("_csrf_token")
    if not expected_token or not provided_token or not hmac.compare_digest(str(provided_token), str(expected_token)):
        return csrf_error_response()
    return None


@app.after_request
def apply_security_headers(response):
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
    if request.path in {"/", "/login"} or request.path.startswith("/api/auth/"):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.route("/login")
def login_page():
    if is_authenticated():
        return redirect(url_for("index"))
    return render_template(
        "login.html",
        auth_state=build_auth_state(),
    )


@app.route("/api/auth/setup", methods=["POST"])
def setup_password():
    if is_password_configured():
        return jsonify({"status": "error", "message": "管理员密码已经设置过了。"}), 400

    data = request.get_json(silent=True) or {}
    password = (data.get("password") or "").strip()

    if len(password) < AUTH_PASSWORD_MIN_LENGTH:
        return jsonify({"status": "error", "message": f"密码至少需要 {AUTH_PASSWORD_MIN_LENGTH} 位。"}), 400

    password_salt = os.urandom(16).hex()
    password_verifier = derive_password_verifier(password, password_salt, AUTH_PASSWORD_ITERATIONS)

    upsert_auth_settings(password_salt, password_verifier, AUTH_PASSWORD_ITERATIONS)
    clear_auth_attempt(get_client_ip())
    login_user()
    return jsonify({"status": "success", "message": "管理员密码设置成功。"})


@app.route("/api/auth/login", methods=["POST"])
def password_login():
    settings = get_password_settings()
    if not settings:
        return jsonify({
            "status": "error",
            "message": "请先设置管理员密码。",
            "error_type": "setup_required",
        }), 400

    ip_address = get_client_ip()
    lock_status = get_auth_attempt_status(ip_address)
    if lock_status["locked"]:
        return jsonify({
            "status": "error",
            "message": f"当前设备尝试次数过多，请在 {lock_status['retry_after_seconds']} 秒后再试。",
            "error_type": "too_many_attempts",
            "retry_after_seconds": lock_status["retry_after_seconds"],
            "remaining_attempts": 0,
        }), 429

    data = request.get_json(silent=True) or {}
    password = data.get("password") or ""
    if not password:
        return jsonify({
            "status": "error",
            "message": "请输入管理员密码。",
            "error_type": "missing_password",
        }), 400

    expected_proof = settings["password_verifier"]
    actual_proof = derive_password_verifier(
        password,
        settings["password_salt"],
        int(settings["password_iterations"]),
    )

    if not hmac.compare_digest(actual_proof, expected_proof):
        failed_status = register_failed_auth_attempt(ip_address)
        if failed_status["locked"]:
            return jsonify({
                "status": "error",
                "message": f"密码错误次数已达上限，请在 {failed_status['retry_after_seconds']} 秒后再试。",
                "error_type": "too_many_attempts",
                "retry_after_seconds": failed_status["retry_after_seconds"],
                "remaining_attempts": 0,
            }), 429

        return jsonify({
            "status": "error",
            "message": f"登录失败，当前设备在一小时内还剩 {failed_status['remaining_attempts']} 次机会。",
            "error_type": "invalid_password",
            "remaining_attempts": failed_status["remaining_attempts"],
        }), 401

    clear_auth_attempt(ip_address)
    login_user()
    return jsonify({"status": "success"})


@app.route("/api/auth/logout", methods=["POST"])
def logout():
    logout_user()
    return jsonify({"status": "success"})


@app.route("/api/auth/state", methods=["GET"])
def auth_state():
    return jsonify({"status": "success", **build_auth_state()})

@app.route("/")
@requires_auth
def index():
    return render_template("index.html", csrf_token=get_csrf_token())


def sanitize_save_name(save_name):
    candidate = (save_name or "").replace("\x00", "").strip()
    candidate = os.path.basename(candidate)
    candidate = "".join("_" if ch in INVALID_FILENAME_CHARS or ord(ch) < 32 else ch for ch in candidate)
    candidate = candidate.strip().strip(".")
    return candidate or "unnamed"


def ensure_download_path(candidate_name):
    normalized_name = sanitize_save_name(candidate_name)
    final_path = os.path.abspath(os.path.join(DOWNLOAD_ROOT, normalized_name))
    if os.path.commonpath([DOWNLOAD_ROOT, final_path]) != DOWNLOAD_ROOT:
        raise ValueError("文件名非法，请重新命名后再试。")
    return final_path, normalized_name


def reserve_download_target(save_name):
    with download_name_lock:
        base_path, normalized_name = ensure_download_path(save_name)
        base_name, file_ext = os.path.splitext(normalized_name)
        final_path = base_path
        final_name = normalized_name
        suffix = 1

        while final_path in reserved_download_paths or os.path.exists(final_path):
            final_name = f"{base_name}_{suffix}{file_ext}"
            final_path = os.path.join(DOWNLOAD_ROOT, final_name)
            suffix += 1

        reserved_download_paths.add(final_path)
        return final_path, final_name


def release_download_target(save_path):
    with download_name_lock:
        reserved_download_paths.discard(os.path.abspath(save_path))

@app.route("/api/parse", methods=["POST"])
@requires_auth
def parse_link():
    data = request.get_json()
    link = data.get("link", "")
    include_comments = bool(data.get("include_comments"))

    if not link:
        return jsonify({"status": "error", "message": "链接不能为空"})
    
    if DEBUG_MOCK_MODE:
        time.sleep(1.5)
        if "error" in link:
            return jsonify({"status": "error", "message": "该消息无媒体或无权访问"})
            
        return jsonify({
            "status": "success",
            "media": [
                {
                    "id": "mock_01",
                    "original_name": "cat_video_hd.mp4",
                    "message_name": "cute_cat.mp4",
                    "type": "mp4",
                    "size": "15.4 MB",
                    "duration": "01:26"
                },
                {
                    "id": "mock_02",
                    "original_name": "photo_2023_10_01.jpg",
                    "message_name": "dog_photo.jpg",
                    "type": "jpg",
                    "size": "2.1 MB"
                }
            ]
        })
    else:
        try:
            from tg_client import run_async_in_thread
            result = run_async_in_thread(parse_message(link, include_comments=include_comments))
            return jsonify(result)
        except Exception as e:
            return jsonify({"status": "error", "message": f"解析服务内部错误: {e}", "error_type": "server_error"})

@app.route("/api/tasks", methods=["GET"])
@requires_auth
def get_tasks():
    tasks = get_all_tasks()
    return jsonify({"status": "success", "tasks": tasks})

@app.route("/api/tasks/clear", methods=["POST"])
@requires_auth
def clear_tasks():
    try:
        clear_all_tasks()
        return jsonify({"status": "success", "message": "记录已清理"})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)})

@app.route("/api/download", methods=["POST"])
@requires_auth
def start_download():
    data = request.get_json()
    items = data.get("items", [])
    
    if not items:
        return jsonify({"status": "error", "message": "未选择任何媒体"})
        
    created_tasks = []
    for item in items:
        task_id = str(uuid.uuid4())
        media_info = item.get("media_info")
        save_name = item.get("save_name")
        original_link = item.get("link", "")

        if not media_info:
            return jsonify({"status": "error", "message": "媒体信息缺失，请重新解析后再试"})

        try:
            save_path, final_save_name = reserve_download_target(save_name)
        except ValueError as exc:
            return jsonify({"status": "error", "message": str(exc)})

        try:
            add_task(task_id, original_link, media_info, final_save_name)
        except Exception:
            release_download_target(save_path)
            raise
        created_tasks.append(task_id)
        
        if DEBUG_MOCK_MODE:
            run_async_task(mock_download_task(task_id, save_path))
        else:
            chat_id = media_info.get("raw_chat_id")
            msg_id = media_info.get("raw_msg_id")
            if chat_id is None or msg_id is None:
                release_download_target(save_path)
                update_task_status(task_id, "failed", "媒体标识缺失，请重新解析后再试。")
                continue
            run_async_task(real_download_task(task_id, chat_id, msg_id, final_save_name, save_path))
            
    return jsonify({"status": "success", "message": "下载任务已添加", "task_ids": created_tasks})

async def mock_download_task(task_id, save_path=None):
    try:
        total_size = 100 * 1024 * 1024
        for i in range(1, 101):
            await asyncio.sleep(0.1)
            progress = i
            speed = f"{i * 1.5:.1f} MB/s"
            update_task_progress(task_id, progress, speed)
        update_task_status(task_id, "completed")
    except Exception as e:
        update_task_status(task_id, "failed", str(e))
    finally:
        if save_path:
            release_download_target(save_path)

async def real_download_task(task_id, chat_id, msg_id, save_name, save_path):
    try:
        last_time = time.time()
        last_bytes = 0
        
        async def progress_cb(current, total):
            nonlocal last_time, last_bytes
            now = time.time()
            if now - last_time > 1.0 or current == total:
                percent = int(current * 100 / total) if total else 0
                speed_bytes = current - last_bytes
                speed_mb = speed_bytes / (1024 * 1024) / (now - last_time) if now > last_time else 0
                speed_str = f"{speed_mb:.1f} MB/s"
                
                update_task_progress(task_id, percent, speed_str)
                last_time = now
                last_bytes = current

        success, error_message = await download_media(chat_id, msg_id, save_path, progress_cb)
        if success:
            update_task_status(task_id, "completed")
        else:
            update_task_status(task_id, "failed", error_message or "下载失败")
    except Exception as e:
        update_task_status(task_id, "failed", str(e))
    finally:
        release_download_target(save_path)

def _install_signal_handlers():
    """收到 SIGTERM/SIGINT 时先断开 Telegram 客户端再退出。

    直接退出会让 Telegram 服务器端残留"该 auth key 绑定在旧 IP"的记录；
    下次启动若出口 IP 已变（代理切换节点），新连接就会触发 auth_key_duplicated。
    """
    def _handle(signum, _frame):
        name = getattr(signal, "strsignal", lambda s: str(s))(signum)
        print(f"收到 {name}，正在断开 Telegram 客户端后退出...", flush=True)
        try:
            from tg_client import close_client, run_async_in_thread
            run_async_in_thread(close_client())
        except Exception as exc:
            print(f"断开 Telegram 客户端时出错: {exc}", flush=True)
        os._exit(0)

    signal.signal(signal.SIGTERM, _handle)
    signal.signal(signal.SIGINT, _handle)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 7979))
    _install_signal_handlers()

    if not DEBUG_MOCK_MODE:
        print("正在初始化 Telegram 客户端...")
        from tg_client import ensure_client_ready_smart, run_async_in_thread
        initialized, init_error = run_async_in_thread(ensure_client_ready_smart(interactive=False))
        if not initialized:
            message = getattr(init_error, "message", None) or init_error
            raise SystemExit(message or "Telegram 客户端初始化失败，请先运行 generate_session.py 生成并挂载 session 文件。")

    app.run(host="0.0.0.0", port=port, debug=False)
