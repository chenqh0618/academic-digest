# Academic Email Digest

自动化学术论文日报工具：从 Gmail 标签邮件中提取论文，通过三轮 Gemini AI 筛选，将相关论文排名和解读发送到目标邮箱。

Automated daily pipeline: **Gmail label → paper extraction → Gemini AI filtering → HTML digest email**.

---

## 功能特点 / Features

- 支持 6 类邮件来源：bioRxiv、Google Scholar、CellPress、Nature、Science/AAAS、通用 DOI 链接
- 三轮 AI 筛选，逐级精炼：标题粗筛 → 摘要评分 → Top-N 中文解读
- 每档 Gemini 使用独立 API key，分担 token 用量
- 支持主要话题（重点，9-10 分）和次要话题（拓展，5-7 分）分层评估
- HTML 邮件：顶部展示精选解读，底部为完整排名列表
- 可跨机器复用，配置文件存于 repo 外（`~/.config/academic-digest/config.json`）

---

## 快速开始 / Quick Start

### 1. 克隆仓库

```bash
git clone https://github.com/YOUR_USERNAME/academic-digest.git ~/academic-digest
cd ~/academic-digest
```

### 2. 安装依赖

```bash
pip install -r requirements.txt
# 如果是系统托管的 Python：
pip install --break-system-packages -r requirements.txt
```

### 3. 首次配置

```bash
python3 setup.py
```

向导会交互式收集：
- Gmail 地址 + [App Password](https://myaccount.google.com/apppasswords)（需开启两步验证）
- Gmail 标签名（建议创建 `acdemic` 标签并对期刊提醒邮件设置过滤规则）
- Gemini API keys（三档各一个，免费申请：[aistudio.google.com](https://aistudio.google.com)）
- 研究话题（主要话题 + 次要话题）
- 目标邮箱

### 4. 测试运行

```bash
python3 academic_digest.py --dry-run --verbose
```

完整运行流程，但打印摘要到终端而不发送邮件。

### 5. 安装定时任务

```bash
bash install_cron.sh
# 默认每天 UTC 10:00（北京时间 18:00）运行
```

### 6. 安装 Claude Code skill（可选）

```bash
bash install_skill.sh
```

安装后在 Claude Code 中可直接说"run academic digest"触发。

---

## 工作流程 / Pipeline

```
Gmail IMAP (label filter, last 24h)
    ↓ 提取论文列表 (~200篇)
EmailParser × 6种来源
    ↓
Round 1 — 标题粗筛 (gemini-3.1-flash-lite-preview)
    ↓ ~200 → ~40 篇候选
Abstract Fetcher (bioRxiv API / CrossRef / 网页解析，并行)
    ↓
Round 2 — 摘要评分 0-10 (gemini-3-flash-preview)
    ↓ 保留 score ≥ min_score
Round 3 — Top-N 中文解读 (gemini-3.1-pro-preview)
    ↓
HTML 邮件：精选 Top-N 解读 + 完整排名列表
    ↓
SMTP → 目标邮箱
```

---

## 配置文件 / Configuration

配置保存在 `~/.config/academic-digest/config.json`（不提交到 git），参考模板：

```json
{
  "gmail": {
    "address": "your-gmail@gmail.com",
    "app_password": "xxxx xxxx xxxx xxxx",
    "label": "acdemic",
    "lookback_hours": 24
  },
  "gemini": {
    "keys": {
      "lite":  ["round1_key"],
      "flash": ["round2_key"],
      "pro":   ["round3_key"]
    },
    "models": {
      "lite":  "gemini-3.1-flash-lite-preview",
      "flash": "gemini-3-flash-preview",
      "pro":   "gemini-3.1-pro-preview"
    }
  },
  "research_topics": {
    "primary": ["你的核心研究方向（例：COPD 肺泡上皮损伤修复）"],
    "secondary": ["相关拓展方向（例：单细胞转录组学方法）"]
  },
  "output": {
    "recipient_email": "you@institution.edu",
    "sender_name": "Academic Digest",
    "top_n_interpret": 5,
    "min_score": 6
  }
}
```

更新配置：
```bash
python3 setup.py
# 或直接编辑：nano ~/.config/academic-digest/config.json
```

---

## CLI 参数 / CLI Options

```
python3 academic_digest.py              # 正常运行，发送邮件
python3 academic_digest.py --dry-run    # 全流程，不发送邮件，打印到终端
python3 academic_digest.py --since 48   # 覆盖回溯时间（小时）
python3 academic_digest.py --verbose    # 详细日志
```

---

## 适配其他研究领域 / Adapting to Other Fields

本工具不绑定任何特定学科，适合任何订阅了期刊提醒邮件的研究者：

- **肿瘤学**: primary = "KRAS突变肺腺癌靶向治疗"，secondary = "肿瘤微环境免疫治疗"
- **神经科学**: primary = "突触可塑性 LTP 海马"，secondary = "光遗传学 钙成像"
- **计算生物学**: primary = "蛋白质结构预测 AlphaFold"，secondary = "分子动力学模拟"

只需在 `setup.py` 中输入自己的研究话题即可。

---

## 文件结构 / File Structure

```
academic-digest/
├── academic_digest.py     # 主脚本（全部核心逻辑）
├── setup.py               # 首次运行配置向导
├── config.template.json   # 配置模板（无密钥，可提交 git）
├── requirements.txt       # Python 依赖
├── install_cron.sh        # 安装 cron 定时任务
├── install_skill.sh       # 安装 Claude Code skill
├── .gitignore
├── README.md
└── skill/
    ├── SKILL.md           # Claude Code skill 定义
    └── agents/
        └── openai.yaml    # Skill UI 配置
```

配置文件（不提交）：
```
~/.config/academic-digest/config.json   # chmod 600，含密钥
~/.local/share/academic-digest/digest.log
```

---

## 依赖 / Dependencies

- Python 3.10+
- `requests` — Gemini REST API 调用
- `beautifulsoup4` + `lxml` — 邮件 HTML 及网页解析
- 标准库：`imaplib`, `smtplib`, `email`, `json`, `concurrent.futures`

---

## 故障排查 / Troubleshooting

| 问题 | 解决 |
|------|------|
| "Config not found" | 运行 `python3 setup.py` |
| IMAP 登录失败 | 重新生成 Gmail App Password |
| Gemini 所有 key 耗尽 | 在 `setup.py` 添加更多 key |
| Round 1 筛出 0 篇 | 话题过窄，或邮件未带正确标签 |
| 邮件未收到 | 检查垃圾箱；用 `--dry-run` 验证流程 |
| SSL/连接错误 | 自动重试；检查网络连接 |

---

## License

MIT
