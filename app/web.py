# -*- coding: utf-8 -*-
"""HTTP 服务与页面渲染（标准库，无第三方依赖）。

Kindle 端只收到朴素 HTML + 内联 CSS：
* 不加载 JavaScript
* 翻页是普通链接，阅读进度由服务器在每次请求时记录
* 所有排版参数来自 config.json
"""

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


class HttpError(Exception):
    def __init__(self, status, message):
        Exception.__init__(self, message)
        self.status = status
        self.message = message


BASE_CSS = string.Template(u"""
* { box-sizing: border-box; }
html { -webkit-text-size-adjust: 100%; }
body {
  margin: 0 auto; max-width: ${column_width}px; padding: 8px 12px 14px;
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
.nav { margin-top: 10px; position: relative; z-index: 2; }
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
        self.layout_key = config.layout_key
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

        self.css = BASE_CSS.safe_substitute(
            background=str(self.reading.get("background", "#ffffff")),
            foreground=str(self.reading.get("foreground", "#111111")),
            font_family=str(self.reading.get("font_family", "serif")),
            font_size=int(self.reading.get("font_size", 22)),
            line_height=float(self.reading.get("line_height", 1.45)),
            indent=int(self.reading.get("paragraph_indent", 0)),
            align=str(self.reading.get("text_align", "justify")),
            column_width=int(
                int(self.reading.get("chars_per_line", 24))
                * int(self.reading.get("font_size", 22)) + 24
            ),
        )

    # ------------------------------------------------------------------ 缓存

    def _book_lock(self, bid):
        with self._locks_guard:
            lock = self._locks.get(bid)
            if lock is None:
                lock = threading.Lock()
                self._locks[bid] = lock
            return lock

    def _pages_base(self, bid):
        return os.path.join(self.pages_dir, "%s-%s" % (bid, self.layout_key))

    def _read_pages_meta(self, book):
        base = self._pages_base(book["id"])
        try:
            with open(base + ".json", "r", encoding="utf-8") as handle:
                meta = json.load(handle)
            stat = os.stat(book["path"])
        except (OSError, ValueError):
            return None
        if meta.get("layout_key") != self.layout_key:
            return None
        if meta.get("size") != stat.st_size:
            return None
        if abs(float(meta.get("mtime") or 0) - stat.st_mtime) > 0.001:
            return None
        offsets = meta.get("offsets")
        total = meta.get("total")
        if not isinstance(offsets, list) or len(offsets) != total:
            return None
        if not os.path.isfile(base + ".jsonl"):
            return None
        return meta

    def _write_pages(self, book, pages, toc, stat):
        base = self._pages_base(book["id"])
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
            "layout_key": self.layout_key,
            "size": stat.st_size,
            "mtime": stat.st_mtime,
            "total": len(pages),
            "offsets": offsets,
            "toc": toc,
        }
        temporary_meta = meta_path + ".tmp.%d.%d" % (os.getpid(), threading.get_ident())
        with open(temporary_meta, "w", encoding="utf-8") as handle:
            json.dump(meta, handle, ensure_ascii=False, separators=(",", ":"))
        os.replace(temporary_meta, meta_path)
        return meta

    def _read_page(self, book, meta, page_number):
        index = page_number - 1
        offsets = meta.get("offsets") or []
        if index < 0 or index >= len(offsets):
            return []
        base = self._pages_base(book["id"])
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

    def _job_status(self, bid):
        with self.jobs_lock:
            job = self.jobs.get(bid)
            return dict(job) if job else None

    def _clear_job(self, bid):
        with self.jobs_lock:
            self.jobs.pop(bid, None)

    def _start_job(self, book):
        bid = book["id"]
        with self.jobs_lock:
            job = self.jobs.get(bid)
            if job and job.get("state") == "running":
                return
            self.jobs[bid] = {"state": "running", "error": None, "started": time.time()}
        thread = threading.Thread(target=self._job_worker, args=(book,))
        thread.daemon = True
        thread.start()

    def _job_worker(self, book):
        bid = book["id"]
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
                pages, toc = paginate(data["blocks"], self.reading)
                meta = self._write_pages(book, pages, toc, stat)
                self.store.set_book_pages(bid, meta["total"], self.layout_key)
            self._clear_job(bid)
        except Exception as exc:  # noqa: BLE001 - 错误要展示给用户
            message = str(exc).strip() or exc.__class__.__name__
            traceback.print_exc()
            with self.jobs_lock:
                self.jobs[bid] = {
                    "state": "error",
                    "error": message,
                    "started": time.time(),
                }

    def _maybe_sync_extract(self, book):
        """txt/epub/html 解析很快，首次打开时直接同步完成，省掉一次刷新。"""
        if self._text_cache(book):
            return
        extension = os.path.splitext(book["path"])[1].lower()
        if extension not in (".txt", ".epub", ".html", ".htm"):
            return
        job = self._job_status(book["id"])
        if job and job.get("state") == "running":
            return
        self._job_worker(book)

    def prepare(self, book, retry=False):
        """返回 (meta, error, pending)。"""
        meta = self._read_pages_meta(book)
        if meta:
            return meta, None, False

        text = self._text_cache(book)
        if text:
            with self._book_lock(book["id"]):
                meta = self._read_pages_meta(book)
                if not meta:
                    try:
                        stat = os.stat(book["path"])
                        pages, toc = paginate(text["blocks"], self.reading)
                        meta = self._write_pages(book, pages, toc, stat)
                        self.store.set_book_pages(
                            book["id"], meta["total"], self.layout_key,
                        )
                    except Exception as exc:  # noqa: BLE001
                        traceback.print_exc()
                        return None, "分页失败：%s" % exc, False
            return meta, None, False

        job = self._job_status(book["id"])
        if job and job.get("state") == "error" and not retry:
            return None, job.get("error"), False
        if retry:
            self._clear_job(book["id"])
            job = None
        if not job or job.get("state") != "running":
            self._start_job(book)
        return None, None, True

    # ------------------------------------------------------------------ 路由

    def handle(self, handler):
        parsed = urlparse(handler.path)
        route = parsed.path
        query = parse_qs(
            parsed.query, keep_blank_values=True, errors="surrogateescape",
        )
        try:
            if route == "/":
                self._home(handler, query)
            elif route == "/browse":
                self._browse(handler, query)
            elif route == "/open":
                self._open(handler, query)
            elif route == "/read":
                self._read(handler, query)
            elif route == "/toc":
                self._toc(handler, query)
            elif route == "/favicon.ico":
                handler.send_empty(204)
            elif route == "/health":
                handler.send_text("ok")
            else:
                raise HttpError(404, "页面不存在")
        except HttpError as exc:
            self._error_page(handler, exc.status, exc.message)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:  # noqa: BLE001
            traceback.print_exc()
            try:
                self._error_page(handler, 500, "服务器内部错误，请查看服务日志。")
            except (BrokenPipeError, ConnectionResetError):
                pass

    def _home(self, handler, query):
        roots = self.library.available_roots
        recent = self.store.recent(int(self.config.get("progress.recent_limit", 8)))
        host = handler.headers.get("Host") or "树莓派地址"

        parts = [self._head("Kindle 书架"), "<body>", "<h1>Kindle 书架</h1>"]

        if recent:
            parts.append('<div class="section">继续阅读</div>')
            parts.append('<ul class="list">')
            for item in recent:
                total = int(item.get("total") or 0)
                page = int(item.get("page") or 1)
                if total:
                    page = min(max(page, 1), total)
                    percent = int(round(page * 100.0 / total))
                    meta = "第 %d/%d 页 · %d%%" % (page, total, percent)
                else:
                    meta = "第 %d 页" % page
                parts.append(
                    '<li><a href="%s"><span class="meta">%s</span>%s</a></li>'
                    % (
                        html.escape(self._url("/read", book=item["id"], page=page)),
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

        parts.append(
            '<div class="note">Kindle 访问地址：<b>http://%s/</b><br>'
            "阅读进度保存在服务器上，换浏览器/换设备打开同一本书都会回到上次位置。"
            "</div>"
            % html.escape(host)
        )
        parts.append("</body></html>")
        handler.send_html(200, "".join(parts))

    def _browse(self, handler, query):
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
            self._head(title),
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

    def _read(self, handler, query):
        book = self._load_book(query)
        retry = self._param(query, "retry", "") in ("1", "true", "yes")
        self._maybe_sync_extract(book)
        meta, error, pending = self.prepare(book, retry=retry)

        if pending:
            self._pending_page(handler, book)
            return
        if error:
            self._error_page(handler, 500, error, book=book)
            return

        total = max(1, int(meta.get("total") or 1))
        requested = self._param(query, "page", "")
        if requested == "":
            progress = self.store.get_progress(book["id"])
            page = int(progress.get("page") or 1) if progress else 1
        else:
            try:
                page = int(requested)
            except ValueError:
                page = 1
        page = min(max(page, 1), total)

        blocks = self._read_page(book, meta, page)
        try:
            self.store.save_progress(book["id"], page, total)
        except Exception:  # noqa: BLE001 - 进度写入失败不应挡住阅读
            traceback.print_exc()

        self._reading_page(handler, book, meta, blocks, page, total)

    def _toc(self, handler, query):
        book = self._load_book(query)
        meta = self._read_pages_meta(book)
        if not meta:
            handler.redirect(self._url("/read", book=book["id"]))
            return

        toc = meta.get("toc") or []
        progress = self.store.get_progress(book["id"])
        back_page = int(progress.get("page") or 1) if progress else 1
        back_page = min(max(back_page, 1), max(1, int(meta.get("total") or 1)))

        parts = [
            self._head("目录 - " + book["title"]),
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

    def _reading_page(self, handler, book, meta, blocks, page, total):
        toc = meta.get("toc") or []
        is_pdf = book["path"].lower().endswith(".pdf")
        percent = int(round(page * 100.0 / total))
        middle = '<a href="/">书架</a>'
        if toc:
            middle += ' · <a href="%s">目录</a>' % html.escape(
                self._url("/toc", book=book["id"])
            )
        middle += "<br>%d%% · 第 %d / %d 页" % (percent, page, total)

        parts = [
            self._head(book["title"]),
            "<body>",
        ]
        # 无 JavaScript：用覆盖屏幕左右半边的链接实现“点击翻页”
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

    def _pending_page(self, handler, book):
        target = self._url("/read", book=book["id"])
        parts = [
            self._head(
                "正在准备 - " + book["title"],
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

    def _error_page(self, handler, status, message, book=None):
        parts = [
            self._head("出错了"),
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

    def _head(self, title, extra=""):
        return (
            "<!DOCTYPE html><html lang=\"zh-CN\"><head>"
            '<meta charset="utf-8">'
            '<meta http-equiv="Content-Type" content="text/html; charset=utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            "<title>%s</title><style>%s</style>%s</head>"
            % (html.escape(title), self.css, extra)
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

    def redirect(self, location):
        self.send_response(302)
        self.send_header("Location", location)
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
