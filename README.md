# Journal Monitor

可复用的期刊稿件状态查询工具，包含 Codex Skill。每位使用者自行指定投稿表、字段映射和证据输出目录，不依赖某个固定的本地路径或 NAS。

## 当前功能

- 输入源：本地 `.xlsx`、飞书普通电子表格、飞书多维表格（Base）。
- 支持批量查询、稿件字段映射、详情截图和可选 HTML 报告。
- 飞书普通表格可选择将查询日期、状态、证据截图覆盖写回表格；Excel 和 Base 查询结果保存在本地证据目录。
- 默认跳过表中明确标记为拒稿或撤稿（`withdrawn`）的稿件，并保留原查询日期、状态和证据。
- Windows 可按用户指定的时间创建每日定时任务；任务需手动启用。
- 代码已接入 Scientific Reports、IEEE Access、Frontiers、BMC Psychology、BMC Psychiatry、BMC Public Health、PLOS ONE 和 PeerJ 的查询适配器。实际登录与页面结构仍需按使用者的账号和期刊核验。

## Codex Skill

Skill 指引位于 `skills/journal-monitor/SKILL.md`。要运行查询，还需保留本仓库中的运行代码，并按下方“从源码运行”准备环境；Skill 指引本身不包含完整运行环境。

在 Codex 中安装：

```text
使用 $skill-installer 从 https://github.com/nebuscar/journal-monitor-skill/tree/main/skills/journal-monitor 安装 journal-monitor skill。
```

## 从源码运行

需要 Windows、Python 3.10 或更新版本，以及 Microsoft Edge。飞书数据源还需要本机已安装并授权 `lark-cli`。

```powershell
git clone https://github.com/nebuscar/journal-monitor-skill.git
cd journal-monitor-skill
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m playwright install chromium
```

SR 查询使用 Playwright；IEEE Access 和 Frontiers 使用 Selenium 驱动 Edge。飞书数据源还需安装并授权 `lark-cli`。仓库中的 Codex Skill 定义位于 `skills/journal-monitor/SKILL.md`；完整运行代码也需要保留在此仓库中。

## 本地 Excel 快速开始

先创建个人配置。下面的表头名称只是示例，按你的实际表格修改：

```powershell
.\.venv\Scripts\python.exe .\skills\journal-monitor\scripts\journal_monitor.py configure `
  --profile "$HOME\.journal-monitor\profiles\my-workbook.json" `
  --source-type workbook `
  --workbook "C:\data\submissions.xlsx" `
  --output-dir "D:\journal-evidence" `
  --column-map manuscript_id=稿件编号 `
  --column-map journal=投稿期刊 `
  --column-map email=邮箱 `
  --column-map password=密码 `
  --column-map title=标题
```

检查环境、预览输入行，然后执行查询：

```powershell
.\.venv\Scripts\python.exe .\skills\journal-monitor\scripts\journal_monitor.py doctor
.\.venv\Scripts\python.exe .\skills\journal-monitor\scripts\journal_monitor.py preview --profile "$HOME\.journal-monitor\profiles\my-workbook.json"
.\.venv\Scripts\python.exe .\skills\journal-monitor\scripts\journal_monitor.py run --profile "$HOME\.journal-monitor\profiles\my-workbook.json"
```

`preview` 只读取并核对输入，不登录投稿系统、不写回表格。查询截图和运行记录保存到配置的输出目录。

## 飞书数据源

飞书普通电子表格：

```powershell
.\.venv\Scripts\python.exe .\skills\journal-monitor\scripts\journal_monitor.py configure `
  --profile "$HOME\.journal-monitor\profiles\feishu-sheet.json" `
  --source-type feishu_sheet `
  --source-url "https://<tenant>.feishu.cn/wiki/<document-id>" `
  --sheet "投稿" `
  --output-dir "D:\journal-evidence" `
  --writeback
```

飞书多维表格（Base）使用 `--source-type feishu_base`、`--source-url` 和 `--table`。Base 查询目前只保存本地证据，不回写 Base。普通表格只有明确启用 `--writeback` 后才会覆盖登记查询日期、状态和证据。表中已标记为拒稿或撤稿（`withdrawn`）的稿件默认跳过，并保留原查询日期、状态和证据。

必要字段映射为 `manuscript_id`、`journal`、`email`、`password`。`title`、`system_number`、`phase`、`status`、`query_date`、`evidence`、`query_enabled` 可按表格实际列名补充映射。密码在查询时从输入表读取，不保存在个人配置中。

## 定时查询

配置每天北京时间 09:00 运行：

```powershell
.\.venv\Scripts\python.exe .\skills\journal-monitor\scripts\journal_monitor.py schedule configure `
  --profile "$HOME\.journal-monitor\profiles\feishu-sheet.json" `
  --time 09:00 `
  --timezone Asia/Shanghai
.\.venv\Scripts\python.exe .\skills\journal-monitor\scripts\journal_monitor.py schedule enable --profile "$HOME\.journal-monitor\profiles\feishu-sheet.json"
.\.venv\Scripts\python.exe .\skills\journal-monitor\scripts\journal_monitor.py schedule status --profile "$HOME\.journal-monitor\profiles\feishu-sheet.json"
```

Windows 电脑需在执行时间开机、用户保持登录，且输入表和网络可访问。安装或配置不会自动启用任务；需运行 `schedule enable` 后再用 `schedule status` 核对。

## 查询边界

### 固定异常登记

“稿件查询状态”的异常值仅使用：**无法登录、无法查询、其他异常**。

| 固定值 | 适用情形 |
|---|---|
| 无法登录 | 缺少凭据、登录失败、登录未确认、会话失效或需要额外验证 |
| 无法查询 | 系统不可用、网络或页面访问失败、浏览器或查询程序无法执行 |
| 其他异常 | 未找到稿件、匹配不唯一、详情或状态读取失败，以及未分类的异常 |

具体原因单独保存到查询备注，不能拼进状态单元格。正常查询保留门户确认的状态；
异常结果即使附带中间状态，也按固定异常值登记，避免把未经确认的信息当成结果。
截图保存失败但已确认状态时，保留确认状态并在查询备注记录证据问题。
拒稿、撤稿等跳过记录保留原状态、查询日期和证据。

JSON 查询结果提供 `registration_status` 和 `registration_remark`，所有外部回写
（包括自定义 Base 集成）应使用这两个字段。`status` 保留门户原文，
`result_code` 保留诊断代码。普通飞书表格回写直接使用同一映射；可选的
`查询备注` 列自动接收具体原因，也可显式设置 `query_remark=备注`。
没有备注列时，原因仍保存在本地查询结果的 `detail` / `registration_remark` 中。

- 遇到验证码、多因素验证、额外身份验证、访问拒绝或稿件匹配不唯一时，工具会停止并提示人工处理。
- 门户页面、字段和账号权限可能变化；每个适配器应先用目标账号核验。
- 稿件状态以门户中可确认的页面信息为准；页面未提供的更新时间不会推测补齐。

详细安装、配置和输入表说明见 [INSTALL.md](INSTALL.md) 与 [Skill 使用说明](skills/journal-monitor/SKILL.md)。

## 许可

[MIT License](LICENSE)。
