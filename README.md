# img-stitch-pdf

把多张**图片**和/或多个 **PDF** 导出为**可读的多页 PDF**（桌面工具：Python + tkinter）。

> 默认行为是按列表顺序组成多页 PDF：**一图一页**；PDF 文件贡献其全部页并直接合并（**不重新栅格化**）。不会把图片拼成一张巨图，因此导出几十上百张图时不会因超大 RGB 画布而卡死 / OOM。

## 功能

- 多选添加图片；**添加 PDF…** 多选 PDF；列表展示（标注 `[图]` / `[PDF]`），可调顺序
- **标签页界面**：顶部 7 个标签页 ——「图片转 PDF」（添加 / 列表或缩略图 / 排序 / 导出）、「OCR 翻译」、「视频下载」（含 Cookies 管理与 TS 转 MP4）、「图集下载」、「视频压缩」、「视频翻译」、「小说朗读」；右上角「⚙ 设定」只放全局设置（默认导出文件夹、Cookies 文件夹、小说朗读的 TTS 根目录与输出目录、浅色/深色主题、字号、桌面快捷方式）。统一 clam 主题 + Microsoft YaHei UI 字体，主要操作按钮高亮，底部状态栏显示当前状态和后台任务。各标签页的任务在切换标签后继续运行（标签名后出现 ●），关闭窗口时若仍有任务会先确认。记住上次的标签页和窗口大小（`config.json` 的 `ui_last_tab` / `ui_geometry` / `ui_zoomed`）
- **视图切换**：「列表」与「缩略图」；缩略图网格显示序号与文件名，支持多选后移除 / 移到第…位；缩略图懒加载并缓存
- **添加文件夹…**：收集常见图片（jpg/jpeg/png/webp/bmp/tif/tiff；默认跳过 gif）以及 **`.pdf`**，按相对路径**自然排序**；勾选 **「包含子文件夹」**（默认开，写入 `config.json` 的 `include_subfolders`）则递归子目录，取消则仅顶层
- **拖放添加（Windows）**：将图片、PDF 或文件夹拖到「文件列表」即可加入；文件夹是否递归子目录跟随「包含子文件夹」勾选
- 上移 / 下移调整顺序；或选中后在输入框填目标位置点「移到第…位」（支持多选）；双击列表项也可设序号。可移除、清空
- **生成 PDF…**：列表顺序 = 页序；仅图片走 `img2pdf`；仅 PDF / 混合用 `pypdf` 合并页（图片先转临时 PDF 再合并）
- **默认导出目录**：全局设置（`%APPDATA%/img-stitch-pdf/config.json` 的 `output_dir`）；首次启动自动创建并使用 `文档/PDF导出`；「图片转 PDF」标签页右侧「更改…」或「⚙ 设定」可更改；保存对话框以该目录为 `initialdir`；勾选「直接导出到默认文件夹」则免对话框直接保存
- 尽量保留原图像素：JPEG 经 `img2pdf` **原样嵌入**；PNG 等走无损路径；PDF 页不重新栅格化
- 默认 PDF 文件名：来自文件夹时用**文件夹名**；否则同源目录名 / **首文件 stem** / `merge.pdf`
- **创建桌面快捷方式**（Windows `.lnk`：`pythonw.exe` + `main.py`，工作目录=项目目录）
- 导出在**后台线程**进行，界面可继续操作；状态栏显示进度（如 `3/98`）；导出中禁用「生成 PDF」按钮
- **本地翻译后导出**：勾选或点「本地翻译后导出」→ 对列表中的图片做 **EN→ZH**（PaddleOCR（默认）/ EasyOCR 回退 + Ollama / Argos）。每张图：OCR 阅读顺序后把**全部英文拼成一段**，**只翻译一次**，在原图**下方追加**那一条中文译文条带（自动换行、CJK 字体）；写入 `translated_zh/*_zh`（**不覆盖原图**），再导出多页 PDF（跳过 PDF / GIF）。界面提供 **Ollama 模型下拉框**（`ollama list`），选择写入 `config.json` 的 `ollama_model`。
- **OCR 文本导出 / 本地翻译 / 译文导入**：点「导出英文OCR文本」对列表图片做 OCR，生成带机器稳定键 `===PAGE NNN===` 的 UTF-8 `.txt`（含 `path:` 行）；可点「本地翻译OCR文本」（Ollama 按页）或外部译成中文后点「导入译文并生成图/PDF」，按页序号映射回列表，在原图下方追加中文译文条写入 `translated_zh/`，可选再导出 PDF。Ollama 本地翻译路径保持不变。
- **下载视频（yt-dlp）**：「视频下载」标签页（也可把 `.ts` 拖进来转成 MP4）
- **下载图集（gallery-dl）**：「图集下载」标签页：粘贴 E-Hentai / ExHentai 等图集链接；未登录多为预览 webp，可勾选边下边转 jpg；原图需导入对应网站 Cookies（与视频下载共用 `cookies/`）
- **视频压缩（ffmpeg NVENC）**：「视频压缩」标签页（可把视频或文件夹直接拖进来）：用显卡 H.265 / AV1 把大体积成片（如 Topaz 4K 导出）压到视觉无损的大小，保持分辨率和帧率，输出 `原名_压缩.mp4`
- **视频翻译（videocaptioner + ffmpeg）**：「视频翻译」标签页（可把视频或文件夹直接拖进来）：剪映免费语音识别 + Google 翻译，把字幕硬烧进画面，输出 `原文件名_字幕版.<原扩展名>` 到源文件同目录（可选同时保留 .srt）；无需 API Key
- **小说朗读（Qwen + CosyVoice2）**：「小说朗读」标签页：粘贴或导入 / 拖入 txt，用本地 Ollama（默认 `qwen2.5:14b`，独立配置 `novel_tts_ollama_model`，与 OCR 翻译的 `ollama_model` 互不影响）分析角色，按「」/『』规则和村民声线轮换做后处理，可改角色→声线后再用独立 CosyVoice2 环境合成 mp3（可选 wav），支持进度、取消和续跑
- 底部状态栏提示进度与结果

## 环境要求

- Python 3.9+（推荐 3.10+）
- Windows / macOS / Linux（需可用的 tkinter）

## 安装

在项目目录下执行：

```bash
pip install -r requirements.txt
```

依赖：

- `pillow` — 非 JPEG / 特殊 PNG 的转换；翻译叠字
- `img2pdf` — 多页 PDF 写入（JPEG 原样嵌入等）
- `pypdf` — PDF 页合并（不重新栅格化）
- `paddlepaddle` + `paddleocr` — 默认本地 OCR（英文；**首次运行下载模型**；Windows 用官方 CPU 索引安装 paddlepaddle）
- `easyocr` — OCR 回退（Paddle 失败或 `ocr_engine=easyocr` 时）
- `argostranslate` — 本地机器翻译 en→zh（**首次运行下载语言包**）
- **Ollama**（推荐本地 MT）：安装 https://ollama.com ，执行 `ollama serve`，并 `ollama pull qwen2.5:14b`（内存 ≥ 约 16GB；内存较低时用 `qwen2.5:7b` / `qwen2.5:3b`）。GUI **模型下拉框**列出 `ollama list` 结果，默认优先 `qwen2.5:14b`（若已安装），选择持久化到 `config.json` 的 `ollama_model`；也可用环境变量 `IMG_STITCH_OLLAMA_MODEL` / `IMG_STITCH_OLLAMA_HOST` 覆盖。

> 默认 OCR 为 **PaddleOCR（EN）**；失败时自动回退 EasyOCR。Windows 安装 paddlepaddle CPU：
> `python -m pip install paddlepaddle -i https://www.paddlepaddle.org.cn/packages/stable/cpu/`
> （应用 `ensure_deps` 也会自动按该索引安装。）若 Ollama 未运行则自动回退 Argos；若 Argos 也失败，可再 `pip install deep-translator` 作为**联网**后备（非默认）。
>
> 中文字体：自动查找 `msyh.ttc` / `simhei.ttf` 等；也可设环境变量 `IMG_STITCH_CJK_FONT` 指向字体文件。

可选：使用虚拟环境

```bash
python -m venv .venv
# Windows
.venv\Scripts\activate
# macOS / Linux
source .venv/bin/activate
pip install -r requirements.txt
```

开发 / 运行测试：

```bash
pip install -r requirements-dev.txt
pytest
```

## 启动

```bash
python main.py
```

### 桌面快捷方式（Windows）

任选其一：

1. **应用内**：打开程序后点「创建桌面快捷方式」
2. **脚本**：在项目目录执行

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\create_desktop_shortcut.ps1
```

快捷方式默认创建在当前用户桌面。若桌面上已有指向本应用的快捷方式（例如已改名为 `PDF.lnk`），会就地更新说明和图标，**不改文件名**；否则新建 `PDF工具箱.lnk`。

- 目标：`pythonw.exe`
- 参数：项目下的 `main.py`（带引号）
- 起始位置：项目目录
- 说明：`图片转 PDF 工具箱`（用 Unicode 码点写入，避免 PowerShell 5.1 把 UTF-8 当 GBK 读而乱码）
- 图标：`assets/app.ico`

双击快捷方式即可无控制台窗口启动。

## 使用说明

1. 点「添加图片…」多选图片，或「添加 PDF…」多选 PDF，或「添加文件夹…」一次加载文件夹（含 PDF，自然排序；可用「包含子文件夹」控制是否递归）
2. 用「上移 / 下移」或「移到第…位」调整页序，必要时「移除选中」「清空列表」；可在「列表 / 缩略图」之间切换查看
3. （可选）在「图片转 PDF」标签页右侧点「更改…」（或「⚙ 设定」）更改全局导出目录；状态栏/标签显示当前路径
4. 点「生成 PDF…」：保存对话框打开在默认导出目录，预填文件名（文件夹名 / 首文件名 / `merge.pdf`）；也可勾选「直接导出到默认文件夹」跳过对话框
5. 等待状态栏进度（如 `正在导出 3/98…`）；完成后弹出提示（页数为实际 PDF 页数）
6. 打开 PDF 即可按页阅读：图片各占一页，原 PDF 的页按列表顺序插入

### 本地翻译后导出

1. 列表中加入英文截图 / 图片（可混有 PDF，翻译时会跳过 PDF 并提示）
2. （可选）在 **Ollama 模型** 下拉框中选择本地模型（列表来自 `ollama list` / API tags）；默认若已安装则选 `qwen2.5:14b`，选择会写入 `%APPDATA%/img-stitch-pdf/config.json` 的 `ollama_model`
3. 勾选「本地翻译后导出」，再点「生成 PDF…」；或直接点「本地翻译后导出…」
4. 状态栏会显示翻译进度；**首次会准备 EasyOCR 与 Ollama/Argos**（Ollama 需事先 `ollama pull`；Argos 会下载语言包）
5. 每张图：OCR 阅读顺序 → 全部英文空格拼成**一段** → **一次**机器翻译 → 原图下方一条中文译文；输出为 `translated_zh/原名_zh.扩展名`，再导出多页 PDF



### 导出英文 OCR / 本地翻译 / 导入译文

适合用本地 Ollama 或外部翻译（人工、其它 MT）而仍要 `translated_zh/` 图或 PDF 的流程：

1. 列表顺序与最终页序一致后，点 **「导出英文OCR文本」**，保存 UTF-8 `.txt`
2. 文本格式（请保留标记；只改英文正文为中文）：

```text
===PAGE 001===
path: relative/or/basename.jpg

english text from OCR...

===PAGE 002===
path: another.png

more english...
```

3. 可选：点 **「本地翻译OCR文本」**（使用当前 Ollama 模型，按页翻译并保留 ===PAGE NNN=== 键）保存中文 TXT；也可外部翻译。
4. 点 **「导入译文并生成图/PDF」** 选择中文 TXT
5. 按 `===PAGE NNN===` 的页序号映射到当前列表中第 N 张可处理图片，写入 `translated_zh/`；可选择是否再导出多页 PDF

映射键是**页序号**（不是文件名）。导出与导入时列表顺序须一致。

命令行单独试一张图：

```bash
python translate_local.py path\to\image.jpg
```


## 下载视频（yt-dlp）

切换到 **视频下载** 标签页（与 PDF 功能互不影响，可同时使用；切到别的标签页下载也会继续）：

1. 打开时若剪贴板里是 http(s) 链接会自动填入；也可点 **粘贴**。可一次粘贴多个链接（每行一个），会按顺序逐个下载
2. **保存到**：默认 `%USERPROFILE%\Downloads`；**选择文件夹…** 修改后写入 `config.json` 的 `video_download_dir`；**打开文件夹** 用资源管理器打开
3. **只下载单个视频（--no-playlist）** 默认勾选；**浏览器 Cookies**（无 / chrome / edge / firefox）用于需要登录的网站（`--cookies-from-browser`）
   - **Cookies 文件（按网站保存）**：列表显示已存的网站、更新时间（文件修改时间）与 Cookie 条数。点 **导入…** 选浏览器扩展导出的 `cookies.txt`（Netscape 格式）：校验后按文件里的 Cookie 域名**自动识别网站**（去掉开头 `.`、`#HttpOnly_`、`www.`；别名 `twitter.com`→`x.com`，`youtu.be` / `m.youtube.com` / `music.youtube.com`→`youtube.com` 等；常见视频网站优先，所以 YouTube 导出里混入的 `google.com` 不会抢走网站名；否则取出现最多的主域名，`co.jp` / `co.uk` 等保留三段），**移入** `<程序目录>\cookies\<网站>.txt`（如 `x.com.txt`、`youtube.com.txt`；临时文件 + `os.replace` 原子写入，再删除原文件；原文件被占用时保留已存副本并给出中文警告）。同一网站再次导入只覆盖该网站的旧文件，其它网站不动。**删除所选** 只删除选中网站的文件
   - **获取 Cookies（内置，推荐，无需浏览器扩展）**：选择网站（YouTube / X / 其他 URL）。本功能**始终使用 Microsoft Edge**，并使用**工具专用 Edge 配置** `<工具目录>\browser_profile_edge\`（已 gitignore），与你平时的浏览器完全隔离，不读取、不关闭你自己的浏览器。分两步：
     1. **打开 Edge 登录…**：以**普通 Edge 窗口**启动（只带 `--user-data-dir=<专用配置> --no-first-run --no-default-browser-check <网址>`，没有调试端口、没有 headless、此步不连接 CDP，所以登录页能正常工作）。在弹出的 Edge 里自己登录（需要的话完成年龄验证），然后**关闭该窗口**。
     2. **导出 Cookies**：先检查是否还有命令行含专用配置路径的 Edge 进程（`Get-CimInstance Win32_Process`；有则提示你关闭那个窗口，绝不结束你平时的 Edge），然后无界面（`--headless=new --remote-debugging-port=0`）启动同一配置、打开网站、`Storage.getCookies`，按域名过滤（YouTube = `youtube.com` + `google.com`；X = `x.com` + `twitter.com`）写成 Netscape 格式原子保存为 `cookies\<网站>.txt`，再 `Browser.close` 并确认该进程退出。**直接刷新** 做同样的事（YouTube 会轮换 Cookies，下载前刷新一次即可）。未检测到登录 Cookie（YouTube `SAPISID`/`LOGIN_INFO`，X `auth_token`）时**不保存**（已有文件保持不变）。Cookie 值从不写入日志
   - 命令行：`python get_cookies.py login youtube`（打开普通 Edge 窗口，登录后关闭）→ `python get_cookies.py export youtube`（无界面导出；`--allow-anonymous` 强制保存）；也可用 `x` 或网址。
   - 为什么不用浏览器 Cookies / 直接读数据库：Chrome/Edge 运行时数据库被锁，且 v127 起 App-Bound 加密导致 `Could not copy Chrome cookie database` / DPAPI 错误；Chrome 136+ 禁止在默认配置上开调试端口；且 Google 拒绝在工具启动的 Chrome 窗口登录，所以始终用独立的 Edge 专用配置（`browser_profile_edge`）
   - **下载时按链接网站自动使用对应 Cookies**：每个链接按域名（同样的别名规则）找 `cookies\<网站>.txt`，有则传 `--cookies <整理后的临时副本>`；没有则用「浏览器 Cookies」设置（若已选）；都没有则不带 Cookies。X 与 YouTube 混合的队列会逐个链接选择。日志只写用了哪个网站的 Cookies，不写 Cookie 值
   - 错误提示：文件只有文件头注释、没有任何 Cookie 行时提示「这个 Cookies 文件是空的（只有文件头，没有任何 Cookie）。请在已登录该网站的页面上重新导出。」（通常是在未登录状态下导出）；有内容但没有 7 列 Tab 分隔行时提示格式不对
   - `cookies/` 与 `*cookies*.txt` 已写入 `.gitignore`，cookies（=登录凭据）**永远不会被提交**
   - 迁移：旧版的单个 `cookies\cookies.txt` 会在打开「下载视频」时按内容识别网站并改名为 `cookies\<网站>.txt`，并从 `config.json` 删除旧的 `video_cookies_file`。不再自动从 `Downloads` 导入文件
   - 扩展导出的文件常有格式问题（如 `.x.com\tFALSE\t/…`：域名以 `.` 开头但第 2 列是 `FALSE`），yt-dlp 会报 `invalid Netscape format cookies file`。程序每次下载前会在 `%TEMP%` 写一份**整理后的临时副本**（补 `# Netscape HTTP Cookie File` 头；只保留 7 列 Tab 分隔的行，含 `#HttpOnly_` 行；第 2 列按域名是否以 `.` 开头改为 `TRUE`/`FALSE`；兼容 UTF-8 BOM 与 CRLF），传给 yt-dlp，运行结束即删除；已存的 cookies 文件不改动，日志不打印 cookie 值
   - 日志出现 `No video could be found`（且未设置 Cookies）时会提示：该推文可能需要登录，请「导入…」该网站的 Cookies 文件；Chrome/Edge 的 `--cookies-from-browser` 报 `Could not copy Chrome cookie database` 时会提示先完全关闭浏览器，或改用 Cookies 文件
   - **YouTube JS 挑战**：YouTube 要求用 JS 运行时求解 n/sig 挑战。YouTube 链接自动加 `--remote-components ejs:github`（常量 `YOUTUBE_REMOTE_COMPONENTS`），允许 yt-dlp 拉取求解脚本；需要安装 **deno**（`winget install DenoLand.Deno`）。启动时检测 deno（PATH 或 WinGet 安装目录），不在 PATH 时自动传 `--js-runtimes deno:<路径>`，找不到则在日志提示安装命令
   - YouTube 日志提示：`age-restricted` + `age-verification` → 账号需在 YouTube 完成年龄验证，或 Cookies 未登录/已失效，建议用无痕窗口登录后导出并关闭窗口（YouTube 会轮换打开中标签页的 Cookies）；`n challenge solving failed` → 更新 yt-dlp / 安装 deno；`PO Token` → 部分格式被跳过；`Sign in to confirm you’re not a bot` → 重新导出 YouTube Cookies
   - 年龄限制视频：账号未完成 YouTube 年龄验证时，yt-dlp 无法绕过，通常只能拿到少量格式（如 360p 的 18 号格式）或直接报 `Sorry, this content is age-restricted`
   - **年龄限制视频只有 360p 的修复**：yt-dlp 默认客户端对年龄限制视频只返回 18 号格式（360p），web_creator/web/mweb 的 https 格式又需要 GVS PO Token。本工具对 YouTube 自动加 `--extractor-args youtube:player_client=default,web_safari`（`YOUTUBE_EXTRACTOR_ARGS`）：web_safari 的 HLS（m3u8）格式在带登录 Cookies 时无需 PO Token，实测可下 1080p。日志里仍会出现 `age-restricted` / `web_creator ... PO Token` 警告，可忽略。前提：Cookies 已登录且账号能在浏览器里直接播放该视频。
4. 点 **下载**：进度条与日志实时显示（解析 `yt-dlp --newline` 输出的百分比、速度、剩余时间）；**取消** 会结束 yt-dlp 及其子进程（如 ffmpeg）
5. **TS 转 MP4**：同一标签页下方可添加 / 拖入 `.ts`（或含 `.ts` 的文件夹）。默认每个文件在源文件旁输出 `同名.mp4`（若已存在则用 `同名_1.mp4`）。可选「多个 TS 合并为一个 MP4」，按列表顺序用 ffmpeg concat 合成一个文件，放在第一个 TS 旁边。可选「转换成功后自动删除源文件」（默认关，写入 `config.json` 的 `video_ts_delete_source`）：仅在对应 MP4 已成功写出且大小大于 0 后删除源 `.ts`；失败、取消或输出无效时不删，删除失败只记日志不影响转换结果。优先无损封装（`-c copy`，必要时加 `-bsf:a aac_adtstoasc`），失败则自动重编码为 H.264/AAC；进度和日志与下载共用，可用同一个 **取消**。逻辑在 `ts_convert.py`（无 Tk 依赖，有单元测试）

实际执行的命令（每个链接一条，日志里会打印）：

```text
yt-dlp -f bv*+ba/b -P <保存目录> --newline [--no-playlist] [--cookies <整理后的临时副本> | --cookies-from-browser X] [--remote-components ejs:github --extractor-args youtube:player_client=default,web_safari [--js-runtimes deno:<路径>]（仅 YouTube）] <URL>
```

- **yt-dlp 定位**：优先 PATH 上的 `yt-dlp`，否则用当前 Python 的 `python -m yt_dlp`；都没有时提示一键 `pip install yt-dlp`。窗口里的 **更新 yt-dlp** 执行 `pip install -U "yt-dlp[default]"`（含 yt-dlp-ejs 求解脚本）（网站改版导致下载失败时先更新）
- **ffmpeg**：`bv*+ba` 需要 ffmpeg 合并音视频。未找到时窗口会中文提示，安装：`winget install Gyan.FFmpeg`（装好后重开程序；刚装完 PATH 未刷新时也会自动在 WinGet 目录里找到并传 `--ffmpeg-location`）
- 下载在后台线程 + 子进程（Windows 无黑框）运行，界面不卡；后台线程只通过队列把进度交给 Tk 主线程（`after()` 轮询），不直接操作界面
- 逻辑在 `video_dl.py`（无 Tk 依赖，有单元测试）；请只下载你有权保存的内容


## 下载图集（gallery-dl）

切换到 **图集下载** 标签页（与 PDF / 视频下载互不影响）：

1. 粘贴 E-Hentai / ExHentai 图集链接（可多行，按顺序排队）；打开时若剪贴板有链接会自动填入
2. **保存到**：默认 %USERPROFILE%\Downloads（gallery-dl 会在其下建 exhentai/<GID 标题>/ 等子目录），写入 config.json 的 gallery_download_dir
3. **边下边把 webp 转成 jpg**：默认勾选。未登录时多为网页预览 .webp，工具会转成同名 .jpg（Pillow，质量 95，透明底铺白）并删除原 webp；登录后原图一般已是 jpg/png，此选项无害
4. **Cookies**：与「下载视频」共用 <程序目录>\cookies\。导入 e-hentai.org / exhentai.org 的 Netscape cookies.txt 后，下载该站链接会自动使用。未登录时日志会提示只能下到预览图
5. 未找到 gallery-dl 时可点「安装 gallery-dl」（pip install gallery-dl）

命令行等价：

`ash
gallery-dl -d "%USERPROFILE%\Downloads" [--cookies cookies\e-hentai.org.txt] "https://e-hentai.org/g/..."
`



## 视频压缩（ffmpeg NVENC）

切换到 **视频压缩** 标签页（与 PDF / 下载功能互不影响；可把视频文件或文件夹拖到这个标签页；在「视频下载 / 图集下载」里拖入非 TS 视频也会转到这里）。适合把 Topaz Video 等工具导出的超大 4K 成片压到视觉无损的大小（分辨率和帧率保持不变）：

1. **添加文件…** 或 **添加文件夹…** 把要压缩的视频加入队列（可多选，按顺序处理）
2. **编码器**：默认 **H.265**（`hevc_nvenc`，加上 `-tag:v hvc1`，兼容较好）；也可选 **AV1**（`av1_nvenc`，通常更小，部分老手机可能无法播放）。没有对应的 NVIDIA 硬件编码时自动回退 `libx265`（日志会说明）
3. **画质**：默认 **高画质·推荐**（CQ 20），也可选极高画质（CQ 18）、均衡（CQ 23），或自定义 CQ（0–51，数值越小画质越好、文件越大）
4. 源片若是 10-bit，会按 10-bit（`p010le` / main10）编码；音轨默认复制，无法装进 MP4 时再转 AAC 320k
5. 输出固定为源文件同目录的 `原名_压缩.mp4`（已有同名文件会自动加 `_1`、`_2`）。先写临时 `.part` 文件，成功后再改名；取消或失败会清掉不完整输出
6. 可选勾选 **压缩成功后删除原文件**（默认关；只有输出存在、非空、且时长与源片相差不超过约 1 秒时才删）。默认开启 **压缩后未变小则保留原文件**（丢弃压缩结果）
7. 点 **开始压缩**。进度按 ffmpeg 的 `time=` 对照源片时长显示。**取消** 会结束当前进程并跳过剩余队列

后台线程 + 子进程（Windows 无黑框）运行，界面不卡；进度经队列交给 Tk 主线程（`after()` 轮询）。逻辑在 `video_compress.py`（无 Tk 依赖，有单元测试）。ffmpeg 与「视频下载 / 视频翻译」共用（未找到时可执行 `winget install Gyan.FFmpeg`）。

## 视频翻译（videocaptioner + ffmpeg）

切换到 **视频翻译** 标签页（可把视频文件或文件夹拖到这个标签页）：

1. **添加文件…** 或 **添加文件夹…** 把要处理的视频加入队列（可多选，按顺序处理）
2. **目标语言** 默认简体中文（`zh-Hans`），也可选繁体 / 英 / 日 / 韩等
3. 可选勾选 **同时在视频旁边保留字幕文件（.srt）**（默认关；中间字幕始终写在系统临时目录，不污染原文件夹）
4. 点 **开始翻译**：剪映免费语音识别 → Google 翻译 → ffmpeg 把字幕硬烧进画面。全程不需要 API Key
5. 输出固定为源文件同目录的 `原文件名_字幕版.<原扩展名>`。**取消** 会结束当前进程并跳过剩余队列

依赖：`videocaptioner`（若未安装，标签页会提示，可点「安装 videocaptioner」装进本工具使用的 Python）和系统已有的 ffmpeg（与「视频下载 / 视频压缩」共用）。后台线程 + 子进程（Windows 无黑框）运行；逻辑在 `video_translate.py`（无 Tk 依赖，有单元测试）。

## 本地 MT（Ollama）

推荐使用 [Ollama](https://ollama.com) 作为本地 EN→ZH 引擎（质量通常优于 Argos）：

1. 安装 Ollama（Windows 可用 winget：`winget install Ollama.Ollama`）。
2. 保持服务运行：`ollama serve`（安装后通常已在后台）。
3. 按内存拉取模型：
   - **≥ 约 16GB RAM**：`ollama pull qwen2.5:14b`（或 `qwen2.5:7b`）
   - **内存较低**：`ollama pull qwen2.5:3b`
4. 在 GUI 的 **Ollama 模型** 下拉框选择模型（等同 `ollama list`）；或设环境变量：
   - `IMG_STITCH_OLLAMA_MODEL`（默认 `qwen2.5:14b`）
   - `IMG_STITCH_OLLAMA_HOST`（默认 `http://127.0.0.1:11434`）
5. 若 Ollama 不可用，应用会**回退 Argos** 并在状态里提示。


## 小说朗读（Qwen + CosyVoice2）

切换到 **小说朗读** 标签页（与 PDF / 下载 / 压缩互不影响；可把 `.txt` 拖到这个标签页）：

1. 把小说粘贴到文本框，或点「导入 txt」。标题默认取第一行，可改。
2. 选择 Ollama 模型（默认 `qwen2.5:14b`，写入独立的 `novel_tts_ollama_model`，不沿用 OCR 翻译的 `ollama_model`）。先点 **「分析角色」**，核对角色表里的声线（旁白说书、御姐、可爱搭档、村民、人群），需要的话改下拉框。
3. 点 **「生成语音」** 开始合成；或直接点 **「一键生成」**（分析 + 合成）。任务在后台运行，可取消；已合成的片段会保留，再次生成会跳过。
4. 输出到「⚙ 设定」里的朗读输出目录（默认 `D:\workspace\king\tts\output`）下的 `<标题>/<标题>.mp3`，同时写入 `script.json`。可选同时导出 wav。
5. CosyVoice2 在独立虚拟环境（默认 `D:\workspace\king\tts\venv`）里以子进程运行，主程序不需要安装 torch。TTS 根目录可在设定中更改。每条声线可以指定可选的参考 wav，供以后零样本克隆使用。

每张图默认把 OCR 得到的全部英文按阅读顺序拼成**一个段落**再翻译一次（整页一条译文）。附近框合并（`merge_nearby`）仅作可选回退，不是默认路径。


## 质量与限制

- OCR 对小字、艺术字、低对比、倾斜文本效果有限；可能漏检或框不准
- 默认优先 **Ollama**（如 qwen2.5）做 EN→ZH；不可用时回退 Argos。
- 默认**不再叠字覆盖原图**：OCR 阅读顺序后将**全部英文拼成一段** → 一次 Ollama/Argos 翻译 → 在原图下方追加浅色译文条带（`font.getbbox` 换行与量高，CJK 字体、充足边距）。附近框合并仅为可选回退（`merge_nearby=True`）。旧的框内叠字路径仅保留为 `render_mode="overlay"`（非默认）。
- 译文条带：浅色底 + 自动换行左对齐；原图文字框保持不变；复杂排版依赖 OCR 阅读顺序
- 翻译模式**不处理 PDF 内嵌文字**（跳过 PDF）；也不处理 GIF
- 首次模型下载可能数百 MB；之后离线可用（Argos 路径）；EasyOCR 依赖 PyTorch，安装较慢

## 配置

默认导出目录保存在用户配置文件中（跨项目运行持久化）：

| 平台 | 路径 |
|------|------|
| Windows | `%APPDATA%\img-stitch-pdf\config.json` |
| macOS / Linux | `~/.config/img-stitch-pdf/config.json` |

示例：

```json
{
  "output_dir": "C:\Users\你\Documents\PDF导出",
  "ollama_model": "qwen2.5:14b",
  "novel_tts_ollama_model": "qwen2.5:14b",
  "ocr_engine": "paddle",
  "include_subfolders": true,
  "ocr_downscale": false,
  "ocr_downscale_max_long_side": 1600,
  "video_download_dir": "C:\Users\你\Downloads",
  "video_no_playlist": true,
  "video_cookies_browser": "无",
  "video_ts_delete_source": false
}
```

其中 `ollama_model` 由「OCR 翻译」的模型下拉框写入；未配置时若本机已安装则默认优先 `qwen2.5:14b`。
`novel_tts_ollama_model` 由「小说朗读」的模型下拉框写入，默认 `qwen2.5:14b`，与 OCR 翻译的模型互不影响；首次使用若尚未配置该键，会写入 14b，不会继承已保存的 `ollama_model`（例如 32b）。
`include_subfolders`（布尔，默认 `true`）控制「添加文件夹…」是否递归子目录，与界面勾选「包含子文件夹」同步。
`ocr_downscale`（布尔，默认 `false`）与 `ocr_downscale_max_long_side`（整数，默认 `1600`）：GUI「OCR降采样」勾选写入；开启后 OCR 文本导出与本地翻译在调用 Paddle/EasyOCR 前将图片最长边缩小到该值（检测框坐标会映射回原图尺寸）。
`tts_root` / `tts_output_dir` / `tts_export_wav` / `tts_preset_refs`：「小说朗读」的 CosyVoice 根目录（默认 `D:\\workspace\\king\\tts`）、输出目录（默认 `D:\\workspace\\king\\tts\\output`）、是否同时导出 wav、可选的声线参考音频路径。
`video_download_dir` / `video_no_playlist` / `video_cookies_browser` / `video_ts_delete_source`：「视频下载」标签页的保存目录（默认 `%USERPROFILE%\Downloads`）、是否 `--no-playlist`（默认 `true`）、`--cookies-from-browser` 浏览器（`无` / `chrome` / `edge` / `firefox`）、TS 转 MP4 成功后是否删除源 `.ts`（默认 `false`）。
Cookies 文件不写入配置：按网站保存在 `<程序目录>\cookies\<网站>.txt`（`video_cookies_browser` 仅在链接网站没有已存文件时使用）。

首次启动若尚未配置导出目录，会自动创建 `文档/PDF导出`（或 `~/Documents/PDF导出`）并写入该文件。

## 项目结构

```
img-stitch-pdf/
├── main.py                      # GUI 与导出逻辑
├── translate_local.py           # 本地 EN→ZH（OCR / MT / 下方译文条带）
├── cookie_grabber.py            # 获取 Cookies：专用 Edge 配置 + CDP 导出 Netscape cookies
├── get_cookies.py               # 命令行：python get_cookies.py login|export youtube|x|<网址>
├── video_dl.py                  # 下载视频：yt-dlp 命令构建 / 进度解析 / 队列与取消
├── ts_convert.py                # TS 转 MP4：无损封装 / 回退重编码 / 合并与取消
├── gallery_fetch.py             # 下载图集：gallery-dl 命令构建 / webp→jpg
├── video_compress.py            # 视频压缩：NVENC H.265/AV1 / 画质档位 / 取消与删源
├── video_translate.py           # 视频翻译：转录 / 翻译 / ffmpeg 硬烧录字幕
├── novel_tts.py                 # 小说朗读：分角、后处理、Ollama、续跑（无 torch）
├── novel_tts_worker.py          # CosyVoice2 子进程工人（在 TTS venv 中运行）
├── novel_tts_panel.py           # 「小说朗读」标签页
├── ocr_backend.py               # PaddleOCR / EasyOCR 引擎与自动安装
├── create_desktop_shortcut.ps1  # 创建桌面快捷方式
├── requirements.txt             # 运行依赖（含可选翻译栈）
├── requirements-dev.txt         # 开发 / 测试依赖
├── tests/                       # pytest 单元测试
├── README.md
└── .gitignore
```

## 仓库

- 本地目录：`D:\workspace\king\img-stitch-pdf`
- GitHub：https://github.com/JoChiho/img-stitch-pdf

## UI 响应性（OCR / 翻译 / PDF）

- 所有 OCR、Ollama 翻译、PDF 合并均在**后台线程**执行；Tk 主线程只通过队列刷新状态。
- 导出过程中可点 **取消**；状态栏约每 3 秒心跳更新（避免 Windows「未响应」）。
- Ollama HTTP 有超时（默认见 `IMG_STITCH_OLLAMA_TIMEOUT`，秒）。超时会给出明确错误；大模型（如 `qwen2.5:32b`）可增大该值。
- 启动时不在 UI 线程阻塞导入/拉取 Ollama 模型列表（后台刷新）。

