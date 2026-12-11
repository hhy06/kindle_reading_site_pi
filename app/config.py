# -*- coding: utf-8 -*-
"""配置加载：config.json 覆盖内置默认值。

脚本需要兼容树莓派上的 Python 3.7，所以这里只使用标准库和 3.7 语法。
"""

import copy
import hashlib
import json
import os


DEFAULTS = {
    "server": {
        "host": "0.0.0.0",
        "port": 8473,
    },
    # 书库根目录。path 可以是绝对路径，也可以是相对 config.json 的路径。
    # 不存在的根目录会自动忽略。
    "roots": [],
    "library": {
        # 会出现在列表里的电子书后缀（不区分大小写）
        "extensions": [
            ".txt", ".epub", ".mobi", ".azw3", ".azw", ".prc",
            ".pdf", ".html", ".htm",
        ],
        "skip_hidden": True,
        "skip_names": [
            "@eaDir", "__MACOSX", "System Volume Information", "$RECYCLE.BIN",
        ],
    },
    "reading": {
        # Kindle 端适合用通用字体：serif / sans-serif
        "font_family": "serif",
        "font_size": 20,
        "line_height": 1.45,
        # 分页估算：一行大约能放几个汉字（英文按半个字宽计算）
        # 页面列宽会按 chars_per_line * font_size 固定，保证服务端分页与浏览器换行一致
        "chars_per_line": 26,
        "lines_per_page": 20,
        # 留一点余量，防止 Kindle 上最后一行被截掉
        "page_slack": 0.86,
        # 段首缩进（汉字宽度）
        "paragraph_indent": 2,
        "text_align": "justify",
        "background": "#ffffff",
        "foreground": "#111111",
    },
    "cache": {
        # 转换后的文本和分页结果缓存目录
        "dir": "data/cache",
        # epub/mobi/azw3/pdf 等格式用 calibre 的 ebook-convert 转文本
        "ebook_convert": "ebook-convert",
        # 单本书转换超时（秒）
        "convert_timeout": 300,
    },
    "progress": {
        "db": "data/progress.db",
        "recent_limit": 8,
    },
}


def _merge(base, override):
    """递归合并配置，override 优先。"""
    result = copy.deepcopy(base)
    if not isinstance(override, dict):
        return result
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


class Config(object):
    def __init__(self, data, base_dir, config_path):
        self.data = data
        self.base_dir = base_dir
        self.config_path = config_path

    def get(self, dotted, default=None):
        node = self.data
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    def path(self, value):
        value = os.path.expanduser(str(value))
        if os.path.isabs(value):
            return os.path.normpath(value)
        return os.path.normpath(os.path.join(self.base_dir, value))

    @property
    def reading(self):
        return self.data.get("reading", {})

    @property
    def layout_key(self):
        return _layout_key(self.reading)


def _layout_key(reading):
    """影响服务端分页的参数变化时，让旧分页缓存自动失效。"""
    fields = (
        "font_size", "line_height", "chars_per_line", "lines_per_page",
        "page_slack", "paragraph_indent",
    )
    payload = {
        "version": 3,  # 分页算法/列宽计算升级时递增
        "fields": [reading.get(field) for field in fields],
    }
    return hashlib.sha1(
        json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()[:12]


def _normalize_roots(raw_roots, base_dir):
    roots = []
    for index, item in enumerate(raw_roots or []):
        if isinstance(item, str):
            name = os.path.basename(item.rstrip("/\\")) or item
            path = item
        elif isinstance(item, dict):
            path = item.get("path") or item.get("dir")
            name = item.get("name") or (
                os.path.basename(str(path).rstrip("/\\")) if path else ""
            )
        else:
            continue
        if not path:
            continue
        path = os.path.expanduser(str(path))
        if not os.path.isabs(path):
            path = os.path.join(base_dir, path)
        path = os.path.normpath(path)
        roots.append({
            "index": index,
            "name": name or path,
            "path": path,
        })
    return roots


def load_config(config_path):
    config_path = os.path.abspath(config_path)
    base_dir = os.path.dirname(config_path)
    with open(config_path, "r", encoding="utf-8") as handle:
        raw = json.load(handle)

    data = _merge(DEFAULTS, raw)
    data["roots"] = _normalize_roots(data.get("roots"), base_dir)

    # 简单的数值/端口校验，避免配置写错导致服务起不来时一头雾水
    try:
        port = int(data["server"]["port"])
    except (KeyError, TypeError, ValueError):
        raise ValueError("server.port 必须是整数")
    if not (1 <= port <= 65535):
        raise ValueError("server.port 必须在 1-65535 之间")
    data["server"]["port"] = port

    for field in ("font_size", "chars_per_line", "lines_per_page",
                  "paragraph_indent"):
        try:
            data["reading"][field] = int(data["reading"][field])
        except (KeyError, TypeError, ValueError):
            raise ValueError("reading.%s 必须是整数" % field)
    for field in ("line_height", "page_slack"):
        try:
            data["reading"][field] = float(data["reading"][field])
        except (KeyError, TypeError, ValueError):
            raise ValueError("reading.%s 必须是数字" % field)

    data["cache"]["convert_timeout"] = int(data["cache"]["convert_timeout"])
    data["progress"]["recent_limit"] = int(data["progress"]["recent_limit"])

    return Config(data, base_dir, config_path)
