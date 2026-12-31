---
name: journal-monitor
description: 用用户当前提供的投稿表查询期刊稿件状态、保存截图并可选回写；支持本地 Excel、飞书普通表格和飞书多维表格，适合批量查询和 Windows 定时任务。
---

# Journal Monitor

使用本 skill 处理用户明确授权的投稿状态查询。输入源、列名、输出目录和定时设置都必须来自当前用户配置；不要假定某个本地盘符、NAS、飞书链接、工作表名称或固定账号。

## 快速入口

运行时入口是安装目录中的 `scripts/journal_monitor.py`。首次使用：

1. 用安装包中的 `scripts/setup.py` 在当前用户目录创建隔离环境；
2. 用 `configure` 创建个人 profile；
3. 用 `doctor` 检查 Python、Playwright、Edge 和飞书 CLI；
4. 用 `preview` 只读核对输入行；
5. 用户明确要求后才运行真实查询或飞书回写。

完整安装和命令示例见 [INSTALL.md](INSTALL.md)；如果只安装了 skill 目录，也可阅读 [references/portable-config.md](references/portable-config.md)。

## 数据源

支持三种 source type：

- `workbook`：本地 `.xlsx`；默认只保存证据到用户指定的输出目录；
- `feishu_sheet`：飞书普通电子表格；用户明确设置 `--writeback` 后，只回写查询日期、状态和证据列；
- `feishu_base`：飞书多维表格；当前入口读取并保存本地证据，不自动修改 Base。

每个 profile 独立保存自己的输入和输出路径。相对路径相对于 profile 文件所在目录解析，不能引用安装包内的个人文件。

## 列映射

配置使用 canonical key 映射到实际表头，避免依赖固定中文列名：

`manuscript_id`、`journal`、`email`、`password` 必须存在；`title`、`system_number`、`status`、`phase`、`query_date`、`evidence`、`query_enabled` 可选。映射目标不能重复。账号密码只在进程内使用，不写入 profile、日志、报告、文件名或截图。

## 查询规则

- SR 使用 Playwright；IEEE Access 和 Frontiers 使用 Selenium + Microsoft Edge。
- PLOS ONE 核对目标稿件编号和标题后，直接读取列表页 Current Status，保存该行可见的视口截图；无需打开详情页。Date Submission Began 不作为状态更新时间。
- 其他已接入适配器按实际门户查询，不将页面导航当作成功；必须核对稿件编号、标题或账号唯一匹配关系和状态。
- 默认跳过表中明确的最终拒稿和撤稿（`withdrawn`）状态，并保留原查询日期、状态和证据；撤稿记录后续不再重复查询。用户明确要求复核拒稿时才用 `--include-rejected`。
- 遇到 CAPTCHA、MFA、额外身份验证、访问拒绝或无法唯一匹配时停止该记录，不绕过限制，不猜测状态。
- 每篇成功查询保存带稿件编号和时间的证据截图。输出目录可在本机、NAS 或其他可访问路径。
- HTML 是可选输出；用户没有要求时不生成。
- 异常登记仅使用“无法登录”“无法查询”“其他异常”；具体原因写入查询备注，
  不得临时生成新的异常状态文案。外部回写使用结果的 `registration_status`
  和 `registration_remark`，正常状态保留门户确认值，跳过记录保持原值。
  备注列可映射 `query_remark`；没有备注列时保留本地诊断信息。

## 表格纯文本规则

- 所有文字内容默认以纯文本写入；不创建超链接、Markdown 链接或飞书人员提及。
- 现有文字中的超链接只保留显示文字，移除链接目标；图片证据仍使用附件列。
- 飞书 Base 每次回写后执行安装目录中的 `normalize_feishu_text.py --base-token <当前源> --table-id <当前表>`，清理文本列中的链接格式。源和表 ID 必须来自当前配置。

## 定时任务

Windows 定时入口为 `journal_monitor.py schedule ...`。默认可设置每天北京时间 09:00。任务使用当前用户和 profile 中的输入/输出配置，不保存密码；电脑需要开机、用户保持登录、网络和源表可访问。安装包不会自动激活定时任务，只有用户明确要求时才执行 `schedule enable`，随后读取 `schedule status` 验证下一次运行。

## 权限和写入

读取本地表格或飞书数据前，使用当前用户提供的源。只有用户明确要求时才写回飞书或启用定时任务；回写前核对表结构、目标 sheet、列映射和输出范围。不要创建或修改其他人的配置、通知、共享权限或门户数据。

## 故障处理

先运行 `doctor` 和 `preview`，再定位依赖、输入列、网络、门户登录或匹配问题。保留本轮本地运行记录，报告每个稿件的结果码、状态、证据路径和未完成原因。不要输出凭据或原始异常中的敏感内容。
