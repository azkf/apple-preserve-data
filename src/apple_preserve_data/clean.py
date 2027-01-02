"""清理流水线：读状态 → 最小恢复集 → 写回 → 重启 → 自检。

M1 阶段目标：在自家测试机上确定三个原语——
  a) 读取设备当前 MCMeta 与 CloudConfigurationDetails.plist 的可靠通道；
  b) 最小恢复集（只含配置域）经 mobilebackup2 写回的设备端行为与所需恢复参数；
  c) 写回后哪些字段会被苹果权威数据覆盖（回弹面）。
以下实现为骨架，标注 TODO(M1) 的必须真机验证后定稿。
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import plistlib
import shutil
import tempfile
from typing import Any

from pymobiledevice3.services.diagnostics import DiagnosticsService
from pymobiledevice3.services.mobile_activation import MobileActivationService
from pymobiledevice3.services.mobile_config import MobileConfigService
from pymobiledevice3.services.mobilebackup2 import Mobilebackup2Service

from . import device

log = logging.getLogger("apd.clean")

# M1 真机备份验证：监管残留落在配置域（24B156 / iOS 27.2.1 实测）
SUPERVISION_DOMAIN = "SysSharedContainerDomain-systemgroup.com.apple.configurationprofiles"
CC_PATH = "Library/ConfigurationProfiles/CloudConfigurationDetails.plist"
# 配置域在设备快照流里的路径特征（流里只带容器标识，不带域名前缀）
CC_STREAM_MARK = "systemgroup.com.apple.configurationprofiles"
# 照片视频域（相册库正文所在）。真机踩坑（2027-01-02）两条定论：
# ①回写清单完全不含该域时，设备恢复按"照片为空"重建相册库（洗照片）；
# ②回写该域任何文件正文又会触发 iOS 媒体重新入库，入库对相似图去重，
#   连拍近似图会被削成空壳（白图+云朵）。定稿方案：清单里只保留该域的
#   目录行"在场"，一个文件都不回写，设备相册库与文件原样不动。
MEDIA_DOMAIN = "CameraRollDomain"
# 样板清单：一台已备份设备的 Manifest 四件套，用于"模板欺骗"式增量备份
TEMPLATE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "templates", "ios_backup")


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


def _fast_parent(backup_dir: str) -> str:
    """快速通道伪造备份的独立父目录，避免覆盖用户已有的全量备份 backup_dir/<udid>。
    backup() 会把结果再嵌一层 <parent>/<udid>，与 build_min_restore_set 期望一致。"""
    return os.path.join(backup_dir, ".apd_fast")


def prepare_template_backup(backup_dir: str, udid: str) -> str:
    """用样板清单伪造一个"已有备份"目录（P4 手法）。

    设备走增量协议时会先读电脑侧清单再比对：样板里删掉了配置域条目，
    设备就会把配置域文件重新发过来；其余条目保留并预建空占位文件，
    设备认为已备份过直接跳过——实测 30 秒级拿到配置域全部正文文件，
    无需全量备份（照片域不回写文件，正文也无须抓取，见 MEDIA_DOMAIN
    注释）。落在独立父目录 .apd_fast 下，返回设备备份目录
    <backup_dir>/.apd_fast/<udid>。

    备份协议只认 父目录/<UDID> 这一落点，无法在暂存名上跑，因此上一次
    的成果先挪到 <UDID>.prev 保管：真机踩坑——设备停在设置向导时增量备份
    会被拒（MBErrorDomain/212），若原地重建会把上次成功抓取的文件连带清掉，
    恢复回写就没有数据基础了。成功由 caller 删除 .prev，失败由 caller 还原。"""
    parent = _fast_parent(backup_dir)
    work = os.path.join(parent, udid)
    prev = work + ".prev"
    shutil.rmtree(prev, ignore_errors=True)
    if os.path.isdir(work):
        os.rename(work, prev)
    os.makedirs(work)
    for name in ("Manifest.plist", "Status.plist", "Info.plist", "Manifest.db"):
        shutil.copy2(os.path.join(TEMPLATE_DIR, name), work)
    import sqlite3

    db = os.path.join(work, "Manifest.db")
    con = sqlite3.connect(db)
    con.execute("DELETE FROM Files WHERE domain=?", (SUPERVISION_DOMAIN,))
    con.commit()
    fids = [r[0] for r in con.execute(
        "SELECT fileID FROM Files WHERE fileID IS NOT NULL").fetchall()]
    con.close()
    empty = os.path.join(work, ".empty")
    open(empty, "wb").close()
    for fid in fids:
        if len(fid) < 2:
            continue
        hash_dir = os.path.join(work, fid[:2])
        os.makedirs(hash_dir, exist_ok=True)
        p = os.path.join(hash_dir, fid)
        if not os.path.exists(p):
            os.link(empty, p)
    os.remove(empty)
    return work


def _prev_path(work: str) -> str:
    return work + ".prev"


def commit_template_backup(work: str) -> None:
    """增量备份成功后丢弃上一次的保管目录。"""
    shutil.rmtree(_prev_path(work), ignore_errors=True)


def rollback_template_backup(work: str) -> str | None:
    """增量备份失败：清掉半成品，把上一次的成功抓取还原回来。"""
    prev = _prev_path(work)
    shutil.rmtree(work, ignore_errors=True)
    if os.path.isdir(prev):
        os.rename(prev, work)
        return work
    return None


def last_fast_backup(backup_dir: str, udid: str) -> str | None:
    """复用上一次快速通道抓好的配置域备份目录（含 CC 正文才算可用）。"""
    work = os.path.join(_fast_parent(backup_dir), udid)
    if os.path.exists(os.path.join(work, "Manifest.db")) and _cc_body_ready(work):
        return work
    return None


def _cc_body_ready(work_dir: str) -> bool:
    """校验增量备份确实拿到了云端配置文件正文（编号=域名-路径的 SHA1）。"""
    fid = hashlib.sha1(f"{SUPERVISION_DOMAIN}-{CC_PATH}".encode()).hexdigest()
    p = os.path.join(work_dir, fid[:2], fid)
    return os.path.exists(p) and os.path.getsize(p) > 0


SETUP_NOT_FINISHED_MARKS = ("MBErrorDomain/212", "Unable to backup until Setup is finished")


MEDIA_EXT = (".jpg", ".jpeg", ".heic", ".heif", ".png", ".tiff", ".gif", ".mov", ".mp4")


async def media_inventory(udid: str) -> dict[str, Any]:
    """相册在场性清点（只读）：数 /DCIM 的媒体文件与总字节，读相册库登记的资产条数。
    用于清理前后对比——照片域只声明在场不回写文件，正常应逐项相等。"""
    from pymobiledevice3.services.afc import AfcService
    import sqlite3

    lockdown = await device.connect(udid)
    async with AfcService(lockdown) as afc:
        files = 0
        total = 0

        async def walk(d: str, depth: int) -> None:
            nonlocal files, total
            try:
                entries = await afc.listdir(d)
            except Exception:  # noqa: BLE001 目录不存在按空计
                return
            for e in entries:
                p = d + "/" + e
                if e.lower().endswith(MEDIA_EXT):
                    files += 1
                    try:
                        total += (await afc.stat(p)).get("st_size", 0)
                    except Exception:  # noqa: BLE001
                        pass
                elif depth > 0 and not e.startswith("."):
                    await walk(p, depth - 1)
        await walk("/DCIM", 3)
        assets = None
        try:
            import tempfile as _tf
            with _tf.TemporaryDirectory(prefix="apd-inv-") as t:
                local = os.path.join(t, "p.db")
                await afc.pull("/PhotoData/Photos.sqlite", local)
                con = sqlite3.connect(f"file:{local}?mode=ro", uri=True)
                assets = con.execute("SELECT COUNT(*) FROM ZASSET").fetchone()[0]
                con.close()
        except Exception as exc:  # noqa: BLE001 库文件读不到不算清点失败
            log.debug("相册库读取失败: %s", exc)
        return {"files": files, "bytes": total, "assets": assets}


def media_inventory_verdict(before: dict[str, Any] | None,
                            after: dict[str, Any] | None) -> str | None:
    """对比两轮清点，异常返回操作员可读提示，正常返回 None。"""
    if not before or not after:
        return None
    if after["files"] < before["files"] or after["bytes"] < before["bytes"]:
        return ("相册文件数量与清理前不一致，请勿在相册中删除任何图片，"
                "先联系技术支持核对")
    if (before.get("assets") is not None and after.get("assets") is not None
            and after["assets"] < before["assets"]):
        return ("相册条目数与清理前不一致，请勿在相册中删除任何图片，"
                "先联系技术支持核对")
    return None


def is_setup_blocked_error(exc: BaseException) -> bool:
    """设备停在设置向导未走完时不受理备份（真机实测 MBErrorDomain/212）。"""
    text = str(exc)
    return any(mark in text for mark in SETUP_NOT_FINISHED_MARKS)


async def fetch_cc_via_template(udid: str, backup_dir: str) -> str:
    """P4+P5：伪造增量目录后跑增量备份，只收配置域文件正文。

    失败或没拿到目标文件正文时清掉半成品、还原上一次的成功抓取，
    并把"设备停在设置向导不受理备份"翻译成可读中文。"""
    parent = _fast_parent(backup_dir)
    work = prepare_template_backup(backup_dir, udid)
    lockdown = await device.connect(udid)
    backups = Mobilebackup2Service(lockdown)

    def keep(bf) -> bool:
        return CC_STREAM_MARK in ((bf.file_name or "") + "|" + (bf.device_name or ""))

    try:
        await backups.backup(full=False, backup_directory=parent, filter_callback=keep)
        if not _cc_body_ready(work):
            raise RuntimeError("增量备份未回传 CloudConfigurationDetails.plist 正文")
    except Exception as exc:  # noqa: BLE001
        rollback_template_backup(work)
        if is_setup_blocked_error(exc):
            raise RuntimeError(
                "设备当前停在设置向导（系统不受理备份）。"
                "若设备此前已用本工具抓取过配置域，将直接复用旧抓取继续；否则请先走完设备上的设置流程。"
            ) from exc
        raise
    commit_template_backup(work)
    return work


def zeroed_domain_plists(base_dir: str, domain: str = SUPERVISION_DOMAIN) -> dict[str, bytes]:
    """列出备份清单里配置域全部有正文的 plist，逐一给出"归零"内容。

    真机踩坑（iPad / 23H131）：只替换 CloudConfigurationDetails 一个文件时，
    用户设置缓存与限制事件日志（UserSettings / MCSettingsEvents / MCProfileEvents
    等）仍是上一轮托管的内容原样写回，设备重启后卡在"正在设置设备管理服务"。
    因此整个配置域一律写成空状态，让 profiled 从零重算。
    PayloadManifest 保留空结构写法，其余写空字典。"""
    import sqlite3

    con = sqlite3.connect(os.path.join(base_dir, "Manifest.db"))
    rows = con.execute(
        "SELECT fileID, relativePath FROM Files WHERE domain=?", (domain,)).fetchall()
    con.close()
    replacements: dict[str, bytes] = {}
    for fid, rel in rows:
        if not rel or not rel.endswith(".plist"):
            continue
        p = os.path.join(base_dir, fid[:2], fid)
        if not (os.path.exists(p) and os.path.getsize(p) > 0):
            continue  # 无正文的行不新写文件，避免在设备端凭空造文件
        if rel.endswith("PayloadManifest.plist"):
            replacements[rel] = plistlib.dumps({"HiddenProfiles": [], "OrderedProfiles": []})
        else:
            replacements[rel] = plistlib.dumps({})
    if CC_PATH not in replacements:
        raise RuntimeError("备份清单里缺少 CloudConfigurationDetails.plist 正文，不能作为回写基础")
    return replacements


def resolve_backup(backup_dir: str, udid: str) -> str | None:
    """在 backup_dir 里找一份可用备份（含 Manifest.db 的目录），找不到返回 None。

    依次尝试：backup_dir 本身（CLI 直接把 safety-backup 落盘目录传进来的场景）、
    名为 <UDID> 的子目录（历史备份落点）、<UDID>_<时间戳> 中最新的一份
    （GUI 备份按钮的落点）。"""
    def usable(path: str) -> bool:
        return os.path.exists(os.path.join(path, "Manifest.db"))

    if usable(backup_dir):
        return backup_dir
    if not os.path.isdir(backup_dir):
        return None
    cands = [p for name in os.listdir(backup_dir)
             if (name == udid or name.startswith(udid + "_"))
             and usable(p := os.path.join(backup_dir, name))]
    if not cands:
        return None
    exact = os.path.join(backup_dir, udid)
    if exact in cands:
        return exact
    return max(cands, key=os.path.getmtime)


def build_min_restore_set(base_dir: str, replacements: dict[str, bytes],
                          domain: str = SUPERVISION_DOMAIN,
                          keep_domains: tuple[str, ...] = (SUPERVISION_DOMAIN, MEDIA_DOMAIN)) -> str:
    """从设备自身备份（base_dir 为备份根，即包含 Info.plist/Manifest.db 的目录）
    裁剪出只含 keep_domains 的回写集，并把 replacements 中列出的域内文件替换为新内容。

    真机验证（M1）：Manifest.db 中删除的域，设备端恢复时不会请求对应文件；
    替换文件内容必须同步更新 Files.file 元数据归档里的 Size，否则设备校验失败。
    真机踩坑（2027-01-02）定稿的清单规则：
      1. 照片域必须在清单里"在场"（哪怕只有目录行），完全缺席时设备恢复会把
         相册重建为空（洗照片）；
      2. 照片域一律不回写文件行——iOS 恢复只要收到媒体文件就重新入库，入库自带
         相似图去重（同日第二个坑：连拍近似图资源行被削成空壳，相册显示白图+
         云朵标记）。设备自己的相册库与照片文件不在清单里，remove=False 时
         一律原样不动，也就不会触发重建；
      3. 其余保留域内"列了行却没落正文"的非目录行必须删，否则设备拒收整份
         备份（MBErrorDomain/205）；目录行一律保留，删了设备不建父目录，
         恢复中途写文件报缺路径（MBErrorDomain/4）。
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
    placeholders = ",".join("?" * len(keep_domains))
    keep_rows = con.execute(
        f"SELECT fileID, domain, relativePath, file FROM Files WHERE domain IN ({placeholders})",
        keep_domains).fetchall()
    dropped: set[str] = set()
    for fid, dom, _rel, meta in keep_rows:
        if not fid:
            continue
        archived = plistlib.loads(meta) if meta else {}
        obj = (archived.get("$objects", [{}, {}])[1] or {})
        is_dir = (obj.get("Mode", 0) & 0o170000) == 0o040000
        if is_dir:
            continue
        if dom == MEDIA_DOMAIN:
            dropped.add(fid)  # 照片域只留目录骨架，文件行全删（见 docstring 规则2）
        elif not os.path.exists(os.path.join(base_dir, fid[:2], fid)):
            dropped.add(fid)
    con.executemany("DELETE FROM Files WHERE fileID=?", [(d,) for d in dropped])
    con.execute(f"DELETE FROM Files WHERE domain IS NULL OR domain NOT IN ({placeholders})",
                keep_domains)
    # 设备会按清单索要域内全部文件正文，未替换的必须原样在场（硬链接省时间）
    for fid, _dom, rel_path, _meta in keep_rows:
        if not fid or fid in dropped or rel_path in replacements:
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
    真机踩坑（2027-01-02）：增量备份刚结束时设备端备份服务还忙，立刻发恢复
    会在握手被掐断（ConnectionTerminatedError），先缓 15 秒再连。
    """
    await asyncio.sleep(15)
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


async def finalize_activation(udid: str) -> dict[str, Any]:
    """激活收尾（真机验证 2026-12-29，iPadOS 26.7.3）：配置域归零写回并重启后，
    设备可能卡在"正在设置设备管理服务"。反激活 → 主机代理苹果激活握手 → 主机
    通过诊断通道远程重启设备（重启是设置走完的必要条件，真机验证手动重启有效），
    设备即可带着资料完成进入桌面。激活报文由本机直连 albert.apple.com 发出，
    设备侧无需联网。"""
    lockdown = await device.connect(udid)
    ma = MobileActivationService(lockdown)
    before = await ma.state()
    if before != "Unactivated":
        await ma.deactivate()
        deadline = asyncio.get_event_loop().time() + 120
        reached = False
        while asyncio.get_event_loop().time() < deadline:
            await asyncio.sleep(3)
            try:
                if await ma.state() == "Unactivated":
                    reached = True
                    break
            except Exception:  # noqa: BLE001 反激活瞬间服务短暂不可达
                continue
        if not reached:
            return {"ok": False, "before": before,
                    "error": "反激活后 2 分钟设备仍未进入未激活状态，请重启设备后重试收尾步骤"}
    await asyncio.wait_for(ma.activate(skip_apple_id_query=True), 150)
    after = await ma.state()
    auto_reboot = False
    if after == "Activated":
        auto_reboot = await reboot_via_diagnostics(udid)
    return {"ok": after == "Activated", "before": before, "after": after,
            "auto_reboot": auto_reboot, "need_user_reboot": not auto_reboot}


async def reboot_via_diagnostics(udid: str) -> bool:
    """诊断通道远程重启。真机注意：设备是在服务连接断开后才真正重启，
    发出 Restart 请求必须关闭服务才算完成；失败不抛异常，交上层回落手动重启。"""
    try:
        lockdown = await device.connect(udid)
        diag = DiagnosticsService(lockdown)
        await diag.restart()
        await diag.close()
        return True
    except Exception as exc:  # noqa: BLE001
        log.warning("诊断通道远程重启失败: %s", exc)
        return False


async def run_clean(udid: str, backup_dir: str, dry_run: bool = False, confirmed: bool = False, try_fast: bool = True) -> dict[str, Any]:
    """完整流程。backup_dir 为备份根目录（也可直接传某次 safety_backup 的落盘目录）。
    优先走"模板欺骗"增量备份快速拿到配置域（无需全量备份，try_fast=True）；
    快速通道失败再复用电脑侧已有备份；两者都不可用则返回 need_backup=True，
    交由上层询问用户是否先做全量备份。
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
    restored = False
    if dry_run:
        return {**result, "ok": True, "dry_run": True}

    if not cc.get("ok"):
        # 路线 B（主路线，真机已证 A 被拒）：备份恢复把整个配置域写回空状态。
        # 真机踩坑（23H131）：只清 CloudConfigurationDetails 一个文件，
        # 其余托管状态缓存原样回写，设备会卡在"正在设置设备管理服务"，故全域归零。
        base_dir = None
        if try_fast:
            # 先试"模板欺骗"快速通道：伪造增量目录 + 增量备份，只回传配置域正文，
            # 约半分钟
            try:
                base_dir = await fetch_cc_via_template(udid, backup_dir)
                result["steps"].append({"fast_backup": base_dir})
            except Exception as exc:  # noqa: BLE001 快速通道失败退回复用旧抓取/全量备份
                result["steps"].append({"fast_backup_failed": str(exc)})
                base_dir = None
        if base_dir is None:
            base_dir = last_fast_backup(backup_dir, state["udid"])
            if base_dir:
                result["steps"].append({"reuse_fast_backup": base_dir})
        setup_blocked = any("设置向导" in str(s.get("fast_backup_failed", ""))
                            for s in result["steps"])
        if base_dir is None:
            base_dir = resolve_backup(backup_dir, state["udid"])
        if base_dir is None:
            return {**result, "ok": False, "need_backup": True,
                    "setup_blocked": setup_blocked,
                    "error": "设备当前不受理备份，且电脑侧未找到可用备份，无法继续清理。"
                             "若设备停在设置向导，请先走完设置流程；或先完成一次全量备份再继续清理。"
                             if setup_blocked else
                             "电脑侧未找到可用备份，本次清理需要设备全量备份作为数据基础。"
                             "可选择先完成一次全量备份再继续清理。"}
        try:
            replacements = zeroed_domain_plists(base_dir)
        except RuntimeError as exc:
            return {**result, "ok": False, "need_backup": True,
                    "error": f"备份不可用：{exc}，需要重新抓取或全量备份。"}
        restore_dir = build_min_restore_set(base_dir, replacements=replacements)
        result["steps"].append({"build_restore_set": restore_dir,
                                "zeroed_plists": len(replacements)})
        try:
            media_before = await media_inventory(udid)
            result["steps"].append({"media_before": media_before})
        except Exception as exc:  # noqa: BLE001 清点失败不阻断清理
            media_before = None
            result["steps"].append({"media_inventory_failed": str(exc)})
        await restore_min_set(udid, restore_dir)
        restored = True
        result["steps"].append({"restored": True})
    # 恢复后设备自动重启，轮询复检直到设备回到 USB 视野（最长 5 分钟）
    state_after = None
    deadline = asyncio.get_event_loop().time() + 300
    while asyncio.get_event_loop().time() < deadline:
        await asyncio.sleep(20)
        try:
            state_after = await device.inspect(udid)
            break
        except Exception:  # noqa: BLE001 设备还在重启中
            continue
    if state_after is None:
        return {**result, "ok": False,
                "error": "恢复已执行，但 5 分钟内未等到设备回到电脑，无法复检，请联系技术支持。"}
    if restored:
        # 相册对比：照片域只声明在场不回写文件，正常应逐项不减
        try:
            media_after = await media_inventory(udid)
            result["steps"].append({"media_after": media_after})
            warn = media_inventory_verdict(media_before, media_after)
            if warn:
                result["media_warning"] = warn
        except Exception as exc:  # noqa: BLE001 复检清点失败不阻断收尾
            result["steps"].append({"media_inventory_failed": str(exc)})
        # 激活收尾只在真正做过备份回写的分支执行，避免对健康设备无谓反激活
        try:
            fin = await finalize_activation(udid)
        except Exception as exc:  # noqa: BLE001
            fin = {"ok": False, "error": str(exc)}
        result["steps"].append({"activation_finalize": fin})
        if fin.get("ok"):
            result["auto_rebooted"] = bool(fin.get("auto_reboot"))
            result["need_user_reboot"] = bool(fin.get("need_user_reboot"))
        else:
            result["finalize_error"] = fin.get("error", "激活收尾未完成")
    result["state_after"] = state_after
    ok = not state_after.get("supervised")
    result["state"] = ("清理完成，复检无监管残留" if ok
                       else "恢复已执行，但复检仍存在监管残留")
    if ok and result.get("auto_rebooted"):
        result["state"] += "；激活收尾已完成，设备已自动重启，稍候走完设置即进入桌面"
    elif ok and result.get("need_user_reboot"):
        result["state"] += "；激活收尾已完成，请手动重启设备一次，再让其走完设置"
    if result.get("media_warning"):
        result["state"] += "；注意：" + result["media_warning"]
    return {**result, "ok": ok}
