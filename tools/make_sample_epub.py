# -*- coding: utf-8 -*-
"""生成 samples/示例书.epub，供本地开发测试 EPUB 解析。

用法：python tools/make_sample_epub.py
"""

import os
import zipfile

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(BASE, "samples", "示例书.epub")

TITLE = "示例电子书：慢慢读"
CHAPTERS = [
    ("第一章 打开一本书", [
        "这是一本用于测试 EPUB 解析的示例电子书。它的正文由几个 XHTML 文件组成，"
        "通过 OPF 文件里的 spine 顺序串联起来。阅读器会按照这个顺序提取文字。",
        "真正开始阅读之前，服务器需要先做一次文本提取。提取完成之后，结果会被缓存，"
        "之后再打开同一本书就不必重复劳动。",
    ]),
    ("第二章 一页有多长", [
        "分页是一个估算问题。屏幕大小、字体、行距、边距都会影响一页能放多少内容。"
        "在不运行 JavaScript 的前提下，服务器只能根据配置推测。",
        "推测得保守一些，页面底部就会留出空白；推测得激进一些，最后一行就可能被截断。"
        "对电子墨水设备来说，宁可多翻一页，也不要丢字。",
        "如果你觉得每页字数太少，可以调大配置文件里的 chars_per_line 和 lines_per_page；"
        "如果文字显示不全，就反过来调小它们。",
    ]),
    ("第三章 下一页", [
        "页面底部的两个按钮是这本书最重要的交互。它们只是普通的链接，"
        "分别指向上一页和下一页的地址。服务器在处理请求时顺便记下当前页码。",
        "所以，即使 Kindle 浏览器清空了缓存，或者你换了一台设备，"
        "只要还访问同一个服务器，打开这本书时仍然会回到上次的位置。",
    ]),
]


def esc(text):
    return (text.replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def main():
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with zipfile.ZipFile(OUT, "w") as archive:
        archive.writestr(
            "mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED,
        )
        archive.writestr(
            "META-INF/container.xml",
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<container version="1.0" '
            'xmlns="urn:oasis:names:tc:opendocument:xmlns:container">\n'
            '  <rootfiles>\n'
            '    <rootfile full-path="OEBPS/content.opf" '
            'media-type="application/oebps-package+xml"/>\n'
            '  </rootfiles>\n'
            '</container>\n',
        )

        manifest = []
        spine = []
        for index, (chapter_title, paragraphs) in enumerate(CHAPTERS, 1):
            filename = "ch%d.xhtml" % index
            body = ["<h2>%s</h2>" % esc(chapter_title)]
            for paragraph in paragraphs:
                body.append("<p>%s</p>" % esc(paragraph))
            archive.writestr(
                "OEBPS/" + filename,
                '<?xml version="1.0" encoding="UTF-8"?>\n'
                '<html xmlns="http://www.w3.org/1999/xhtml">\n'
                "<head><title>%s</title></head>\n<body>%s</body>\n</html>\n"
                % (esc(chapter_title), "\n".join(body)),
            )
            manifest.append(
                '    <item id="ch%d" href="%s" media-type="application/xhtml+xml"/>'
                % (index, filename)
            )
            spine.append('    <itemref idref="ch%d"/>' % index)

        opf = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<package xmlns="http://www.idpf.org/2007/opf" version="2.0" '
            'unique-identifier="bookid">\n'
            "  <metadata xmlns:dc=\"http://purl.org/dc/elements/1.1/\">\n"
            "    <dc:title>%s</dc:title>\n"
            "    <dc:language>zh-CN</dc:language>\n"
            "    <dc:identifier id=\"bookid\">sample-kindle-reading</dc:identifier>\n"
            "  </metadata>\n"
            "  <manifest>\n%s\n  </manifest>\n"
            "  <spine>\n%s\n  </spine>\n"
            "</package>\n"
        ) % (esc(TITLE), "\n".join(manifest), "\n".join(spine))
        archive.writestr("OEBPS/content.opf", opf)

    print("written:", OUT)


if __name__ == "__main__":
    main()
