"""界面主题：macOS / Windows 双平台配色、字体与控件样式。

只用标准库 tkinter/ttk，不新增依赖（PyInstaller 打 Windows 包时依赖面越窄越稳）。
同一套代码按 sys.platform 自动取不同色板与字体，两端功能逻辑完全一致：
- macOS：系统浅灰底 + 白色卡片、苹方系统字体、苹果蓝强调色，贴近原生浅色外观；
- Windows：Mica 风格浅灰底 + 白色卡片、Segoe UI 字体、Win11 蓝强调色，控件扁平化。
"""

from __future__ import annotations

import sys
import tkinter as tk
import tkinter.font
from tkinter import ttk

IS_MAC = sys.platform == "darwin"

PALETTES = {
    "mac": {
        "window": "#F2F2F7",
        "surface": "#FFFFFF",
        "header": "#F2F2F7",
        "separator": "#E5E5EA",
        "border": "#D1D1D6",
        "text": "#1C1C1E",
        "secondary": "#8E8E93",
        "placeholder": "#B8B8BD",
        "accent": "#007AFF",
        "accent_hover": "#0062CC",
        "accent_disabled": "#B2D7FF",
        "hover": "#EBEBF0",
        "ok": "#248A3D",
        "warn": "#B25E00",
        "err": "#D70015",
        "field": "#FFFFFF",
        "accent_soft": "#E5F1FF",
        "inset": "#F2F2F7",
        "shadow": "#E1E1E8",
    },
    "win": {
        "window": "#F2F2F7",
        "surface": "#FFFFFF",
        "header": "#F2F2F7",
        "separator": "#E5E5EA",
        "border": "#D1D1D6",
        "text": "#1C1C1E",
        "secondary": "#6B6B70",
        "placeholder": "#B8B8BD",
        "accent": "#0067C0",
        "accent_hover": "#005A9E",
        "accent_disabled": "#9CCDF0",
        "hover": "#EAEAEF",
        "ok": "#0F7B0F",
        "warn": "#9D5D00",
        "err": "#C42B1C",
        "field": "#FFFFFF",
        "accent_soft": "#E5F1FF",
        "inset": "#F5F5FA",
        "shadow": "#E1E1E8",
    },
}


def colors() -> dict:
    return PALETTES["mac" if IS_MAC else "win"]


def _font_family() -> str:
    return "System" if IS_MAC else "Segoe UI"


def _mono_family() -> str:
    return "Menlo" if IS_MAC else "Consolas"


def build_fonts(root: tk.Misc) -> dict:
    """按平台基准字号（macOS 13pt / Windows 10pt）派生一套字阶。"""
    fam = _font_family()
    base = 13 if IS_MAC else 10
    return {
        "base": tk.font.Font(root=root, family=fam, size=base),
        "bold": tk.font.Font(root=root, family=fam, size=base, weight="bold"),
        "headline": tk.font.Font(root=root, family=fam, size=base + 2, weight="bold"),
        "title": tk.font.Font(root=root, family=fam, size=base + 4, weight="bold"),
        "cta": tk.font.Font(root=root, family=fam, size=base + 1, weight="bold"),
        "small": tk.font.Font(root=root, family=fam, size=max(base - 2, 9)),
        "mono": tk.font.Font(root=root, family=_mono_family(), size=max(base - 1, 9)),
    }


def setup_ttk(root: tk.Misc, c: dict, f: dict) -> None:
    """统一 ttk 控件外观：clam 主题打底，才能在两端都控制按钮/输入框配色。"""
    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure(".", font=f["base"], background=c["window"], foreground=c["text"],
                    bordercolor=c["border"], lightcolor=c["surface"], darkcolor=c["surface"],
                    focusthickness=0, padding=0)
    style.configure("TFrame", background=c["window"])
    style.configure("Card.TFrame", background=c["surface"])
    style.configure("TLabel", background=c["window"], foreground=c["text"])
    style.configure("Card.TLabel", background=c["surface"], foreground=c["text"])
    style.configure("Secondary.TLabel", background=c["surface"], foreground=c["secondary"])
    style.configure("TCheckbutton", background=c["surface"])

    style.configure("TButton", font=f["base"], padding=(16, 6), relief="solid", borderwidth=1,
                    background=c["surface"], foreground=c["text"],
                    bordercolor=c["border"], lightcolor=c["border"], darkcolor=c["border"],
                    focusthickness=0)
    style.map("TButton", background=[("active", c["hover"]), ("disabled", c["inset"])],
              foreground=[("disabled", c["placeholder"])],
              bordercolor=[("disabled", c["inset"])])
    style.configure("Primary.TButton", background=c["accent"], foreground="#FFFFFF",
                    bordercolor=c["accent"], lightcolor=c["accent"], darkcolor=c["accent"])
    style.map("Primary.TButton",
              background=[("active", c["accent_hover"]), ("disabled", c["inset"])],
              foreground=[("disabled", c["placeholder"])],
              bordercolor=[("disabled", c["inset"])],
              lightcolor=[("disabled", c["inset"])], darkcolor=[("disabled", c["inset"])])

    style.configure("TEntry", fieldbackground=c["field"], padding=(10, 5),
                    bordercolor=c["border"], lightcolor=c["border"], darkcolor=c["border"])
    style.map("TEntry", bordercolor=[("focus", c["accent"])],
              lightcolor=[("focus", c["accent"])], darkcolor=[("focus", c["accent"])])

    style.configure("TCombobox", fieldbackground=c["field"], background=c["field"],
                    padding=(10, 5), arrowsize=12 if not IS_MAC else 0,
                    arrowcolor=c["secondary"],
                    bordercolor=c["border"], lightcolor=c["border"], darkcolor=c["border"])
    style.map("TCombobox",
              fieldbackground=[("readonly", c["field"])],
              bordercolor=[("focus", c["accent"]), ("readonly", c["border"])],
              lightcolor=[("focus", c["accent"])], darkcolor=[("focus", c["accent"])])
    root.option_add("*TCombobox*Listbox.background", c["field"])
    root.option_add("*TCombobox*Listbox.foreground", c["text"])
    root.option_add("*TCombobox*Listbox.selectBackground", c["accent"])
    root.option_add("*TCombobox*Listbox.selectForeground", "#FFFFFF")


def draw_avatar(canvas: tk.Canvas, size: int, c: dict, logged_in: bool) -> None:
    """用户图标：未登录为描线人像，已登录为人像底填强调色。"""
    canvas.delete("all")
    pad = 3
    line = c["accent"] if logged_in else c["secondary"]
    body = c["accent"] if logged_in else c["surface"]
    canvas.create_oval(pad, pad, size - pad, size - pad, outline=line, width=2, fill=body)
    cx = size / 2
    head_r = size * 0.13
    if logged_in:
        canvas.create_oval(cx - head_r, size * 0.27 - head_r, cx + head_r, size * 0.27 + head_r,
                           fill="#FFFFFF", outline="")
        canvas.create_arc(cx - size * 0.26, size * 0.52, cx + size * 0.26, size * 0.95,
                          start=0, extent=180, style="chord", fill="#FFFFFF", outline="")
    else:
        canvas.create_oval(cx - head_r, size * 0.27 - head_r, cx + head_r, size * 0.27 + head_r,
                           outline=line, width=2)
        canvas.create_arc(cx - size * 0.24, size * 0.5, cx + size * 0.24, size * 0.98,
                          start=0, extent=180, style="arc", outline=line, width=2)


def draw_gear(canvas: tk.Canvas, size: int, c: dict) -> None:
    """设置齿轮图标：圆环 + 八齿。"""
    canvas.delete("all")
    cx = cy = size / 2
    r = size * 0.30
    line = c["secondary"]
    import math
    for i in range(8):
        a = math.pi / 4 * i
        x1 = cx + math.cos(a) * (r + 2)
        y1 = cy + math.sin(a) * (r + 2)
        x2 = cx + math.cos(a) * (r + size * 0.14)
        y2 = cy + math.sin(a) * (r + size * 0.14)
        canvas.create_line(x1, y1, x2, y2, fill=line, width=2, capstyle="round")
    canvas.create_oval(cx - r, cy - r, cx + r, cy + r, outline=line, width=2, fill=c["surface"])
    inner = r * 0.42
    canvas.create_oval(cx - inner, cy - inner, cx + inner, cy + inner, outline=line, width=2)
