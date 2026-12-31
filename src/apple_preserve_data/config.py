from __future__ import annotations

import json
import os
import sys

DATA_DIR = os.path.expanduser(
    "~/Library/Application Support/APD"
    if sys.platform == "darwin"
    else os.path.join(os.environ.get("APPDATA", "."), "APD")
)

DEFAULT_SERVER = "https://mdm.zeroonedefense.ltd"
SETTINGS_PATH = os.path.join(DATA_DIR, "settings.json")


def load_settings() -> dict:
    try:
        with open(SETTINGS_PATH, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _env_pinned() -> bool:
    return bool(os.environ.get("APD_SERVER"))


# 服务地址解析优先级：环境变量（联调用）> 本地设置文件（界面里改）> 内置默认。
# 界面上不展示该地址，只在「高级设置」弹窗里可改，改后立即生效并持久化。
_server = os.environ.get("APD_SERVER") or load_settings().get("server") or DEFAULT_SERVER
APD_SERVER = _server
# 版本公告文件，随前端站点发布（源文件在 web/mdmweb/public/apd/latest.json）
APD_LATEST_URL = os.environ.get("APD_LATEST_URL", APD_SERVER + "/apd/latest.json")


def set_server(url: str) -> bool:
    """持久化服务地址并刷新运行时全局值；环境变量联调时不被覆盖，返回是否实际生效。"""
    global APD_SERVER, APD_LATEST_URL
    os.makedirs(DATA_DIR, exist_ok=True)
    settings = load_settings()
    settings["server"] = url
    tmp = SETTINGS_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(settings, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, SETTINGS_PATH)
    try:
        os.chmod(SETTINGS_PATH, 0o600)
    except OSError:
        pass
    if _env_pinned():
        return False
    APD_SERVER = url
    if not os.environ.get("APD_LATEST_URL"):
        APD_LATEST_URL = url + "/apd/latest.json"
    return True


def reset_server() -> str:
    """清除本地设置里的服务地址，恢复默认域名（环境变量联调时不生效）。"""
    global APD_SERVER, APD_LATEST_URL
    settings = load_settings()
    if "server" in settings:
        settings.pop("server")
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(SETTINGS_PATH, "w", encoding="utf-8") as fh:
            json.dump(settings, fh, ensure_ascii=False, indent=2)
    if not _env_pinned():
        APD_SERVER = DEFAULT_SERVER
        if not os.environ.get("APD_LATEST_URL"):
            APD_LATEST_URL = DEFAULT_SERVER + "/apd/latest.json"
    return APD_SERVER


# 苹果构建号前两位对应大版本：22x=iOS 18，23x=iOS 26，24x=iOS 27，25x=iOS 28。
# 恢复链路在同一大版本系内一致，按系放开；18 及更早（22x）苹果改过恢复语义且未实测，继续拦截。
SUPPORTED_SERIES: frozenset[int] = frozenset({23, 24, 25})


def build_supported(build: str | None) -> bool:
    """iOS 26/27/28 大版本系内放行（2026-12-28 起按系放开，产品负责人决定逐版自测）。"""
    if not build:
        return False
    head = build[:2]
    return head.isdigit() and int(head) in SUPPORTED_SERIES

# 自家平台入网描述文件的标识前缀，清理前校验用（与后端 ConfigProfileService 保持一致）
ENROLLMENT_PREFIX = "com.zeroone.mdm.apple.enroll."

# 退网后描述文件列表为空，归属判定改用云端配置里的入网主机名与组织名关键词
OWN_ENROLL_HOST = "zeroonedefense.ltd"
OWN_ORG_NAMES = ["Zero One Defense", "零一防线"]

OFFLINE_ALLOWED = os.environ.get("APD_OFFLINE") == "1"
