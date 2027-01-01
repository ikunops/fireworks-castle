#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""焰火幻城管理台 · 首次部署密钥生成器

生成 server.py 启动时需要的两个本地文件（均已被 .gitignore 排除，绝不入库）：
  - auth.json    管理员密码（PBKDF2-HMAC-SHA256，盐 16 字节，120000 轮）
  - secret.key   登录会话 HMAC 签名密钥（64 字节）

用法：
  python3 bootstrap.py --password '你的强密码'
  python3 bootstrap.py                      # 交互输入密码
  python3 bootstrap.py --password '...' --force   # 覆盖已有文件
"""
import argparse
import base64
import getpass
import hashlib
import json
import os
import secrets
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ITERS = 120000


def main():
    ap = argparse.ArgumentParser(description="Generate auth.json + secret.key for fireworks admin console")
    ap.add_argument("--password", help="admin password (omit to be prompted)")
    ap.add_argument("--out-dir", default=HERE, help="directory for auth.json / secret.key")
    ap.add_argument("--force", action="store_true", help="overwrite existing secrets")
    args = ap.parse_args()

    pwd = args.password
    if not pwd:
        pwd = getpass.getpass("New admin password: ")
        again = getpass.getpass("Repeat password: ")
        if pwd != again:
            sys.exit("passwords do not match")
    if len(pwd) < 8:
        sys.exit("password must be at least 8 characters")

    auth_path = os.path.join(args.out_dir, "auth.json")
    secret_path = os.path.join(args.out_dir, "secret.key")
    if not args.force and (os.path.exists(auth_path) or os.path.exists(secret_path)):
        sys.exit("auth.json or secret.key already exists; use --force to overwrite")

    salt = os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", pwd.encode("utf-8"), salt, ITERS).hex()
    auth = {
        "salt": base64.b64encode(salt).decode("ascii"),
        "iters": ITERS,
        "hash": digest,
    }
    os.makedirs(args.out_dir, exist_ok=True)
    with open(auth_path, "w", encoding="utf-8") as f:
        json.dump(auth, f)
    with open(secret_path, "wb") as f:
        f.write(secrets.token_hex(32).encode("ascii"))
    for p in (auth_path, secret_path):
        try:
            os.chmod(p, 0o600)
        except Exception:
            pass
    print("wrote", auth_path)
    print("wrote", secret_path)


if __name__ == "__main__":
    main()
