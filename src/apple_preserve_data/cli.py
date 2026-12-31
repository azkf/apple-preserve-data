from __future__ import annotations

import asyncio
import json
import logging

import typer

from . import clean, device
from .config import OFFLINE_ALLOWED, build_supported
from .platform_api import authorize, credits, login, logout, me, report_result

app = typer.Typer(help="保资料下锁·门店设备端工具（独立软件，账号复用 MDM 平台）")
log = logging.getLogger("apd")


def _setup_logging() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


def _guard(udid: str) -> dict:
    state = asyncio.run(device.inspect(udid))
    build = state.get("build")
    if not build_supported(build):
        typer.echo(f"该 iOS 构建号 {build} 不在已适配的 iOS 26/27/28 范围内，拒绝执行。", err=True)
        raise typer.Exit(2)
    return state


@app.command()
def devices() -> None:
    """列出已连接的 iOS 设备 UDID。"""
    _setup_logging()
    for u in asyncio.run(device.list_usb_udids()):
        typer.echo(u)


@app.command()
def inspect(udid: str = typer.Option(None, "--udid")) -> None:
    """读取设备状态。"""
    _setup_logging()
    typer.echo(json.dumps(asyncio.run(device.inspect(udid)), ensure_ascii=False, indent=2))


@app.command("login")
def login_cmd(
    username: str = typer.Option(None, "--user"),
    password: str = typer.Option(None, "--password", help="不传则交互输入"),
) -> None:
    """用 MDM 平台账号登录本工具（口令按服务端口径加密传输）。"""
    _setup_logging()
    if not username:
        username = typer.prompt("账号")
    if not password:
        password = typer.prompt("密码", hide_input=True)
    try:
        login(username, password)
    except RuntimeError as exc:
        typer.echo(f"登录失败：{exc}", err=True)
        raise typer.Exit(4)
    typer.echo(f"登录成功：{me().get('username', username)}")


@app.command("logout")
def logout_cmd() -> None:
    """退出登录，清除本地会话。"""
    logout()
    typer.echo("已退出")


@app.command()
def whoami() -> None:
    """查看当前登录账号。"""
    typer.echo(json.dumps(me(), ensure_ascii=False, indent=2))


@app.command()
def balance() -> None:
    """查询当前账号积分余额。"""
    typer.echo(json.dumps(credits(), ensure_ascii=False, indent=2))


@app.command("safety-backup")
def safety_backup(
    udid: str = typer.Option(..., "--udid"),
    out: str = typer.Option(..., "--out", help="备份落盘目录"),
) -> None:
    """清理前全量备份到电脑（数据保险，强烈建议每次都做）。"""
    _setup_logging()
    asyncio.run(clean.safety_backup(udid, out))
    typer.echo(f"备份完成：{out}")


@app.command("clean")
def clean_cmd(
    udid: str = typer.Option(..., "--udid"),
    backup_dir: str = typer.Option(..., "--backup-dir", help="备份根目录；优先走样板清单快速通道，失败再复用已有备份，都没有则提示先做全量备份"),
    offline: bool = typer.Option(False, "--offline", help="仅研发自测：跳过登录与积分授权"),
    yes: bool = typer.Option(False, "--yes", help="确认他平台设备的回弹风险，非交互执行"),
    dry_run: bool = typer.Option(False, "--dry-run", help="只生成最小恢复集，不写回设备"),
    no_fast: bool = typer.Option(False, "--no-fast", help="跳过样板清单快速通道，直接用已有全量备份（需设备已备份）"),
) -> None:
    """执行设备端监管残留清理（扣 1 积分，失败自动退还）。"""
    _setup_logging()
    state = _guard(udid)
    if offline and not OFFLINE_ALLOWED:
        typer.echo("发布版本不允许 --offline。", err=True)
        raise typer.Exit(3)
    # 计费前置判断：设备本来就干净、或他平台设备未确认风险时，不申请授权、不扣分
    preflight = device.supervision_preflight(state)
    if preflight["level"] == "no-supervision":
        typer.echo("设备无监管残留，无需清理，本次不扣积分。")
        return
    if preflight["level"] == "foreign" and not yes:
        typer.echo(f"设备监管方为「{preflight.get('organization', '未知')}」，非本平台入网，"
                   "清理后存在被对方重新拉回监管的风险。确认承担请加 --yes。本次未扣积分。", err=True)
        raise typer.Exit(6)
    nonce = None
    if not offline:
        auth = authorize(udid)
        nonce = auth.get("nonce")
        log.info("积分授权通过，按次令牌有效期 %s", auth.get("expires"))
    result = asyncio.run(clean.run_clean(udid, backup_dir, dry_run=dry_run, confirmed=yes,
                                         try_fast=not no_fast))
    typer.echo(json.dumps(result, ensure_ascii=False, indent=2))
    if not offline and not dry_run and nonce:
        try:
            report_result(udid, nonce, bool(result.get("ok")), {"steps": result.get("steps")})
        except Exception as exc:
            log.warning("结果上报失败（不影响清理，服务端超时自动退还积分）: %s", exc)
    if result.get("auto_rebooted"):
        typer.echo("激活收尾已完成：设备已自动重启，保持数据线连接，稍候走完设置即进入桌面。")
    elif result.get("need_user_reboot"):
        typer.echo("激活收尾已完成：自动重启未生效，请手动重启设备一次，再让其走完设置。")
    if result.get("finalize_error"):
        typer.echo(f"注意：激活收尾未完成（{result['finalize_error']}），"
                   "若设备卡在「正在设置设备管理服务」请重跑收尾或联系技术支持。", err=True)
    if result.get("ok") and not dry_run:
        typer.echo("提示：进桌面后若个别 App 图标发灰点不动（如微信），到"
                   "「设置 → 屏幕使用时间 → 内容与隐私限制 → 内容限制 → App → 年龄分级限制」点「恢复」即可。")
    if result.get("need_backup"):
        if result.get("setup_blocked"):
            typer.echo("设备停在设置向导，不受理备份，且无可用备份：请先走完设备上的设置流程再重试。本次积分将退还。",
                       err=True)
        else:
            typer.echo("快速通道未取得配置，且电脑侧无可用备份：请先执行 "
                       "`apd safety-backup` 做一次全量备份，或去掉 --no-fast 重试。本次积分将退还。",
                       err=True)
    if not result.get("ok"):
        raise typer.Exit(5)


@app.command()
def verify(udid: str = typer.Option(..., "--udid")) -> None:
    """复检清理结果与回弹情况。"""
    _setup_logging()
    typer.echo(json.dumps(asyncio.run(device.inspect(udid)), ensure_ascii=False, indent=2))


@app.command()
def gui() -> None:
    """启动图形向导界面（推荐给门店操作员，命令行参数见各子命令 --help）。"""
    _setup_logging()
    from .gui import main as gui_main
    gui_main()


@app.command("qrcode")
def qrcode_cmd() -> None:
    """显示充值用企业微信二维码（积分不足时）。"""
    typer.echo("请添加官网页面所示企业微信联系充值积分：https://zeroonedefense.ltd")


def main() -> None:
    app()


if __name__ == "__main__":
    main()
