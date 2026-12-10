"""YouTube 1080p60+ 下载器 —— 图形界面（Tkinter，无第三方依赖）。

启动：双击 run_gui.bat，或 ``python gui.py``
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
import traceback
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

from downloader import (
    DownloadCancelled,
    DownloadJob,
    UserFacingError,
    YouTubeDownloader,
    default_download_dir,
    environment_problems,
    is_playlist_url,
    looks_like_url,
    normalize_url,
)
from format_picker import (
    CODEC_COMPAT,
    CODEC_MODERN,
    CODEC_SMALLEST,
    PRESETS,
    get_preset,
    human_size,
)
from proxy_util import detect_proxy

APP_TITLE = "YouTube 1080p60+ 下载器"
CONFIG_PATH = Path(__file__).with_name("settings.json")
BROWSERS = ["", "chrome", "edge", "firefox", "brave", "opera", "vivaldi", "chromium"]
BROWSER_LABELS = {"": "不使用", "chrome": "Chrome", "edge": "Edge", "firefox": "Firefox",
                  "brave": "Brave", "opera": "Opera", "vivaldi": "Vivaldi", "chromium": "Chromium"}


# ---------------------------------------------------------------- 小部件


class PlaceholderEntry(ttk.Entry):
    """带灰色占位提示的输入框。"""

    def __init__(self, master, placeholder: str = "", **kwargs):
        super().__init__(master, **kwargs)
        self.placeholder = placeholder
        self._showing = False
        self.bind("<FocusIn>", self._hide_placeholder)
        self.bind("<FocusOut>", self._show_placeholder)
        self._show_placeholder()

    def _show_placeholder(self, _event=None) -> None:
        if not self.get():
            self._showing = True
            self.insert(0, self.placeholder)
            self.configure(foreground="#8a8a8a")

    def _hide_placeholder(self, _event=None) -> None:
        if self._showing:
            self._showing = False
            self.delete(0, tk.END)
            self.configure(foreground="")

    def value(self) -> str:
        return "" if self._showing else self.get().strip()


# ---------------------------------------------------------------- 主窗口


class App:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title(APP_TITLE)
        self.root.geometry("1120x780")
        self.root.minsize(940, 640)

        self.events: queue.Queue = queue.Queue()
        self.items: dict[int, dict] = {}
        self.seq = 0
        self.worker: threading.Thread | None = None
        self.current: YouTubeDownloader | None = None
        self.current_seq: int | None = None
        self.cancel_event = threading.Event()

        self.preset_var = tk.StringVar(value="1080")
        self.codec_var = tk.StringVar(value="modern")
        self.outdir_var = tk.StringVar(value=default_download_dir())
        self.proxy_var = tk.StringVar(value="")
        self.proxy_auto_var = tk.BooleanVar(value=True)
        self.browser_var = tk.StringVar(value="")
        self.playlist_var = tk.BooleanVar(value=False)
        self.subs_var = tk.BooleanVar(value=False)
        self.thumb_var = tk.BooleanVar(value=False)
        self.meta_var = tk.BooleanVar(value=True)
        self.workers_var = tk.IntVar(value=4)
        self.js_var = tk.BooleanVar(value=False)
        self.status_var = tk.StringVar(value="就绪")
        self.progress_var = tk.DoubleVar(value=0.0)
        self.speed_var = tk.StringVar(value="")

        self._build_style()
        self._build_ui()
        self._load_settings()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(80, self._drain_events)
        self._log_welcome()

    # ------------------------------ 外观

    def _build_style(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        base = ("Microsoft YaHei UI", 10)
        self.root.option_add("*Font", base)
        style.configure(".", font=base)
        style.configure("Title.TLabel", font=("Microsoft YaHei UI", 16, "bold"))
        style.configure("Sub.TLabel", foreground="#666666")
        style.configure("Accent.TButton", font=("Microsoft YaHei UI", 10, "bold"))
        style.configure("Treeview", rowheight=26)
        style.configure("Treeview.Heading", font=("Microsoft YaHei UI", 10, "bold"))

    # ------------------------------ 界面

    def _build_ui(self) -> None:
        outer = ttk.Frame(self.root, padding=(14, 12, 14, 10))
        outer.pack(fill=tk.BOTH, expand=True)

        header = ttk.Frame(outer)
        header.pack(fill=tk.X)
        ttk.Label(header, text="YouTube 1080p60+ 下载器", style="Title.TLabel").pack(side=tk.LEFT)
        ttk.Label(
            header,
            text="优先 1080p / 60fps，源视频不满足时自动回退并如实报告实际规格",
            style="Sub.TLabel",
        ).pack(side=tk.LEFT, padx=(12, 0), pady=(6, 0))
        self.env_badge = ttk.Label(header, text="", style="Sub.TLabel")
        self.env_badge.pack(side=tk.RIGHT, pady=(6, 0))

        # ---- 链接输入
        url_box = ttk.LabelFrame(outer, text=" 视频 / 播放列表链接 ", padding=10)
        url_box.pack(fill=tk.X, pady=(10, 8))
        self.url_text = tk.Text(url_box, height=3, wrap="word", relief="solid", borderwidth=1,
                                font=("Consolas", 10))
        self.url_text.pack(fill=tk.X)
        self._url_hint_shown = True
        self.url_text.insert("1.0", "每行一个链接，支持：youtube.com/watch?v=… / youtu.be/… / Shorts / 播放列表")
        self.url_text.configure(foreground="#8a8a8a")
        self.url_text.bind("<FocusIn>", self._clear_url_hint)

        row = ttk.Frame(url_box)
        row.pack(fill=tk.X, pady=(8, 0))
        ttk.Button(row, text="从剪贴板粘贴", command=self._paste_clipboard).pack(side=tk.LEFT)
        ttk.Button(row, text="清空", command=lambda: self.url_text.delete("1.0", tk.END)).pack(side=tk.LEFT, padx=6)
        self.playlist_chk = ttk.Checkbutton(row, text="整列下载播放列表", variable=self.playlist_var)
        self.playlist_chk.pack(side=tk.LEFT, padx=(14, 0))
        ttk.Label(row, text="（单个视频链接会忽略此项）", style="Sub.TLabel").pack(side=tk.LEFT)

        # ---- 参数
        opts = ttk.LabelFrame(outer, text=" 画质与保存位置 ", padding=10)
        opts.pack(fill=tk.X, pady=(0, 8))
        opts.columnconfigure(1, weight=1)

        ttk.Label(opts, text="画质：").grid(row=0, column=0, sticky="w")
        preset_frame = ttk.Frame(opts)
        preset_frame.grid(row=0, column=1, sticky="w")
        for key in ("1080", "1440", "2160", "720", "best", "h264", "audio"):
            ttk.Radiobutton(
                preset_frame, text=PRESETS[key].label, value=key, variable=self.preset_var,
                command=self._on_preset_change,
            ).pack(side=tk.LEFT, padx=(0, 8))

        ttk.Label(opts, text="编码：").grid(row=1, column=0, sticky="w", pady=(8, 0))
        codec_frame = ttk.Frame(opts)
        codec_frame.grid(row=1, column=1, sticky="w", pady=(8, 0))
        ttk.Radiobutton(codec_frame, text="省流（AV1/VP9）", value="modern",
                        variable=self.codec_var).pack(side=tk.LEFT, padx=(0, 10))
        ttk.Radiobutton(codec_frame, text="兼容（H.264，文件更大）", value="h264",
                        variable=self.codec_var).pack(side=tk.LEFT, padx=(0, 10))
        ttk.Radiobutton(codec_frame, text="最小体积（AV1）", value="small",
                        variable=self.codec_var).pack(side=tk.LEFT)
        ttk.Label(opts, text="提示：H.264 兼容性最好；AV1 体积最小但老播放器/老显卡可能放不动。",
                  style="Sub.TLabel").grid(row=2, column=1, sticky="w", pady=(2, 0))

        ttk.Label(opts, text="保存到：").grid(row=3, column=0, sticky="w", pady=(8, 0))
        dir_row = ttk.Frame(opts)
        dir_row.grid(row=3, column=1, sticky="ew", pady=(8, 0))
        dir_row.columnconfigure(0, weight=1)
        ttk.Entry(dir_row, textvariable=self.outdir_var).grid(row=0, column=0, sticky="ew")
        ttk.Button(dir_row, text="选择…", command=self._choose_dir).grid(row=0, column=1, padx=(6, 0))
        ttk.Button(dir_row, text="打开", command=self._open_outdir).grid(row=0, column=2, padx=(6, 0))

        ttk.Label(opts, text="代理：").grid(row=4, column=0, sticky="w", pady=(8, 0))
        proxy_row = ttk.Frame(opts)
        proxy_row.grid(row=4, column=1, sticky="ew", pady=(8, 0))
        proxy_row.columnconfigure(1, weight=1)
        self.proxy_entry = ttk.Entry(proxy_row, textvariable=self.proxy_var)
        self.proxy_entry.grid(row=0, column=1, sticky="ew", padx=(0, 6))
        ttk.Checkbutton(proxy_row, text="自动探测", variable=self.proxy_auto_var,
                        command=self._on_proxy_auto).grid(row=0, column=0, padx=(0, 6))
        ttk.Button(proxy_row, text="检测", command=self._detect_proxy).grid(row=0, column=2)
        ttk.Label(opts, text="例：http://127.0.0.1:7897（Clash）。留空=自动探测；填 none=强制直连。",
                  style="Sub.TLabel").grid(row=5, column=1, sticky="w", pady=(2, 0))

        # ---- 高级选项（可折叠）
        self.adv_visible = tk.BooleanVar(value=False)
        adv_toggle = ttk.Checkbutton(
            outer, text="▸ 高级选项", variable=self.adv_visible,
            command=self._toggle_advanced, style="Sub.TLabel",
        )
        adv_toggle.pack(anchor="w")
        self.adv_frame = ttk.LabelFrame(outer, text=" 高级选项 ", padding=10)
        self.adv_frame.columnconfigure(1, weight=1)
        self._build_advanced(self.adv_frame)

        # ---- 队列
        queue_box = ttk.LabelFrame(outer, text=" 下载队列 ", padding=(8, 6))
        queue_box.pack(fill=tk.BOTH, expand=True, pady=(8, 8))
        columns = ("no", "title", "spec", "status", "progress", "speed", "eta")
        self.tree = ttk.Treeview(queue_box, columns=columns, show="headings", height=7)
        headings = {"no": ("#", 40), "title": ("标题", 330), "spec": ("规格", 190),
                    "status": ("状态", 110), "progress": ("进度", 90),
                    "speed": ("速度", 100), "eta": ("剩余", 70)}
        for column, (text, width) in headings.items():
            self.tree.heading(column, text=text, anchor="w")
            self.tree.column(column, width=width, anchor="w", stretch=(column == "title"))
        tree_scroll = ttk.Scrollbar(queue_box, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=tree_scroll.set)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        tree_scroll.pack(side=tk.RIGHT, fill=tk.Y)

        # ---- 操作条
        actions = ttk.Frame(outer)
        actions.pack(fill=tk.X)
        self.start_btn = ttk.Button(actions, text="开始下载", style="Accent.TButton", command=self.start)
        self.start_btn.pack(side=tk.LEFT)
        self.cancel_btn = ttk.Button(actions, text="取消当前", command=self.cancel_current, state=tk.DISABLED)
        self.cancel_btn.pack(side=tk.LEFT, padx=8)
        ttk.Button(actions, text="打开下载目录", command=self._open_outdir).pack(side=tk.LEFT)
        ttk.Label(actions, textvariable=self.status_var, style="Sub.TLabel").pack(side=tk.LEFT, padx=16)
        ttk.Label(actions, textvariable=self.speed_var, style="Sub.TLabel").pack(side=tk.RIGHT)

        progress = ttk.Progressbar(outer, variable=self.progress_var, maximum=100)
        progress.pack(fill=tk.X, pady=(6, 0))

        # ---- 日志
        log_box = ttk.LabelFrame(outer, text=" 日志 ", padding=(6, 4))
        log_box.pack(fill=tk.BOTH, expand=False, pady=(8, 0))
        self.log_text = ScrolledText(log_box, height=8, wrap="word", font=("Consolas", 9),
                                     state=tk.DISABLED, relief="flat")
        self.log_text.pack(fill=tk.BOTH, expand=True)

    def _build_advanced(self, frame: ttk.LabelFrame) -> None:
        ttk.Label(frame, text="Cookies：").grid(row=0, column=0, sticky="w")
        cookie_row = ttk.Frame(frame)
        cookie_row.grid(row=0, column=1, sticky="w")
        ttk.Label(cookie_row, text="读取浏览器").pack(side=tk.LEFT)
        combo = ttk.Combobox(
            cookie_row, textvariable=self.browser_var, width=12, state="readonly",
            values=[BROWSER_LABELS[b] for b in BROWSERS],
        )
        combo.pack(side=tk.LEFT, padx=(4, 10))
        combo.bind("<<ComboboxSelected>>", self._on_browser_change)
        self._browser_combo = combo
        ttk.Label(cookie_row, text="遇到“确认不是机器人”/年龄限制时使用", style="Sub.TLabel").pack(side=tk.LEFT)

        ttk.Label(frame, text="其它：").grid(row=1, column=0, sticky="w", pady=(8, 0))
        other = ttk.Frame(frame)
        other.grid(row=1, column=1, sticky="w", pady=(8, 0))
        ttk.Checkbutton(other, text="内嵌字幕", variable=self.subs_var).pack(side=tk.LEFT)
        ttk.Checkbutton(other, text="内嵌封面", variable=self.thumb_var).pack(side=tk.LEFT, padx=10)
        ttk.Checkbutton(other, text="写入元数据", variable=self.meta_var).pack(side=tk.LEFT)
        ttk.Label(other, text="分片并发").pack(side=tk.LEFT, padx=(14, 4))
        ttk.Spinbox(other, from_=1, to=16, width=4, textvariable=self.workers_var).pack(side=tk.LEFT)
        ttk.Checkbutton(other, text="启用 JS 运行时（一般不用开）", variable=self.js_var).pack(side=tk.LEFT, padx=(14, 0))

    # ------------------------------ 交互细节

    def _on_preset_change(self) -> None:
        preset = get_preset(self.preset_var.get())
        if preset.kind == "audio":
            self.status_var.set("仅音频：导出 M4A")
        elif preset.id == "h264":
            self.codec_var.set("h264")
        elif preset.id == "best":
            self.status_var.set("最高画质：不设分辨率下限")
        else:
            self.status_var.set(f"{preset.label} · {preset.detail}")

    def _toggle_advanced(self) -> None:
        if self.adv_visible.get():
            self.adv_frame.pack(fill=tk.X, pady=(4, 0))
        else:
            self.adv_frame.pack_forget()

    def _clear_url_hint(self, _event=None) -> None:
        if self._url_hint_shown:
            self._url_hint_shown = False
            self.url_text.delete("1.0", tk.END)
            self.url_text.configure(foreground="")

    def _paste_clipboard(self) -> None:
        try:
            text = self.root.clipboard_get()
        except tk.TclError:
            return
        self._url_hint_shown = False
        self.url_text.configure(foreground="")
        self.url_text.delete("1.0", tk.END)
        self.url_text.insert("1.0", text.strip())

    def _collect_urls(self) -> list[str]:
        raw = self.url_text.get("1.0", "end-1c")
        if self._url_hint_shown:
            return []
        urls: list[str] = []
        for line in raw.splitlines():
            for token in line.replace(",", " ").split():
                if looks_like_url(token):
                    urls.append(normalize_url(token))
        # 去重保序
        seen: set[str] = set()
        unique = []
        for url in urls:
            if url not in seen:
                seen.add(url)
                unique.append(url)
        return unique

    def _choose_dir(self) -> None:
        chosen = filedialog.askdirectory(initialdir=self.outdir_var.get() or str(Path.home()))
        if chosen:
            self.outdir_var.set(chosen)

    def _open_outdir(self) -> None:
        path = Path(self.outdir_var.get() or default_download_dir())
        path.mkdir(parents=True, exist_ok=True)
        try:
            if sys.platform == "win32":
                os.startfile(path)  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(path)])
            else:
                subprocess.Popen(["xdg-open", str(path)])
        except Exception as exc:
            messagebox.showerror(APP_TITLE, f"打不开目录：{exc}")

    def _on_proxy_auto(self) -> None:
        if self.proxy_auto_var.get():
            self.proxy_entry.configure(state=tk.DISABLED)
            self.proxy_var.set("")
        else:
            self.proxy_entry.configure(state=tk.NORMAL)

    def _detect_proxy(self) -> None:
        manual = None if self.proxy_auto_var.get() else (self.proxy_var.get().strip() or "")
        proxy = detect_proxy(manual)
        self.proxy_auto_var.set(False)
        self.proxy_entry.configure(state=tk.NORMAL)
        self.proxy_var.set(proxy or "none")
        self.status_var.set(f"检测到代理：{proxy}" if proxy else "没检测到代理（可手动填写）")

    def _on_browser_change(self, _event=None) -> None:
        label = self.browser_var.get()
        for key, value in BROWSER_LABELS.items():
            if value == label:
                self.browser_var.set(key)
                return

    # ------------------------------ 设置持久化

    def _load_settings(self) -> None:
        try:
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        self.outdir_var.set(data.get("outdir") or default_download_dir())
        self.preset_var.set(data.get("preset") if data.get("preset") in PRESETS else "1080")
        self.codec_var.set(data.get("codec") or "modern")
        self.proxy_auto_var.set(bool(data.get("proxy_auto", True)))
        self.proxy_var.set(data.get("proxy") or "")
        self.browser_var.set(data.get("browser") or "")
        self.playlist_var.set(bool(data.get("playlist", False)))
        self.subs_var.set(bool(data.get("subs", False)))
        self.thumb_var.set(bool(data.get("thumb", False)))
        self.meta_var.set(bool(data.get("meta", True)))
        self.workers_var.set(int(data.get("workers", 4) or 4))
        self.js_var.set(bool(data.get("js", False)))
        self._on_proxy_auto()
        label = BROWSER_LABELS.get(self.browser_var.get(), "不使用")
        self._browser_combo.set(label)
        self._on_preset_change()

    def _save_settings(self) -> None:
        data = {
            "outdir": self.outdir_var.get(),
            "preset": self.preset_var.get(),
            "codec": self.codec_var.get(),
            "proxy_auto": bool(self.proxy_auto_var.get()),
            "proxy": self.proxy_var.get(),
            "browser": self.browser_var.get(),
            "playlist": bool(self.playlist_var.get()),
            "subs": bool(self.subs_var.get()),
            "thumb": bool(self.thumb_var.get()),
            "meta": bool(self.meta_var.get()),
            "workers": int(self.workers_var.get() or 4),
            "js": bool(self.js_var.get()),
        }
        try:
            CONFIG_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass

    def _on_close(self) -> None:
        if self.worker and self.worker.is_alive():
            if not messagebox.askyesno(APP_TITLE, "还在下载，确定退出吗？"):
                return
            self.cancel_event.set()
        self._save_settings()
        self.root.destroy()

    # ------------------------------ 日志 / 事件

    def _log_welcome(self) -> None:
        self._log(f"yt-dlp 内核已就绪；默认下载目录：{default_download_dir()}")
        for problem in environment_problems():
            self._log(f"⚠ {problem}")
        detected = detect_proxy(None)
        self.env_badge.configure(text=f"代理：{detected}" if detected else "代理：未检测到")
        if not detected:
            self._log("⚠ 没检测到代理。国内网络直连 YouTube 通常不通，请在“代理”里填写，例如 http://127.0.0.1:7897")

    def _log(self, message: str) -> None:
        self.log_text.configure(state=tk.NORMAL)
        self.log_text.insert(tk.END, message.rstrip() + "\n")
        # 日志过长时截断，避免越跑越慢
        if int(self.log_text.index("end-1c").split(".")[0]) > 800:
            self.log_text.delete("1.0", "200.0")
        self.log_text.see(tk.END)
        self.log_text.configure(state=tk.DISABLED)

    # ------------------------------ 队列操作

    def _add_item(self, url: str) -> int:
        self.seq += 1
        seq = self.seq
        title = url if len(url) <= 70 else url[:67] + "…"
        self.tree.insert("", tk.END, iid=str(seq), values=(seq, title, "-", "等待中", "0%", "", ""))
        self.items[seq] = {"url": url, "title": title, "file": ""}
        return seq

    def _update_item(self, seq: int, **fields) -> None:
        values = list(self.tree.item(str(seq), "values"))
        order = ("no", "title", "spec", "status", "progress", "speed", "eta")
        for key, value in fields.items():
            if key in order:
                values[order.index(key)] = value
        self.tree.item(str(seq), values=values)

    # ------------------------------ 下载流程

    def start(self) -> None:
        if self.worker and self.worker.is_alive():
            messagebox.showinfo(APP_TITLE, "正在下载中，请等当前任务完成或点“取消当前”。")
            return
        urls = self._collect_urls()
        if not urls:
            messagebox.showwarning(APP_TITLE, "请先粘贴至少一个 YouTube 链接。")
            return
        outdir = self.outdir_var.get().strip() or default_download_dir()
        try:
            Path(outdir).mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            messagebox.showerror(APP_TITLE, f"保存目录不可用：{exc}")
            return
        self.outdir_var.set(outdir)
        self._save_settings()

        playlist = bool(self.playlist_var.get())
        jobs = [
            DownloadJob(
                url=url,
                output_dir=outdir,
                preset=self.preset_var.get(),
                codec_mode=self._codec_mode(),
                proxy=None if self.proxy_auto_var.get() else (self.proxy_var.get().strip() or ""),
                auto_proxy=bool(self.proxy_auto_var.get()),
                cookies_browser=self.browser_var.get() or None,
                playlist=playlist and (is_playlist_url(url) or playlist),
                embed_subs=bool(self.subs_var.get()),
                embed_thumbnail=bool(self.thumb_var.get()),
                embed_metadata=bool(self.meta_var.get()),
                max_workers=max(1, int(self.workers_var.get() or 1)),
                js_runtime=bool(self.js_var.get()),
            )
            for url in urls
        ]

        seqs = [self._add_item(url) for url in urls]
        self.start_btn.configure(state=tk.DISABLED)
        self.cancel_btn.configure(state=tk.NORMAL)
        self.cancel_event.clear()
        self.progress_var.set(0)
        self.status_var.set(f"共 {len(urls)} 个任务，开始处理…")
        self.worker = threading.Thread(
            target=self._worker_loop, args=(jobs, seqs), daemon=True
        )
        self.worker.start()

    def _codec_mode(self) -> str:
        preset = get_preset(self.preset_var.get())
        if preset.id == "h264":
            return CODEC_COMPAT
        return {"modern": CODEC_MODERN, "h264": CODEC_COMPAT, "small": CODEC_SMALLEST}.get(
            self.codec_var.get(), CODEC_MODERN
        )

    def cancel_current(self) -> None:
        if self.current:
            self.cancel_event.set()
            self.status_var.set("正在取消…（当前分片结束后停止）")

    # ---- 工作线程

    def _worker_loop(self, jobs: list[DownloadJob], seqs: list[int]) -> None:
        ok_count = 0
        for job, seq in zip(jobs, seqs):
            if self.cancel_event.is_set():
                self.events.put(("status", seq, {"status": "已取消"}))
                continue
            self.events.put(("start", seq, {"title": job.url}))
            downloader = YouTubeDownloader(
                job,
                on_progress=lambda payload, s=seq: self.events.put(("progress", s, payload)),
                on_log=lambda message, s=seq: self.events.put(("log", s, {"message": message})),
                cancel_event=self.cancel_event,
            )
            self.current = downloader
            self.current_seq = seq
            try:
                downloader.prepare()
                probe = downloader.probe(job.url)
                self.events.put(("info", seq, {
                    "title": probe.get("title") or job.url,
                    "kind": probe.get("kind"),
                    "count": probe.get("count") or 1,
                }))
                result = downloader.download()
                ok_count += 1
                self.events.put(("done", seq, {
                    "title": result.title or job.url,
                    "files": result.files,
                    "warnings": result.warnings,
                    "elapsed": result.elapsed,
                }))
            except DownloadCancelled:
                self.events.put(("status", seq, {"status": "已取消"}))
            except UserFacingError as exc:
                self.events.put(("failed", seq, {"message": str(exc)}))
            except Exception as exc:  # pragma: no cover
                self.events.put(("failed", seq, {"message": f"未预期错误：{exc}"}))
                self.events.put(("log", seq, {"message": traceback.format_exc()}))
            finally:
                self.current = None
                self.current_seq = None
        self.events.put(("all_done", 0, {"ok": ok_count, "total": len(jobs)}))

    # ---- 主线程消费事件

    def _drain_events(self) -> None:
        try:
            while True:
                kind, seq, payload = self.events.get_nowait()
                self._handle_event(kind, seq, payload)
        except queue.Empty:
            pass
        self.root.after(80, self._drain_events)

    def _handle_event(self, kind: str, seq: int, payload: dict) -> None:
        if kind == "log":
            self._log(payload.get("message", ""))
        elif kind == "start":
            self._update_item(seq, status="解析中…", progress="0%")
        elif kind == "info":
            title = payload.get("title") or ""
            if payload.get("kind") == "playlist":
                title = f"{title}（{payload.get('count')} 个视频）"
            self._update_item(seq, title=title if len(title) <= 70 else title[:67] + "…")
        elif kind == "progress":
            stage = payload.get("stage")
            if stage == "selected":
                self._update_item(seq, spec=payload.get("summary") or "-")
                self.status_var.set(f"选流：{payload.get('summary')}")
            elif stage == "downloading":
                percent = payload.get("percent") or 0
                self._update_item(
                    seq,
                    status="下载中",
                    progress=f"{percent:.0f}%",
                    speed=f"{human_size(payload.get('speed'))}/s" if payload.get("speed") else "",
                    eta=self._eta_text(payload.get("eta")),
                )
                self.progress_var.set(percent)
                self.speed_var.set(
                    f"{human_size(payload.get('downloaded'))} / {human_size(payload.get('total'))}"
                    + (f"  ·  {human_size(payload.get('speed'))}/s" if payload.get("speed") else "")
                )
            elif stage == "merging":
                self._update_item(seq, status="合并中…", progress="100%", speed="", eta="")
                self.status_var.set("正在用 ffmpeg 合并音视频…")
            elif stage == "postprocess":
                self._update_item(seq, status="后处理")
            elif stage == "retrying":
                self._update_item(seq, status=f"重试 {payload.get('attempt')}/{payload.get('total')}")
                self.status_var.set(
                    f"网络中断，{payload.get('delay', 0):.0f}s 后自动续传重试"
                )
            elif stage == "cancelled":
                self._update_item(seq, status="已取消")
        elif kind == "done":
            files = payload.get("files") or []
            self._update_item(
                seq,
                status="完成 ✔",
                progress="100%",
                speed="",
                eta="",
                title=(payload.get("title") or "")[:70],
            )
            for path in files:
                self._log(f"✔ 已保存：{path}")
            for warn in payload.get("warnings") or []:
                self._log(f"⚠ {warn}")
            self.progress_var.set(100)
            self.status_var.set(f"完成，用时 {payload.get('elapsed', 0):.1f}s")
        elif kind == "failed":
            message = payload.get("message", "")
            self._update_item(seq, status="失败 ✘")
            self._log(f"✘ 失败：{message}")
            self.status_var.set("有任务失败，详见日志")
        elif kind == "status":
            self._update_item(seq, status=payload.get("status", ""))
        elif kind == "all_done":
            total = payload.get("total") or 0
            ok = payload.get("ok") or 0
            self.start_btn.configure(state=tk.NORMAL)
            self.cancel_btn.configure(state=tk.DISABLED)
            self.speed_var.set("")
            self.status_var.set(f"全部结束：成功 {ok} / {total}")
            if total and ok == total:
                self.progress_var.set(100)

    @staticmethod
    def _eta_text(eta) -> str:
        if not eta:
            return ""
        try:
            eta = int(eta)
        except (TypeError, ValueError):
            return ""
        if eta >= 3600:
            return f"{eta // 3600}h{(eta % 3600) // 60:02d}m"
        return f"{eta // 60:02d}:{eta % 60:02d}"


def main() -> int:
    root = tk.Tk()
    try:
        root.tk.call("tk", "scaling", 1.25)
    except tk.TclError:
        pass
    App(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
