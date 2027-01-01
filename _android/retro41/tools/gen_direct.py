#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
gen_direct.py — 用 geosite:cn (v2fly/domain-list-community) 扩展国内直连白名单。

背景: 全局 VPN 下, 不在 direct_domains 里的域名都会绕道节点出口, 国内站会变慢/失败。
geosite:cn = data/cn -> include:tld-cn + include:geolocation-cn -> include:category-*.cn,
本脚本递归展开 include, 取所有 domain:/full: 条目并入 assets/direct_domains.json。

用法:
  1) 先取得数据(partial clone + 按需拉取, 只拉 cn 依赖的文件):
     git clone --depth 1 --filter=blob:none --no-checkout git@github.com:v2fly/domain-list-community.git <dir>/dlc
     # 递归拉取 data/cn 及其 include 链(见 _android/ci_artifacts/geosite/fetch.sh, 每次 git show 一个 blob)
     bash _android/ci_artifacts/geosite/fetch.sh
     或一次性: cd <dir>/dlc && git checkout HEAD -- data
  2) python tools/gen_direct.py [--data-dir <dir>/dlc/data] [--out app/src/main/assets/direct_domains.json]
"""
import argparse
import json
import os
import sys


def load_geo(data_dir, start="cn"):
    """从 geosite 数据文件递归收集 domain:/full: 条目。返回 (set, 展开文件数, 跳过类型计数)。"""
    seen_files = set()
    entries = set()
    skipped = {}

    def walk(name):
        path = os.path.join(data_dir, name)
        if name in seen_files or not os.path.isfile(path):
            return
        seen_files.add(name)
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if ":" not in line:
                    # 裸域名行(v2fly 兼容写法)
                    entries.add(line)
                    continue
                kind, _, val = line.partition(":")
                val = val.split("#", 1)[0].strip()  # 去尾注
                if not val:
                    continue
                if kind == "include":
                    walk(val)
                elif kind in ("domain", "full"):
                    entries.add(val)
                else:
                    skipped[kind] = skipped.get(kind, 0) + 1

    walk(start)
    return entries, len(seen_files), skipped


def main():
    ap = argparse.ArgumentParser()
    here = os.path.dirname(os.path.abspath(__file__))
    proj = os.path.dirname(here)
    ap.add_argument("--data-dir",
                    default=os.path.join(proj, "..", "ci_artifacts", "geosite", "dlc", "data"))
    ap.add_argument("--source-git",
                    help="可选: 直接 clone 该 geosite 仓库(HTTPS 或 git@…)到临时目录后生成;"
                         "给出时忽略 --data-dir")
    ap.add_argument("--out",
                    default=os.path.join(proj, "app", "src", "main", "assets", "direct_domains.json"))
    args = ap.parse_args()

    tmp_clone = None
    if args.source_git:
        import subprocess
        import tempfile
        tmp_clone = tempfile.mkdtemp(prefix="geosite-")
        dest = os.path.join(tmp_clone, "repo")
        subprocess.run(["git", "clone", "--depth", "1", args.source_git, dest],
                       check=True)
        args.data_dir = os.path.join(dest, "data")

    geo, files, skipped = load_geo(args.data_dir)
    print("geo files expanded: %d" % files)
    print("geo entries(domain+full): %d" % len(geo))
    print("skipped kinds: %s" % (skipped or "{}"))

    if os.path.isfile(args.out):
        with open(args.out, "r", encoding="utf-8") as f:
            cfg = json.load(f)
    else:
        # 目标文件不存在(首次生成/新路径): 以空直连集起步
        cfg = {"domains": [], "cidrs": [], "hosts": {}}

    old = list(cfg.get("domains", []))
    merged = sorted(set(old) | geo)
    added = len(merged) - len(old)
    removed = len(set(old) - geo)
    cfg["domains"] = merged
    cfg["version"] = "geosite-cn"
    cfg["note"] = ("domains=geosite:cn(domain/full, 含子域后缀匹配) + 手工补充; "
                   "cidrs=手工 IP 段兜底; hosts=个别域钉国内 CDN")

    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=1)
        f.write("\n")

    print("before=%d after=%d (+%d new, %d manual-only kept)"
          % (len(old), len(merged), added, removed))
    print("written: %s" % args.out)


if __name__ == "__main__":
    sys.exit(main())
