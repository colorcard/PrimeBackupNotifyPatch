# PrimeBackup Notify Patch (Monkeypatch)

把 PrimeBackupNotify（notify-dev）里与“通知系统”相关的核心改动，以 monkeypatch 的方式回植到 PrimeBackup（master），作为一个独立的 MCDReforged 插件使用。

## 目录结构

- `mcdreforged.plugin.json`：插件元数据
- `prime_backup_notify_patch/`：插件代码（entrypoint）
- `lang/`：翻译资源（zh_cn/en_us）

## 依赖

- MCDReforged `>= 2.12.0`
- PrimeBackup `>= 1.12.0`

## 安装（目录插件）

把整个目录放进 MCDR 的 `plugins/`，例如：

- `plugins/prime-backup-notify-patch/`（本仓库目录）

然后重启或 reload 插件。

## 打包为 .pyz

在本仓库根目录执行：

```bash
mcdreforged pack -i . -o . -n PrimeBackupNotifyPatch.pyz
```

生成的 `PrimeBackupNotifyPatch.pyz` 放入 MCDR 的 `plugins/` 即可。

## 配置

本插件使用自己的配置文件：

- `config/prime_backup_notify_patch/config.json`

至少需要启用通知并配置 `endpoints`（Bark / webhook）。

## 常用命令

- `… test notify [event]`：发送测试通知
  - `event` 可选：`backup_start|backup_success|backup_failure|restore_start|restore_success|restore_failure`

## 注意

- 你修改本插件配置后通常需要 reload 本插件；如果 PrimeBackup 也被 reload 过，建议再 reload 本插件一次以重新打补丁。
