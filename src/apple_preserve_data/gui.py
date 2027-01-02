"""图形向导（tkinter，标准库自带，不新增依赖）。

门店操作员流程：右上角头像登录 → 插上线自动识别并体检 → 点「保资料下锁」一键完成
体检→扣积分→清理→复检→上报；全量备份为可选操作。
耗时操作（USB 通讯、备份、清理、HTTP）全部放后台线程，界面线程只通过队列收消息。

界面按平台自适应（见 ui_theme），整体参考苹果 App 设计语言：
iOS 浅灰底 + 大圆角白色卡片 + 胶囊主按钮 + 分组式信息层级；
标题栏不显示软件名称，主界面与登录面板均不出现服务器地址（地址仅内置/环境变量联调）。
"""

from __future__ import annotations

import asyncio
import logging
import math
import os
import queue
import sys
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk

from . import __version__, clean, config, device, update
from .config import DATA_DIR, build_supported
from .platform_api import (authorize, captcha_check, captcha_get, credits, login, logout,
                           me, report_result)
from .ui_theme import IS_MAC, build_fonts, colors, draw_avatar, draw_gear, setup_ttk

log = logging.getLogger("apd.gui")

RECHARGE_NOTE = ("积分按企业计费，余额不足时请扫码添加企业微信客服充值：\n"
                 "https://zeroonedefense.ltd")


def _asset_path(name: str) -> str:
    """资源文件定位：源码运行走包目录，PyInstaller 冻结运行走解包临时目录。"""
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, "assets", name)


def _load_qr_image() -> tk.PhotoImage | None:
    try:
        img = tk.PhotoImage(file=_asset_path("wechat-support-qr.png"))
        if img.height() > 320:  # 高分图缩一半，兼顾苹果屏清晰度与窗口尺寸
            img = img.subsample(2)
        return img
    except Exception:
        log.warning("充值二维码资源缺失，回退为文字指引")
        return None


def _round_rect_points(x1: float, y1: float, x2: float, y2: float, r: float,
                       steps: int = 8) -> list[float]:
    """沿四段圆弧采样生成圆角矩形顶点，配合 smooth 多边形得到饱满圆润的转角。"""
    r = max(1.0, min(r, (x2 - x1) / 2, (y2 - y1) / 2))
    pts: list[float] = []

    def arc(cx: float, cy: float, a0: float, a1: float) -> None:
        for i in range(steps + 1):
            a = math.radians(a0 + (a1 - a0) * i / steps)
            pts.append(cx + r * math.cos(a))
            pts.append(cy + r * math.sin(a))

    arc(x1 + r, y1 + r, 180, 270)   # 左上
    arc(x2 - r, y1 + r, 270, 360)   # 右上
    arc(x2 - r, y2 - r, 0, 90)      # 右下
    arc(x1 + r, y2 - r, 90, 180)    # 左下
    return pts


class _QueueLogHandler(logging.Handler):
    """把 apd / pymobiledevice3 的日志转发进界面日志区。"""

    def __init__(self, q: queue.Queue) -> None:
        super().__init__(level=logging.INFO)
        self.q = q
        self.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.q.put(("log", self.format(record)))
        except Exception:
            pass


class _IconButton(tk.Canvas):
    """右上角圆形图标按钮（齿轮/头像），带浅色悬停反馈。"""

    def __init__(self, master, c: dict, size: int, command) -> None:
        super().__init__(master, width=size, height=size, bg=c["header"],
                         highlightthickness=0, cursor="hand2")
        self.c = c
        self.size = size
        self._render = lambda cv, hover: None
        self._command = command
        self.bind("<Button-1>", lambda e: self._command())
        self.bind("<Enter>", lambda e: self._draw(True))
        self.bind("<Leave>", lambda e: self._draw(False))

    def set_renderer(self, render) -> None:
        self._render = render
        self._draw(False)

    def _draw(self, hover: bool) -> None:
        self.delete("all")
        if hover:
            self.create_oval(1, 1, self.size - 1, self.size - 1,
                             fill=self.c["hover"], outline="")
        self._render(self, hover)


class _Rounded(tk.Canvas):
    """大圆角白卡（平滑多边形手绘，Tk 8.6/9.x 通用），内部放一个等宽内容框。"""

    PAD = 2

    def __init__(self, master, c: dict) -> None:
        super().__init__(master, bg=c["window"], highlightthickness=0, bd=0)
        self.c = c
        self.radius = 18 if IS_MAC else 14
        self.inner = tk.Frame(self, bg=c["surface"])
        self._win = self.create_window(0, 0, anchor="nw", window=self.inner)
        self.bind("<Configure>", self._on_resize)
        self.inner.bind("<Configure>",
                        lambda e: self.configure(height=e.height + 2 * (self.PAD + self.radius)))

    def _on_resize(self, event) -> None:
        w, h, r = event.width, event.height, self.radius
        self.delete("bg")
        self._round(self.PAD, self.PAD + 3, w - self.PAD, h - self.PAD + 3, r,
                    fill=self.c["shadow"], outline="")
        self._round(self.PAD, self.PAD, w - self.PAD, h - self.PAD, r,
                    fill=self.c["surface"], outline=self.c["separator"])
        self.tag_lower("bg")
        inset = self.PAD + r
        self.coords(self._win, inset, inset)
        # 只约束宽度，高度交给内容自己撑开（inner 的 Configure 会回写画布高度），
        # 否则内容变多时会被钉死在旧高度上裁掉。
        self.itemconfigure(self._win, width=w - 2 * inset)

    def _round(self, x1: int, y1: int, x2: int, y2: int, r: int, **kw) -> None:
        self.create_polygon(_round_rect_points(x1, y1, x2, y2, r), smooth=True, tags="bg", **kw)


class _PillButton(tk.Canvas):
    """胶囊形主按钮（苹果风），支持 常态/悬停/禁用 三态与整行宽度自适应。"""

    def __init__(self, master, c: dict, f: dict, text: str, command,
                 height: int = 50) -> None:
        super().__init__(master, height=height, bg=c["surface"], highlightthickness=0,
                         cursor="hand2")
        self.c, self.f = c, f
        self.text = text
        self._command = command
        self.enabled = True
        self._hover = False
        self.bind("<Configure>", lambda e: self._draw())
        self.bind("<Enter>", lambda e: self._set_hover(True))
        self.bind("<Leave>", lambda e: self._set_hover(False))
        self.bind("<Button-1>", lambda e: self._command() if self.enabled else None)

    def configure_state(self, enabled: bool, text: str | None = None) -> None:
        self.enabled = enabled
        if text is not None:
            self.text = text
        self._draw()

    def _set_hover(self, hover: bool) -> None:
        if self._hover != hover:
            self._hover = hover
            self._draw()

    def _draw(self) -> None:
        w, h = self.winfo_width(), int(self.cget("height"))
        if w < 10:
            return
        self.delete("all")
        r = h / 2
        if not self.enabled:
            fill, fg = self.c["inset"], self.c["placeholder"]
        elif self._hover:
            fill, fg = self.c["accent_hover"], "#FFFFFF"
        else:
            fill, fg = self.c["accent"], "#FFFFFF"
        self.create_polygon(_round_rect_points(0, 0, w, h, r), smooth=True, fill=fill, outline="")
        self.create_text(w // 2, h // 2, text=self.text, fill=fg, font=self.f["cta"])


def _photo_from_b64(raw: str, size: tuple[int, int] | None = None) -> tk.PhotoImage:
    """Tk 的图片控件不认 JPEG，平台滑块底图恰是 JPEG：内存里转 PNG 再装载。

    Pillow 是 pymobiledevice3 的既有依赖，不新增打包负担。
    size 给定时同步缩放显示（提交坐标仍按原图像素换算）。
    """
    import base64 as b64
    import io
    from PIL import Image
    if raw.startswith("data:"):
        raw = raw.split(",", 1)[1]
    if raw.startswith("iVBOR") and size is None:  # PNG 的 base64 魔数，直接装载
        return tk.PhotoImage(data=raw)
    img = Image.open(io.BytesIO(b64.b64decode(raw)))
    if size is not None and img.size != size:
        img = img.resize(size, Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return tk.PhotoImage(data=b64.b64encode(buf.getvalue()).decode())


class _SliderCaptcha(tk.Frame):
    """内嵌滑块验证：底图+拼图，按住轨道滑块拖合缺口，通过后回调一次性 token。

    轨迹口径对齐管理台 SliderCaptcha.vue：坐标按原图像素提交，y 恒为 0，
    t 为相对起始毫秒，type 取 start/move/end；服务端二次校验通过即拿 captchaToken。
    """

    HANDLE = 36
    DISPLAY_W = 320  # 底图按原图 600px 直铺太大，缩到约一半显示，提交时换算回原图像素

    def __init__(self, master, c: dict, f: dict, on_ok) -> None:
        super().__init__(master, bg=c["surface"])
        self.c, self.f, self.on_ok = c, f, on_ok
        self.data = None
        self.done = False
        self._loading = False
        self.canvas = tk.Canvas(self, bg=c["surface"], highlightthickness=0)
        self.canvas.pack()  # 不拉伸铺满，画布按图片实际宽度在面板里居中
        self.status = tk.Label(self, text="正在加载验证码…", bg=c["surface"],
                               fg=c["secondary"], font=f["small"], anchor="center")
        self.status.pack(fill="x", pady=(4, 0))
        self.canvas.bind("<Button-1>", self._down)
        self.canvas.bind("<B1-Motion>", self._move)
        self.canvas.bind("<ButtonRelease-1>", self._up)
        self._q: queue.Queue = queue.Queue()
        self.after(120, self._tick)
        self.load()

    def _tick(self) -> None:
        if not self.winfo_exists():
            return
        try:
            while True:
                kind, payload = self._q.get_nowait()
                if kind == "loaded":
                    self._render(payload)
                elif kind == "load_fail":
                    self._loading = False
                    self.status.configure(text=f"验证码加载失败，点击或稍候自动重试（{payload}）",
                                          fg=self.c["err"])
                    # 生产链路偶发 TLS 握手超时，自动重试一次即可恢复，不必让用户关窗重开
                    self.after(3000, self.load)
                elif kind == "ok":
                    self.done = True
                    self.status.configure(text="验证通过，请点击「登录」", fg=self.c["ok"])
                    self.on_ok(payload)
                elif kind == "check_fail":
                    self.status.configure(text=f"{payload}，正在换一张…", fg=self.c["err"])
                    self.after(800, self.load)
        except queue.Empty:
            pass
        self.after(120, self._tick)

    def load(self) -> None:
        if self._loading:
            return
        self._loading = True
        self.done = False
        self.status.configure(text="正在加载验证码…", fg=self.c["secondary"])

        def fetch():
            try:
                self._q.put(("loaded", captcha_get()))
            except Exception as exc:
                self._q.put(("load_fail", str(exc)))

        threading.Thread(target=fetch, daemon=True).start()

    def _render(self, d: dict) -> None:
        self._loading = False
        if not self.winfo_exists():
            return
        self.data = d
        nw, nh = int(d["backgroundImageWidth"]), int(d["backgroundImageHeight"])
        self._scale = min(1.0, self.DISPLAY_W / nw)
        dw, dh = max(1, round(nw * self._scale)), max(1, round(nh * self._scale))
        tw, th = int(d["templateImageWidth"]), int(d["templateImageHeight"])
        self._bg_img = _photo_from_b64(d["backgroundImage"], size=(dw, dh))
        self._piece_img = _photo_from_b64(d["templateImage"],
                                          size=(max(1, round(tw * self._scale)),
                                                max(1, round(th * self._scale))))
        self._bgw = dw
        self._h = dh
        self._left = 0
        self.canvas.configure(width=self._bgw, height=self._h + self.HANDLE + 8)
        self.canvas.delete("all")
        self.canvas.create_image(0, 0, image=self._bg_img, anchor="nw")
        self._piece = self.canvas.create_image(0, 0, image=self._piece_img, anchor="nw")
        self.canvas.create_rectangle(0, self._h + 8, self._bgw, self._h + 8 + self.HANDLE,
                                     fill=self.c["inset"], outline=self.c["separator"])
        self._handle = self.canvas.create_rectangle(0, self._h + 8, self.HANDLE,
                                                    self._h + 8 + self.HANDLE,
                                                    fill=self.c["accent"], outline="")
        self.canvas.create_text(self._bgw // 2, self._h + 8 + self.HANDLE // 2,
                                text="按住滑块拖动，拼合缺口", fill=self.c["placeholder"],
                                font=self.f["small"])
        self.status.configure(text="拖动下方滑块拼合缺口", fg=self.c["secondary"])

    def _active(self, ev) -> bool:
        return (self.data is not None and not self.done and not self._loading
                and ev.y >= self._h + 4)

    def _down(self, ev) -> None:
        if self.data is None:
            self.load()
            return
        if not self._active(ev) or ev.x > self._left + self.HANDLE + 4:
            return
        self._drag_dx = ev.x - self._left
        self._start_wall = int(time.time() * 1000)
        self._points = [{"x": self._left, "y": 0, "t": 0, "type": "start"}]

    def _move(self, ev) -> None:
        if not self._active(ev) or not hasattr(self, "_drag_dx"):
            return
        left = max(0, min(self._bgw - self.HANDLE, ev.x - self._drag_dx))
        if left == self._left:
            return
        self._left = left
        self.canvas.coords(self._piece, left, 0)
        self.canvas.coords(self._handle, left, self._h + 8, left + self.HANDLE,
                           self._h + 8 + self.HANDLE)
        self._points.append({"x": left, "y": 0,
                             "t": int(time.time() * 1000) - self._start_wall, "type": "move"})

    def _up(self, _ev) -> None:
        if not hasattr(self, "_drag_dx") or self.done:
            return
        del self._drag_dx
        d = self.data
        now = int(time.time() * 1000)
        self._points.append({"x": self._left, "y": 0,
                             "t": now - self._start_wall, "type": "end"})
        k = 1.0 / getattr(self, "_scale", 1.0)
        track = {
            "bgImageWidth": d["backgroundImageWidth"], "bgImageHeight": d["backgroundImageHeight"],
            "templateImageWidth": d["templateImageWidth"], "templateImageHeight": d["templateImageHeight"],
            "startTime": self._start_wall, "stopTime": now,
            "left": round(self._left * k), "top": 0,
            "trackList": [{"x": round(p["x"] * k), "y": 0, "t": p["t"], "type": p["type"]}
                          for p in self._points],
        }
        self.status.configure(text="正在校验…", fg=self.c["secondary"])

        def check():
            try:
                res = captcha_check(d["id"], track)
                self._q.put(("ok", res.get("captchaToken")))
            except Exception as exc:
                self._q.put(("check_fail", str(exc)))

        threading.Thread(target=check, daemon=True).start()


class _LoginDialog(tk.Toplevel):
    """登录面板：账号 + 密码 + 登录/取消，错误就地展示，不出现任何服务器信息。"""

    def __init__(self, master) -> None:
        super().__init__(master)
        self.wizard: ApdWizard = master
        c, f = master.c, master.f
        self.title("")
        self.configure(bg=c["surface"], highlightthickness=1, highlightbackground=c["separator"],
                       highlightcolor=c["separator"])
        self.resizable(False, False)
        self.transient(master)
        self.grab_set()

        icon = tk.Canvas(self, width=56, height=56, bg=c["surface"], highlightthickness=0)
        icon.pack(pady=(26, 4))
        draw_avatar(icon, 56, c, False)
        tk.Label(self, text="登录平台账号", bg=c["surface"], fg=c["text"], font=f["title"]).pack()
        tk.Label(self, text="登录后即可查看积分并执行保资料下锁",
                 bg=c["surface"], fg=c["secondary"], font=f["small"], wraplength=300).pack(pady=(4, 18))

        fields = tk.Frame(self, bg=c["surface"])
        fields.pack(fill="x", padx=40)
        self.username = ttk.Entry(fields, width=36)
        self.username.pack(fill="x", pady=(0, 10), ipady=3)
        self.username.configure(font=f["base"])
        self.password = ttk.Entry(fields, width=36, show="*")
        self.password.pack(fill="x", pady=(0, 6), ipady=3)
        self._placeholders = {self.username: "账号"}
        for entry, ph in self._placeholders.items():
            self._install_placeholder(entry, ph)

        self.error_label = tk.Label(self, text="", bg=c["surface"], fg=c["err"], font=f["small"],
                                    wraplength=320, justify="left")
        self.error_label.pack(pady=(2, 0))

        self.captcha_token = None
        self.captcha = _SliderCaptcha(self, c, f, self._on_captcha_ok)

        btns = tk.Frame(self, bg=c["surface"])
        self.btns_frame = btns
        btns.pack(fill="x", padx=40, pady=(12, 8))
        self.btn_ok = _PillButton(btns, c, f, "登 录", self._submit, height=44)
        self.btn_ok.pack(fill="x")
        cancel = tk.Label(self, text="取消", bg=c["surface"], fg=c["secondary"], font=f["small"],
                          cursor="hand2")
        cancel.pack(pady=(2, 22))
        cancel.bind("<Button-1>", lambda e: self.destroy())

        self.bind("<Return>", lambda e: self._submit())
        self.bind("<Escape>", lambda e: self.destroy())
        self.username.focus_set()
        self._center()

    def _install_placeholder(self, entry, ph: str) -> None:
        """占位词以灰色文本显示，聚焦或粘贴时清空；失焦且为空时回填。"""
        c = self.wizard.c

        def hide(_=None):
            if getattr(entry, "_ph_on", False):
                entry.delete(0, "end")
                entry._ph_on = False
                entry.configure(foreground=c["text"])

        def show(_=None):
            if entry.get() == "":
                entry.insert(0, ph)
                entry._ph_on = True
                entry.configure(foreground=c["placeholder"])

        entry.bind("<FocusIn>", hide)
        entry.bind("<<Paste>>", hide, add="+")
        entry.bind("<FocusOut>", show)
        show()

    def _submit(self) -> None:
        if self.wizard.busy:
            return
        u = "" if getattr(self.username, "_ph_on", False) else self.username.get().strip()
        if u in self._placeholders.values():
            u = ""
        if not u or not self.password.get() or self.password.get() == "*hidden*":
            self.show_error("请输入账号和密码。")
            return
        self.wizard.on_login_submit(u, self.password.get(), self, self.captcha_token)

    def _center(self) -> None:
        self.update_idletasks()
        m = self.wizard
        x = m.winfo_rootx() + (m.winfo_width() - self.winfo_reqwidth()) // 2
        y = m.winfo_rooty() + (m.winfo_height() - self.winfo_reqheight()) // 3
        self.geometry(f"+{max(x, 0)}+{max(y, 0)}")

    def set_busy(self, busy: bool) -> None:
        self.btn_ok.configure_state(not busy, "登录中…" if busy else "登 录")

    def show_error(self, msg: str) -> None:
        self.error_label.configure(text=f"登录失败：{msg}")
        if "滑块" in msg:
            if not self.captcha.winfo_ismapped():
                self.captcha.pack(fill="x", padx=40, pady=(6, 0), before=self.btns_frame)
                self._center()
            else:
                self.captcha.load()
        self.password.focus_set()

    def _on_captcha_ok(self, token: str | None) -> None:
        self.captcha_token = token
        self.error_label.configure(text="")


class _SettingsDialog(tk.Toplevel):
    """设置：版本信息与充值指引。服务器地址不在此暴露（仅内置默认/环境变量联调）。"""

    def __init__(self, master) -> None:
        super().__init__(master)
        self.wizard: ApdWizard = master
        c, f = master.c, master.f
        self.title("")
        self.configure(bg=c["surface"], highlightthickness=1, highlightbackground=c["separator"],
                       highlightcolor=c["separator"])
        self.resizable(False, False)
        self.transient(master)
        self.grab_set()

        tk.Label(self, text="设置", bg=c["surface"], fg=c["text"], font=f["title"]).pack(pady=(24, 14))
        card = tk.Frame(self, bg=c["inset"], highlightthickness=1, highlightbackground=c["separator"])
        card.pack(fill="x", padx=28, pady=(0, 10))
        row1 = tk.Frame(card, bg=c["inset"])
        row1.pack(fill="x", padx=14, pady=10)
        tk.Label(row1, text="当前版本", bg=c["inset"], fg=c["text"], font=f["base"]).pack(side="left")
        tk.Label(row1, text=f"v{__version__}", bg=c["inset"], fg=c["secondary"],
                 font=f["base"]).pack(side="right")
        row2 = tk.Frame(card, bg=c["inset"])
        row2.pack(fill="x", padx=14, pady=(0, 10))
        tk.Label(row2, text="检查线上更新", bg=c["inset"], fg=c["text"], font=f["base"]).pack(side="left")
        ttk.Button(row2, text="检查", command=self._check_update).pack(side="right")

        tk.Label(self, text="扫码添加企业微信客服充值（积分按企业计费）",
                 bg=c["surface"], fg=c["secondary"], font=f["small"],
                 wraplength=340, justify="center").pack(pady=(6, 6))
        self._qr_img = _load_qr_image()
        if self._qr_img is not None:
            tk.Label(self, image=self._qr_img, bg=c["surface"]).pack(pady=(0, 4))
        else:
            tk.Label(self, text=RECHARGE_NOTE, bg=c["surface"], fg=c["secondary"],
                     font=f["small"], wraplength=340, justify="left").pack(padx=28, anchor="w")
        close = tk.Label(self, text="关闭", bg=c["surface"], fg=c["accent"], font=f["base"],
                         cursor="hand2")
        close.pack(pady=(0, 20))
        close.bind("<Button-1>", lambda e: self.destroy())

        self.bind("<Escape>", lambda e: self.destroy())
        self._center()

    def _center(self) -> None:
        self.update_idletasks()
        m = self.wizard
        x = m.winfo_rootx() + (m.winfo_width() - self.winfo_reqwidth()) // 2
        y = m.winfo_rooty() + (m.winfo_height() - self.winfo_reqheight()) // 3
        self.geometry(f"+{max(x, 0)}+{max(y, 0)}")

    def _check_update(self) -> None:
        self.wizard._spawn("update", self.wizard._work_check_update, marks_busy=False)
        self.wizard._append_log("正在检查更新…")


class _RechargeDialog(tk.Toplevel):
    """充值指引弹窗：直接展示企业微信客服二维码。"""

    def __init__(self, master) -> None:
        super().__init__(master)
        self.wizard: ApdWizard = master
        c, f = master.c, master.f
        self.title("")
        self.configure(bg=c["surface"], highlightthickness=1, highlightbackground=c["separator"],
                       highlightcolor=c["separator"])
        self.resizable(False, False)
        self.transient(master)
        self.grab_set()

        tk.Label(self, text="充值指引", bg=c["surface"], fg=c["text"], font=f["title"]).pack(pady=(24, 6))
        tk.Label(self, text="积分按企业计费，扫码添加企业微信客服充值",
                 bg=c["surface"], fg=c["secondary"], font=f["small"], wraplength=340).pack()
        self._qr_img = _load_qr_image()
        if self._qr_img is not None:
            tk.Label(self, image=self._qr_img, bg=c["surface"]).pack(pady=(12, 4))
        else:
            tk.Label(self, text=RECHARGE_NOTE, bg=c["surface"], fg=c["secondary"],
                     font=f["small"], wraplength=340, justify="left").pack(padx=28, anchor="w")
        close = tk.Label(self, text="关闭", bg=c["surface"], fg=c["accent"], font=f["base"],
                         cursor="hand2")
        close.pack(pady=(6, 20))
        close.bind("<Button-1>", lambda e: self.destroy())
        self.bind("<Escape>", lambda e: self.destroy())
        self.update_idletasks()
        m = self.wizard
        x = m.winfo_rootx() + (m.winfo_width() - self.winfo_reqwidth()) // 2
        y = m.winfo_rooty() + max((m.winfo_height() - self.winfo_reqheight()) // 3, 0)
        self.geometry(f"+{max(x, 0)}+{max(y, 0)}")


class ApdWizard(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.c = colors()
        self.title("")  # 标题栏不出现软件名称，只保留系统窗口按钮
        self.configure(bg=self.c["window"])
        self.geometry("760x720")
        self.minsize(640, 560)
        self.f = build_fonts(self)
        setup_ttk(self, self.c, self.f)

        self.q: queue.Queue = queue.Queue()
        self.busy = False
        self._busy_tags: dict[str, int] = {}
        self.logged_in = False
        self.account_name = ""
        self.last_credits = "?"
        self.device_state: dict | None = None   # 最近一次体检结果
        self.preflight: dict | None = None
        self.build_ok = False
        self._clean_done = False
        self._pending_clean = False
        self._cur_udid = ""
        self._backup_running = False
        self._last_device_sig = None
        self._login_dialog: _LoginDialog | None = None
        self._settings_dialog: _SettingsDialog | None = None
        self._recharge_dialog: _RechargeDialog | None = None

        self._build_ui()
        root = logging.getLogger()
        root.setLevel(logging.INFO)
        root.addHandler(_QueueLogHandler(self.q))
        self.after(150, self._poll)
        self._spawn("update", self._work_check_update, marks_busy=False)
        self.refresh_devices(auto=True)
        self.after(6000, self._auto_scan_loop)

    # ---------- 界面搭建 ----------

    def _build_ui(self) -> None:
        c, f = self.c, self.f

        header = tk.Frame(self, bg=c["header"], height=52)
        header.pack(fill="x")
        header.pack_propagate(False)
        self.account_label = tk.Label(header, text="", bg=c["header"], fg=c["secondary"], font=f["base"])
        self.btn_avatar = _IconButton(header, c, 36, self.on_avatar)
        self.btn_settings = _IconButton(header, c, 30, self.on_settings)
        self.btn_settings.pack(side="right", padx=(0, 18), pady=10)
        self.btn_avatar.pack(side="right", padx=(0, 10), pady=8)
        self.account_label.pack(side="right")
        self.btn_settings.set_renderer(lambda cv, hover: draw_gear(cv, cv.size, c))
        self._redraw_avatar()

        content = tk.Frame(self, bg=c["window"])
        content.pack(fill="both", expand=True, padx=26, pady=(10, 14))

        # 主卡：设备信息 + 一键执行
        self.main_card = _Rounded(content, c)
        self.main_card.pack(fill="x")
        card = self.main_card.inner

        dev_row = tk.Frame(card, bg=c["surface"])
        dev_row.pack(fill="x", padx=18, pady=(18, 6))
        self.dev_icon = tk.Canvas(dev_row, width=46, height=46, bg=c["surface"], highlightthickness=0)
        self.dev_icon.pack(side="left", padx=(0, 12))
        dev_col = tk.Frame(dev_row, bg=c["surface"])
        dev_col.pack(side="left", fill="x", expand=True)
        self.dev_name = tk.Label(dev_col, text="未检测到设备", bg=c["surface"], fg=c["text"],
                                 font=f["headline"], anchor="w")
        self.dev_name.pack(anchor="w")
        self.dev_sub = tk.Label(dev_col, text="用数据线连接 iPhone，并允许信任本机", bg=c["surface"],
                                fg=c["secondary"], font=f["small"], anchor="w")
        self.dev_sub.pack(anchor="w")
        self.dev_status = tk.Label(dev_row, text="", bg=c["surface"], fg=c["secondary"], font=f["small"])
        self.dev_status.pack(side="right")
        self._draw_device_icon(False)

        self.combo_wrap = tk.Frame(card, bg=c["surface"])
        self.device_combo = ttk.Combobox(self.combo_wrap, state="readonly", values=[])
        self.device_combo.bind("<<ComboboxSelected>>", lambda e: self._on_device_selected())

        self.sep = tk.Frame(card, bg=c["separator"], height=1)
        self.sep.pack(fill="x", padx=18, pady=(10, 0))

        self.conclusion = tk.Label(card, text="连接设备后会自动完成体检，确认版本与监管状态。",
                                   bg=c["surface"], fg=c["secondary"], font=f["base"],
                                   wraplength=560, justify="left", anchor="w")
        self.conclusion.pack(fill="x", padx=18, pady=(12, 4))

        self.btn_main = _PillButton(card, c, f, "保资料下锁", self.on_main)
        self.btn_main.pack(fill="x", padx=18, pady=(14, 6), ipady=2)
        self.hint_label = tk.Label(card, text="", bg=c["surface"], fg=c["placeholder"],
                                   font=f["small"], anchor="w", wraplength=560, justify="left")
        self.hint_label.pack(fill="x", padx=18)

        link_row = tk.Frame(card, bg=c["surface"])
        link_row.pack(fill="x", padx=18, pady=(12, 16))
        self.backup_link = tk.Label(link_row, text="先做一次全量备份到电脑（可选）", bg=c["surface"],
                                    fg=c["accent"], font=f["small"], cursor="hand2")
        self.backup_link.pack(side="left")
        self.backup_link.bind("<Button-1>", lambda e: self.on_backup())
        self.recheck_link = tk.Label(link_row, text="重新检查", bg=c["surface"],
                                     fg=c["accent"], font=f["small"], cursor="hand2")
        self.recheck_link.pack(side="left", padx=(16, 0))
        self.recheck_link.bind("<Button-1>", lambda e: self._on_reinspect())
        self.backup_status = tk.Label(link_row, text="", bg=c["surface"], fg=c["secondary"],
                                      font=f["small"])
        self.backup_status.pack(side="right")

        # 日志卡（可折叠）
        logbar = tk.Frame(content, bg=c["window"])
        logbar.pack(fill="x", pady=(14, 4))
        self.log_toggle = tk.Label(logbar, text="▸ 运行日志", bg=c["window"], fg=c["secondary"],
                                   font=f["small"], cursor="hand2")
        self.log_toggle.pack(side="left", padx=6)
        self.log_toggle.bind("<Button-1>", lambda e: self._toggle_log())
        self.log_card = _Rounded(content, c)
        self.log_text = tk.Text(self.log_card.inner, height=7, state="disabled", wrap="word",
                                bg=c["surface"], fg=c["secondary"], relief="flat", font=f["mono"],
                                highlightthickness=0, padx=14, pady=10)
        self.log_text.pack(fill="both", expand=True)
        self._log_visible = False

        self._refresh_buttons()

    def _draw_device_icon(self, active: bool) -> None:
        c = self.c
        cv = self.dev_icon
        cv.delete("all")
        cv.create_oval(1, 1, 45, 45, fill=c["accent_soft"] if active else c["inset"], outline="")
        col = c["accent"] if active else c["secondary"]
        x0, y0, x1, y1 = 16, 12, 30, 34
        cv.create_rectangle(x0, y0, x1, y1, outline=col, width=2)
        cv.create_line(x0 + 4, y1 - 3, x1 - 4, y1 - 3, fill=col, width=1)

    # ---------- 右上角登录/账号 ----------

    def _redraw_avatar(self) -> None:
        c = self.c
        logged_in = self.logged_in

        def render(cv: tk.Canvas, hover: bool) -> None:
            draw_avatar(cv, cv.size, c, logged_in)

        self.btn_avatar.set_renderer(render)

    def on_avatar(self) -> None:
        if not self.logged_in:
            if self._login_dialog is None or not self._login_dialog.winfo_exists():
                self._login_dialog = _LoginDialog(self)
            else:
                self._login_dialog.lift()
            return
        menu = tk.Menu(self, tearoff=0)
        menu.add_command(label=f"账号：{self.account_name}", state="disabled")
        menu.add_command(label=f"可用积分：{self.last_credits}", state="disabled")
        menu.add_separator()
        menu.add_command(label="刷新积分", command=self.on_refresh_credits)
        menu.add_command(label="充值指引", command=self.on_recharge)
        menu.add_separator()
        menu.add_command(label="退出登录", command=self.on_logout)
        x = self.btn_avatar.winfo_rootx() - 120
        y = self.btn_avatar.winfo_rooty() + self.btn_avatar.winfo_height() + 6
        menu.tk_popup(max(x, 0), y)

    def on_refresh_credits(self) -> None:
        if self.logged_in and not self.busy:
            self._spawn("credits", lambda: credits().get("credits", "?"), marks_busy=False)

    def on_settings(self) -> None:
        if self._settings_dialog is None or not self._settings_dialog.winfo_exists():
            self._settings_dialog = _SettingsDialog(self)
        else:
            self._settings_dialog.lift()

    def on_recharge(self) -> None:
        if self._recharge_dialog is None or not self._recharge_dialog.winfo_exists():
            self._recharge_dialog = _RechargeDialog(self)
        else:
            self._recharge_dialog.lift()

    def on_login_submit(self, username: str, password: str, dialog: _LoginDialog,
                        captcha_token: str | None = None) -> None:
        def work():
            login(username, password, captcha_token)
            info = me()
            bal = credits()
            return info.get("username", username), bal.get("credits", "?")

        dialog.set_busy(True)
        self._spawn("login", work)

    def _set_login_ui(self, credits_n=None) -> None:
        if credits_n is not None:
            self.last_credits = credits_n
        self.account_label.configure(text=f"{self.account_name} · 积分 {self.last_credits}")
        self._redraw_avatar()

    # ---------- 通用后台执行 ----------

    def _spawn(self, tag: str, work, marks_busy: bool = True) -> None:
        if marks_busy:
            self._busy_tags[tag] = self._busy_tags.get(tag, 0) + 1
            self._set_busy(True)

        def runner():
            try:
                payload = work()
                self.q.put((tag, payload))
            except Exception as exc:
                log.exception("后台任务 %s 异常", tag)
                self.q.put((tag + "_err", str(exc)))
        threading.Thread(target=runner, daemon=True).start()

    def _set_busy(self, busy: bool) -> None:
        self.busy = busy
        self.btn_main.configure_state(not busy, "处理中，请稍候…" if busy else "保资料下锁")
        self._refresh_buttons()

    def _refresh_buttons(self) -> None:
        self._update_hint()

    def _update_hint(self) -> None:
        udid = self._selected_udid()
        if self.busy:
            text = "正在执行，请勿断开数据线或操作手机。"
        elif not udid:
            text = "连接 iPhone 后会自动识别并体检；设备列表每 8 秒自动刷新。"
        elif not self.logged_in:
            text = "点击右上角头像登录平台账号后即可执行。"
        elif self.device_state is None:
            text = "正在自动体检，请稍候…"
        elif not self.build_ok:
            text = "当前 iOS 版本尚未通过真机验证，暂不能执行。"
        elif self.preflight and self.preflight.get("level") == "no-supervision":
            text = "该设备没有监管残留，无需执行，也不会扣积分。"
        else:
            text = "点击后将自动完成：体检确认 → 扣 1 积分 → 清理监管残留 → 复检上报。"
        self.hint_label.configure(text=text)

    def _append_log(self, text: str) -> None:
        self.log_text.configure(state="normal")
        self.log_text.insert("end", time.strftime("[%H:%M:%S] ") + text + "\n")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _set_conclusion(self, text: str) -> None:
        self.conclusion.configure(text=text)

    def _selected_udid(self) -> str:
        return self.device_combo.get().strip()

    def _auto_scan_loop(self) -> None:
        try:
            # 每轮都重扫：换机场景下选择框里残留的是已拔走的旧设备，
            # 若只在空选择时扫描，新设备永远识别不到（真机反馈 bug）
            if not self.busy:
                self.refresh_devices(auto=True)
        finally:
            self.after(8000, self._auto_scan_loop)

    def _poll(self) -> None:
        try:
            while True:
                tag, payload = self.q.get_nowait()
                if tag == "log":
                    self._append_log(payload)
                    continue
                busy_tag = tag[:-4] if tag.endswith("_err") else tag
                try:
                    self._dispatch(tag, payload)
                finally:
                    if self._busy_tags.get(busy_tag):
                        self._busy_tags[busy_tag] -= 1
                    if not any(self._busy_tags.values()):
                        self.busy = False
                        self.btn_main.configure_state(True, "保资料下锁")
                        self._refresh_buttons()
        except queue.Empty:
            pass
        self.after(150, self._poll)

    def _dispatch(self, tag: str, payload) -> None:
        if tag == "update":
            if payload:
                self._append_log(f"发现新版本 {payload['version']}（当前 {payload['current']}），"
                                 f"请到 {payload.get('url', '官网')} 下载更新。{payload.get('notes', '')}")
                messagebox.showinfo("更新提示",
                                    f"发现新版本 {payload['version']}（当前 {payload['current']}）。\n"
                                    f"请到官网下载页更新：{payload.get('url', '')}", parent=self)
        elif tag == "update_err":
            pass  # 更新检查失败静默
        elif tag == "login":
            self.logged_in = True
            self.account_name = payload[0]
            self._set_login_ui(payload[1])
            if self._login_dialog is not None and self._login_dialog.winfo_exists():
                self._login_dialog.destroy()
            self._append_log("登录成功。")
            self._refresh_buttons()
        elif tag == "login_err":
            self._append_log(f"登录失败：{payload}")
            if self._login_dialog is not None and self._login_dialog.winfo_exists():
                self._login_dialog.set_busy(False)
                self._login_dialog.show_error(payload)
            else:
                messagebox.showerror("登录失败", payload)
        elif tag == "devices":
            sig = tuple(payload)
            if sig != self._last_device_sig:
                self._last_device_sig = sig
                self._append_log(f"检测到 {len(payload)} 台设备。" if payload
                                 else "未检测到 USB 连接的苹果设备。")
            self.device_combo.configure(values=payload)
            cur = self._selected_udid()
            if len(payload) > 1:
                if not self.combo_wrap.winfo_ismapped():
                    self.combo_wrap.pack(fill="x", before=self.sep, pady=(2, 4))
                if cur not in payload:
                    self.device_combo.current(0)
                    self._on_device_selected()
                elif self.device_state is None and cur:
                    self._start_inspect(cur)
                self._set_conclusion("检测到多台设备，请在下拉框中选择要处理的机型。")
            elif payload:
                self.combo_wrap.pack_forget()
                self.device_combo.set(payload[0])
                self._on_device_selected()
            else:
                self.combo_wrap.pack_forget()
                self.device_combo.set("")
                self._reset_device_view()
        elif tag == "devices_err":
            self._append_log(f"读取设备列表失败：{payload}")
        elif tag == "inspect":
            self._show_inspect(payload)
        elif tag == "inspect_err":
            self.dev_status.configure(text="体检失败", fg=self.c["err"])
            self._append_log(f"体检失败：{payload}")
            if "Device not found" in str(payload):
                # 选中的设备已被拔走：清掉过期选择并立即重扫，等新设备接上自动体检
                self._reset_device_view()
                self.device_combo.set("")
                self.refresh_devices(auto=True)
        elif tag == "backup":
            self._backup_running = False
            self.backup_status.configure(text="备份完成", fg=self.c["ok"])
            self._append_log("全量备份完成。")
        elif tag == "backup_err":
            self._backup_running = False
            self.backup_status.configure(text="备份失败，可重试", fg=self.c["err"])
            self._append_log(f"备份失败：{payload}")
        elif tag == "clean":
            self._show_clean_result(payload)
        elif tag == "clean_need_backup":
            self._ask_full_backup(payload)
        elif tag == "clean_err":
            self._backup_running = False
            self._append_log(f"清理流程中断：{payload}")
            if "积分" in payload:
                self._append_log("提示：请先充值积分后重试。")
                messagebox.showerror("积分不足", "该企业积分不足，请充值后重试。", parent=self)
        elif tag == "credits":
            if self.logged_in:
                self._set_login_ui(payload)
        elif tag.endswith("_err"):
            self._append_log(f"后台任务 {tag} 失败：{payload}")

    # ---------- 设备与体检 ----------

    def _reset_device_view(self) -> None:
        self.device_state = None
        self.preflight = None
        self.build_ok = False
        self._clean_done = False
        self._pending_clean = False
        self._cur_udid = ""
        self._draw_device_icon(False)
        self.dev_name.configure(text="未检测到设备")
        self.dev_sub.configure(text="用数据线连接 iPhone，并允许信任本机")
        self.dev_status.configure(text="")
        self._set_conclusion("连接设备后会自动完成体检，确认版本与监管状态。")

    def _on_device_selected(self) -> None:
        udid = self._selected_udid()
        if not udid:
            self._reset_device_view()
            return
        if udid == self._cur_udid and self.device_state is not None:
            return
        self._cur_udid = udid
        self.device_state = None
        self.preflight = None
        self.build_ok = False
        self._clean_done = False
        self._draw_device_icon(True)
        self.dev_name.configure(text="设备已连接")
        self.dev_sub.configure(text=udid[:12] + "…" if len(udid) > 12 else udid)
        self.dev_status.configure(text="体检中…", fg=self.c["accent"])
        self._start_inspect(udid)

    def _start_inspect(self, udid: str) -> None:
        self._spawn("inspect", lambda: asyncio.run(device.inspect(udid)))

    def _on_reinspect(self) -> None:
        """手动重跑体检：设备重新入网/状态变化后，屏幕上的旧结论要能刷新。"""
        if self.busy:
            return
        udid = self._selected_udid()
        if not udid:
            self._append_log("未检测到设备，正在刷新设备列表…")
            self.refresh_devices()
            return
        self.device_state = None
        self.preflight = None
        self.dev_status.configure(text="体检中…", fg=self.c["accent"])
        self._refresh_buttons()
        self._start_inspect(udid)

    def _show_inspect(self, state: dict) -> None:
        self.device_state = state
        preflight = device.supervision_preflight(state)
        self.preflight = preflight
        build = state.get("build")
        self.build_ok = build_supported(build)
        level = preflight.get("level")
        self.dev_name.configure(text=state.get("device_name") or "iPhone")
        self.dev_sub.configure(
            text=f"iOS {state.get('ios_version')}（{build}） · 序列号 {state.get('serial')}")
        if level == "no-supervision":
            self.dev_status.configure(text="无需处理", fg=self.c["ok"])
            self._set_conclusion("体检结论：设备没有监管残留，无需执行保资料下锁，也不会扣积分。")
        elif level == "own":
            self.dev_status.configure(text="体检通过", fg=self.c["ok"])
            self._set_conclusion("体检结论：本平台入网设备，可清理监管残留。"
                                 "清理过程设备会重启，建议先备份以防资料丢失。")
        else:
            self.dev_status.configure(text="他平台设备", fg=self.c["warn"])
            self._set_conclusion(
                f"体检结论：他平台设备（{preflight.get('organization', '未知')}）。"
                "若设备仍在对方 ABM 名下，清理后联网会被重新拉回监管。")
        if not self.build_ok:
            self.dev_status.configure(text="版本未适配", fg=self.c["warn"])
            self._set_conclusion(f"注意：构建号 {build} 不属于 iOS 26/27/28，本工具拒绝对其执行清理。")
        self._append_log("体检完成：" + self.dev_status.cget("text"))
        if self._pending_clean:
            self._pending_clean = False
            self.after(250, self._begin_clean)
        self._refresh_buttons()

    # ---------- 一键执行 ----------

    def on_main(self) -> None:
        if self.busy:
            return
        udid = self._selected_udid()
        if not udid:
            self._append_log("未检测到设备，正在刷新设备列表…")
            self.refresh_devices()
            return
        if not self.logged_in:
            self.on_avatar()
            return
        if self.device_state is None:
            self._pending_clean = True
            self._start_inspect(udid)
            return
        self._begin_clean()

    def _begin_clean(self) -> None:
        udid = self._selected_udid()
        if not udid or self.busy or self.device_state is None:
            return
        if not self.build_ok:
            messagebox.showwarning("暂不能执行", "当前 iOS 版本低于 26，不在本工具适配范围内，请联系技术支持。",
                                   parent=self)
            return
        level = (self.preflight or {}).get("level")
        if level == "no-supervision":
            messagebox.showinfo("无需执行", "该设备没有监管残留，无需执行保资料下锁，也不会扣积分。",
                                parent=self)
            return
        if level == "foreign":
            confirmed = messagebox.askyesno(
                "风险提示",
                f"该设备监管方为「{(self.preflight or {}).get('organization', '未知')}」，非本平台入网。\n"
                "若设备仍在对方 ABM 名下，清理后联网会被重新拉回监管。\n\n确认承担此风险并继续？",
                parent=self)
            if not confirmed:
                self._append_log("已取消，本次未扣积分。")
                return
        backup_dir = os.path.join(DATA_DIR, "backups")

        def work():
            auth = authorize(udid)
            nonce = auth.get("nonce") or ""
            free = nonce.startswith("apd-free-")
            self.q.put(("log", "授权成功（平台管理员账号免积分）。" if free else
                        f"积分授权成功，已预扣 1 分，剩余 {auth.get('credits', '?')} 分。"))
            self.q.put(("log", "先走快速通道（样板清单增量备份），约需半分钟；"
                        "设备若弹出「输入密码以继续备份」，请在设备上解锁输入锁屏密码。"))
            try:
                result = asyncio.run(clean.run_clean(udid, backup_dir, confirmed=True, try_fast=True))
            except Exception as exc:
                # 清理环节异常：积分已预扣，先上报失败退还，再交 clean_err 分支提示
                self.q.put(("log", f"清理流程中断：{exc}"))
                self._release_credit(udid, nonce, free, f"清理流程异常：{exc}")
                raise
            if result.get("need_backup"):
                # 快速通道失败且电脑侧无可用备份：回主线程询问是否先全量备份再续跑
                self.q.put(("clean_need_backup",
                            {"udid": udid, "nonce": nonce, "free": free,
                             "error": result.get("error", ""),
                             "setup_blocked": bool(result.get("setup_blocked"))}))
                return None
            self._finish_clean(result, udid, nonce, free)
            return result

        self._open_log()
        self._spawn("clean", work)

    def _finish_clean(self, result: dict, udid: str, nonce: str, free: bool) -> None:
        """清理执行完成后核销积分并上报结果（在工作线程调用，日志走队列）。"""
        ok = bool(result.get("ok"))
        self.q.put(("log", "清理步骤已执行完毕，正在复检并上报结果…"))
        try:
            rep = report_result(udid, nonce, ok, {"steps": result.get("steps")})
            status = rep.get("status")
            self.q.put(("log", "服务端核销状态：" + (
                "免积分直接放行" if free else
                ("成功扣分" if status == "SETTLED" else status))))
        except Exception as exc:
            self.q.put(("log", f"结果上报失败（服务端超时会自动退还积分）：{exc}"))

    def _release_credit(self, udid: str, nonce: str, free: bool, reason: str) -> None:
        """退还本次预扣积分（取消或异常时调用，在工作线程执行）。"""
        self.q.put(("log", f"正在退还本次预扣积分：{reason}"))
        try:
            report_result(udid, nonce, False, {"reason": reason})
            self.q.put(("log", "已上报失败，预扣积分将退还。" if not free
                        else "免积分账号，无需退还。"))
        except Exception as exc:
            self.q.put(("log", f"退还上报失败（服务端超时会自动退还）：{exc}"))

    def _ask_full_backup(self, info: dict) -> None:
        """快速通道不可用且无可用备份时，主线程决定：设备停在设置向导则直接退还，
        否则询问是否先做全量备份再续跑。"""
        udid = info["udid"]
        nonce = info["nonce"]
        free = info["free"]
        if info.get("setup_blocked"):
            # 真机踩坑：设备没走完设置向导时连全量备份也不受理，问了也白问
            self._append_log("设备停在设置向导，不受理任何备份，本次无法清理，正在退还积分。")

            def stop():
                self._release_credit(udid, nonce, free, "设备停在设置向导，不受理备份")
            self._spawn("clean_cancel", stop, marks_busy=False)
            self._show_clean_result({"ok": False, "state_before": self.device_state or {},
                                     "error": info.get("error") or
                                     "设备当前停在设置向导（系统不受理备份），请先走完设备上的设置流程再重试。"})
            return
        go = messagebox.askyesno(
            "快速通道未能完成",
            "样板清单增量方式没能取到配置，且电脑侧未找到该设备的现有备份。\n\n"
            f"点「继续」将先自动完成一次全量备份（可能耗时十几分钟以上，期间请勿断开数据线），"
            "完成后自动继续清理；\n点「取消」则退还本次预扣积分、不启动清理。",
            parent=self)
        if not go:
            self._append_log("已取消：未做全量备份，正在退还本次积分。")

            def cancel():
                self._release_credit(udid, nonce, free, "用户取消：未做全量备份")
            self._spawn("clean_cancel", cancel, marks_busy=False)
            self._show_clean_result({"ok": False, "state_before": self.device_state or {},
                                     "error": "已取消：本次清理需要全量备份作为数据基础。"})
            return
        self._append_log("开始全量备份到电脑，期间请勿断开数据线或操作手机，完成后将自动继续清理。")
        backup_dir = os.path.join(DATA_DIR, "backups")

        def work():
            out = os.path.join(backup_dir, udid)
            asyncio.run(clean.safety_backup(udid, out))
            self.q.put(("log", f"全量备份完成：{out}，继续清理。"))
            result = asyncio.run(clean.run_clean(udid, backup_dir, confirmed=True, try_fast=False))
            self._finish_clean(result, udid, nonce, free)
            return result

        self._spawn("clean", work)

    def _show_clean_result(self, result: dict) -> None:
        if not result or result.get("need_backup"):
            return  # need_backup 走独立的「是否全量备份」询问分支，这里不重复处理
        after = result.get("state_after") or {}
        if result.get("finalize_error"):
            self._append_log(f"激活收尾未完成：{result['finalize_error']}"
                             "。若设备卡在「正在设置设备管理服务」，请联系技术支持。")
        media_tip = ("；" + result["media_warning"]) if result.get("media_warning") else ""
        if result.get("media_warning"):
            self._append_log(f"注意：{result['media_warning']}")
        if result.get("ok"):
            supervised = after.get("supervised")
            if not supervised:
                if result.get("auto_rebooted"):
                    reboot_tip = "设备已自动重启，请保持数据线连接，稍候走完设置即进入桌面。"
                elif result.get("need_user_reboot"):
                    reboot_tip = "请先手动重启设备一次，再让其走完设置。"
                else:
                    reboot_tip = "请观察设备设置向导走完，「正在设置设备管理服务」应几分钟内通过。"
                self._set_conclusion("执行完成：复检确认监管残留已清除，资料保留，积分已核销。"
                                     + reboot_tip + media_tip)
                self.dev_status.configure(text="已完成", fg=self.c["ok"])
                self._append_log("清理与复检完成。")
                self._clean_done = True
                messagebox.showinfo(
                    "完成",
                    "保资料下锁完成：监管残留已清除，设备资料保留。\n"
                    + reboot_tip + "\n"
                    "进桌面后若个别 App 图标发灰点不动（如微信），请到\n"
                    "设置 → 屏幕使用时间 → 内容与隐私限制 → 内容限制 → App → 年龄分级限制，\n"
                    "点「恢复」即可解除，不影响资料。",
                    parent=self)
            else:
                self._set_conclusion("执行完成，但复检仍存在监管残留，请联系技术支持。")
                self.dev_status.configure(text="未清干净", fg=self.c["warn"])
                self._append_log("复检仍显示监管残留，请联系技术支持。")
        else:
            self._set_conclusion(f"执行未完成：{result.get('error') or result.get('state') or '未知原因'}")
            self.dev_status.configure(text="执行失败", fg=self.c["err"])
            self._append_log(f"清理未完成：{result.get('error') or result.get('state') or '未知原因'}")
            messagebox.showerror("执行失败", str(result.get("error") or "请查看运行日志"), parent=self)
        self.device_state = None
        self.preflight = None
        self.build_ok = False
        self._refresh_buttons()
        if self.logged_in:
            self._spawn("credits", lambda: credits().get("credits", "?"), marks_busy=False)

    # ---------- 可选备份 ----------

    def on_backup(self) -> None:
        if self._backup_running or self.busy:
            return
        udid = self._selected_udid()
        if not udid:
            self._append_log("未检测到设备，暂时无法备份。")
            return
        out = os.path.join(DATA_DIR, "backups", f"{udid}_{time.strftime('%Y%m%d-%H%M%S')}")
        self._append_log(f"开始全量备份到 {out} ，期间请勿断开数据线或操作手机。")

        def work():
            asyncio.run(clean.safety_backup(udid, out))
            return out

        self._backup_running = True
        self.backup_status.configure(text="备份进行中…", fg=self.c["accent"])
        self._spawn("backup", work, marks_busy=False)

    # ---------- 账号 ----------

    def on_logout(self) -> None:
        logout()
        self.logged_in = False
        self.account_name = ""
        self.last_credits = "?"
        self.account_label.configure(text="")
        self._redraw_avatar()
        self._append_log("已退出登录。")
        self._refresh_buttons()

    def refresh_devices(self, auto: bool = False) -> None:
        def work():
            return asyncio.run(device.list_usb_udids())

        self._spawn("devices", work, marks_busy=False)

    def _toggle_log(self) -> None:
        if self._log_visible:
            self.log_card.pack_forget()
            self.log_toggle.configure(text="▸ 运行日志")
        else:
            self.log_card.pack(fill="both", expand=True, pady=(6, 0))
            self.log_toggle.configure(text="▾ 运行日志")
        self._log_visible = not self._log_visible

    def _open_log(self) -> None:
        if not self._log_visible:
            self._toggle_log()

    # ---------- 更新检查 ----------

    @staticmethod
    def _work_check_update():
        return update.check_update()


def main() -> None:
    if not IS_MAC:
        # Windows 高 DPI 下 tkinter 默认按位图缩放会发虚，声明系统 DPI 感知
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
    ApdWizard().mainloop()


if __name__ == "__main__":
    main()
