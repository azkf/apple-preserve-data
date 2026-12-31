"""云服务对接：账号登录（复用平台账号体系）、积分查询、按次授权与结果上报。

接口契约见 docs/M2-独立产品方案.md；登录口径对齐管理台前端 mdm.ts：
口令信封 = "enc:v1:" + Base64(RSA-OAEP(SHA-256, MGF1-SHA256, JSON({"n":号牌,"p":明文})))，
号牌来自 GET /api/v1/auth/password-key（5 分钟、一次一用），必须放进密文里随口令一起提交。
"""

from __future__ import annotations

import base64
import json
import os
import time
import urllib.error
import urllib.request
import uuid

from . import config
from .config import DATA_DIR

SESSION_PATH = os.path.join(DATA_DIR, "session.json")


def machine_id() -> str:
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


def _request(path: str, payload: dict | None = None, token: str | None = None, method: str | None = None) -> dict:
    data = json.dumps(payload).encode() if payload is not None else None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(config.APD_SERVER + path, data=data, headers=headers,
                                 method=method or ("POST" if data is not None else "GET"))
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            body = json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        try:
            body = json.loads(exc.read())
        except Exception:
            raise RuntimeError(f"服务端 HTTP {exc.code}") from exc
    if body.get("code") != 200:
        raise RuntimeError(body.get("msg") or f"服务端返回 {body.get('code')}")
    return body.get("data") or {}


def _wrap_password(public_key_pem: str, password: str, nonce: str) -> str:
    from cryptography.hazmat.primitives.asymmetric import padding
    from cryptography.hazmat.primitives import hashes, serialization
    public_key = serialization.load_pem_public_key(public_key_pem.encode())
    payload = json.dumps({"n": nonce, "p": password}, separators=(",", ":")).encode()
    ciphertext = public_key.encrypt(
        payload,
        padding.OAEP(mgf=padding.MGF1(algorithm=hashes.SHA256()),
                     algorithm=hashes.SHA256(), label=None),
    )
    return "enc:v1:" + base64.b64encode(ciphertext).decode()


def captcha_get() -> dict:
    """生成滑块验证码（底图/拼图 base64 与 id），登录被要求二次验证时使用。"""
    return _request("/api/v1/auth/captcha", {})


def captcha_check(captcha_id: str, track: dict) -> dict:
    """提交滑块拖动轨迹，通过后返回一次性 captchaToken（登录接口凭此再试）。"""
    return _request("/api/v1/auth/captcha/check", {"id": captcha_id, "track": track})


def login(username: str, password: str, captcha_token: str | None = None) -> dict:
    key = _request("/api/v1/auth/password-key")
    token = _request("/api/v1/auth/login", {
        "username": username,
        "password": _wrap_password(key["publicKeyPem"], password, key["nonce"]),
        "captchaToken": captcha_token,
    })
    os.makedirs(DATA_DIR, exist_ok=True)
    session = {
        "accessToken": token["accessToken"],
        "refreshToken": token["refreshToken"],
        "obtainedAt": int(time.time()),
        "expiresIn": token.get("expiresIn"),
    }
    with open(SESSION_PATH, "w") as f:
        json.dump(session, f)
    os.chmod(SESSION_PATH, 0o600)
    return session


def logout() -> None:
    session = load_session()
    if session and session.get("refreshToken"):
        try:
            _request("/api/v1/auth/logout", {"refreshToken": session["refreshToken"]})
        except Exception:
            pass
    if os.path.exists(SESSION_PATH):
        os.remove(SESSION_PATH)


def load_session() -> dict | None:
    try:
        with open(SESSION_PATH) as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return None


def current_token() -> str:
    session = load_session()
    if not session:
        raise RuntimeError("未登录，请先执行 apd login")
    return session["accessToken"]


def me() -> dict:
    return _request("/api/v1/auth/me", token=current_token())


def credits() -> dict:
    return _request("/api/v1/apd/credits", token=current_token())


def authorize(udid: str) -> dict:
    """预扣 1 积分并申请按次清理令牌（nonce 绑定 UDID 与账号）。"""
    return _request("/api/v1/apd/cleanup/authorize",
                    {"udid": udid, "machineId": machine_id()},
                    token=current_token())


def report_result(udid: str, nonce: str, ok: bool, detail: dict) -> dict:
    """上报结果：成功核销积分，失败由服务端超时自动退还。"""
    return _request("/api/v1/apd/cleanup/report",
                    {"udid": udid, "nonce": nonce, "machineId": machine_id(),
                     "ok": ok, "detail": detail},
                    token=current_token())
