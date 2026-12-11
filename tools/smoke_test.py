# -*- coding: utf-8 -*-
"""对运行中的站点做一轮冒烟测试。

用法：python tools/smoke_test.py http://127.0.0.1:8473
"""

import html
import re
import sys
import urllib.error
import urllib.parse
import urllib.request


BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8473").rstrip("/")


def get(path):
    url = path if path.startswith("http") else BASE + path
    with urllib.request.urlopen(url, timeout=30) as response:
        return response.status, response.geturl(), response.read().decode("utf-8")


def hrefs(body):
    return [html.unescape(value) for value in re.findall(r'href="([^"]+)"', body)]


def check(condition, message):
    if not condition:
        raise AssertionError(message)
    print("ok -", message)


def find_read_url(body):
    for href in hrefs(body):
        if href.startswith("/read?"):
            return href
    return None


def main():
    status, _, body = get("/")
    check(status == 200, "首页可访问")
    check("示例书库" in body, "首页显示书库")

    status, _, body = get("/browse?root=0")
    check("读书示例.txt" in body, "目录显示 txt")
    check("示例书.epub" in body, "目录显示 epub")

    # TXT 打开 + 翻页 + 进度
    open_url = "/open?" + urllib.parse.urlencode({"root": 0, "path": "读书示例.txt"})
    status, final_url, body = get(open_url)
    book_id = urllib.parse.parse_qs(urllib.parse.urlparse(final_url).query)["book"][0]

    # 进度可能来自上一次测试，这里显式从第 1 页开始
    status, _, body = get("/read?" + urllib.parse.urlencode({"book": book_id, "page": 1}))
    check(status == 200 and "第 1 /" in body, "打开 txt 进入第 1 页")
    check("<script" not in body.lower(), "阅读页没有 JavaScript")
    check(
        'class="tap prev"' not in body and 'class="tap next"' in body,
        "第一页只有右半屏下一页热区",
    )

    match = re.search(r"第 1 / (\d+) 页", body)
    check(bool(match), "显示页码")
    total = int(match.group(1))
    check(total > 1, "txt 被分成多页")

    next_link = None
    for href in hrefs(body):
        if href.startswith("/read?") and "page=2" in href:
            next_link = href
            break
    check(bool(next_link), "存在下一页链接")
    status, _, body2 = get(next_link)
    check("第 2 /" in body2, "翻到第 2 页")
    check(
        'class="tap prev"' in body2 and 'class="tap next"' in body2,
        "左右半屏翻页热区存在",
    )

    status, _, body3 = get("/read?" + urllib.parse.urlencode({"book": book_id}))
    check("第 2 /" in body3, "重新打开回到第 2 页（进度已保存）")

    # EPUB
    open_url = "/open?" + urllib.parse.urlencode({"root": 0, "path": "示例书.epub"})
    status, final_url, body = get(open_url)
    check(status == 200, "打开 epub")
    check("示例书.epub" in body, "epub 标题使用原始文件名")
    check("第一章" in body or "第二章" in body, "epub 正文可读")
    check("目录" in body, "epub 有目录入口")

    # 路径穿越
    try:
        get("/browse?" + urllib.parse.urlencode({"root": 0, "path": "../../etc"}))
        raise AssertionError("路径穿越没有被拒绝")
    except urllib.error.HTTPError as exc:
        check(exc.code in (400, 404), "路径穿越被拒绝")

    print("\n全部通过")


if __name__ == "__main__":
    main()
