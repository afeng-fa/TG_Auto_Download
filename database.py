import os
import sqlite3
import json

DB_PATH = os.getenv("DB_PATH", "tasks.db")
DB_TIMEOUT_SECONDS = float(os.getenv("DB_TIMEOUT_SECONDS", "10"))


def get_connection(with_row_factory=False):
    db_dir = os.path.dirname(DB_PATH)
    if db_dir:
        os.makedirs(db_dir, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=DB_TIMEOUT_SECONDS)
    conn.execute(f"PRAGMA busy_timeout = {int(DB_TIMEOUT_SECONDS * 1000)}")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    if with_row_factory:
        conn.row_factory = sqlite3.Row
    return conn

def init_db():
    conn = get_connection()
    cursor = conn.cursor()
    # 任务表
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS download_tasks (
            id TEXT PRIMARY KEY,
            original_link TEXT,
            media_info TEXT,  -- JSON string
            save_name TEXT,
            status TEXT,      -- pending, downloading, completed, failed
            progress INTEGER DEFAULT 0,
            speed TEXT DEFAULT '',
            error_msg TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    # 解析历史表 (可选)
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS parse_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            link TEXT,
            media_count INTEGER,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS auth_settings (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            password_salt TEXT,
            password_verifier TEXT,
            password_iterations INTEGER NOT NULL DEFAULT 200000,
            password_updated_at TIMESTAMP,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS auth_attempts (
            ip_address TEXT PRIMARY KEY,
            fail_count INTEGER NOT NULL DEFAULT 0,
            first_fail_at INTEGER,
            locked_until INTEGER,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    conn.commit()
    conn.close()

def add_task(task_id, link, media_info, save_name):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute('''
        INSERT INTO download_tasks (id, original_link, media_info, save_name, status)
        VALUES (?, ?, ?, ?, 'pending')
    ''', (task_id, link, json.dumps(media_info), save_name))
    conn.commit()
    conn.close()

def update_task_progress(task_id, progress, speed, status='downloading'):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute('''
        UPDATE download_tasks
        SET progress = ?, speed = ?, status = ?
        WHERE id = ?
    ''', (progress, speed, status, task_id))
    conn.commit()
    conn.close()

def update_task_status(task_id, status, error_msg=''):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute('''
        UPDATE download_tasks
        SET status = ?, error_msg = ?
        WHERE id = ?
    ''', (status, error_msg, task_id))
    conn.commit()
    conn.close()

def clear_all_tasks():
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute('DELETE FROM download_tasks')
    conn.commit()
    conn.close()

def get_all_tasks():
    conn = get_connection(with_row_factory=True)
    cursor = conn.cursor()
    cursor.execute('SELECT * FROM download_tasks ORDER BY created_at DESC')
    rows = cursor.fetchall()
    conn.close()
    
    tasks = []
    for row in rows:
        task = dict(row)
        task['media_info'] = json.loads(task['media_info'])
        tasks.append(task)
    return tasks


def get_auth_settings():
    conn = get_connection(with_row_factory=True)
    cursor = conn.cursor()
    cursor.execute('SELECT * FROM auth_settings WHERE id = 1')
    row = cursor.fetchone()
    conn.close()
    return dict(row) if row else None


def upsert_auth_settings(password_salt, password_verifier, password_iterations):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute('''
        INSERT INTO auth_settings (
            id, password_salt, password_verifier, password_iterations, password_updated_at
        ) VALUES (1, ?, ?, ?, CURRENT_TIMESTAMP)
        ON CONFLICT(id) DO UPDATE SET
            password_salt = excluded.password_salt,
            password_verifier = excluded.password_verifier,
            password_iterations = excluded.password_iterations,
            password_updated_at = CURRENT_TIMESTAMP
    ''', (password_salt, password_verifier, password_iterations))
    conn.commit()
    conn.close()


def clear_auth_settings():
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute('DELETE FROM auth_settings WHERE id = 1')
    conn.commit()
    conn.close()


def get_auth_attempt(ip_address):
    conn = get_connection(with_row_factory=True)
    cursor = conn.cursor()
    cursor.execute('''
        SELECT * FROM auth_attempts
        WHERE ip_address = ?
    ''', (ip_address,))
    row = cursor.fetchone()
    conn.close()
    return dict(row) if row else None


def upsert_auth_attempt(ip_address, fail_count, first_fail_at, locked_until):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute('''
        INSERT INTO auth_attempts (
            ip_address, fail_count, first_fail_at, locked_until, updated_at
        ) VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
        ON CONFLICT(ip_address) DO UPDATE SET
            fail_count = excluded.fail_count,
            first_fail_at = excluded.first_fail_at,
            locked_until = excluded.locked_until,
            updated_at = CURRENT_TIMESTAMP
    ''', (ip_address, fail_count, first_fail_at, locked_until))
    conn.commit()
    conn.close()


def clear_auth_attempt(ip_address):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute('''
        DELETE FROM auth_attempts
        WHERE ip_address = ?
    ''', (ip_address,))
    conn.commit()
    conn.close()


def clear_all_auth_attempts():
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute('DELETE FROM auth_attempts')
    conn.commit()
    conn.close()


def clear_expired_auth_attempts(now_ts):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute('''
        DELETE FROM auth_attempts
        WHERE locked_until IS NOT NULL
          AND locked_until < ?
    ''', (now_ts,))
    conn.commit()
    conn.close()

if __name__ == "__main__":
    init_db()
    print("Database initialized.")
