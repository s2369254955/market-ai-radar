# Market AI Radar 📡

自动监控 **比特币 (BTC)**、**英伟达 (NVDA)** 与 **Anthropic (Claude)** 的每小时新闻雷达：

- **每小时自动抓取**：基于 GitHub Actions 定时任务（`cron: "5 * * * *"`），聚合 Google News、CoinDesk、Cointelegraph、Yahoo Finance、TechCrunch AI 等 RSS 新闻源。
- **持久化去重**：结合 URL 规范化（去除 `utm_*` 等追踪参数）与标题规范化哈希，写入 `data/seen_news.json` 并自动回写仓库，防止重复推送，同时自动清理过期记录。
- **DeepSeek AI 研判**：调用 DeepSeek API 对新增新闻进行去噪、多空情绪判断、重要性评分（1-5 分）及市场/产业链影响分析。
- **PushPlus 微信推送**：将研判结果渲染为适配手机端阅读的 HTML 卡片，通过 PushPlus 推送至微信（支持个人及群组推送）。

---

## 快速部署（GitHub Actions）

### 1. 配置 GitHub Secrets（必填）

进入本仓库的 **Settings → Secrets and variables → Actions → Secrets**，点击 **New repository secret** 添加：

| Secret 名称 | 必填 | 说明 |
| --- | :---: | --- |
| `DEEPSEEK_API_KEY` | 是 | DeepSeek API Key（在 [DeepSeek 开放平台](https://platform.deepseek.com/) 获取） |
| `PUSHPLUS_TOKEN` | 是 | PushPlus Token（在 [PushPlus 官网](https://www.pushplus.plus/) 微信扫码获取） |
| `PUSHPLUS_TOPIC` | 否 | PushPlus 群组编码（如需一对多群发时填写，个人推送留空即可） |

### 2. 可选配置（Repository Variables）

进入 **Settings → Secrets and variables → Actions → Variables**，可按需覆盖默认参数：

| Variable 名称 | 默认值 | 说明 |
| --- | --- | --- |
| `DEEPSEEK_MODEL` | `deepseek-chat` | DeepSeek 模型名称（如 `deepseek-chat`、`deepseek-reasoner`） |
| `DEEPSEEK_BASE_URL` | `https://api.deepseek.com` | DeepSeek API 地址 |
| `PUSHPLUS_CHANNEL` | `wechat` | PushPlus 推送渠道（默认 `wechat`） |
| `LOOKBACK_HOURS` | `6` | 抓取回溯时间窗口（小时），配合去重机制可避免漏抓 |
| `MAX_ITEMS_PER_TOPIC` | `10` | 单次每个标的最多送入 AI 分析的新闻条数 |
| `RETENTION_DAYS` | `7` | `data/seen_news.json` 去重记录保留天数 |
| `MIN_IMPORTANCE_SCORE` | `1` | 最低推送重要度阈值（1-5；设为 `3` 可仅推送中高重要度快讯） |

### 3. 开启与手动测试

1. 打开仓库的 **Actions** 标签页，选择 **Market AI Radar** 工作流。
2. 点击右侧 **Run workflow** 即可立即手动触发一次测试（可勾选 `dry_run` 仅试运行不推送）。
3. 之后工作流将按每小时第 5 分钟自动运行，并在有新新闻处理完成后自动提交更新 `data/seen_news.json`（提交信息含 `[skip ci]`）。

---

## 本地运行与测试

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env
# 编辑 .env 填入 DEEPSEEK_API_KEY 和 PUSHPLUS_TOKEN

# 仅测试 RSS 抓取与去重（不消耗 DeepSeek 额度，不推送）
python -m src.main --skip-ai

# 完整试运行（调用 DeepSeek 研判，但不推送微信、不写 seen_news.json）
python -m src.main --dry-run

# 正式运行
python -m src.main

# 运行单元测试
python -m unittest discover -s tests -v
```

---

## 项目结构

```text
market-ai-radar/
├── .github/workflows/market_radar.yml   # 每小时定时任务 + 自动提交去重状态
├── data/seen_news.json                  # 持久化去重记录
├── src/
│   ├── config.py                        # 监控标的、RSS 源与环境变量配置
│   ├── fetcher.py                       # RSS 爬虫、时间过滤与 HTML 清洗
│   ├── dedup.py                         # URL + 标题双维度去重与过期清理
│   ├── analyzer.py                      # DeepSeek AI 研判与结构化解析
│   ├── notifier.py                      # PushPlus 微信 HTML 渲染与发送
│   └── main.py                          # 主流程入口
├── tests/test_pipeline.py               # 单元测试
├── .env.example
├── requirements.txt
└── README.md
```
