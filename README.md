# apple-preserve-data（保资料下锁·门店设备端工具）

补全保资料解绑链的最后一环：设备已经走完服务端链（关组织激活锁 → 移除入网描述文件 → CheckOut → ABM 解绑），
但本机仍显示"此设备受远程管理"、监管标记仍在——本工具通过 USB 直连，走苹果官方备份恢复通道，
把设备本地的监管残留（MCMeta / 激活云端配置缓存）清理掉，**全程不碰用户数据**。

## 边界（硬约束）

- 只处理**自家平台入网**的设备：清理前校验设备上的入网描述文件属于我们的 EnrollmentID，不属于则拒绝执行。
- 联网模式必须先向管理台申请按次授权（工单凭证 + UDID 绑定的一次性 nonce），无授权不执行。
- `--offline` 仅限研发自测，产品发布版本会移除该开关。
- 依赖 pymobiledevice3（GPL-3.0），因此本项目以 GPL-3.0 发布并随包提供全部源码。

## 命令一览（M1 骨架，部分为待实现桩）

```
apd devices                    # 列出已连接的 iOS 设备
apd inspect --udid <UDID>      # 读取设备状态：系统版本/激活状态/描述文件列表/监管迹象
apd safety-backup --udid ... --out DIR   # 完整备份一份到电脑，作为恢复失败时的数据保险
apd clean --udid ...           # 核心流程：读状态 → 生成最小恢复集 → 写回设备 → 重启 → 自检 → 上报
apd verify --udid ...          # 独立复检（清理是否生效、有无回弹）
```

## 里程碑

- M1 协议链验证：在自家测试机（iOS 18 / 26）跑通 clean 全流程；确定 MCMeta 与 CloudConfigurationDetails 的读写原语和恢复参数。
- M2 平台对接：apple-mdm-backend 增加解绑工单"设备端清理"授权/上报接口，工具强制联网鉴权。
- M3 产品化：Windows 安装包（PyInstaller）、自动更新、门店操作向导、多语言。
- M4 扩面：iOS 版本白名单矩阵、回弹监测、远程停用开关。

## Windows 打包（M3 起用）

```
pyinstaller --onefile --name apd --collect-all pymobiledevice3 src/apple_preserve_data/cli.py
```

Windows 侧需要设备已安装 Apple Mobile Device Support（ iTunes/设备驱动自带 ），工具启动时自检 usbmuxd。

## 开发

```
python3.12 -m venv .venv && source .venv/bin/activate
pip install -e .
apd devices
```
