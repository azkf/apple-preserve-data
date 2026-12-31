# apple-preserve-data（保资料下锁·独立工具）

独立发行的门店工具：设备已经走完服务端链（关组织激活锁 → 移除入网描述文件 → CheckOut → ABM 解绑），
但本机仍显示"此设备受远程管理"、监管标记仍在——本工具通过 USB 直连，走苹果官方备份恢复通道，
把设备本地的监管残留（云端配置缓存）清理掉，**全程不碰用户数据**。

产品定位（2026-12-26 拍板）：**不集成进 MDM 系统**——不进管理台界面、不挂解绑工单；
只复用平台账号做登录，计费走独立"积分"体系。详见 docs/M2-独立产品方案.md。

## 边界（硬约束）

- 任意已退管设备均可处理，但清理前做**前置体检**：
  - 无监管残留 → 直接跳过，不扣积分；
  - 监管方非本平台（他组织入网设备）→ 明示"可能仍在对方 ABM 名下，联网会回弹"，
    需操作者加 `--yes` 显式确认；
- 联网模式必须先登录平台账号，`clean` 前按次扣 1 积分（失败/超时自动退还），无授权不执行；
  积分充值：软件内展示官网企业微信二维码，由平台管理员在管理台给账号充值。
- iOS 大版本系闸（`config.py` SUPPORTED_SERIES / build_supported）：仅放行 iOS 26/27/28 系构建号（23x/24x/25x），18 及更早拒绝执行。
- 清理前强制全量备份做数据保险（`safety-backup`），竞品不做，我们必须做。
- `--offline` 仅限研发自测，产品发布版本会移除该开关。
- 依赖 pymobiledevice3（GPL-3.0），因此本项目以 GPL-3.0 发布并随包提供全部源码。

## 命令一览

```
apd gui                        # 图形向导（门店操作员推荐入口：登录→体检→备份→清理→复检）
apd devices                    # 列出已连接的 iOS 设备
apd login / logout / whoami    # 平台账号登录（口令按服务端口径加密传输）
apd balance                    # 查询积分余额
apd inspect --udid <UDID>      # 读取设备状态：系统版本/激活状态/描述文件/监管迹象
apd safety-backup --udid ... --out DIR   # 完整备份一份到电脑，作为恢复失败时的数据保险
apd clean --udid ... --backup-dir DIR [--yes]  # 体检 → 授权扣积分 → 最小恢复集写回 → 重启 → 自检 → 上报
apd verify --udid ...          # 独立复检（清理是否生效、有无回弹）
```

## 里程碑

- M1 协议链验证：**已完成**（2026-12-26，iOS 27.2.1 / 24B156 真机全链路通过，资料无损、无回弹）。
- M2 平台对接：**已完成并上线**（积分三接口 + 管理台充值页发布生产，端到端联调通过）。
- M3 产品化：图形向导 `apd gui`、版本更新提示（latest.json 公告）与 Windows 打包脚本已就绪；
  exe 实体包需一台 Windows 机器执行 `scripts/build-win.ps1` 产出。多语言待排期。
- M4 扩面：iOS 版本白名单矩阵、回弹监测、远程停用开关。

## Windows 打包

**推荐走云端自动打包**：GitHub 镜像仓 `github.com/azkf/apple-preserve-data` 已配置
Actions（`.github/workflows/build-win.yml`）——在 Actions 页手动点"Run workflow"即出测试包
（构建页底部下载 zip）；推 `v*` 标签（如 `git tag v0.1.0 && git push github v0.1.0`）
则自动发布到仓库 Releases 页，直接拿下载地址。

本机打包备选：在 Windows 机器上执行 `scripts/build-win.ps1`（PyInstaller 无法跨平台出 exe）。
Windows 侧需要设备已安装 Apple Mobile Device Support（官网完整版 iTunes 自带）。
详见 docs/M3-Windows打包与更新机制.md。

## 开发

```
python3.12 -m venv .venv && source .venv/bin/activate
pip install -e .
APD_OFFLINE=1 apd clean --udid ... --backup-dir ... --offline --dry-run
```
