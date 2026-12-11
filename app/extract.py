# -*- coding: utf-8 -*-
"""电子书文本提取。

* .txt / .epub / .html 由本模块直接解析（标准库，零依赖）
* .mobi / .azw3 / .pdf 等交给 calibre 的 ebook-convert 先转成 htmlz

提取结果缓存到 data/cache/text/<book_id>.json。
"""

import html as html_module
import json
import os
import posixpath
import re
import shutil
import subprocess
import tempfile
import threading
import unicodedata
import zipfile
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from urllib.parse import unquote

from .library import book_id, title_from_path


class ExtractError(Exception):
    pass


TEXT_CACHE_VERSION = 1

_CJK_RANGE = (
    u"\u2e80-\u9fff"      # 中日韩部首、汉字
    u"\uf900-\ufaff"      # 兼容汉字
    u"\ufe30-\ufe4f"      # 兼容标点
    u"\uff00-\uffef"      # 全角符号
    u"\u3000-\u303f"      # 中文标点
)
_CJK_SPACE_RE = re.compile(
    u"(?<=[%s])[ \t]+(?=[%s])" % (_CJK_RANGE, _CJK_RANGE)
)
_CTRL_RE = re.compile(u"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_BLANK_LINE_RE = re.compile(r"\n[ \t]*\n+")
_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)
_TAG_RE = re.compile(r"<[^>]+>")

_CHAPTER_RE = re.compile(
    u"^(?:"
    u"第[0-9０-９零〇一二三四五六七八九十百千万两]+[章回節节卷部篇集]"
    u"|chapter\\s+[0-9ivxlcdm]+"
    u"|序章|序言|前言|后记|后記|尾声|尾聲|引子|楔子|番外"
    u"|prologue|epilogue"
    u")",
    re.I,
)

_BLOCK_TAGS = set(
    "address article aside blockquote br dd div dl dt fieldset figcaption "
    "figure footer form h1 h2 h3 h4 h5 h6 header hr li main nav ol p pre "
    "section table tbody td tfoot th thead tr ul".split()
)
_SKIP_TAGS = set("script style head title noscript".split())


def is_wide(char):
    return unicodedata.east_asian_width(char) in ("W", "F")


def normalize_text(text):
    """压缩空白、去掉汉字之间多余的空格、清理控制字符。"""
    if not text:
        return ""
    text = text.replace(u"\u00a0", " ").replace(u"\u3000", " ")
    text = text.replace(u"\u00ad", "").replace(u"\u200b", "")
    text = re.sub(r"\s+", " ", text)
    text = _CJK_SPACE_RE.sub("", text)
    text = re.sub(u"(?<=[（《〈「『【\\[\\(])[ ]+", "", text)
    text = re.sub(u"[ ]+(?=[）》,」』】\\]\\)、。，；：！？])", "", text)
    text = _CTRL_RE.sub("", text)
    return text.strip()


def decode_bytes(data):
    if data.startswith(b"\xef\xbb\xbf"):
        return data.decode("utf-8-sig", "replace")
    if data.startswith(b"\xff\xfe\x00\x00") or data.startswith(b"\x00\x00\xfe\xff"):
        return data.decode("utf-32", "replace")
    if data.startswith(b"\xff\xfe") or data.startswith(b"\xfe\xff"):
        return data.decode("utf-16", "replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    # 中文 txt 常见编码：先 GB18030（兼容 GBK/GB2312），再 Big5
    try:
        return data.decode("gb18030")
    except UnicodeDecodeError:
        pass
    try:
        return data.decode("big5")
    except UnicodeDecodeError:
        pass
    return data.decode("utf-8", "replace")


def _local_name(tag):
    if "}" in tag:
        return tag.rsplit("}", 1)[1].lower()
    return tag.lower()


class _HtmlTextExtractor(HTMLParser):
    def __init__(self):
        HTMLParser.__init__(self, convert_charrefs=True)
        self.blocks = []
        self._buf = []
        self._skip = 0
        self._heading = 0

    def _flush(self):
        if not self._buf:
            return
        text = normalize_text("".join(self._buf))
        self._buf = []
        if text:
            self.blocks.append({"h": self._heading, "x": text})

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in _SKIP_TAGS:
            self._skip += 1
            return
        if self._skip:
            return
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self._flush()
            self._heading = min(int(tag[1]), 3)
        elif tag in _BLOCK_TAGS:
            self._flush()

    def handle_startendtag(self, tag, attrs):
        tag = tag.lower()
        if self._skip:
            return
        if tag in _SKIP_TAGS:
            return
        if tag in _BLOCK_TAGS:
            self._flush()

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in _SKIP_TAGS:
            if self._skip:
                self._skip -= 1
            return
        if self._skip:
            return
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self._flush()
            self._heading = 0
        elif tag in _BLOCK_TAGS:
            self._flush()

    def handle_data(self, data):
        if self._skip or not data:
            return
        self._buf.append(data)


def html_to_blocks(markup):
    parser = _HtmlTextExtractor()
    try:
        parser.feed(markup)
        parser.close()
    except Exception:
        # 个别破损 EPUB 的 HTML 会让解析器抛错，已解析到的部分仍然可用
        pass
    parser._flush()
    return parser.blocks


def _html_title(markup):
    match = _TITLE_RE.search(markup or "")
    if not match:
        return None
    title = html_module.unescape(_TAG_RE.sub("", match.group(1)))
    return normalize_text(title)


def _looks_like_chapter(text):
    if not text or len(text) > 48:
        return False
    if text[-1] in u"。！？.!?；;，,":
        return False
    if _CHAPTER_RE.match(text):
        return True
    # “一、xxx” / “1. xxx” 之类的短标题
    if len(text) <= 30 and re.match(r"^[0-9一二三四五六七八九十]+[、.．]\S", text):
        return True
    return False


def _is_cjk_char(char):
    return bool(char) and unicodedata.east_asian_width(char) in ("W", "F")


def _join_wrapped(lines):
    result = lines[0]
    for line in lines[1:]:
        if not line:
            continue
        if not result:
            result = line
            continue
        if result.endswith("-") and line[:1].islower():
            result = result[:-1] + line
        elif _is_cjk_char(result[-1]) or _is_cjk_char(line[0]):
            result += line
        else:
            result += " " + line
    return result


def _text_to_blocks(text):
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace(u"\ufeff", "")
    paragraphs = []
    if _BLANK_LINE_RE.search(text):
        for chunk in _BLANK_LINE_RE.split(text):
            lines = [line.strip() for line in chunk.split("\n")]
            lines = [line for line in lines if line]
            if lines:
                paragraphs.append(_join_wrapped(lines))
    else:
        # 没有空行时，按“一行一段”处理（中文小说 txt 常见格式）
        for line in text.split("\n"):
            line = line.strip()
            if line:
                paragraphs.append(line)

    blocks = []
    for paragraph in paragraphs:
        paragraph = normalize_text(paragraph)
        if not paragraph:
            continue
        level = 2 if _looks_like_chapter(paragraph) else 0
        blocks.append({"h": level, "x": paragraph})
    return blocks


def _epub_blocks(path):
    blocks = []
    metadata_title = None
    try:
        archive = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError) as exc:
        raise ExtractError("EPUB 文件损坏：%s" % exc)

    with archive:
        try:
            container = archive.read("META-INF/container.xml")
        except KeyError:
            raise ExtractError("EPUB 缺少 META-INF/container.xml")
        try:
            container_root = ET.fromstring(container)
        except ET.ParseError as exc:
            raise ExtractError("EPUB 容器信息解析失败：%s" % exc)

        opf_path = None
        for element in container_root.iter():
            if _local_name(element.tag) == "rootfile":
                opf_path = element.attrib.get("full-path")
                if opf_path:
                    break
        if not opf_path:
            raise ExtractError("EPUB 中找不到 OPF 文件")
        opf_path = unquote(opf_path)

        try:
            opf_root = ET.fromstring(archive.read(opf_path))
        except (KeyError, ET.ParseError) as exc:
            raise ExtractError("EPUB OPF 解析失败：%s" % exc)

        manifest = {}
        spine = []
        for element in opf_root.iter():
            name = _local_name(element.tag)
            if name == "item":
                item_id = element.attrib.get("id")
                href = element.attrib.get("href")
                media_type = (element.attrib.get("media-type") or "").lower()
                if item_id and href:
                    manifest[item_id] = (href, media_type)
            elif name == "itemref":
                idref = element.attrib.get("idref")
                if idref:
                    spine.append(idref)
            elif name == "title" and metadata_title is None:
                if element.text and element.text.strip():
                    metadata_title = normalize_text(element.text)

        base = posixpath.dirname(opf_path)

        for idref in spine:
            item = manifest.get(idref)
            if not item:
                continue
            href, media_type = item
            href = unquote(href.split("#", 1)[0])
            if not href:
                continue
            is_html = ("html" in media_type or media_type in ("", "text/x-oeb1-document")
                       or href.lower().endswith((".html", ".htm", ".xhtml")))
            if not is_html:
                continue
            full = posixpath.normpath(posixpath.join(base, href))
            try:
                raw = archive.read(full)
            except KeyError:
                continue
            markup = decode_bytes(raw)
            blocks.extend(html_to_blocks(markup))

    return metadata_title, blocks


def _find_converter(config):
    executable = config.get("cache.ebook_convert", "ebook-convert")
    executable = os.path.expanduser(str(executable))
    if os.path.dirname(executable):
        if os.path.isfile(executable) and os.access(executable, os.X_OK):
            return executable
        return None
    return shutil.which(executable)


def _run_converter(executable, source, target, timeout):
    command = [executable, source, target, "--disable-font-rescaling"]
    environment = os.environ.copy()
    if "HOME" not in environment:
        environment["HOME"] = os.path.expanduser("~")

    def _run(cmd):
        return subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=timeout,
            env=environment,
        )

    try:
        process = _run(command)
    except subprocess.TimeoutExpired:
        raise ExtractError("格式转换超时（超过 %d 秒）" % timeout)
    except OSError as exc:
        raise ExtractError("无法运行 ebook-convert：%s" % exc)

    # 部分旧版 calibre 在没有图形环境时需要 xvfb-run
    if process.returncode != 0 and not environment.get("DISPLAY"):
        xvfb = shutil.which("xvfb-run")
        if xvfb:
            try:
                os.remove(target)
            except OSError:
                pass
            try:
                process = _run([xvfb, "-a"] + command)
            except (subprocess.TimeoutExpired, OSError):
                pass

    if process.returncode != 0 or not os.path.exists(target):
        output = (process.stdout or b"").decode("utf-8", "replace")
        tail = output.strip().splitlines()[-6:]
        detail = " / ".join(line.strip() for line in tail if line.strip())
        raise ExtractError(
            "电子书转换失败，可能是文件损坏或带 DRM 保护。%s"
            % (("（%s）" % detail) if detail else "")
        )


def _htmlz_blocks(path, config):
    executable = _find_converter(config)
    if not executable:
        raise ExtractError(
            "缺少 ebook-convert，无法解析该格式。"
            "请在树莓派安装 calibre（sudo apt install calibre）。"
        )

    cache_dir = config.path(config.get("cache.dir"))
    os.makedirs(cache_dir, exist_ok=True)
    workdir = tempfile.mkdtemp(prefix="convert-", dir=cache_dir)
    target = os.path.join(workdir, "book.htmlz")
    try:
        source = path
        try:
            path.encode("utf-8")
        except UnicodeEncodeError:
            # 非 UTF-8 文件名（GBK 等）会让 calibre 打不开，
            # 复制到工作目录里用纯 ASCII 文件名再转换
            extension = os.path.splitext(path)[1]
            source = os.path.join(workdir, "input" + extension)
            shutil.copyfile(path, source)
        _run_converter(
            executable, source, target,
            int(config.get("cache.convert_timeout", 300)),
        )
        try:
            archive = zipfile.ZipFile(target)
        except (zipfile.BadZipFile, OSError) as exc:
            raise ExtractError("转换产物无法读取：%s" % exc)

        with archive:
            names = archive.namelist()
            index_name = None
            for candidate in ("index.html", "index.htm"):
                if candidate in names:
                    index_name = candidate
                    break
            if not index_name:
                html_names = [name for name in names if name.lower().endswith((".html", ".htm"))]
                if html_names:
                    html_names.sort(key=lambda name: archive.getinfo(name).file_size, reverse=True)
                    index_name = html_names[0]
            if not index_name:
                raise ExtractError("转换后没有生成可读的 HTML")
            markup = decode_bytes(archive.read(index_name))

            metadata_title = None
            if "metadata.opf" in names:
                try:
                    opf_root = ET.fromstring(archive.read("metadata.opf"))
                    for element in opf_root.iter():
                        if _local_name(element.tag) == "title" and element.text:
                            if element.text.strip():
                                metadata_title = normalize_text(element.text)
                                break
                except (KeyError, ET.ParseError):
                    pass

        blocks = html_to_blocks(markup)
        title = metadata_title or _html_title(markup)
        return title, blocks
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def _extract(path, config):
    extension = os.path.splitext(path)[1].lower()
    fallback = title_from_path(path)

    if extension == ".txt":
        with open(path, "rb") as handle:
            text = decode_bytes(handle.read())
        return fallback, _text_to_blocks(text)

    if extension in (".html", ".htm", ".xhtml"):
        with open(path, "rb") as handle:
            markup = decode_bytes(handle.read())
        return _html_title(markup) or fallback, html_to_blocks(markup)

    if extension == ".epub":
        try:
            title, blocks = _epub_blocks(path)
        except ExtractError:
            # 自己解析失败时，再给 calibre 一次机会（有些 EPUB 结构不规范）
            if _find_converter(config):
                title, blocks = _htmlz_blocks(path, config)
            else:
                raise
        if blocks:
            return title or fallback, blocks
        # 纯图片 EPUB 等，尝试 calibre
        if _find_converter(config):
            title, blocks = _htmlz_blocks(path, config)
            return title or fallback, blocks
        raise ExtractError("这本书没有可提取的文字（可能是漫画或扫描版）")

    # mobi / azw3 / pdf / rtf / docx ...
    return _htmlz_blocks(path, config)


def text_cache_path(cache_dir, bid):
    return os.path.join(cache_dir, "text", bid + ".json")


def read_text_cache(cache_dir, bid, path):
    cache_path = text_cache_path(cache_dir, bid)
    try:
        with open(cache_path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        stat = os.stat(path)
    except (OSError, ValueError):
        return None
    if data.get("version") != TEXT_CACHE_VERSION:
        return None
    if data.get("size") != stat.st_size:
        return None
    if abs(float(data.get("mtime") or 0) - stat.st_mtime) > 0.001:
        return None
    if not isinstance(data.get("blocks"), list) or not data["blocks"]:
        return None
    return data


def write_text_cache(cache_dir, bid, path, title, blocks):
    stat = os.stat(path)
    data = {
        "version": TEXT_CACHE_VERSION,
        "size": stat.st_size,
        "mtime": stat.st_mtime,
        "title": title,
        "blocks": blocks,
    }
    cache_path = text_cache_path(cache_dir, bid)
    os.makedirs(os.path.dirname(cache_path), exist_ok=True)
    temporary = "%s.tmp.%d.%d" % (cache_path, os.getpid(), threading.get_ident())
    try:
        with open(temporary, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, separators=(",", ":"))
        os.replace(temporary, cache_path)
    finally:
        if os.path.exists(temporary):
            try:
                os.remove(temporary)
            except OSError:
                pass
    return data


def get_text(book_path, cache_dir, config):
    """读取（或创建）一本书的文本缓存。"""
    bid = book_id(book_path)
    cached = read_text_cache(cache_dir, bid, book_path)
    if cached:
        return cached

    _, blocks = _extract(book_path, config)
    if not blocks:
        raise ExtractError("这本书没有可提取的文字（可能是漫画或扫描版）")
    # 书名使用原始文件名（含扩展名），不使用电子书内部元数据
    title = title_from_path(book_path)
    return write_text_cache(cache_dir, bid, book_path, title, blocks)
