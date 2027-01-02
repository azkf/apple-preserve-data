"""解密 .bin 样板并还原四件套到目标目录，顺手打印清单行数做健全性校验。

用法：APD_TPL_PWD=口令 python scripts/decrypt_templates.py <输入.bin> <目标目录>
Windows 打包工作流在 pyinstaller 前调用本脚本还原明文样板。
"""
import os
import sqlite3
import sys
import zipfile
from io import BytesIO

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def main() -> None:
    src, dst = sys.argv[1], sys.argv[2]
    pwd = os.environ.get("APD_TPL_PWD", "")
    if not pwd:
        sys.exit("缺 APD_TPL_PWD 环境变量")
    blob = open(src, "rb").read()
    salt, nonce, ct = blob[:16], blob[16:32], blob[32:]
    key = Scrypt(salt=salt, length=32, n=2**15, r=8, p=1).derive(pwd.encode())
    plain = AESGCM(key).decrypt(nonce, ct, None)
    os.makedirs(dst, exist_ok=True)
    with zipfile.ZipFile(BytesIO(plain)) as z:
        z.extractall(dst)
    con = sqlite3.connect(os.path.join(dst, "Manifest.db"))
    n = con.execute("SELECT COUNT(*) FROM Files").fetchone()[0]
    con.close()
    print(f"样板已还原到 {dst}，Manifest.db Files 行数: {n}")


if __name__ == "__main__":
    main()
