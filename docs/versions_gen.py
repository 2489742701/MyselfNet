#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
gen_versions.py — 从 GitHub Releases 生成官网用的 docs/versions.json (双平台版本目录)。

用法: python tools/gen_versions.py [--out docs/versions.json]
数据: GET /repos/2489742701/MyselfNet/releases
更新说明(NOTES)在此手工维护: 有新版本时补一条即可; 留空的用 release body 兜底。
"""
import argparse
import json
import re
import urllib.request

REPO = "2489742701/MyselfNet"
API = f"https://api.github.com/repos/{REPO}/releases?per_page=100"

# 每个版本的「更新说明」(前端展示, 一句一条); 只维护值得写的, 其余回退到 release body
NOTES = {
    "v1.5.0": [
        "正式版界面：加载中显示「正在获取 N%」（按钮/状态胶囊/网速行同步）",
        "「手动选择」弹层化：搜索节点 + 卡片延迟显示 + 一键连接此节点",
        "软件盒子区分「已代理 / 未代理」，Edge 等自行启动的程序不再被误标",
        "拉新节点前先预检旧节点：连不上的按规则剔除，再补充新节点",
        "延迟配色与线路条细化（绿/黄/红统一口径）",
    ],
    "v1.4.20": ["布偶猫主题上线（奶油底 + 咖啡主色 + 猫咪 logo）"],
}

# 早期版本回退文案(tag 前缀匹配; 命中即用, 不再往下找)
FALLBACK_PREFIX = (
    ("v1.4.", "例行迭代：节点抓取/测速稳定性与细节优化"),
)


def fetch():
    req = urllib.request.Request(API, headers={"User-Agent": "worldwindow-site"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode())


def notes_for(rel):
    n = NOTES.get(rel["tag_name"])
    if n:
        return n
    for pre, txt in FALLBACK_PREFIX:
        if rel["tag_name"].startswith(pre):
            return [txt]
    body = (rel.get("body") or "").strip()
    return [ln.strip("-* \t") for ln in body.splitlines() if ln.strip()]


def main():
    ap = argparse.ArgumentParser()
    here = __file__.replace("\\", "/")
    proj = here.rsplit("/tools/", 1)[0]
    ap.add_argument("--out", default=f"{proj}/docs/versions.json")
    args = ap.parse_args()

    rels = fetch()
    win, andr = [], []
    for x in rels:
        tag = x["tag_name"]
        asset = next((a for a in x.get("assets", []) if a.get("size", 0) > 0), None)
        if not asset:
            continue
        item = {
            "tag": tag,
            "date": (x.get("published_at") or "")[:10],
            "prerelease": bool(x.get("prerelease")),
            "name": asset["name"],
            "size": round(asset["size"] / 1024 / 1024, 1),
            "url": asset["browser_download_url"],
            "notes": notes_for(x),
        }
        if re.match(r"^v[\d.]+", tag):
            win.append(item)
        elif tag.startswith("retro41-") or tag.startswith("android-"):
            andr.append(item)

    out = {
        "version": 1,
        "source": f"https://github.com/{REPO}/releases",
        "note": "本文件由 tools/gen_versions.py 从 GitHub Releases 生成; 更新说明在脚本 NOTES 中维护。",
        "windows": win,
        "android": andr,
    }
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
        f.write("\n")
    print(f"windows={len(win)} android={len(andr)} -> {args.out}")


if __name__ == "__main__":
    main()
