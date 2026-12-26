from __future__ import annotations

import asyncio
import json
import logging

import typer

from . import clean, device
from .config import OFFLINE_ALLOWED, SUPPORTED_BUILDS
from .platform_api import authorize, report_result

app = typer.Typer(help="保资料下锁·门店设备端工具")
log = logging.getLogger("apd")


def _setup_logging() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


def _guard(udid: str) -> dict:
    state = asyncio.run(device.inspect(udid))
    build = state.get("build")
    if SUPPORTED_BUILDS and build not in SUPPORTED_BUILDS:
        typer.echo(f"该 iOS 构建号 {build} 未通过真机验证，拒绝执行。", err=True)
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
    backup_dir: str = typer.Option(..., "--backup-dir", help="safety-backup 的落盘目录"),
    order: str = typer.Option(None, "--order", help="解绑工单号"),
    token: str = typer.Option(None, "--token", help="管理台登录令牌"),
    offline: bool = typer.Option(False, "--offline", help="仅研发自测：跳过平台授权"),
    dry_run: bool = typer.Option(False, "--dry-run", help="只生成最小恢复集，不写回设备"),
) -> None:
    """执行设备端监管残留清理。"""
    _setup_logging()
    _guard(udid)
    if offline and not OFFLINE_ALLOWED:
        typer.echo("发布版本不允许 --offline。", err=True)
        raise typer.Exit(3)
    if not offline:
        if not order or not token:
            typer.echo("需要 --order 与 --token 向管理台申请授权。", err=True)
            raise typer.Exit(3)
        auth = authorize(udid, order, token)
        log.info("平台授权通过，nonce 有效期 %s", auth.get("expires"))
    result = asyncio.run(clean.run_clean(udid, backup_dir, dry_run=dry_run))
    typer.echo(json.dumps(result, ensure_ascii=False, indent=2))
    if not offline and not dry_run:
        try:
            report_result(udid, result, token)
        except Exception as exc:
            log.warning("结果上报失败（不影响清理）: %s", exc)


@app.command()
def verify(udid: str = typer.Option(..., "--udid")) -> None:
    """复检清理结果与回弹情况。"""
    _setup_logging()
    typer.echo(json.dumps(asyncio.run(device.inspect(udid)), ensure_ascii=False, indent=2))


def main() -> None:
    app()


if __name__ == "__main__":
    main()
