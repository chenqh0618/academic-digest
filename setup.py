#!/usr/bin/env python3
"""First-run setup wizard for Academic Email Digest.

Interactively collects configuration and saves to
~/.config/academic-digest/config.json (chmod 600).
"""

import getpass
import json
import os
import sys
from pathlib import Path

CONFIG_PATH = Path.home() / ".config" / "academic-digest" / "config.json"

DEFAULT_CONFIG = {
    "gmail": {
        "address": "ethan.sage.ref@gmail.com",
        "app_password": "",
        "label": "acdemic",
        "lookback_hours": 24,
    },
    "gemini": {
        "keys": {
            "lite":  [],
            "flash": [],
            "pro":   [],
        },
        "models": {
            "lite":  "gemini-3.1-flash-lite-preview",
            "flash": "gemini-3-flash-preview",
            "pro":   "gemini-3.1-pro-preview",
        },
    },
    "research_topics": [],
    "output": {
        "recipient_email": "qhchen@gzhmu.edu.cn",
        "sender_name": "Academic Digest",
        "top_n_interpret": 5,
        "min_score": 6,
    },
}


def prompt(message: str, default: str = "") -> str:
    if default:
        val = input(f"{message} [{default}]: ").strip()
        return val if val else default
    return input(f"{message}: ").strip()


def prompt_list(message: str, hint: str = "（每行一条，空行结束）") -> list:
    print(f"\n{message} {hint}")
    items = []
    while True:
        line = input("  > ").strip()
        if not line:
            break
        items.append(line)
    return items


def main():
    print("=" * 60)
    print("  Academic Email Digest — 首次配置向导")
    print("=" * 60)

    # Load existing config if present
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))  # deep copy
    if CONFIG_PATH.exists():
        try:
            with open(CONFIG_PATH) as f:
                existing = json.load(f)
            # Merge top-level sections
            for key in cfg:
                if key in existing:
                    cfg[key].update(existing[key])
            print(f"\n已找到现有配置: {CONFIG_PATH}")
            action = prompt("\n请选择操作: (1) 更新  (2) 全部重置", default="1")
            if action == "2":
                cfg = json.loads(json.dumps(DEFAULT_CONFIG))
        except Exception as e:
            print(f"读取现有配置失败: {e}")

    print("\n── Gmail 配置 ──")
    cfg["gmail"]["address"] = prompt("Gmail 地址", cfg["gmail"]["address"])
    print("Gmail 应用专用密码 (App Password):")
    pw = getpass.getpass("  密码 (不显示): ").strip()
    if pw:
        cfg["gmail"]["app_password"] = pw
    elif not cfg["gmail"]["app_password"]:
        print("  警告: 未输入密码，稍后需手动填写配置文件")
    cfg["gmail"]["label"] = prompt("Gmail 标签", cfg["gmail"]["label"])

    print("\n── Gemini API Keys（每个 Round 使用独立 key，分担 token 用量）──")
    # Migrate legacy api_keys format
    if "api_keys" in cfg["gemini"] and "keys" not in cfg["gemini"]:
        old_keys = cfg["gemini"].pop("api_keys", [])
        cfg["gemini"]["keys"] = {"lite": old_keys, "flash": old_keys, "pro": old_keys}
    if "keys" not in cfg["gemini"]:
        cfg["gemini"]["keys"] = {"lite": [], "flash": [], "pro": []}

    tier_labels = {
        "lite":  "Round 1 - 标题过滤 (gemini-3.1-flash-lite-preview，最廉价)",
        "flash": "Round 2 - 摘要评分 (gemini-3-flash-preview，中等)",
        "pro":   "Round 3 - 论文解读 (gemini-3.1-pro-preview，最高精度)",
    }
    for tier, label in tier_labels.items():
        current = cfg["gemini"]["keys"].get(tier, [])
        print(f"\n  {label}")
        print(f"  当前: {len(current)} 个 key")
        action = prompt("  (1) 添加  (2) 替换  (3) 保持不变", default="3" if current else "1")
        if action == "2":
            cfg["gemini"]["keys"][tier] = []
        if action in ("1", "2"):
            while True:
                key = getpass.getpass("    Key (不显示，空行结束): ").strip()
                if not key:
                    break
                cfg["gemini"]["keys"][tier].append(key)

    all_keys = [k for pool in cfg["gemini"]["keys"].values() for k in pool]
    if not all_keys:
        print("  警告: 未配置任何 API key，程序运行时将报错")

    print("\n── 研究话题 ──")
    print(f"当前话题: {cfg['research_topics'] or '(未配置)'}")
    action = prompt("(1) 添加话题  (2) 替换全部  (3) 保持不变", default="1")
    if action in ("1", "2"):
        if action == "2":
            cfg["research_topics"] = []
        new_topics = prompt_list("输入研究话题（每行一条，如 'COPD'、'肺纤维化'、'单细胞测序'）")
        cfg["research_topics"].extend(new_topics)

    print("\n── 输出配置 ──")
    cfg["output"]["recipient_email"] = prompt("结果发送到邮箱", cfg["output"]["recipient_email"])
    cfg["output"]["sender_name"] = prompt("发件人显示名称", cfg["output"]["sender_name"])

    top_n = prompt(f"精选解读论文数量", str(cfg["output"]["top_n_interpret"]))
    try:
        cfg["output"]["top_n_interpret"] = int(top_n)
    except ValueError:
        pass

    min_score = prompt(f"最低相关分数 (0-10)", str(cfg["output"]["min_score"]))
    try:
        cfg["output"]["min_score"] = int(min_score)
    except ValueError:
        pass

    # Save
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.chmod(CONFIG_PATH, 0o600)

    print(f"\n✓ 配置已保存到: {CONFIG_PATH}")
    print(f"  Gmail: {cfg['gmail']['address']}")
    total_keys = sum(len(v) for v in cfg['gemini']['keys'].values())
    print(f"  API Keys: {total_keys} 个 (lite={len(cfg['gemini']['keys']['lite'])}, flash={len(cfg['gemini']['keys']['flash'])}, pro={len(cfg['gemini']['keys']['pro'])})")
    print(f"  研究话题: {len(cfg['research_topics'])} 个 — {cfg['research_topics'][:3]}")
    print(f"  发送到: {cfg['output']['recipient_email']}")
    print(f"\n下一步:")
    print(f"  测试运行: python3 academic_digest.py --dry-run --verbose")
    print(f"  安装定时任务: bash install_cron.sh")
    print(f"  安装 skill:   bash install_skill.sh")


if __name__ == "__main__":
    main()
