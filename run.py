#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Kindle 在线阅读站入口。

用法：
    python run.py
    python run.py --config config.dev.json
    python run.py --host 0.0.0.0 --port 8473
"""

import argparse
import os
import sys


BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from app.config import load_config  # noqa: E402
from app.web import make_server  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description="Kindle 在线阅读站")
    parser.add_argument(
        "--config",
        default=os.path.join(BASE_DIR, "config.json"),
        help="配置文件路径（默认 config.json）",
    )
    parser.add_argument("--host", default=None, help="覆盖监听地址")
    parser.add_argument("--port", type=int, default=None, help="覆盖监听端口")
    args = parser.parse_args()

    try:
        config = load_config(args.config)
    except (OSError, ValueError) as exc:
        sys.stderr.write("配置读取失败：%s\n" % exc)
        return 2

    if args.host:
        config.data["server"]["host"] = args.host
    if args.port:
        config.data["server"]["port"] = args.port

    try:
        server, app = make_server(config)
    except OSError as exc:
        sys.stderr.write(
            "无法监听 %s:%s：%s\n"
            % (config.get("server.host"), config.get("server.port"), exc)
        )
        return 1

    host = config.get("server.host")
    port = config.get("server.port")
    sys.stdout.write("Kindle 阅读站已启动：http://%s:%s/\n" % (host, port))
    sys.stdout.write("配置文件：%s\n" % config.config_path)
    roots = app.library.available_roots
    if roots:
        for root in roots:
            sys.stdout.write("  书库：%s -> %s\n" % (root["name"], root["path"]))
    else:
        sys.stdout.write("  警告：没有可用的书库根目录，请检查 config.json\n")
    sys.stdout.write("按 Ctrl+C 停止。\n")
    sys.stdout.flush()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        sys.stdout.write("\n正在停止…\n")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
