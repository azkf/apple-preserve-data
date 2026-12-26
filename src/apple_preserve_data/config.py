import os
import sys

APD_SERVER = os.environ.get("APD_SERVER", "https://api.zeroonedefense.ltd")
DATA_DIR = os.path.expanduser(
    "~/Library/Application Support/APD"
    if sys.platform == "darwin"
    else os.path.join(os.environ.get("APPDATA", "."), "APD")
)

# 已通过真机验证的 iOS 构建号白名单（M1 起逐步填充，未列入的版本工具拒绝执行）
SUPPORTED_BUILDS: set[str] = set()

# 自家平台入网描述文件的标识前缀，清理前校验用（与后端 ConfigProfileService 保持一致）
ENROLLMENT_PREFIX = "com.zeroone.mdm.apple.enroll."

OFFLINE_ALLOWED = os.environ.get("APD_OFFLINE") == "1"
