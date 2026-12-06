# Market AI Radar 📡

**0 成本云端市场雷达**，每小时自动监控 **比特币 (BTC)**、**英伟达 (NVDA)** 与 **Anthropic (Claude)** 及上下游核心动态，通过 AI 大模型降噪研判（仅重要性 `>= 7/10` 时推送），经 PushPlus 以 Markdown 格式直达个人微信。

---

## 整体链路

```text
GitHub Actions (Public 公开仓库，每小时第 12 分钟触发)
   │
   ▼
[1. 信息抓取 & 去重] main.py
   ├── Google News 2小时定向关键词 RSS（BTC / NVDA / Anthropic）
   ├── 垂直媒体官方 RSS（CoinDesk、Cointelegraph、CNBC Tech、TechCrunch AI、NVIDIA Blog）
   ├── Telegram 公开快讯频道网页版（watcherguru / wublockchainenglish / News_Of_Alpha，同步 X 大V与华尔街突发）
   ├── [可选] RSSHub / Nitter 直抓 X 大V（配置 X_RSS_BASE 后自动启用）
   └── 本地 seen.json 去重（自动 commit 回仓库，同时防止 GitHub Actions 60 天休眠）
   │
   ▼
[2. AI 大模型研判] Gemini API（默认 gemini-2.5-flash 免费层，兼容 OpenAI / OpenRouter / DeepSeek）
   ├── 过滤水文与重复报道，无重大事件返回 NO_ALERT 静默跳过
   └── 输出中文 Markdown 简报（情绪方向 + 标的 + 事件摘要 + 影响逻辑 + 原文链接）
   │
   ▼
[3. 微信推送] PushPlus（Markdown 模板直达个人微信）
```

---

## 快速配置（GitHub Secrets）

进入仓库 **Settings → Secrets and variables → Actions → Secrets**，点击 **New repository secret** 添加：

| Secret 名称 | 必填 | 说明 |
| --- | :---: | --- |
| `GEMINI_API_KEY` | 是（默认方案） | Google AI Studio 免费 API Key |
| `PUSHPLUS_TOKEN` | 是 | PushPlus（推送加）微信推送 Token |
| `X_RSS_BASE` | 否 | RSSHub / Nitter 实例前缀（如 `https://rsshub.app/twitter/user`），配置后自动直抓 `@saylor`、`@EricBalchunas`、`@NickTimiraos`、`@SemiAnalysis_`、`@AnthropicAI`、`@DeItaone` |
| `OPENAI_API_KEY` | 否 | 如改用 OpenRouter / DeepSeek 等 OpenAI 兼容接口时填写 |

### 切换为 DeepSeek / OpenRouter（可选）

在 **Settings → Secrets and variables → Actions → Variables** 中设置：

- `LLM_PROVIDER`：`openai`
- `OPENAI_BASE_URL`：如 `https://api.deepseek.com/v1`（默认 `https://openrouter.ai/api/v1`）
- `OPENAI_MODEL`：如 `deepseek-chat`（默认 `deepseek/deepseek-chat-v3-0324:free`）

并在 **Secrets** 中配置 `OPENAI_API_KEY`。

---

## 手动测试

进入仓库 **Actions → Hourly Market Radar → Run workflow** 即可随时手动触发测试。
