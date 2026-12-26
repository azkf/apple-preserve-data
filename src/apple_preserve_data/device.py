"""USB 连接与设备状态读取（全部走苹果官方 lockdown 配对通道）。"""

from __future__ import annotations

from typing import Any

from pymobiledevice3.lockdown import create_using_usbmux
from pymobiledevice3.services.mobile_config import MobileConfigService
from pymobiledevice3.usbmux import list_devices


async def list_usb_udids() -> list[str]:
    return [d.serial for d in await list_devices() if d.serial]


async def connect(udid: str | None = None):
    return await create_using_usbmux(serial=udid)


async def inspect(udid: str | None = None) -> dict[str, Any]:
    lockdown = await connect(udid)
    values = await lockdown.get_value()
    info: dict[str, Any] = {
        "udid": lockdown.identifier,
        "serial": values.get("SerialNumber"),
        "product": values.get("ProductType"),
        "ios_version": values.get("ProductVersion"),
        "build": values.get("BuildVersion"),
        "activation_state": values.get("ActivationState"),
        "device_name": values.get("DeviceName"),
    }
    try:
        mc = MobileConfigService(lockdown)
        profiles = await mc.get_profile_list()
        info["profiles"] = sorted(profiles.get("ProfileList", {}))
        cc = await mc.get_cloud_configuration()
        info["cloud_configuration"] = cc
        # 清理后设备会重载一份不含监管字段的基础云端配置，因此以 IsSupervised 字段判定，
        # 不能用"配置非空"当监督标志
        info["supervised"] = bool(cc and cc.get("IsSupervised"))
    except Exception as exc:
        info["profiles_error"] = str(exc)
    return info


def is_own_enrollment(profile_identifiers: list[str]) -> bool:
    from .config import ENROLLMENT_PREFIX
    return any(p.startswith(ENROLLMENT_PREFIX) for p in profile_identifiers)


def supervision_preflight(inspect_state: dict) -> dict[str, Any]:
    """清理前置体检三态：
    - no-supervision：无监管残留，直接跳过；
    - own：云端配置指向自家平台入网（历史设备），放行；
    - foreign：他组织设备，可能仍在对方 ABM 名下、清理后会回弹，需操作者确认。
    """
    from .config import OWN_ENROLL_HOST, OWN_ORG_NAMES
    cc = inspect_state.get("cloud_configuration") or {}
    if not cc.get("IsSupervised"):
        return {"level": "no-supervision"}
    url = str(cc.get("ConfigurationURL", ""))
    org = str(cc.get("OrganizationName", "")) or "未知组织"
    if is_own_enrollment(inspect_state.get("profiles", [])) \
            or OWN_ENROLL_HOST in url or any(name in org for name in OWN_ORG_NAMES):
        return {"level": "own"}
    return {"level": "foreign", "organization": org, "configuration_url": url}
