"""图形向导（tkinter，标准库自带，不新增依赖）。

门店操作员流程：登录 → 插设备刷新 → 体检 → 全量备份 → 清理 → 自动复检。
耗时操作（USB 通讯、备份、清理、HTTP）全部放后台线程，界面线程只通过队列收消息。
"""

from __future__ import annotations

import asyncio
import logging
import os
import queue
import threading
import time
import tkinter as tk
from tkinter import messagebox, scrolledtext, ttk

from . import __version__, clean, device, update
from .config import DATA_DIR, SUPPORTED_BUILDS
from .platform_api import authorize, credits, login, logout, me, report_result

log = logging.getLogger("apd.gui")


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


class ApdWizard(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title(f"保资料下锁 · 门店操作向导 v{__version__}")
        self.geometry("860x680")
        self.minsize(720, 560)

        self.q: queue.Queue = queue.Queue()
        self.busy = False
        self.logged_in = False
        self.account_name = ""
        self.last_credits = "?"
        self.state: dict | None = None          # 最近一次体检结果
        self.preflight: dict | None = None
        self.build_ok = False
        self.backup_done = False

        self._build_ui()
        root = logging.getLogger()
        root.setLevel(logging.INFO)
        root.addHandler(_QueueLogHandler(self.q))
        self.after(150, self._poll)
        self._spawn("update", self._work_check_update)
        self.refresh_devices(auto=True)

    # ---------- 界面搭建 ----------

    def _build_ui(self) -> None:
        pad = {"padx": 10, "pady": 6}

        top = ttk.Frame(self)
        top.pack(fill="x", **pad)
        ttk.Label(top, text=f"服务地址：{self._server_note()}", foreground="gray").pack(side="left")
        self.login_label = ttk.Label(top, text="未登录", foreground="red")
        self.login_label.pack(side="right")

        # ① 登录
        f_login = ttk.LabelFrame(self, text="① 登录（使用 MDM 平台账号）")
        f_login.pack(fill="x", **pad)
        ttk.Label(f_login, text="账号").grid(row=0, column=0, padx=4, pady=4, sticky="e")
        self.username = ttk.Entry(f_login, width=24)
        self.username.grid(row=0, column=1, padx=4)
        ttk.Label(f_login, text="密码").grid(row=1, column=0, padx=4, pady=4, sticky="e")
        self.password = ttk.Entry(f_login, width=24, show="*")
        self.password.grid(row=1, column=1, padx=4)
        self.btn_login = ttk.Button(f_login, text="登录", command=self.on_login)
        self.btn_login.grid(row=0, column=2, rowspan=2, padx=8)
        self.btn_logout = ttk.Button(f_login, text="退出", command=self.on_logout)
        self.btn_logout.grid(row=0, column=3, rowspan=2, padx=4)
        ttk.Label(f_login, text="积分不足请添加企业微信充值：\nhttps://zeroonedefense.ltd",
                  foreground="gray").grid(row=0, column=4, rowspan=2, padx=12, sticky="w")

        # ② 设备与体检
        f_dev = ttk.LabelFrame(self, text="② 连接设备与体检")
        f_dev.pack(fill="x", **pad)
        ttk.Label(f_dev, text="设备").grid(row=0, column=0, padx=4, pady=4, sticky="e")
        self.device_combo = ttk.Combobox(f_dev, width=46, state="readonly", values=[])
        self.device_combo.grid(row=0, column=1, padx=4)
        self.btn_refresh = ttk.Button(f_dev, text="刷新设备", command=self.refresh_devices)
        self.btn_refresh.grid(row=0, column=2, padx=4)
        self.btn_inspect = ttk.Button(f_dev, text="体检", command=self.on_inspect, state="disabled")
        self.btn_inspect.grid(row=0, column=3, padx=4)
        self.info_text = tk.Text(f_dev, height=5, state="disabled", relief="flat",
                                 background=self.cget("background"))
        self.info_text.grid(row=1, column=0, columnspan=4, padx=4, pady=4, sticky="we")
        f_dev.columnconfigure(1, weight=1)

        # ③ 备份
        f_bak = ttk.LabelFrame(self, text="③ 全量备份到电脑（数据保险，强烈建议每次都做）")
        f_bak.pack(fill="x", **pad)
        default_dir = os.path.join(DATA_DIR, "backups")
        ttk.Label(f_bak, text="备份目录").grid(row=0, column=0, padx=4, pady=4, sticky="e")
        self.backup_dir = ttk.Entry(f_bak, width=52)
        self.backup_dir.insert(0, default_dir)
        self.backup_dir.grid(row=0, column=1, padx=4)
        self.btn_backup = ttk.Button(f_bak, text="开始备份", command=self.on_backup, state="disabled")
        self.btn_backup.grid(row=0, column=2, padx=4)
        self.backup_label = ttk.Label(f_bak, text="尚未备份", foreground="gray")
        self.backup_label.grid(row=0, column=3, padx=8)
        f_bak.columnconfigure(1, weight=1)

        # ④ 清理
        f_clean = ttk.LabelFrame(self, text="④ 清理监管残留（成功扣 1 积分，失败自动退还）")
        f_clean.pack(fill="x", **pad)
        self.btn_clean = ttk.Button(f_clean, text="开始清理并自动复检",
                                    command=self.on_clean, state="disabled")
        self.btn_clean.pack(side="left", padx=8, pady=6)
        self.clean_label = ttk.Label(f_clean, text="", foreground="gray")
        self.clean_label.pack(side="left", padx=8)

        # 日志
        f_log = ttk.LabelFrame(self, text="运行日志")
        f_log.pack(fill="both", expand=True, **pad)
        self.log_text = scrolledtext.ScrolledText(f_log, height=12, state="disabled", wrap="word")
        self.log_text.pack(fill="both", expand=True, padx=4, pady=4)

    @staticmethod
    def _server_note() -> str:
        from .config import APD_SERVER
        return APD_SERVER

    # ---------- 通用后台执行 ----------

    def _spawn(self, tag: str, work) -> None:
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
        state = "disabled" if busy else "normal"
        for btn in (self.btn_login, self.btn_logout, self.btn_refresh,
                    self.btn_backup, self.btn_clean):
            if busy:
                btn.configure(state="disabled")
            else:
                self._refresh_buttons()

    def _refresh_buttons(self) -> None:
        if self.busy:
            return
        udid_ready = bool(self.device_combo.get())
        self.btn_inspect.configure(state="normal" if udid_ready else "disabled")
        self.btn_backup.configure(state="normal" if udid_ready else "disabled")
        can_clean = (self.logged_in and udid_ready and self.build_ok
                     and self.backup_done and self.preflight is not None
                     and self.preflight.get("level") in ("own", "foreign"))
        self.btn_clean.configure(state="normal" if can_clean else "disabled")

    def _append_log(self, text: str) -> None:
        self.log_text.configure(state="normal")
        self.log_text.insert("end", time.strftime("[%H:%M:%S] ") + text + "\n")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _set_info(self, text: str) -> None:
        self.info_text.configure(state="normal")
        self.info_text.delete("1.0", "end")
        self.info_text.insert("1.0", text)
        self.info_text.configure(state="disabled")

    def _selected_udid(self) -> str:
        return self.device_combo.get().strip()

    def _poll(self) -> None:
        try:
            while True:
                tag, payload = self.q.get_nowait()
                if tag == "log":
                    self._append_log(payload)
                    continue
                try:
                    self._dispatch(tag, payload)
                finally:
                    # 每个后台任务以一条终态消息结束，统一复位忙标志
                    self.busy = False
                    self._refresh_buttons()
        except queue.Empty:
            pass
        self.after(150, self._poll)

    def _set_login_label(self, credits_n=None) -> None:
        if credits_n is not None:
            self.last_credits = credits_n
        self.login_label.configure(
            text=f"已登录：{self.account_name} ｜ 可用积分：{self.last_credits}", foreground="green")

    def _dispatch(self, tag: str, payload) -> None:
        if tag == "update":
            if payload:
                self._append_log(f"发现新版本 {payload['version']}（当前 {payload['current']}），"
                                 f"请到 {payload.get('url', '官网')} 下载更新。{payload.get('notes', '')}")
        elif tag == "update_err":
            pass  # 更新检查失败静默
        elif tag == "login":
            self.logged_in = True
            self.account_name = payload[0]
            self._set_login_label(payload[1])
            self._append_log("登录成功。")
        elif tag == "login_err":
            self._append_log(f"登录失败：{payload}")
            messagebox.showerror("登录失败", payload)
        elif tag == "devices":
            self.device_combo.configure(values=payload)
            if payload and not self.device_combo.get():
                self.device_combo.current(0)
            self._append_log(f"检测到 {len(payload)} 台设备。" if payload else "未检测到 USB 连接的苹果设备。")
        elif tag == "devices_err":
            self._append_log(f"读取设备列表失败：{payload}")
        elif tag == "inspect":
            self._show_inspect(payload)
        elif tag == "inspect_err":
            self._append_log(f"体检失败：{payload}")
        elif tag == "backup":
            self.backup_done = True
            self.backup_label.configure(text=f"备份完成：{payload}", foreground="green")
            self._append_log("全量备份完成。")
        elif tag == "backup_err":
            self.backup_done = False
            self.backup_label.configure(text="备份失败，请重试", foreground="red")
            self._append_log(f"备份失败：{payload}")
        elif tag == "clean":
            self._show_clean_result(payload)
        elif tag == "clean_err":
            self._append_log(f"清理流程中断：{payload}")
            if "积分" in payload:
                self._append_log("提示：请先到官网添加企业微信充值积分后重试。")
        elif tag == "credits":
            if self.logged_in:
                self._set_login_label(payload)
        elif tag.endswith("_err"):
            self._append_log(f"后台任务 {tag} 失败：{payload}")

    # ---------- 各步骤 ----------

    def on_login(self) -> None:
        username = self.username.get().strip()
        password = self.password.get()
        if not username or not password:
            messagebox.showwarning("提示", "请输入账号和密码。")
            return

        def work():
            login(username, password)
            info = me()
            bal = credits()
            return info.get("username", username), bal.get("credits", "?")

        self._set_busy(True)
        self._spawn("login", work)

    def on_logout(self) -> None:
        logout()
        self.logged_in = False
        self.account_name = ""
        self.last_credits = "?"
        self.login_label.configure(text="未登录", foreground="red")
        self._append_log("已退出登录。")
        self._refresh_buttons()

    def refresh_devices(self, auto: bool = False) -> None:
        def work():
            return asyncio.run(device.list_usb_udids())

        if not auto:
            self._set_busy(True)
        self._spawn("devices", work)

    def on_inspect(self) -> None:
        udid = self._selected_udid()
        if not udid:
            messagebox.showwarning("提示", "请先选择设备。")
            return
        self._set_busy(True)
        self._spawn("inspect", lambda: asyncio.run(device.inspect(udid)))

    def _show_inspect(self, state: dict) -> None:
        self.state = state
        self.backup_done = False
        preflight = device.supervision_preflight(state)
        self.preflight = preflight
        build = state.get("build")
        self.build_ok = (not SUPPORTED_BUILDS) or (build in SUPPORTED_BUILDS)
        level = preflight.get("level")
        level_cn = {"no-supervision": "无监管残留，无需清理",
                    "own": "本平台入网设备，可安全清理",
                    "foreign": f"他平台设备（{preflight.get('organization', '未知')}），"
                               "清理后可能被对方重新拉回监管"}[level]
        lines = [
            f"设备：{state.get('device_name') or '未知名称'}  {state.get('product') or ''}",
            f"系统：iOS {state.get('ios_version')}（{build}）  序列号：{state.get('serial')}",
            f"监管残留：{'有' if state.get('supervised') else '无'} ｜ 体检结论：{level_cn}",
        ]
        if not self.build_ok:
            lines.append(f"注意：构建号 {build} 尚未通过真机验证，本工具拒绝对其执行清理。")
        self._set_info("\n".join(lines))
        self._append_log("体检完成：" + lines[2])
        self.backup_label.configure(text="尚未备份", foreground="gray")
        if level == "no-supervision":
            self._append_log("设备本来就没有监管残留，无需清理，也不会扣积分。")
        self._refresh_buttons()

    def on_backup(self) -> None:
        udid = self._selected_udid()
        out = os.path.join(self.backup_dir.get().strip(), f"{udid}_{time.strftime('%Y%m%d-%H%M%S')}")
        self._append_log(f"开始全量备份到 {out} ，期间请勿断开数据线或操作手机。")

        def work():
            asyncio.run(clean.safety_backup(udid, out))
            return out

        self._set_busy(True)
        self._spawn("backup", work)

    def on_clean(self) -> None:
        udid = self._selected_udid()
        if not (self.logged_in and udid and self.build_ok and self.backup_done):
            messagebox.showwarning("提示", "请先完成：登录 → 体检 → 备份。")
            return
        confirmed = True
        if self.preflight and self.preflight.get("level") == "foreign":
            confirmed = messagebox.askyesno(
                "风险提示",
                f"该设备监管方为「{self.preflight.get('organization', '未知')}」，非本平台入网。\n"
                "若设备仍在对方 ABM 名下，清理后联网会被重新拉回监管。\n\n确认承担此风险并继续？")
            if not confirmed:
                self._append_log("已取消，本次未扣积分。")
                return
        backup_dir = self.backup_dir.get().strip()

        def work():
            auth = authorize(udid)
            self.q.put(("log", f"积分授权成功，已预扣 1 分，剩余 {auth.get('credits', '?')} 分。"))
            result = asyncio.run(clean.run_clean(udid, backup_dir, confirmed=True))
            ok = bool(result.get("ok"))
            self.q.put(("log", "清理步骤已执行完毕，正在复检并上报结果…"))
            try:
                rep = report_result(udid, auth.get("nonce"), ok, {"steps": result.get("steps")})
                status = rep.get("status")
                self.q.put(("log", f"服务端核销状态：{'成功扣分' if status == 'SETTLED' else status}"))
            except Exception as exc:
                self.q.put(("log", f"结果上报失败（服务端超时会自动退还积分）：{exc}"))
            return result

        self._set_busy(True)
        self._spawn("clean", work)

    def _show_clean_result(self, result: dict) -> None:
        after = result.get("state_after") or {}
        if result.get("ok"):
            supervised = after.get("supervised")
            self._set_info("清理完成。复检：" +
                           ("监管残留已清除" if not supervised else "仍存在监管残留，请联系技术支持"))
            self._append_log("清理与复检完成。" if not supervised else "复检仍显示监管残留，请联系技术支持。")
        else:
            self._append_log(f"清理未完成：{result.get('error') or result.get('state') or '未知原因'}")
            messagebox.showerror("清理失败", str(result.get("error") or "请查看运行日志"))
        self.backup_done = False
        self._refresh_buttons()
        if self.logged_in:
            self._spawn("credits", lambda: credits().get("credits", "?"))

    # ---------- 更新检查 ----------

    @staticmethod
    def _work_check_update():
        return update.check_update()


def main() -> None:
    ApdWizard().mainloop()


if __name__ == "__main__":
    main()
