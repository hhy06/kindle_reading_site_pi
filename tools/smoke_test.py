# -*- coding: utf-8 -*-
"""对运行中的站点做一轮冒烟测试。

用法：python tools/smoke_test.py http://127.0.0.1:8473
"""

import html
import http.client
import re
import sys
import urllib.error
import urllib.parse
import urllib.request


BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8473").rstrip("/")


def get(path, cookie=None):
    url = path if path.startswith("http") else BASE + path
    headers = {"Cookie": cookie} if cookie else {}
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.status, response.geturl(), response.read().decode("utf-8")


def request_no_redirect(path):
    """返回 (status, headers) 而不自动跟随 302。"""
    parsed = urllib.parse.urlparse(BASE)
    connection = http.client.HTTPConnection(
        parsed.hostname, parsed.port or 80, timeout=30,
    )
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        response.read()
        return response.status, response.getheaders()
    finally:
        connection.close()


def header_value(headers, name):
    wanted = name.lower()
    for key, value in headers:
        if key.lower() == wanted:
            return value
    return ""


def hrefs(body):
    return [html.unescape(value) for value in re.findall(r'href="([^"]+)"', body)]


def check(condition, message):
    if not condition:
        raise AssertionError(message)
    print("ok -", message)


def find_next_link(body):
    for href in hrefs(body):
        if href.startswith("/read?") and "page=2" in href:
            return href
    return None


def main():
    status, _, body = get("/")
    check(status == 200, "首页可访问")
    check("示例书库" in body, "首页显示书库")
    check('href="/screen' in body, "首页有屏幕尺寸入口")
    check("<script" in body.lower(), "页面含内联视口检测脚本")
    check(not re.search(r"<script[^>]+src=", body, re.I), "没有外部脚本")

    status, _, body = get("/browse?root=0")
    check("读书示例.txt" in body, "目录显示 txt")
    check("示例书.epub" in body, "目录显示 epub")

    # 屏幕尺寸页面与 cookie
    status, _, body = get("/screen")
    check(status == 200 and "Kindle Oasis" in body, "屏幕尺寸页显示预设设备")
    check('action="/screen"' in body, "屏幕尺寸页有自定义输入表单")
    check("自动检测" in body, "屏幕尺寸页有自动检测按钮")

    status, headers = request_no_redirect(
        "/screen?" + urllib.parse.urlencode({"preset": "oasis", "back": "/browse?root=0"}),
    )
    check(status == 302, "选择预设后跳转")
    check("ks_screen=1264x1680" in header_value(headers, "Set-Cookie"),
          "预设尺寸写入 cookie")
    check(header_value(headers, "Location") == "/browse?root=0",
          "保存尺寸后返回原页面")

    status, headers = request_no_redirect(
        "/screen?" + urllib.parse.urlencode({"w": 900, "h": 1200, "back": "/"}),
    )
    check(status == 302 and "ks_screen=900x1200" in header_value(headers, "Set-Cookie"),
          "自定义尺寸写入 cookie")

    status, _, body = get("/screen?" + urllib.parse.urlencode({"w": 10, "h": 10}))
    check(status == 200 and "尺寸超出范围" in body, "非法尺寸给出明确提示")

    # TXT 打开 + 翻页 + 进度
    open_url = "/open?" + urllib.parse.urlencode({"root": 0, "path": "读书示例.txt"})
    status, final_url, body = get(open_url)
    book_id = urllib.parse.parse_qs(urllib.parse.urlparse(final_url).query)["book"][0]

    # 进度可能来自上一次测试，这里显式从第 1 页开始
    status, _, body = get("/read?" + urllib.parse.urlencode({"book": book_id, "page": 1}))
    check(status == 200 and "第 1 /" in body, "打开 txt 进入第 1 页")
    check("FIT_PAGE = true" in body, "阅读页启用溢出时临时缩小字号")
    check(not re.search(r"<script[^>]+src=", body, re.I), "阅读页脚本为内联")
    check("max-width: 544px" in body and "font-size: 20px" in body,
          "默认 Paperwhite 尺寸使用 20px 字号与 544px 列宽")
    check(
        'class="tap prev"' not in body and 'class="tap next"' in body,
        "第一页只有右半屏下一页热区",
    )

    match = re.search(r"第 1 / (\d+) 页", body)
    check(bool(match), "显示页码")
    total = int(match.group(1))
    check(total > 1, "txt 被分成多页")

    next_link = find_next_link(body)
    check(bool(next_link), "存在下一页链接")
    status, _, body2 = get(next_link)
    check("第 2 /" in body2, "翻到第 2 页")
    check(
        'class="tap prev"' in body2 and 'class="tap next"' in body2,
        "左右半屏翻页热区存在",
    )

    status, _, body3 = get("/read?" + urllib.parse.urlencode({"book": book_id}))
    check("第 2 /" in body3, "重新打开回到第 2 页（进度已保存）")

    status, _, home = get("/")
    check(('href="/read?book=%s"' % book_id) in home,
          "首页继续阅读链接不带旧排版页码")

    # 换屏幕尺寸：排版随屏幕变化，进度按字符偏移保留
    status, _, oasis = get(
        "/read?" + urllib.parse.urlencode({"book": book_id}),
        cookie="ks_screen=1264x1680",
    )
    check(status == 200, "Oasis 尺寸可打开阅读页")
    check("font-size: 33px" in oasis and "max-width: 898px" in oasis,
          "Oasis 尺寸放大字号和列宽")
    check("第 2 /" in oasis, "换到 Oasis 尺寸后进度保持")

    status, _, small = get(
        "/read?" + urllib.parse.urlencode({"book": book_id}),
        cookie="ks_screen=600x800",
    )
    check(status == 200 and "font-size: 16px" in small,
          "小屏尺寸按宽度缩小字号")
    check("第 2 /" in small, "换到小屏尺寸后进度保持")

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
