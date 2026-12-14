"""
Backtest evento-a-evento (vela a vela) de una estrategia asimétrica de ruptura de
volatilidad (Donchian + filtro volumen/ATR, stop inicial ATR + trailing ATR, sin
take-profit) sobre los perpetuos SOLUSDT y ETHUSDT, con una sola cuenta de 300 USDT
(se asume 1 € ≈ 1 USDT; todas las cifras monetarias están en USDT).

Reglas anti look-ahead
- Los indicadores de la vela t solo usan datos hasta el CIERRE de t (el canal Donchian
  usa las N velas anteriores, sin incluir t).
- La señal se evalúa al cierre de t; la entrada se ejecuta en la APERTURA de t+1 con
  slippage desfavorable.
- El stop vigente durante una vela es el fijado al cierre de la vela anterior. Si en una
  vela se toca el stop, se sale en el stop aunque la misma vela haya marcado un extremo
  favorable (el máximo/mínimo de esa vela NO mueve el trailing antes de comprobar el stop).
- Si la vela abre ya más allá del stop (gap), la salida es en la apertura (peor precio).

Costes: comisión taker 0,05 % por lado, slippage 0,05 % por lado, funding histórico real
(o −0,01 % cada 8 h en contra si no hay histórico). Con `orden_limite=True` la ENTRADA es
una orden límite maker (0,02 %, sin slippage) que solo se llena si el precio la atraviesa
en la vela t+1; las salidas (stops) siguen siendo taker + slippage.

Fase 1B (2026-12-14): temporalidad 4h, R sobre el riesgo REAL tras redondeo y tope x5,
filtro macro diario (EMA de cierres diarios ya cerrados), tope de posiciones simultáneas
en la misma dirección (SOL/ETH correlacionados) y entrada con orden límite.

Uso:
    python backtest.py            # rejilla IS, selección, evaluación OOS e informes
"""
from __future__ import annotations

import itertools
import json
import math
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parent
DATOS = BASE / "datos"
RESULTADOS = BASE / "resultados"
SIMBOLOS = ["SOLUSDT", "ETHUSDT"]
TF_MINUTOS = {"15m": 15, "1h": 60, "4h": 240}
NS_DIA = 86_400_000_000_000


# =========================================================================== parámetros
@dataclass(frozen=True)
class Config:
    timeframe: str = "1h"
    donchian: int = 40            # velas del canal (anteriores a la de señal)
    atr_stop: float = 2.0         # stop inicial = entrada ∓ atr_stop·ATR
    atr_trail: float = 3.5        # trailing = extremo favorable ∓ atr_trail·ATR
    sesion: bool = False          # True: solo entradas con apertura 07:00–21:00 UTC
    atr_period: int = 14
    vol_period: int = 20          # media de volumen de las velas anteriores
    vol_mult: float = 1.5         # volumen de la vela de ruptura ≥ 1,5× su media
    atr_regimen: int = 100        # ATR actual ≥ media de ATR de 100 velas (expansión)
    largos: bool = True
    cortos: bool = True
    ema_diaria: int = 0           # 0 = sin filtro; N>0: largos solo si cierre diario de AYER > EMA_N diaria
    orden_limite: bool = False    # entrada maker con límite al cierre de la vela de señal

    def etiqueta(self) -> str:
        ses = "Lon-NY" if self.sesion else "24/7"
        txt = (f"{self.timeframe} · Donchian {self.donchian} · stop {self.atr_stop}×ATR · "
               f"trailing {self.atr_trail}×ATR · {ses}")
        if self.ema_diaria:
            txt += f" · EMA{self.ema_diaria}d"
        if self.orden_limite:
            txt += " · límite maker"
        return txt


@dataclass(frozen=True)
class Costes:
    comision: float = 0.0005          # taker, por lado
    comision_maker: float = 0.0002    # entrada con orden límite (sin slippage)
    slippage: float = 0.0005          # por lado, siempre en contra
    funding_defecto: float = 0.0001   # si no hay histórico: se paga cada 8 h en contra


@dataclass(frozen=True)
class Riesgo:
    capital_inicial: float = 300.0
    riesgo_pct: float = 0.02          # 2 % del capital realizado actual
    apalancamiento_max: float = 5.0   # nocional total abierto ≤ 5 × capital
    kill_switch_pct: float = 0.06     # pérdida realizada del día UTC ≥ 6 % → sin entradas
    max_pos_misma_dir: int = 2        # posiciones simultáneas máx. en la misma dirección (1 = tope correlación)


@dataclass
class Posicion:
    simbolo: str
    direccion: int
    t_senal: pd.Timestamp
    t_entrada: pd.Timestamp
    i_entrada: int
    precio_ref_entrada: float
    precio_entrada: float
    cantidad: float
    stop_inicial: float
    stop: float
    extremo: float
    riesgo_eur: float                 # riesgo REAL: cantidad · distancia al stop
    riesgo_objetivo: float            # riesgo pretendido (2 % del capital) antes de redondeo/tope
    capital_entrada: float
    comision_entrada: float
    slippage_entrada: float
    funding: float = 0.0
    tipo_entrada: str = "taker"


@dataclass
class Resultado:
    trades: list[dict]
    equity: pd.Series                 # MTM al cierre de cada vela
    saltadas: dict = field(default_factory=dict)
    capital_inicial: float = 300.0


# =========================================================================== datos
def cargar_velas(simbolo: str, timeframe: str) -> pd.DataFrame:
    df = pd.read_csv(DATOS / f"{simbolo}_{timeframe}.csv")
    df.index = pd.DatetimeIndex(pd.to_datetime(df["open_time"], unit="ms", utc=True)).as_unit("ns")
    return df[["open", "high", "low", "close", "volume"]].astype(float)


def cargar_funding(simbolo: str) -> pd.DataFrame | None:
    ruta = DATOS / f"{simbolo}_funding.csv"
    if not ruta.exists():
        return None
    df = pd.read_csv(ruta)
    df.index = pd.DatetimeIndex(pd.to_datetime(df["funding_time"], unit="ms", utc=True)).as_unit("ns")
    return df[["funding_rate", "mark_price"]]


def cargar_filtros() -> dict:
    ruta = DATOS / "exchange_info.json"
    return json.loads(ruta.read_text(encoding="utf-8")) if ruta.exists() else {}


# =========================================================================== indicadores
def atr_wilder(df: pd.DataFrame, n: int) -> pd.Series:
    prev = df["close"].shift(1)
    tr = pd.concat([df["high"] - df["low"], (df["high"] - prev).abs(),
                    (df["low"] - prev).abs()], axis=1).max(axis=1)
    tr.iloc[0] = df["high"].iloc[0] - df["low"].iloc[0]
    atr = tr.ewm(alpha=1 / n, adjust=False).mean()   # causal: solo pasado y presente
    atr.iloc[: n] = np.nan                           # calentamiento
    return atr


def regimen_diario(intradia_idx: pd.DatetimeIndex, diario: pd.DataFrame, n: int) -> pd.Series:
    """Régimen macro para cada vela intradía: +1 alcista, −1 bajista, 0 sin dato (calentamiento).

    Se calcula SOLO con velas diarias ya cerradas: para una vela intradía del día UTC D se usa
    el cierre del día D−1 y la EMA_n de cierres diarios hasta D−1 (``.shift(1)``). Nada del día
    en curso interviene, aunque la vela intradía sea la última de ese día.
    """
    cierre = diario["close"]
    ema = cierre.ewm(span=n, adjust=False, min_periods=n).mean()
    reg = pd.Series(np.where(cierre > ema, 1, np.where(cierre < ema, -1, 0)), index=diario.index)
    reg[ema.isna()] = 0
    reg = reg.shift(1)                                   # día D usa el estado al cierre de D−1
    dia = intradia_idx.floor("1D")
    return pd.Series(reg.reindex(dia).fillna(0).to_numpy(dtype=int), index=intradia_idx)


def calcular_senales(df: pd.DataFrame, cfg: Config, diario: pd.DataFrame | None = None) -> pd.DataFrame:
    """Añade 'atr' y 'senal' (+1 largo, −1 corto, 0 nada) evaluados al CIERRE de cada vela.

    Con ``cfg.ema_diaria > 0`` hace falta ``diario`` (velas 1d) para el filtro macro.
    """
    out = df.copy()
    out["atr"] = atr_wilder(df, cfg.atr_period)
    canal_sup = df["high"].rolling(cfg.donchian).max().shift(1)   # velas t−N … t−1
    canal_inf = df["low"].rolling(cfg.donchian).min().shift(1)
    vol_media = df["volume"].rolling(cfg.vol_period).mean().shift(1)
    vol_ok = df["volume"] >= cfg.vol_mult * vol_media
    atr_ok = out["atr"] >= out["atr"].rolling(cfg.atr_regimen).mean()
    filtro = vol_ok & atr_ok & out["atr"].notna()
    if cfg.sesion:
        hora_entrada = (df.index + pd.Timedelta(minutes=TF_MINUTOS[cfg.timeframe])).hour
        filtro &= (hora_entrada >= 7) & (hora_entrada < 21)
    largo = cfg.largos & (df["close"] > canal_sup) & filtro
    corto = cfg.cortos & (df["close"] < canal_inf) & filtro
    if cfg.ema_diaria:
        if diario is None:
            raise ValueError("ema_diaria > 0 requiere las velas diarias")
        reg = regimen_diario(df.index, diario, cfg.ema_diaria)
        out["regimen"] = reg
        largo &= reg == 1
        corto &= reg == -1
    out["senal"] = np.where(largo, 1, np.where(corto, -1, 0))
    return out


# =========================================================================== motor
def _redondear_cantidad(q: float, paso: float) -> float:
    if paso <= 0:
        return q
    return math.floor(q / paso + 1e-9) * paso


def simular(frames: dict[str, pd.DataFrame], cfg: Config, costes: Costes = Costes(),
            riesgo: Riesgo = Riesgo(), funding: dict[str, pd.DataFrame | None] | None = None,
            filtros: dict | None = None) -> Resultado:
    """Simula la cartera vela a vela.

    frames: {símbolo: DataFrame con open, high, low, close, atr, senal} ya recortado al
    periodo a simular (los indicadores pueden venir calculados con historia previa).
    funding: {símbolo: DataFrame funding_rate/mark_price indexado por hora} o None
    (None ⇒ −costes.funding_defecto cada 8 h en contra de la posición).
    """
    simbolos = list(frames)
    indice = frames[simbolos[0]].index
    for s in simbolos[1:]:
        if not frames[s].index.equals(indice):
            raise ValueError("Los símbolos deben compartir el mismo índice temporal")
    n = len(indice)
    filtros = filtros or {}
    fee, slip = costes.comision, costes.slippage

    col = {s: {c: frames[s][c].to_numpy(dtype=float).tolist() for c in ("open", "high", "low", "close", "atr")}
           for s in simbolos}
    sen = {s: frames[s]["senal"].to_numpy().tolist() for s in simbolos}
    ns = indice.as_unit("ns").asi8                   # pandas 3 puede usar ms: normalizar a ns
    dias = (ns // NS_DIA).tolist()

    # Funding por índice de vela (la vela cuya apertura contiene el instante de funding).
    tf_ns = int(ns[1] - ns[0]) if n > 1 else 1
    fund: dict[str, dict[int, tuple[float, float]]] = {}
    for s in simbolos:
        fdf = None if funding is None else funding.get(s)
        fund[s] = {}
        if fdf is not None and len(fdf):
            f_ns = fdf.index.as_unit("ns").asi8
            pos_i = np.searchsorted(ns, f_ns, side="right") - 1
            for k, i in enumerate(pos_i):
                if 0 <= i < n and f_ns[k] - ns[i] < tf_ns:
                    fund[s][int(i)] = (float(fdf["funding_rate"].iat[k]), float(fdf["mark_price"].iat[k]))
        else:  # conservador: −0,01 % cada 8 h, siempre en contra
            horas = indice.hour.to_numpy()
            minutos = indice.minute.to_numpy()
            for i in np.flatnonzero((horas % 8 == 0) & (minutos == 0)):
                fund[s][int(i)] = (None, float("nan"))  # tasa None ⇒ siempre en contra

    capital = riesgo.capital_inicial
    posiciones: dict[str, Posicion | None] = {s: None for s in simbolos}
    pendientes: dict[str, tuple | None] = {s: None for s in simbolos}
    trades: list[dict] = []
    equity = [0.0] * n
    saltadas = {"kill_switch": 0, "minimo_exchange": 0, "sin_margen": 0, "misma_direccion": 0,
                "limite_no_llenada": 0}
    dia_actual, capital_inicio_dia, bloqueado = None, capital, False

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
        neto = bruto - p.comision_entrada - com_salida - p.funding
        trades.append({
            "simbolo": p.simbolo, "direccion": "largo" if p.direccion == 1 else "corto",
            "senal_utc": p.t_senal, "entrada_utc": p.t_entrada, "salida_utc": indice[i],
            "velas": i - p.i_entrada + 1, "precio_ref_entrada": p.precio_ref_entrada,
            "precio_entrada": p.precio_entrada, "stop_inicial": p.stop_inicial,
            "precio_ref_salida": precio_ref, "precio_salida": precio, "cantidad": p.cantidad,
            "nocional_entrada": p.cantidad * p.precio_entrada,
            "apalancamiento": p.cantidad * p.precio_entrada / p.capital_entrada,
            "motivo_salida": motivo, "pnl_bruto": bruto,
            "comisiones": p.comision_entrada + com_salida,
            "slippage_coste": p.slippage_entrada + p.cantidad * abs(precio - precio_ref),
            "funding": p.funding, "pnl_neto": neto, "riesgo_eur": p.riesgo_eur,
            "riesgo_objetivo": p.riesgo_objetivo, "tipo_entrada": p.tipo_entrada,
            "R": neto / p.riesgo_eur, "capital_tras": capital,
        })

    for i in range(n):
        t = indice[i]
        if dias[i] != dia_actual:
            dia_actual, capital_inicio_dia, bloqueado = dias[i], capital, False

        # 1) Entradas pendientes (señal al cierre de i−1) → apertura de i
        for s in simbolos:
            pend = pendientes[s]
            if pend is None:
                continue
            pendientes[s] = None
            direccion, atr_senal, cierre_senal, t_senal = pend
            if bloqueado:
                saltadas["kill_switch"] += 1
                continue
            # Tope de correlación: SOL y ETH se mueven juntos; no acumular la misma apuesta
            misma_dir = sum(1 for p in posiciones.values() if p is not None and p.direccion == direccion)
            if misma_dir >= riesgo.max_pos_misma_dir:
                saltadas["misma_direccion"] += 1
                continue
            o_i = col[s]["open"][i]
            if cfg.orden_limite:
                # Límite al cierre de la señal, o a la apertura si ésta ya es mejor (la orden queda
                # en el libro como maker). Llenado CONSERVADOR: el precio debe ATRAVESAR el límite
                # (tocarlo no basta: habría cola por delante). Si no, se cancela al cierre de t+1.
                limite = min(cierre_senal, o_i) if direccion == 1 else max(cierre_senal, o_i)
                llena = col[s]["low"][i] < limite if direccion == 1 else col[s]["high"][i] > limite
                if not llena:
                    saltadas["limite_no_llenada"] += 1
                    continue
                ref = precio = limite
                fee_in, tipo = costes.comision_maker, "maker"
            else:
                ref = o_i
                precio = ref * (1 + direccion * slip)
                fee_in, tipo = fee, "taker"
            dist = cfg.atr_stop * atr_senal
            riesgo_obj = riesgo.riesgo_pct * capital
            cantidad = riesgo_obj / dist
            nocional_abierto = sum(p.cantidad * col[p.simbolo]["open"][i]
                                   for p in posiciones.values() if p is not None)
            margen_nocional = riesgo.apalancamiento_max * capital - nocional_abierto
            # Tope x5 con el precio conocido al decidir (cierre de la vela de señal)
            cantidad = min(cantidad, max(margen_nocional, 0.0) / cierre_senal)
            f = filtros.get(s, {})
            cantidad = _redondear_cantidad(cantidad, f.get("step_size", 0.0))
            if cantidad <= 0:
                saltadas["sin_margen"] += 1
                continue
            if cantidad < f.get("min_qty", 0.0) or cantidad * precio < f.get("min_notional", 0.0):
                saltadas["minimo_exchange"] += 1
                continue
            com = cantidad * precio * fee_in
            capital -= com
            stop = precio - direccion * dist
            posiciones[s] = Posicion(
                simbolo=s, direccion=direccion, t_senal=t_senal, t_entrada=t, i_entrada=i,
                precio_ref_entrada=ref, precio_entrada=precio, cantidad=cantidad,
                stop_inicial=stop, stop=stop, extremo=precio,
                riesgo_eur=cantidad * dist,            # riesgo REAL tras redondeo y tope x5
                riesgo_objetivo=riesgo_obj,
                capital_entrada=capital + com, comision_entrada=com,
                slippage_entrada=cantidad * abs(precio - ref), tipo_entrada=tipo)
            comprobar_kill()

        # 2) Funding en la apertura de la vela (si la posición está abierta en ese instante)
        for s in simbolos:
            p = posiciones[s]
            if p is None or i not in fund[s]:
                continue
            tasa, mark = fund[s][i]
            if math.isnan(mark):
                mark = col[s]["open"][i]
            if tasa is None:
                pago = p.cantidad * mark * costes.funding_defecto   # siempre en contra
            else:
                pago = p.cantidad * mark * tasa * p.direccion         # largos pagan si tasa > 0
            p.funding += pago
            capital -= pago
            comprobar_kill()

        # 3) Stops intravela (stop fijado al cierre anterior; prioridad conservadora)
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

        # 4) Cierre de la vela: actualizar trailing (vale desde la vela siguiente) y MTM
        mtm = capital
        for s in simbolos:
            p = posiciones[s]
            if p is None:
                continue
            c, a = col[s]["close"][i], col[s]["atr"][i]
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

        # 5) Señales al cierre de i → orden para la apertura de i+1
        if i < n - 1:
            for s in simbolos:
                d = sen[s][i]
                if d != 0 and posiciones[s] is None and not math.isnan(col[s]["atr"][i]):
                    pendientes[s] = (int(d), col[s]["atr"][i], col[s]["close"][i], t)

    # Fin del periodo: cierre forzoso al último cierre, con costes
    for s in simbolos:
        p = posiciones[s]
        if p is not None:
            cerrar(p, n - 1, col[s]["close"][n - 1], "fin_periodo")
            posiciones[s] = None
    if n:
        equity[-1] = capital
    return Resultado(trades=trades, equity=pd.Series(equity, index=indice), saltadas=saltadas,
                     capital_inicial=riesgo.capital_inicial)


# =========================================================================== métricas
def max_drawdown_pct(equity: pd.Series) -> float:
    if equity.empty:
        return 0.0
    pico = equity.cummax()
    return float(((equity - pico) / pico).min() * 100)


def racha_perdedora(pnls: list[float]) -> int:
    peor = actual = 0
    for x in pnls:
        actual = actual + 1 if x <= 0 else 0
        peor = max(peor, actual)
    return peor


def metricas(res: Resultado) -> dict:
    tr = pd.DataFrame(res.trades)
    cap0 = res.capital_inicial
    final = float(res.equity.iloc[-1]) if len(res.equity) else cap0
    m = {"capital_final": final, "neto_eur": final - cap0, "neto_pct": 100 * (final / cap0 - 1),
         "max_dd_pct": max_drawdown_pct(res.equity), "n_trades": len(tr)}
    if tr.empty:
        m.update({k: 0.0 for k in ("win_rate", "profit_factor", "esperanza_R", "ganancia_media_R",
                                   "perdida_media_R", "sqn", "comisiones", "slippage", "funding",
                                   "mejor_R", "pct_beneficio_top10", "esperanza_R_sin_top2",
                                   "neto_sin_top2")})
        m["racha_perdedora"] = 0
        m["p_bootstrap_ER_no_positiva"] = 1.0
        return m
    ganad, perd = tr[tr["pnl_neto"] > 0], tr[tr["pnl_neto"] <= 0]
    r = tr["R"]
    bruto_g, bruto_p = ganad["pnl_neto"].sum(), -perd["pnl_neto"].sum()
    top = tr["pnl_neto"].sort_values(ascending=False)
    k = max(1, int(math.ceil(0.10 * len(tr))))
    m.update({
        "win_rate": 100 * len(ganad) / len(tr),
        "profit_factor": float(bruto_g / bruto_p) if bruto_p > 0 else float("inf"),
        "esperanza_R": float(r.mean()),
        "ganancia_media_R": float(ganad["R"].mean()) if len(ganad) else 0.0,
        "perdida_media_R": float(perd["R"].mean()) if len(perd) else 0.0,
        "sqn": float(r.mean() / r.std(ddof=1) * math.sqrt(min(len(r), 100))) if len(r) > 1 and r.std(ddof=1) > 0 else 0.0,
        "racha_perdedora": racha_perdedora(tr["pnl_neto"].tolist()),
        "comisiones": float(tr["comisiones"].sum()), "slippage": float(tr["slippage_coste"].sum()),
        "funding": float(tr["funding"].sum()), "mejor_R": float(r.max()),
        "pct_beneficio_top10": float(100 * top.iloc[:k].sum() / bruto_g) if bruto_g > 0 else 0.0,
        "velas_medias": float(tr["velas"].mean()),
        "largos": int((tr["direccion"] == "largo").sum()), "cortos": int((tr["direccion"] == "corto").sum()),
        "neto_largos": float(tr.loc[tr["direccion"] == "largo", "pnl_neto"].sum()),
        "neto_cortos": float(tr.loc[tr["direccion"] == "corto", "pnl_neto"].sum()),
    })
    # Robustez de una estrategia de colas: ¿sobrevive sin sus 2 mejores operaciones?
    orden = r.sort_values(ascending=False)
    resto = orden.iloc[2:]
    m["esperanza_R_sin_top2"] = float(resto.mean()) if len(resto) else 0.0
    m["neto_sin_top2"] = float(tr["pnl_neto"].sum() - tr["pnl_neto"].nlargest(2).sum())
    # Bootstrap (remuestreo de operaciones, semilla fija): P(E[R] ≤ 0)
    rng = np.random.default_rng(12345)
    muestras = rng.choice(r.to_numpy(), size=(5000, len(r)), replace=True).mean(axis=1)
    m["p_bootstrap_ER_no_positiva"] = float((muestras <= 0).mean())
    for s in SIMBOLOS:
        m[f"neto_{s}"] = float(tr.loc[tr["simbolo"] == s, "pnl_neto"].sum())
        m[f"n_{s}"] = int((tr["simbolo"] == s).sum())
    return m


# =========================================================================== orquestación
class Laboratorio:
    """Carga datos una vez y ejecuta configuraciones sobre un periodo [ini, fin)."""

    def __init__(self, timeframes: list[str] | None = None):
        self.meta = json.loads((DATOS / "metadata.json").read_text(encoding="utf-8"))
        tfs = timeframes or [tf for tf in TF_MINUTOS if (DATOS / f"{SIMBOLOS[0]}_{tf}.csv").exists()]
        self.velas = {(s, tf): cargar_velas(s, tf) for s in SIMBOLOS for tf in tfs}
        self.diario = {s: cargar_velas(s, "1d") for s in SIMBOLOS if (DATOS / f"{s}_1d.csv").exists()}
        self.funding = {s: cargar_funding(s) for s in SIMBOLOS}
        self.filtros = cargar_filtros()
        self._cache: dict = {}

    def frames(self, cfg: Config, ini: pd.Timestamp, fin: pd.Timestamp) -> dict[str, pd.DataFrame]:
        clave = (cfg.timeframe, cfg.donchian, cfg.sesion, cfg.ema_diaria)
        if clave not in self._cache:
            self._cache[clave] = {s: calcular_senales(self.velas[(s, cfg.timeframe)], cfg, self.diario.get(s))
                                  for s in SIMBOLOS}
        comun = None
        for s in SIMBOLOS:
            idx = self._cache[clave][s].index
            comun = idx if comun is None else comun.intersection(idx)
        comun = comun[(comun >= ini) & (comun < fin)]
        return {s: self._cache[clave][s].loc[comun] for s in SIMBOLOS}

    def ejecutar(self, cfg: Config, ini, fin, costes: Costes = Costes(),
                 riesgo: Riesgo = Riesgo()) -> Resultado:
        return simular(self.frames(cfg, ini, fin), cfg, costes=costes, riesgo=riesgo,
                       funding=self.funding, filtros=self.filtros)


def rejilla() -> list[Config]:
    return [Config(timeframe=tf, donchian=d, atr_stop=st, atr_trail=tr, sesion=se)
            for tf, d, st, tr, se in itertools.product(
                ["15m", "1h"], [20, 40, 80], [1.5, 2.0, 3.0], [2.0, 3.5, 5.0], [False, True])]


EJES = {"donchian": [20, 40, 80], "atr_stop": [1.5, 2.0, 3.0], "atr_trail": [2.0, 3.5, 5.0]}


def vecinos(cfg: Config) -> list[Config]:
    out = []
    for eje, valores in EJES.items():
        k = valores.index(getattr(cfg, eje))
        for j in (k - 1, k + 1):
            if 0 <= j < len(valores):
                out.append(Config(**{**asdict(cfg), eje: valores[j]}))
    return out


def seleccionar(tabla: pd.DataFrame, n: int = 3) -> pd.DataFrame:
    """Selección robusta SOLO con métricas In-Sample.

    Puntuación = media del SQN de la configuración y de sus vecinas en la rejilla
    (meseta de parámetros, no pico aislado). Filtros: ≥ 30 operaciones, PF > 1 y
    beneficio neto positivo en las dos mitades del IS (estabilidad temporal).
    """
    sqn = tabla.set_index("cfg")["sqn"].to_dict()
    tabla = tabla.copy()
    tabla["sqn_vecindad"] = [np.mean([sqn[c]] + [sqn[v] for v in vecinos(c)]) for c in tabla["cfg"]]
    tabla["cumple_filtros"] = ((tabla["n_trades"] >= 30) & (tabla["profit_factor"] > 1.0) &
                               (tabla["neto_mitad1"] > 0) & (tabla["neto_mitad2"] > 0))
    tabla = tabla.sort_values(["cumple_filtros", "sqn_vecindad"], ascending=[False, False])
    return tabla.head(n)


def _fmt(x, dec=2, pct=False):
    if isinstance(x, float) and math.isinf(x):
        return "∞"
    s = f"{x:,.{dec}f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return s + (" %" if pct else "")


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    RESULTADOS.mkdir(exist_ok=True)
    lab = Laboratorio()
    ini = pd.Timestamp(lab.meta["inicio_utc"], tz="UTC")
    fin = pd.Timestamp(lab.meta["fin_utc"], tz="UTC")
    corte = ini + pd.DateOffset(months=8)
    mitad_is = ini + pd.DateOffset(months=4)
    print(f"IS: {ini:%Y-%m-%d} → {corte:%Y-%m-%d} | OOS: {corte:%Y-%m-%d} → {fin:%Y-%m-%d}")

    # ---- 1) Rejilla en In-Sample
    filas, resultados_is = [], {}
    grid = rejilla()
    for k, cfg in enumerate(grid, 1):
        res = lab.ejecutar(cfg, ini, corte)
        resultados_is[cfg] = res
        m = metricas(res)
        tr = pd.DataFrame(res.trades)
        m["neto_mitad1"] = float(tr.loc[tr["salida_utc"] < mitad_is, "pnl_neto"].sum()) if len(tr) else 0.0
        m["neto_mitad2"] = float(tr.loc[tr["salida_utc"] >= mitad_is, "pnl_neto"].sum()) if len(tr) else 0.0
        filas.append({"cfg": cfg, **m})
        print(f"\r  rejilla IS {k}/{len(grid)}", end="", flush=True)
    print()
    tabla_is = pd.DataFrame(filas)

    # ---- 2) Selección robusta (solo IS) y evaluación OOS intacta
    elegidas = seleccionar(tabla_is, 3)
    eval_oos = []
    for rank, (_, fila) in enumerate(elegidas.iterrows(), 1):
        cfg = fila["cfg"]
        res_oos = lab.ejecutar(cfg, corte, fin)
        eval_oos.append({"rank": rank, "cfg": cfg, "is": fila.to_dict(), "res_is": resultados_is[cfg],
                         "oos": metricas(res_oos), "res_oos": res_oos})

    # ---- 3) Diagnóstico (NO usado para elegir): toda la rejilla en OOS y sensibilidad a costes
    oos_todas = []
    for cfg in grid:
        m = metricas(lab.ejecutar(cfg, corte, fin))
        oos_todas.append({"cfg": cfg, "neto_pct": m["neto_pct"], "esperanza_R": m["esperanza_R"]})
    oos_todas = pd.DataFrame(oos_todas)
    mejor = eval_oos[0]["cfg"]
    sin_costes = Costes(comision=0.0, slippage=0.0, funding_defecto=0.0)
    sens = {"is": metricas(simular(lab.frames(mejor, ini, corte), mejor, costes=sin_costes, funding=None,
                                   filtros=lab.filtros)),
            "oos": metricas(simular(lab.frames(mejor, corte, fin), mejor, costes=sin_costes, funding=None,
                                    filtros=lab.filtros))}

    # ---- 4) Salidas
    guardar_trades(eval_oos[0]["res_oos"])
    guardar_equity(eval_oos)
    tabla_is.assign(cfg=tabla_is["cfg"].map(Config.etiqueta)).drop(columns=[]).to_csv(
        RESULTADOS / "rejilla_is.csv", index=False)
    escribir_informe(lab, ini, corte, fin, tabla_is, eval_oos, oos_todas, sens)
    for e in eval_oos:
        print(f"#{e['rank']} {e['cfg'].etiqueta()}")
        print(f"   IS : {_fmt(e['is']['neto_pct'], 1, True)}  PF {_fmt(e['is']['profit_factor'])}  "
              f"E[R] {_fmt(e['is']['esperanza_R'], 3)}  n={e['is']['n_trades']}")
        print(f"   OOS: {_fmt(e['oos']['neto_pct'], 1, True)}  PF {_fmt(e['oos']['profit_factor'])}  "
              f"E[R] {_fmt(e['oos']['esperanza_R'], 3)}  n={e['oos']['n_trades']}")
    print("Informe: resultados/resumen_backtest.md")
    return 0


def guardar_trades(res: Resultado) -> None:
    tr = pd.DataFrame(res.trades)
    if tr.empty:
        tr.to_csv(RESULTADOS / "trades_oos.csv", index=False)
        return
    for c in ("senal_utc", "entrada_utc", "salida_utc"):
        tr[c] = pd.to_datetime(tr[c]).dt.strftime("%Y-%m-%d %H:%M")
    tr.round(6).to_csv(RESULTADOS / "trades_oos.csv", index=False)


def guardar_equity(eval_oos: list[dict]) -> None:
    salida = {"unidad": "USDT (≈ €)", "nota": "equity diaria = MTM al cierre de la última vela de cada día UTC",
              "configuraciones": []}
    for e in eval_oos:
        bloque = {"rank": e["rank"], "config": asdict(e["cfg"]), "etiqueta": e["cfg"].etiqueta()}
        for fase, res in (("is", e["res_is"]), ("oos", e["res_oos"])):
            diaria = res.equity.resample("1D").last().dropna()
            bloque[fase] = {
                "diaria": [{"fecha": f"{t:%Y-%m-%d}", "equity": round(float(v), 4)} for t, v in diaria.items()],
                "por_trade": [{"salida_utc": f"{pd.Timestamp(t['salida_utc']):%Y-%m-%d %H:%M}",
                               "simbolo": t["simbolo"], "R": round(t["R"], 4),
                               "equity": round(t["capital_tras"], 4)} for t in res.trades],
            }
        salida["configuraciones"].append(bloque)
    (RESULTADOS / "equity_curves.json").write_text(json.dumps(salida, ensure_ascii=False, indent=1),
                                                   encoding="utf-8")


def _fila_metricas(nombre: str, m: dict) -> str:
    return (f"| {nombre} | {_fmt(m['neto_eur'])} | {_fmt(m['neto_pct'], 1, True)} | {_fmt(m['max_dd_pct'], 1, True)} | "
            f"{_fmt(m['win_rate'], 1, True)} | {_fmt(m['profit_factor'])} | {_fmt(m['esperanza_R'], 3)} | "
            f"{_fmt(m['ganancia_media_R'])} / {_fmt(m['perdida_media_R'])} | {m['racha_perdedora']} | "
            f"{m['n_trades']} | {_fmt(m['comisiones'])} | {_fmt(m['slippage'])} | {_fmt(m['funding'])} |")


def veredicto(m_oos: dict, m_is: dict, pct_rejilla_oos: float) -> str:
    """Veredicto automático con criterios fijados de antemano (no ajustados a los resultados)."""
    motivos = []
    if m_oos["n_trades"] < 30:
        motivos.append(f"solo {m_oos['n_trades']} operaciones OOS")
    if m_oos["profit_factor"] <= 1.2:
        motivos.append(f"profit factor OOS {_fmt(m_oos['profit_factor'])} (≤ 1,2)")
    if m_oos["p_bootstrap_ER_no_positiva"] >= 0.10:
        motivos.append(f"probabilidad bootstrap de esperanza ≤ 0 del "
                       f"{_fmt(100 * m_oos['p_bootstrap_ER_no_positiva'], 0, True)} (≥ 10 %)")
    if m_oos["neto_sin_top2"] <= 0:
        motivos.append(f"sin sus 2 mejores operaciones el OOS queda en {_fmt(m_oos['neto_sin_top2'])} €")
    if m_is["esperanza_R"] <= 0 or m_is["neto_eur"] <= 0:
        motivos.append("no era rentable en In-Sample")
    if m_oos["max_dd_pct"] < -35:
        motivos.append(f"drawdown OOS de {_fmt(m_oos['max_dd_pct'], 1, True)}")
    if pct_rejilla_oos > 40:
        motivos.append(f"el {_fmt(pct_rejilla_oos, 0, True)} de toda la rejilla también gana en OOS "
                       "(el periodo OOS favorece a la estrategia en general, no a la selección)")
    lista = "; ".join(motivos)
    if m_oos["neto_eur"] <= 0 or m_oos["esperanza_R"] <= 0:
        return ("**NEGATIVA**: pierde dinero fuera de muestra una vez descontados comisiones, slippage y "
                "funding. No hay esperanza matemática positiva demostrable." + (f" Además: {lista}." if lista else ""))
    if not motivos:
        return ("**PROMETEDORA**: esperanza positiva neta de costes en OOS y supera todas las pruebas de "
                "robustez. Aun así la muestra es corta (4 meses): paper trading antes de arriesgar dinero.")
    return ("**POSITIVA PERO NO DEMOSTRADA**: gana dinero en OOS, pero no supera las pruebas de robustez fijadas: "
            f"{lista}. Con esta evidencia no se puede afirmar una esperanza matemática positiva; "
            "no justifica dinero real.")


def escribir_informe(lab, ini, corte, fin, tabla_is, eval_oos, oos_todas, sens) -> None:
    cab = ("| Fase | Neto € | Neto % | Max DD % | Win rate | Profit factor | Esperanza R | "
           "Gan. media R / Pérd. media R | Racha pérd. | Nº ops | Comisiones € | Slippage € | Funding € |\n"
           "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    v = lab.meta["verificacion"]["velas"]
    m1 = eval_oos[0]["oos"]
    pct_rejilla = 100 * float((oos_todas["neto_pct"] > 0).mean())
    pct_mejor = 100 * float((oos_todas["neto_pct"] < m1["neto_pct"]).mean())
    L = ["# Resumen del backtest — Estrategia asimétrica de ruptura (Fase 1)", "",
         f"- **Datos reales**: {lab.meta['fuente']} USDT-M perpetuos SOLUSDT y ETHUSDT, velas 15m y 1h, "
         f"{lab.meta['inicio_utc']} → {lab.meta['fin_utc']} (UTC), cobertura "
         f"{min(x['cobertura_pct'] for x in v.values())} % sin duplicados; funding histórico real cada 8 h.",
         f"- **In-Sample (IS)**: {ini:%Y-%m-%d} → {corte:%Y-%m-%d} (8 meses). "
         f"**Out-of-Sample (OOS)**: {corte:%Y-%m-%d} → {fin:%Y-%m-%d} (4 meses). Cada fase arranca con 300 USDT.",
         "- **Unidad**: USDT; se asume 1 € ≈ 1 USDT (no se modela el cambio EUR/USDT).",
         "- **Cuenta única** para los dos símbolos (máx. una posición por símbolo), riesgo 2 % del capital "
         "realizado por operación, nocional total ≤ 5× capital, kill-switch diario −6 % (pérdidas realizadas, día UTC).",
         "- **Costes**: comisión taker 0,05 %/lado, slippage 0,05 %/lado, funding real; cantidades redondeadas a los "
         "filtros reales del contrato (paso y nocional mínimo).",
         "- **Sin look-ahead**: señal al cierre de t, entrada en la apertura de t+1; stop intravela con prioridad "
         "conservadora; trailing actualizado solo al cierre.", "",
         "## Estrategia", "",
         "Ruptura del canal Donchian (cierre por encima del máximo / por debajo del mínimo de las N velas "
         "anteriores) en largo y corto, filtrada por expansión de volumen (≥ 1,5× media de 20 velas) y de "
         "volatilidad (ATR14 ≥ su media de 100 velas). Stop inicial a k·ATR y trailing a m·ATR desde el extremo "
         "favorable. Sin take-profit: las ganancias solo se cortan por el trailing.", "",
         f"## Rejilla In-Sample ({len(tabla_is)} configuraciones)", "",
         "Ejes: temporalidad {15m, 1h} × Donchian {20, 40, 80} × stop {1,5; 2; 3}·ATR × trailing {2; 3,5; 5}·ATR × "
         "sesión {24/7, Londres-NY 07–21 UTC}.", "",
         f"- Configuraciones con beneficio neto en IS: **{int((tabla_is['neto_eur'] > 0).sum())} de {len(tabla_is)}** "
         f"(mediana del retorno IS: {_fmt(float(tabla_is['neto_pct'].median()), 1, True)}).",
         f"- Que cumplen todos los filtros de robustez (≥ 30 ops, PF > 1, positivas en ambas mitades del IS): "
         f"**{int(((tabla_is['n_trades'] >= 30) & (tabla_is['profit_factor'] > 1) & (tabla_is['neto_mitad1'] > 0) & (tabla_is['neto_mitad2'] > 0)).sum())}**.",
         "", "Retorno IS mediano por grupo (todas las combinaciones de Donchian/stop/trailing):", "",
         "| Temporalidad | Sesión | Mediana neto IS | Mejor neto IS | Mediana comisiones € | Mediana nº ops |",
         "|---|---|---:|---:|---:|---:|"] + [
         f"| {tf} | {'Lon-NY' if se else '24/7'} | {_fmt(float(g['neto_pct'].median()), 1, True)} | "
         f"{_fmt(float(g['neto_pct'].max()), 1, True)} | {_fmt(float(g['comisiones'].median()))} | "
         f"{int(g['n_trades'].median())} |"
         for (tf, se), g in tabla_is.assign(tf=tabla_is["cfg"].map(lambda c: c.timeframe),
                                            se=tabla_is["cfg"].map(lambda c: c.sesion)).groupby(["tf", "se"])] + [
         "", "**Criterio de selección (solo IS)**: SQN medio de la configuración y sus vecinas en la rejilla "
         "(se premia una meseta de parámetros, no un pico aislado), entre las que cumplen los filtros.", "",
         "| # | Configuración | Cumple filtros | SQN | SQN vecindad | Neto IS 1.ª mitad € | Neto IS 2.ª mitad € |",
         "|---|---|:-:|---:|---:|---:|---:|"]
    for e in eval_oos:
        i = e["is"]
        L.append(f"| {e['rank']} | {e['cfg'].etiqueta()} | {'sí' if i['cumple_filtros'] else 'NO'} | "
                 f"{_fmt(i['sqn'])} | {_fmt(i['sqn_vecindad'])} | {_fmt(i['neto_mitad1'])} | {_fmt(i['neto_mitad2'])} |")
    L += ["", "## Resultados IS vs OOS de las configuraciones elegidas", ""]
    for e in eval_oos:
        L += [f"### #{e['rank']} — {e['cfg'].etiqueta()}", "", cab,
              _fila_metricas("IS (8 m)", e["is"]), _fila_metricas("OOS (4 m)", e["oos"]), ""]
        o = e["oos"]
        if o["n_trades"]:
            L.append(f"OOS por símbolo: SOL {_fmt(o['neto_SOLUSDT'])} € ({o['n_SOLUSDT']} ops), "
                     f"ETH {_fmt(o['neto_ETHUSDT'])} € ({o['n_ETHUSDT']} ops). Largos {_fmt(o['neto_largos'])} € "
                     f"({o['largos']}), cortos {_fmt(o['neto_cortos'])} € ({o['cortos']}). Mejor operación "
                     f"{_fmt(o['mejor_R'])} R; el 10 % mejor de las operaciones aporta "
                     f"{_fmt(o['pct_beneficio_top10'], 0, True)} del beneficio bruto ganador.")
            sk = e["res_oos"].saltadas
            L.append(f"Señales no ejecutadas en OOS: kill-switch {sk['kill_switch']}, mínimo del exchange "
                     f"{sk['minimo_exchange']}, sin margen x5 {sk['sin_margen']}.")
        L.append("")
    L += ["## Diagnóstico (no usado para elegir)", "",
          f"- **Toda la rejilla en OOS**: {int((oos_todas['neto_pct'] > 0).sum())} de {len(oos_todas)} configuraciones "
          f"ganan dinero; mediana del retorno OOS {_fmt(float(oos_todas['neto_pct'].median()), 1, True)}. "
          "Sirve para ver si el resultado de las elegidas es suerte o es general.",
          f"- **Peso de los costes** (config. #1 sin comisiones, slippage ni funding): IS "
          f"{_fmt(sens['is']['neto_pct'], 1, True)} (E[R] {_fmt(sens['is']['esperanza_R'], 3)}), OOS "
          f"{_fmt(sens['oos']['neto_pct'], 1, True)} (E[R] {_fmt(sens['oos']['esperanza_R'], 3)}) frente a "
          f"{_fmt(eval_oos[0]['is']['neto_pct'], 1, True)} / {_fmt(eval_oos[0]['oos']['neto_pct'], 1, True)} con costes.",
          f"- **Posición de la #1 dentro de la rejilla OOS**: mejor que el {_fmt(pct_mejor, 0, True)} de las "
          f"{len(oos_todas)} configuraciones (si la selección IS aportara información, debería estar muy arriba).",
          "", "## Robustez de la configuración #1 (OOS)", "",
          "| Prueba | Valor |", "|---|---:|",
          f"| Esperanza R | {_fmt(m1['esperanza_R'], 3)} |",
          f"| Esperanza R sin las 2 mejores operaciones | {_fmt(m1['esperanza_R_sin_top2'], 3)} |",
          f"| Neto € sin las 2 mejores operaciones (aprox., sin recalcular tamaños) | {_fmt(m1['neto_sin_top2'])} |",
          f"| P(esperanza ≤ 0) por bootstrap (5.000 remuestreos) | {_fmt(100 * m1['p_bootstrap_ER_no_positiva'], 1, True)} |",
          f"| Max drawdown | {_fmt(m1['max_dd_pct'], 1, True)} |",
          "", "## Veredicto", "", veredicto(m1, eval_oos[0]["is"], pct_rejilla), "",
          "Limitaciones: 12 meses de un único régimen de mercado; 4 meses de OOS dan pocas operaciones; el "
          "slippage real en velas de ruptura puede ser mayor que 0,05 %; el kill-switch usa pérdidas realizadas; "
          "no se modelan liquidaciones (con stop y x5 máximo no deberían alcanzarse salvo gaps extremos).", "",
          "Archivos: `trades_oos.csv` (operaciones OOS de la #1), `equity_curves.json` (equity diaria y por "
          "operación, IS y OOS, de las 3 elegidas), `rejilla_is.csv` (las 108 configuraciones en IS)."]
    (RESULTADOS / "resumen_backtest.md").write_text("\n".join(L) + "\n", encoding="utf-8")


if __name__ == "__main__":
    sys.exit(main())
