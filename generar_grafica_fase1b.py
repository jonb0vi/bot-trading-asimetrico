"""Genera resultados/grafica_fase1b.html a partir de resultados/walk_forward_equity.json."""
import json
from pathlib import Path

BASE = Path(__file__).resolve().parent / "resultados"


def make_equity_svg(series_list, w=700, h=255):
    pad_l, pad_r, pad_t, pad_b = 54, 18, 22, 30
    pw, ph = w - pad_l - pad_r, h - pad_t - pad_b
    all_vals = [p["equity"] for s in series_list for p in s["pts"]] + [300.0]
    ymin = min(all_vals) * 0.94
    ymax = max(all_vals) * 1.05

    def sx(i, n):
        return pad_l + (i / max(1, n - 1)) * pw

    def sy(v):
        return pad_t + (1 - (v - ymin) / max(1e-6, ymax - ymin)) * ph

    grid = []
    for k in range(5):
        v = ymin + k * (ymax - ymin) / 4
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
    step = max(1, len(pts0) // 6)
    idxs = list(range(0, len(pts0), step))
    if len(pts0) - 1 not in idxs:
        idxs.append(len(pts0) - 1)
    for idx in idxs:
        x = sx(idx, len(pts0))
        x_labels.append(
            f'<text x="{x:.1f}" y="{h - 8}" text-anchor="middle" font-size="10" '
            f'fill="var(--muted-foreground, var(--muted))" font-family="var(--font-mono)">{pts0[idx]["fecha"][:7]}</text>'
        )

    paths = []
    ends = []
    for s in series_list:
        pts = s["pts"]
        # Downsample slightly for crisp SVG if > 400 pts
        stride = max(1, len(pts) // 360)
        sub = pts[::stride]
        if sub[-1] != pts[-1]:
            sub.append(pts[-1])
        d = " ".join(
            ("M" if i == 0 else "L") + f'{sx(i, len(sub)):.1f},{sy(p["equity"]):.1f}'
            for i, p in enumerate(sub)
        )
        dash = f' stroke-dasharray="{s["dash"]}"' if s.get("dash") else ""
        paths.append(
            f'<path d="{d}" fill="none" stroke="{s["color"]}" stroke-width="{s["width"]}" opacity="{s["opacity"]}"{dash}/>'
        )
        ex, ey = sx(len(sub) - 1, len(sub)), sy(sub[-1]["equity"])
        ends.append(f'<circle cx="{ex:.1f}" cy="{ey:.1f}" r="3.5" fill="{s["color"]}"/>')
        ends.append(
            f'<text x="{ex - 6:.1f}" y="{ey - 7:.1f}" text-anchor="end" font-size="10.5" '
            f'font-weight="600" fill="{s["color"]}" font-family="var(--font-mono)">{sub[-1]["equity"]:.0f}€</text>'
        )

    legend = " ".join(
        f'<span class="leg-item"><span class="swatch" style="background:{s["color"]}"></span>{s["label"]}</span>'
        for s in series_list
    )
    return f"""
    <div class="chart-block">
      <div class="chart-head">
        <div>
          <div class="chart-title">Curvas de capital — 3 años OOS (dic 2023 → dic 2026, capital inicial 300 €)</div>
          <div class="chart-sub">Referencia Buy &amp; Hold en el mismo periodo: SOL −24,2 % · ETH −36,6 %.</div>
        </div>
        <div class="legend">{legend}</div>
      </div>
      <svg viewBox="0 0 {w} {h}" width="100%" height="{h}" style="display:block;max-width:{w}px">
        {''.join(grid)}
        {''.join(x_labels)}
        {''.join(paths)}
        {''.join(ends)}
      </svg>
    </div>
    """


def make_bars_svg(w=700, h=190):
    # Retornos por ventana de 6 meses (V1..V6) tomados de resumen_fase1b.md
    labels = ["V1\n12/23-06/24", "V2\n06/24-12/24", "V3\n12/24-06/25", "V4\n06/25-12/25", "V5\n12/25-06/26", "V6\n06/26-12/26"]
    prud = [24.6, -4.9, 7.4, 20.7, 25.9, -5.0]
    wf = [-6.6, -10.4, 12.1, 27.7, 19.3, -6.3]

    pad_l, pad_r, pad_t, pad_b = 46, 16, 20, 34
    pw, ph = w - pad_l - pad_r, h - pad_t - pad_b
    ymin, ymax = -16.0, 34.0

    def sy(v):
        return pad_t + (1 - (v - ymin) / (ymax - ymin)) * ph

    y0 = sy(0.0)
    grid = [f'<line x1="{pad_l}" y1="{y0:.1f}" x2="{w - pad_r}" y2="{y0:.1f}" stroke="var(--foreground)" stroke-width="1" opacity="0.45"/>']
    for v in (-10, 0, 10, 20, 30):
        y = sy(v)
        grid.append(f'<line x1="{pad_l}" y1="{y:.1f}" x2="{w - pad_r}" y2="{y:.1f}" stroke="var(--border)" stroke-dasharray="2,3" stroke-width="1"/>')
        grid.append(f'<text x="{pad_l - 8}" y="{y + 3.5:.1f}" text-anchor="end" font-size="10" fill="var(--muted-foreground, var(--muted))" font-family="var(--font-mono)">{v:+d}%</text>')

    bars = []
    grp_w = pw / len(labels)
    bw = grp_w * 0.28
    for i, lbl in enumerate(labels):
        cx = pad_l + (i + 0.5) * grp_w
        # Prudente bar (left)
        vp = prud[i]
        yp = sy(max(0, vp))
        hp = abs(sy(vp) - y0)
        bars.append(f'<rect x="{cx - bw - 2:.1f}" y="{yp:.1f}" width="{bw:.1f}" height="{max(1.5, hp):.1f}" rx="2" fill="var(--chart-1)"/>')
        ty = yp - 4 if vp >= 0 else yp + hp + 10
        bars.append(f'<text x="{cx - bw / 2 - 2:.1f}" y="{ty:.1f}" text-anchor="middle" font-size="9.5" font-weight="600" fill="var(--chart-1)" font-family="var(--font-mono)">{vp:+.1f}%</text>')
        # WF bar (right)
        vw = wf[i]
        yw = sy(max(0, vw))
        hw = abs(sy(vw) - y0)
        bars.append(f'<rect x="{cx + 2:.1f}" y="{yw:.1f}" width="{bw:.1f}" height="{max(1.5, hw):.1f}" rx="2" fill="var(--chart-2)" opacity="0.8"/>')
        tyw = yw - 4 if vw >= 0 else yw + hw + 10
        bars.append(f'<text x="{cx + bw / 2 + 2:.1f}" y="{tyw:.1f}" text-anchor="middle" font-size="9.5" fill="var(--muted-foreground, var(--muted))" font-family="var(--font-mono)">{vw:+.1f}%</text>')
        # X label
        p1, p2 = lbl.split("\n")
        bars.append(f'<text x="{cx:.1f}" y="{h - 17}" text-anchor="middle" font-size="10" font-weight="600" fill="var(--foreground)" font-family="var(--font-mono)">{p1}</text>')
        bars.append(f'<text x="{cx:.1f}" y="{h - 5}" text-anchor="middle" font-size="9" fill="var(--muted-foreground, var(--muted))" font-family="var(--font-mono)">{p2}</text>')

    return f"""
    <div class="chart-block">
      <div class="chart-head">
        <div>
          <div class="chart-title">Rendimiento por semestre OOS (6 ventanas independientes)</div>
          <div class="chart-sub">La configuración fija 4h prudente gana 4/6 semestres y en los 2 negativos pierde solo ~5 %.</div>
        </div>
        <div class="legend">
          <span class="leg-item"><span class="swatch" style="background:var(--chart-1)"></span>Fija 4h prudente (taker)</span>
          <span class="leg-item"><span class="swatch" style="background:var(--chart-2)"></span>Walk-Forward re-opt. (taker)</span>
        </div>
      </div>
      <svg viewBox="0 0 {w} {h}" width="100%" height="{h}" style="display:block;max-width:{w}px">
        {''.join(grid)}
        {''.join(bars)}
      </svg>
    </div>
    """


def main():
    data = json.loads((BASE / "walk_forward_equity.json").read_text(encoding="utf-8"))
    curvas = data["curvas"]

    eq_svg = make_equity_svg([
        {"label": "Fija 4h prudente (+83,8% · DD −16,7%)", "pts": curvas["fija_prudente_taker"]["diaria"], "color": "var(--chart-1)", "width": 2.5, "opacity": 1.0},
        {"label": "WF re-optimizado (+33,9% · DD −47,4%)", "pts": curvas["wf_estricto_taker"]["diaria"], "color": "var(--chart-2)", "width": 1.8, "opacity": 0.85},
        {"label": "Fija 1h Fase 1 (+205% · DD −44,6%, frágil)", "pts": curvas["fija_fase1_taker"]["diaria"], "color": "var(--chart-3)", "width": 1.3, "opacity": 0.55, "dash": "4,3"},
    ])
    bars_svg = make_bars_svg()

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
    <div class="kpi"><div class="kpi-lbl">Fija 4h prudente</div><div class="kpi-val pos">+83,8 %</div><div class="kpi-sub">300 € → 551 € (PF 1,97)</div></div>
    <div class="kpi"><div class="kpi-lbl">Max Drawdown (4h)</div><div class="kpi-val pos">−16,7 %</div><div class="kpi-sub">vs −47,4 % en WF</div></div>
    <div class="kpi"><div class="kpi-lbl">Sin top 3 ops (4h)</div><div class="kpi-val pos">+62,04 €</div><div class="kpi-sub">P(E[R] ≤ 0) = 3,2 %</div></div>
    <div class="kpi"><div class="kpi-lbl">Meseta 4h (taker)</div><div class="kpi-val pos">41 / 48</div><div class="kpi-sub">0 / 48 en 1h</div></div>
  </div>
  {eq_svg}
  {bars_svg}
</div>
</body>
</html>"""
    (BASE / "grafica_fase1b.html").write_text(html, encoding="utf-8")
    print("OK:", BASE / "grafica_fase1b.html")


if __name__ == "__main__":
    main()
