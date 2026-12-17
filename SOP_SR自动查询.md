# Scientific Reports（SR）自动查询使用 SOP

## 1. 适用范围

本 SOP 适用于安装目录中的 SR 适配器。适配器通过 Playwright 登录 Springer Nature Profile，读取 **Your research → Submitted** 页面中匹配到的稿件当前状态，并保存页面截图。

当前支持的是“查询当前状态”，不是完整历史抓取：适配器不会点击 SNAPP 详情页的 **Show history**，也不会读取各阶段日期；返回的 `status_date` 目前为空。IP138 查询和 IP 截图也不由本适配器完成，需作为单独证据保存。

## 2. 首次运行前检查

1. 使用已获授权的 Springer Nature Profile 账号，并确认该账号能看到目标 Scientific Reports 稿件。
2. 检查 `journals_config.json` 中 SR 条目：
   - `platform` 为 `springer_nature_profile`；
   - `url` 为官方 Springer Nature Profile 地址；
   - `username_env` / `password_env` 分别指向 `SR_USERNAME` / `SR_PASSWORD`；
   - `manuscript_match_tokens` 必须能匹配 **Submitted** 页面稿件卡片中实际可见的唯一文本。
3. 示例配置中的稿件匹配值是通用占位符。如果页面不显示该值，程序会把稿件视为未匹配并报错，不会把空结果当成成功。应先用页面实际显示的唯一系统稿号或题名关键词校准匹配配置；若需输出仍保留内部编号，应另行维护“内部编号—页面可见标识”的映射。
4. 如尚未安装依赖，在项目目录运行：

```powershell
python -m pip install -r requirements.txt
python -m playwright install chromium
```

## 3. 单次查询步骤

打开 PowerShell，执行以下命令。`Get-Credential` 会弹出凭据输入框，不要把密码直接写进命令、表格以外的日志或聊天内容。

```powershell
Set-Location 'C:\path\to\journal-monitor-skill'
.\.venv\Scripts\Activate.ps1

$env:SR_USERNAME = Read-Host 'Springer Nature Profile 邮箱'
$credential = Get-Credential -UserName $env:SR_USERNAME -Message '输入 Springer Nature Profile 密码'
$env:SR_PASSWORD = $credential.GetNetworkCredential().Password

# 只查 SR；关闭邮件和 Server 酱通知
$env:JOURNALS_ENABLED = 'SR'
$env:JOURNAL_DISABLE_NOTIFICATIONS = '1'

python .\check_journals.py
```

查询完成后，从终端输出确认 SR 查询是否成功、稿件是否匹配、状态是什么，以及截图保存路径。不要仅凭“脚本运行结束”判断成功；必须确认日志中确实有目标稿件和可识别状态。

清除当前 PowerShell 会话中的凭据：

```powershell
Remove-Item Env:SR_USERNAME, Env:SR_PASSWORD -ErrorAction SilentlyContinue
Remove-Item Env:JOURNALS_ENABLED, Env:JOURNAL_DISABLE_NOTIFICATIONS -ErrorAction SilentlyContinue
Remove-Variable credential -ErrorAction SilentlyContinue
```

## 4. 输出与归档

成功查询时，适配器保存完整页面截图，默认位置为：

```text
<profile-or-output-directory>\SR_YYYYMMDD_HHMMSS.png
```

状态缓存默认位置为：

```text
<profile-or-output-directory>\article_status_cache.json
```

截图路径也会写入缓存记录。`.journal-monitor` 已加入 `.gitignore`，不要把真实账号、稿件材料、截图或缓存提交到公开仓库。需要长期归档时，将当次截图及必要的查询记录复制到按稿件编号命名的证据文件夹，并保留查询时间、查询来源和状态；分享截图前遮挡邮箱、姓名及不需要公开的稿件信息。

如同时进行 IP 核验，应单独保存 IP138 页面截图，并记录其查询时间。IP 证据和稿件状态截图应分别标明时间，不能把不同时间的 IP 截图表述为状态查询瞬间的网络证明。

## 5. 失败处理

- **缺少账号或密码**：确认当前 PowerShell 会话设置了 `SR_USERNAME`、`SR_PASSWORD`，并确认 `journals_config.json` 的变量名一致。
- **找不到目标稿件 / 状态**：核对登录账号、期刊筛选和 `manuscript_match_tokens`；用页面上真实可见的稿号或唯一题名关键词校准，再重新运行。
- **验证码、多因素认证或身份验证**：程序会停止并报告异常，按期刊网站的正常授权流程处理；不要尝试绕过验证。
- **导航被工具或平台策略拒绝**：停止本次自动化，通过平台支持或管理员确认允许的运行方式；不要改用未授权接口、复制会话令牌或其他方式规避拦截。
- **错误截图**：检查终端中的错误信息和 `.journal-monitor\error_SR.png`。错误截图文件名固定，若需保留多次失败记录，应在下一次运行前手动复制并加时间戳。

## 6. 结果登记建议

在飞书投稿表对应行登记：

- 稿件编号、期刊及系统；
- 本次查询状态；
- 门户页面显示的更新时间（若页面提供）；
- 本次查询时间；
- 页面截图的归档位置；
- 查询是否成功、匹配依据及需人工复核的原因。

目前适配器只维护当前状态缓存，不构成完整、不可缺失的状态历史档案。若需要追踪每次变化，应定期导出或备份缓存/查询记录；若需要逐阶段日期，仍需从 **Show history** 页面或投稿系统邮件中另行核对并留证。
