"""清理流水线：读状态 → 最小恢复集 → 写回 → 重启 → 自检。

M1 阶段目标：在自家测试机上确定三个原语——
  a) 读取设备当前 MCMeta 与 CloudConfigurationDetails.plist 的可靠通道；
  b) 最小恢复集（只含配置域）经 mobilebackup2 写回的设备端行为与所需恢复参数；
  c) 写回后哪些字段会被苹果权威数据覆盖（回弹面）。
以下实现为骨架，标注 TODO(M1) 的必须真机验证后定稿。
"""

from __future__ import annotations

import asyncio
import logging
import os
import plistlib
import shutil
import tempfile
from typing import Any

from pymobiledevice3.services.mobilebackup2 import Mobilebackup2Service

from . import device
from .config import ENROLLMENT_PREFIX

log = logging.getLogger("apd.clean")


async def safety_backup(udid: str, out_dir: str) -> str:
    """全量备份到电脑，作为恢复失败时的数据保险。耗时最长，可中断重来。"""
    lockdown = await device.connect(udid)
    backups = Mobilebackup2Service(lockdown)
    os.makedirs(out_dir, exist_ok=True)
    await backups.backup(out_dir)
    return out_dir


def build_min_restore_set(base_dir: str, udid: str, removals: list[str]) -> str:
    """从设备自身备份（base_dir）裁剪出只含配置域的最小恢复集，
    并把 Unique Identifier 等绑定字段改成目标设备。removals 为要清除的
    描述文件标识列表。

    TODO(M1)：确定监管残留实际落在哪些备份域（候选：入网描述文件域、
    MCMeta、激活信息域），并用真机备份逐一验证。
    """
    work = tempfile.mkdtemp(prefix="apd-restore-")
    for name in ("Info.plist", "Manifest.db", "Manifest.plist", "Status.plist"):
        src = os.path.join(base_dir, name)
        if os.path.exists(src):
            shutil.copy2(src, os.path.join(work, name))
    info_path = os.path.join(work, "Info.plist")
    if os.path.exists(info_path):
        with open(info_path, "rb") as f:
            info = plistlib.load(f)
        info["Unique Identifier"] = udid
        info["System Volume Information"] = {}
        with open(info_path, "wb") as f:
            plistlib.dump(info, f)
    return work


async def restore_min_set(udid: str, restore_dir: str, reboot: bool = True) -> dict[str, Any]:
    """把最小恢复集写回设备（不抹数据）。

    TODO(M1)：对齐恢复消息参数（是否保数据、恢复系统域开关、重启时机）；
    如上游 Mobilebackup2Service.restore 的参数面不够，需按其 DeviceLink
    会话自行组装消息——这是 M1 的核心实验内容。
    """
    lockdown = await device.connect(udid)
    backups = Mobilebackup2Service(lockdown)
    await backups.restore(restore_dir, reboot=reboot)
    return {"ok": True}


async def run_clean(udid: str, backup_dir: str, dry_run: bool = False) -> dict[str, Any]:
    """完整流程。backup_dir 为事先 safety_backup 的落盘目录。"""
    state = await device.inspect(udid)
    result: dict[str, Any] = {"state_before": state, "steps": []}

    if not device.is_own_enrollment(state.get("profiles", [])):
        return {**result, "ok": False, "error": "设备上未发现本平台入网描述文件，拒绝执行"}

    removals = [p for p in state["profiles"] if p.startswith(ENROLLMENT_PREFIX)]
    restore_dir = build_min_restore_set(backup_dir, state["udid"], removals)
    result["steps"].append({"build_restore_set": restore_dir})
    if dry_run:
        return {**result, "ok": True, "dry_run": True}

    await restore_min_set(udid, restore_dir)
    result["steps"].append({"restored": True})
    await asyncio.sleep(90)
    result["state_after"] = await device.inspect(udid)
    return {**result, "ok": True}
