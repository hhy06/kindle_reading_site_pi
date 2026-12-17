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
        # 以下字号/行距/每行字数是 758px 宽屏幕（Kindle Paperwhite）下的基准值，
        # 其他屏幕会按宽度等比缩放，再按高度计算一页能放多少行。
        "reference_width": 758,
        "font_size": 20,
        "line_height": 1.45,
        # 分页估算：一行大约能放几个汉字（英文按半个字宽计算）
        # 页面列宽会按 chars_per_line * font_size 固定，保证服务端分页与浏览器换行一致
        "chars_per_line": 26,
        # 0 表示按屏幕高度自动计算；大于 0 时作为上限
        "lines_per_page": 0,
        # 留一点余量，防止 Kindle 上最后一行被截掉
        "page_slack": 0.94,
        # 段首缩进（汉字宽度）
        "paragraph_indent": 2,
        "text_align": "justify",
        "background": "#ffffff",
        "foreground": "#111111",
    },
    # 屏幕尺寸（浏览器视口 CSS 像素）。首次访问时页面里的内联脚本会自动检测并写入
    # cookie；也可以在 /screen 页面选择预设或手动输入。
    "screen": {
        "cookie": "ks_screen",
        "default_width": 758,
        "default_height": 1024,
        "min_width": 240,
        "max_width": 4096,
        "min_height": 320,
        "max_height": 4096,
        "presets": [
            {
                "id": "kpw",
                "name": "Kindle Paperwhite（6 寸）",
                "width": 758,
                "height": 1024,
            },
            {
                "id": "kpw4",
                "name": "Kindle Paperwhite 4/5（300ppi）",
                "width": 1072,
                "height": 1448,
            },
            {
                "id": "oasis",
                "name": "Kindle Oasis（7 寸）",
                "width": 1264,
                "height": 1680,
            },
            {
                "id": "basic",
                "name": "Kindle 入门版",
                "width": 600,
                "height": 800,
            },
        ],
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
    def screen(self):
        return self.data.get("screen", {})

    def layout_for(self, width, height):
        """按浏览器视口尺寸计算这一屏使用的排版参数。"""
        return compute_layout(self.reading, width, height)


def compute_layout(reading, width, height):
    """把基准排版缩放到当前屏幕，并按可用高度计算每页行数。

    宽度决定字号和列宽（保持与 Paperwhite 相同的阅读比例），高度决定一页
    能放多少行。返回的 key 同时用于分页缓存文件名。
    """
    width = max(1, int(width))
    height = max(1, int(height))

    reference = float(reading.get("reference_width") or 758)
    if reference <= 0:
        reference = 758.0
    scale = width / reference
    scale = min(2.5, max(0.6, scale))

    base_font = int(reading.get("font_size") or 20)
    font_size = max(12, int(round(base_font * scale)))
    line_height = float(reading.get("line_height") or 1.45)
    if line_height < 1.0:
        line_height = 1.0

    pad_x = max(6, int(round(12 * scale)))
    pad_top = max(4, int(round(8 * scale)))
    pad_bottom = max(6, int(round(12 * scale)))

    chars_per_line = int(reading.get("chars_per_line") or 26)
    max_chars = int((width - 2 * pad_x) // font_size)
    chars_per_line = max(8, min(chars_per_line, max_chars))

    # 底部导航：左右按钮各 1em 字号、0.75em 上下内边距，行高约 1.45em
    nav_margin = max(6, int(round(10 * scale)))
    nav_height = int(round(font_size * (line_height + 1.5))) + nav_margin
    available_height = height - pad_top - pad_bottom - nav_height - 2
    line_px = font_size * line_height
    lines_per_page = int(available_height // line_px) if available_height > 0 else 0
    lines_per_page = max(6, lines_per_page)

    configured_lines = int(reading.get("lines_per_page") or 0)
    if configured_lines > 0:
        lines_per_page = min(lines_per_page, max(6, configured_lines))

    page_slack = float(reading.get("page_slack") or 0.94)
    page_slack = min(0.98, max(0.5, page_slack))
    paragraph_indent = max(0, int(reading.get("paragraph_indent") or 0))
    column_width = chars_per_line * font_size + 2 * pad_x

    layout = {
        "width": width,
        "height": height,
        "scale": scale,
        "font_size": font_size,
        "line_height": line_height,
        "chars_per_line": chars_per_line,
        "lines_per_page": lines_per_page,
        "page_slack": page_slack,
        "paragraph_indent": paragraph_indent,
        "column_width": column_width,
        "pad_x": pad_x,
        "pad_top": pad_top,
        "pad_bottom": pad_bottom,
        "nav_margin": nav_margin,
    }
    layout["key"] = _layout_key(layout)
    return layout


def _layout_key(layout):
    """影响服务端分页的参数变化时，让旧分页缓存自动失效。"""
    fields = (
        "font_size", "line_height", "chars_per_line", "lines_per_page",
        "page_slack", "paragraph_indent", "column_width", "pad_x",
        "pad_top", "pad_bottom", "width", "height",
    )
    payload = {
        "version": 4,  # 分页算法/列宽计算升级时递增
        "fields": [layout.get(field) for field in fields],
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


def _normalize_presets(raw, fallback):
    presets = []
    items = raw if isinstance(raw, list) else []
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        try:
            width = int(item.get("width"))
            height = int(item.get("height"))
        except (TypeError, ValueError):
            continue
        if width <= 0 or height <= 0:
            continue
        presets.append({
            "id": str(item.get("id") or ("preset-%d" % index)),
            "name": str(item.get("name") or ("%d × %d" % (width, height))),
            "width": width,
            "height": height,
        })
    if presets:
        return presets
    return copy.deepcopy(fallback)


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

    for field in ("reference_width", "font_size", "chars_per_line",
                  "lines_per_page", "paragraph_indent"):
        try:
            data["reading"][field] = int(data["reading"][field])
        except (KeyError, TypeError, ValueError):
            raise ValueError("reading.%s 必须是整数" % field)
    for field in ("line_height", "page_slack"):
        try:
            data["reading"][field] = float(data["reading"][field])
        except (KeyError, TypeError, ValueError):
            raise ValueError("reading.%s 必须是数字" % field)

    screen = data.setdefault("screen", {})
    for field in ("default_width", "default_height", "min_width",
                  "max_width", "min_height", "max_height"):
        try:
            screen[field] = int(screen[field])
        except (KeyError, TypeError, ValueError):
            raise ValueError("screen.%s 必须是整数" % field)
    if screen["min_width"] > screen["max_width"]:
        raise ValueError("screen.min_width 不能大于 screen.max_width")
    if screen["min_height"] > screen["max_height"]:
        raise ValueError("screen.min_height 不能大于 screen.max_height")
    if not (screen["min_width"] <= screen["default_width"] <= screen["max_width"]):
        raise ValueError("screen.default_width 超出 min/max 范围")
    if not (screen["min_height"] <= screen["default_height"] <= screen["max_height"]):
        raise ValueError("screen.default_height 超出 min/max 范围")
    screen["presets"] = _normalize_presets(
        screen.get("presets"), DEFAULTS["screen"]["presets"],
    )

    data["cache"]["convert_timeout"] = int(data["cache"]["convert_timeout"])
    data["progress"]["recent_limit"] = int(data["progress"]["recent_limit"])

    return Config(data, base_dir, config_path)
