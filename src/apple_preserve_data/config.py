import os
import sys

# 主后端对外域名与平台同站（mdm.zeroonedefense.ltd 的 nginx 代理 /api/v1 到后端）
APD_SERVER = os.environ.get("APD_SERVER", "https://mdm.zeroonedefense.ltd")
# 版本公告文件，随前端站点发布（源文件在 web/mdmweb/public/apd/latest.json）
APD_LATEST_URL = os.environ.get("APD_LATEST_URL", APD_SERVER + "/apd/latest.json")
DATA_DIR = os.path.expanduser(
    "~/Library/Application Support/APD"
    if sys.platform == "darwin"
    else os.path.join(os.environ.get("APPDATA", "."), "APD")
)

# 已通过真机验证的 iOS 构建号白名单（M1 起逐步填充，未列入的版本工具拒绝执行）
SUPPORTED_BUILDS: set[str] = {
    "24B156",  # iPhone12,1 / iOS 27.2.1，2026-12-26 全链路实测通过（含资料无损与界面确认）
}

# 自家平台入网描述文件的标识前缀，清理前校验用（与后端 ConfigProfileService 保持一致）
ENROLLMENT_PREFIX = "com.zeroone.mdm.apple.enroll."

# 退网后描述文件列表为空，归属判定改用云端配置里的入网主机名与组织名关键词
OWN_ENROLL_HOST = "zeroonedefense.ltd"
OWN_ORG_NAMES = ["Zero One Defense", "零一防线"]

OFFLINE_ALLOWED = os.environ.get("APD_OFFLINE") == "1"
