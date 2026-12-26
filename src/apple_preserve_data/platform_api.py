"""与管理台对接：按次授权、结果上报。接口在 apple-mdm-backend 的 M2 里程碑实现。"""

from __future__ import annotations

import json
import urllib.request
import uuid

from .config import APD_SERVER, DATA_DIR


def machine_id() -> str:
    import os
    path = os.path.join(DATA_DIR, "machine.id")
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        mid = uuid.uuid4().hex
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(path, "w") as f:
            f.write(mid)
        return mid


def _post(path: str, payload: dict) -> dict:
    req = urllib.request.Request(
        APD_SERVER + path,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read())


def authorize(udid: str, order_id: str, token: str) -> dict:
    """申请设备端清理授权。服务端校验：工单已到设备端清理环节、设备归属本企业、
    UDID 绑定的一次性 nonce。返回 {"nonce": ..., "expires": ...}。"""
    return _post(
        "/api/v1/apple/devices/%s/cleanup/authorize" % udid,
        {"order_id": order_id, "machine_id": machine_id()},
    )


def report_result(udid: str, result: dict, token: str) -> None:
    _post(
        "/api/v1/apple/devices/%s/cleanup/report" % udid,
        {"machine_id": machine_id(), "result": result},
    )
