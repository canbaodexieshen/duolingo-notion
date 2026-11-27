# 多邻国同步到 Notion

沿用 malinkang/duolingo2notion 的多邻国接口、Notion 六库模板和字段映射，在自己的 GitHub Actions 中运行。

## 配置并启动

在本仓库 Settings → Secrets and variables → Actions → Repository secrets 中添加以下四个 Secret。

| Secret | 内容 |
| --- | --- |
| USER_NAME | 多邻国个人主页的用户名 |
| JWT | 登录多邻国网页版后，浏览器 Cookie 中 jwt 的值 |
| NOTION_TOKEN | 授权到模板页面的 Notion 集成 Token |
| NOTION_PAGE | Notion 模板父页面的完整链接或页面 ID |

打开 Actions → Duolingo sync → Run workflow。首次保留勾选 check_only，检查多邻国取数、模板字段和重复记录。检查成功后，再运行一次并取消 check_only，开始导入。

定时任务为 UTC 每天 17:00，即北京时间次日凌晨 01:00，自动执行同步。GitHub 的调度可能延迟。公开仓库连续 60 天无活动时，GitHub 可能自动停用定时任务，需要在 Actions 重新启用。

凭证只保存在 Secrets 或本地 .env 中。JWT 过期时重新登录多邻国并更新 JWT Secret。

## 同步数据

- 日库保存日期、经验、学习时长原始值、练习次数。原模板的“单元”字段对应 numSessions。
- 错题本保存问题、答案、时间、课程和 ID，按 generatorId 去重。相同 ID 多次出现时保留此次接口返回中时间较新的记录。
- 自动建立日、周、月、年、全部关联，并更新全部库的 Streak。
- 周、月、年、全部库利用模板现有 Rollup 汇总日库。

模板需要六个子数据库，名字分别是日、周、月、年、全部、错题本。字段和关联需沿用原模板。启动时会验证必需结构，支持嵌套布局和块分页。

日库字段为标题（标题）、日期（日期）、经验／学习时长／单元（数字），以及周／月／年／全部（关联）。错题本字段为问题（标题）、答案和 ID（文本）、时间（日期）、课程（单选），以及日／周／月／年／全部（关联）。周、月、年库需要标题和日期，全部库需要标题和 Streak 数字字段。

## 历史导入与补跑

每次按年份查询 2011 年至今的可用历史，按日期更新或创建记录。首次会导入所有接口返回的日期。没有数值指标的日期保留空值，不计作已验证的学习日。已有指标在接口缺失时保留原值。

每日重新核对历史，可以恢复中断的初次导入、补齐错题生成的日期占位，并处理历史修订。已有记录的受管字段相同时跳过写入。手工维护的其他字段保留。

错题沿用原接口，每门课程请求 limit=100 的当前 INBOX。接口实际返回数量、历史保留范围由多邻国决定。本程序无法保证取得全部历史错题。

一个仓库的同步运行串行排队。不要同时从其他仓库或本机向同一模板运行导入。发现重复日期标题或错题 ID 时会失败退出，需先合并重复记录。

多邻国任何一次取数失败会中止当次同步，数据获取与字段转换在写入前完成。写入中途失败时，重新运行即可核对并继续补齐。日志不输出凭证和错题正文，异常以失败状态结束。

## 本机运行

需要 Python 3.12。

```powershell
python -m pip install -r requirements.txt
Copy-Item .env.example .env
# 编辑 .env 填入自己的四项配置
python scripts/duolingo.py --check
python scripts/duolingo.py
```

首次历史导入涉及较多 Notion API 请求，可能需要十几分钟或更久。限流由 Notion SDK 重试处理。

## 热力图

当前工作流只执行数据同步。模板的经验副本公式和汇总公式可继续使用，热力图网页和嵌入链接后续单独配置。

## 来源

原方案 https://github.com/malinkang/duolingo2notion

本次沿用的版本 https://github.com/canbaodexieshen/duolingo2notion/tree/7aaa4db3367d2fabe22eac5ed93b2a4087ea9bb7

config.py、utils.py 和 notion_helper.py 源自该版本，notion_helper.py 已修复分页、本地运行、跨平台日期和创建重试等问题。同步入口沿用原接口与属性转换逻辑，补充预检查、历史分段、按主键更新和失败状态处理。原仓库未提供 LICENSE，本仓库保留来源说明。
