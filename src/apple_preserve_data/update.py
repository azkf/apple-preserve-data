"""更新检查：读取官网版本公告并与本地版本比对。

公告文件 latest.json 随前端站点发布，地址见 config.APD_LATEST_URL。
exe 是打包快照，无法自我替换，因此只提示用户到下载页手动更新，不做自动安装。
网络失败一律静默降级，绝不阻塞主流程。
"""

from __future__ import annotations

import json
import re
import urllib.request

from . import __version__
from .config import APD_LATEST_URL


def _version_key(v: str) -> tuple[int, ...]:
    parts = tuple(int(x) for x in re.findall(r"\d+", v or ""))
    return (parts + (0, 0, 0))[:3] if parts else (0, 0, 0)


def fetch_latest(timeout: int = 10) -> dict:
    with urllib.request.urlopen(APD_LATEST_URL, timeout=timeout) as resp:
        return json.loads(resp.read())


def check_update() -> dict | None:
    """线上版本更新时返回 {version, url, notes, current}，否则返回 None。"""
    try:
        latest = fetch_latest()
    except Exception:
        return None
    if _version_key(latest.get("version", "")) > _version_key(__version__):
        return {**latest, "current": __version__}
    return None
