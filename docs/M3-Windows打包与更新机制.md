# M3：图形向导、更新机制与 Windows 打包

## 一、图形向导（apd gui / apd-gui）

给门店操作员用的 tkinter 界面（标准库自带，不新增依赖），流程强制按顺序走：

1. **登录**：使用 MDM 平台账号，口令按服务端口径 RSA 加密传输；登录成功显示账号与可用积分。
2. **连接设备与体检**：启动时自动扫描 USB 设备，也可手动刷新；体检展示机型、系统版本、构建号、监管残留有无、归属判定（本平台 / 他平台 / 无残留）。构建号不属于 iOS 26/27/28 大版本系（23x/24x/25x）会明确拒绝清理。
3. **全量备份**：默认落到本机应用数据目录（macOS 为 `~/Library/Application Support/APD/backups`，Windows 为 `%APPDATA%\APD\backups`），每次按"UDID_时间戳"新建子目录。备份完成前清理按钮不可用。
4. **清理并自动复检**：先申请积分授权（预扣 1 分），执行清理，等待设备重启复检，向服务端上报结果（成功核销、失败退还）。他平台设备会弹风险提示，确认后才继续。
5. **运行日志**：工具自身与底层 USB 通讯库的日志实时滚动展示，便于远程指导排障。

无监管残留的设备走体检即提示"无需清理，不扣积分"，与命令行口径一致。

## 二、更新机制

- 公告文件：`web/mdmweb/public/apd/latest.json`，随管理台前端一起发布，线上地址
  `https://mdm.zeroonedefense.ltd/apd/latest.json`。
- 字段：`version`（线上最新版本号）、`url`（下载页/exe 直链）、`notes`（更新说明）。
- 工具每次启动后台读取比对（`update.py`），仅当线上版本更高时在日志区提示下载，
  网络失败静默跳过，绝不阻塞使用。
- 工具是打包快照，**不做自动安装**：exe 无法安全替换自身，升级始终引导用户手动下载新版。
- 发新版的固定动作：升 `__init__.py` 与 `pyproject.toml` 版本号 → 重新打包 → 上传 exe →
  改 latest.json → 随前端发布。

## 三、Windows 打包

PyInstaller 只能在目标平台打出对应产物，**macOS 上无法交叉编译 exe**。两条路：

1. **云端自动打包（主路）**：GitHub 镜像仓 `azkf/apple-preserve-data` 的 Actions 工作流
   `build-windows`。手动触发 → 构建页下载 zip；推 `v*` 标签 → 自动发布到 Releases。
   Gitee 的流水线（Gitee Go）没有 Windows 构建机，只能走 GitHub。
   **只分发图形向导版一个包**（用户 2026-12-26 定案）；命令行入口保留给研发本机调试，不再出安装包。
2. **本机打包（备选）**：在一台 Windows 机器上执行 `scripts/build-win.ps1`。

前置条件与限制：

1. Windows 10/11 + python.org 版 Python 3.10+（自带 tkinter）。
2. 必须安装苹果官方设备支持：官网**完整版 iTunes**（Microsoft Store 版缺少工具
   直连设备所需的驱动组件）。
3. 杀软/SmartScreen：未签名 exe 首次运行会弹蓝色警告，点"仍要运行"即可；
   门店批量铺货建议后续购买代码签名证书。
4. 产物为"onedir"目录（启动快、误报少），分发时整个目录打 zip，不要只拷 exe。

## 四、命令行与图形版口径对照

| 场景 | 命令行 | 图形向导 |
| --- | --- | --- |
| 登录/查积分 | `apd login` / `apd balance` | ①区自动查询显示 |
| 体检 | `apd inspect` | ②区"体检"按钮 |
| 备份 | `apd safety-backup --udid … --out …` | ③区"开始备份" |
| 清理（含计费、复检） | `apd clean --udid … --backup-dir … [--yes]` | ④区一键完成 |
| 研发自测离线模式 | `apd clean --offline`（仅 `APD_OFFLINE=1` 环境可用） | 不提供（防门店误用） |
