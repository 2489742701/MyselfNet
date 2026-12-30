#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
免费节点自动抓取工具
====================
数据源:
  1. https://q3dlaxpoaq.github.io/APIs/      — GitHub Pages 直连 API (cg*.txt / sc*.yaml)
  2. https://www.freeclashnode.com/          — 论坛站, 以文章 URL 中的时间关键字定位每日最新节点帖,
                                               自动过滤广告(/go/跳转、机场推广)与错误日期。
  3. https://github.com/Alvin9999-max/fanqiang/wiki — GitHub wiki 节点页 (v2ray/ss/Goflyway 免费账号),
                                               节点 URI 直接内嵌在页面正文中; 不走 raw.githubusercontent
                                               (国内被墙), 页面中 Just-My-Socks/V2free 付费推广不抓。
   4. https://www.mibei77.com/                — 每日精选节点文章, 节点在"二、免费节点数据"
                                                的 aa.mibei77.com 订阅文件中; 以标题日期做时间校验,
                                                机场推荐(golink 跳转/付费机场)天然不匹配订阅域名。

输出 (output/):
  nodes.txt      明文节点链接 (vmess/vless/trojan/ss/ssr/hysteria2...)
  sub_base64.txt base64 订阅 (V2rayN / Shadowrocket 直接导入)
  clash.yaml     合并后的 Clash 配置
  singbox.json   合并后的 Sing-Box 配置
  report.json    本次抓取统计报告

用法:
  python fetch_nodes.py [--days 5] [--max-articles 2] [--outdir output]
"""

import argparse
import base64
import datetime as dt
import html as html_lib
import json
import re
import sys
import time
from pathlib import Path

import requests
import yaml

try:  # Windows 控制台中文输出保护
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

# ---------------------------------------------------------------- 常量
APIS_INDEX = "https://q3dlaxpoaq.github.io/APIs/"
FCN_HOME = "https://www.freeclashnode.com/"
FCN_CATEGORY = "https://www.freeclashnode.com/free-node/"
WIKI_BASE = "https://github.com/Alvin9999-max/fanqiang/wiki/"
# 节点页 (URL 编码 slug, 显示名): 付费推广页 Just-My-Socks / V2free机场 不在内
WIKI_PAGES = (
    ("v2ray免费账号", "v2ray%E5%85%8D%E8%B4%B9%E8%B4%A6%E5%8F%B7"),
    ("ss免费账号", "ss%E5%85%8D%E8%B4%B9%E8%B4%A6%E5%8F%B7"),
    ("Goflyway免费账号", "Goflyway%E5%85%8D%E8%B4%B9%E8%B4%A6%E5%8F%B7"),
)
MIBEI_CATEGORY = "https://www.mibei77.com/category/jiedian"
# 源5: Pawdroid/Free-servers 每日订阅 (raw.githubusercontent.com 直连国内被墙,
# 但 GitHub Actions runner 上可直接访问; 内容为 base64 订阅, extract_uris 自动解码)
PAWDROID_SUB = "https://raw.githubusercontent.com/Pawdroid/Free-servers/main/sub"
# 仅信任 aa.mibei77.com 域的订阅文件; 机场推广是 golink 跳转/官网链接, 不会匹配
MIBEI_SUB_RE = re.compile(r"https://aa\.mibei77\.com/[^\s'\"<>\)\\]+?\.(?:txt|yaml|json)")
MIBEI_TITLE_DATE = re.compile(r"(\d{4})年(\d{2})月(\d{2})日")

# 订阅配置与本程序运行时配置 (proxy_common.MIXED_PORT=7890) 使用同一端口:
# 有些导入场景 (如手动把 clash.yaml 喂给 mihomo) 两份配置会先后生效,
# 端口必须一致, 否则系统代理指向的 7890 会落到旧配置的监听上。
SUB_MIXED_PORT = 7890
# AUTO 组节点上限: 与 proxy_common.build_config 的 [:60] 保持一致 ——
# 旧值 200 会让订阅配置里 AUTO 组有 200 个节点, 而运行时只有 60,
# 同一批节点两处行为不一致 (url-test 轮询面差 3 倍)。
AUTO_GROUP_CAP = 60

HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"),
    "Accept": "*/*",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}

VALID_SCHEMES = (
    "vmess://", "vless://", "trojan://", "ss://", "ssr://",
    "hysteria://", "hysteria2://", "hy2://", "tuic://",
    "socks://", "socks5://", "wireguard://", "anytls://",
)

# 时间关键字: 文章 URL 中的日期 (错误时间/非法日期直接丢弃)
DATE_IN_URL = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
# 文章页中真正的订阅文件 (仅信任 node.freeclashnode.com/uploads 域, 避免广告链接混入)
UPLOAD_RE = re.compile(
    r"https?://node\.freeclashnode\.com/uploads/(\d{4})/(\d{2})/[A-Za-z0-9_\-]+\.(?:txt|yaml|json)"
)
# 注意: 协议头必须用非捕获组, 否则 findall 只返回协议名而非完整 URI
URI_RE = re.compile(r"(?:" + "|".join(re.escape(s) for s in VALID_SCHEMES) + r")[^\s<>'\"\\]+")

TODAY = dt.date.today()


def log(msg: str) -> None:
    print(f"[{dt.datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


# ---------------------------------------------------------------- 网络层
def http_get(url: str, timeout: int = 12, retries: int = 2, session: requests.Session | None = None) -> str | None:
    """带重试的 GET, 失败返回 None (不抛异常, 单点失败不影响整体)。"""
    s = session or requests
    for attempt in range(retries + 1):
        try:
            r = s.get(url, headers=HEADERS, timeout=timeout)
            if r.status_code == 200:
                # 强制 UTF-8 解码 (GitHub Pages 会误报 ISO-8859-1 导致 yaml 出现非法字符)
                return r.content.decode("utf-8", errors="replace")
            log(f"  HTTP {r.status_code} <- {url}")
        except Exception as e:
            log(f"  请求失败({attempt + 1}/{retries + 1}): {type(e).__name__}: {e} <- {url}")
        if attempt < retries:
            time.sleep(2)
    return None


# ---------------------------------------------------------------- 解析层
def b64_decode(text: str) -> str | None:
    """尽力 base64 解码 (自动补 padding, 支持 urlsafe), 失败返回 None。"""
    t = "".join(text.split())
    if not t or not re.fullmatch(r"[A-Za-z0-9+/_\-]+={0,3}", t):
        return None
    for norm in (t, t.replace("-", "+").replace("_", "/")):
        try:
            pad = norm + "=" * (-len(norm) % 4)
            raw = base64.b64decode(pad, validate=True)
            out = raw.decode("utf-8", errors="strict")
            if "://" in out or "@" in out:
                return out
        except Exception:
            continue
    return None


def extract_uris(text: str) -> list[str]:
    """从明文或 base64 文本提取节点 URI 列表 (自动去重、校验协议头)。"""
    if not text:
        return []
    uris = URI_RE.findall(text)
    if not uris:  # 整文件可能是 base64
        decoded = b64_decode(text)
        if decoded:
            uris = URI_RE.findall(decoded)
    return [u.strip().rstrip("\\") for u in uris if len(u) > 10]


def parse_clash_yaml(text: str) -> list[dict]:
    """解析 Clash yaml, 返回 proxies 列表。"""
    try:
        data = yaml.safe_load(text)
        if isinstance(data, dict) and isinstance(data.get("proxies"), list):
            return [p for p in data["proxies"] if isinstance(p, dict) and p.get("server") and p.get("port")]
    except Exception as e:
        log(f"  Clash yaml 解析失败: {type(e).__name__}: {e}")
    return []


def parse_singbox_json(text: str) -> list[dict]:
    """解析 Sing-Box json, 返回 outbound 列表 (排除 direct/block/dns)。"""
    try:
        data = json.loads(text)
        out = data.get("outbounds", []) if isinstance(data, dict) else []
        skip = {"direct", "block", "dns", "selector", "urltest"}
        return [o for o in out if isinstance(o, dict) and o.get("type") not in skip and o.get("tag")]
    except Exception as e:
        log(f"  Sing-Box json 解析失败: {type(e).__name__}: {e}")
    return []


def download_and_parse(url: str, session: requests.Session | None = None) -> tuple[str, list[str], list[dict], list[dict]]:
    """下载单个订阅文件, 按 (kind, uris, clash_proxies, singbox_outbounds) 返回。

    HTML 响应 (站点"温馨提示"错误页) 视为文件当日不存在 → kind='missing'。
    """
    text = http_get(url, session=session)
    if text is None or not text.strip():
        return "fail", [], [], []
    head = text[:512].lower()
    if "<html" in head or "<!doctype" in head or "<style" in head:
        return "missing", [], [], []
    if url.endswith(".yaml"):
        proxies = parse_clash_yaml(text)
        return "clash", [], proxies, []
    if url.endswith(".json"):
        outs = parse_singbox_json(text)
        return "singbox", [], [], outs
    return "v2ray", extract_uris(text), [], []


def _collect_sub(stats: dict, url: str, session: requests.Session,
                 missing_text: str, fail_text: str = "下载失败") -> None:
    """下载一个订阅文件并按结果累加进 stats / 打日志 (两空格缩进, 源1 用)。

    fail/missing → failed+1 + 失败文案; 成功 → 三类数据累加 + files+1 + 节点数日志。
    missing_text / fail_text: 失败日志里的原因文案, 仅日志用。
    """
    kind, uris, proxies, outs = download_and_parse(url, session)
    name = url.rsplit("/", 1)[-1]
    if kind in ("fail", "missing"):
        stats["failed"] += 1
        log(f"  ✗ {name} ({missing_text if kind == 'missing' else fail_text})")
        return
    stats["files"] += 1
    stats["uris"] += uris
    stats["clash"] += proxies
    stats["singbox"] += outs
    n = len(uris) or len(proxies) or len(outs)
    log(f"  ✓ {name}: {n} 个节点 ({kind})")


def _collect_sub4(stats: dict, url: str, session: requests.Session) -> None:
    """同 _collect_sub, 但四空格缩进 (源2/源4 在文章循环内层)。"""
    kind, uris, proxies, outs = download_and_parse(url, session)
    name = url.rsplit("/", 1)[-1]
    if kind in ("fail", "missing"):
        stats["failed"] += 1
        log(f"    - {name} ({'文件当日不存在' if kind == 'missing' else '下载失败'})")
        return
    stats["files"] += 1
    stats["uris"] += uris
    stats["clash"] += proxies
    stats["singbox"] += outs
    n = len(uris) or len(proxies) or len(outs)
    log(f"    ✓ {name}: {n} 个节点 ({kind})")


# ---------------------------------------------------------------- 源1: q3dlaxpoaq GitHub Pages
def fetch_source_apis(session: requests.Session) -> dict:
    log("== 源1: q3dlaxpoaq.github.io/APIs ==")
    stats = {"uris": [], "clash": [], "singbox": [], "files": 0, "failed": 0}
    html = http_get(APIS_INDEX, session=session)
    if not html:
        log("  API 索引页获取失败")
        stats["failed"] = -1
        return stats
    links = sorted(set(re.findall(r'href="((?:cg\d+\.txt)|(?:sc\d+\.yaml))"', html)))
    if not links:
        log("  索引页中未发现 API 文件链接")
        return stats
    for link in links:
        _collect_sub(stats, APIS_INDEX + link, session, "文件缺失", fail_text="空或失败")
    return stats


# ---------------------------------------------------------------- 源3: Alvin9999-max/fanqiang GitHub Wiki
def fetch_source_wiki(session: requests.Session) -> dict:
    """抓取 wiki 节点页, 节点 URI 直接内嵌在渲染正文中。

    必须先剥掉 <script> 数据载荷 (其中 URI 被写成 \\u0026 转义, 提取会得到截断的假节点),
    再反转义 HTML 实体 (&amp; → &), 否则 URI 参数损坏。
    """
    log("== 源3: Alvin9999-max/fanqiang wiki ==")
    stats = {"uris": [], "clash": [], "singbox": [], "files": 0, "failed": 0}
    for name, slug in WIKI_PAGES:
        page = http_get(WIKI_BASE + slug, session=session)
        if not page:
            stats["failed"] += 1
            log(f"  ✗ {name}: 页面获取失败")
            continue
        page = re.sub(r"<script\b.*?</script>", "", page, flags=re.S | re.I)
        uris = extract_uris(html_lib.unescape(page))
        stats["files"] += 1
        stats["uris"] += uris
        log(f"  ✓ {name}: {len(uris)} 个节点 URI")
    return stats


# ---------------------------------------------------------------- 源2: freeclashnode 论坛 (按时间关键字)
def parse_article_date(url_path: str) -> dt.date | None:
    """从文章 URL 提取日期并严格校验 (非法/未来日期 = 错误时间, 直接丢弃)。"""
    m = DATE_IN_URL.search(url_path)
    if not m:
        return None
    try:
        d = dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None
    if d > TODAY:                       # 未来日期不可信
        return None
    if (TODAY - d).days > 400:          # 太旧, 日期解析错误
        return None
    return d


def find_latest_articles(html: str, max_articles: int, max_days: int) -> list[tuple[dt.date, str]]:
    """从首页/分类页提取 /free-node/ 下带日期的文章链接, 按日期倒序取最新 N 篇。

    过滤: 只留 /free-node/ 路径; 排除 /go/ 广告跳转、/news/、/paid-subscribe/ 等;
          日期非法或超龄的文章丢弃。
    """
    raw_links = re.findall(r'href="(/free-node/[^"\'#]+\.htm)"', html)
    articles: dict[str, dt.date] = {}
    for path in raw_links:
        if "/go/" in path or "paid-subscribe" in path:
            continue  # 广告跳转
        d = parse_article_date(path)
        if d is None:
            continue  # 无日期 / 非法日期 → 不是每日节点帖或时间错误
        if (TODAY - d).days > max_days:
            continue
        articles[path] = d
    ordered = sorted(articles.items(), key=lambda kv: kv[1], reverse=True)
    seen, result = set(), []
    for path, d in ordered:
        if path in seen:
            continue
        seen.add(path)
        result.append((d, "https://www.freeclashnode.com" + path))
        if len(result) >= max_articles:
            break
    return result


def fetch_source_fcn(session: requests.Session, max_articles: int, max_days: int) -> dict:
    log(f"== 源2: freeclashnode.com (时间关键字, 回溯 {max_days} 天) ==")
    stats = {"uris": [], "clash": [], "singbox": [], "files": 0, "failed": 0, "articles": 0}

    html = http_get(FCN_HOME, session=session)
    articles = find_latest_articles(html, max_articles, max_days) if html else []
    if not articles:  # 首页失败 → 兜底抓 /free-node/ 分类页
        log("  首页无文章, 兜底尝试 /free-node/ 分类页")
        html = http_get(FCN_CATEGORY, session=session)
        articles = find_latest_articles(html, max_articles, max_days) if html else []
    if not articles:
        log("  ✗ 未找到有效的每日节点文章 (首页与分类页均失败)")
        stats["failed"] = -1
        return stats

    for d, url in articles:
        log(f"  文章 {d}: {url}")
        page = http_get(url, session=session)
        if not page:
            stats["failed"] += 1
            continue
        stats["articles"] += 1
        uploads = sorted(set(m.group(0) for m in UPLOAD_RE.finditer(page)))
        if not uploads:
            log("    文章内未发现 uploads 订阅链接")
            continue
        for up in uploads:
            _collect_sub4(stats, up, session)
    return stats


# ---------------------------------------------------------------- 源4: mibei77 每日精选
def fetch_source_mibei(session: requests.Session, max_articles: int, max_days: int) -> dict:
    """抓取 mibei77 节点分类页最新文章, 从正文提取 aa.mibei77.com 订阅文件并下载。

    时间校验: 文章标题需含合法日期 (非法/未来日期/超龄文章直接丢弃);
    广告天然过滤: 机场推广是 /?golink=... 跳转或官网链接, 不匹配订阅域名。
    """
    log("== 源4: mibei77.com (标题日期校验) ==")
    stats = {"uris": [], "clash": [], "singbox": [], "files": 0, "failed": 0, "articles": 0}

    cat = http_get(MIBEI_CATEGORY, session=session)
    if not cat:
        log("  ✗ 分类页获取失败")
        stats["failed"] = -1
        return stats
    # 文章为数字 ID 静态页, 按 ID 倒序即发布顺序倒序
    article_ids = sorted({n for n in re.findall(r'href="https://www\.mibei77\.com/(\d+)\.html"', cat)},
                         key=int, reverse=True)
    if not article_ids:
        log("  ✗ 分类页中未发现文章链接")
        return stats

    for aid in article_ids[:max_articles]:
        url = f"https://www.mibei77.com/{aid}.html"
        page = http_get(url, session=session)
        if not page:
            stats["failed"] += 1
            continue
        # 标题日期校验: 非法/未来/超龄直接丢弃 (防止抓到错误时间或陈年旧文)
        title_m = re.search(r"<title>([^<]+)</title>", page) or re.search(r"<h1[^>]*>([^<]+)</h1>", page)
        title = html_lib.unescape(title_m.group(1)) if title_m else ""
        d = None
        md = MIBEI_TITLE_DATE.search(title)
        if md:
            try:
                d = dt.date(int(md.group(1)), int(md.group(2)), int(md.group(3)))
            except ValueError:
                d = None
        if d is None:
            log(f"  ✗ {aid}: 标题无合法日期, 跳过")
            continue
        if d > TODAY or (TODAY - d).days > max_days:
            log(f"  ✗ {aid}: 标题日期异常 ({d}), 跳过")
            continue
        stats["articles"] += 1
        log(f"  文章 {d}: {url}")
        # 正文剥 script 防截断, 反转义实体后提取订阅链接
        body = html_lib.unescape(re.sub(r"<script\b.*?</script>", "", page, flags=re.S | re.I))
        subs = sorted(set(MIBEI_SUB_RE.findall(body)))
        if not subs:
            log("    文章内未发现 aa.mibei77.com 订阅链接")
            continue
        for up in subs:
            _collect_sub4(stats, up, session)
    return stats


# ---------------------------------------------------------------- 源5: Pawdroid/Free-servers 订阅
def fetch_source_pawdroid(session: requests.Session) -> dict:
    """抓取 Pawdroid/Free-servers 的 base64 订阅 (GitHub 每日更新)。

    国内直连 raw.githubusercontent.com 会被墙, 所以 CI (GitHub runner) 上跑最稳;
    本地抓取失败不影响其它源。内容为 base64 URI 列表, extract_uris 自动解码。
    """
    log("== 源5: Pawdroid/Free-servers 订阅 ==")
    stats = {"uris": [], "clash": [], "singbox": [], "files": 0, "failed": 0}
    text = http_get(PAWDROID_SUB, session=session)
    if not text or not text.strip():
        log("  ✗ 订阅获取失败")
        stats["failed"] = -1
        return stats
    uris = extract_uris(text)
    if not uris:
        log("  ✗ 订阅内容解析不出 URI")
        stats["failed"] = 1
        return stats
    stats["files"] = 1
    stats["uris"] = uris
    from collections import Counter
    log(f"  ✓ {len(uris)} 个节点: {dict(Counter(u.split('://')[0] for u in uris))}")
    return stats


# ---------------------------------------------------------------- 合并去重
def dedup_uris(uris: list[str]) -> list[str]:
    """两级去重: ① 整串完全相同 ② 同协议+server+port+凭据 (同一账号重复发布视为同一节点)。

    不按 host:port 去重 — 同一机场多个账号共用入口地址, 各自凭据不同, 都是有效节点。
    """
    seen, result = set(), []
    seen_ep = set()
    for u in uris:
        u = u.strip()
        if not u or u.lower() in seen:
            continue
        ep = _endpoint_key(u)
        seen.add(u.lower())
        if ep and ep in seen_ep:
            continue
        if ep:
            seen_ep.add(ep)
        result.append(u)
    return result


def _endpoint_key(uri: str) -> str | None:
    """提取 (协议, host, port, 凭据) 作为去重键; 解析不出凭据时退化为 (协议, host, port)。"""
    scheme = uri.split("://", 1)[0].lower()
    body = uri.split("://", 1)[1]
    cred = ""
    if scheme == "vmess":  # base64 JSON
        dec = b64_decode(body)
        if dec:
            try:
                j = json.loads(dec)
                return f"vmess|{j.get('add')}|{j.get('port')}|{j.get('id')}"
            except Exception:
                return None
        return None
    if scheme == "ssr":  # base64: host:port:proto:method:b64pass/?params
        dec = b64_decode(body)
        if dec and ":" in dec:
            head = dec.split("/?", 1)[0].split(":")
            if len(head) >= 6:
                return f"ssr|{head[0]}|{head[1]}|{head[5]}"
        return None
    # 其余协议: credential@host:port (ss 老格式整串 base64, wireguard userinfo=私钥)
    userinfo, _, rest = body.partition("@")
    if rest:
        cred = userinfo
        hostpart = rest
    else:  # 无 @ → 尝试整段 base64 (ss 老格式)
        dec = b64_decode(body)
        if dec:
            userinfo, _, rest = dec.partition("@")
            cred, hostpart = userinfo, rest
        else:
            hostpart = body
    m = re.match(r"\[([^\]]+)\]:(\d+)", hostpart)      # IPv6 括号写法 [2001:bc8::1]:443
    if not m:
        m = re.match(r"([0-9A-Za-z\.\-_:]+?):(\d+)", hostpart)
    if m:
        host = m.group(1).strip(".:")
        return f"{scheme}|{host}|{m.group(2)}|{cred}" if cred else f"{scheme}|{host}|{m.group(2)}"
    return None


def merge_clash(proxies: list[dict]) -> tuple[list[dict], list[str]]:
    """Clash 节点合并去重 (type+server+port+凭据), 名字冲突加后缀。返回 (节点列表, 节点名列表)。"""
    seen, names = set(), set()
    result = []
    for p in proxies:
        try:
            cred = p.get("uuid") or p.get("password") or p.get("username") or ""
            key = (str(p.get("type")), str(p.get("server")), int(p.get("port")), str(cred))
        except Exception:
            continue
        if key in seen:
            continue
        seen.add(key)
        name = str(p.get("name") or f"{key[1]}:{key[2]}")
        base, i = name, 2
        while name in names:
            name = f"{base} #{i}"
            i += 1
        names.add(name)
        p = dict(p)
        p["name"] = name
        result.append(p)
    return result, list(names)


def merge_singbox(outs: list[dict]) -> tuple[list[dict], list[str]]:
    """Sing-Box outbound 合并去重 (type+server+port+凭据)。"""
    seen, tags = set(), set()
    result = []
    for o in outs:
        server = str(o.get("server") or o.get("server_address") or "")
        port = str(o.get("server_port") or o.get("server_ports") or "")
        cred = str(o.get("uuid") or o.get("password") or o.get("private_key") or "")
        key = (str(o.get("type")), server, port, cred)
        if not server or key in seen:
            continue
        seen.add(key)
        tag = str(o.get("tag"))
        base, i = tag, 2
        while tag in tags:
            tag = f"{base} #{i}"
            i += 1
        tags.add(tag)
        o = dict(o)
        o["tag"] = tag
        result.append(o)
    return result, list(tags)


# ---------------------------------------------------------------- 输出
def build_clash_config(proxies: list[dict], names: list[str]) -> dict:
    auto = names[:AUTO_GROUP_CAP]
    return {
        "mixed-port": SUB_MIXED_PORT,
        "allow-lan": False,
        "mode": "rule",
        "log-level": "info",
        "proxies": proxies,
        "proxy-groups": [
            {"name": "PROXY", "type": "select", "proxies": ["AUTO"] + auto},
            {"name": "AUTO", "type": "url-test", "proxies": auto,
             "url": "http://www.gstatic.com/generate_204", "interval": 600},
        ],
        "rules": ["MATCH,PROXY"],
    }


def build_singbox_config(outs: list[dict], tags: list[str]) -> dict:
    auto = tags[:AUTO_GROUP_CAP]
    return {
        "outbounds": [
            {"type": "selector", "tag": "PROXY", "outbounds": ["AUTO"] + auto},
            {"type": "urltest", "tag": "AUTO", "outbounds": auto,
             "url": "http://www.gstatic.com/generate_204", "interval": 600},
        ] + outs,
        "route": {"rules": [{"action": "route", "outbound": "PROXY"}], "final": "PROXY"},
    }


def write_outputs(outdir: Path, uris: list[str], clash_proxies: list[dict],
                  clash_names: list[str], sb_outs: list[dict], sb_tags: list[str], stats: dict) -> None:
    outdir.mkdir(parents=True, exist_ok=True)

    (outdir / "nodes.txt").write_text("\n".join(uris) + "\n", encoding="utf-8")
    b64 = base64.b64encode("\n".join(uris).encode()).decode()
    (outdir / "sub_base64.txt").write_text(b64 + "\n", encoding="utf-8")

    if clash_proxies:
        cfg = build_clash_config(clash_proxies, clash_names)
        (outdir / "clash.yaml").write_text(
            yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False, width=200), encoding="utf-8")
    if sb_outs:
        (outdir / "singbox.json").write_text(
            json.dumps(build_singbox_config(sb_outs, sb_tags), ensure_ascii=False, indent=2), encoding="utf-8")

    report = {
        "updated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "total_uris": len(uris),
        "clash_nodes": len(clash_proxies),
        "singbox_outbounds": len(sb_outs),
        "sources": {k: {kk: len(vv) if isinstance(vv, list) else vv for kk, vv in v.items()}
                    for k, v in stats.items()},
    }
    (outdir / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    log(f"输出完成 → {outdir}/nodes.txt({len(uris)}) clash.yaml({len(clash_proxies)}) "
        f"singbox.json({len(sb_outs)}) report.json")


# ---------------------------------------------------------------- 主流程
def run_fetch(days: int = 5, max_articles: int = 2, outdir: str = "output",
              log_fn=None) -> dict:
    """执行一次完整抓取并写出 output/ 文件, 返回统计。可被 GUI/打包程序直接调用。

    log_fn: 逐源汇报进度 (每个源抓前/抓后各一行)。免费源很慢, 没有进度看起来像卡死,
    所以启动自动化会把它接到界面上。
    """

    def step(name, fn, *a, **k):
        if log_fn:
            log_fn(f"抓取: {name}…")
        try:
            r = fn(*a, **k)
        except Exception as e:
            if log_fn:
                log_fn(f"抓取: {name} 失败 ({type(e).__name__})")
            raise
        if log_fn:
            log_fn(f"抓取: {name} 完成")
        return r

    global TODAY
    TODAY = dt.date.today()
    session = requests.Session()
    stats = {
        "apis_github": step("GitHub 免费 API", fetch_source_apis, session),
        "freeclashnode": step("freeclashnode", fetch_source_fcn, session, max_articles, days),
        "alvin9999_wiki": step("Alvin 维基百科", fetch_source_wiki, session),
        "mibei77": step("mibei77", fetch_source_mibei, session, max_articles, days),
        "pawdroid": step("pawdroid", fetch_source_pawdroid, session),
    }

    all_uris = (stats["apis_github"]["uris"] + stats["freeclashnode"]["uris"]
                + stats["alvin9999_wiki"]["uris"] + stats["mibei77"]["uris"]
                + stats["pawdroid"]["uris"])
    all_clash = (stats["apis_github"]["clash"] + stats["freeclashnode"]["clash"]
                 + stats["mibei77"]["clash"])
    all_sb = (stats["apis_github"]["singbox"] + stats["freeclashnode"]["singbox"]
              + stats["mibei77"]["singbox"])

    uris = dedup_uris(all_uris)
    clash_proxies, clash_names = merge_clash(all_clash)
    sb_outs, sb_tags = merge_singbox(all_sb)

    write_outputs(Path(outdir), uris, clash_proxies, clash_names, sb_outs, sb_tags, stats)
    stats["_total_uris"] = len(uris)
    stats["_clash_nodes"] = len(clash_proxies)
    stats["_sb_outbounds"] = len(sb_outs)
    return stats


def main() -> int:
    ap = argparse.ArgumentParser(description="免费节点自动抓取")
    ap.add_argument("--days", type=int, default=5, help="论坛文章回溯天数 (默认5)")
    ap.add_argument("--max-articles", type=int, default=2, help="每日节点帖最多抓几篇 (默认2)")
    ap.add_argument("--outdir", default="output", help="输出目录")
    args = ap.parse_args()

    stats = run_fetch(days=args.days, max_articles=args.max_articles, outdir=args.outdir)
    if not stats.get("_total_uris") and not stats.get("_clash_nodes") and not stats.get("_sb_outbounds"):
        log("!! 所有源均未获取到节点 — 以退出码 1 结束 (便于 CI 报警)")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
