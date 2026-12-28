# 前端参考稿（docs/frontend-ref）

| 文件 | 说明 |
|---|---|
| `前端参考.py` | 用户给的**原始** PySide6 咖啡豆风格参考稿（含 random 测速 / 900ms `QTimer` 模拟 / 写死的假节点、假日志）。**只作视觉与布局参考，不被任何代码 import**。本项目的正式前端在 `gui_coffee.py`（同款主题/布局，数据全部接真后端）。 |
| `前段参考.html` | 用户给的**原始** HTML/CSS/JS 参考稿（同款视觉；JS 里是 mock state + `Math.random` + `setTimeout` 模拟）。同上，只作参考。 |
| `coffee_contract.html` | 由 `前段参考.html` 改成**对接前端契约**的版本：删掉全部 mock，只认 `window.WINDOWORLD_CONTRACT = { snapshot(), nodes(query, limit), command(name, payload), onEvent(cb) }`（定义见 `docs/frontend_contract.md` §7）。没有桥时只显示「未连接后端」，不显示假数据。 |

## coffee_contract.html 怎么接后端

纯浏览器打开 = 预览样貌（未连接后端）。要接真数据，在页面加载前注入：

```js
window.WINDOWORLD_CONTRACT = {
  snapshot: () => <window.WindoworldBridge.snapshot()>,   // 同 §3 的 dict
  nodes: (q, limit) => <...>,                              // §3.3
  command: (name, payload) => <...>,                       // §4 的命令名 (去掉 cmd_ 前缀)
  onEvent: (cb) => <...>                                   // §2 的事件 {type, ...}
};
```

将来接 QtWebEngine / 原生 WebView / 本地 HTTP 时，把这 4 个方法转发到 `gui_backend.Backend` 即可
（`snapshot()` / `nodes()` / `cmd_*()` / `on(事件, 回调)`），页面不需要再改。

## 想改样貌？

- 改 PySide6 桌面版：只动 `gui_coffee.py`（颜色集中在 `DEFAULT_THEME`，`apply_theme()` 统一刷）。
- 改 HTML/WebView 版：动 `coffee_contract.html` 的样式与结构，JS 只保留「读 snapshot / 转发命令 / 接事件」三件事。
