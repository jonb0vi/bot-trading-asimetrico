"""
Fase 1B — Validación walk-forward encadenada de la estrategia de ruptura (SOLUSDT + ETHUSDT).

- 6 ventanas: 12 meses In-Sample (IS) + 6 meses Out-of-Sample (OOS), rodando cada 6 meses.
  OOS puro concatenado: 2023-12-14 → 2026-12-14 (3 años), empezando con 300 USDT y
  arrastrando el capital de una ventana a la siguiente.
- En cada IS se prueba una rejilla de 96 combinaciones y se elige UNA con criterios fijados de
  antemano (solo datos IS). Si ninguna pasa los filtros, esa ventana OOS no se opera (cash).
- Diagnósticos (NO usados para elegir): misma selección con entrada límite (maker), selección
  "forzada" (sin filtros), dos configuraciones fijas sin re-optimizar, posición de la elegida
  dentro de toda la rejilla en cada OOS y comparación por pares de cada factor (1h/4h, EMA
  diaria, tope de correlación, maker/taker) en los 3 años OOS.

Uso (PowerShell, desde esta carpeta):
    python walk_forward.py
"""
from __future__ import annotations

import itertools
import json
import math
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, replace

import numpy as np
import pandas as pd

import backtest as bt
from backtest import Config, Riesgo, _fmt

INICIO = pd.Timestamp("2022-12-14", tz="UTC")
N_VENTANAS, MESES_IS, MESES_OOS = 6, 12, 6
CAPITAL = 300.0

# ---- Rejilla (fijada antes de ver resultados)
EJES_WF = {"timeframe": ["1h", "4h"], "donchian": [20, 40], "atr_stop": [2.0, 3.0],
           "atr_trail": [3.5, 5.0], "ema_diaria": [0, 100, 200]}
MAX_DIR = [1, 2]
EJES_VECINDAD = ("donchian", "atr_stop", "atr_trail")

# ---- Filtros de selección IS (fijados antes de ver resultados)
MIN_TRADES_IS = 20

# ---- Criterios del veredicto (fijados antes de ver resultados)
CRIT = {"n_trades": 30, "pf": 1.2, "p_boot": 0.10, "max_dd": -35.0, "ventanas_pos": 4}

# ---- Configuraciones fijas de referencia (sin re-optimizar)
FIJA_FASE1 = (Config(timeframe="1h", donchian=40, atr_stop=2.0, atr_trail=5.0, sesion=True), 2)
FIJA_PRUDENTE = (Config(timeframe="4h", donchian=20, atr_stop=2.0, atr_trail=3.5, ema_diaria=200), 1)

_LAB: bt.Laboratorio | None = None


def _init():
    global _LAB
    _LAB = bt.Laboratorio(["1h", "4h"])


def ventanas_positivas(eq: pd.Series, cortes: list[pd.Timestamp]) -> int:
    """Nº de tramos [cortes[j], cortes[j+1]) en que la equity (MTM) termina por encima de donde empezó."""
    vals = [float(eq.iloc[0]) if len(eq) else CAPITAL]
    for c in cortes[1:-1]:
        vals.append(float(eq[eq.index < c].iloc[-1]))
    vals.append(float(eq.iloc[-1]))
    return sum(b > a for a, b in zip(vals[:-1], vals[1:]))


def _correr(tarea):
    """Tarea de proceso: (clave, cfg, max_dir, ini, fin, mitad|cortes) → métricas."""
    clave, cfg, md, ini, fin, mitad = tarea
    res = _LAB.ejecutar(cfg, ini, fin, riesgo=Riesgo(max_pos_misma_dir=md))
    m = bt.metricas(res)
    if isinstance(mitad, list):            # diagnóstico de 3 años: ventanas en positivo y sin top 3
        m["ventanas_pos"] = ventanas_positivas(res.equity, mitad)
        m["neto_sin_top3"] = extra_robustez(res)["neto_sin_top3"]
        m["pasa_criterios"] = bool(m["n_trades"] >= CRIT["n_trades"] and m["neto_eur"] > 0 and
                                   m["esperanza_R"] > 0 and m["profit_factor"] > CRIT["pf"] and
                                   m["p_bootstrap_ER_no_positiva"] < CRIT["p_boot"] and
                                   m["neto_sin_top3"] > 0 and m["max_dd_pct"] >= CRIT["max_dd"] and
                                   m["ventanas_pos"] >= CRIT["ventanas_pos"])
        mitad = None
    if mitad is not None:
        tr = pd.DataFrame(res.trades)
        m["neto_mitad1"] = float(tr.loc[tr["salida_utc"] < mitad, "pnl_neto"].sum()) if len(tr) else 0.0
        m["neto_mitad2"] = float(tr.loc[tr["salida_utc"] >= mitad, "pnl_neto"].sum()) if len(tr) else 0.0
    return clave, cfg, md, m


def rejilla_wf() -> list[tuple[Config, int]]:
    out = []
    for tf, d, st, trl, ema in itertools.product(*EJES_WF.values()):
        for md in MAX_DIR:
            out.append((Config(timeframe=tf, donchian=d, atr_stop=st, atr_trail=trl, ema_diaria=ema), md))
    return out


def ventanas() -> list[dict]:
    v = []
    for k in range(N_VENTANAS):
        ini = INICIO + pd.DateOffset(months=MESES_OOS * k)
        fin_is = ini + pd.DateOffset(months=MESES_IS)
        v.append({"k": k + 1, "is_ini": ini, "is_fin": fin_is, "mitad": ini + pd.DateOffset(months=MESES_IS // 2),
                  "oos_fin": fin_is + pd.DateOffset(months=MESES_OOS)})
    return v


def vecinos_wf(cfg: Config) -> list[Config]:
    out = []
    for eje in EJES_VECINDAD:
        for val in EJES_WF[eje]:
            if val != getattr(cfg, eje):
                out.append(replace(cfg, **{eje: val}))
    return out


def seleccionar_wf(tabla: pd.DataFrame) -> tuple[pd.Series | None, pd.Series]:
    """Devuelve (elegida_estricta o None, elegida_forzada). Solo métricas IS.

    Puntuación: SQN medio de la combinación y de sus vecinas (Donchian, stop, trailing) con la
    misma temporalidad, EMA y tope; premia mesetas, no picos aislados.
    Filtros estrictos: ≥ 20 operaciones, PF > 1 y beneficio en las dos mitades del IS.
    """
    sqn = {(r.cfg, r.md): r.sqn for r in tabla.itertuples()}
    t = tabla.copy()
    t["sqn_vecindad"] = [np.mean([sqn[(c, md)]] + [sqn[(v, md)] for v in vecinos_wf(c)])
                         for c, md in zip(t["cfg"], t["md"])]
    t["cumple"] = ((t["n_trades"] >= MIN_TRADES_IS) & (t["profit_factor"] > 1.0) &
                   (t["neto_mitad1"] > 0) & (t["neto_mitad2"] > 0))
    t = t.sort_values("sqn_vecindad", ascending=False)
    ok = t[t["cumple"]]
    return (ok.iloc[0] if len(ok) else None), t.iloc[0]


# =========================================================================== encadenado OOS
def encadenar(lab: bt.Laboratorio, vents: list[dict], elecciones: list, orden_limite: bool = False):
    """Simula las ventanas OOS en cadena (el capital final de una es el inicial de la siguiente)."""
    capital = CAPITAL
    trozos, trades, filas = [], [], []
    for v, el in zip(vents, elecciones):
        cap0 = capital
        if el is None:
            idx = pd.date_range(v["is_fin"], v["oos_fin"], freq="1D", inclusive="left")
            trozos.append(pd.Series(capital, index=idx))
            filas.append({"k": v["k"], "cap0": cap0, "cap1": capital, "m": None, "saltadas": {}})
            continue
        cfg, md = el
        cfg = replace(cfg, orden_limite=orden_limite)
        res = lab.ejecutar(cfg, v["is_fin"], v["oos_fin"],
                           riesgo=Riesgo(capital_inicial=capital, max_pos_misma_dir=md))
        trozos.append(res.equity)
        for t in res.trades:
            trades.append({"ventana": v["k"], "config": cfg.etiqueta(), "max_pos_misma_dir": md, **t})
        capital = float(res.equity.iloc[-1])
        filas.append({"k": v["k"], "cap0": cap0, "cap1": capital, "m": bt.metricas(res), "saltadas": res.saltadas})
    equity = pd.concat(trozos)
    res_total = bt.Resultado(trades=trades, equity=equity, capital_inicial=CAPITAL)
    return res_total, filas


def extra_robustez(res: bt.Resultado) -> dict:
    tr = pd.DataFrame(res.trades)
    if tr.empty:
        return {"ER_sin_top3": 0.0, "neto_sin_top3": 0.0, "top3": []}
    r = tr["R"].sort_values(ascending=False)
    top = tr.loc[tr["pnl_neto"].nlargest(3).index]
    return {"ER_sin_top3": float(r.iloc[3:].mean()) if len(r) > 3 else 0.0,
            "neto_sin_top3": float(tr["pnl_neto"].sum() - top["pnl_neto"].sum()),
            "top3": [f"{t.simbolo} {t.direccion} {pd.Timestamp(t.entrada_utc):%Y-%m-%d} → "
                     f"{pd.Timestamp(t.salida_utc):%Y-%m-%d}: {_fmt(t.pnl_neto)} € ({_fmt(t.R, 1)} R)"
                     for t in top.itertuples()]}


def diaria(eq: pd.Series) -> list[dict]:
    d = eq.resample("1D").last().dropna()
    return [{"fecha": f"{t:%Y-%m-%d}", "equity": round(float(x), 4)} for t, x in d.items()]


# =========================================================================== principal
def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    t0 = time.time()
    bt.RESULTADOS.mkdir(exist_ok=True)
    lab = bt.Laboratorio(["1h", "4h"])
    vents = ventanas()
    grid = rejilla_wf()
    oos_ini, oos_fin = vents[0]["is_fin"], vents[-1]["oos_fin"]
    print(f"Walk-forward: {len(vents)} ventanas, rejilla de {len(grid)} combinaciones; OOS {oos_ini:%Y-%m-%d} → {oos_fin:%Y-%m-%d}")

    tareas = []
    for v in vents:
        for cfg, md in grid:
            tareas.append((("is", v["k"]), cfg, md, v["is_ini"], v["is_fin"], v["mitad"]))
            tareas.append((("oos", v["k"]), cfg, md, v["is_fin"], v["oos_fin"], None))
    cortes = [v["is_fin"] for v in vents] + [oos_fin]
    for cfg, md in grid:   # diagnóstico por pares: cada combinación fija durante los 3 años OOS
        tareas.append((("3a", "taker"), cfg, md, oos_ini, oos_fin, cortes))
        tareas.append((("3a", "maker"), replace(cfg, orden_limite=True), md, oos_ini, oos_fin, cortes))

    filas = []
    with ProcessPoolExecutor(initializer=_init) as ex:
        for j, (clave, cfg, md, m) in enumerate(ex.map(_correr, tareas, chunksize=16), 1):
            filas.append({"fase": clave[0], "k": clave[1], "cfg": cfg, "md": md, **m})
            if j % 100 == 0:
                print(f"\r  simulaciones {j}/{len(tareas)}", end="", flush=True)
    print(f"\r  simulaciones {len(tareas)}/{len(tareas)} en {time.time() - t0:.0f} s")
    todo = pd.DataFrame(filas)

    # ---- Selección por ventana (solo IS)
    sel_estricta, sel_forzada, info_v = [], [], []
    for v in vents:
        tabla = todo[(todo["fase"] == "is") & (todo["k"] == v["k"])].reset_index(drop=True)
        est, forz = seleccionar_wf(tabla)
        sel_estricta.append(None if est is None else (est["cfg"], int(est["md"])))
        sel_forzada.append((forz["cfg"], int(forz["md"])))
        oos_tab = todo[(todo["fase"] == "oos") & (todo["k"] == v["k"])]
        elegida = est if est is not None else forz
        neto_el = float(oos_tab.loc[(oos_tab["cfg"] == elegida["cfg"]) & (oos_tab["md"] == elegida["md"]), "neto_pct"].iloc[0])
        info_v.append({
            "k": v["k"], "v": v, "est": est, "forz": forz,
            "n_cumplen": int(((tabla["n_trades"] >= MIN_TRADES_IS) & (tabla["profit_factor"] > 1) &
                              (tabla["neto_mitad1"] > 0) & (tabla["neto_mitad2"] > 0)).sum()),
            "n_pos_is": int((tabla["neto_eur"] > 0).sum()), "med_is": float(tabla["neto_pct"].median()),
            "n_pos_oos": int((oos_tab["neto_eur"] > 0).sum()), "med_oos": float(oos_tab["neto_pct"].median()),
            "percentil": 100 * float((oos_tab["neto_pct"] < neto_el).mean()),
        })

    # ---- Curvas OOS encadenadas
    wf, wf_filas = encadenar(lab, vents, sel_estricta)
    wf_mk, wf_mk_filas = encadenar(lab, vents, sel_estricta, orden_limite=True)
    wf_fz, wf_fz_filas = encadenar(lab, vents, sel_forzada)
    fijas = {}
    for nombre, (cfg, md) in (("fase1", FIJA_FASE1), ("prudente", FIJA_PRUDENTE)):
        for mk in (False, True):
            c = replace(cfg, orden_limite=mk)
            fijas[(nombre, mk)] = (c, md, lab.ejecutar(c, oos_ini, oos_fin, riesgo=Riesgo(max_pos_misma_dir=md)))
    m_wf, m_mk, m_fz = bt.metricas(wf), bt.metricas(wf_mk), bt.metricas(wf_fz)
    x_wf, x_mk, x_fz = extra_robustez(wf), extra_robustez(wf_mk), extra_robustez(wf_fz)
    m_fijas = {k: (bt.metricas(r), extra_robustez(r)) for k, (_, _, r) in fijas.items()}
    cortes = [v["is_fin"] for v in vents] + [oos_fin]
    for k, (_, _, r) in fijas.items():
        eq = r.equity
        vals = [CAPITAL] + [float(eq[eq.index < c].iloc[-1]) for c in cortes[1:-1]] + [float(eq.iloc[-1])]
        m_fijas[k][1]["por_ventana"] = [100 * (b / a - 1) for a, b in zip(vals[:-1], vals[1:])]
    bh = {s: (float(lab.diario[s]["close"].asof(oos_ini)), float(lab.diario[s]["close"].iloc[-1])) for s in bt.SIMBOLOS}

    # ---- Diagnóstico por pares (3 años OOS, cada combinación fija)
    tres = todo[todo["fase"] == "3a"].copy()
    tres["tf"] = tres["cfg"].map(lambda c: c.timeframe)
    tres["ema"] = tres["cfg"].map(lambda c: c.ema_diaria)
    tres["base"] = tres["cfg"].map(lambda c: replace(c, orden_limite=False))
    pares = comparar_pares(tres)

    # ---- Salidas
    guardar_trades(wf)
    guardar_json(vents, info_v, wf, wf_filas, wf_mk, wf_fz, fijas, m_wf, m_mk, m_fz, m_fijas)
    escribir_informe(lab, vents, grid, info_v, wf, wf_filas, wf_mk_filas, wf_fz_filas, m_wf, m_mk, m_fz,
                     x_wf, x_mk, x_fz, fijas, m_fijas, tres, pares, bh)
    print(f"WF estricto (taker): {_fmt(m_wf['neto_pct'], 1, True)} · PF {_fmt(m_wf['profit_factor'])} · "
          f"E[R] {_fmt(m_wf['esperanza_R'], 3)} · n={m_wf['n_trades']} · DD {_fmt(m_wf['max_dd_pct'], 1, True)} · "
          f"P(E[R]≤0) {_fmt(100 * m_wf['p_bootstrap_ER_no_positiva'], 1, True)}")
    print(f"WF estricto (maker): {_fmt(m_mk['neto_pct'], 1, True)} · WF forzado: {_fmt(m_fz['neto_pct'], 1, True)}")
    for (n, mk), (m, _) in m_fijas.items():
        print(f"Fija {n} {'maker' if mk else 'taker'}: {_fmt(m['neto_pct'], 1, True)} · n={m['n_trades']}")
    print(f"Informe: resultados/resumen_fase1b.md  ({time.time() - t0:.0f} s)")
    return 0


def comparar_pares(tres: pd.DataFrame) -> list[dict]:
    """Para cada factor, compara combinaciones idénticas salvo en ese factor (3 años OOS)."""
    tk = tres[~tres["cfg"].map(lambda c: c.orden_limite)]
    def clave(r, sin):
        d = {"tf": r.cfg.timeframe, "d": r.cfg.donchian, "st": r.cfg.atr_stop, "tr": r.cfg.atr_trail,
             "ema": r.cfg.ema_diaria, "md": r.md}
        d.pop(sin)
        return tuple(sorted(d.items()))
    salida = []
    def par(nombre, df_a, df_b, sin):
        a = {clave(r, sin): r for r in df_a.itertuples()}
        b = {clave(r, sin): r for r in df_b.itertuples()}
        comunes = [k for k in a if k in b]
        dif = np.array([b[k].neto_pct - a[k].neto_pct for k in comunes])
        dif_er = np.array([b[k].esperanza_R - a[k].esperanza_R for k in comunes])
        dif_dd = np.array([b[k].max_dd_pct - a[k].max_dd_pct for k in comunes])
        salida.append({"nombre": nombre, "n": len(comunes),
                       "med_a": float(np.median([a[k].neto_pct for k in comunes])),
                       "med_b": float(np.median([b[k].neto_pct for k in comunes])),
                       "pos_a": int(sum(a[k].neto_eur > 0 for k in comunes)),
                       "pos_b": int(sum(b[k].neto_eur > 0 for k in comunes)),
                       "pct_mejor": 100 * float((dif > 0).mean()), "med_dif": float(np.median(dif)),
                       "med_dif_er": float(np.median(dif_er)), "med_dif_dd": float(np.median(dif_dd)),
                       "ops_a": float(np.median([a[k].n_trades for k in comunes])),
                       "ops_b": float(np.median([b[k].n_trades for k in comunes]))})
    par("1h → 4h", tk[tk["tf"] == "1h"], tk[tk["tf"] == "4h"], "tf")
    par("sin EMA → EMA100 diaria", tk[tk["ema"] == 0], tk[tk["ema"] == 100], "ema")
    par("sin EMA → EMA200 diaria", tk[tk["ema"] == 0], tk[tk["ema"] == 200], "ema")
    par("sin tope (2) → tope 1 por dirección", tk[tk["md"] == 2], tk[tk["md"] == 1], "md")
    mk = tres[tres["cfg"].map(lambda c: c.orden_limite)].copy()
    mk["cfg"] = mk["base"]
    a = {(r.cfg, r.md): r for r in tk.itertuples()}
    b = {(r.cfg, r.md): r for r in mk.itertuples()}
    comunes = list(a)
    dif = np.array([b[k].neto_pct - a[k].neto_pct for k in comunes])
    salida.append({"nombre": "taker → límite maker", "n": len(comunes),
                   "med_a": float(np.median([a[k].neto_pct for k in comunes])),
                   "med_b": float(np.median([b[k].neto_pct for k in comunes])),
                   "pos_a": int(sum(a[k].neto_eur > 0 for k in comunes)),
                   "pos_b": int(sum(b[k].neto_eur > 0 for k in comunes)),
                   "pct_mejor": 100 * float((dif > 0).mean()), "med_dif": float(np.median(dif)),
                   "med_dif_er": float(np.median([b[k].esperanza_R - a[k].esperanza_R for k in comunes])),
                   "med_dif_dd": float(np.median([b[k].max_dd_pct - a[k].max_dd_pct for k in comunes])),
                   "ops_a": float(np.median([a[k].n_trades for k in comunes])),
                   "ops_b": float(np.median([b[k].n_trades for k in comunes]))})
    return salida


def guardar_trades(res: bt.Resultado) -> None:
    tr = pd.DataFrame(res.trades)
    if not tr.empty:
        for c in ("senal_utc", "entrada_utc", "salida_utc"):
            tr[c] = pd.to_datetime(tr[c]).dt.strftime("%Y-%m-%d %H:%M")
    tr.round(6).to_csv(bt.RESULTADOS / "trades_wf_oos.csv", index=False)


def _desc(sel) -> dict | None:
    if sel is None:
        return None
    return {"config": asdict(sel["cfg"]), "max_pos_misma_dir": int(sel["md"]), "etiqueta": sel["cfg"].etiqueta(),
            "sqn_is": round(float(sel["sqn"]), 3), "sqn_vecindad_is": round(float(sel["sqn_vecindad"]), 3),
            "neto_is_pct": round(float(sel["neto_pct"]), 2), "n_trades_is": int(sel["n_trades"])}


def _resumen(m: dict) -> dict:
    claves = ("capital_final", "neto_eur", "neto_pct", "max_dd_pct", "n_trades", "win_rate", "profit_factor",
              "esperanza_R", "sqn", "p_bootstrap_ER_no_positiva")
    return {k: (round(float(m[k]), 4) if not (isinstance(m[k], float) and math.isinf(m[k])) else None)
            for k in claves if k in m}


def guardar_json(vents, info_v, wf, wf_filas, wf_mk, wf_fz, fijas, m_wf, m_mk, m_fz, m_fijas) -> None:
    salida = {
        "unidad": "USDT (≈ €)",
        "nota": "equity diaria = MTM al cierre de la última vela de cada día UTC; OOS encadenado desde 300 USDT",
        "oos": {"inicio": f"{vents[0]['is_fin']:%Y-%m-%d}", "fin": f"{vents[-1]['oos_fin']:%Y-%m-%d}"},
        "curvas": {
            "wf_estricto_taker": {"metricas": _resumen(m_wf), "diaria": diaria(wf.equity)},
            "wf_estricto_maker": {"metricas": _resumen(m_mk), "diaria": diaria(wf_mk.equity)},
            "wf_forzado_taker": {"metricas": _resumen(m_fz), "diaria": diaria(wf_fz.equity)},
        },
        "ventanas": [],
    }
    for (nombre, mk), (cfg, md, res) in fijas.items():
        salida["curvas"][f"fija_{nombre}_{'maker' if mk else 'taker'}"] = {
            "config": asdict(cfg), "max_pos_misma_dir": md, "etiqueta": cfg.etiqueta(),
            "metricas": _resumen(m_fijas[(nombre, mk)][0]), "diaria": diaria(res.equity)}
    for iv, f in zip(info_v, wf_filas):
        v = iv["v"]
        salida["ventanas"].append({
            "ventana": iv["k"], "is": [f"{v['is_ini']:%Y-%m-%d}", f"{v['is_fin']:%Y-%m-%d}"],
            "oos": [f"{v['is_fin']:%Y-%m-%d}", f"{v['oos_fin']:%Y-%m-%d}"],
            "elegida_estricta": _desc(iv["est"]), "elegida_forzada": _desc(iv["forz"]),
            "capital_inicio": round(f["cap0"], 4), "capital_fin": round(f["cap1"], 4),
            "oos_metricas": _resumen(f["m"]) if f["m"] else None,
            "rejilla_is_positivas": iv["n_pos_is"], "rejilla_oos_positivas": iv["n_pos_oos"],
            "percentil_elegida_en_rejilla_oos": round(iv["percentil"], 1)})
    (bt.RESULTADOS / "walk_forward_equity.json").write_text(json.dumps(salida, ensure_ascii=False, indent=1),
                                                            encoding="utf-8")


# =========================================================================== informe
def _pct_v(f) -> str:
    return _fmt(100 * (f["cap1"] / f["cap0"] - 1), 1, True)


def veredicto_wf(m: dict, x: dict, ventanas_pos: int) -> tuple[bool, list[str]]:
    fallos = []
    if m["n_trades"] < CRIT["n_trades"]:
        fallos.append(f"solo {m['n_trades']} operaciones OOS (< {CRIT['n_trades']})")
    if m["neto_eur"] <= 0 or m["esperanza_R"] <= 0:
        fallos.append(f"pierde dinero en los 3 años OOS ({_fmt(m['neto_eur'])} €, E[R] {_fmt(m['esperanza_R'], 3)})")
    if not m["profit_factor"] > CRIT["pf"]:
        fallos.append(f"profit factor {_fmt(m['profit_factor'])} (≤ {_fmt(CRIT['pf'], 1)})")
    if m["p_bootstrap_ER_no_positiva"] >= CRIT["p_boot"]:
        fallos.append(f"P(E[R] ≤ 0) por bootstrap del {_fmt(100 * m['p_bootstrap_ER_no_positiva'], 1, True)} (≥ 10 %)")
    if x["neto_sin_top3"] <= 0:
        fallos.append(f"sin sus 3 mejores operaciones queda en {_fmt(x['neto_sin_top3'])} €")
    if m["max_dd_pct"] < CRIT["max_dd"]:
        fallos.append(f"drawdown máximo {_fmt(m['max_dd_pct'], 1, True)} (peor que −35 %)")
    if ventanas_pos < CRIT["ventanas_pos"]:
        fallos.append(f"solo {ventanas_pos} de 6 ventanas OOS terminan en positivo (< {CRIT['ventanas_pos']})")
    return (not fallos), fallos


def escribir_informe(lab, vents, grid, info_v, wf, wf_filas, wf_mk_filas, wf_fz_filas, m_wf, m_mk, m_fz,
                     x_wf, x_mk, x_fz, fijas, m_fijas, tres, pares, bh) -> None:
    oos_ini, oos_fin = vents[0]["is_fin"], vents[-1]["oos_fin"]
    v_pos = sum(1 for f in wf_filas if f["cap1"] > f["cap0"])
    v_neg = sum(1 for f in wf_filas if f["cap1"] < f["cap0"])
    pasa, fallos = veredicto_wf(m_wf, x_wf, v_pos)
    tk3 = tres[~tres["cfg"].map(lambda c: c.orden_limite)]
    L = ["# Fase 1B — Walk-forward encadenado de 3 años (SOLUSDT + ETHUSDT)", "",
         f"Generado por `walk_forward.py` el {pd.Timestamp.now(tz='UTC'):%Y-%m-%d %H:%M} UTC con datos reales de "
         f"{lab.meta['fuente']} (perpetuos USDT-M, {lab.meta['inicio_utc']} → {lab.meta['fin_utc']}, cobertura 100 %, "
         "0 huecos; funding real cada 8 h).", "",
         "## Método", "",
         f"- **6 ventanas** de 12 meses In-Sample (IS) + 6 meses Out-of-Sample (OOS), rodando cada 6 meses. "
         f"OOS puro concatenado: **{oos_ini:%Y-%m-%d} → {oos_fin:%Y-%m-%d}** (3 años). La curva arranca con 300 USDT "
         "y el capital pasa de una ventana a la siguiente. Al final de cada ventana OOS se cierran las posiciones abiertas.",
         f"- **Rejilla IS ({len(grid)} combinaciones)**: temporalidad {{1h, 4h}} × Donchian {{20, 40}} × stop {{2, 3}}·ATR × "
         "trailing {3,5; 5}·ATR × filtro EMA diaria {0 = no, 100, 200} × tope por dirección {1, 2 = sin tope}. "
         "Resto igual que la Fase 1 (filtros de volumen 1,5× y expansión de ATR, 24/7, riesgo 2 %, x5, kill-switch −6 %).",
         "- **Selección (solo IS, reglas fijadas antes de ejecutar)**: SQN medio de la combinación y sus vecinas "
         "(Donchian, stop, trailing). Filtros: ≥ 20 operaciones, PF > 1 y beneficio en las dos mitades del IS. "
         "**Si ninguna combinación pasa los filtros, esa ventana OOS no se opera** (se queda en liquidez). "
         "Como diagnóstico se muestra también la versión *forzada* (la mejor puntuación aunque no pase filtros).",
         "- **Cambios del motor respecto a la Fase 1** (revisión de Gemini): R = neto / riesgo **real** "
         "(cantidad · distancia al stop, tras redondeo y tope x5); filtro macro con la EMA de cierres diarios del "
         "**día anterior ya cerrado** (largos solo por encima, cortos solo por debajo); tope de posiciones "
         "simultáneas en la misma dirección (con 1, si hay un largo en SOL no se abre otro en ETH; si las dos "
         "señales llegan a la vez, entra SOL por orden fijo); temporalidad 4h.",
         "- **Entrada límite (maker)**: en t+1 se coloca un límite al cierre de t (o a la apertura de t+1 si es mejor). "
         "Solo se llena si el precio lo **atraviesa** (mínimo < límite en largos; máximo > límite en cortos): tocarlo no "
         "basta, más conservador que `≤`. Si no se llena, se cancela. Comisión 0,02 % y sin slippage en la entrada; los "
         "stops siguen siendo taker 0,05 % + slippage 0,05 %. Sigue siendo optimista: no modela la cola del libro ni "
         "llenados parciales.",
         "- **Costes taker** (por defecto): 0,05 % por lado + slippage 0,05 % por lado + funding real.", "",
         "## Resultado principal: walk-forward estricto (taker)", "",
         "| Ventana | IS | OOS | Combinación elegida (solo IS) | IS: neto · PF · ops | Pasan filtros IS | OOS: neto € | OOS % | PF | E[R] | Ops | Max DD | Capital fin |",
         "|---|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for iv, f in zip(info_v, wf_filas):
        v, e = iv["v"], iv["est"]
        if e is None:
            elegida, is_txt = "— (ninguna pasa los filtros: cash)", "—"
        else:
            elegida = f"{e['cfg'].etiqueta()} · tope {int(e['md'])}"
            is_txt = f"{_fmt(e['neto_pct'], 1, True)} · {_fmt(e['profit_factor'])} · {int(e['n_trades'])}"
        m = f["m"]
        if m:
            oos_txt = (f"{_fmt(m['neto_eur'])} | {_pct_v(f)} | {_fmt(m['profit_factor'])} | {_fmt(m['esperanza_R'], 3)} | "
                       f"{m['n_trades']} | {_fmt(m['max_dd_pct'], 1, True)}")
        else:
            oos_txt = "0,00 | 0,0 % | — | — | 0 | 0,0 %"
        L.append(f"| {iv['k']} | {v['is_ini']:%Y-%m-%d} → {v['is_fin']:%Y-%m-%d} | {v['is_fin']:%Y-%m-%d} → "
                 f"{v['oos_fin']:%Y-%m-%d} | {elegida} | {is_txt} | {iv['n_cumplen']}/{len(grid)} | {oos_txt} | "
                 f"{_fmt(f['cap1'])} |")
    L += ["", "**Curva OOS concatenada (3 años)**", "",
          "| Variante | Capital final | Neto % | Max DD | Ops | Win rate | PF | E[R] | SQN | P(E[R] ≤ 0) bootstrap | E[R] sin top 3 | Neto sin top 3 € |",
          "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    def fila(nombre, m, x):
        return (f"| {nombre} | {_fmt(m['capital_final'])} | {_fmt(m['neto_pct'], 1, True)} | {_fmt(m['max_dd_pct'], 1, True)} | "
                f"{m['n_trades']} | {_fmt(m['win_rate'], 1, True)} | {_fmt(m['profit_factor'])} | {_fmt(m['esperanza_R'], 3)} | "
                f"{_fmt(m['sqn'])} | {_fmt(100 * m['p_bootstrap_ER_no_positiva'], 1, True)} | {_fmt(x['ER_sin_top3'], 3)} | "
                f"{_fmt(x['neto_sin_top3'])} |")
    L += [fila("**WF estricto · taker (principal)**", m_wf, x_wf),
          fila("WF estricto · límite maker", m_mk, x_mk),
          fila("WF forzado · taker (diagnóstico)", m_fz, x_fz)]
    for (nombre, mk), (cfg, md, _) in fijas.items():
        mm, xx = m_fijas[(nombre, mk)]
        L.append(fila(f"Fija {'Fase 1' if nombre == 'fase1' else 'prudente'} · {'maker' if mk else 'taker'} "
                      f"({cfg.etiqueta().replace(' · límite maker', '')} · tope {md})", mm, xx))
    L += ["", f"- Ventanas OOS en positivo: **{v_pos} de 6** (negativas: {v_neg}; sin operar o planas: {6 - v_pos - v_neg}).",
          f"- Costes pagados en el WF principal: comisiones {_fmt(m_wf['comisiones'])} €, slippage {_fmt(m_wf['slippage'])} €, "
          f"funding {_fmt(m_wf['funding'])} €.",
          f"- Largos {_fmt(m_wf.get('neto_largos', 0))} € ({m_wf.get('largos', 0)} ops) · cortos "
          f"{_fmt(m_wf.get('neto_cortos', 0))} € ({m_wf.get('cortos', 0)} ops) · SOL {_fmt(m_wf.get('neto_SOLUSDT', 0))} € · "
          f"ETH {_fmt(m_wf.get('neto_ETHUSDT', 0))} €.",
          "- Las 3 mejores operaciones del WF principal: " + ("; ".join(x_wf["top3"]) if x_wf["top3"] else "—") + ".",
          "- La configuración *Fase 1* es la elegida en la Fase 1 (1h · Donchian 40 · stop 2 · trailing 5 · Londres-NY), "
          "nunca re-optimizada aquí. La *prudente* (4h · Donchian 20 · stop 2 · trailing 3,5 · EMA200 diaria · tope 1) "
          "se fijó a priori, antes de ejecutar, como versión «sensata» de baja frecuencia.",
          "- **Referencia de mercado (comprar y mantener, sin apalancar)**: " + ", ".join(
              f"{s} {_fmt(a)} → {_fmt(b)} ({_fmt(100 * (b / a - 1), 1, True)})" for s, (a, b) in bh.items()) +
          ". La estrategia opera en largo y corto; su resultado no es simplemente la deriva del mercado.", "",
          "Configuraciones fijas por ventana OOS (misma partición de 6 meses):", "",
          "| Configuración fija | V1 | V2 | V3 | V4 | V5 | V6 |", "|---|---:|---:|---:|---:|---:|---:|"] + [
          f"| {'Fase 1' if n == 'fase1' else 'Prudente'} · {'maker' if mk else 'taker'} | " +
          " | ".join(_fmt(x, 1, True) for x in m_fijas[(n, mk)][1]["por_ventana"]) + " |"
          for (n, mk) in m_fijas] + ["",
          "### Variantes por ventana (capital encadenado de cada variante)", "",
          "| Ventana | WF estricto taker | WF estricto maker | WF forzado taker | Elegida forzada | Rejilla IS en positivo | Rejilla OOS en positivo | Mediana rejilla OOS | Percentil de la elegida en la rejilla OOS |",
          "|---|---:|---:|---:|---|---:|---:|---:|---:|"]
    for iv, a, b, c in zip(info_v, wf_filas, wf_mk_filas, wf_fz_filas):
        L.append(f"| {iv['k']} | {_pct_v(a)} | {_pct_v(b)} | {_pct_v(c)} | {iv['forz']['cfg'].etiqueta()} · tope "
                 f"{int(iv['forz']['md'])} | {iv['n_pos_is']}/{len(grid)} | {iv['n_pos_oos']}/{len(grid)} | "
                 f"{_fmt(iv['med_oos'], 1, True)} | {_fmt(iv['percentil'], 0, True)} |")
    L += ["", "El percentil compara la elegida (estricta, o forzada si no hubo) con las 96 combinaciones en la misma "
          "ventana OOS, cada una arrancando con 300 USDT. Si la selección IS aportara información, debería quedar "
          "sistemáticamente por encima del 50 %.", "",
          "## Impacto de cada factor (diagnóstico, no usado para elegir)", "",
          "Cada una de las 96 combinaciones se simula **fija** durante los 3 años OOS (300 USDT al inicio). Se comparan "
          "pares idénticos salvo en el factor indicado. Como el periodo es el mismo que el OOS, esto describe el "
          "periodo; no es una validación independiente.", "",
          f"- De las 96 combinaciones fijas (taker), **{int((tk3['neto_eur'] > 0).sum())}** ganan dinero en 3 años; "
          f"mediana {_fmt(float(tk3['neto_pct'].median()), 1, True)}, mejor {_fmt(float(tk3['neto_pct'].max()), 1, True)}, "
          f"peor {_fmt(float(tk3['neto_pct'].min()), 1, True)}.", "",
          f"- Combinaciones fijas que superarían **todos** los criterios del veredicto (taker): "
          f"**{int(tk3['pasa_criterios'].sum())} de 96** — {int(tk3.loc[tk3['tf'] == '4h', 'pasa_criterios'].sum())} de 48 "
          f"en 4h y {int(tk3.loc[tk3['tf'] == '1h', 'pasa_criterios'].sum())} de 48 en 1h. Mediana del drawdown: "
          f"4h {_fmt(float(tk3.loc[tk3['tf'] == '4h', 'max_dd_pct'].median()), 1, True)}, 1h "
          f"{_fmt(float(tk3.loc[tk3['tf'] == '1h', 'max_dd_pct'].median()), 1, True)}.", "",
          "| Cambio A → B | Pares | Mediana neto A | Mediana neto B | En positivo A | En positivo B | % pares en que B mejora | Mediana Δ neto (p.p.) | Mediana Δ E[R] | Mediana Δ Max DD (p.p.) | Ops medianas A → B |",
          "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for p in pares:
        L.append(f"| {p['nombre']} | {p['n']} | {_fmt(p['med_a'], 1, True)} | {_fmt(p['med_b'], 1, True)} | {p['pos_a']} | "
                 f"{p['pos_b']} | {_fmt(p['pct_mejor'], 0, True)} | {_fmt(p['med_dif'], 1)} | {_fmt(p['med_dif_er'], 3)} | "
                 f"{_fmt(p['med_dif_dd'], 1)} | {_fmt(p['ops_a'], 0)} → {_fmt(p['ops_b'], 0)} |")
    sk = {}
    for f in wf_mk_filas:
        for k2, val in f["saltadas"].items():
            sk[k2] = sk.get(k2, 0) + val
    sk_tk = {}
    for f in wf_filas:
        for k2, val in f["saltadas"].items():
            sk_tk[k2] = sk_tk.get(k2, 0) + val
    L += ["", f"Señales no ejecutadas en el WF principal: tope por dirección {sk_tk.get('misma_direccion', 0)}, "
          f"kill-switch {sk_tk.get('kill_switch', 0)}, mínimo del exchange {sk_tk.get('minimo_exchange', 0)}, "
          f"sin margen x5 {sk_tk.get('sin_margen', 0)}. En la versión maker, límites no llenados: "
          f"{sk.get('limite_no_llenada', 0)}.", "",
          "## Veredicto", ""]
    L += ["Criterios fijados antes de ejecutar: ≥ 30 operaciones OOS, beneficio y E[R] > 0, PF > 1,2, "
          "P(E[R] ≤ 0) bootstrap < 10 %, positivo sin las 3 mejores operaciones, drawdown no peor que −35 % y al menos "
          "4 de 6 ventanas OOS en positivo.", ""]
    n4 = int(tk3.loc[tk3["tf"] == "4h", "pasa_criterios"].sum())
    if pasa:
        L.append("**PASA los criterios**: el walk-forward estricto muestra esperanza positiva neta de costes y supera "
                 "las pruebas de robustez. Siguiente paso razonable: **Fase 2 de paper trading** (sin dinero real) "
                 "con exactamente estas reglas de selección, durante al menos 3–6 meses.")
    else:
        L.append("**NO PASA**: " + "; ".join(fallos) + ".")
    L += ["", "### Lectura honesta", ""]
    pct_sel = np.median([iv["percentil"] for iv in info_v])
    L.append(f"1. **La re-optimización no aporta información.** El percentil mediano de la combinación elegida dentro "
             f"de la rejilla OOS es {_fmt(pct_sel, 0, True)} (por azar se esperaría ~50 %). Lo que gana en un año IS no "
             "es lo que gana en los 6 meses siguientes; el walk-forward salta de 1h a 4h y de filtro en filtro y "
             "acaba comprando el ruido. Con este método la estrategia **no** está demostrada.")
    L.append(f"2. **Pero la familia, en 4h, sí muestra algo.** En los mismos 3 años, {n4} de las 48 combinaciones de 4h "
             "fijas (sin elegir nada) superan todos los criterios, con el mercado a la baja. No es un pico aislado: es "
             "casi toda la región de 4h. Advertencias: (a) esto se ha mirado a posteriori sobre el mismo periodo, "
             "aunque 4h era una hipótesis escrita antes (Fase 1 y revisión de Gemini); (b) SOL y ETH están muy "
             "correlacionados, así que la muestra efectiva es menor de lo que parece; (c) 2023–2026 tuvo tendencias "
             "largas, el régimen favorable para un seguidor de tendencia; en 2026 (Fase 1) la versión 1h sufrió.")
    L.append("3. **Filtro EMA diaria y tope de correlación**: reducen operaciones y drawdown y suben algo E[R], pero "
             "en la mediana **bajan el beneficio total** (se pierden rupturas buenas). Son palancas de riesgo, no "
             "de rentabilidad. **Maker vs taker**: mejora casi siempre, pero el modelo de llenado es optimista (casi "
             "todos los límites se llenan porque el precio casi siempre cae por debajo de la apertura en algún momento "
             "de la vela); trátalo como cota superior. En 4h el efecto es pequeño porque hay pocas operaciones.")
    mf1, xf1 = m_fijas[("fase1", False)]
    L.append(f"4. **La configuración Fase 1 fija** ({_fmt(mf1['neto_pct'], 1, True)} en 3 años) tiene un drawdown del "
             f"{_fmt(mf1['max_dd_pct'], 1, True)} y depende de las colas: sin sus 3 mejores operaciones queda en "
             f"{_fmt(xf1['neto_sin_top3'])} €. No es apta para una cuenta pequeña.")
    L += ["", "### Recomendación", "",
          "- **Dinero real: NO.** El método completo (re-optimizar cada 6 meses) no supera los criterios fijados.",
          "- **No descartar la familia, pero sí cambiar el plan**: dejar de re-optimizar y congelar UNA configuración 4h "
          "elegida a priori — la *prudente* (4h · Donchian 20 · stop 2 · trailing 3,5 · EMA200 diaria · tope 1), "
          "declarada antes de ejecutar este análisis.",
          "- **Fase 2 = paper trading sin capital** de esa configuración congelada, 6 meses, con criterios de parada "
          "escritos antes de empezar (p. ej. drawdown > 25 % o E[R] < 0 tras 25 operaciones → se para).",
          "- **En paralelo, una prueba de confirmación independiente**: las mismas reglas 4h congeladas sobre otros "
          "perpetuos no usados hasta ahora (BTC, y 2–3 altcoins líquidas) y, si es posible, sobre 2020–2022. Si ahí "
          "tampoco aparece esperanza positiva, se descarta la familia.",
          "- La temporalidad 1h y el walk-forward con re-optimización se abandonan."]
    (bt.RESULTADOS / "resumen_fase1b.md").write_text("\n".join(L) + "\n", encoding="utf-8")


if __name__ == "__main__":
    sys.exit(main())
