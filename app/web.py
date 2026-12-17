# -*- coding: utf-8 -*-
"""HTTP 服务与页面渲染（标准库，无第三方依赖）。

Kindle 端只收到朴素 HTML + 内联 CSS：
* 不加载 JavaScript
* 翻页是普通链接，阅读进度由服务器在每次请求时记录
* 所有排版参数来自 config.json
"""

import bisect
import html
import json
import os
import re
import string
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlparse

from . import extract
from .config import Config  # noqa: F401  (类型提示用途)
from .library import (
    Library, LibraryError, book_id, display_rel, title_from_path,
)
from .pages import paginate
from .store import Store


READER_SCRIPT = string.Template(u"""
<script>
(function () {
  var COOKIE = "$cookie_name";
  var BASE_FONT = $font_size;
  var BASE_LINE = $line_height;
  var FIT_PAGE = $fit;

  function hasCookie() {
    return ("; " + document.cookie + ";").indexOf("; " + COOKIE + "=") >= 0;
  }

  try {
    if (!hasCookie()) {
      var vw = window.innerWidth || document.documentElement.clientWidth || 0;
      var vh = window.innerHeight || document.documentElement.clientHeight || 0;
      if (vw >= 240 && vh >= 320) {
        document.cookie = COOKIE + "=" + vw + "x" + vh +
          "; path=/; max-age=31536000";
        if (hasCookie()) {
          window.location.reload();
          return;
        }
      }
    }
  } catch (e) {}

  function fit() {
    if (!FIT_PAGE) { return; }
    try {
      var body = document.body;
      if (!body) { return; }
      var size = BASE_FONT;
      var line = BASE_LINE;
      var minSize = Math.max(10, BASE_FONT * 0.65);
      var guard = 0;
      var doc = document.documentElement;
      while (doc.scrollHeight > window.innerHeight + 2 &&
             guard < 80 && (size > minSize || line > 1.18)) {
        if (size > minSize) {
          size = Math.max(minSize, size - 0.5);
        } else {
          line = Math.max(1.16, line - 0.02);
          body.style.lineHeight = line;
        }
        body.style.fontSize = size + "px";
        guard += 1;
      }
    } catch (e) {}
  }

  if (document.readyState === "complete") {
    fit();
  } else if (window.addEventListener) {
    window.addEventListener("load", fit, false);
  } else {
    window.onload = fit;
  }
})();
</script>
""")


class HttpError(Exception):
    def __init__(self, status, message):
        Exception.__init__(self, message)
        self.status = status
        self.message = message


BASE_CSS = string.Template(u"""
* { box-sizing: border-box; }
html { -webkit-text-size-adjust: 100%; }
body {
  margin: 0 auto; max-width: ${column_width}px;
  padding: ${pad_top}px ${pad_x}px ${pad_bottom}px;
  background: $background; color: $foreground;
  font-family: $font_family; font-size: ${font_size}px;
  line-height: $line_height;
}
a { color: #0645ad; text-decoration: none; }
h1 { font-size: 1.12em; margin: 0 0 12px; }
.top {
  font-size: 0.62em; color: #555; border-bottom: 1px solid #ccc;
  padding-bottom: 4px; margin-bottom: 6px; line-height: 1.5;
}
.top a { color: #333; text-decoration: underline; }
.top .pg { float: right; color: #777; }
.book-title {
  font-weight: bold; font-size: 0.9em; line-height: 1.35;
  margin: 0 0 8px; word-wrap: break-word;
}
.page p {
  margin: 0 0 0.5em; text-indent: ${indent}em; text-align: $align;
  word-wrap: break-word;
}
.page p.cont { text-indent: 0; }
.page h2 {
  font-size: 1.02em; text-align: center;
  margin: 0.8em 0 0.6em; line-height: 1.35;
}
.page h3 { font-size: 1em; margin: 0.7em 0 0.5em; }
.tap {
  position: fixed; top: 0; bottom: 0; width: 50%;
  z-index: 1; background: transparent; cursor: pointer;
}
.tap.prev { left: 0; }
.tap.next { right: 0; }
.nav { margin-top: ${nav_margin}px; position: relative; z-index: 2; }
.nav table { width: 100%; border-collapse: collapse; }
.nav td { padding: 0; vertical-align: middle; }
.nav td.side { width: 25%; }
.nav td.mid {
  width: 50%; text-align: center; color: #666666;
  font-size: 0.55em; line-height: 1.6; padding: 0 3px;
}
.nav td.mid a { color: #444444; text-decoration: underline; }
.nav a.prev, .nav span.prev, .nav a.next, .nav span.next {
  display: block; padding: 0.75em 0;
  text-align: center; font-size: 1em; border-radius: 4px;
}
.nav a.prev, .nav a.next {
  background: #333333; color: #ffffff; text-decoration: none;
}
.nav .off { background: #d8d4ca; color: #777777; }
.list { list-style: none; margin: 0; padding: 0; font-size: 0.82em; }
.list li { border-bottom: 1px solid #dddddd; }
.list a { display: block; padding: 0.7em 0.1em; line-height: 1.4; word-wrap: break-word; }
.list .meta {
  float: right; color: #777777; font-size: 0.8em;
  margin-left: 0.6em; white-space: nowrap;
}
.list .dir { font-weight: bold; }
.path {
  font-size: 0.65em; color: #777777; margin: 0 0 8px;
  word-wrap: break-word;
}
.section {
  font-size: 0.72em; color: #777777; margin: 20px 0 4px;
  border-bottom: 1px solid #dddddd; padding-bottom: 3px;
}
.note {
  font-size: 0.65em; color: #666666; line-height: 1.55;
  margin-top: 20px; word-wrap: break-word;
}
.big-link {
  display: block; padding: 0.8em 0.2em;
  border-bottom: 1px solid #dddddd; font-size: 0.95em;
}
.big-link .meta { float: right; color: #777777; font-size: 0.75em; }
.error {
  background: #fff0f0; border: 1px solid #cc8888; padding: 10px;
  font-size: 0.8em; line-height: 1.55; word-wrap: break-word;
}
.btn {
  display: inline-block; padding: 0.6em 1.2em; background: #333333;
  color: #ffffff; border-radius: 4px; margin: 14px 8px 0 0;
}
button.btn { border: 0; font-family: inherit; font-size: 1em; cursor: pointer; }
.screen-form { font-size: 0.82em; line-height: 2.2; }
.screen-form input {
  width: 4.5em; padding: 0.35em 0.4em; font-size: 1em;
  font-family: inherit; margin-right: 0.5em;
}
.screen-current { font-weight: bold; }
.chapters a {
  display: block; padding: 0.65em 0.1em; border-bottom: 1px solid #dddddd;
  font-size: 0.82em; line-height: 1.4; word-wrap: break-word;
}
.chapters .pg { float: right; color: #777777; font-size: 0.8em; margin-left: 0.6em; }
""")


class App(object):
    def __init__(self, config):
        self.config = config
        self.reading = config.reading
        self.screen = config.screen
        self.screen_cookie = str(self.screen.get("cookie") or "ks_screen")
        self.screen_min_width = int(self.screen.get("min_width") or 240)
        self.screen_max_width = int(self.screen.get("max_width") or 4096)
        self.screen_min_height = int(self.screen.get("min_height") or 320)
        self.screen_max_height = int(self.screen.get("max_height") or 4096)
        self.screen_default = (
            int(self.screen.get("default_width") or 758),
            int(self.screen.get("default_height") or 1024),
        )
        self.screen_presets = self.screen.get("presets") or []

        self.cache_dir = config.path(config.get("cache.dir"))
        self.text_dir = os.path.join(self.cache_dir, "text")
        self.pages_dir = os.path.join(self.cache_dir, "pages")
        os.makedirs(self.text_dir, exist_ok=True)
        os.makedirs(self.pages_dir, exist_ok=True)

        library = config.get("library", {})
        self.library = Library(
            config.get("roots", []),
            library.get("extensions", []),
            skip_hidden=library.get("skip_hidden", True),
            skip_names=library.get("skip_names", []),
        )
        self.store = Store(config.path(config.get("progress.db")))

        self.jobs = {}
        self.jobs_lock = threading.Lock()
        self._locks = {}
        self._locks_guard = threading.Lock()
        self._css_cache = {}

    # ------------------------------------------------------------------ 缓存

    def _css(self, layout):
        key = layout["key"]
        css = self._css_cache.get(key)
        if css is None:
            css = BASE_CSS.safe_substitute(
                background=str(self.reading.get("background", "#ffffff")),
                foreground=str(self.reading.get("foreground", "#111111")),
                font_family=str(self.reading.get("font_family", "serif")),
                font_size=int(layout["font_size"]),
                line_height=float(layout["line_height"]),
                indent=int(layout["paragraph_indent"]),
                align=str(self.reading.get("text_align", "justify")),
                column_width=int(layout["column_width"]),
                pad_x=int(layout["pad_x"]),
                pad_top=int(layout["pad_top"]),
                pad_bottom=int(layout["pad_bottom"]),
                nav_margin=int(layout["nav_margin"]),
            )
            self._css_cache[key] = css
        return css

    def _parse_screen(self, value):
        if not value:
            return None
        match = re.match(r"^(\d{2,4})x(\d{2,4})$", str(value).strip())
        if not match:
            return None
        width = int(match.group(1))
        height = int(match.group(2))
        if not (self.screen_min_width <= width <= self.screen_max_width):
            return None
        if not (self.screen_min_height <= height <= self.screen_max_height):
            return None
        return width, height

    def _screen_dims(self, handler):
        header = handler.headers.get("Cookie") or ""
        for part in header.split(";"):
            name, separator, value = part.strip().partition("=")
            if separator and name == self.screen_cookie:
                dims = self._parse_screen(value)
                if dims:
                    return dims
        return self.screen_default

    def _layout_for(self, handler):
        width, height = self._screen_dims(handler)
        return self.config.layout_for(width, height)

    def _book_lock(self, bid):
        with self._locks_guard:
            lock = self._locks.get(bid)
            if lock is None:
                lock = threading.Lock()
                self._locks[bid] = lock
            return lock

    def _pages_base(self, bid, layout_key):
        return os.path.join(self.pages_dir, "%s-%s" % (bid, layout_key))

    def _read_pages_meta(self, book, layout_key):
        base = self._pages_base(book["id"], layout_key)
        try:
            with open(base + ".json", "r", encoding="utf-8") as handle:
                meta = json.load(handle)
            stat = os.stat(book["path"])
        except (OSError, ValueError):
            return None
        if meta.get("layout_key") != layout_key:
            return None
        if meta.get("size") != stat.st_size:
            return None
        if abs(float(meta.get("mtime") or 0) - stat.st_mtime) > 0.001:
            return None
        offsets = meta.get("offsets")
        total = meta.get("total")
        if not isinstance(offsets, list) or len(offsets) != total:
            return None
        starts = meta.get("page_starts")
        if not isinstance(starts, list) or len(starts) != total:
            return None
        if not os.path.isfile(base + ".jsonl"):
            return None
        return meta

    def _write_pages(self, book, pages, toc, page_starts, length, stat, layout_key):
        base = self._pages_base(book["id"], layout_key)
        jsonl_path = base + ".jsonl"
        meta_path = base + ".json"
        temporary = jsonl_path + ".tmp.%d.%d" % (os.getpid(), threading.get_ident())
        offsets = []
        position = 0
        with open(temporary, "wb") as handle:
            for page in pages:
                payload = []
                for block in page:
                    payload.append([
                        int(block.get("h") or 0),
                        block.get("x") or "",
                        int(block.get("c") or 0),
                    ])
                data = json.dumps(
                    payload, ensure_ascii=False, separators=(",", ":"),
                ).encode("utf-8")
                offsets.append(position)
                handle.write(data)
                handle.write(b"\n")
                position += len(data) + 1
        os.replace(temporary, jsonl_path)

        meta = {
            "layout_key": layout_key,
            "size": stat.st_size,
            "mtime": stat.st_mtime,
            "total": len(pages),
            "offsets": offsets,
            "page_starts": page_starts,
            "length": int(length or 0),
            "toc": toc,
        }
        temporary_meta = meta_path + ".tmp.%d.%d" % (os.getpid(), threading.get_ident())
        with open(temporary_meta, "w", encoding="utf-8") as handle:
            json.dump(meta, handle, ensure_ascii=False, separators=(",", ":"))
        os.replace(temporary_meta, meta_path)
        return meta

    def _read_page(self, book, meta, page_number, layout_key):
        index = page_number - 1
        offsets = meta.get("offsets") or []
        if index < 0 or index >= len(offsets):
            return []
        base = self._pages_base(book["id"], layout_key)
        try:
            with open(base + ".jsonl", "rb") as handle:
                handle.seek(offsets[index])
                line = handle.readline()
            payload = json.loads(line.decode("utf-8"))
        except (OSError, ValueError):
            return []
        blocks = []
        for item in payload:
            if not isinstance(item, list) or len(item) < 2:
                continue
            blocks.append((
                int(item[0] or 0),
                str(item[1] or ""),
                int(item[2] or 0) if len(item) > 2 else 0,
            ))
        return blocks

    def _text_cache(self, book):
        return extract.read_text_cache(
            self.cache_dir, book["id"], book["path"],
        )

    def _job_status(self, key):
        with self.jobs_lock:
            job = self.jobs.get(key)
            return dict(job) if job else None

    def _clear_job(self, key):
        with self.jobs_lock:
            self.jobs.pop(key, None)

    def _start_job(self, book, layout):
        key = (book["id"], layout["key"])
        with self.jobs_lock:
            job = self.jobs.get(key)
            if job and job.get("state") == "running":
                return
            self.jobs[key] = {
                "state": "running", "error": None, "started": time.time(),
            }
        thread = threading.Thread(target=self._job_worker, args=(book, layout))
        thread.daemon = True
        thread.start()

    def _job_worker(self, book, layout):
        bid = book["id"]
        key = (bid, layout["key"])
        path = book["path"]
        try:
            with self._book_lock(bid):
                stat = os.stat(path)
                data = self._text_cache(book)
                if not data:
                    data = extract.get_text(path, self.cache_dir, self.config)
                title = title_from_path(path)
                self.store.update_book_info(
                    bid, title, stat.st_size, stat.st_mtime,
                )
                pages, toc, page_starts, length = paginate(
                    data["blocks"], layout,
                )
                meta = self._write_pages(
                    book, pages, toc, page_starts, length, stat, layout["key"],
                )
                self.store.set_book_pages(bid, meta["total"], layout["key"])
            self._clear_job(key)
        except Exception as exc:  # noqa: BLE001 - 错误要展示给用户
            message = str(exc).strip() or exc.__class__.__name__
            traceback.print_exc()
            with self.jobs_lock:
                self.jobs[key] = {
                    "state": "error",
                    "error": message,
                    "started": time.time(),
                }

    def _maybe_sync_extract(self, book, layout):
        """txt/epub/html 解析很快，首次打开时直接同步完成，省掉一次刷新。"""
        if self._text_cache(book):
            return
        extension = os.path.splitext(book["path"])[1].lower()
        if extension not in (".txt", ".epub", ".html", ".htm"):
            return
        key = (book["id"], layout["key"])
        job = self._job_status(key)
        if job and job.get("state") == "running":
            return
        self._job_worker(book, layout)

    def prepare(self, book, layout, retry=False):
        """返回 (meta, error, pending)。"""
        layout_key = layout["key"]
        meta = self._read_pages_meta(book, layout_key)
        if meta:
            return meta, None, False

        text = self._text_cache(book)
        if text:
            with self._book_lock(book["id"]):
                meta = self._read_pages_meta(book, layout_key)
                if not meta:
                    try:
                        stat = os.stat(book["path"])
                        pages, toc, page_starts, length = paginate(
                            text["blocks"], layout,
                        )
                        meta = self._write_pages(
                            book, pages, toc, page_starts, length, stat,
                            layout_key,
                        )
                        self.store.set_book_pages(
                            book["id"], meta["total"], layout_key,
                        )
                    except Exception as exc:  # noqa: BLE001
                        traceback.print_exc()
                        return None, "分页失败：%s" % exc, False
            return meta, None, False

        key = (book["id"], layout_key)
        job = self._job_status(key)
        if job and job.get("state") == "error" and not retry:
            return None, job.get("error"), False
        if retry:
            self._clear_job(key)
            job = None
        if not job or job.get("state") != "running":
            self._start_job(book, layout)
        return None, None, True

    # ------------------------------------------------------------------ 路由

    def handle(self, handler):
        parsed = urlparse(handler.path)
        route = parsed.path
        query = parse_qs(
            parsed.query, keep_blank_values=True, errors="surrogateescape",
        )
        layout = self._layout_for(handler)
        try:
            if route == "/":
                self._home(handler, query, layout)
            elif route == "/browse":
                self._browse(handler, query, layout)
            elif route == "/open":
                self._open(handler, query)
            elif route == "/read":
                self._read(handler, query, layout)
            elif route == "/toc":
                self._toc(handler, query, layout)
            elif route == "/screen":
                self._screen_page(handler, query, layout)
            elif route == "/favicon.ico":
                handler.send_empty(204)
            elif route == "/health":
                handler.send_text("ok")
            else:
                raise HttpError(404, "页面不存在")
        except HttpError as exc:
            self._error_page(handler, exc.status, exc.message, layout)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:  # noqa: BLE001
            traceback.print_exc()
            try:
                self._error_page(
                    handler, 500, "服务器内部错误，请查看服务日志。", layout,
                )
            except (BrokenPipeError, ConnectionResetError):
                pass

    def _home(self, handler, query, layout):
        roots = self.library.available_roots
        recent = self.store.recent(int(self.config.get("progress.recent_limit", 8)))
        host = handler.headers.get("Host") or "树莓派地址"

        parts = [self._head("Kindle 书架", layout), "<body>", "<h1>Kindle 书架</h1>"]

        if recent:
            parts.append('<div class="section">继续阅读</div>')
            parts.append('<ul class="list">')
            for item in recent:
                total = int(item.get("total") or 0)
                page = int(item.get("page") or 1)
                offset = int(item.get("offset") or 0)
                length = int(item.get("length") or 0)
                if length > 0:
                    percent = int(round(offset * 100.0 / length))
                elif total:
                    percent = int(round(page * 100.0 / total))
                else:
                    percent = 0
                if total:
                    page = min(max(page, 1), total)
                    meta = "第 %d/%d 页 · %d%%" % (page, total, percent)
                elif length > 0:
                    meta = "%d%%" % percent
                else:
                    meta = "第 %d 页" % page
                parts.append(
                    '<li><a href="%s"><span class="meta">%s</span>%s</a></li>'
                    % (
                        html.escape(self._url("/read", book=item["id"])),
                        html.escape(meta),
                        html.escape(title_from_path(item["path"])),
                    )
                )
            parts.append("</ul>")

        parts.append('<div class="section">书库</div>')
        if roots:
            parts.append('<ul class="list">')
            for root in roots:
                parts.append(
                    '<li><a class="dir" href="%s">%s/</a></li>'
                    % (
                        html.escape(self._url("/browse", root=root["index"])),
                        html.escape(root["name"]),
                    )
                )
            parts.append("</ul>")
        else:
            configured = self.config.get("roots", [])
            parts.append('<div class="error">没有可用的书库根目录。请检查 config.json 中的 roots：')
            if configured:
                parts.append("<br>")
                for item in configured:
                    parts.append("%s → %s<br>" % (
                        html.escape(item["name"]), html.escape(item["path"]),
                    ))
            else:
                parts.append("<br>roots 目前为空。")
            parts.append("</div>")

        screen_width, screen_height = self._screen_dims(handler)
        screen_url = self._url("/screen", back="/")
        parts.append(
            '<div class="note">Kindle 访问地址：<b>http://%s/</b><br>'
            "当前屏幕：%d × %d · <a href=\"%s\">调整屏幕尺寸</a><br>"
            "阅读进度保存在服务器上，换浏览器/换设备打开同一本书都会回到上次位置。"
            "</div>"
            % (
                html.escape(host), screen_width, screen_height,
                html.escape(screen_url),
            )
        )
        parts.append("</body></html>")
        handler.send_html(200, "".join(parts))

    def _browse(self, handler, query, layout):
        root_index = self._int_param(query, "root", 0)
        rel = self._param(query, "path", "")
        try:
            data = self.library.browse(root_index, rel)
        except LibraryError as exc:
            raise HttpError(404, str(exc))

        root = data["root"]
        rel_text = display_rel(data["rel"])
        title = root["name"] + (" / " + rel_text if rel_text else "")
        parts = [
            self._head(title, layout),
            "<body>",
            '<div class="top"><a href="/">书架</a>'
            '<span class="pg">%s</span></div>' % html.escape(root["name"]),
            "<h1>%s</h1>" % html.escape(root["name"]),
        ]
        if rel_text:
            parts.append(
                '<div class="path">当前位置：%s</div>' % html.escape(rel_text)
            )

        parts.append('<ul class="list">')
        if data["parent"] is not None:
            parts.append(
                '<li><a class="dir" href="%s">../ 上一级</a></li>'
                % html.escape(self._url(
                    "/browse", root=root_index, path=data["parent"],
                ))
            )
        for item in data["entries"]:
            if item["type"] == "dir":
                parts.append(
                    '<li><a class="dir" href="%s">%s/</a></li>'
                    % (
                        html.escape(self._url(
                            "/browse", root=root_index, path=item["rel"],
                        )),
                        html.escape(item["name"]),
                    )
                )
            else:
                parts.append(
                    '<li><a href="%s"><span class="meta">%s</span>%s</a></li>'
                    % (
                        html.escape(self._url(
                            "/open", root=root_index, path=item["rel"],
                        )),
                        html.escape(item.get("size_text") or ""),
                        html.escape(item["name"]),
                    )
                )
        parts.append("</ul>")

        if data["empty"]:
            parts.append('<div class="note">这个目录里没有可显示的电子书。</div>')
        parts.append("</body></html>")
        handler.send_html(200, "".join(parts))

    def _open(self, handler, query):
        root_index = self._int_param(query, "root", 0)
        rel = self._param(query, "path", "")
        try:
            path, rel_path, root = self.library.resolve_book(root_index, rel)
        except LibraryError as exc:
            raise HttpError(404, str(exc))
        try:
            stat = os.stat(path)
        except OSError as exc:
            raise HttpError(404, "无法读取文件：%s" % exc)

        bid = book_id(path)
        self.store.ensure_book(
            bid, path, title_from_path(path), stat.st_size, stat.st_mtime,
        )
        handler.redirect(self._url("/read", book=bid))

    def _page_from_progress(self, progress, meta):
        """把服务器保存的字符偏移映射到当前屏幕排版下的页码。"""
        total = max(1, int(meta.get("total") or 1))
        if not progress:
            return 1
        starts = meta.get("page_starts") or []
        offset = int(progress.get("offset") or 0)
        if offset > 0 and starts:
            index = bisect.bisect_right(starts, offset) - 1
            return min(max(index + 1, 1), total)
        # 旧进度没有 offset：按旧页码比例粗略迁移到当前排版
        page = int(progress.get("page") or 1)
        old_total = int(progress.get("total") or 0)
        if page > 1 and old_total > 0:
            page = 1 + int(round(
                (page - 1) * (total - 1) / float(max(1, old_total - 1))
            ))
        return min(max(page, 1), total)

    def _read(self, handler, query, layout):
        book = self._load_book(query)
        retry = self._param(query, "retry", "") in ("1", "true", "yes")
        self._maybe_sync_extract(book, layout)
        meta, error, pending = self.prepare(book, layout, retry=retry)

        if pending:
            self._pending_page(handler, book, layout)
            return
        if error:
            self._error_page(handler, 500, error, layout, book=book)
            return

        total = max(1, int(meta.get("total") or 1))
        requested = self._param(query, "page", "")
        progress = None
        if requested == "":
            progress = self.store.get_progress(book["id"])
            page = self._page_from_progress(progress, meta)
        else:
            try:
                page = int(requested)
            except ValueError:
                page = 1
        page = min(max(page, 1), total)

        blocks = self._read_page(book, meta, page, layout["key"])
        starts = meta.get("page_starts") or []
        offset = int(starts[page - 1]) if 0 <= page - 1 < len(starts) else 0
        if requested == "" and progress:
            # 隐式恢复进度时保留原来的字符偏移，避免换设备后每次都往前退一页
            saved_offset = int(progress.get("offset") or 0)
            if saved_offset > 0:
                offset = saved_offset
        length = int(meta.get("length") or 0)
        try:
            self.store.save_progress(
                book["id"], page, total, offset=offset, length=length,
            )
        except Exception:  # noqa: BLE001 - 进度写入失败不应挡住阅读
            traceback.print_exc()

        self._reading_page(handler, book, meta, blocks, page, total, layout)

    def _toc(self, handler, query, layout):
        book = self._load_book(query)
        meta = self._read_pages_meta(book, layout["key"])
        if not meta:
            handler.redirect(self._url("/read", book=book["id"]))
            return

        toc = meta.get("toc") or []
        progress = self.store.get_progress(book["id"])
        back_page = self._page_from_progress(progress, meta)

        parts = [
            self._head("目录 - " + book["title"], layout),
            "<body>",
            '<div class="top"><a href="/">书架</a> · '
            '<a href="%s">返回阅读</a><span class="pg">目录</span></div>'
            % html.escape(self._url(
                "/read", book=book["id"], page=back_page,
            )),
            "<h1>%s</h1>" % html.escape(book["title"]),
            '<div class="chapters">',
        ]
        if toc:
            for item in toc:
                parts.append(
                    '<a href="%s">%s<span class="pg">%d</span></a>'
                    % (
                        html.escape(self._url(
                            "/read", book=book["id"], page=int(item.get("page") or 1),
                        )),
                        html.escape(str(item.get("title") or "")),
                        int(item.get("page") or 1),
                    )
                )
        else:
            parts.append('<div class="note">这本书没有识别到章节标题。</div>')
        parts.append("</div></body></html>")
        handler.send_html(200, "".join(parts))

    # ------------------------------------------------------------------ 页面

    def _reading_page(self, handler, book, meta, blocks, page, total, layout):
        toc = meta.get("toc") or []
        is_pdf = book["path"].lower().endswith(".pdf")
        percent = int(round(page * 100.0 / total))
        middle = '<a href="/">书架</a>'
        if toc:
            middle += ' · <a href="%s">目录</a>' % html.escape(
                self._url("/toc", book=book["id"])
            )
        middle += ' · <a href="%s">屏幕</a>' % html.escape(
            self._url("/screen", back=self._url("/read", book=book["id"]))
        )
        middle += "<br>%d%% · 第 %d / %d 页" % (percent, page, total)

        parts = [
            self._head(book["title"], layout, fit=True),
            "<body>",
        ]
        # 用覆盖屏幕左右半边的链接实现“点击翻页”；内联脚本只在内容溢出时临时缩小字号
        if page > 1:
            parts.append(
                '<a class="tap prev" href="%s" aria-label="上一页"></a>'
                % html.escape(self._url("/read", book=book["id"], page=page - 1))
            )
        if page < total:
            parts.append(
                '<a class="tap next" href="%s" aria-label="下一页"></a>'
                % html.escape(self._url("/read", book=book["id"], page=page + 1))
            )
        parts.append('<div class="page">')

        for level, text, cont in blocks:
            if level:
                tag = "h2" if level <= 2 else "h3"
                parts.append("<%s>%s</%s>" % (tag, html.escape(text), tag))
            else:
                css_class = ' class="cont"' if cont else ""
                parts.append("<p%s>%s</p>" % (css_class, html.escape(text)))

        parts.append("</div>")
        parts.append('<div class="nav"><table><tr>')
        if page > 1:
            parts.append(
                '<td class="side"><a class="prev" href="%s">上一页</a></td>'
                % html.escape(self._url("/read", book=book["id"], page=page - 1))
            )
        else:
            parts.append('<td class="side"><span class="prev off">上一页</span></td>')
        parts.append('<td class="mid">%s</td>' % middle)
        if page < total:
            parts.append(
                '<td class="side"><a class="next" href="%s">下一页</a></td>'
                % html.escape(self._url("/read", book=book["id"], page=page + 1))
            )
        else:
            parts.append('<td class="side"><span class="next off">下一页</span></td>')
        parts.append("</tr></table></div>")
        if is_pdf:
            parts.append(
                '<div class="note">PDF 为次要支持格式，文字可能不完整；'
                "扫描版 PDF 需要先做 OCR。</div>"
            )
        parts.append("</body></html>")
        handler.send_html(200, "".join(parts))

    def _pending_page(self, handler, book, layout):
        target = self._url("/read", book=book["id"])
        parts = [
            self._head(
                "正在准备 - " + book["title"], layout,
                extra='<meta http-equiv="refresh" content="3;url=%s">'
                % html.escape(target, quote=True),
            ),
            "<body>",
            '<div class="top"><a href="/">书架</a><span class="pg">请稍候</span></div>',
            "<h1>正在准备这本书…</h1>",
            '<div class="book-title">%s</div>' % html.escape(book["title"]),
            '<div class="note">首次打开需要提取文字并分页，通常几秒钟；'
            "mobi / azw3 / pdf 需要 calibre 转换，可能更久。"
            "本页每 3 秒自动刷新。</div>",
            '<a class="btn" href="%s">立即刷新</a>'
            % html.escape(target),
            "</body></html>",
        ]
        handler.send_html(200, "".join(parts))

    def _error_page(self, handler, status, message, layout, book=None):
        parts = [
            self._head("出错了", layout),
            "<body>",
            '<div class="top"><a href="/">书架</a><span class="pg">错误</span></div>',
            "<h1>无法打开</h1>",
            '<div class="error">%s</div>' % html.escape(str(message)),
        ]
        if book:
            parts.append(
                '<a class="btn" href="%s">重试</a>'
                % html.escape(self._url(
                    "/read", book=book["id"], retry=1,
                ))
            )
        parts.append('<a class="btn" href="/">返回书架</a>')
        parts.append("</body></html>")
        handler.send_html(status, "".join(parts))

    def _screen_page(self, handler, query, layout):
        back = self._param(query, "back", "/")
        if (not back.startswith("/") or back.startswith("//")
                or "\r" in back or "\n" in back):
            back = "/"

        preset_id = self._param(query, "preset", "")
        width = self._int_param(query, "w", 0)
        height = self._int_param(query, "h", 0)
        target = None
        error_note = ""
        if preset_id:
            for preset in self.screen_presets:
                if str(preset.get("id")) == preset_id:
                    target = (int(preset["width"]), int(preset["height"]))
                    break
            if target is None:
                error_note = "没有找到这个预设。"
        elif width or height:
            if (self.screen_min_width <= width <= self.screen_max_width
                    and self.screen_min_height <= height <= self.screen_max_height):
                target = (width, height)
            else:
                error_note = "尺寸超出范围：宽 %d–%d，高 %d–%d。" % (
                    self.screen_min_width, self.screen_max_width,
                    self.screen_min_height, self.screen_max_height,
                )

        if target:
            cookie = "%s=%dx%d; Path=/; Max-Age=%d" % (
                self.screen_cookie, target[0], target[1], 365 * 24 * 3600,
            )
            handler.redirect(back, cookie=cookie)
            return

        current_width, current_height = self._screen_dims(handler)
        parts = [
            self._head("屏幕尺寸", layout),
            "<body>",
            '<div class="top"><a href="/">书架</a>'
            '<span class="pg">屏幕尺寸</span></div>',
            "<h1>屏幕尺寸</h1>",
            '<div class="note">当前使用：<span class="screen-current">%d × %d</span>'
            "（浏览器视口 CSS 像素）。字号按宽度缩放，每页行数按高度计算。</div>"
            % (current_width, current_height),
        ]
        if error_note:
            parts.append('<div class="error">%s</div>' % html.escape(error_note))

        parts.append('<div class="section">预设设备</div><ul class="list">')
        for preset in self.screen_presets:
            parts.append(
                '<li><a href="%s"><span class="meta">%d×%d</span>%s</a></li>'
                % (
                    html.escape(self._url(
                        "/screen", preset=preset["id"], back=back,
                    )),
                    int(preset["width"]), int(preset["height"]),
                    html.escape(str(preset["name"])),
                )
            )
        parts.append("</ul>")

        parts.append('<div class="section">自定义尺寸</div>')
        parts.append(
            '<form class="screen-form" action="/screen" method="get">'
            '<input type="hidden" name="back" value="%s">'
            '宽 <input type="text" name="w" value="%d"> px　'
            '高 <input type="text" name="h" value="%d"> px<br>'
            '<button class="btn" type="submit">保存尺寸</button>'
            "</form>"
            % (html.escape(back, quote=True), current_width, current_height)
        )

        parts.append('<div class="section">自动检测</div>')
        parts.append(
            '<div class="note">如果页面底部被截掉，说明实际可用视口比当前设置更小；'
            "点下面的按钮使用浏览器当前视口。</div>"
        )
        parts.append(
            '<button class="btn" type="button" onclick="detectScreen();return false;">'
            "自动检测本机视口</button>"
        )
        parts.append(
            "<script>var SCREEN_BACK = %s;\n"
            "function detectScreen(){\n"
            "  var w = window.innerWidth || document.documentElement.clientWidth;\n"
            "  var h = window.innerHeight || document.documentElement.clientHeight;\n"
            "  if (w && h) {\n"
            "    window.location.href = '/screen?w=' + w + '&h=' + h +\n"
            "      '&back=' + encodeURIComponent(SCREEN_BACK);\n"
            "  }\n"
            "}</script>" % self._js_string(back)
        )
        parts.append(
            '<div class="note"><a href="%s">返回</a></div>'
            % html.escape(back, quote=True)
        )
        parts.append("</body></html>")
        handler.send_html(200, "".join(parts))

    def _js_string(self, value):
        return (
            json.dumps(str(value))
            .replace("<", "\\u003c")
            .replace(">", "\\u003e")
            .replace("&", "\\u0026")
        )

    def _head(self, title, layout, extra="", fit=False):
        script = READER_SCRIPT.safe_substitute(
            cookie_name=self.screen_cookie,
            font_size=int(layout["font_size"]),
            line_height=float(layout["line_height"]),
            fit="true" if fit else "false",
        )
        return (
            "<!DOCTYPE html><html lang=\"zh-CN\"><head>"
            '<meta charset="utf-8">'
            '<meta http-equiv="Content-Type" content="text/html; charset=utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            "<title>%s</title><style>%s</style>%s%s</head>"
            % (html.escape(title), self._css(layout), script, extra)
        )

    # ------------------------------------------------------------------ 工具

    def _load_book(self, query):
        bid = self._param(query, "book", "").strip()
        if not re.match(r"^[0-9a-f]{16}$", bid):
            raise HttpError(404, "书籍不存在")
        book = self.store.get_book(bid)
        if not book:
            raise HttpError(404, "书籍不存在，请从书架重新打开")
        if not self.library.contains_book(book["path"]):
            raise HttpError(
                404, "文件不存在或已不在配置的书库目录中：%s" % book["path"],
            )
        # 书名始终跟随磁盘上的原始文件名，旧记录也能立即显示正确名称
        book["title"] = title_from_path(book["path"])
        return book

    def _param(self, query, name, default=""):
        values = query.get(name)
        if not values:
            return default
        return values[0]

    def _int_param(self, query, name, default=0):
        try:
            return int(self._param(query, name, str(default)))
        except (TypeError, ValueError):
            return default

    def _url(self, route, **params):
        pairs = [(key, value) for key, value in params.items() if value is not None]
        return route + (
            "?" + urlencode(pairs, errors="surrogateescape") if pairs else ""
        )


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "KindleShelf/1.0"
    app = None

    def do_GET(self):
        self.app.handle(self)

    def do_HEAD(self):
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def send_html(self, status, body):
        # 兜底：任何意外的代理字符都不该让页面 500
        data = body.encode("utf-8", "replace")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
        self.send_header("Pragma", "no-cache")
        self.send_header("Expires", "0")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def send_text(self, text, status=200):
        data = text.encode("utf-8", "replace")
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def send_empty(self, status):
        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def redirect(self, location, cookie=None):
        self.send_response(302)
        self.send_header("Location", location)
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def log_message(self, fmt, *args):
        sys.stderr.write(
            "[%s] %s\n" % (self.log_date_time_string(), fmt % args)
        )

    def finish(self):
        try:
            BaseHTTPRequestHandler.finish(self)
        except (BrokenPipeError, ConnectionResetError):
            pass


def make_server(config):
    app = App(config)
    handler = type("KindleShelfHandler", (_Handler,), {"app": app})
    server = ThreadingHTTPServer(
        (str(config.get("server.host")), int(config.get("server.port"))),
        handler,
    )
    server.daemon_threads = True
    server.request_queue_size = 32
    return server, app
