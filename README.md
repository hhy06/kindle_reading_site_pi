# Kindle 在线阅读站

一个专门给 Kindle 自带浏览器使用的在线阅读服务：**服务端分页、无 JavaScript、极简 HTML**，阅读进度存在服务器上。

- 部署目标：树莓派（Python 3.7，calibre 已安装）
- 本机开发：Windows 11（Python 3.7+ 均可，本项目无第三方依赖）
- 默认端口：`8473`

## 功能

- 首页列出 `config.json` 中配置的多个书库根目录
- 像 `python -m http.server` 一样逐级浏览目录；文件和文件夹按最近修改时间排序，最新的在最上方
- 支持 `.txt`、`.epub`、`.html` 直接解析；`.mobi`、`.azw3`、`.azw`、`.prc`、`.pdf` 通过 calibre 的 `ebook-convert` 转文本
- 服务端按配置的字号/行距/每行字数分页，Kindle 端只显示一页文字
- 页面底部两个大按钮：**上一页 / 下一页**；点击屏幕左半边 / 右半边也可翻页（纯链接实现，无 JavaScript）
- 每本书一个阅读进度，不区分阅读终端；下次打开自动回到上次页码
- 首页提供“继续阅读”；书名直接使用原始文件名（含扩展名），与目录中看到的一致
- 自动识别章节标题（EPUB 的 h1/h2/h3、TXT 的“第 X 章”等），提供目录页
- 转换和分页结果缓存到本地，第二次打开同一本书几乎无需等待

## 目录结构

```
run.py                    入口
config.json               树莓派部署配置
config.dev.json           本机开发配置
app/config.py             配置加载
app/library.py            目录浏览、路径安全
app/extract.py            txt/epub 解析、calibre 转换、文本缓存
app/pages.py              服务端分页
app/store.py              SQLite 书籍索引与阅读进度
app/web.py                HTTP 服务与页面
samples/                  本地测试用书
deploy/                   树莓派 systemd 服务与部署脚本
data/                     运行时生成（缓存、进度库），不参与部署
```

## 本机运行

```powershell
python run.py --config config.dev.json
```

打开 <http://127.0.0.1:8473/>，可以看到 `samples/` 里的示例书。

本机没有安装 calibre 时，`.mobi` / `.azw3` / `.pdf` 会提示缺少 `ebook-convert`；`.txt` 和 `.epub` 不受影响。

## 配置说明

所有阅读排版都在 `config.json` 里，Kindle 页面不提供设置入口。

```json
{
  "server": { "host": "0.0.0.0", "port": 8473 },
  "roots": [
    { "name": "书库", "path": "/home/pi/Downloads/wsj/books" },
    { "name": "Calibre 书库", "path": "/home/pi/Calibre Library" }
  ],
  "reading": {
    "font_family": "serif",
    "font_size": 20,
    "line_height": 1.45,
    "chars_per_line": 26,
    "lines_per_page": 20,
    "page_slack": 0.86,
    "paragraph_indent": 2,
    "text_align": "justify",
    "background": "#ffffff",
    "foreground": "#111111"
  }
}
```

| 字段 | 说明 |
| --- | --- |
| `roots[].path` | 书库根目录，可写绝对路径；相对路径相对于 `config.json` 所在目录。目录不存在时自动忽略 |
| `library.extensions` | 列表里显示哪些后缀 |
| `reading.font_size` | 正文字号（px） |
| `reading.line_height` | 行高倍数 |
| `reading.chars_per_line` | 一行大约能放几个**汉字**（英文按半个字宽计算）。页面列宽会固定为 `font_size × chars_per_line`，所以服务端分页和浏览器换行基本一致 |
| `reading.lines_per_page` | 一页大约放几行 |
| `reading.page_slack` | 页面余量，`0.85`–`0.95` 比较稳妥；最后一行被截断就调小 |
| `reading.paragraph_indent` | 段首缩进（汉字宽度），设为 `0` 可关闭 |
| `cache.convert_timeout` | 单本书转换超时（秒） |
| `progress.recent_limit` | 首页“继续阅读”显示几条 |

页面列宽约为 `font_size × chars_per_line + 24` 像素。旧款 Kindle 的可视宽度通常在 600px 左右，建议这个值不要超过 600；如果出现左右横向滚动，优先减小 `font_size` 或 `chars_per_line`。

修改分页相关配置后，旧分页缓存会自动失效并重新分页；文本提取缓存和阅读进度保留。

如果 Kindle 上发现**一页的文字超出了屏幕**（底部按钮需要滚动才能看到），优先：
1. 调小 `lines_per_page`（例如 20）；
2. 调小 `page_slack`（例如 0.82）；
3. 调小 `font_size`（例如 19）。

反之，如果页面底部空白太多，就逐步调大 `lines_per_page`。

## 部署到树莓派

前提：本机已能免密 `ssh 192.168.1.99 -l pi`，树莓派上已安装 `calibre`（`ebook-convert` 可用）。

```powershell
powershell -ExecutionPolicy Bypass -File deploy\deploy.ps1
```

脚本会：

1. 把 `run.py`、`app/`、`config.json` 同步到 `/home/pi/software/kindle_reading`
2. 安装 `deploy/kindle-reading.service`，设置开机自启并（重新）启动
3. 保留远端的 `data/`（缓存和阅读进度不会被覆盖）

服务已注册为 systemd 服务 `kindle-reading`，并已 `enable` 开机自启；`Restart=always` 会在进程异常退出 3 秒后自动拉起。

常用命令：

```bash
ssh 192.168.1.99 -l pi
systemctl status kindle-reading          # 查看运行状态
sudo systemctl start kindle-reading      # 启动
sudo systemctl stop kindle-reading       # 停止
sudo systemctl restart kindle-reading    # 重启（改配置后使用）
systemctl is-enabled kindle-reading      # 查看是否开机自启（enabled）
sudo systemctl disable kindle-reading    # 取消开机自启
journalctl -u kindle-reading -f          # 实时日志
```

在 Kindle 浏览器打开：

```
http://192.168.1.99:8473/
```

建议把首页加入 Kindle 书签。局域网内没有登录验证，请不要把端口暴露到公网。

## 关于格式

- 目录里的 GBK 等非 UTF-8 文件名可以正常显示和打开；calibre 转换时会自动复制成临时 ASCII 文件名
- `.txt`：自动识别 UTF-8 / UTF-16 / GB18030 / Big5；没有空行时按“一行一段”处理
- `.epub`：标准库直接解析 spine；损坏的 EPUB 会再尝试 calibre
- `.mobi` / `.azw3` / `.azw` / `.prc` / `.pdf`：调用 `ebook-convert ... --disable-font-rescaling` 转成 htmlz 后提取文字
- **带 DRM 的书无法转换**，会在页面上提示
- 扫描版 PDF 没有文字层，提取为空；需要先 OCR
- PDF 转换可能较慢，这是有意放在较低优先级；普通小说优先用 epub/mobi/azw3

## 缓存与进度

| 路径 | 内容 |
| --- | --- |
| `data/cache/text/<id>.json` | 提取后的正文块，按文件大小和修改时间失效 |
| `data/cache/pages/<id>-<layout>.json(l)` | 分页结果，按排版参数失效 |
| `data/progress.db` | 书籍索引与每本书的阅读进度 |

删除 `data/` 即清空缓存和进度。替换书文件后，缓存会自动失效，进度仍按原书保留（页码会做范围修正）。

## 实现说明

- 后端仅使用 Python 标准库：`http.server`、`sqlite3`、`zipfile`、`html.parser`
- 页面 CSS 内联，没有外部字体、图片、脚本请求
- 服务端按字宽分页，页面通过普通链接翻页；进度在每次页面请求时写入 SQLite
- 首次打开 mobi/azw3/pdf 时会在后台转换，页面每 3 秒自动刷新，避免浏览器长时间等待
