# YouTube 1080p60+ 下载器

[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/)
[![Powered by yt-dlp](https://img.shields.io/badge/powered%20by-yt--dlp-red.svg)](https://github.com/yt-dlp/yt-dlp)

一个带图形界面的 YouTube 视频下载器，默认就冲着 **1080p / 60fps** 去：
优先选择 1080p 的 60 帧流，源视频没有 60 帧或没有 1080p 时按固定规则回退，
并且**把最终下载到的真实分辨率和帧率打印出来**（不是只报个"1080p"了事）。

内核是 [yt-dlp](https://github.com/yt-dlp/yt-dlp)，本仓库只做三件事：
选流策略、图形界面、把常见坑（代理 / 人机验证 / 403 断流）处理掉。

> ⚠️ 仅供个人学习、备份自己有权限的内容使用。请遵守 YouTube 服务条款和当地版权法，
> 不要用本工具批量抓取、二次分发他人作品。

---

## 功能

| 功能 | 说明 |
| --- | --- |
| 1080p 60fps 优先 | 默认预设 `1080p60`，逐档回退并如实报告实际规格 |
| 更多分辨率 | 1440p60 / 2160p60 / 720p60 / "最高画质" / "仅音频"（M4A） |
| 编码可选 | AV1（体积最小）/ VP9 / H.264（兼容性最好，老设备、剪辑软件通吃） |
| 图形界面 | 链接批量粘贴、队列、进度条、速度/剩余时间、实时日志、一键打开目录 |
| 命令行 | 可脚本化、可多任务并行、可只探测不下（`--info`） |
| 代理 | 自动读系统代理 / 扫本地常见端口，也能手动填（国内必备） |
| 断点续传 | 中断后重跑自动续传；遇到 403/超时按指数退避自动重试 |
| 播放列表 | 支持整列下载、指定范围（`--items 1-10`） |
| Cookies | 读 Chrome/Edge/Firefox 已登录状态，解决人机验证、年龄限制、会员视频 |
| 其它 | 内嵌封面 / 字幕 / 元数据，分片并发数可调，限速 |

## 环境要求

* **Python 3.10+**（已在 3.10.8 实测）
* **[yt-dlp](https://github.com/yt-dlp/yt-dlp)**：`python -m pip install -U yt-dlp`
* **ffmpeg**：1080p 及以上音视频是分开的两条流，必须用 ffmpeg 合并
  * Windows：`winget install Gyan.FFmpeg`（装完重开终端），或把 `ffmpeg.exe` 所在目录加进 PATH
* **能访问 YouTube 的网络**：国内需要代理（Clash / v2rayN / Mihomo 等）

确认依赖是否就绪：

```powershell
python -m yt_dlp --version
ffmpeg -version
```

## 快速开始

### 图形界面（推荐）

双击 **`start-gui.bat`**，或者：

```powershell
python gui.py
```

1. 把 YouTube 链接粘进第一个框（支持多行、多个链接，watch / youtu.be / Shorts / 播放列表都行）
2. 画质默认 `1080p60`，编码默认"省流（AV1/VP9）"，要兼容性就选"兼容（H.264）"
3. 代理默认"自动探测"；探测不到就手动填，例如 `http://127.0.0.1:7897`
4. 点 **开始下载**，队列里会实时显示选中的规格、进度、速度、剩余时间
5. 完成后点 **打开下载目录**（默认 `用户\Downloads\YouTube1080p`）

设置会记到 `settings.json`，下次打开自动恢复。

### 命令行

```powershell
# 最常用：1080p60，自动选最省体积的编码
python main.py "https://www.youtube.com/watch?v=aqz-KE-bpKQ"

# 只看会下载什么规格，不下载
python main.py "链接" --info

# 列出这条视频的全部可用格式（排查"为什么没 60 帧"）
python main.py "链接" --list-formats

# 4K60 + 只取 H.264
python main.py "链接" -p 2160 --h264

# 指定目录、多个链接、两个任务并行
python main.py "链接1" "链接2" -o "D:\Videos" --jobs 2

# 播放列表第 1~10 个
python main.py "https://www.youtube.com/playlist?list=XXX" --playlist --items 1-10

# 遇到人机验证：借用浏览器登录状态
python main.py "链接" --cookies-from-browser edge

# 仅音频
python main.py "链接" -p audio
```

也可以直接用 `download.bat "链接"`，等价于 `python main.py` 加暂停。

## 画质选择规则

`-p/--preset` 有这些预设：

| 预设 | 行为 |
| --- | --- |
| `1080`（默认） | 目标 1080p60 |
| `1440` / `2160` | 目标 2K/4K 60fps |
| `720` | 720p60，省流量 |
| `best` | 不设下限，直接取源视频最高规格 |
| `h264` | 1080p60，且只取 H.264 |
| `audio` | 只导出音频（M4A） |

回退顺序（以 `1080` 为例）：

1. 1080p 且 ≥60fps → 命中（**取最接近 1080p 的那一档**，不会擅自给你升到 4K）
2. 没有 1080p60，但更低分辨率有 60fps → 保住 60fps 降到 720p60 等
3. 全片最高只有 30fps → 保住 1080p，退到 1080p30
4. 都没有 → 取最佳可用，并提示"该视频最高只有 xxx"

同一分辨率、同一帧率下有多种编码时：

* **省流（AV1/VP9）**：AV1 体积最小、VP9 次之，H.264 最大（默认）
* **兼容（H.264）**：只取 avc1，任何设备/剪辑软件都能吃
* **最小体积（AV1）**：没有 AV1 才退 VP9/H.264

下载结束会打印一行真实规格，例如：

```
✔ 完成：Big Buck Bunny 60fps 4K - Official Blender Foundation Short Film
  实际规格：1920x1080 · 60fps · AV1 · 159.0MB
```

## 常用参数

| 参数 | 说明 |
| --- | --- |
| `-p, --preset` | 画质预设（见上表） |
| `-o, --outdir` | 保存目录，默认 `用户\Downloads\YouTube1080p` |
| `--h264` / `--small` | 覆盖编码策略：兼容 / 最小体积 |
| `--proxy URL` | 指定代理；`--proxy none` 强制直连 |
| `--no-auto-proxy` | 关闭自动探测 |
| `--cookies-from-browser` | `chrome`/`edge`/`firefox`/`brave`/… |
| `--cookies FILE` | 用导出的 cookies.txt |
| `--playlist` / `--items 1-5` | 整列下载 / 指定范围 |
| `--subs` / `--thumbnail` / `--no-metadata` | 内嵌字幕 / 封面 / 元数据 |
| `--workers N` | 分片并发数，默认 4（被限流就调小） |
| `--attempts N` | 网络类错误自动重试次数，默认 3 |
| `--players CLIENT` | 强制 yt-dlp player client（`android_vr`/`ios`/`tv`/`web`…），排查 403 用 |
| `--rate-limit 8M` | 限速 |
| `--info` / `--list-formats` | 只探测 / 只列格式 |
| `--simulate` | 走完整选流流程但不下载媒体字节（验证用，几乎不耗流量） |
| `-v, --verbose` | 调试输出 |

## 部署 / 第一次使用（3 分钟）

### 1. 确认环境（只做一次）

在项目目录打开 PowerShell，执行：

```powershell
python -m yt_dlp --version     # 有版本号即可
ffmpeg -version                # 有版本号即可（没有就 winget install Gyan.FFmpeg）
```

### 2. 一键体检

双击 **`health-check.bat`**（或 `python health_check.py`）。它会依次检查：

| 检查项 | 说明 |
| --- | --- |
| yt-dlp / ffmpeg / Tk | 依赖是否齐全 |
| 代理 | 自动探测到的代理地址 |
| YouTube 取信息 | 能不能拿到视频标题和 33 条格式 |
| 选流 | 默认会不会选中 `1920x1080 · 60fps` |
| 试拉 8MB | **关键项**：这个节点能不能扛住持续下载 |

全部 ✔ 就可以用了。如果最后一项 ✘，说明节点扛不住大流量，先按下面"换节点"处理。

**换节点时用这个更省事**：双击 **`check-node.bat`**，它会报告出口 IP、试拉 20MB，
并直接告诉你"这个节点行不行"。切换 Clash 节点后再双击一次即可，十几秒出结论。

> Windows 上如果双击 `.bat` 一闪而过，用 ASCII 名字的这几个：
> `health-check.bat` / `check-node.bat` / `start-gui.bat` / `download.bat`。


### 3. 开始下载

双击 **`start-gui.bat`**：

1. 链接粘到第一个框（支持多行、多链接）
2. 画质默认 `1080p60`，编码默认"省流（AV1/VP9）"；要兼容老设备就选"兼容（H.264）"
3. 代理保持"自动探测"
4. 点 **开始下载**，看队列里的**规格/进度/速度**；完成后点"打开下载目录"

默认保存到 `C:\Users\<你>\Downloads\YouTube1080p`。

命令行等价写法：

```powershell
python main.py "https://www.youtube.com/watch?v=aqz-KE-bpKQ"
```

## 怎么知道哪个 VPN 节点能扛住 600MB~几 GB 的下载

先说结论：**"能打开 YouTube" 和 "能下完大文件" 是两件事。**
很多节点能刷网页、拉缩略图，但一碰到 googlevideo 的持续大流量就在 3%~8% 处被 403 掐断。
所以唯一可靠的判断方式就是：**让节点真的搬一段视频数据，看它能不能搬完。**

### 方法一：手动试（最可靠，零配置）

1. 打开 Clash Verge，在"国外流量"组里选一个节点
2. 跑一次真实下载，看它能不能过 100MB：
   ```powershell
   python main.py "https://www.youtube.com/watch?v=aqz-KE-bpKQ" -o D:\test --attempts 2
   ```
3. 结果怎么看：
   * 进度条一路涨到 100% 并合并成功 → **这个节点抗得住**
   * 涨到几 % 就报 `HTTP 403` → **扛不住**（程序会自动续传重试，仍然失败就换下一个）
   * 一开始就提示"确认不是机器人" → 这个出口 IP 被 YouTube 标记了，换节点
4. 换下一个节点，重复第 2 步

经验：同一个机场里**线路类型不同结果差别很大**，通常顺序是
`IPLC 专线 > 专线 BGP > 普通中继 > 动态中继`；香港/日本/新加坡通常比欧美快；
名字里带"AI""流媒体""解锁"的节点一般对 Google 更友好。

### 方法二：`node_switcher.py`（自动逐个试，推荐）

前提：打开 Clash Verge → **设置 → 外部控制器（External Controller）**，
记下端口（默认 `127.0.0.1:9097`）和 secret。

```powershell
python node_switcher.py --secret 你的secret
# 只测名字带"香港"的，每个节点拉 20MB，最多测 10 个
python node_switcher.py --secret 你的secret --only 香港 --mb 20 --limit 10
```

它会：

1. 自动找到承载 YouTube 流量的代理组（找不到就用 `--group "国外流量"` 指定）
2. 逐个切换节点，**用 yt-dlp 走真实代理**拉 20MB 1080p60 数据
3. 记录每个节点的结果和速度，跑完把原来的节点切回去
4. 输出排名 + 推荐节点 + "600MB 大概要几分钟"的估算

```
排名  节点                          速度            拉了      结果
1     [IPLC·HK] 香港801             6.20 MB/s     20.0    拉满（扛得住）
2     香港800 专线 BGP              2.10 MB/s     20.0    拉满（扛得住）
3     日本621 中继                  1.30 MB/s     20.0    拉满（扛得住）
4     美国631 中继                  -             3.8     可用但被掐断
✔ 推荐：[IPLC·HK] 香港801（6.20 MB/s）
  参考：按这个速度下 600MB 约 1.6 分钟，2GB 约 5 分钟。
```

### 方法三：`node_tester.py`（不碰你正在用的配置）

它会另起一个临时 mihomo 实例，把订阅里的节点逐个挂上去测（不会改你的 Clash 设置）。
缺点是它和真实链路不完全等价，个别机场会因为"直连节点"和"规则分流"的差异给出不同结果，
**以方法一/二为准**。

```powershell
python node_tester.py --mb 24 --workers 2
python node_tester.py --only 香港800
```

### 小技巧

* 想快：先测 `--mb 8 --timeout 15 --limit 20`，把明显不行的筛掉，再对前几名用 40MB 复测
* 想省流量：`--mb 12` 就够判断"会不会在 8MB 就断"
* 找到好节点后，在 Clash Verge 里**固定**它（别用"自动选择/延迟测速"，它只看延迟不看带宽）
* 大文件建议关掉 Clash 的"自动切换"/"负载均衡"，否则下到一半可能换出口

## 常见问题

**下载到一半报 `HTTP Error 403: Forbidden`**
YouTube 的媒体 CDN 对代理节点很敏感，常见于：节点被限流、IP 被风控、下载链接过期。
程序会自动按 8 秒退避重试，并利用 `.part` 文件**断点续传**。区分两种情况：

* **刚开始就 403 / 提示 Sign in to confirm you're not a bot**：节点 IP 被 YouTube 盯上了。
  换节点，或在浏览器登录后用 `--cookies-from-browser edge`。
* **能下到 3%~8% 再 403**：说明这个节点浏览网页没问题，但**扛不住 googlevideo 的大流量**。
  优先换一个"能跑流媒体"的节点；其次把 `--workers` 调小（如 1）；再不行降低画质
  （`-p 720`）。这是节点质量问题，程序侧只能续传重试。

**提示"Sign in to confirm you're not a bot"（确认不是机器人）**
YouTube 把出口 IP 当成了可疑流量。解决办法：
在浏览器里正常登录 YouTube → 勾"使用浏览器 Cookies"选 Chrome/Edge → 再下载。
（注意：Chrome 新版可能锁住 Cookie 库，被锁时改用 Edge/Firefox，或导出 cookies.txt。）

**代理连不上 / 检测不到**
先确认代理软件在跑，再看它的混合端口（Clash 常见 7897、7890；v2rayN 常见 10808）。
手动填 `http://127.0.0.1:端口`；要直连就填 `none`。
程序也会自动读取 Windows 的"系统代理"设置和这些常见端口。

**报"没有找到 ffmpeg"**
1080p 以上必须合并音视频。`winget install Gyan.FFmpeg`，或把 `ffmpeg.exe` 目录写进 PATH，
重开终端后 `ffmpeg -version` 能输出版本即可。

**为什么默认不给我 4K？**
默认目标是 1080p60，不是"越高越好"——4K 文件体积大、对磁盘和播放设备要求高。
要 4K 就用 `-p 2160`，要"能多高多高"就用 `-p best`。

**下载速度慢**
YouTube 对单 IP 限速明显。可以把 `--workers` 调到 6~8 试试；仍然慢基本是节点带宽瓶颈。

## 目录结构

```
youtube-dl-60fps/
├─ start-gui.bat        # 双击启动图形界面
├─ download.bat         # 命令行下载（带暂停，方便双击）
├─ health-check.bat     # 一键体检
├─ check-node.bat       # 诊断当前代理节点能不能扛大文件
├─ setup-engine.bat     # 首次运行：拉取官方 yt-dlp 引擎到 bin/
├─ gui.py               # Tkinter 图形界面
├─ main.py              # 命令行入口
├─ downloader.py        # 下载流程：选流、重试、进度回调、错误翻译
├─ external_engine.py   # 调用新版 yt-dlp.exe（tv/visionos 客户端，避开 403）
├─ format_picker.py     # 纯函数：从可用格式列表里挑 1080p60（可单测，不联网）
├─ proxy_util.py        # 代理探测（环境变量 / 注册表 / 常见端口）
├─ runtime_util.py      # 找 node 给内置引擎当 JS 运行时（一般用不到）
├─ node_switcher.py     # 逐个切换 Clash 节点实测 YouTube 下载（推荐用它选节点）
├─ node_tester.py       # 另起临时 mihomo 实例测节点（不动原配置，结果仅供参考）
├─ tools/fetch_engine.py# 下载官方 yt-dlp.exe 到 bin/yt-dlp/
├─ requirements.txt
└─ tests/
   ├─ test_format_picker.py   # 选流规则 / 工具函数
   ├─ test_downloader.py      # 重试、错误翻译、规格摘要
   └─ test_node_switcher.py   # 节点切换/排名逻辑（全部离线）
```

跑测试（42 个用例，全部离线）：

```powershell
python -m unittest discover -s tests -v
```

### 克隆仓库后第一次运行

`bin/`（官方 yt-dlp，约 39MB）不放进仓库，克隆后拉一次即可：

```powershell
python -m pip install -r requirements.txt
setup-engine.bat            # 或 python tools/fetch_engine.py
start-gui.bat
```

`setup-engine.bat` 下的是 **onedir 版**（`yt-dlp_win.zip` 解压成 `yt-dlp.exe` + `_internal`），
启动时不需要解压，比单文件版快、也不受临时目录限制。想用单文件版加 `--onefile`。


## 实现要点

* **双引擎**：默认调用 `bin\yt-dlp\yt-dlp.exe`（官方新版）。新版 yt-dlp 的
  `tv` / `visionos` 客户端不会被 YouTube 的"确认不是机器人"拦住，拿到的媒体直链能
  正常下载；旧版 Python 内嵌引擎（2026.07）拿到的 `android_vr` 直链经常在下载时 403，
  所以留作后备。
* **逐视频选流**：选流结果交给 yt-dlp 原生 `build_format_selector` 执行，播放列表里
  每个视频都能各自选到最佳规格。
* **合并**：纯视频流 + 纯音频流分别下载后由 ffmpeg 合并为 mp4（`-c copy`，不二次编码）。
* **有据可查**：完成后从选流结果读取真实的宽/高/帧率/编码，写进日志和界面。

### 关于 `bin\yt-dlp` 目录

里面是官方 yt-dlp 的 onedir 版（`yt-dlp.exe` + `_internal`）。新版 yt-dlp 要求
Python 3.11+，而本机是 3.10，所以直接用它作为下载引擎。
**别删它**，删了会自动回退到 Python 内嵌的旧引擎（能下，但大文件容易 403）。

升级引擎：重跑 `setup-engine.bat` 即可（总是拉最新版），或指定版本
`python tools/fetch_engine.py --version 2026.12.06`。

## 关于 JS 运行时

外部引擎内置 JS 挑战求解（它会自己找 `deno`），所以不需要在 Python 里装 node。

## 许可与致谢

本项目代码以 **MIT** 许可发布，见 [LICENSE](LICENSE)。

* [yt-dlp](https://github.com/yt-dlp/yt-dlp)（Unlicense）—— 下载内核，运行时由
  `tools/fetch_engine.py` 从官方发布页拉取，不随本仓库分发。
* [FFmpeg](https://ffmpeg.org/)（LGPL/GPL）—— 音视频合并，需自行安装。
* Tkinter（Python 标准库，PSF）—— 图形界面。

> 仅供个人学习、备份自己有权限的内容使用。请遵守 YouTube 服务条款和当地版权法，
> 不要用本工具批量抓取、二次分发他人作品。
