"""Автономный HTML-снимок мира. Не обращается к серверу и не меняет игру."""

import json
from html import escape
from pathlib import Path


def render(snapshot: dict, proposals_url=None) -> str:
    """Сохраните результат как HTML в UTF-8. Все строки модели считаются данными."""
    data = json.dumps(snapshot, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    # В том числе исключаем преждевременное закрытие тега script из текста модели.
    link = (f'<a class="review" href="{escape(proposals_url, quote=True)}">Предложения Qwen</a>'
            if proposals_url else "")
    assets = Path(__file__)
    return (_PAGE.replace("/*STYLES*/", assets.with_suffix(".css").read_text(encoding="utf-8"))
            .replace("/*SCRIPT*/", assets.with_suffix(".js").read_text(encoding="utf-8"))
            .replace("<!--review-->", link)
            .replace("__SNAPSHOT__", data.replace("<", r"\u003c")))


_PAGE = r"""<!doctype html>
<html lang="ru"><head>
<meta charset="utf-8">
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 42 42'%3E%3Crect width='42' height='42' rx='11' fill='%23115d50'/%3E%3Cpath d='M16 12h10L29 34H13Z' fill='white'/%3E%3Cpath d='M15 22l12-5v5L15 27ZM15 10l6-6 6 6' fill='%23ffb464'/%3E%3C/svg%3E">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; script-src 'unsafe-inline'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>Летопись мира</title>
<style>
*{box-sizing:border-box}
body{margin:0 auto;padding:32px clamp(14px,4vw,70px) 0;max-width:1530px;background:#f5f6f3;
  color:#203537;font:15px/1.48 "Segoe UI",Arial,sans-serif;overflow-wrap:anywhere}
header{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}
h1{font:normal clamp(28px,3vw,42px)/1.2 Georgia,serif;margin:0}
.review{color:#086956;font-weight:600;text-underline-offset:3px}
/*STYLES*/
</style>
</head><body>
<header><h1 id="title"></h1><!--review--></header>
<main id="graphs"></main>
<script id="snapshot" type="application/json">__SNAPSHOT__</script>
<script>
/*SCRIPT*/
const snapshot = JSON.parse(document.getElementById("snapshot").textContent);
document.title = document.getElementById("title").textContent = snapshot.title;
renderWorld(document.getElementById("graphs"), snapshot);
</script></body></html>"""
