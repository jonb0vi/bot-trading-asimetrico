"""Genera resultados/grafica_equity.html a partir de resultados/equity_curves.json."""
import json
from pathlib import Path

BASE = Path(__file__).resolve().parent / "resultados"


def make_svg(series_list, title, subtitle, w=700, h=225):
    pad_l, pad_r, pad_t, pad_b = 52, 16, 22, 28
    pw, ph = w - pad_l - pad_r, h - pad_t - pad_b
    all_vals = [p["equity"] for s in series_list for p in s["pts"]] + [300.0]
    ymin = min(all_vals) * 0.96
    ymax = max(all_vals) * 1.04

    def sx(i, n):
        return pad_l + (i / max(1, n - 1)) * pw

    def sy(v):
        return pad_t + (1 - (v - ymin) / max(1e-6, ymax - ymin)) * ph

    ticks = 5
    grid = []
    for k in range(ticks):
        v = ymin + k * (ymax - ymin) / (ticks - 1)
        y = sy(v)
        grid.append(
            f'<line x1="{pad_l}" y1="{y:.1f}" x2="{w - pad_r}" y2="{y:.1f}" '
            f'stroke="var(--border)" stroke-dasharray="2,3" stroke-width="1"/>'
        )
        grid.append(
            f'<text x="{pad_l - 8}" y="{y + 4:.1f}" text-anchor="end" font-size="10" '
            f'fill="var(--muted-foreground, var(--muted))" font-family="var(--font-mono)">{v:.0f}€</text>'
        )

    y300 = sy(300.0)
    grid.append(
        f'<line x1="{pad_l}" y1="{y300:.1f}" x2="{w - pad_r}" y2="{y300:.1f}" '
        f'stroke="var(--muted-foreground, var(--muted))" stroke-dasharray="5,4" stroke-width="1.2" opacity="0.7"/>'
    )

    pts0 = series_list[0]["pts"]
    x_labels = []
    step = max(1, len(pts0) // 5)
    idxs = list(range(0, len(pts0), step))
    if len(pts0) - 1 not in idxs:
        idxs.append(len(pts0) - 1)
    for idx in idxs:
        x = sx(idx, len(pts0))
        x_labels.append(
            f'<text x="{x:.1f}" y="{h - 8}" text-anchor="middle" font-size="10" '
            f'fill="var(--muted-foreground, var(--muted))" font-family="var(--font-mono)">{pts0[idx]["fecha"][2:]}</text>'
        )

    paths = []
    annotations = []
    for s in series_list:
        pts = s["pts"]
        d = " ".join(
            ("M" if i == 0 else "L") + f'{sx(i, len(pts)):.1f},{sy(p["equity"]):.1f}'
            for i, p in enumerate(pts)
        )
        paths.append(
            f'<path d="{d}" fill="none" stroke="{s["color"]}" stroke-width="{s["width"]}" opacity="{s["opacity"]}"/>'
        )
        if s.get("annotate_peak"):
            peak_i = max(range(len(pts)), key=lambda i: pts[i]["equity"])
            pk = pts[peak_i]
            px, py = sx(peak_i, len(pts)), sy(pk["equity"])
            annotations.append(f'<circle cx="{px:.1f}" cy="{py:.1f}" r="4" fill="{s["color"]}"/>')
            annotations.append(
                f'<text x="{min(px + 8, w - 130):.1f}" y="{max(py - 6, pad_t + 12):.1f}" font-size="10.5" '
                f'font-weight="600" fill="var(--foreground)" font-family="var(--font-mono)">'
                f'Pico {pk["equity"]:.0f}€ ({pk["fecha"][5:]})</text>'
            )
            end_p = pts[-1]
            ex, ey = sx(len(pts) - 1, len(pts)), sy(end_p["equity"])
            annotations.append(f'<circle cx="{ex:.1f}" cy="{ey:.1f}" r="3.5" fill="{s["color"]}"/>')
            annotations.append(
                f'<text x="{ex - 6:.1f}" y="{ey - 8:.1f}" text-anchor="end" font-size="10.5" '
                f'font-weight="600" fill="{s["color"]}" font-family="var(--font-mono)">'
                f'Fin {end_p["equity"]:.0f}€</text>'
            )

    legend = " ".join(
        f'<span class="leg-item"><span class="swatch" style="background:{s["color"]}"></span>{s["label"]}</span>'
        for s in series_list
    )
    return f"""
    <div class="chart-block">
      <div class="chart-head">
        <div><div class="chart-title">{title}</div><div class="chart-sub">{subtitle}</div></div>
        <div class="legend">{legend}</div>
      </div>
      <svg viewBox="0 0 {w} {h}" width="100%" height="{h}" style="display:block;max-width:{w}px">
        {''.join(grid)}
        {''.join(x_labels)}
        {''.join(paths)}
        {''.join(annotations)}
      </svg>
    </div>
    """


def main():
    data = json.loads((BASE / "equity_curves.json").read_text(encoding="utf-8"))
    cfgs = data["configuraciones"]

    oos_svg = make_svg(
        [
            {"label": "#1 Donchian 40 (elegida, +21,2%)", "pts": cfgs[0]["oos"]["diaria"], "color": "var(--chart-1)", "width": 2.4, "opacity": 1.0, "annotate_peak": True},
            {"label": "#2 Donchian 20 (+29,8%)", "pts": cfgs[1]["oos"]["diaria"], "color": "var(--chart-2)", "width": 1.6, "opacity": 0.8},
            {"label": "#3 Stop 1.5× (+41,5%)", "pts": cfgs[2]["oos"]["diaria"], "color": "var(--chart-3)", "width": 1.4, "opacity": 0.7},
        ],
        "Out-of-Sample (últimos 4 meses: ago–dic 2026)",
        "Arranca en 300 €. El pico de agosto (SOL+ETH largos simultáneos) explica todo el beneficio; luego cae −44,5 %.",
    )

    is_svg = make_svg(
        [
            {"label": "#1 Donchian 40 (+15,6%)", "pts": cfgs[0]["is"]["diaria"], "color": "var(--chart-1)", "width": 2.2, "opacity": 1.0, "annotate_peak": True},
            {"label": "#2 Donchian 20 (+21,5%)", "pts": cfgs[1]["is"]["diaria"], "color": "var(--chart-2)", "width": 1.5, "opacity": 0.75},
            {"label": "#3 Stop 1.5× (−16,9%)", "pts": cfgs[2]["is"]["diaria"], "color": "var(--chart-3)", "width": 1.4, "opacity": 0.65},
        ],
        "In-Sample (primeros 8 meses: dic 2025–ago 2026)",
        "Arranca en 300 €. Solo 3 de 108 combinaciones acabaron en positivo en IS (mediana −55,9 %).",
    )

    html = f"""<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="utf-8">
<style>
  body {{ font-family: var(--font-sans); color: var(--foreground); margin: 0; padding: 0; }}
  .wrap {{ display: flex; flex-direction: column; gap: 14px; }}
  .kpis {{ display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 10px; }}
  .kpi {{ background: var(--card); border: 1px solid var(--border); border-radius: var(--radius); padding: 10px 12px; }}
  .kpi-lbl {{ font-size: 11px; color: var(--muted-foreground, var(--muted)); margin-bottom: 4px; }}
  .kpi-val {{ font-size: 17px; font-weight: 700; font-family: var(--font-mono); }}
  .kpi-sub {{ font-size: 10.5px; color: var(--muted-foreground, var(--muted)); margin-top: 2px; }}
  .pos {{ color: var(--success); }}
  .neg {{ color: var(--destructive); }}
  .warn {{ color: var(--warning); }}
  .chart-block {{ background: var(--card); border: 1px solid var(--border); border-radius: var(--radius); padding: 14px 16px; }}
  .chart-head {{ display: flex; justify-content: space-between; align-items: flex-start; gap: 10px; flex-wrap: wrap; margin-bottom: 8px; }}
  .chart-title {{ font-size: 13.5px; font-weight: 600; }}
  .chart-sub {{ font-size: 11px; color: var(--muted-foreground, var(--muted)); margin-top: 2px; }}
  .legend {{ display: flex; gap: 10px; flex-wrap: wrap; font-size: 11px; align-items: center; }}
  .leg-item {{ display: inline-flex; align-items: center; gap: 5px; }}
  .swatch {{ width: 10px; height: 3px; border-radius: 2px; display: inline-block; }}
</style>
</head>
<body>
<div class="wrap">
  <div class="kpis">
    <div class="kpi"><div class="kpi-lbl">OOS Neto (#1)</div><div class="kpi-val pos">+63,56 €</div><div class="kpi-sub">+21,2 % sobre 300 €</div></div>
    <div class="kpi"><div class="kpi-lbl">Sin top 2 ops</div><div class="kpi-val neg">−219,41 €</div><div class="kpi-sub">Depende de ago 2026</div></div>
    <div class="kpi"><div class="kpi-lbl">Max Drawdown OOS</div><div class="kpi-val neg">−44,5 %</div><div class="kpi-sub">De 614 € a 364 €</div></div>
    <div class="kpi"><div class="kpi-lbl">P(E[R] ≤ 0)</div><div class="kpi-val warn">26,5 %</div><div class="kpi-sub">Bootstrap 5.000×</div></div>
  </div>
  {oos_svg}
  {is_svg}
</div>
</body>
</html>"""
    (BASE / "grafica_equity.html").write_text(html, encoding="utf-8")
    print("OK:", BASE / "grafica_equity.html")


if __name__ == "__main__":
    main()
