"""把样板四件套目录加密封装成单个 .bin（AES-256-GCM，scrypt 派生口令）。

用法：APD_TPL_PWD=口令 python scripts/encrypt_templates.py <模板目录> <输出.bin>
明文样板含送样设备标识，只允许以密文形态进公开仓库；口令仅存 GitHub Secrets
与本机的样板目录里，任何情况下不得提交。
"""
import os
import sys
import zipfile
from io import BytesIO

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

NEED = ("Info.plist", "Manifest.plist", "Status.plist", "Manifest.db")


def main() -> None:
    src, dst = sys.argv[1], sys.argv[2]
    pwd = os.environ.get("APD_TPL_PWD", "")
    if not pwd:
        sys.exit("缺 APD_TPL_PWD 环境变量")
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for name in NEED:
            p = os.path.join(src, name)
            if not os.path.exists(p):
                sys.exit(f"模板目录缺文件: {p}")
            z.write(p, name)
    plain = buf.getvalue()
    salt = os.urandom(16)
    nonce = os.urandom(16)
    key = Scrypt(salt=salt, length=32, n=2**15, r=8, p=1).derive(pwd.encode())
    with open(dst, "wb") as f:
        f.write(salt + nonce + AESGCM(key).encrypt(nonce, plain, None))
    print(f"加密完成: {dst}（明文 zip {len(plain)} 字节）")


if __name__ == "__main__":
    main()
