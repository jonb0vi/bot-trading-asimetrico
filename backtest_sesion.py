"""
Fase 1C — Backtest intradía de sesión (100 % plano al irse a dormir).

Regla operativa pedida por Edgar:
- El bot opera solo durante la jornada activa (07:00–21:00 UTC ≈ 08:00–22:00 España).
- Cierre forzoso de TODAS las posiciones a las 21:00 UTC (sin riesgo nocturno).
- Máximo 1 operación por símbolo al día para evitar que las comisiones destruyan
  la cuenta como ocurrió con Donchian 15m en la Fase 1.
- Mismo rigor anti look-ahead que backtest.py: señal al cierre de t, entrada en
  apertura de t+1 + slippage, stop intravela conservador, riesgo 2 % real (6 €),
  apalancamiento máx. x5, comisiones taker 0,05 %/lado + slippage 0,05 %/lado.

Tres familias de sesión evaluadas en IS (8 meses) vs OOS (4 meses) sobre SOLUSDT y ETHUSDT (15m):
1. ORB_NY: Opening Range Breakout de Nueva York (rango 13:30–14:30 UTC, entradas 14:30–18:30 UTC).
2. ASIAN_BO: Ruptura del rango asiático (rango 00:00–07:00 UTC, entradas 07:00–18:00 UTC).
3. SQUEEZE_15M: Compresión intradía (ATR < media) + ruptura 4h (16 velas) con volumen, 07:00–18:00 UTC.
"""
from __future__ import annotations

import itertools
import json
import math
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from backtest import (
    BASE,
    DATOS,
    RESULTADOS,
    SIMBOLOS,
    Costes,
    Posicion,
    Resultado,
    Riesgo,
    _redondear_cantidad,
    atr_wilder,
    cargar_filtros,
    cargar_velas,
    metricas,
    regimen_diario,
)

NS_DIA = 86_400_000_000_000


@dataclass(frozen=True)
class ConfigSesion:
    familia: str                  # "ORB_NY" | "ASIAN_BO" | "SQUEEZE_15M"
    atr_stop: float = 1.5         # stop inicial en múltiplos de ATR(14) 15m
    atr_trail: float = 3.0        # trailing stop en múltiplos de ATR(14) 15m (0 = solo cierre 21:00)
    ema_diaria: int = 0           # 0 = sin filtro macro, 50 o 200 = EMA diaria día anterior cerrado
    max_pos_misma_dir: int = 1    # 1 = evita duplicar riesgo correlacionado SOL+ETH
    hora_cierre_utc: int = 21     # cierre forzoso a las 21:00 UTC (22:00 España)

    def etiqueta(self) -> str:
        tr = f"trail {self.atr_trail}×ATR" if self.atr_trail > 0 else "hold hasta 21h"
        ema = f"EMA{self.ema_diaria}d" if self.ema_diaria else "sin EMA"
        return f"{self.familia} · stop {self.atr_stop}×ATR · {tr} · {ema} · tope {self.max_pos_misma_dir}"


def preparar_senales_sesion(df_15m: pd.DataFrame, df_1d: pd.DataFrame, cfg: ConfigSesion) -> pd.DataFrame:
    """Calcula indicadores y señales 15m sin look-ahead para la familia indicada."""
    out = df_15m.copy()
    out["atr"] = atr_wilder(df_15m, 14)
    vol_media = df_15m["volume"].rolling(20).mean().shift(1)
    vol_ok = df_15m["volume"] >= 1.3 * vol_media

    horas = df_15m.index.hour
    minutos = df_15m.index.minute
    hm = horas * 60 + minutos  # minutos desde 00:00 UTC
    fechas = df_15m.index.normalize()

    if cfg.familia == "ORB_NY":
        # Rango de apertura NY: velas 13:30, 13:45, 14:00, 14:15 UTC (cierre 14:30)
        en_rango = (hm >= 13 * 60 + 30) & (hm < 14 * 60 + 30)
        rango_hi = df_15m["high"].where(en_rango).groupby(fechas).transform("max")
        rango_lo = df_15m["low"].where(en_rango).groupby(fechas).transform("min")
        # Solo usar el rango DESPUÉS de las 14:30 UTC (cuando ya está 100 % cerrado)
        ventana = (hm >= 14 * 60 + 30) & (hm < 18 * 60 + 30)
        largo = ventana & (df_15m["close"] > rango_hi) & (rango_hi.notna())
        corto = ventana & (df_15m["close"] < rango_lo) & (rango_lo.notna())
    elif cfg.familia == "ASIAN_BO":
        # Rango asiático: velas 00:00..06:45 UTC (cierre 07:00 UTC)
        en_rango = hm < 7 * 60
        rango_hi = df_15m["high"].where(en_rango).groupby(fechas).transform("max")
        rango_lo = df_15m["low"].where(en_rango).groupby(fechas).transform("min")
        ventana = (hm >= 7 * 60) & (hm < 18 * 60)
        largo = ventana & (df_15m["close"] > rango_hi) & vol_ok & (rango_hi.notna())
        corto = ventana & (df_15m["close"] < rango_lo) & vol_ok & (rango_lo.notna())
    elif cfg.familia == "SQUEEZE_15M":
        # Compresión previa (ATR anterior < media 96 velas = 24h) + ruptura de las últimas 16 velas (4h)
        atr_media = out["atr"].rolling(96).mean().shift(1)
        comprimido = out["atr"].shift(1) < atr_media
        canal_hi = df_15m["high"].rolling(16).max().shift(1)
        canal_lo = df_15m["low"].rolling(16).min().shift(1)
        ventana = (hm >= 7 * 60) & (hm < 18 * 60)
        largo = ventana & comprimido & (df_15m["close"] > canal_hi) & vol_ok
        corto = ventana & comprimido & (df_15m["close"] < canal_lo) & vol_ok
    else:
        raise ValueError(f"Familia desconocida: {cfg.familia}")

    valido = out["atr"].notna()
    if cfg.ema_diaria > 0:
        reg_intradia = regimen_diario(df_15m.index, df_1d, cfg.ema_diaria).to_numpy()
        largo = largo & (reg_intradia == 1)
        corto = corto & (reg_intradia == -1)

    out["senal"] = np.where(largo & valido, 1, np.where(corto & valido, -1, 0))
    return out


def simular_sesion(
    frames: dict[str, pd.DataFrame],
    cfg: ConfigSesion,
    costes: Costes = Costes(),
    riesgo: Riesgo = Riesgo(),
    filtros: dict | None = None,
) -> Resultado:
    """Motor vela a vela con cierre forzoso a cfg.hora_cierre_utc y máx. 1 trade/día por símbolo."""
    simbolos = list(frames)
    indice = frames[simbolos[0]].index
    n = len(indice)
    filtros = filtros or {}
    fee, slip = costes.comision, costes.slippage

    col = {
        s: {c: frames[s][c].to_numpy(dtype=float).tolist() for c in ("open", "high", "low", "close", "atr")}
        for s in simbolos
    }
    sen = {s: frames[s]["senal"].to_numpy().tolist() for s in simbolos}
    ns = indice.as_unit("ns").asi8
    dias = (ns // NS_DIA).tolist()
    horas = indice.hour.to_numpy().tolist()
    minutos = indice.minute.to_numpy().tolist()

    capital = riesgo.capital_inicial
    posiciones: dict[str, Posicion | None] = {s: None for s in simbolos}
    pendientes: dict[str, tuple | None] = {s: None for s in simbolos}
    trades: list[dict] = []
    equity = [0.0] * n
    saltadas = {"kill_switch": 0, "minimo_exchange": 0, "sin_margen": 0, "tope_direccion": 0, "ya_opero_hoy": 0}
    dia_actual, capital_inicio_dia, bloqueado = None, capital, False
    opero_hoy: dict[str, bool] = {s: False for s in simbolos}

    def comprobar_kill():
        nonlocal bloqueado
        if capital - capital_inicio_dia <= -riesgo.kill_switch_pct * capital_inicio_dia:
            bloqueado = True

    def cerrar(p: Posicion, i: int, precio_ref: float, motivo: str):
        nonlocal capital
        precio = precio_ref * (1 - p.direccion * slip)
        bruto = p.cantidad * (precio - p.precio_entrada) * p.direccion
        com_salida = p.cantidad * precio * fee
        capital += bruto - com_salida
        neto = bruto - p.comision_entrada - com_salida
        trades.append({
            "simbolo": p.simbolo,
            "direccion": "largo" if p.direccion == 1 else "corto",
            "senal_utc": p.t_senal,
            "entrada_utc": p.t_entrada,
            "salida_utc": indice[i],
            "velas": i - p.i_entrada + 1,
            "precio_entrada": p.precio_entrada,
            "stop_inicial": p.stop_inicial,
            "precio_salida": precio,
            "cantidad": p.cantidad,
            "apalancamiento": p.cantidad * p.precio_entrada / p.capital_entrada,
            "motivo_salida": motivo,
            "pnl_bruto": bruto,
            "comisiones": p.comision_entrada + com_salida,
            "slippage_coste": p.slippage_entrada + p.cantidad * abs(precio - precio_ref),
            "funding": 0.0,
            "pnl_neto": neto,
            "riesgo_eur": p.riesgo_eur,
            "R": neto / p.riesgo_eur,
            "capital_tras": capital,
        })

    for i in range(n):
        t = indice[i]
        if dias[i] != dia_actual:
            dia_actual, capital_inicio_dia, bloqueado = dias[i], capital, False
            opero_hoy = {s: False for s in simbolos}
            pendientes = {s: None for s in simbolos}

        # 1) Entradas pendientes en apertura de vela i (solo antes de hora de cierre)
        for s in simbolos:
            pend = pendientes[s]
            if pend is None:
                continue
            pendientes[s] = None
            if horas[i] >= cfg.hora_cierre_utc:
                continue
            direccion, atr_senal, cierre_senal, t_senal = pend
            if bloqueado:
                saltadas["kill_switch"] += 1
                continue
            if opero_hoy[s]:
                saltadas["ya_opero_hoy"] += 1
                continue
            abiertas_dir = sum(1 for p in posiciones.values() if p is not None and p.direccion == direccion)
            if abiertas_dir >= cfg.max_pos_misma_dir:
                saltadas["tope_direccion"] += 1
                continue
            ref = col[s]["open"][i]
            precio = ref * (1 + direccion * slip)
            dist = cfg.atr_stop * atr_senal
            if dist <= 0:
                continue
            riesgo_obj = riesgo.riesgo_pct * capital
            cantidad = riesgo_obj / dist
            nocional_abierto = sum(p.cantidad * col[p.simbolo]["open"][i] for p in posiciones.values() if p is not None)
            margen_nocional = riesgo.apalancamiento_max * capital - nocional_abierto
            cantidad = min(cantidad, max(margen_nocional, 0.0) / cierre_senal)
            f = filtros.get(s, {})
            cantidad = _redondear_cantidad(cantidad, f.get("step_size", 0.0))
            if cantidad <= 0:
                saltadas["sin_margen"] += 1
                continue
            if cantidad < f.get("min_qty", 0.0) or cantidad * precio < f.get("min_notional", 0.0):
                saltadas["minimo_exchange"] += 1
                continue
            com = cantidad * precio * fee
            capital -= com
            stop = precio - direccion * dist
            riesgo_real = cantidad * dist
            posiciones[s] = Posicion(
                simbolo=s, direccion=direccion, t_senal=t_senal, t_entrada=t, i_entrada=i,
                precio_ref_entrada=ref, precio_entrada=precio, cantidad=cantidad,
                stop_inicial=stop, stop=stop, extremo=precio, riesgo_eur=riesgo_real,
                riesgo_objetivo=riesgo_obj,
                capital_entrada=capital + com, comision_entrada=com,
                slippage_entrada=cantidad * abs(precio - ref),
            )
            opero_hoy[s] = True
            comprobar_kill()

        # 2) Stops intravela (conservador)
        for s in simbolos:
            p = posiciones[s]
            if p is None:
                continue
            o, h, l = col[s]["open"][i], col[s]["high"][i], col[s]["low"][i]
            if p.direccion == 1 and l <= p.stop:
                ref = min(o, p.stop)
            elif p.direccion == -1 and h >= p.stop:
                ref = max(o, p.stop)
            else:
                continue
            motivo = "stop_inicial" if p.stop == p.stop_inicial else "trailing_stop"
            cerrar(p, i, ref, motivo)
            posiciones[s] = None
            comprobar_kill()

        # 3) Cierre forzoso al final de la sesión (21:00 UTC → vela 20:45 cierra a las 21:00)
        es_fin_sesion = (horas[i] == cfg.hora_cierre_utc - 1 and minutos[i] == 45) or (horas[i] >= cfg.hora_cierre_utc)
        if es_fin_sesion:
            for s in simbolos:
                p = posiciones[s]
                if p is not None:
                    cerrar(p, i, col[s]["close"][i], "cierre_sesion")
                    posiciones[s] = None
                    comprobar_kill()

        # 4) Trailing al cierre + MTM
        mtm = capital
        for s in simbolos:
            p = posiciones[s]
            if p is None:
                continue
            c, a = col[s]["close"][i], col[s]["atr"][i]
            if cfg.atr_trail > 0:
                if p.direccion == 1:
                    p.extremo = max(p.extremo, col[s]["high"][i])
                    if not math.isnan(a):
                        p.stop = max(p.stop, p.extremo - cfg.atr_trail * a)
                else:
                    p.extremo = min(p.extremo, col[s]["low"][i])
                    if not math.isnan(a):
                        p.stop = min(p.stop, p.extremo + cfg.atr_trail * a)
            mtm += p.cantidad * (c - p.precio_entrada) * p.direccion
        equity[i] = mtm

        # 5) Señales al cierre de i → entrada en apertura de i+1
        if i < n - 1 and not es_fin_sesion:
            for s in simbolos:
                d = sen[s][i]
                if d != 0 and posiciones[s] is None and not opero_hoy[s] and not math.isnan(col[s]["atr"][i]):
                    pendientes[s] = (int(d), col[s]["atr"][i], col[s]["close"][i], t)

    # Cierre final si quedara algo abierto
    for s in simbolos:
        p = posiciones[s]
        if p is not None:
            cerrar(p, n - 1, col[s]["close"][n - 1], "fin_periodo")
            posiciones[s] = None
    if n:
        equity[-1] = capital
    return Resultado(trades=trades, equity=pd.Series(equity, index=indice), saltadas=saltadas,
                     capital_inicial=riesgo.capital_inicial)


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    RESULTADOS.mkdir(exist_ok=True)
    velas_15m = {s: cargar_velas(s, "15m") for s in SIMBOLOS}
    velas_1d = {s: cargar_velas(s, "1d") for s in SIMBOLOS}
    filtros = cargar_filtros()

    comun = velas_15m[SIMBOLOS[0]].index.intersection(velas_15m[SIMBOLOS[1]].index)
    ini = comun[0]
    fin = comun[-1] + pd.Timedelta(minutes=15)
    corte = ini + pd.DateOffset(months=8)
    print(f"Intradía 15m (flat 21:00 UTC): IS {ini:%Y-%m-%d} -> {corte:%Y-%m-%d} | OOS {corte:%Y-%m-%d} -> {fin:%Y-%m-%d}")

    grid = [
        ConfigSesion(familia=fam, atr_stop=st, atr_trail=tr, ema_diaria=ema, max_pos_misma_dir=tope)
        for fam, st, tr, ema, tope in itertools.product(
            ["ORB_NY", "ASIAN_BO", "SQUEEZE_15M"],
            [1.5, 2.5],
            [0.0, 2.5, 4.0],
            [0, 50, 200],
            [1],
        )
    ]

    cache: dict = {}

    def get_frames(cfg: ConfigSesion, a: pd.Timestamp, b: pd.Timestamp):
        k = (cfg.familia, cfg.ema_diaria)
        if k not in cache:
            cache[k] = {s: preparar_senales_sesion(velas_15m[s], velas_1d[s], cfg) for s in SIMBOLOS}
        idx = comun[(comun >= a) & (comun < b)]
        return {s: cache[k][s].loc[idx] for s in SIMBOLOS}

    filas_is = []
    for k, cfg in enumerate(grid, 1):
        res = simular_sesion(get_frames(cfg, ini, corte), cfg, filtros=filtros)
        m = metricas(res)
        filas_is.append({"cfg": cfg, **m})
        print(f"\r  rejilla IS {k}/{len(grid)}", end="", flush=True)
    print()

    df_is = pd.DataFrame(filas_is)
    # Evaluar también top 1 de cada familia (elegido solo en IS por SQN con >= 25 ops) en OOS
    elegidas = []
    for fam in ["ORB_NY", "ASIAN_BO", "SQUEEZE_15M"]:
        sub = df_is[(df_is["cfg"].map(lambda c: c.familia) == fam) & (df_is["n_trades"] >= 25)]
        if sub.empty:
            sub = df_is[df_is["cfg"].map(lambda c: c.familia) == fam]
        best = sub.sort_values("sqn", ascending=False).iloc[0]
        cfg = best["cfg"]
        res_is = simular_sesion(get_frames(cfg, ini, corte), cfg, filtros=filtros)
        res_oos = simular_sesion(get_frames(cfg, corte, fin), cfg, filtros=filtros)
        res_oos_0 = simular_sesion(get_frames(cfg, corte, fin), cfg, costes=Costes(0.0, 0.0, 0.0), filtros=filtros)
        elegidas.append({
            "familia": fam,
            "cfg": cfg,
            "is": best.to_dict(),
            "oos": metricas(res_oos),
            "oos_sin_costes": metricas(res_oos_0),
            "res_is": res_is,
            "res_oos": res_oos,
        })

    # Resumen por familia en IS y OOS de toda la rejilla (diagnóstico)
    diag = []
    for fam in ["ORB_NY", "ASIAN_BO", "SQUEEZE_15M"]:
        sub_is = df_is[df_is["cfg"].map(lambda c: c.familia) == fam]
        oos_nets = []
        for cfg in sub_is["cfg"]:
            oos_nets.append(metricas(simular_sesion(get_frames(cfg, corte, fin), cfg, filtros=filtros))["neto_pct"])
        diag.append({
            "familia": fam,
            "is_pos": int((sub_is["neto_eur"] > 0).sum()),
            "n_cfgs": len(sub_is),
            "is_med_pct": float(sub_is["neto_pct"].median()),
            "is_best_pct": float(sub_is["neto_pct"].max()),
            "oos_pos": int(sum(x > 0 for x in oos_nets)),
            "oos_med_pct": float(np.median(oos_nets)),
            "oos_best_pct": float(max(oos_nets)),
        })

    # Guardar JSON para gráfica
    eq_out = {"familias": []}
    for e in elegidas:
        diaria_oos = e["res_oos"].equity.resample("1D").last().dropna()
        diaria_is = e["res_is"].equity.resample("1D").last().dropna()
        eq_out["familias"].append({
            "familia": e["familia"],
            "etiqueta": e["cfg"].etiqueta(),
            "is_diaria": [{"fecha": f"{t:%Y-%m-%d}", "equity": round(float(v), 2)} for t, v in diaria_is.items()],
            "oos_diaria": [{"fecha": f"{t:%Y-%m-%d}", "equity": round(float(v), 2)} for t, v in diaria_oos.items()],
        })
    (RESULTADOS / "sesion_intradia_equity.json").write_text(json.dumps(eq_out, indent=1), encoding="utf-8")

    # Escribir resumen_fase1c_sesion.md
    lines = [
        "# Fase 1C — Backtest intradía de sesión (100 % plano a las 21:00 UTC)",
        "",
        f"- **Datos reales**: Binance Futures SOLUSDT y ETHUSDT (15m), {ini:%Y-%m-%d} → {fin:%Y-%m-%d} (IS 8 m / OOS 4 m).",
        "- **Regla operativa**: el bot opera solo en horario despierto y **cierra todas las posiciones a las 21:00 UTC (22:00 España)**. Máx. 1 operación/día por símbolo, tope 1 posición en la misma dirección, riesgo real 2 % (6 €), apalancamiento máx. x5.",
        "- **Costes**: comisión taker 0,05 %/lado + slippage 0,05 %/lado (funding 0 € al no dormir con posiciones abiertas).",
        "",
        "## Panorama por familia (54 combinaciones: 18 por familia)",
        "",
        "| Familia | IS positivos | Mediana IS % | Mejor IS % | OOS positivos | Mediana OOS % | Mejor OOS % |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for d in diag:
        lines.append(
            f"| {d['familia']} | {d['is_pos']}/{d['n_cfgs']} | {d['is_med_pct']:.1f} % | {d['is_best_pct']:.1f} % | "
            f"{d['oos_pos']}/{d['n_cfgs']} | {d['oos_med_pct']:.1f} % | {d['oos_best_pct']:.1f} % |"
        )

    lines += [
        "",
        "## Mejor configuración de cada familia (elegida solo en IS por SQN)",
        "",
        "| Familia y configuración | Fase | Neto € | Neto % | Max DD % | Win rate | PF | E[R] | Ops | Comis.+Slip € | P(E[R]≤0) | OOS sin costes % |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for e in elegidas:
        m_is, m_oos, m_0 = e["is"], e["oos"], e["oos_sin_costes"]
        lines.append(
            f"| {e['cfg'].etiqueta()} | IS (8m) | {m_is['neto_eur']:.2f} | {m_is['neto_pct']:.1f} % | "
            f"{m_is['max_dd_pct']:.1f} % | {m_is['win_rate']:.1f} % | {m_is['profit_factor']:.2f} | "
            f"{m_is['esperanza_R']:.3f} | {m_is['n_trades']} | {m_is['comisiones'] + m_is['slippage']:.2f} | "
            f"{100 * m_is['p_bootstrap_ER_no_positiva']:.1f} % | — |"
        )
        lines.append(
            f"| ↳ (intacta en OOS) | OOS (4m) | {m_oos['neto_eur']:.2f} | {m_oos['neto_pct']:.1f} % | "
            f"{m_oos['max_dd_pct']:.1f} % | {m_oos['win_rate']:.1f} % | {m_oos['profit_factor']:.2f} | "
            f"{m_oos['esperanza_R']:.3f} | {m_oos['n_trades']} | {m_oos['comisiones'] + m_oos['slippage']:.2f} | "
            f"{100 * m_oos['p_bootstrap_ER_no_positiva']:.1f} % | {m_0['neto_pct']:.1f} % |"
        )

    (RESULTADOS / "resumen_fase1c_sesion.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
