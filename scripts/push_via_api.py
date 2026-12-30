# -*- coding: utf-8 -*-
"""一次性: github.com 的 git 端口不可达时, 走 Contents API 把改动文件提交上去。"""
import base64
import json
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent   # 脚本在 scripts/ 下, 仓库根是其上一级
REPO = "2489742701/MyselfNet"
API = f"https://api.github.com/repos/{REPO}"
#: 用法: python scripts/push_via_api.py [文件...]   (不带参数则推下面这组)
FILES = sys.argv[1:] or [
    "gui_coffee.py",
    "gui_backend.py",
    "gui_presenter.py",
    "tests/test_gui_coffee.py",
]
MSG = ("feat(ui/backend): Google 明确不可达自动换线(非手动选线) + 列表逐行 G 可达标 "
       "+ 二级菜单居中 + 滚动条美化; ci: Nuitka 去掉 --noinclude-pyi-files")


def token() -> str:
    out = subprocess.run(["git", "credential", "fill"],
                         input="protocol=https\nhost=github.com\n\n",
                         capture_output=True, text=True).stdout
    for line in out.splitlines():
        if line.startswith("password="):
            return line[len("password="):].strip()
    raise SystemExit("no credential")


def req(method, url, payload=None, tok=None):
    r = urllib.request.Request(
        url, method=method,
        data=json.dumps(payload).encode() if payload is not None else None,
        headers={"Authorization": "Bearer " + (tok or token()),
                 "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(r, timeout=60) as resp:
        return json.loads(resp.read().decode())


def main() -> int:
    tok = token()
    ok = True
    for path in FILES:
        local = (ROOT / path).read_bytes()
        info = req("GET", f"{API}/contents/{path}?ref=master", tok=tok)
        remote_sha = info["sha"]
        cur = base64.b64decode(info["content"])
        if cur == local:
            print(f"[skip] {path}: 远端已与本地一致")
            continue
        payload = {"message": MSG, "content": base64.b64encode(local).decode(),
                   "sha": remote_sha, "branch": "master"}
        res = req("PUT", f"{API}/contents/{path}", payload, tok=tok)
        print(f"[pushed] {path} -> commit {res['commit']['sha'][:7]}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
