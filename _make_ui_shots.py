# -*- coding: utf-8 -*-
"""UI 版真实界面截图证据生成器 (手动运行, 不是 pytest 用例)。

做的事: 在**真实 Qt 平台**打开窗口 (可用 --offscreen 强制离屏), 用 FakeCore
顶替网络层, 真实点击按钮走一遍:
    首次「测速选最优」 → 截图 → 翻转网络 → 「⟳ 重新测速」 → 截图
    → 搜索框输入 → 截图 → 切到日志页 → 截图
每张图同时记录当时的控件读数 (顶部线路/统计/★), 写成 summary.json,
用来对照"重新测速完成后界面是否还是旧的"。

不碰真实 runtime/ 、不联网、不启真核心 —— 所有状态都在 tests/shots/_run 下。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

RUN = ROOT / "tests" / "shots" / "_run"
SHOTS = ROOT / "tests" / "shots"


def _remap_modules() -> list:
    """把各模块里指向项目目录的 Path 常量改写到隔离目录 (含 from-import 副本)。"""
    import proxy_common as pc
    import proxy_test as pt
    import smart_tools
    import auto_tasks
    mods = [pc, pt, smart_tools, auto_tasks]
    try:
        import windoworld_gui as gui
        mods.append(gui)
    except Exception:
        pass
    for m in mods:
        for name, val in list(vars(m).items()):
            if name.startswith("__") or not isinstance(val, Path):
                continue
            try:
                rel = val.resolve().relative_to(ROOT.resolve())
            except Exception:
                continue
            setattr(m, name, RUN / rel)
    (RUN / "runtime").mkdir(parents=True, exist_ok=True)
    (RUN / "output").mkdir(parents=True, exist_ok=True)
    return mods


def _readout(w) -> dict:
    rows = []
    for i in range(w.tree.topLevelItemCount()):
        it = w.tree.topLevelItem(i)
        rows.append([it.text(0), it.text(1), it.text(2), it.text(3)])
    return {
        "lbl_core": w.lbl_core.text(),
        "lbl_route": w.lbl_route.text(),
        "lbl_google": w.lbl_google.text(),
        "lbl_stats": w.lbl_stats.text(),
        "btn_test": w.btn_test.text(),
        "rows": rows,
        "log_tail": w.txt_log.toPlainText()[-600:],
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--offscreen", action="store_true", help="强制离屏平台")
    args = ap.parse_args()

    if args.offscreen:
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
    else:
        os.environ.pop("QT_QPA_PLATFORM", None)

    _remap_modules()

    import proxy_common as pc
    pc._secret_cache = ""
    pc._state_backup = {}
    pc._log_sink = None
    try:
        import windoworld_gui as gui
        if hasattr(gui.App, "_results_cache"):
            delattr(gui.App, "_results_cache")
    except Exception:
        pass

    from fake_mihomo import FakeCore
    fc = FakeCore()
    import requests
    requests.get = fc.handle_get
    requests.put = fc.handle_put

    from PySide6.QtWidgets import QApplication
    qapp = QApplication.instance() or QApplication([])

    import windoworld_gui as gui
    qapp.setStyleSheet(gui.QSS)          # 与 main() 一致的真实主题
    w = gui.App(auto=False)
    w.resize(1040, 760)
    w.show()

    def pump(cond, timeout: float = 25.0) -> bool:
        t0 = time.time()
        while time.time() - t0 < timeout:
            qapp.processEvents()
            if cond():
                return True
            time.sleep(0.02)
        qapp.processEvents()
        return bool(cond())

    def shot(name: str) -> None:
        img = w.grab()
        out = SHOTS / name
        img.save(str(out))
        print(f"[shot] {out}")

    # ---- 准备 3 个假节点
    nodes = [{"name": f"节点{i}", "type": "socks5", "server": "127.0.0.1",
              "port": 10080 + i, "username": "u", "password": f"p{i}"} for i in range(3)]
    pc.CLASH_FILE.write_text(yaml.safe_dump({"proxies": nodes}, allow_unicode=True),
                             encoding="utf-8")
    pc.write_config(pc.load_proxies(), "节点0")
    fc.boot()

    def standard():
        fc.set_delays({"节点0": (150, None), "节点1": (300, 400), "节点2": (500, 600)})
        fc.set_speed({"节点1": 4, "节点2": 1})

    def flipped():
        fc.set_delays({"节点0": (150, None), "节点1": (300, None), "节点2": (450, 500)})
        fc.set_speed({"节点1": 4, "节点2": 2})

    report = {}

    # ---- 1) 首次测速
    standard()
    w.btn_test.click()
    ok1 = pump(lambda: not w._test_running and w._ops == 0)
    pump(lambda: "测速完成" in w.lbl_test.text())
    time.sleep(0.3)
    qapp.processEvents()
    w.tabs.setCurrentIndex(1)            # 切到「手动选线路」: 这里才看得到 ★ 和延迟列
    qapp.processEvents()
    shot("01_after_first_speedtest.png")
    report["after_first_speedtest"] = _readout(w)
    report["after_first_speedtest"]["ok"] = ok1

    # ---- 2) 翻转网络后「重新测速」
    flipped()
    retest = None
    from PySide6.QtWidgets import QPushButton
    for b in w.findChildren(QPushButton):
        if "重新测速" in b.text():
            retest = b
            break
    assert retest is not None
    retest.click()
    ok2 = pump(lambda: not w._test_running and w._ops == 0)
    pump(lambda: "测速完成" in w.lbl_test.text())
    time.sleep(0.3)
    qapp.processEvents()
    shot("02_after_retest_flipped_network.png")
    report["after_retest_flipped_network"] = _readout(w)
    report["after_retest_flipped_network"]["ok"] = ok2

    # ---- 3) 搜索
    w.ent_search.setText("节")
    time.sleep(0.4)
    qapp.processEvents()
    shot("03_search_debounce.png")
    report["search"] = {"text": w.ent_search.text(), "count_label": w.lbl_count.text()}

    # ---- 4) 日志页
    w.tabs.setCurrentIndex(2)
    qapp.processEvents()
    shot("04_log_page.png")

    # ---- 结论
    first = report["after_first_speedtest"]["lbl_route"]
    second = report["after_retest_flipped_network"]["lbl_route"]
    stars2 = [r[3] for r in report["after_retest_flipped_network"]["rows"] if r[3].startswith("★")]
    print("\n===== 控件读数 =====")
    print("首轮顶部:", first)
    print("重测顶部:", second)
    print("重测★:", stars2)
    verdict = ("节点2" in second) and stars2 == ["★ 节点2"]
    print("判定: 重新测速后界面是否立刻反映本轮 =", "PASS" if verdict else "FAIL")
    report["verdict"] = {"retest_reflects_new_round": bool(verdict)}

    (SHOTS / "summary.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[summary] {SHOTS / 'summary.json'}")

    w._closing.set()
    return 0 if verdict else 1


if __name__ == "__main__":
    raise SystemExit(main())
