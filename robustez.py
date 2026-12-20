"""
Robustez de la configuración 4h «prudente» congelada: costes ampliados y mercado aleatorio.

Criterios fijados ANTES de ver resultados (no tocarlos después):
- Costes: aguanta si con comisión y slippage x2 sigue con beneficio neto > 0 y PF > 1.
- Azar: pasa si menos del 5 % de los mercados aleatorios iguala o supera su t (p < 0,05).

Mercado aleatorio: se toman las velas reales y a cada una se le invierte el signo a cara o cruz
(una vela que subía 1 % pasa a bajar 1 %, con máximo y mínimo intercambiados). Se conservan la
volatilidad, el volumen y la correlación entre activos (misma moneda para todos en cada vela), pero
desaparece cualquier tendencia que se pueda predecir. Si la estrategia «gana» ahí, es suerte o un bug.
Control del motor: en esos mercados y sin costes, la esperanza media debe ser ~0.
En esta prueba, real y aleatorio se simulan sin redondeo de contrato, porque los precios sintéticos
se alejan de los reales.

Uso: python robustez.py [nº de mercados aleatorios, por defecto 1000]
"""
from __future__ import annotations

import sys
import time
from concurrent.futures import ProcessPoolExecutor
from functools import partial

import numpy as np
import pandas as pd

import backtest as bt
from registro_pruebas import PROCESOS, fila, registrar, t_maximo_por_azar, t_stat

CFG = bt.Config(timeframe="4h", donchian=20, atr_stop=2.0, atr_trail=3.5, ema_diaria=200)
RIESGO = bt.Riesgo(max_pos_misma_dir=1)
INI, FIN = pd.Timestamp("2023-12-14", tz="UTC"), pd.Timestamp("2026-12-14", tz="UTC")
PERIODO = f"{INI:%Y-%m-%d}/{FIN:%Y-%m-%d}"
CARTERAS = {
    "BTC+ETH+SOL": ["BTCUSDT", "ETHUSDT", "SOLUSDT"],          # la que opera el bot
    "SOL+ETH": ["SOLUSDT", "ETHUSDT"],                         # Fase 1B (datos ya vistos)
    "BTC+BNB+LINK+AVAX": ["BTCUSDT", "BNBUSDT", "LINKUSDT", "AVAXUSDT"],   # prueba ciega
    **{s: [s + "USDT"] for s in ("BTC", "ETH", "SOL", "BNB", "LINK", "AVAX")},
}
SIN_COSTES = bt.Costes(0.0, 0.0, 0.0, 0.0)


def costes_x(k: float) -> bt.Costes:
    """Comisión y slippage multiplicados por k. El funding es el histórico real y no se toca."""
    return bt.Costes(comision=0.0005 * k, comision_maker=0.0002 * k, slippage=0.0005 * k)


def preparar(simbolos: list[str], velas: dict | None = None) -> dict[str, pd.DataFrame]:
    """Señales de la config congelada, recortadas al periodo común. `velas`: {símbolo: 4h} sintéticas."""
    fr = {}
    for s in simbolos:
        v = bt.cargar_velas(s, "4h") if velas is None else velas[s]
        d = bt.cargar_velas(s, "1d") if velas is None else a_diario(v)
        fr[s] = bt.calcular_senales(v, CFG, d)
    comun = fr[simbolos[0]].index
    for f in fr.values():
        comun = comun.intersection(f.index)
    comun = comun[(comun >= INI) & (comun < FIN)]
    return {s: f.loc[comun] for s, f in fr.items()}


def ejecutar(frames, costes=bt.Costes(), funding=None, filtros=None) -> bt.Resultado:
    funding = {s: bt.cargar_funding(s) for s in frames} if funding is None else funding
    return bt.simular(frames, CFG, costes=costes, riesgo=RIESGO, funding=funding,
                      filtros=bt.cargar_filtros() if filtros is None else filtros)


# =========================================================================== mercado aleatorio
def a_diario(v: pd.DataFrame) -> pd.DataFrame:
    return v.resample("1D").agg({"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"})


def voltear(df: pd.DataFrame, signo: np.ndarray) -> pd.DataFrame:
    """Invierte (signo −1) o conserva (+1) cada vela en log-precios y reconstruye la serie."""
    lg = np.log(df[["open", "high", "low", "close"]].to_numpy())
    prev = np.r_[lg[0, 0], lg[:-1, 3]]                       # cierre anterior
    rel = (lg - prev[:, None]) * signo[:, None]              # vela relativa al cierre anterior
    cierre = lg[0, 0] + np.cumsum(rel[:, 3])
    base = np.r_[lg[0, 0], cierre[:-1]]
    p = np.exp(base[:, None] + rel)
    alto, bajo = np.maximum(p[:, 1], p[:, 2]), np.minimum(p[:, 1], p[:, 2])
    return pd.DataFrame({"open": p[:, 0], "high": alto, "low": bajo, "close": p[:, 3],
                         "volume": df["volume"].to_numpy()}, index=df.index)


_DATOS: dict = {}


def _init():
    for s in sorted({x for c in CARTERAS.values() for x in c}):
        f = bt.cargar_funding(s)
        _DATOS[s] = (bt.cargar_velas(s, "4h"), f.assign(mark_price=np.nan))   # sin mark real: usa el precio sintético


def _azar(semilla: int, carteras: list[str]) -> list[dict]:
    rng = np.random.default_rng(semilla)
    idx = _DATOS["BTCUSDT"][0].index
    for v, _ in _DATOS.values():
        idx = idx.union(v.index)
    moneda = pd.Series(rng.choice([-1.0, 1.0], len(idx)), index=idx)
    velas = {s: voltear(v, moneda.loc[v.index].to_numpy()) for s, (v, _) in _DATOS.items()}
    out = []
    for c in carteras:
        simb = CARTERAS[c]
        fr = preparar(simb, velas)
        m = bt.metricas(ejecutar(fr, funding={s: _DATOS[s][1] for s in simb}, filtros={}))
        m0 = bt.metricas(ejecutar(fr, costes=SIN_COSTES, funding={s: _DATOS[s][1].assign(funding_rate=0.0) for s in simb},
                                  filtros={}))
        out.append({"cartera": c, "t": t_stat(m), "neto_pct": m["neto_pct"], "ER": m["esperanza_R"],
                    "ER_sin_costes": m0["esperanza_R"]})
    return out


# =========================================================================== principal
def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    t0, n = time.time(), int(sys.argv[1]) if len(sys.argv) > 1 else 1000
    filas, L_costes = [], []
    for nombre, simb in CARTERAS.items():
        fr, celdas = preparar(simb), []
        for k in (1, 2, 3):
            m = bt.metricas(ejecutar(fr, costes=costes_x(k)))
            filas.append(fila("2026-12-20", "robustez_costes", f"{CFG.etiqueta()} · tope 1", nombre, PERIODO,
                              "diagnostico", m, f"x{k}"))
            celdas.append(m)
        aguanta = celdas[1]["neto_eur"] > 0 and celdas[1]["profit_factor"] > 1
        L_costes.append(f"| {nombre} | {celdas[0]['n_trades']} | " +
                        " | ".join(f"{m['neto_pct']:+.1f} % (PF {m['profit_factor']:.2f})" for m in celdas) +
                        f" | {celdas[0]['max_dd_pct']:.1f} % | {t_stat(celdas[0]):.2f} | {'sí' if aguanta else '**no**'} |")
    reg = registrar(filas)

    nombres = list(CARTERAS)
    with ProcessPoolExecutor(PROCESOS, initializer=_init) as ex:
        azar = pd.DataFrame([f for lote in ex.map(partial(_azar, carteras=nombres), range(n), chunksize=10) for f in lote])
    L_azar = []
    for nombre in nombres:
        m = bt.metricas(ejecutar(preparar(CARTERAS[nombre]), filtros={}))
        a, t = azar[azar["cartera"] == nombre], t_stat(m)
        p = (1 + int((a["t"] >= t).sum())) / (1 + len(a))
        p_net = (1 + int((a["neto_pct"] >= m["neto_pct"]).sum())) / (1 + len(a))
        L_azar.append(f"| {nombre} | {m['neto_pct']:+.1f} % | {t:.2f} | {a['neto_pct'].median():+.1f} % | "
                      f"{a['neto_pct'].quantile(.95):+.1f} % | {100 * p:.1f} % | {100 * p_net:.1f} % | "
                      f"{a['ER_sin_costes'].mean():+.3f} ± {1.96 * a['ER_sin_costes'].std() / len(a) ** .5:.3f} | "
                      f"{'sí' if p < .05 else '**no**'} |")
    nv = int((reg["papel"] == "rejilla").sum())
    txt = ["# Robustez de la 4h «prudente» congelada", "",
           "Generado por `robustez.py`. Los criterios se fijaron antes de ejecutar y están en su cabecera.",
           f"Periodo {PERIODO}, 300 USDT, tope de 1 posición por dirección.", "",
           "## 1. Costes ampliados (comisión y slippage; el funding es el real)", "",
           "| Cartera | Ops | Costes x1 | Costes x2 | Costes x3 | Max DD (x1) | t (x1) | ¿Aguanta x2? |",
           "|---|---:|---:|---:|---:|---:|---:|---|", *L_costes, "",
           f"## 2. Frente a {n} mercados aleatorios", "",
           "Mismas velas con el signo a cara o cruz: igual volatilidad y volumen, sin tendencia predecible.",
           "**p** es el porcentaje de mercados sin ventaja que iguala o supera el resultado real.", "",
           "| Cartera | Neto real | t real | Neto mediano al azar | Percentil 95 al azar | p (por t) | p (por neto) | E[R] al azar sin costes | ¿p < 5 %? |",
           "|---|---:|---:|---:|---:|---:|---:|---:|---|", *L_azar, "",
           "## 3. Cuántas variantes se han probado", "",
           f"`registro_pruebas.csv` recoge **{nv} variantes de búsqueda**. Con ese número de ideas independientes y sin "
           f"ninguna ventaja, la mejor alcanzaría t ≈ **{t_maximo_por_azar(nv):.2f}** por puro azar. Es un techo orientativo: "
           "muchas variantes se parecen entre sí, así que el número efectivo es menor."]
    (bt.RESULTADOS / "resumen_robustez.md").write_text("\n".join(txt) + "\n", encoding="utf-8")
    print("\n".join(txt), f"\n({time.time() - t0:.0f} s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
