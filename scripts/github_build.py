# -*- coding: utf-8 -*-
"""GitHub 云端构建 (Actions) 小工具: 触发构建 / 看运行记录 / 等产物并下载。

用法 (在本项目根目录):
  python scripts/github_build.py status                  # 最近几次运行
  python scripts/github_build.py trigger                 # 只构建 artifact, 不发 Release
  python scripts/github_build.py trigger --tag v1.4.2    # 构建并发 prerelease 到 Release
  python scripts/github_build.py watch --out build-ci     # 等最新一次运行结束并把 zip 解到 out/
  python scripts/github_build.py download <run_id> --out build-ci

凭据 (不写进仓库): 环境变量 GITHUB_TOKEN/GH_TOKEN 优先; 否则用 `git credential fill`
读取你 Windows 凭据管理器里给 github.com 存的那把 PAT。直连出网, 失败时自动改走
本机代理 127.0.0.1:7890 (mihomo)。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

REPO = "2489742701/MyselfNet"
WORKFLOW = "build-release.yml"
API = f"https://api.github.com/repos/{REPO}"
PROXY = "http://127.0.0.1:7890"


def get_token() -> str:
    for key in ("GITHUB_TOKEN", "GH_TOKEN"):
        if os.environ.get(key):
            return os.environ[key]
    try:
        out = subprocess.run(
            ["git", "credential", "fill"],
            input="protocol=https\nhost=github.com\n\n",
            capture_output=True, text=True,
        ).stdout
        for line in out.splitlines():
            if line.startswith("password="):
                return line[len("password="):].strip()
    except Exception:
        pass
    raise SystemExit("找不到凭据: 设置 GITHUB_TOKEN, 或在凭据管理器里存 github.com 的 PAT")


def _open_req(req, timeout: float = 60):
    """直连优先; 连接类失败才改走本机代理。HTTPError (如 401/404) 直接抛出。"""
    last = None
    for proxy in ({}, {"http": PROXY, "https": PROXY}):
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler(proxy))
            return opener.open(req, timeout=timeout)
        except urllib.error.HTTPError:
            raise
        except Exception as e:      # 连接超时/拒绝 → 换代理再试
            last = e
    raise last


def api(method: str, path: str, payload=None) -> dict | list:
    req = urllib.request.Request(
        API + path, method=method,
        data=json.dumps(payload).encode() if payload is not None else None,
        headers={"Authorization": "Bearer " + get_token(),
                 "Accept": "application/vnd.github+json"})
    with _open_req(req, timeout=60) as resp:
        raw = resp.read()
        return json.loads(raw.decode()) if raw.strip() else {}   # 204/空响应 (dispatch 等)


def latest_run() -> dict:
    runs = api("GET", f"/actions/workflows/{WORKFLOW}/runs?per_page=1")
    return runs["workflow_runs"][0]


def cmd_status(args) -> int:
    runs = api("GET", f"/actions/workflows/{WORKFLOW}/runs?per_page={args.limit}")
    for r in runs["workflow_runs"]:
        print(f"{r['id']}  {r['status']}/{r['conclusion']}  "
              f"{r['created_at']}  {r['head_sha'][:7]}")
    return 0


def cmd_trigger(args) -> int:
    body = {"ref": "master", "inputs": {"tag": args.tag,
                                         "prerelease": "true" if args.prerelease else "false"}}
    api("POST", f"/actions/workflows/{WORKFLOW}/dispatches", body)
    print(f"已触发 workflow_dispatch (tag={args.tag or '(仅构建)'})")
    return 0


def _http_get_to_file(url: str, dest: Path, timeout: float = 900) -> None:
    """下载到本地: 优先 curl.exe (对重定向后的签名 URL 最稳), 其次 PowerShell。

    注意 artifact 的 archive_download_url 首次 302 跳到签名地址后**不再需要**
    Authorization —— urllib 自动跟随时会丢掉自定义头, 有的环境会因此 401,
    curl/PowerShell 的处理更稳。
    """
    # PowerShell 实测可下 (Invoke-WebRequest 对 302 签名地址处理可靠); curl 兜底。
    # 必须校验大小: 有的客户端会把错误页/空响应也当成功写下 0 字节。
    cmds = (
        ["powershell", "-NoProfile", "-Command",
         f"Invoke-WebRequest -Uri '{url}' -OutFile '{dest}' -TimeoutSec {int(timeout)}"],
        ["curl.exe", "-sL", "--fail", "--max-time", str(int(timeout)),
         url, "-o", str(dest)],
    )
    min_size = 1 << 20          # 正常包 ~96MB, 1MB 下限足够挡掉错误页
    last = None
    for cmd in cmds:
        try:
            if dest.exists():
                dest.unlink()
            r = subprocess.run(cmd, timeout=timeout + 60, capture_output=True)
            ok = (r.returncode == 0 and dest.exists()
                  and dest.stat().st_size >= min_size)
            if ok:
                return
            last = (f"rc={r.returncode} size="
                    f"{dest.stat().st_size if dest.exists() else 0} "
                    f"{r.stderr.decode(errors='ignore')[:160]}")
        except Exception as e:
            last = str(e)
    raise RuntimeError(f"下载失败: {last}")


def _download_artifact(run: dict, out_dir: Path) -> Path:
    arts = api("GET", f"/actions/runs/{run['id']}/artifacts").get("artifacts", [])
    if not arts:
        raise RuntimeError("该次运行没有 artifact")
    art = next((a for a in arts if a["name"] == "windoworld-windows-x64"), arts[0])
    out_dir.mkdir(parents=True, exist_ok=True)
    zpath = out_dir / (art["name"] + ".zip")
    _http_get_to_file(art["archive_download_url"], zpath)
    size_mb = zpath.stat().st_size / 1e6
    print(f"下载完成: {zpath} ({size_mb:.1f} MB)")
    target = out_dir / art["name"]
    with zipfile.ZipFile(zpath) as zf:
        zf.extractall(target)
    print(f"解压到: {target}")
    return target


def cmd_watch(args) -> int:
    t0 = time.time()
    while time.time() - t0 < args.timeout:
        run = latest_run()
        print(f"{int(time.time() - t0)}s: {run['status']}/{run['conclusion']} id={run['id']}",
              flush=True)
        if run["status"] == "completed":
            print("CONCLUSION:", run["conclusion"])
            if run["conclusion"] == "success":
                print(_download_artifact(run, Path(args.out)))
                return 0
            return 1
        time.sleep(30)
    print("超时")
    return 2


def cmd_download(args) -> int:
    run = api("GET", f"/actions/runs/{args.run_id}")
    print(_download_artifact(run, Path(args.out)))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="GitHub Actions 云端构建工具")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("status")
    s.add_argument("--limit", type=int, default=5)

    t = sub.add_parser("trigger")
    t.add_argument("--tag", default="")
    t.add_argument("--prerelease", action="store_true")

    w = sub.add_parser("watch")
    w.add_argument("--timeout", type=float, default=1800)
    w.add_argument("--out", default="build-ci")

    d = sub.add_parser("download")
    d.add_argument("run_id")
    d.add_argument("--out", default="build-ci")

    args = ap.parse_args(argv)
    return {"status": cmd_status, "trigger": cmd_trigger,
            "watch": cmd_watch, "download": cmd_download}[args.cmd](args)


if __name__ == "__main__":
    raise SystemExit(main())
