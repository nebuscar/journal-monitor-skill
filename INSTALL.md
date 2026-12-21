# Journal Monitor 通用安装包

这个安装包提供一个可复用的期刊投稿状态查询 skill，支持：

- 本地 `.xlsx` 投稿表；
- 飞书普通电子表格；
- 飞书多维表格（Base）；
- Scientific Reports、IEEE Access、Frontiers、BMC、PLOS ONE、PeerJ 等已接入适配器；
- 自定义输入列名、输出证据目录和可选飞书回写；
- Windows 10/11 上的每日定时查询。

## 安装 skill

在解压后的安装包目录执行：

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\install-skill.ps1
```

如果已有同名 skill，需要明确覆盖：

```powershell
.\install-skill.ps1 -Force
```

也可以指定 Codex skill 目录：

```powershell
.\install-skill.ps1 -CodexHome 'C:\Users\<用户名>\.codex'
```

## 准备运行环境

```powershell
python .\journal-monitor\scripts\setup.py
```

默认环境放在当前用户的 `~/.journal-monitor/venv`，不会写入安装包，也不会读取账号密码。Edge 需要由用户自行安装；飞书输入还需要用户自己的 `lark-cli` 授权。

## 配置输入和输出

本地 Excel 示例：

```powershell
python .\journal-monitor\scripts\journal_monitor.py configure `
  --profile "$HOME\.journal-monitor\profiles\my-workbook.json" `
  --source-type workbook `
  --workbook 'C:\data\submissions.xlsx' `
  --output-dir 'D:\journal-evidence' `
  --column-map manuscript_id=稿件编号 `
  --column-map journal=投稿期刊 `
  --column-map email=邮箱 `
  --column-map password=密码 `
  --column-map title=标题
```

飞书普通表格示例：

```powershell
python .\journal-monitor\scripts\journal_monitor.py configure `
  --profile "$HOME\.journal-monitor\profiles\feishu.json" `
  --source-type feishu_sheet `
  --source-url 'https://<tenant>.feishu.cn/wiki/<id>' `
  --sheet '投稿' `
  --output-dir 'D:\journal-evidence' `
  --writeback
```

`--writeback` 只适用于用户明确授权的飞书普通表格，并只更新配置中识别到的查询日期、状态和证据列。默认跳过已明确拒稿或撤稿（`withdrawn`）的记录，并保留其原有登记；需要复核拒稿记录时添加 `--include-rejected`。撤稿记录始终跳过。

## 预览、检查和查询

```powershell
python .\journal-monitor\scripts\journal_monitor.py doctor
python .\journal-monitor\scripts\journal_monitor.py preview --profile "$HOME\.journal-monitor\profiles\my-workbook.json"
python .\journal-monitor\scripts\journal_monitor.py run --profile "$HOME\.journal-monitor\profiles\my-workbook.json"
```

`preview` 只读输入源，不登录投稿系统、不写回数据。查询结果和截图保存在个人配置指定的输出目录，不依赖固定 NAS 路径。

## 设置每天 9 点

```powershell
python .\journal-monitor\scripts\journal_monitor.py schedule configure --profile "$HOME\.journal-monitor\profiles\my-workbook.json" --time 09:00 --timezone Asia/Shanghai
python .\journal-monitor\scripts\journal_monitor.py schedule enable --profile "$HOME\.journal-monitor\profiles\my-workbook.json"
python .\journal-monitor\scripts\journal_monitor.py schedule status --profile "$HOME\.journal-monitor\profiles\my-workbook.json"
```

定时任务使用当前 Windows 用户、不会保存账号密码；电脑需要开机、用户保持登录、网络和输入源可访问。安装包不会替用户启用任务。

## 输入表最低要求

至少需要：稿件编号、投稿期刊、邮箱、密码。标题、系统稿号、状态、阶段、查询日期、证据、是否查询可按实际表头通过 `--column-map` 指定。密码只在登录过程中使用，不写入日志、截图文件名或报告。
