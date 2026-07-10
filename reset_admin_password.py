#!/usr/bin/env python3
import argparse
import getpass
import hashlib
import os

from database import clear_all_auth_attempts, clear_auth_settings, init_db, upsert_auth_settings


DEFAULT_ITERATIONS = int(os.getenv("AUTH_PASSWORD_ITERATIONS", "200000"))
MIN_PASSWORD_LENGTH = int(os.getenv("AUTH_PASSWORD_MIN_LENGTH", "8"))


def derive_password_verifier(password, salt_hex, iterations):
    return hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        bytes.fromhex(salt_hex),
        iterations,
        dklen=32,
    ).hex()


def prompt_password():
    while True:
        password = getpass.getpass("请输入新的管理员密码: ").strip()
        if len(password) < MIN_PASSWORD_LENGTH:
            print(f"密码至少需要 {MIN_PASSWORD_LENGTH} 位，请重试。")
            continue

        confirm_password = getpass.getpass("请再次输入确认: ").strip()
        if password != confirm_password:
            print("两次输入的密码不一致，请重试。")
            continue
        return password


def main():
    parser = argparse.ArgumentParser(description="重置 TG Auto Download 的管理员密码")
    parser.add_argument("--password", help="直接指定新密码（不建议在共享 shell 历史中使用）")
    parser.add_argument("--clear-only", action="store_true", help="仅清空现有密码，下次访问网页时重新设置")
    parser.add_argument("--iterations", type=int, default=DEFAULT_ITERATIONS, help="PBKDF2 迭代次数")
    args = parser.parse_args()

    init_db()

    if args.clear_only:
        clear_auth_settings()
        clear_all_auth_attempts()
        print("管理员密码已清空。下次访问网页时会重新进入首次设置流程。")
        return

    password = (args.password or "").strip()
    if not password:
        password = prompt_password()

    if len(password) < MIN_PASSWORD_LENGTH:
        raise SystemExit(f"密码至少需要 {MIN_PASSWORD_LENGTH} 位。")

    password_salt = os.urandom(16).hex()
    password_verifier = derive_password_verifier(password, password_salt, args.iterations)

    upsert_auth_settings(password_salt, password_verifier, args.iterations)
    clear_all_auth_attempts()
    print("管理员密码已重置成功，登录失败计数也已清空。")


if __name__ == "__main__":
    main()
