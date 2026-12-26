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
        "udid": lockdown.unique_device_id,
        "serial": values.get("SerialNumber"),
        "product": values.get("ProductType"),
        "ios_version": values.get("ProductVersion"),
        "build": values.get("BuildVersion"),
        "activation_state": values.get("ActivationState"),
        "device_name": values.get("DeviceName"),
    }
    try:
        from pymobiledevice3.services.mobile_gestalt import MobileGestaltService
        gestalt = MobileGestaltService(lockdown)
        info["supervised"] = await gestalt.getvalue("supervised")
    except Exception:
        # M1 待办：确认 iOS 17/18/26 上取 supervised 标记的可靠途径
        info["supervised"] = None
    try:
        mc = MobileConfigService(lockdown)
        profiles = await mc.get_profile_list()
        info["profiles"] = sorted(profiles.get("ProfileList", {}))
    except Exception as exc:
        info["profiles_error"] = str(exc)
    return info


def is_own_enrollment(profile_identifiers: list[str]) -> bool:
    from .config import ENROLLMENT_PREFIX
    return any(p.startswith(ENROLLMENT_PREFIX) for p in profile_identifiers)
