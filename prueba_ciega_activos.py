"""
Prueba ciega independiente — Configuración 4h «prudente» congelada sobre activos NO vistos.

Reglas congeladas de la Fase 1B (sin tocar ni un parámetro):
- Temporalidad: 4h
- Entrada: Donchian 20 + volumen >= 1,5x media 20 + ATR14 >= media ATR 100
- Filtro macro: EMA 200 diaria (día anterior cerrado, sin look-ahead)
- Salida: stop inicial 2,0x ATR, trailing 3,5x ATR, sin take-profit
- Riesgo: 300 USDT, 2 % por operación, tope x5, kill-switch -6 % diario, tope 1 pos/dirección
- Costes: taker 0,05 %/lado + slippage 0,05 %/lado + funding real Binance

Activos nuevos (no usados en Fase 1 ni Fase 1B): BTCUSDT, BNBUSDT, LINKUSDT, AVAXUSDT.
Periodo de evaluación: 2023-12-14 -> 2026-12-14 (3 años exactos, con 1 año previo de calentamiento).
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from backtest import (
    DATOS,
    RESULTADOS,
    Config,
    Costes,
    Riesgo,
    calcular_senales,
    cargar_filtros,
    cargar_funding,
    cargar_velas,
    metricas,
    simular,
)
from descargar_datos import Binance, limpiar_funding, limpiar_velas

NUEVOS = ["BTCUSDT", "BNBUSDT", "LINKUSDT", "AVAXUSDT"]
CFG_PRUDENTE = Config(
    timeframe="4h",
    donchian=20,
    atr_stop=2.0,
    atr_trail=3.5,
    sesion=False,
    ema_diaria=200,
)
RIESGO_PRUDENTE = Riesgo(capital_inicial=300.0, riesgo_pct=0.02, apalancamiento_max=5.0,
                         kill_switch_pct=0.06, max_pos_misma_dir=1)


def descargar_nuevos() -> dict:
    meta = json.loads((DATOS / "metadata.json").read_text(encoding="utf-8"))
    inicio, fin = meta["inicio_ms"], meta["fin_ms"]
    filtros = cargar_filtros()
    cli = Binance()

    faltan_filtros = [s for s in NUEVOS if s not in filtros]
    if faltan_filtros:
        filtros.update(cli.filtros(faltan_filtros))
        (DATOS / "exchange_info.json").write_text(json.dumps(filtros, indent=2), encoding="utf-8")

    for s in NUEVOS:
        for iv in ("4h", "1d"):
            ruta = DATOS / f"{s}_{iv}.csv"
            if ruta.exists():
                continue
            print(f"  descargando {s} {iv} ...", end=" ", flush=True)
            df, inf = limpiar_velas(cli.klines(s, iv, inicio, fin), iv, inicio, fin)
            df.to_csv(ruta, index=False)
            print(f"{inf['velas_limpias']} velas ({inf['cobertura_pct']}%)")
        ruta_f = DATOS / f"{s}_funding.csv"
        if not ruta_f.exists():
            print(f"  descargando {s} funding ...", end=" ", flush=True)
            df, inf = limpiar_funding(cli.funding(s, inicio, fin), inicio, fin)
            df.to_csv(ruta_f, index=False)
            print(f"{inf['registros']} registros")
    return filtros


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    filtros = descargar_nuevos()

    ini_oos = pd.Timestamp("2023-12-14", tz="UTC")
    fin_oos = pd.Timestamp("2026-12-14", tz="UTC")

    velas_4h = {s: cargar_velas(s, "4h") for s in NUEVOS}
    velas_1d = {s: cargar_velas(s, "1d") for s in NUEVOS}
    funding = {s: cargar_funding(s) for s in NUEVOS}
    senales = {s: calcular_senales(velas_4h[s], CFG_PRUDENTE, diario=velas_1d[s]) for s in NUEVOS}

    # Evaluar cada activo individualmente (300 €) y la cartera conjunta de los 4 nuevos (300 €)
    filas = []
    for s in NUEVOS:
        df = senales[s]
        df_oos = df[(df.index >= ini_oos) & (df.index < fin_oos)]
        bh = 100.0 * (df_oos["close"].iloc[-1] / df_oos["close"].iloc[0] - 1.0)
        res = simular({s: df_oos}, CFG_PRUDENTE, costes=Costes(), riesgo=RIESGO_PRUDENTE,
                      funding={s: funding[s]}, filtros=filtros)
        m = metricas(res)
        filas.append((s, bh, m))

    # Cartera conjunta de los 4 activos nuevos (tope 1 posición por dirección)
    comun = senales[NUEVOS[0]].index
    for s in NUEVOS[1:]:
        comun = comun.intersection(senales[s].index)
    comun = comun[(comun >= ini_oos) & (comun < fin_oos)]
    frames_4 = {s: senales[s].loc[comun] for s in NUEVOS}
    res_4 = simular(frames_4, CFG_PRUDENTE, costes=Costes(), riesgo=RIESGO_PRUDENTE,
                    funding=funding, filtros=filtros)
    m_4 = metricas(res_4)

    # También cartera de 4 activos con tope 2 por dirección (diagnóstico)
    riesgo_2 = Riesgo(capital_inicial=300.0, riesgo_pct=0.02, apalancamiento_max=5.0,
                      kill_switch_pct=0.06, max_pos_misma_dir=2)
    res_4_t2 = simular(frames_4, CFG_PRUDENTE, costes=Costes(), riesgo=riesgo_2,
                       funding=funding, filtros=filtros)
    m_4_t2 = metricas(res_4_t2)

    lines = [
        "# Prueba ciega independiente — Configuración 4h «prudente» congelada",
        "",
        f"- **Configuración congelada (sin tocar ni un parámetro):** `{CFG_PRUDENTE.etiqueta()} · tope 1`",
        "- **Activos NO vistos en Fase 1/1B:** BTCUSDT, BNBUSDT, LINKUSDT, AVAXUSDT (Binance Futures USDT-M, 2023-12-14 → 2026-12-14, 3 años exactos).",
        "- **Costes reales:** taker 0,05 %/lado + slippage 0,05 %/lado + funding histórico real.",
        "",
        "## Resultados por activo individual (300 € cada uno)",
        "",
        "| Activo | Buy & Hold 3a | Capital fin € | Neto % | Max DD % | Ops | Win rate | PF | E[R] | SQN | P(E[R]≤0) | Neto sin top 2 € |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    positivos = 0
    for s, bh, m in filas:
        if m["neto_eur"] > 0:
            positivos += 1
        lines.append(
            f"| {s} | {bh:+.1f} % | {m['capital_final']:.2f} | {m['neto_pct']:+.1f} % | {m['max_dd_pct']:.1f} % | "
            f"{m['n_trades']} | {m['win_rate']:.1f} % | {m['profit_factor']:.2f} | {m['esperanza_R']:.3f} | "
            f"{m['sqn']:.2f} | {100 * m['p_bootstrap_ER_no_positiva']:.1f} % | {m['neto_sin_top2']:+.2f} |"
        )

    lines += [
        "",
        "## Cartera conjunta de los 4 activos nuevos (300 € totales)",
        "",
        "| Variante | Capital fin € | Neto % | Max DD % | Ops | Win rate | PF | E[R] | SQN | P(E[R]≤0) | Neto sin top 2 € |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        f"| 4 nuevos · tope 1 dir | {m_4['capital_final']:.2f} | {m_4['neto_pct']:+.1f} % | {m_4['max_dd_pct']:.1f} % | "
        f"{m_4['n_trades']} | {m_4['win_rate']:.1f} % | {m_4['profit_factor']:.2f} | {m_4['esperanza_R']:.3f} | "
        f"{m_4['sqn']:.2f} | {100 * m_4['p_bootstrap_ER_no_positiva']:.1f} % | {m_4['neto_sin_top2']:+.2f} |",
        f"| 4 nuevos · tope 2 dir (diag.) | {m_4_t2['capital_final']:.2f} | {m_4_t2['neto_pct']:+.1f} % | {m_4_t2['max_dd_pct']:.1f} % | "
        f"{m_4_t2['n_trades']} | {m_4_t2['win_rate']:.1f} % | {m_4_t2['profit_factor']:.2f} | {m_4_t2['esperanza_R']:.3f} | "
        f"{m_4_t2['sqn']:.2f} | {100 * m_4_t2['p_bootstrap_ER_no_positiva']:.1f} % | {m_4_t2['neto_sin_top2']:+.2f} |",
        "",
        f"Activos individuales en positivo: **{positivos} de {len(NUEVOS)}**.",
    ]

    (RESULTADOS / "resumen_prueba_ciega.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
