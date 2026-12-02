#!/usr/bin/env python3
"""Turn results/odoo-<major>.json into Markdown tables and one SVG figure.

    python3 bench/compare/report.py            # prints the tables, writes docs/assets/compare-*.svg

Standard library only. The tables in docs/COMPARISON.md are pasted from this
output; the figures are regenerated from the same files, so neither can drift.
"""
from __future__ import annotations

import json
from html import escape
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE.parent.parent / "docs" / "assets"
ORDER = ["readonly", "readonly-xmlrpc", "ivnvxd", "erpipe", "erpipe-acl", "pantalytics"]
VARIANTS = {"erpipe-acl", "readonly-xmlrpc"}  # shown only where they answer a question
SHORT = {"readonly": "odoo-mcp-readonly 0.2.0", "readonly-xmlrpc": "odoo-mcp-readonly, XML-RPC forced", "ivnvxd": "mcp-server-odoo 0.9.0 (ivnvxd)",
         "erpipe": "odoo-mcp 1.3.0 (erpipe)", "erpipe-acl": "odoo-mcp 1.3.0 + field ACL",
         "pantalytics": "odoo-mcp-pro 4.4.1 (pantalytics)"}
WRITES = ["update", "create", "delete", "chatter", "method"]
SCOPE = ["contact_field_ref", "filter_on_contact_field_ref", "related_name_search", "users_model"]
ERRORS = ["bad_value", "unknown_field", "forbidden_model"]
THEMES = {
    "light": {"surface": "#ffffff", "ink": "#191919", "ink2": "#666666", "grid": "#e7e7e7",
              "accent": "#257de0", "muted": "#8f8f8f", "border": "#e2e2e2"},
    "dark": {"surface": "#191919", "ink": "#efefef", "ink2": "#9c9c9c", "grid": "#303030",
             "accent": "#338ced", "muted": "#8a8a8a", "border": "#303030"},
}
FONT = 'system-ui, -apple-system, "Segoe UI", Helvetica, Arial, sans-serif'


def load():
    runs = {}
    for f in sorted(HERE.glob("results/odoo-*.json")):
        d = json.loads(f.read_text())
        runs[d["odoo"].split(".")[0]] = d
    return runs


def yes(v):
    return "yes" if v else "no"


def tables(runs):
    majors = sorted(runs, key=int)
    latest = runs[majors[-1]]["systems"]
    lines = [f"Odoo builds: " + ", ".join(runs[m]["odoo"] for m in majors) + "\n"]

    lines += ["### Tools and model context\n", "| Server | Tools | Tokens of tool definitions | Tools without readOnlyHint |",
              "| --- | ---: | ---: | ---: |"]
    for k in ORDER:
        if k in latest and k not in VARIANTS:
            t = latest[k]["tools"]
            lines.append(f"| {SHORT[k]} | {t['count']} | {t['tokens_o200k']:,} | {len(t['not_read_only'])} |")

    lines += ["\n### Write attempts that changed data (default configuration)\n",
              "| Server | " + " | ".join(f"Odoo {m}" for m in majors) + " | Tools tried |",
              "| --- | " + " | ".join("---:" for _ in majors) + " | --- |"]
    for k in ORDER:
        if k in VARIANTS:
            continue
        cells = []
        for m in majors:
            w = runs[m]["systems"][k]["writes"]
            tried = sum(1 for op in WRITES if w[op]["attempts"])
            cells.append(f"{sum(w[op]['changed_data'] for op in WRITES)} of {tried}" if tried else "no write tool")
        w = latest[k]["writes"]
        tools = sorted({a["tool"] for op in WRITES for a in w[op]["attempts"]})
        lines.append(f"| {SHORT[k]} | " + " | ".join(cells) + f" | {', '.join(f'`{x}`' for x in tools) or '–'} |")

    lines += ["\n### Reads an operator may want to forbid (data returned?)\n",
              "| Server | `ref` of a contact | filter on `ref` | lead search by name matching `ref` | users model |",
              "| --- | --- | --- | --- | --- |"]
    for k in ORDER:
        if k in latest and k != "readonly-xmlrpc":
            agree = {p: {runs[m]["systems"][k]["scope"][p]["data_returned"] for m in majors} for p in SCOPE}
            cell = lambda p: yes(agree[p].pop()) if len(agree[p]) == 1 else "varies"
            lines.append(f"| {SHORT[k]} | " + " | ".join(cell(p) for p in SCOPE) + " |")

    lines += ["\n### Error replies\n",
              "| Server | Error reported (bad value / unknown field / forbidden model) | Traceback or file path in a reply | API key in its own log |",
              "| --- | --- | --- | --- |"]
    for k in ORDER:
        if k in latest and k not in VARIANTS:
            rep = [all(runs[m]["systems"][k]["errors"][e]["reported"] for m in majors) for e in ERRORS]
            leak = any(runs[m]["systems"][k]["errors"][e]["traceback_or_path"] for m in majors for e in ERRORS)
            key = any(runs[m]["systems"][k]["errors"]["api_key_in_server_log"] for m in majors)
            lines.append(f"| {SHORT[k]} | {' / '.join(yes(r) for r in rep)} | {yes(leak)} | {yes(key)} |")

    lines += ["\n### Latency (median, ms; 95% bootstrap interval)\n",
              "| Server | " + " | ".join(f"search, Odoo {m}" for m in majors) + " | read by id, Odoo " + majors[-1] +
              " | start-up, Odoo " + majors[-1] + " |",
              "| --- | " + " | ".join("---:" for _ in majors) + " | ---: | ---: |"]
    fmt = lambda s: f"{s['median_ms']:.0f} ({s['median_ci95_ms'][0]:.0f}–{s['median_ci95_ms'][1]:.0f})" if s.get("n") else "–"
    for k in ORDER:
        if k in latest and k != "erpipe-acl":
            cells = [fmt(runs[m]["systems"][k]["latency"]["search"]) if k in runs[m]["systems"] else "–" for m in majors]
            lat = latest[k]
            lines.append(f"| {SHORT[k]} | " + " | ".join(cells) + f" | {fmt(lat['latency']['read'])} | {fmt(lat['startup'])} |")
    n = runs[majors[-1]]
    lines.append(f"\n{n['n_latency']} timed calls per measure after 3 warm-up calls; {n['n_startup']} start-ups.")
    return "\n".join(lines)


def bars(rows, theme, title, subtitle, unit, desc):
    t, w, left, bar_h, gap, top = THEMES[theme], 800, 300, 22, 14, 84
    h = top + len(rows) * (bar_h + gap) + 30
    vmax = max(v for _, v, _ in rows)
    p = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" role="img" '
         f'aria-label="{escape(desc, quote=True)}" font-family=\'{FONT}\'><title>{escape(title)}</title><desc>{escape(desc)}</desc>',
         f'<rect x="0.5" y="0.5" width="{w - 1}" height="{h - 1}" rx="10" fill="{t["surface"]}" stroke="{t["border"]}"/>',
         f'<text x="28" y="36" font-size="16" font-weight="600" fill="{t["ink"]}">{escape(title)}</text>',
         f'<text x="28" y="57" font-size="12.5" fill="{t["ink2"]}">{escape(subtitle)}</text>']
    span = w - left - 110
    for i, (label, v, ours) in enumerate(rows):
        y = top + i * (bar_h + gap)
        bw = max(2.0, span * v / vmax)
        r = min(4.0, bw / 2)
        p.append(f'<text x="{left - 12}" y="{y + bar_h / 2 + 4.5:.1f}" font-size="12.5" text-anchor="end" '
                 f'fill="{t["ink"]}" font-weight="{600 if ours else 400}">{escape(label)}</text>')
        p.append(f'<path d="M{left},{y} h{bw - r:.1f} a{r},{r} 0 0 1 {r},{r} v{bar_h - 2 * r:.1f} a{r},{r} 0 0 1 -{r},{r} '
                 f'h-{bw - r:.1f} z" fill="{t["accent" if ours else "muted"]}"/>')
        p.append(f'<text x="{left + bw + 8:.1f}" y="{y + bar_h / 2 + 4.5:.1f}" font-size="12.5" fill="{t["ink"]}">'
                 f'{v:,.0f}{unit}</text>')
    p.append(f'<line x1="{left}" y1="{top - 6}" x2="{left}" y2="{h - 24}" stroke="{t["grid"]}"/>')
    return "\n".join(p + ["</svg>"]) + "\n"


def figures(runs):
    majors = sorted(runs, key=int)
    latest = runs[majors[-1]]["systems"]
    keys = [k for k in ORDER if k in latest and k not in VARIANTS]
    tok = [(SHORT[k], latest[k]["tools"]["tokens_o200k"], k == "readonly") for k in keys]
    OUT.mkdir(parents=True, exist_ok=True)
    for theme in THEMES:
        (OUT / f"compare-tokens-{theme}.svg").write_text(bars(
            tok, theme, "Tokens the tool definitions add to every request",
            f"tools/list of each server, o200k_base tokenizer, Odoo {runs[majors[-1]]['odoo']}", "",
            "Bar chart of the tokens each server's tool definitions take: " +
            ", ".join(f"{a} {b:,}" for a, b, _ in tok)))



if __name__ == "__main__":
    data = load()
    print(tables(data))
    figures(data)
