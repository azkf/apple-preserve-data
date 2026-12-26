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


def is_own_device(inspect_state: dict) -> bool:
    """判断设备归属本平台。退网后描述文件列表为空，因此以云端配置里的
    入网地址与组织名为准，兼容仍挂着入网描述文件的情况。"""
    from .config import ENROLLMENT_PREFIX, OWN_ENROLL_HOST, OWN_ORG_NAMES
    if is_own_enrollment(inspect_state.get("profiles", [])):
        return True
    cc = inspect_state.get("cloud_configuration") or {}
    url = str(cc.get("ConfigurationURL", ""))
    if OWN_ENROLL_HOST in url:
        return True
    org = str(cc.get("OrganizationName", ""))
    return any(name in org for name in OWN_ORG_NAMES)
