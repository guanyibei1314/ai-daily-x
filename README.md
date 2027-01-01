# ai-daily-x

每日自动检索 X（Twitter）上的高赞 AI 推文，使用 DeepSeek 生成简洁中文摘要，并通过 Webhook 推送到 Discord 频道。

## 工作流程

1. 通过 [Sorsa API](https://api.sorsa.io/) 检索近 24 小时（`since:`）高赞 AI 英文原创推文（排除转发）。
2. 结合 `.cache/sent_tweet_ids.json`（在 GitHub Actions 中通过 `actions/cache` 跨日持久化）过滤已推送过的推文，避免重复发送。
3. 使用 DeepSeek（默认模型 `deepseek-flash`）生成 1–2 句客观中文摘要；单条摘要失败时自动降级为原推截断文本，不影响整批推送。
4. 按 Discord Embed 数量与总字符限制分批发送至 Discord Webhook，使用北京时间日期并禁用 `@everyone` / `@here` 提及。

每批推送收到成功响应后，立即保存该批的推文 ID。后续批次失败时，工作流仍会尝试保存已确认的记录。再次运行时会跳过这些 ID。若请求结果未知、流程被中止、缓存丢失或推文缺少 ID，仍可能出现重复推送。

## GitHub Actions 配置

在仓库 **Settings → Secrets and variables → Actions** 中配置以下 Secrets：

| Secret 名称 | 说明 |
| --- | --- |
| `SORSA_API_KEY` | Sorsa API 密钥 |
| `DEEPSEEK_API_KEY` | DeepSeek API 密钥 |
| `DISCORD_WEBHOOK` | Discord 频道 Webhook URL |

默认定时为每日 UTC `00:17`（北京时间 `08:17`），支持在 Actions 页面手动点击 **Run workflow**（可选 `dry_run` 仅测试不发送）。

> **提示**：GitHub 对公开仓库连续 60 天无代码活动会自动暂停 `schedule` 定时任务。如遇停用，可在仓库 **Actions → AI Daily Tweets** 页面手动点击 **Enable workflow** 恢复，或通过外部定时任务调用 `workflow_dispatch` 触发。

## 本地运行与测试

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

参考 [.env.example](.env.example) 导出环境变量后运行：

```bash
export SORSA_API_KEY="your_sorsa_api_key"
export DEEPSEEK_API_KEY="your_deepseek_api_key"
export DISCORD_WEBHOOK="https://discord.com/api/webhooks/..."

# 试运行（不实际发送 Discord）
DRY_RUN=true python main.py

# 正式运行
python main.py
```

### 可选环境变量

| 变量名 | 默认值 | 说明 |
| --- | --- | --- |
| `DEEPSEEK_MODEL` | `deepseek-flash` | DeepSeek 模型名 |
| `SEARCH_KEYWORDS` | AI / LLM / Claude / GPT / Grok 等 | Sorsa 搜索关键词表达式 |
| `MIN_FAVES` | `500` | 最低点赞门槛 |
| `TWEET_LIMIT` | `8` | 每次最多推送推文数 |
| `LOOKBACK_DAYS` | `1` | 向前回溯天数（拼接 `since:`） |
| `REQUEST_TIMEOUT` | `30` | HTTP 请求超时秒数 |
| `STATE_FILE` | `.cache/sent_tweet_ids.json` | 已推送推文 ID 去重文件 |
| `DRY_RUN` | `false` | 设为 `true` 时跳过 Discord 发送与状态写入 |

### 运行单元测试

```bash
python -m unittest discover -s tests -v
```