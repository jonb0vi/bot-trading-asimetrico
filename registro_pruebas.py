"""
Registro de TODAS las variantes probadas (también las fallidas): resultados/registro_pruebas.csv

Por qué: cuantas más variantes se prueban, más fácil es que la mejor parezca buena por azar.
Sin contar los intentos no se puede juzgar un resultado.

- `registrar(filas)`: lo llama cualquier prueba nueva. Si una fila (misma prueba, config, símbolos,
  periodo y costes) ya existe, se actualiza; nunca se borran las demás.
- `python registro_pruebas.py`: reconstruye el historial de las fases 1, 1B, 1C y la prueba ciega
  volviendo a simularlo con los mismos motores (la Fase 1 se lee de rejilla_is.csv).
"""
from __future__ import annotations

import math
import sys
from concurrent.futures import ProcessPoolExecutor
from statistics import NormalDist

import pandas as pd

import backtest as bt

RUTA = bt.RESULTADOS / "registro_pruebas.csv"
CLAVE = ["prueba", "config", "simbolos", "periodo", "costes"]
COLUMNAS = ["fecha", *CLAVE, "papel", "n_ops", "neto_pct", "max_dd_pct", "profit_factor",
            "esperanza_R", "t", "p_bootstrap", "positiva"]
# rejilla = búsqueda de parámetros · ciega = activos no vistos · diagnostico = no amplía la búsqueda
PROCESOS = 6


def t_stat(m: dict) -> float:
    """Estadístico t de la media de R. `sqn` de backtest.py es lo mismo, pero con n topado en 100."""
    n = m["n_trades"]
    return m["sqn"] * math.sqrt(n / min(n, 100)) if n else 0.0


def t_maximo_por_azar(n: int) -> float:
    """t máximo esperado entre n ideas independientes SIN ventaja (aprox. de Bailey y López de Prado)."""
    if n < 2:
        return 0.0
    g, z = 0.5772156649, NormalDist().inv_cdf
    return (1 - g) * z(1 - 1 / n) + g * z(1 - 1 / (n * math.e))


def fila(fecha, prueba, config, simbolos, periodo, papel, m, costes="x1") -> dict:
    return {"fecha": fecha, "prueba": prueba, "config": config, "simbolos": simbolos, "periodo": periodo,
            "costes": costes, "papel": papel, "n_ops": int(m["n_trades"]),
            "neto_pct": round(m["neto_pct"], 2), "max_dd_pct": round(m["max_dd_pct"], 2),
            "profit_factor": round(m["profit_factor"], 3), "esperanza_R": round(m["esperanza_R"], 4),
            "t": round(t_stat(m), 3), "p_bootstrap": round(m["p_bootstrap_ER_no_positiva"], 4),
            "positiva": "si" if m["neto_pct"] > 0 else "no"}


def registrar(filas: list[dict], ruta=RUTA) -> pd.DataFrame:
    df = pd.DataFrame(filas, columns=COLUMNAS)
    if ruta.exists():
        df = pd.concat([pd.read_csv(ruta), df], ignore_index=True)
    df = df.drop_duplicates(CLAVE, keep="last").reset_index(drop=True)
    df.to_csv(ruta, index=False)
    return df


# =========================================================================== historial
def _fase1() -> list[dict]:
    t = pd.read_csv(bt.RESULTADOS / "rejilla_is.csv")
    return [fila("2026-12-14", "fase1", r["cfg"], "SOL+ETH", "2025-12-14/2026-08-14", "rejilla", r)
            for r in t.to_dict("records")]


def _fase1b() -> list[dict]:
    import walk_forward as wf
    vents = wf.ventanas()
    ini, fin = vents[0]["is_fin"], vents[-1]["oos_fin"]
    lab, out = bt.Laboratorio(["1h", "4h"]), []
    for cfg, md in wf.rejilla_wf():
        m = bt.metricas(lab.ejecutar(cfg, ini, fin, riesgo=bt.Riesgo(max_pos_misma_dir=md)))
        out.append(fila("2026-12-14", "fase1b", f"{cfg.etiqueta()} · tope {md}", "SOL+ETH",
                        f"{ini:%Y-%m-%d}/{fin:%Y-%m-%d}", "rejilla", m))
    return out


def _fase1c() -> list[dict]:
    import itertools
    import backtest_sesion as bs
    v = {s: bt.cargar_velas(s, "15m") for s in bt.SIMBOLOS}
    d = {s: bt.cargar_velas(s, "1d") for s in bt.SIMBOLOS}
    comun = v["SOLUSDT"].index.intersection(v["ETHUSDT"].index)
    corte, filtros, out = comun[0] + pd.DateOffset(months=8), bt.cargar_filtros(), []
    idx = comun[comun < corte]
    for fam, st, tr, ema in itertools.product(["ORB_NY", "ASIAN_BO", "SQUEEZE_15M"], [1.5, 2.5],
                                              [0.0, 2.5, 4.0], [0, 50, 200]):   # rejilla de backtest_sesion.main
        cfg = bs.ConfigSesion(familia=fam, atr_stop=st, atr_trail=tr, ema_diaria=ema, max_pos_misma_dir=1)
        fr = {s: bs.preparar_senales_sesion(v[s], d[s], cfg).loc[idx] for s in bt.SIMBOLOS}
        out.append(fila("2026-12-14", "fase1c", cfg.etiqueta(), "SOL+ETH",
                        f"{comun[0]:%Y-%m-%d}/{corte:%Y-%m-%d}", "rejilla",
                        bt.metricas(bs.simular_sesion(fr, cfg, filtros=filtros))))
    return out


def _ciega() -> list[dict]:
    import robustez as rb
    out = []
    for nombre in ("BTC", "BNB", "LINK", "AVAX", "BTC+BNB+LINK+AVAX"):
        m = bt.metricas(rb.ejecutar(rb.preparar(rb.CARTERAS[nombre])))
        out.append(fila("2026-12-14", "ciega", f"{rb.CFG.etiqueta()} · tope 1", nombre, rb.PERIODO, "ciega", m))
    return out


def _lanzar(nombre: str) -> list[dict]:
    return globals()[nombre]()


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    with ProcessPoolExecutor(PROCESOS) as ex:
        filas = [f for lote in ex.map(_lanzar, ["_fase1", "_fase1b", "_fase1c", "_ciega"]) for f in lote]
    df = registrar(filas)
    print(df.groupby(["prueba", "papel"]).agg(variantes=("t", "size"), positivas=("positiva", lambda s: (s == "si").sum()),
                                              mediana_pct=("neto_pct", "median"), mejor_t=("t", "max")))
    n = int((df["papel"] == "rejilla").sum())
    print(f"Variantes de búsqueda: {n} · t máximo esperado por puro azar: {t_maximo_por_azar(n):.2f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
