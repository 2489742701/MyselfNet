# -*- coding: utf-8 -*-
"""节点 IP 多源解析(GitHub Actions 上跑, 网络干净, 用于绕开本地 UDP:53 投毒)。

读 app/src/main/assets/nodes.json, 对每个节点的域名地址(server 或 host)分别向
多个公共 DNS 发起 A 记录查询; >=2 个源一致的才写 IP(存 server, 原域名存 host),
其余保留域名并在 report 里标记 warn。产物:
  - app/src/main/assets/nodes.resolved.json  (App 优先加载, 见 VpnTunnel)
  - resolution-report.json                  (运行留档)
"""
import datetime
import io
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ASSETS = os.path.join(HERE, "..", "app", "src", "main", "assets")
SRC = os.path.join(ASSETS, "nodes.json")
OUT = os.path.join(ASSETS, "nodes.resolved.json")
REPORT = os.path.join(HERE, "resolution-report.json")

DNS_SERVERS = ["1.1.1.1", "8.8.8.8", "9.9.9.9"]


def dig_a(server, name):
    """向指定 DNS 查 A 记录, 返回 IP 列表。"""
    try:
        out = subprocess.run(["dig", "+short", "+time=4", "+tries=1",
                              "@" + server, name, "A"],
                             capture_output=True, text=True, timeout=12).stdout
    except Exception:
        return []
    ips = []
    for line in out.splitlines():
        line = line.strip()
        if re.match(r"^\d{1,3}(\.\d{1,3}){3}$", line):
            ips.append(line)
    return ips


def resolve(name):
    per = {}
    for s in DNS_SERVERS:
        per[s] = dig_a(s, name)
    counts = {}
    for s, ips in per.items():
        for ip in set(ips):
            counts[ip] = counts.get(ip, 0) + 1
    all_ips = set()
    for ips in per.values():
        all_ips.update(ips)
    best, votes = None, 0
    for ip, c in counts.items():
        if c > votes:
            best, votes = ip, c
    # 多 A 记录(CDN/轮询)时写死单个 IP 反而有害: 直连某个边缘可能不可达,
    # 而客户端按域名解析能拿到就近/可用地址 => 保留域名。
    if len(all_ips) > 1:
        return None, votes, per, "multi-a"
    if not per[DNS_SERVERS[0]]:
        return None, 0, per, "no-record"
    return best, votes, per, "ok"


def main():
    root = json.load(io.open(SRC, encoding="utf-8"))
    nodes = root.get("nodes", [])
    warn = []
    resolved = []
    for n in nodes:
        domain = n.get("host") or ("" if re.match(r"^\d", n.get("server", "")) else n.get("server"))
        m = dict(n)
        if domain:
            ip, votes, per, reason = resolve(domain)
            if ip and votes >= 2:
                m["server"] = ip
                m["host"] = domain
            else:
                warn.append({"name": n.get("name"), "domain": domain,
                             "votes": votes, "reason": reason, "per_source": per})
        resolved.append(m)

    payload = {
        "version": 2,
        "resolved_at": datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
        "resolver": "actions-multi-dns(1.1.1.1,8.8.8.8,9.9.9.9,>=2/3)",
        "nodes": resolved,
    }
    io.open(OUT, "w", encoding="utf-8").write(
        json.dumps(payload, ensure_ascii=False, indent=1))
    io.open(REPORT, "w", encoding="utf-8").write(
        json.dumps({"warn": warn, "total": len(resolved)}, ensure_ascii=False, indent=1))
    print("resolved %d nodes, warn %d" % (len(resolved), len(warn)))
    for w in warn[:10]:
        print("WARN", w["name"], w["domain"], "reason", w.get("reason"),
              "votes", w["votes"], w["per_source"])


if __name__ == "__main__":
    main()
