# -*- coding: utf-8 -*-
"""从电脑版扫描结果 (runtime/speedtest_results.json) 生成安卓 App 的节点池资产。

节点 id 格式 (竖线分 7 段):
  anytls|server|port|password|sni||
  trojan |server|port|password|sni||
  vless  |server|port|uuid|sni||
  http   |server|port|<password|null>||<user|null>
  socks5 |server|port|<user>||<pass>
wireguard 参数不全, 跳过 (sing-box 需要私钥/peer 公钥)。
"""
import io, json, os, sys

SRC = r"C:\Users\li\Downloads\freevpn计划\runtime\speedtest_results.json"
OUT = (r"C:\Users\li\Downloads\freevpn计划\_android\retro41\app\src\main\assets"
       r"\nodes.json")


def resolve_ip(host):
    """把节点服务器域名解析为 IP(机场域名不在污染名单, 本机系统解析即可)。"""
    import socket
    try:
        return socket.getaddrinfo(host, None, socket.AF_INET)[0][4][0]
    except Exception:
        return None


def main():
    d = json.load(io.open(SRC, encoding="utf-8"))
    rs = d.get("results", [])
    out = []
    seen = set()
    for r in rs:
        if not r.get("ok"):
            continue
        # 只收「Google 可达」的节点: 免费池子大量短命 http 代理会拖慢 urltest 全轮探测
        tags = r.get("tags") or []
        dg = r.get("delay_G")
        if "G" not in tags or not dg or dg > 6000:
            continue
        rid = r.get("id") or ""
        p = rid.split("|")
        if len(p) < 7:
            continue
        typ, server, port = p[0], p[1], p[2]
        if typ == "wireguard":
            continue
        try:
            port = int(port)
        except ValueError:
            continue
        name = (r.get("name") or "").strip() or ("%s_%s:%d" % (typ, server, port))
        key = (typ, server, port, p[3])
        if key in seen:
            continue
        seen.add(key)
        # 节点服务器一律解析为 IP 直填: 域名形式的 server 会让内核每次拨号都先
        # 解析节点地址, 而解析走 rdns(又经同一节点) → 自举死循环(实测悬置/超时)。
        ip = resolve_ip(server)
        node = {
            "name": name[:48],
            "type": typ,
            "server": ip or server,
            "port": port,
            "tags": r.get("tags") or [],
            "delay_G": r.get("delay_G"),
            "delay_H": r.get("delay_H"),
        }
        if ip and ip != server:
            node["host"] = server   # 原域名留档(SNI 等场景用)
        s4, s5, s7 = p[3], p[4], p[6]
        if typ in ("anytls", "trojan") and s4 and s4 != "null":
            node["password"] = s4
            if s5 and s5 != "null":
                node["sni"] = s5
            node["tls"] = True
        elif typ == "vless":
            node["uuid"] = s4
            if s5 and s5 != "null":
                node["sni"] = s5
            node["tls"] = True
        elif typ == "http":
            if s4 and s4 != "null":
                node["password"] = s4
            if s7 and s7 != "null":
                node["username"] = s7
            node["tls"] = False
        elif typ == "socks5":
            if s4 and s4 != "null":
                node["username"] = s4
            if s7 and s7 != "null":
                node["password"] = s7
            node["tls"] = False
        else:
            continue
        out.append(node)
    # 排序: 已验证可靠的协议(anytls/trojan)优先, 其次按 PC 实测 Google 延迟升序;
    # urltest 首轮完成前的可用性也受益于靠前节点。
    pri = {"anytls": 0, "trojan": 1, "vless": 2, "socks5": 3, "socks": 4, "http": 5}
    out.sort(key=lambda n: (pri.get(n["type"], 9), n.get("delay_G") or 9999))
    io.open(OUT, "w", encoding="utf-8").write(
        json.dumps({"version": 1, "nodes": out}, ensure_ascii=False, indent=1))
    print("nodes:", len(out))
    import collections
    print(collections.Counter(n["type"] for n in out))


if __name__ == "__main__":
    main()
