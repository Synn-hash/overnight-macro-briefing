# 宏观与大宗商品双轨定时信息流系统

本仓库托管两套独立且共享密钥的自动化投研日报工作流（均零第三方 Python 依赖，纯 Python 3.12 标准库，运行于 GitHub Actions 免费额度内）：

1. **每周一至周五 `08:00` 隔夜宏观政策、海外大宗、中东地缘与 AI 资产早报**（`run_briefing.py` / `.github/workflows/overnight_briefing.yml`）：工作日自动抓取**特朗普动态**、**美联储表态**、**美国财政部表态**、**中东地缘局势（BBC/半岛电视台/能源航运）**、**海外 10 大重点商品行情与 EIA/矿业/能源催化（附 09:00 国内早盘开盘映射与关键位触发告警）**以及 **12 只 AI 核心资产隔夜行情与催化**（周一自动回溯 **48 小时**，周二至周五回溯 24 小时），采用 `gemini-4-carbon` 汇总并发送邮件。
2. **每周一至周五 `16:00` 国内外大宗商品盘后复盘日报**（`run_commodity_close.py` / `.github/workflows/commodity_close_briefing.yml`）：每个交易日收盘后抓取**国内 44 个活跃商品主力连续 K 线 + 海外 10 大基准商品 6 月日线**，在云端 Python 中计算均线排列、RSI、MACD、**ADX(14) 趋势强度、布林带宽度 60 日分位（低波蓄势预警）**与 **5 组跨品种比价（金银比/铜金比/螺矿比/卷螺差/油粕比）**，融合**国内交易所与部委官方定向源、EIA/OPEC/USDA/LME 国际官方、Mining/OilPrice、新浪期货、金十数据与东方财富**多源信息流，由 **`gemini-4-neon`** 单次打包输出消息驱动与技术形态强弱复盘邮件（法定节假日自动跳过）。

---

## 一、信源架构

| 监控板块 | 一手官方信源（优先展示并抓取正文摘录） | 补充媒体信源（捕捉电视专访与即兴表态） |
| :--- | :--- | :--- |
| **特朗普动态** | `trumpstruth.org` Truth Social 归档 RSS（含原始链接与完整正文，默认过滤纯转发 Retruth） | Google News 定向检索（近 24 小时关税、美联储、财政、能源、制裁表态） |
| **美联储表态** | Federal Reserve 官方 `speeches_and_testimony.xml`、`press_monetary.xml`、`press_all.xml`（自动补抓讲话正文） | Google News 定向检索（Powell 及 FOMC 核心官员访谈与讲话） |
| **美国财政部表态** | `home.treasury.gov` 官方 Statements & Remarks 与 Press Releases 页面（自动补抓声明正文） | Google News 定向检索（财长及财政部涉美债、利率、关税、制裁表态） |

所有信源开关、回溯时长、条数上限和过滤关键词均可在 [config.json](config.json) 中直接修改。

---

## 二、本机快速试跑（无需配置任何 Key）

进入 `overnight_macro_briefing` 目录，在 Windows PowerShell 中执行（不发外部消息，仅生成本地早报至 `output/latest.md` 与 `output/latest.html`）：

```powershell
cd "c:\Users\Yining\Desktop\EBSCN-MULTIASSET\信息流\overnight_macro_briefing"
& "C:\Users\Yining\.local\bin\python3.12.exe" run_briefing.py --dry-run --hours 48
```

如需在本机测试真实大模型汇总与多渠道推送：

1. 复制 `.env.example` 为 `.env`，填入对应 API Key 和推送凭证。
2. 执行全流程试跑：

```powershell
& "C:\Users\Yining\.local\bin\python3.12.exe" run_briefing.py
```

3. 运行单元测试：

```powershell
& "C:\Users\Yining\.local\bin\python3.12.exe" -m unittest discover -s tests -v
```

---

## 三、部署到 GitHub Actions（零服务器费用、每日 08:00 自动推送）

1. 在 GitHub 新建一个 **Private（私有）仓库**，将本目录推送上去：
   ```powershell
   git init
   git add .
   git commit -m "feat: overnight macro briefing pipeline"
   git branch -M main
   git remote add origin https://github.com/<你的用户名>/<仓库名>.git
   git push -u origin main
   ```
2. 打开仓库页面 → `Settings` → `Secrets and variables` → `Actions` → `New repository secret`，按需添加以下 Secret（未填的通道会自动跳过）：

| Secret 名称 | 是否必填 | 说明 |
| :--- | :--- | :--- |
| `LLM_BASE_URL` | 可选 | OpenAI 兼容接口地址，默认 `https://api.deepseek.com/v1` |
| `LLM_API_KEY` | 建议填写 | DeepSeek / 通义千问 / 智谱 / OpenAI API Key（留空则降级为原文直出） |
| `LLM_MODEL` | 可选 | 模型名，如 `deepseek-chat`、`qwen-plus`、`glm-4-plus`、`gpt-4.1-mini` |
| `WECOM_WEBHOOK_URL` | 按需 | 企业微信群机器人 Webhook URL |
| `PUSHPLUS_TOKEN` | 按需 | 个人微信 PushPlus Token（直接推送 HTML 排版到个人微信） |
| `SERVERCHAN_SENDKEY` | 按需 | 个人微信 Server酱 SendKey（兼容 Turbo 与 Server酱3） |
| `SMTP_HOST` / `SMTP_PORT` | 按需 | 邮件服务器与端口，如 QQ 邮箱 `smtp.qq.com` / `465` |
| `SMTP_USER` / `SMTP_PASS` | 按需 | 发件邮箱账号与 **SMTP 授权码**（非登录密码） |
| `EMAIL_TO` | 按需 | 收件邮箱（多个用英文逗号分隔） |

3. 打开仓库 `Actions` 标签页 → 选择 `Overnight Macro Briefing` → 点击 `Run workflow` 手动触发一次，验证手机微信与邮箱是否正常收到早报。此后每天北京时间 **08:00**（`UTC 00:00`）将自动执行。

---

## 四、各推送渠道配置指引

### 1. 企业微信（含个人微信直接接收方案）
1. 在企业微信手机/桌面端新建一个仅包含自己的内部群（如“宏观隔夜早报”）。
2. 群设置 → 添加群机器人 → 复制 Webhook 地址填入 `WECOM_WEBHOOK_URL`。
3. **在个人微信里直接收消息**：打开企业微信管理后台 → `我的企业` → `微信插件`，用个人微信扫码关注后，企业微信群消息即可免切换 App 直接推送到个人微信聊天列表。

### 2. 个人微信云端直推（PushPlus / Server酱）
GitHub Actions 为无头云端环境，无法常驻扫码登录态。个人微信稳定收信推荐以下任一官方合规通道：
* **PushPlus**：微信扫码登录 `https://www.pushplus.plus/` 获取 `token` 填入 `PUSHPLUS_TOKEN`，支持直接渲染完整 HTML 排版卡片。
* **Server酱**：微信扫码登录 `https://sct.ftqq.com/` 获取 `SendKey` 填入 `SERVERCHAN_SENDKEY`。

### 3. 电子邮件（SMTP 完整版 HTML 早报）
* **QQ 邮箱**：网页端设置 → 账户 → 开启 `POP3/SMTP服务` → 生成 16 位授权码填入 `SMTP_PASS`，`SMTP_HOST=smtp.qq.com`，`SMTP_PORT=465`。
* **163 邮箱**：设置 → `POP3/SMTP/IMAP` → 开启 `IMAP/SMTP服务` 获取授权码，`SMTP_HOST=smtp.163.com`，`SMTP_PORT=465`。

### 4. 可选：衔接 OpenClaw 个人微信插件实现“早报后直接追问”
如果后续部署了 24 小时在线的云 VPS 或常开 Mac/PC，并希望在**个人微信**中收到早报后直接回复追问原文细节，可将本仓库脚本作为 OpenClaw 的确定性数据源，结合腾讯官方维护的个人微信插件运行：

```bash
# 1. 安装并登录 OpenClaw 个人微信通道
openclaw plugins install "@tencent-weixin/openclaw-weixin"
openclaw config set plugins.entries.openclaw-weixin.enabled true
openclaw gateway restart
openclaw channels login --channel openclaw-weixin

# 2. 注册每天 07:30（Asia/Shanghai）定时任务：调用本脚本生成最新早报并推送到个人微信
openclaw automations create "30 7 * * *" \
  "在项目目录执行 python run_briefing.py --dry-run，读取生成的 output/latest.md，将核心要点推送给我，并保留原文上下文供我继续追问。" \
  --name "Overnight Macro Briefing" \
  --session isolated \
  --announce \
  --channel openclaw-weixin
```

---

## 五、常见问题与限制

* **GitHub Actions 定时漂移**：GitHub 免费定时队列在整点/半点偶有 5–25 分钟延迟；本管线默认回溯 `24` 小时，不会因调度延迟漏采隔夜内容。
* **社交媒体限流**：`trumpstruth.org` 为公共归档站，若偶发波动，管线仍会自动保留 Google News 定向媒体源并在早报底部“信源抓取状态”表中标注异常。
