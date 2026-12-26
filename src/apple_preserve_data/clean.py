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

from pymobiledevice3.services.mobile_config import MobileConfigService
from pymobiledevice3.services.mobilebackup2 import Mobilebackup2Service

from . import device

log = logging.getLogger("apd.clean")

# M1 真机备份验证：监管残留落在配置域（24B156 / iOS 27.2.1 实测）
SUPERVISION_DOMAIN = "SysSharedContainerDomain-systemgroup.com.apple.configurationprofiles"
CC_PATH = "Library/ConfigurationProfiles/CloudConfigurationDetails.plist"


async def try_clear_cloud_configuration(udid: str) -> dict[str, Any]:
    """路线 A（首选）：监管在本机的落盘形态就是设备端"云端配置"（MCInstall 服务，
    官方私有接口，pymobiledevice3 已封装 Get/SetCloudConfiguration）。
    先尝试直接清空/删除监督字段；若设备校验签名拒绝，再回落路线 B 备份恢复改写。

    TODO(M1)：真机已实测——设备上已有云端配置时，任何 SetCloudConfiguration
    都会被拒（CloudConfigurationAlreadyPresentError，要求先抹机），路线 A 在
    已激活设备上走不通，实际清理以路线 B（备份恢复改写配置域）为主。
    保留此尝试仅针对"无云端配置但仍有监管显示"的边缘形态。
    """
    lockdown = await device.connect(udid)
    mc = MobileConfigService(lockdown)
    cc = await mc.get_cloud_configuration()
    if not cc:
        return {"ok": True, "state": "no-cloud-config"}
    try:
        await mc.set_cloud_configuration({})
        after = await mc.get_cloud_configuration()
        return {"ok": not after, "before_keys": sorted(cc), "after": after}
    except Exception as exc:
        return {"ok": False, "error": str(exc), "before_keys": sorted(cc)}


async def safety_backup(udid: str, out_dir: str) -> str:
    """全量备份到电脑，作为恢复失败时的数据保险。耗时最长，可中断重来。"""
    lockdown = await device.connect(udid)
    backups = Mobilebackup2Service(lockdown)
    os.makedirs(out_dir, exist_ok=True)
    await backups.backup(full=True, backup_directory=out_dir)
    return out_dir


def build_min_restore_set(base_dir: str, replacements: dict[str, bytes], domain: str = SUPERVISION_DOMAIN) -> str:
    """从设备自身备份（base_dir 为备份根，即包含 Info.plist/Manifest.db 的目录）
    裁剪出只含目标域的最小恢复集，并把 replacements 中列出的域内文件替换为新内容。

    真机验证（M1）：Manifest.db 中删除的域，设备端恢复时不会请求对应文件；
    替换文件内容必须同步更新 Files.file 元数据归档里的 Size，否则设备校验失败。
    恢复范围由清单裁剪天然限定，无需额外域参数。
    """
    work_root = tempfile.mkdtemp(prefix="apd-restore-")
    udid = os.path.basename(base_dir.rstrip("/"))
    work = os.path.join(work_root, udid)
    os.makedirs(work)
    db_src = os.path.join(work, "Manifest.db")
    shutil.copy2(os.path.join(base_dir, "Manifest.db"), db_src)
    for name in ("Info.plist", "Manifest.plist", "Status.plist"):
        src = os.path.join(base_dir, name)
        if os.path.exists(src):
            shutil.copy2(src, os.path.join(work, name))

    import sqlite3

    con = sqlite3.connect(db_src)
    cur = con.execute("SELECT fileID, relativePath FROM Files WHERE domain=?", (domain,))
    rows = {path: fid for fid, path in cur.fetchall()}
    con.execute("DELETE FROM Files WHERE domain IS NULL OR domain != ?", (domain,))
    # 设备会按清单索要域内全部文件正文，未替换的必须原样在场（硬链接省时间）
    for rel_path, fid in rows.items():
        if rel_path in replacements:
            continue
        src = os.path.join(base_dir, fid[:2], fid)
        if not os.path.exists(src):
            continue  # 目录行等无正文条目
        dst_dir = os.path.join(work, fid[:2])
        os.makedirs(dst_dir, exist_ok=True)
        try:
            os.link(src, os.path.join(dst_dir, fid))
        except OSError:
            shutil.copy2(src, os.path.join(dst_dir, fid))
    for rel_path, content in replacements.items():
        fid = rows.get(rel_path)
        if not fid:
            raise ValueError(f"域内不存在待替换文件: {rel_path}")
        hash_dir = os.path.join(work, fid[:2])
        os.makedirs(hash_dir, exist_ok=True)
        file_path = os.path.join(hash_dir, fid)
        with open(file_path, "wb") as f:
            f.write(content)
        meta = con.execute("SELECT file FROM Files WHERE fileID=?", (fid,)).fetchone()[0]
        archived = plistlib.loads(meta)
        archived["$objects"][1]["Size"] = len(content)
        con.execute("UPDATE Files SET file=? WHERE fileID=?",
                    (plistlib.dumps(archived, fmt=plistlib.FMT_BINARY), fid))
    con.commit()
    con.close()
    for suffix in ("-wal", "-shm"):
        leftover = db_src + suffix
        if os.path.exists(leftover):
            os.remove(leftover)
    return work_root


async def restore_min_set(udid: str, restore_dir: str, reboot: bool = True) -> dict[str, Any]:
    """把最小恢复集写回设备（不抹数据）。

    restore_dir 为 build_min_restore_set 返回的根目录（内含以 UDID 命名的子目录）。
    skip_apps=True 避免触发 App Store 重装；remove=False 保证设备端不在清单内的
    用户数据一律不动。参数面（system/settings 组合）以 M1 真机实验定稿。
    """
    lockdown = await device.connect(udid)
    backups = Mobilebackup2Service(lockdown)
    await backups.restore(
        restore_dir,
        system=True,
        reboot=reboot,
        copy=False,
        settings=True,
        remove=False,
        skip_apps=True,
    )
    return {"ok": True}


async def run_clean(udid: str, backup_dir: str, dry_run: bool = False, confirmed: bool = False) -> dict[str, Any]:
    """完整流程。backup_dir 为事先 safety_backup 的落盘目录。
    confirmed=True 表示操作者已确认他平台设备的回弹风险。"""
    state = await device.inspect(udid)
    result: dict[str, Any] = {"state_before": state, "steps": []}

    preflight = device.supervision_preflight(state)
    result["preflight"] = preflight
    if preflight["level"] == "no-supervision":
        return {**result, "ok": True, "state": "无监管残留，无需清理"}
    if preflight["level"] == "foreign" and not confirmed:
        return {**result, "ok": False,
                "error": f"设备监管方为「{preflight['organization']}」，非本平台入网。"
                         "若该设备仍在对方 ABM 名下，清理后联网会被重新拉回监管。"
                         "确认承担此风险请加 --yes"}

    cc = await try_clear_cloud_configuration(udid)
    result["steps"].append({"cloud_config": cc})
    if dry_run:
        return {**result, "ok": True, "dry_run": True}

    if not cc.get("ok"):
        # 路线 B（主路线，真机已证 A 被拒）：备份恢复改写配置域内的云端配置文件
        base_dir = os.path.join(backup_dir, state["udid"])
        restore_dir = build_min_restore_set(
            base_dir,
            replacements={CC_PATH: plistlib.dumps({})},
        )
        result["steps"].append({"build_restore_set": restore_dir})
        await restore_min_set(udid, restore_dir)
        result["steps"].append({"restored": True})
    await asyncio.sleep(90)
    result["state_after"] = await device.inspect(udid)
    return {**result, "ok": True}
