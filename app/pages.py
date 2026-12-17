# -*- coding: utf-8 -*-
"""服务端分页。

Kindle 浏览器性能差，阅读页不做任何 JS 分页；这里按“字宽”估算，
把文本切成适合一屏的若干页。所有排版参数来自 config.json。
"""

import unicodedata


_PUNCTUATION = u"。！？；，、：,.!?;:…—"


def is_wide(char):
    return unicodedata.east_asian_width(char) in ("W", "F")


def text_width(text):
    total = 0
    for char in text:
        total += 2 if is_wide(char) else 1
    return total


def split_text(text, max_units):
    """在 max_units 个字宽以内切一段，返回 (chunk, rest)。"""
    max_units = max(2, int(max_units))
    width = 0
    cut = 0
    for index, char in enumerate(text):
        units = 2 if is_wide(char) else 1
        if width + units > max_units:
            break
        width += units
        cut = index + 1

    if cut <= 0:
        return "", text

    if cut < len(text):
        previous = text[cut - 1]
        following = text[cut]
        if (previous.isalnum() and following.isalnum()
                and not is_wide(previous) and not is_wide(following)):
            # 英文单词尽量整词换行
            space = text.rfind(" ", max(0, cut - 24), cut)
            if space > 0:
                cut = space + 1
        else:
            # 中文尽量在标点后换行
            best = cut
            start = max(0, cut - 20)
            for index in range(cut, start, -1):
                if text[index - 1] in _PUNCTUATION:
                    best = index
                    break
            cut = best

    chunk = text[:cut].rstrip()
    rest = text[cut:].lstrip()
    if not chunk and rest:
        chunk = rest[:1]
        rest = rest[1:]
    return chunk, rest


def _text_lines(text, line_units):
    """按字宽估算文本占几行；整段向上取整，避免零碎余量累积成溢出。"""
    width = text_width(text)
    if width <= 0:
        return 0
    return max(1, int((width + line_units - 1) // line_units))


def paginate(blocks, options):
    """把文本块切成分页。

    返回 (pages, toc, page_starts, length)。pages 中每一项是一页的块列表：
    {"h": 标题级别(0=正文), "x": 文本, "c": 1 表示续段}
    page_starts 是每页第一段在全书中的字符偏移，用于跨设备定位进度。
    """
    chars_per_line = max(6, int(options.get("chars_per_line") or 24))
    lines_per_page = max(6, int(options.get("lines_per_page") or 26))
    page_slack = float(options.get("page_slack") or 0.9)
    page_slack = min(1.0, max(0.5, page_slack))
    indent = max(0, int(options.get("paragraph_indent") or 0))

    line_units = chars_per_line * 2
    # 按整数行分页，防止每段的小数余量累计后把最后几行挤出屏幕
    page_lines = max(4, int(lines_per_page * page_slack))
    paragraph_gap = 0.45
    heading_gap = 1.0
    indent_units = indent * 2

    pages = []
    current = []
    used_lines = 0.0
    toc = []
    starts = []
    current_start = 0
    source_pos = 0

    def finish_page():
        nonlocal current, used_lines, current_start
        if current:
            pages.append(current)
            starts.append(current_start)
            current = []
            used_lines = 0.0
            current_start = 0

    def add_block(level, text, continuation, gap, start):
        nonlocal used_lines, current_start
        if not current:
            current_start = start
        current.append({
            "h": level,
            "x": text,
            "c": 1 if continuation else 0,
        })
        used_lines += gap + _text_lines(text, line_units)

    for block in blocks:
        text = (block.get("x") or "").strip()
        if not text:
            continue
        level = int(block.get("h") or 0)
        block_start = source_pos
        source_pos += len(text) + 1
        gap = heading_gap if level else paragraph_gap
        needed = _text_lines(text, line_units) + gap
        remaining = page_lines - used_lines

        # 标题不拆分；页面底部放不下就另起一页
        if level:
            if current and needed > remaining:
                finish_page()
            elif current and remaining < 3.0:
                finish_page()
            toc.append({"title": text, "page": len(pages) + 1})
            add_block(level, text, False, gap, block_start)
            continue

        # 整段放得下（包括正常情况下新起一页）
        if needed <= remaining + 0.001:
            add_block(0, text, False, gap, block_start)
            continue

        # 放不下：尽量填满当前页，把段落切开跨页继续
        rest = text
        rest_start = block_start
        first = True
        while rest:
            available = page_lines - used_lines
            gap_now = gap if first else 0.0
            if available < gap_now + 1.0:
                finish_page()
                available = page_lines
                gap_now = gap if first else 0.0

            capacity_lines = int(available - gap_now)
            capacity_units = capacity_lines * line_units
            if first and indent_units:
                capacity_units -= indent_units
            if capacity_units < line_units * 0.6:
                if current:
                    finish_page()
                    continue
                # 页面很矮或缩进异常时至少给一行，避免死循环
                capacity_units = line_units

            if text_width(rest) <= capacity_units:
                add_block(0, rest, not first, gap_now, rest_start)
                rest = ""
                break

            chunk, new_rest = split_text(rest, capacity_units)
            if not chunk:
                chunk, new_rest = rest, ""
            add_block(0, chunk, not first, gap_now, rest_start)
            consumed = len(rest) - len(new_rest)
            if consumed <= 0:
                consumed = len(chunk)
            rest_start += consumed
            rest = new_rest
            first = False
            if rest:
                finish_page()

    finish_page()
    if not pages:
        pages.append([])
        starts.append(0)
    return pages, toc, starts, source_pos
