# Journal Monitor + Codex Skill

这是一个可安装的通用期刊稿件状态查询工具。源码、个人运行环境、证据目录和定时任务彼此分离；其他电脑需安装自己的依赖、授权飞书并重新配置输入源、输出目录和任务。

Track journal submissions in **Editorial Manager**, **ScholarOne / Manuscript Central**, and the author-facing **Springer Nature Profile**, with email and ServerChan notifications. Includes an installable Codex skill for setup and maintenance.

期刊投稿状态追踪工具，附可安装的 Codex skill。支持定时检查、状态变化识别、决定信提取，以及邮件和 Server酱通知。

## 能做什么

- 浏览器按投稿系统分工：Scientific Reports（SR）使用 Playwright；IEEE Access 和 Frontiers 使用 Selenium 驱动 Microsoft Edge。读取稿件号、题名、提交日期、状态日期和当前状态。
- Springer Nature Profile 适配器从作者主页的 **Your research → Submitted** 读取状态；该入口与出版商内部编辑端不同。
- 输入源可按每次任务选择：本地 Excel、飞书多维表格（Base）或飞书普通电子表格。
- 飞书普通电子表格支持从指定 sheet 读取稿件并将本轮结果覆盖写回 `查询日期` / `状态` / `证据` 三列，截图以内嵌单元格图片保存。
- 合并 HTML 简报为可选输出；查询默认保存截图并打印简要结果，不生成简报。
- 三种输入源默认跳过已拒稿记录；飞书普通表格的跳过行保留原查询日期、状态和证据。
- Windows 本地定时查询支持设置每日时间，默认北京时间 `09:00`，直接运行脚本并回填指定飞书普通表格。
- 扫描处理中、修回中、退回作者和已有决定等队列；适用页面可提取决定信。
- 将实际状态、状态日期或正式决定的变化列入通知；决定信的 Cookie 和排版变化不算状态变化。
- 用 `ignore_ids` 隐藏结束的稿件，用 `status_overrides` 保存人工确认的状态更正。
- 登录信息支持环境变量、GitHub Secrets 或本地忽略文件；按期刊独立配置。
- 已有离线解析和状态分类测试。验证码、多因素认证和不同期刊页面变体可能需要适配，程序不绕过人工验证。

## 安装 Codex skill

把下面这句话发给 Codex：

```text
使用 $skill-installer 从 https://github.com/Brad-zqh/journal-monitor-skill/tree/main/skills/journal-monitor 安装 journal-monitor skill。
```

也可以把仓库中的 `skills/journal-monitor` 文件夹复制到自己的 `$CODEX_HOME/skills/`；未设置 `CODEX_HOME` 时使用 `~/.codex/skills/`。已存在同名 skill 时先检查其内容，避免覆盖自己的配置。

安装后可这样使用：

```text
使用 $journal-monitor 为我配置 Journal of Rural Studies 投稿监控，使用独立账号，每天北京时间 08:17 和 20:17 检查。
```

```text
使用 $journal-monitor 检查最近一次 GitHub Actions 运行，诊断为什么没有收到通知。
```

skill 会指导 Codex 操作工具仓库；仅安装 skill 不会启动监控、创建仓库或发送通知。

## 本地运行

需要 Python 3.10+，CI 使用 Python 3.12。

```bash
git clone https://github.com/Brad-zqh/journal-monitor-skill.git
cd journal-monitor-skill
python -m pip install -r requirements.txt
python -m playwright install chromium  # SR 适配器需要
```

Access 和 Frontiers 适配器使用 Selenium Edge；运行环境需安装 Microsoft Edge，Selenium Manager 会处理对应驱动。

编辑 `journals_config.json`，将目标期刊的 `enabled` 改为 `true`，核实投稿入口。示例提供 Scientific Reports、Cities、Journal of Rural Studies 和 IJCHM，初始均停用。

Scientific Reports 试点使用 Springer Nature Profile。设置独立的本机环境变量后再启用 `SR`：

```powershell
$env:SR_USERNAME = Read-Host 'Springer Nature Profile email'
$credential = Get-Credential -UserName $env:SR_USERNAME -Message 'Springer Nature Profile login'
$env:SR_PASSWORD = $credential.GetNetworkCredential().Password
$env:JOURNAL_DISABLE_NOTIFICATIONS = '1'
$env:JOURNALS_ENABLED = 'SR'
python check_journals.py
```

`check_journals.py` 运行仍会生成其监控汇总 HTML。单次查询入口默认不生成简报，需显式添加 `--report`。

首次试跑前，请检查 SR 条目中的 `manuscript_match_tokens` 是否会出现在作者主页的稿件卡片/行中。示例配置使用通用占位值；若个人主页只显示期刊系统编号或题名，需要用实际显示值替换。适配器在没有找到符合筛选条件的稿件和可识别状态时会报告异常，不会将空结果当成查询成功。遇到验证码或身份验证时会停止，不尝试绕过。

此适配器处于试点阶段：不同账户的个人主页布局、登录验证和稿件字段尚需用目标账户确认。查询成功和出错时会在本机被 Git 忽略的 `.journal-monitor/` 文件夹保存截图，状态缓存会记录证据路径；分享截图前请遮挡姓名、邮箱、稿件题名和其他个人信息。

### IEEE Access 单次查询

IEEE Access 的工作簿查询使用当前对话中提供的 `.xlsx` 路径，不需要将账号密码复制到命令行。表格至少需要稿件编号、标题、投稿期刊、账号和密码列；可选提供系统稿号、当前阶段和是否查询标记。程序只路由 `Access` / `IEEE Access` 记录。

查询单篇：

```powershell
python query_workbook.py --workbook "D:\资料\投稿表.xlsx" --id "F1234-Access"
```

批量查询符合条件的 Access 稿件：

```powershell
python query_workbook.py --workbook "D:\资料\投稿表.xlsx"
```

默认跳过“待投稿 / 准备中 / 未投稿”和明确标记为不查询的行。结果和稿件详情截图保存在项目 `evidence/<稿件编号>/` 下。工作簿不会被修改。添加 `--report` 时，程序生成一份合并 HTML，嵌入截图并标注稿件编号和期刊。浏览器会在本次进程结束时关闭，不保存登录态。遇到验证码、多因素认证、权限拦截或无法确认登录状态时会停止该账号的后续查询。

Access 入口现会进入新版 IEEE Publishing Portal 的 `My Manuscripts`。适配器支持其稿件卡片和实际 `View Submission` 链接。2026-12-17 实查发现 IEEE 登录页的公开校验库加载失败；工具在该特定表单恢复仓库内固定版本的 validate.js 后，仍通过正常 Sign In 完成认证。依赖及许可证位于 `vendor/validatejs/`。

若 Research Exchange 的详情登录跳转被拒绝，工具返回 `dashboard_only`，保存真实稿件卡片的 `_dashboard.png` 视口截图。它表示已核实看板状态、尚未完成详情查询；不得作为详情查询成功。系统未显示最新更新时间时留空，不使用 Created 或 Received 日期代替。

### Frontiers 批量查询

Frontiers 查询可在一次运行中按邮箱分组登录并逐篇读取多个稿件状态，命令可重复传入 `--id`。

新版 My Frontiers 的作者投稿位于 `Assignments`，已结束的稿件位于 `Past Assignments`。适配器在登录会话内读取页面使用的作者稿件列表，排除 Research Topic 的重复贡献记录，再打开真实稿件详情面板核对系统稿号、标题、期刊和阶段；可用时继续进入 Review Forum 保存视口截图。最多并行处理三个独立账号，同一账号内逐篇处理。

表中没有标题或系统稿号时，仅在该账号与目标期刊有唯一作者稿件时自动对应。账号有多篇投稿时，可使用本机此前成功查询并保留详情截图的标题重新匹配；更换电脑且未迁移这些证据时，应在输入表中提供标题或系统稿号。

```powershell
python query_workbook.py --workbook "D:\资料\Frontiers.xlsx" --id "T2104-F1695-4" --id "T2103-F1705-2"
```

草稿、未投稿、重复编号、关闭查询或缺少必要匹配信息的记录应跳过；详情截图与结果保存在 `evidence/<稿件编号>/`。遇到验证码、多因素验证或访问拦截时停止该账号的后续查询。

### 飞书多维表格（Base）

`query_feishu.py` 接收本轮对话提供的 Base/Wiki 链接，读取 `投稿表格`，在内存中路由 Scientific Reports（Playwright）、IEEE Access 和 Frontiers（Selenium / Edge）。账号密码不会复制到命令行、报告或持久化中间文件。此入口只读取飞书，不回写状态或上传附件。

```powershell
python query_feishu.py --source-url "本轮提供的飞书链接"
```

HTML 简报按需生成：

```powershell
python query_feishu.py --source-url "本轮提供的飞书链接" --report
```

只查指定稿件时可重复传入 `--id`。本入口默认只处理已支持期刊、未标记跳过、看起来已投稿且具备匹配字段和登录凭据的记录。

### 飞书普通电子表格

使用当前对话提供的普通表格或 Wiki 链接，指定工作表名称（默认 `投稿`）。程序按表头识别稿件编号、期刊、邮箱、密码、状态和证据列。查询完成后，只覆盖选定 sheet 中有稿件编号的记录所对应的 `状态` 与 `证据` 单元格，并把本次状态截图嵌入证据单元格；其他字段和 sheet 不变。

```powershell
python query_feishu_sheet.py --source-url "本轮提供的飞书链接" --sheet "投稿"
```

可重复使用 `--journal` 限定期刊，避免跨期刊重复编号被一并查询：

```powershell
python query_feishu_sheet.py --source-url "本轮提供的飞书链接" --sheet "投稿" --journal "Access"
```

使用 `--id` 或 `--journal` 的定向运行仅回填已核实且具有有效详情截图或 Access 看板截图的记录；失败结果保存在本地，原飞书单元格保留。

三个查询入口默认跳过表中明确为 `Rejected`、`rejected`、`Desk Rejected`、`拒稿`、`已拒稿` 等状态的记录。飞书普通表格跳过行的原查询日期、状态、证据均保留，不伪装成本次新查询；跳过数量和原因记录在本轮日志中。筛选按每次读取到的表内状态执行，将状态改为非拒稿值后便会恢复查询。需要主动复核拒稿记录时，显式添加 `--include-rejected`。录用和撤稿不在这条拒稿跳过规则内。

普通表格截图保存于 `evidence/<稿件编号>/`，飞书证据列中为嵌入图片。未知期刊会标记为未查询；遇到额外身份验证或无法确认稿件匹配时停止并标明原因。报告仍可选：

```powershell
python query_feishu_sheet.py --source-url "本轮提供的飞书链接" --sheet "投稿" --report
```

每台运行电脑需要自行安装 Python 依赖、Playwright Chromium、Microsoft Edge、Selenium 所需组件和已授权的 `lark-cli` 登录。飞书普通表格仅回写查询日期、状态和证据列。单次查询命令不会自行创建定时任务；定时配置见下节。工具不会自动启动 VPN。

普通表格查询会在 `evidence/runs/<运行时间>/` 自动保存 `run_metrics.json` 和 `record_costs.csv`，记录查询、排队、登记及回读的时间，以及 Python 主进程 CPU 时间。截图时间取文件修改时间，登记时间是所属批次的起止时间；浏览器、驱动和飞书 CLI 子进程的 CPU 不计入。若本机 Codex 提供当前请求的 token 日志，工具会读取主对话和本次新建子代理的计数快照；其他环境标记为不可用。Token 快照覆盖整个当前请求，同一次请求的重试快照不能相加，也不能准确分摊到单篇稿件；截图查询不依赖模型推理。工具不将 token 数换算为未核实的金额。

### Windows 每日定时查询

在项目目录运行以下命令，替换源表链接及需要的时间。`configure` 保存配置，`enable` 将配置应用到 Windows 任务计划程序；修改时间后也要执行 `enable`。任务名固定，重复启用会更新原任务。

```powershell
.\.venv\Scripts\python.exe schedule_queries.py configure --source-url "本轮提供的飞书普通表格链接" --sheet "投稿" --time "09:00"
.\.venv\Scripts\python.exe schedule_queries.py enable
.\.venv\Scripts\python.exe schedule_queries.py status
```

每天在北京时间指定时刻读取最新表格，先跳过拒稿记录，再查询其余稿件并回填查询日期、状态、截图。默认不生成 HTML，不启动 Codex 对话。配置和调度日志位于 `.journal-monitor/schedule.json` 与 `.journal-monitor/schedule_runs/`；查询成本日志仍位于 `evidence/runs/`。配置中只保存源表和时间，账号密码在执行时从表内读取。

本机需在执行时开机、保持 Windows 用户登录且网络和飞书授权可用。任务首次触发为下一个未来时刻，错过当日时间不会补跑；定时任务不重叠运行，单轮上限两小时。更换电脑后，需要安装依赖、重新授权飞书，再执行上述配置和启用命令。

暂停及恢复：

```powershell
.\.venv\Scripts\python.exe schedule_queries.py disable
.\.venv\Scripts\python.exe schedule_queries.py enable
```

为示例 Cities 设置登录环境变量，然后运行：

```bash
export JOURNAL_USERNAME="your-login-name"
read -s -p "Journal password: " JOURNAL_PASSWORD; echo
export JOURNAL_PASSWORD
export JOURNAL_DISABLE_NOTIFICATIONS=1
python check_journals.py
```

PowerShell 可这样输入密码，避免把密码写在命令历史里：

```powershell
$env:JOURNAL_USERNAME = Read-Host 'Journal username'
$credential = Get-Credential -UserName $env:JOURNAL_USERNAME -Message 'Journal login'
$env:JOURNAL_PASSWORD = $credential.GetNetworkCredential().Password
$env:JOURNAL_DISABLE_NOTIFICATIONS = '1'
python check_journals.py
```

`.env.example` 列出支持的变量名；程序不自动加载 `.env`。本地也可以复制 `journals_private.example.json` 为 `journals_private.json` 后填入信息，该文件已忽略。缓存默认保存于 `.journal-monitor/article_status_cache.json`，可通过 `JOURNAL_CACHE_FILE` 指定其他位置。

## 邮件和微信通知

邮件需要同时设置 `EMAIL_SENDER`、`EMAIL_PASSWORD` 和 `EMAIL_RECEIVER`；SMTP 默认使用 `smtp.gmail.com:587`，可通过 `SMTP_SERVER`、`SMTP_PORT` 改为自己的服务。`EMAIL_PASSWORD` 使用服务商支持的 SMTP 凭据，例如应用专用密码。

设置 `SERVERCHAN_KEY` 可启用 Server酱。两个渠道独立尝试，发送失败在重试后会使进程报错。

`JOURNAL_DISABLE_NOTIFICATIONS=1` 会关闭通知，适合先验证登录。正式启用通知前，移除此变量或设为 `0`。默认每次运行发送报告；将配置中的 `notify_only_on_change` 设为 `true` 可只在检测到已有稿件状态变化时通知。

## GitHub Actions 定时运行

公开仓库用于分发代码。运行日志可能包含稿件号、状态和决定信，因此随附监控工作流在**私有运行仓库**中启用；公共仓库仅运行不使用账号的测试。

1. 点击 **Use this template**，创建自己的 **Private** 仓库。
2. 在 `journals_config.json` 启用目标期刊。
3. 在 **Settings → Secrets and variables → Actions → Secrets** 添加对应账号密码，以及需要的通知凭据。
4. 添加仓库 Variable `JOURNAL_MONITOR_ENABLED=true`。可选 `JOURNALS_ENABLED` 是逗号分隔的期刊白名单，设置后会覆盖配置中的 `enabled`。
5. 在 Actions 中手动运行 **Check journal status**，检查真实抓取结果和需要的通知渠道日志。

| 示例期刊 | 账号 Secret | 密码 Secret |
| --- | --- | --- |
| Scientific Reports | `SR_USERNAME` | `SR_PASSWORD` |
| Cities | `JOURNAL_USERNAME` | `JOURNAL_PASSWORD` |
| Journal of Rural Studies | `RURAL_USERNAME` | `RURAL_PASSWORD` |
| IJCHM | `IJCHM_USERNAME` | `IJCHM_PASSWORD` |

随附工作流每天北京时间 **08:17、20:17**（UTC **00:17、12:17**）检查。GitHub 定时触发可能延迟。

状态缓存在私有仓库的 Actions Cache 中保存，**不提交回 Git**。缓存可能被 GitHub 清理；缓存丢失时，下一次成功抓取会重新建立基线，不应当作完整的历史档案。公共仓库及其副本均应保持真实缓存、决定信、截图和账号文件不进入 Git。

新增其他期刊时，可复制一个相同平台的条目，核实 `url`，并添加独立的 `username_env` / `password_env`；使用新的 Secret 名称时，也要把对应环境变量接入 `.github/workflows/check.yml`。

## 开发与验证

```bash
python skills/journal-monitor/scripts/audit_repo.py .
python -m unittest discover -v
python -m py_compile check_journals.py
```

测试使用合成 HTML 和虚构稿件，不访问真实投稿系统或发送通知。提交问题时请先去除账号、稿件信息和决定信。

## 许可

[MIT License](LICENSE)。本项目为独立工具，与期刊、出版商、Editorial Manager、ScholarOne 或 OpenAI 无隶属关系。
