# Kindle 在线阅读站

一个专门给 Kindle 自带浏览器使用的在线阅读服务：**服务端分页、极简 HTML、内联小脚本**，阅读进度存在服务器上。

- 部署目标：树莓派（Python 3.7，calibre 已安装）
- 本机开发：Windows 11（Python 3.7+ 均可，本项目无第三方依赖）
- 默认端口：`8473`

## 功能

- 首页列出 `config.json` 中配置的多个书库根目录
- 像 `python -m http.server` 一样逐级浏览目录；文件和文件夹按最近修改时间排序，最新的在最上方
- 支持 `.txt`、`.epub`、`.html` 直接解析；`.mobi`、`.azw3`、`.azw`、`.prc`、`.pdf` 通过 calibre 的 `ebook-convert` 转文本
- **屏幕自适应分页**：按浏览器视口宽高缩放字号/列宽，按可用高度计算每页行数，不再使用固定列宽
- **设备尺寸设置**：首页/阅读页的“屏幕尺寸/屏幕”入口可选择 Kindle 预设、输入自定义宽高，或自动检测当前浏览器视口；结果保存在 cookie `ks_screen` 里
- 首次访问时页面里的内联脚本会把 `window.innerWidth × window.innerHeight` 自动写入 cookie 并刷新一次，使排版直接匹配当前视口
- 如果实际视口比 cookie 记录的更小，阅读页会临时缩小字号/行距，保证一页内容和底部翻页按钮都能显示
- 页面底部两个大按钮：**上一页 / 下一页**；点击屏幕左半边 / 右半边也可翻页（纯链接实现）
- 每本书一个阅读进度，进度以全书字符偏移记录，换设备、换屏幕尺寸都会回到同一段内容（允许一页左右误差）
- 首页提供“继续阅读”；书名直接使用原始文件名（含扩展名），与目录中看到的一致
- 自动识别章节标题（EPUB 的 h1/h2/h3、TXT 的“第 X 章”等），提供目录页
- 转换和分页结果缓存到本地，第二次打开同一本书几乎无需等待

## 目录结构

```
run.py                    入口
config.json               树莓派部署配置
config.dev.json           本机开发配置
app/config.py             配置加载、按屏幕计算排版参数
app/library.py            目录浏览、路径安全
app/extract.py            txt/epub 解析、calibre 转换、文本缓存
app/pages.py              服务端分页
app/store.py              SQLite 书籍索引与阅读进度
app/web.py                HTTP 服务与页面
samples/                  本地测试用书
restart.sh                在树莓派上重启 kindle-reading 服务
deploy/                   树莓派 systemd 服务与部署脚本
data/                     运行时生成（缓存、进度库），不参与部署
```

## 本机运行

```powershell
python run.py --config config.dev.json
```

打开 <http://127.0.0.1:8473/>，可以看到 `samples/` 里的示例书。

冒烟测试（需要服务已启动）：

```powershell
python tools\smoke_test.py http://127.0.0.1:8473
```

本机没有安装 calibre 时，`.mobi` / `.azw3` / `.pdf` 会提示缺少 `ebook-convert`；`.txt` 和 `.epub` 不受影响。

## 配置说明

`config.json` 里保留基准排版参数，以及可选的设备预设：

```json
{
  "server": { "host": "0.0.0.0", "port": 8473 },
  "roots": [
    { "name": "书库", "path": "/home/pi/Downloads/wsj/books" },
    { "name": "Calibre 书库", "path": "/home/pi/Calibre Library" }
  ],
  "reading": {
    "font_family": "serif",
    "reference_width": 758,
    "font_size": 20,
    "line_height": 1.45,
    "chars_per_line": 26,
    "lines_per_page": 0,
    "page_slack": 0.94,
    "paragraph_indent": 2,
    "text_align": "justify",
    "background": "#ffffff",
    "foreground": "#111111"
  },
  "screen": {
    "cookie": "ks_screen",
    "default_width": 758,
    "default_height": 1024,
    "min_width": 240,
    "max_width": 4096,
    "min_height": 320,
    "max_height": 4096,
    "presets": [
      { "id": "kpw", "name": "Kindle Paperwhite（6 寸）", "width": 758, "height": 1024 },
      { "id": "kpw4", "name": "Kindle Paperwhite 4/5（300ppi）", "width": 1072, "height": 1448 },
      { "id": "oasis", "name": "Kindle Oasis（7 寸）", "width": 1264, "height": 1680 },
      { "id": "basic", "name": "Kindle 入门版", "width": 600, "height": 800 }
    ]
  }
}
```

| 字段 | 说明 |
| --- | --- |
| `roots[].path` | 书库根目录，可写绝对路径；相对路径相对于 `config.json` 所在目录。目录不存在时自动忽略 |
| `library.extensions` | 列表里显示哪些后缀 |
| `reading.reference_width` | 基准屏宽（对应 Paperwhite 的 758px）；其他屏幕按 `视口宽 / reference_width` 等比缩放字号和列宽（系数限制在 0.6–2.5） |
| `reading.font_size` | 基准正文字号（px），实际字号 = `round(font_size × 缩放系数)`，最小 12px |
| `reading.line_height` | 行高倍数 |
| `reading.chars_per_line` | 一行大约能放几个**汉字**（英文按半个字宽计算）。实际列宽固定为 `chars_per_line × 字号`，保证服务端分页和浏览器换行基本一致 |
| `reading.lines_per_page` | `0` 表示按视口高度自动计算；大于 0 时作为每页行数上限 |
| `reading.page_slack` | 页面余量，默认 `0.94`；留出余量防止最后一行被截掉，溢出时前端还会临时缩小字号 |
| `reading.paragraph_indent` | 段首缩进（汉字宽度），设为 `0` 可关闭 |
| `screen.default_width` / `default_height` | 没有 cookie 时的默认视口尺寸 |
| `screen.min_*` / `max_*` | 自定义尺寸允许的范围 |
| `screen.presets` | `/screen` 页面显示的预设设备列表，可自行增删 |
| `cache.convert_timeout` | 单本书转换超时（秒） |
| `progress.recent_limit` | 首页“继续阅读”显示几条 |

排版计算方式：

- 列宽 = `字号 × chars_per_line + 左右内边距`，页面水平居中；Paperwhite 和 Oasis 会保持相同的阅读比例，Oasis 自动使用更大的字号和更宽的列
- 每页行数 = `(视口高 - 上下内边距 - 底部导航高度) / (字号 × line_height)` 向下取整，再乘 `page_slack`
- 分页时每段按整行向上取整，避免小数余量累积后把最后几行挤出屏幕
- 修改分页相关配置后，旧分页缓存会自动失效并重新分页；文本提取缓存和阅读进度保留

### 在 Kindle 上调整屏幕尺寸

打开首页或阅读页底部的 **调整屏幕尺寸 / 屏幕**：

- 可以直接选择预设设备（Paperwhite、Kindle Paperwhite 4/5、Oasis、入门版）
- 也可以手动输入宽度和高度（浏览器视口 CSS 像素）
- 或者点 **自动检测本机视口**，使用浏览器当前的 `innerWidth × innerHeight`

尺寸保存在 cookie `ks_screen=宽x高` 中（有效期一年）。如果页面底部还是被截掉，通常说明实际视口比 cookie 记录的小：点自动检测，或把高度改小；阅读页内联脚本也会在检测到溢出时临时缩小字号/行距。如果页面下方空白太多，可以用自动检测确认尺寸是否正确，或适当调大 `page_slack`。

## 部署到树莓派

前提：本机与树莓派都能通过 SSH 访问 GitHub 仓库 `git@github.com:hhy06/kindle_reading_site_pi.git`，树莓派上已安装 `calibre`（`ebook-convert` 可用）。

Windows 与树莓派部署目录共用 GitHub 的 `master` 分支，生产 `config.json` 和 `restart.sh` 都在版本控制中；`data/` 被 `.gitignore` 忽略，拉取不会覆盖缓存和阅读进度。

在 Windows 修改后同步到树莓派：

```powershell
git add -A
git commit -m "说明改动"
git push origin master

ssh pi@192.168.1.99 "cd /home/pi/software/kindle_reading && git pull --ff-only origin master && ./restart.sh"
```

也可以使用一键部署脚本（要求本地和树莓派工作区都已提交且干净）：

```powershell
powershell -ExecutionPolicy Bypass -File deploy\deploy.ps1
```

脚本会先推送 `master` 到 GitHub，再让树莓派 `git pull --ff-only`，安装 `deploy/kindle-reading.service`、`enable` 并重启 `kindle-reading`；不再使用 `scp` 覆盖文件。

在树莓派修改后同步回 Windows：

```bash
cd /home/pi/software/kindle_reading
git add -A
git commit -m "说明改动"
git push origin master
```

然后在 Windows 执行 `git pull --ff-only origin master`。生产配置以 `config.json` 为准；本地开发用 `config.dev.json`，不要把开发配置推到 `config.json`。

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
| `data/cache/pages/<id>-<layout>.json(l)` | 某个屏幕排版下的分页结果，按排版参数失效；其中记录每页起始字符偏移 |
| `data/progress.db` | 书籍索引与每本书的阅读进度（页码、总页数、字符偏移、全书长度） |

删除 `data/` 即清空缓存和进度。替换书文件后，缓存会自动失效，进度仍按原书保留（页码会做范围修正）。

阅读进度以全书字符偏移为准：打开书时把保存的偏移映射到当前屏幕排版所在的页，因此 KPW 和 Oasis 之间切换不会丢失位置；旧版本只有页码的进度会按比例迁移一次。

## 实现说明

- 后端仅使用 Python 标准库：`http.server`、`sqlite3`、`zipfile`、`html.parser`
- 页面 CSS 和脚本全部内联，没有外部字体、图片、脚本请求
- 服务端按字宽和整数行分页，翻页通过普通链接完成；禁用 JavaScript 时仍可正常翻页和记录进度
- 阅读页内联脚本只做两件事：首次访问时检测视口写入 cookie；内容超过视口时临时缩小字号/行距。它不做前端分页
- 首次打开 mobi/azw3/pdf 时会在后台转换，页面每 3 秒自动刷新，避免浏览器长时间等待
