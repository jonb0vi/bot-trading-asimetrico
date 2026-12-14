"""
Fase 2 — Bot autónomo de *paper trading* en Binance Futures TESTNET (dinero ficticio).

Estrategia «4h prudente» CONGELADA (la misma de la Fase 1B y de la prueba ciega):
- BTCUSDT, ETHUSDT, SOLUSDT · velas 4h · Donchian 20 · volumen ≥ 1,5× media 20 ·
  ATR14 ≥ media ATR de 100 velas · EMA200 diaria (solo días ya cerrados).
- Stop inicial 2,0×ATR, trailing 3,5×ATR (solo mejora), sin take-profit.
- Capital asignado 300 USDT (aunque la cuenta testnet tenga 15.000): riesgo 2 % del capital
  realizado, nocional total ≤ 5× capital, máx. 1 posición por dirección, kill-switch diario
  −6 % y parada global −25 % desde el pico de capital.

Los indicadores salen de ``backtest.py`` (``calcular_senales``, ``atr_wilder``,
``regimen_diario``, ``_redondear_cantidad``): el bot y el backtest calculan lo mismo.

Pensado para ejecutarse una vez cada 4 h (cron / GitHub Actions) de forma idempotente:
cada vela 4h cerrada se procesa una sola vez (``ultima_vela_utc`` en ``estado_bot.json``).

Uso:
    python bot_testnet.py --dry-run              # calcula y muestra qué haría; no envía nada ni guarda estado
    python bot_testnet.py --live-testnet         # opera en testnet.binancefuture.com (claves en el entorno)
    python bot_testnet.py --live-testnet --forzar   # reprocesa la última vela (solo pruebas manuales)
    python bot_testnet.py --paper-local          # paper trading 100 % local: SIN claves ni cuenta

Modo --paper-local: solo usa las APIs PÚBLICAS de mercado de Binance (velas y exchangeInfo, sin
claves). Simula las órdenes con los costes del backtest (taker 0,05 % + slippage 0,05 % por lado),
recupera las velas 4h que cerraron con el PC apagado (en orden cronológico), guarda
``estado_bot.json`` + ``resultados/paper_trades.csv`` y los copia a ``dashboard/data/``.

Variables de entorno: BINANCE_TESTNET_API_KEY, BINANCE_TESTNET_API_SECRET (obligatorias solo en
--live-testnet), TELEGRAM_BOT_TOKEN y TELEGRAM_CHAT_ID (opcionales). Nunca hay claves en el código.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import hmac
import json
import logging
import math
import os
import shutil
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Decimal
from pathlib import Path
from urllib.parse import urlencode, urlparse

import pandas as pd
import requests

from backtest import Config, Riesgo, _redondear_cantidad, atr_wilder, calcular_senales, regimen_diario  # noqa: F401

BASE = Path(__file__).resolve().parent
RUTA_ESTADO = BASE / "estado_bot.json"
RUTA_TRADES = BASE / "resultados" / "paper_trades.csv"
RUTA_AGENTES = BASE / "resultados" / "agents_log.json"
MAX_LINEAS_AGENTES = 300          # agents_log.json guarda solo las últimas 300 líneas
DIR_DASHBOARD = BASE / "dashboard" / "data"

# ============================================================================ seguridad
TESTNET_URL = "https://testnet.binancefuture.com"
_HOST_TESTNET = "testnet.binancefuture.com"


class ErrorSeguridad(RuntimeError):
    """Se intentó usar una URL que no es la testnet para una petición autenticada."""


def asegurar_testnet(url: str) -> None:
    """Bloqueo duro: solo https://testnet.binancefuture.com puede recibir peticiones firmadas."""
    p = urlparse(url)
    if p.scheme != "https" or p.hostname != _HOST_TESTNET or p.port not in (None, 443):
        raise ErrorSeguridad(f"URL bloqueada: {url!r}. Este bot solo puede operar en {TESTNET_URL}")


# ============================================================================ estrategia congelada
SIMBOLOS = ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
CFG = Config(timeframe="4h", donchian=20, atr_stop=2.0, atr_trail=3.5, sesion=False,
             vol_period=20, vol_mult=1.5, atr_period=14, atr_regimen=100, ema_diaria=200)
RIESGO = Riesgo(capital_inicial=300.0, riesgo_pct=0.02, apalancamiento_max=5.0,
                kill_switch_pct=0.06, max_pos_misma_dir=1)
PARADA_GLOBAL_PCT = 0.25          # capital ≤ 75 % del pico → no abre más entradas
APALANCAMIENTO_EXCHANGE = 5
MS_4H = 4 * 3600 * 1000
# Costes del modo --paper-local: los mismos que el backtest (Costes por defecto de backtest.py).
COMISION_TAKER = 0.0005           # por lado
SLIPPAGE = 0.0005                 # por lado, siempre en contra
VELAS_LIMITE = 1500               # máximo por petición de Binance (≈ 250 días de 4h, ≈ 4 años de 1d)

# Fuentes de velas públicas (sin claves), en orden de preferencia. Las señales se validaron con
# datos reales de futuros; si la IP está bloqueada (p. ej. 451 desde EE. UU.) se usa el spot real
# y, en último caso, la testnet (precios parecidos, pero su volumen es artificial).
FUENTES_VELAS = [
    ("binance_futuros", "https://fapi.binance.com", "/fapi/v1/klines"),
    ("binance_spot", "https://data-api.binance.vision", "/api/v3/klines"),
    ("testnet", TESTNET_URL, "/fapi/v1/klines"),
]
URL_INFO_PUBLICA = ["https://fapi.binance.com", TESTNET_URL]

# Solo si no se puede descargar exchangeInfo (valores de la testnet a 2026-12-14).
FILTROS_DEFECTO = {
    "BTCUSDT": {"tick_size": 0.1, "step_size": 0.001, "min_qty": 0.001, "min_notional": 100.0},
    "ETHUSDT": {"tick_size": 0.01, "step_size": 0.001, "min_qty": 0.001, "min_notional": 20.0},
    "SOLUSDT": {"tick_size": 0.01, "step_size": 0.01, "min_qty": 0.01, "min_notional": 5.0},
}

COLUMNAS_TRADES = ["simbolo", "direccion", "senal_utc", "entrada_utc", "salida_utc", "precio_entrada",
                   "precio_salida", "cantidad", "stop_inicial", "stop_final", "riesgo_eur", "pnl_neto",
                   "R", "motivo_salida", "capital_tras", "modo"]

log = logging.getLogger("bot")


# ============================================================================ utilidades
def ahora_ms() -> int:
    return int(time.time() * 1000)


def iso(ms: int | None) -> str:
    if ms is None:
        return ""
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def redondear_precio(precio: float, tick: float, modo: str = "cercano") -> float:
    """Redondea al ``tick_size`` con aritmética decimal (sin restos de coma flotante).

    modo: 'abajo', 'arriba' o 'cercano'. Para stops se usa el lado que NO acerca el stop al precio
    (largo → abajo, corto → arriba), así un redondeo nunca dispara una orden ya cruzada.
    """
    if tick <= 0:
        return precio
    t = Decimal(str(tick))
    rnd = {"abajo": ROUND_FLOOR, "arriba": ROUND_CEILING, "cercano": ROUND_HALF_UP}[modo]
    return float((Decimal(str(precio)) / t).to_integral_value(rounding=rnd) * t)


def redondear_cantidad(cantidad: float, paso: float) -> float:
    """Misma regla que el backtest (hacia abajo al ``step_size``), limpiada en decimal."""
    q = _redondear_cantidad(cantidad, paso)
    if paso <= 0:
        return q
    decimales = max(0, -Decimal(str(paso)).normalize().as_tuple().exponent)
    return round(q, decimales)


def formato_num(x: float, paso: float) -> str:
    """Texto para la API con los decimales del paso (Binance rechaza '0.30000000000000004')."""
    decimales = max(0, -Decimal(str(paso)).normalize().as_tuple().exponent) if paso > 0 else 8
    return f"{x:.{decimales}f}"


# ============================================================================ datos de mercado (públicos)
def klines_a_df(filas: list, ahora: int) -> pd.DataFrame:
    """Convierte la respuesta de /klines en DataFrame y DESCARTA la vela en curso.

    Binance devuelve como última fila la vela todavía abierta: se elimina toda fila con
    ``close_time > ahora`` (cero look-ahead).
    """
    cols = ["open_time", "open", "high", "low", "close", "volume", "close_time"]
    df = pd.DataFrame([f[:7] for f in filas], columns=cols)
    if df.empty:
        return pd.DataFrame(columns=["open", "high", "low", "close", "volume", "close_time"])
    df = df.astype({"open_time": "int64", "close_time": "int64"})
    df = df[df["close_time"] <= ahora]
    df = df.drop_duplicates("open_time").sort_values("open_time")
    idx = pd.DatetimeIndex(pd.to_datetime(df["open_time"], unit="ms", utc=True)).as_unit("ns")
    out = df[["open", "high", "low", "close", "volume"]].astype(float)
    out.index = idx
    out["close_time"] = df["close_time"].to_numpy()
    return out


def diario_para_regimen(diario: pd.DataFrame) -> pd.DataFrame:
    """Añade una fila vacía para el día UTC en curso.

    ``regimen_diario`` asigna al día D el estado al cierre de D−1 (``shift(1)``); sin una fila
    para D (la vela diaria en curso se descartó por no estar cerrada) el reindexado daría 0 y no
    habría señales hoy. La fila nueva no tiene precios: su propio cierre nunca se usa.
    """
    if diario.empty:
        return diario
    siguiente = diario.index[-1] + pd.Timedelta(days=1)
    return diario.reindex(diario.index.append(pd.DatetimeIndex([siguiente])))


class DatosMercado:
    """Descarga velas y filtros de contrato de endpoints PÚBLICOS (nunca firma nada)."""

    def __init__(self, sesion=None, fuentes=FUENTES_VELAS, timeout: float = 15.0):
        self.sesion = sesion or requests.Session()
        self.fuentes = fuentes
        self.timeout = timeout
        self.fuente_usada: str | None = None

    def _get(self, url: str, params: dict):
        r = self.sesion.request("GET", url, params=params, timeout=self.timeout)
        if r.status_code != 200:
            raise RuntimeError(f"HTTP {r.status_code} en {url}: {str(r.text)[:200]}")
        return r.json()

    def velas(self, simbolo: str, intervalo: str, ahora: int, limite: int = VELAS_LIMITE) -> pd.DataFrame:
        orden = self.fuentes
        if self.fuente_usada:  # misma fuente para todos los símbolos del ciclo
            orden = sorted(self.fuentes, key=lambda f: f[0] != self.fuente_usada)
        errores = []
        for nombre, base, ruta in orden:
            try:
                filas = self._get(base + ruta, {"symbol": simbolo, "interval": intervalo, "limit": limite})
                df = klines_a_df(filas, ahora)
                if df.empty:
                    raise RuntimeError("sin velas cerradas")
                self.fuente_usada = nombre
                return df
            except Exception as e:  # noqa: BLE001 — se prueba la siguiente fuente
                errores.append(f"{nombre}: {e}")
        raise RuntimeError(f"No se pudieron descargar velas {simbolo} {intervalo}: {errores}")

    def filtros(self, simbolos: list[str], bases=URL_INFO_PUBLICA) -> dict:
        for base in bases:
            try:
                return extraer_filtros(self._get(base + "/fapi/v1/exchangeInfo", {}), simbolos)
            except Exception as e:  # noqa: BLE001
                log.warning("exchangeInfo de %s no disponible (%s)", base, e)
        log.warning("Uso FILTROS_DEFECTO (no verificados en vivo)")
        return {s: dict(FILTROS_DEFECTO[s]) for s in simbolos}


def extraer_filtros(info: dict, simbolos: list[str]) -> dict:
    out = {}
    for s in info.get("symbols", []):
        if s.get("symbol") not in simbolos:
            continue
        f = {x["filterType"]: x for x in s.get("filters", [])}
        out[s["symbol"]] = {
            "tick_size": float(f["PRICE_FILTER"]["tickSize"]),
            "step_size": float(f["LOT_SIZE"]["stepSize"]),
            "min_qty": float(f["LOT_SIZE"]["minQty"]),
            "min_notional": float(f.get("MIN_NOTIONAL", {}).get("notional", 0.0)),
        }
    faltan = [s for s in simbolos if s not in out]
    if faltan:
        raise RuntimeError(f"exchangeInfo sin {faltan}")
    return out


# ============================================================================ cliente autenticado (solo testnet)
class ErrorBinance(RuntimeError):
    def __init__(self, codigo: int | None, mensaje: str, http: int | None = None):
        super().__init__(f"Binance {codigo}: {mensaje}")
        self.codigo, self.mensaje, self.http = codigo, mensaje, http


class ClienteTestnet:
    """Cliente REST firmado (HMAC-SHA256) de Binance USDⓈ-M Futures, bloqueado a la testnet."""

    def __init__(self, api_key: str, api_secret: str, base_url: str = TESTNET_URL, sesion=None,
                 recv_window: int = 10_000, timeout: float = 15.0):
        asegurar_testnet(base_url)                 # bloqueo 1: al crear el cliente
        if not api_key or not api_secret:
            raise ValueError("Faltan BINANCE_TESTNET_API_KEY / BINANCE_TESTNET_API_SECRET")
        self.base_url = base_url.rstrip("/")
        self._key, self._secret = api_key, api_secret.encode()
        self.sesion = sesion or requests.Session()
        self.recv_window, self.timeout = recv_window, timeout
        self.desfase_ms = 0

    # --- bajo nivel
    def firmar(self, params: dict) -> str:
        """Devuelve la query string con ``signature`` = HMAC-SHA256(secret, query) en hex."""
        query = urlencode(params)
        firma = hmac.new(self._secret, query.encode(), hashlib.sha256).hexdigest()
        return f"{query}&signature={firma}"

    def _peticion(self, metodo: str, ruta: str, params: dict | None = None, firmada: bool = True):
        url = self.base_url + ruta
        asegurar_testnet(url)                      # bloqueo 2: antes de CADA petición
        params = {k: v for k, v in (params or {}).items() if v is not None}
        headers = {}
        if firmada:
            params["timestamp"] = ahora_ms() + self.desfase_ms
            params["recvWindow"] = self.recv_window
            url = f"{url}?{self.firmar(params)}"
            headers["X-MBX-APIKEY"] = self._key
            params = None
        r = self.sesion.request(metodo, url, params=params, headers=headers, timeout=self.timeout)
        try:
            datos = r.json()
        except ValueError:
            datos = {"msg": str(getattr(r, "text", ""))[:200]}
        if r.status_code != 200 or (isinstance(datos, dict) and int(datos.get("code", 0) or 0) < 0):
            codigo = datos.get("code") if isinstance(datos, dict) else None
            raise ErrorBinance(codigo, datos.get("msg", "") if isinstance(datos, dict) else str(datos),
                               r.status_code)
        return datos

    # --- cuenta
    def sincronizar_hora(self) -> None:
        srv = self._peticion("GET", "/fapi/v1/time", firmada=False)["serverTime"]
        self.desfase_ms = int(srv) - ahora_ms()

    def filtros(self, simbolos: list[str]) -> dict:
        return extraer_filtros(self._peticion("GET", "/fapi/v1/exchangeInfo", firmada=False), simbolos)

    def configurar_simbolo(self, simbolo: str) -> None:
        """Margen ISOLATED y apalancamiento 5; tolera 'ya estaba así'."""
        try:
            self._peticion("POST", "/fapi/v1/marginType", {"symbol": simbolo, "marginType": "ISOLATED"})
        except ErrorBinance as e:
            if e.codigo != -4046:                  # -4046: No need to change margin type
                log.warning("marginType %s: %s", simbolo, e)
        try:
            self._peticion("POST", "/fapi/v1/leverage", {"symbol": simbolo, "leverage": APALANCAMIENTO_EXCHANGE})
        except ErrorBinance as e:
            log.warning("leverage %s: %s", simbolo, e)

    def posiciones(self, simbolos: list[str]) -> dict[str, float]:
        """{símbolo: cantidad firmada} (0 si no hay posición)."""
        datos = self._peticion("GET", "/fapi/v2/positionRisk")
        out = {s: 0.0 for s in simbolos}
        for p in datos:
            if p.get("symbol") in out:
                out[p["symbol"]] += float(p.get("positionAmt", 0) or 0)
        return out

    def precio_entrada_posicion(self, simbolo: str) -> float:
        for p in self._peticion("GET", "/fapi/v2/positionRisk", {"symbol": simbolo}):
            if float(p.get("positionAmt", 0) or 0) != 0:
                return float(p["entryPrice"])
        return 0.0

    # --- órdenes
    def orden_mercado(self, simbolo: str, lado: str, cantidad: str, reduce_only: bool = False) -> dict:
        r = self._peticion("POST", "/fapi/v1/order", {
            "symbol": simbolo, "side": lado, "type": "MARKET", "quantity": cantidad,
            "reduceOnly": "true" if reduce_only else None, "newOrderRespType": "RESULT"})
        return {"id": r.get("orderId"), "precio": float(r.get("avgPrice") or 0),
                "cantidad": float(r.get("executedQty") or 0), "t_ms": int(r.get("updateTime") or ahora_ms())}

    def colocar_stop(self, simbolo: str, lado: str, precio_stop: str) -> dict:
        """STOP_MARKET closePosition=true con MARK_PRICE en el servidor del exchange.

        Binance migró las órdenes condicionales al «Algo Service» (/fapi/v1/algoOrder) en 2025;
        se intenta primero /fapi/v1/order y, si responde -4120, se usa el endpoint algo.
        """
        try:
            r = self._peticion("POST", "/fapi/v1/order", {
                "symbol": simbolo, "side": lado, "type": "STOP_MARKET", "stopPrice": precio_stop,
                "closePosition": "true", "workingType": "MARK_PRICE", "priceProtect": "true"})
            return {"id": r.get("orderId"), "via": "order"}
        except ErrorBinance as e:
            if e.codigo != -4120:
                raise
        r = self._peticion("POST", "/fapi/v1/algoOrder", {
            "algoType": "CONDITIONAL", "symbol": simbolo, "side": lado, "type": "STOP_MARKET",
            "triggerPrice": precio_stop, "closePosition": "true", "workingType": "MARK_PRICE",
            "priceProtect": "true"})
        return {"id": r.get("algoId"), "via": "algo"}

    def cancelar_stop(self, simbolo: str, orden: dict | None) -> None:
        if not orden or orden.get("id") is None:
            return
        try:
            if orden.get("via") == "algo":
                self._peticion("DELETE", "/fapi/v1/algoOrder", {"algoId": orden["id"]})
            else:
                self._peticion("DELETE", "/fapi/v1/order", {"symbol": simbolo, "orderId": orden["id"]})
        except ErrorBinance as e:
            if e.codigo not in (-2011, -2013):     # ya no existe: no es un error
                raise

    def stops_abiertos(self, simbolo: str) -> list[dict]:
        out = []
        for o in self._peticion("GET", "/fapi/v1/openOrders", {"symbol": simbolo}):
            if o.get("type") == "STOP_MARKET":
                out.append({"id": o.get("orderId"), "via": "order", "precio": float(o.get("stopPrice") or 0)})
        try:
            algo = self._peticion("GET", "/fapi/v1/openAlgoOrders", {"symbol": simbolo})
            for o in (algo.get("orders", algo) if isinstance(algo, dict) else algo) or []:
                if o.get("orderType", o.get("type")) == "STOP_MARKET":
                    out.append({"id": o.get("algoId"), "via": "algo", "precio": float(o.get("triggerPrice") or 0)})
        except ErrorBinance:
            pass
        return out

    def cancelar_todo(self, simbolo: str) -> None:
        for ruta in ("/fapi/v1/allOpenOrders", "/fapi/v1/algoOpenOrders"):
            try:
                self._peticion("DELETE", ruta, {"symbol": simbolo})
            except ErrorBinance:
                pass

    # --- cierre ya ocurrido
    def resultado_cierre(self, simbolo: str, desde_ms: int, direccion: int) -> dict:
        """PnL neto (PnL realizado + comisiones + funding) y precio medio de salida desde la entrada."""
        ingresos = self._peticion("GET", "/fapi/v1/income",
                                  {"symbol": simbolo, "startTime": desde_ms, "limit": 1000})
        neto = sum(float(x.get("income", 0)) for x in ingresos
                   if x.get("incomeType") in ("REALIZED_PNL", "COMMISSION", "FUNDING_FEE"))
        trades = self._peticion("GET", "/fapi/v1/userTrades",
                                {"symbol": simbolo, "startTime": desde_ms, "limit": 1000})
        lado_cierre = "SELL" if direccion == 1 else "BUY"
        cierre = [t for t in trades if t.get("side") == lado_cierre]
        qty = sum(float(t["qty"]) for t in cierre)
        precio = sum(float(t["qty"]) * float(t["price"]) for t in cierre) / qty if qty else 0.0
        t_ms = max((int(t["time"]) for t in cierre), default=ahora_ms())
        return {"pnl_neto": neto, "precio_salida": precio, "t_ms": t_ms}


# ============================================================================ estado persistente
def estado_inicial() -> dict:
    cap = RIESGO.capital_inicial
    return {"version": 1, "capital_inicial": cap, "capital": cap, "pico_capital": cap,
            "dia_utc": None, "capital_inicio_dia": cap, "kill_switch_dia": False,
            "parada_global": False, "ultima_vela_utc": None, "fuente_velas": None,
            "posiciones": {}, "actualizado_utc": None}


def cargar_estado(ruta: Path = RUTA_ESTADO) -> dict:
    if ruta.exists():
        est = estado_inicial()
        est.update(json.loads(ruta.read_text(encoding="utf-8")))
        return est
    return estado_inicial()


def guardar_estado(estado: dict, ruta: Path = RUTA_ESTADO) -> None:
    tmp = ruta.with_suffix(".tmp")
    tmp.write_text(json.dumps(estado, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(ruta)                               # escritura atómica


def anotar_trade(fila: dict, ruta: Path = RUTA_TRADES) -> None:
    ruta.parent.mkdir(parents=True, exist_ok=True)
    nuevo = not ruta.exists()
    with ruta.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNAS_TRADES)
        if nuevo:
            w.writeheader()
        w.writerow({k: fila.get(k, "") for k in COLUMNAS_TRADES})


# ============================================================================ avisos
class Notificador:
    """Telegram opcional. Si falla, solo se registra en el log: nunca rompe el ciclo."""

    def __init__(self, token: str | None = None, chat_id: str | None = None, sesion=None,
                 titulo: str = "Bot 4h testnet"):
        self.token, self.chat_id, self.titulo = token, chat_id, titulo
        self.sesion = sesion or requests.Session()
        self.enviados: list[str] = []

    @property
    def activo(self) -> bool:
        return bool(self.token and self.chat_id)

    def __call__(self, texto: str) -> None:
        log.info("AVISO: %s", texto)
        self.enviados.append(texto)
        if not self.activo:
            return
        try:
            r = self.sesion.request("POST", f"https://api.telegram.org/bot{self.token}/sendMessage",
                                    data={"chat_id": self.chat_id, "text": f"🤖 {self.titulo}\n{texto}"},
                                    timeout=10)
            if r.status_code != 200:
                log.warning("Telegram respondió %s", r.status_code)
        except Exception as e:  # noqa: BLE001
            log.warning("Telegram falló (%s); el ciclo sigue", e)


# ============================================================================ registro de agentes (dashboard)
def pipeline_inicial() -> dict:
    return {"scout": {"total": 0, "ultimo": ""}, "filter": {"pasan": 0, "descartados": 0, "ultimo": ""},
            "analyst": {"total": 0, "ultimo": ""}, "executor": {"entradas": 0, "cierres": 0, "ultimo": "sin órdenes"},
            "risk": {"total": 0, "ultimo": ""}, "logger": {"lineas": 0, "ultimo": ""}}


class RegistroAgentes:
    """Bitácora de los 6 módulos del pipeline (SCOUT, FILTER, ANALYST, EXECUTOR, RISK, LOGGER).

    ``lineas`` son las entradas nuevas de esta ejecución (van a ``agents_log.json``) y ``pipeline``
    los contadores acumulados con la última actividad de cada módulo (van a ``estado_bot.json``).
    """

    def __init__(self, pipeline: dict | None = None):
        self.pipeline = pipeline_inicial()
        for k, v in (pipeline or {}).items():
            if k in self.pipeline and isinstance(v, dict):
                self.pipeline[k].update(v)
        self.lineas: list[dict] = []

    def __call__(self, agente: str, t, simbolo: str, texto: str, **contadores) -> None:
        ts = pd.Timestamp(t).strftime("%Y-%m-%d %H:%M:%S")
        self.lineas.append({"ts": ts, "agente": agente, "simbolo": simbolo, "texto": texto})
        p = self.pipeline[agente.lower()]
        for k, n in contadores.items():
            p[k] = p.get(k, 0) + n
        p["ultimo"] = f"{ts[11:16]} {texto}"
        self.pipeline["logger"]["lineas"] += 1


def guardar_agentes(reg: RegistroAgentes, ruta: Path = RUTA_AGENTES) -> None:
    """Añade las líneas nuevas a ``agents_log.json`` conservando solo las últimas 300."""
    ruta.parent.mkdir(parents=True, exist_ok=True)
    previas = []
    if ruta.exists():
        try:
            previas = json.loads(ruta.read_text(encoding="utf-8"))
        except ValueError:
            log.warning("%s ilegible: se empieza de cero", ruta.name)
    tmp = ruta.with_suffix(".tmp")
    tmp.write_text(json.dumps((previas + reg.lineas)[-MAX_LINEAS_AGENTES:], indent=1, ensure_ascii=False),
                   encoding="utf-8")
    tmp.replace(ruta)


def _corto(simbolo: str) -> str:
    return simbolo.replace("USDT", "")


def motivo_filtro(fila) -> tuple[bool, str]:
    """(pasa, explicación) de los filtros de entrada en una vela ya calculada."""
    senal = int(fila.get("senal", 0) or 0)
    if senal != 0:
        return True, f"pasa · ruptura {'alcista' if senal == 1 else 'bajista'} con volumen, ATR y EMA200d a favor"
    reg = fila.get("regimen", 0)
    reg = 0 if reg is None or pd.isna(reg) else int(reg)
    txt_reg = {1: "EMA200d alcista", -1: "EMA200d bajista", 0: "EMA200d sin dato"}[reg]
    c, sup, inf = fila.get("close"), fila.get("canal_sup"), fila.get("canal_inf")
    if any(x is None or pd.isna(x) for x in (c, sup, inf)) or pd.isna(fila.get("atr", float("nan"))):
        return False, "descarta · sin datos suficientes"
    d = 1 if c > sup else -1 if c < inf else 0
    if d == 0:
        return False, f"descarta · sin ruptura Donchian · {txt_reg}"
    if reg != d:
        return False, f"descarta · ruptura {'alcista' if d == 1 else 'bajista'} pero {txt_reg}"
    if not bool(fila.get("vol_ok", True)):
        return False, "descarta · volumen insuficiente (< 1,5× media 20)"
    if not bool(fila.get("atr_ok", True)):
        return False, "descarta · ATR insuficiente (< media de 100 velas)"
    return False, f"descarta · {txt_reg}"


def registrar_scout_filter(reg: RegistroAgentes, t, simbolos: list, senales: dict, ocupados) -> None:
    """SCOUT (cierres de la vela) y FILTER (pasa o por qué se descarta cada símbolo)."""
    cierres = ", ".join(f"{_corto(s)} {float(senales[s].loc[t, 'close']):g}"
                        for s in simbolos if t in senales[s].index)
    reg("SCOUT", t, "ALL", f"vela 4h {pd.Timestamp(t):%d/%m %H:%M} UTC descargada · cierres {cierres}",
        total=len(simbolos))
    pasan, descartes = [], []
    for s in simbolos:
        if t not in senales[s].index:
            continue
        if s in ocupados:
            reg("FILTER", t, s, f"{_corto(s)} con posición abierta: no busca entrada")
            continue
        ok, txt = motivo_filtro(senales[s].loc[t])
        reg("FILTER", t, s, f"{_corto(s)} {txt}", **({"pasan": 1} if ok else {"descartados": 1}))
        (pasan if ok else descartes).append((s, txt))
    hh = f"{pd.Timestamp(t):%H:%M}"
    if pasan:
        reg.pipeline["filter"]["ultimo"] = f"{hh} pasan {'/'.join(_corto(s) for s, _ in pasan)}"
    elif descartes:
        motivos = {txt.split(" · ", 1)[-1] for _, txt in descartes}
        reg.pipeline["filter"]["ultimo"] = (f"{hh} descarta {'/'.join(_corto(s) for s, _ in descartes)}"
                                            + (f" · {motivos.pop()}" if len(motivos) == 1 else ""))


def registrar_analyst(reg: RegistroAgentes, t, candidatos: list, descartados: list) -> None:
    if not candidatos:
        reg("ANALYST", t, "ALL", "sin candidatos")
        return
    orden = ", ".join(f"{_corto(c.simbolo)} {'largo' if c.direccion == 1 else 'corto'} (fuerza {c.fuerza:.2f})"
                      for c in sorted(candidatos, key=lambda c: c.fuerza, reverse=True))
    reg("ANALYST", t, "ALL", f"candidatos por fuerza relativa: {orden}", total=len(candidatos))
    for c in descartados:
        reg("RISK", t, c.simbolo, f"veto {_corto(c.simbolo)}: tope de 1 posición por dirección", total=1)


# ============================================================================ lógica de la estrategia
@dataclass
class Candidato:
    simbolo: str
    direccion: int
    cierre: float
    atr: float
    fuerza: float
    t_senal: pd.Timestamp


def preparar_senales(df4h: pd.DataFrame, df1d: pd.DataFrame) -> pd.DataFrame:
    """Señales del backtest + canal Donchian (para la fuerza relativa)."""
    velas = df4h[["open", "high", "low", "close", "volume"]]
    out = calcular_senales(velas, CFG, diario=diario_para_regimen(df1d[["open", "high", "low", "close", "volume"]]))
    out["canal_sup"] = velas["high"].rolling(CFG.donchian).max().shift(1)
    out["canal_inf"] = velas["low"].rolling(CFG.donchian).min().shift(1)
    vol_media = velas["volume"].rolling(CFG.vol_period).mean().shift(1)
    out["vol_ok"] = velas["volume"] >= CFG.vol_mult * vol_media           # solo para explicar descartes
    out["atr_ok"] = out["atr"] >= out["atr"].rolling(CFG.atr_regimen).mean()
    return out


def candidato_de(simbolo: str, sen: pd.DataFrame) -> Candidato | None:
    """Señal de la ÚLTIMA vela cerrada (las anteriores ya caducaron)."""
    u = sen.iloc[-1]
    d = int(u["senal"])
    if d == 0 or not (u["atr"] > 0):
        return None
    canal = u["canal_sup"] if d == 1 else u["canal_inf"]
    return Candidato(simbolo, d, float(u["close"]), float(u["atr"]),
                     abs(float(u["close"]) - float(canal)) / float(u["atr"]), sen.index[-1])


def priorizar(candidatos: list[Candidato], abiertas_por_dir: dict[int, int], max_dir: int) -> tuple[list, list]:
    """Ordena por fuerza relativa |cierre − canal| / ATR y respeta el tope por dirección."""
    ocupadas = dict(abiertas_por_dir)
    elegidos, descartados = [], []
    for c in sorted(candidatos, key=lambda c: c.fuerza, reverse=True):
        if ocupadas.get(c.direccion, 0) >= max_dir:
            descartados.append(c)
            continue
        ocupadas[c.direccion] = ocupadas.get(c.direccion, 0) + 1
        elegidos.append(c)
    return elegidos, descartados


def tamano_posicion(capital: float, atr: float, precio_ref: float, nocional_abierto: float,
                    filtro: dict) -> tuple[float, str]:
    """Cantidad con la regla del backtest: 2 % de riesgo a 2×ATR, tope x5, redondeo y mínimos."""
    dist = CFG.atr_stop * atr
    cantidad = RIESGO.riesgo_pct * capital / dist
    margen = RIESGO.apalancamiento_max * capital - nocional_abierto
    cantidad = min(cantidad, max(margen, 0.0) / precio_ref)
    cantidad = redondear_cantidad(cantidad, filtro.get("step_size", 0.0))
    if cantidad <= 0:
        return 0.0, "sin_margen"
    if cantidad < filtro.get("min_qty", 0.0) or cantidad * precio_ref < filtro.get("min_notional", 0.0):
        return 0.0, "minimo_exchange"
    return cantidad, ""


def stop_redondeado(precio: float, direccion: int, tick: float) -> float:
    return redondear_precio(precio, tick, "abajo" if direccion == 1 else "arriba")


def trailing(pos: dict, sen: pd.DataFrame, tick: float) -> float:
    """Actualiza ``extremo`` con las velas cerradas aún no vistas y devuelve el stop candidato.

    Igual que el backtest: en cada cierre extremo = máx(extremo, máximo de la vela) y
    stop = máx(stop, extremo − 3,5·ATR) (simétrico en corto). Si el bot se saltó ciclos, se
    recorren todas las velas pendientes en orden.
    """
    d = pos["direccion"]
    stop = pos["stop"]
    nuevas = sen[sen.index.as_unit("ns").asi8 // 1_000_000 > pos["ultima_vela_ms"]]
    for t, fila in nuevas.iterrows():
        if d == 1:
            pos["extremo"] = max(pos["extremo"], float(fila["high"]))
            if not math.isnan(fila["atr"]):
                stop = max(stop, stop_redondeado(pos["extremo"] - CFG.atr_trail * fila["atr"], d, tick))
        else:
            pos["extremo"] = min(pos["extremo"], float(fila["low"]))
            if not math.isnan(fila["atr"]):
                stop = min(stop, stop_redondeado(pos["extremo"] + CFG.atr_trail * fila["atr"], d, tick))
        pos["ultima_vela_ms"] = int(t.value // 1_000_000)
    return stop


def mejora(nuevo: float, actual: float, direccion: int) -> bool:
    return nuevo > actual if direccion == 1 else nuevo < actual


# ============================================================================ capital y paradas
def nuevo_dia(estado: dict, dia: str) -> None:
    if estado["dia_utc"] != dia:
        estado["dia_utc"] = dia
        estado["capital_inicio_dia"] = estado["capital"]
        estado["kill_switch_dia"] = False


def aplicar_pnl(estado: dict, pnl: float, avisar) -> None:
    """Suma el PnL realizado y comprueba kill-switch diario (−6 %) y parada global (−25 % del pico)."""
    estado["capital"] += pnl
    estado["pico_capital"] = max(estado["pico_capital"], estado["capital"])
    ini = estado["capital_inicio_dia"]
    if not estado["kill_switch_dia"] and estado["capital"] - ini <= -RIESGO.kill_switch_pct * ini:
        estado["kill_switch_dia"] = True
        avisar(f"⛔ KILL-SWITCH diario: {estado['capital'] - ini:+.2f} USDT hoy "
               f"({100 * (estado['capital'] / ini - 1):+.1f} %). Sin entradas hasta mañana (UTC).")
    pico = estado["pico_capital"]
    if not estado["parada_global"] and estado["capital"] <= (1 - PARADA_GLOBAL_PCT) * pico:
        estado["parada_global"] = True
        avisar(f"🛑 PARADA GLOBAL: capital {estado['capital']:.2f} USDT, "
               f"{100 * (estado['capital'] / pico - 1):+.1f} % desde el pico {pico:.2f}. "
               "No se abrirán más entradas (revisión manual).")


def registrar_cierre(estado: dict, simbolo: str, pos: dict, res: dict, motivo: str, modo: str,
                     avisar, ruta_trades: Path) -> None:
    """Anota el cierre en paper_trades.csv y actualiza capital, kill-switch y parada global.

    El PnL cuenta para el día UTC en que se CERRÓ la posición (un stop nocturno de ayer no
    dispara el kill-switch de hoy), igual que en el backtest.

    ``res["pnl_capital"]`` (opcional) es lo que aún falta sumar al capital cuando una parte del
    coste ya se descontó antes (paper local: la comisión de entrada se cobra al abrir, como en el
    backtest). ``pnl_neto`` siempre es el resultado completo del trade (lo que va al CSV).
    """
    pnl = res["pnl_neto"]
    dia_cierre = pd.Timestamp(res["t_ms"], unit="ms", tz="UTC").strftime("%Y-%m-%d")
    if estado["dia_utc"] is None or dia_cierre > estado["dia_utc"]:
        nuevo_dia(estado, dia_cierre)
    aplicar_pnl(estado, res.get("pnl_capital", pnl), avisar)
    r = pnl / pos["riesgo_eur"] if pos.get("riesgo_eur") else 0.0
    anotar_trade({
        "simbolo": simbolo, "direccion": "largo" if pos["direccion"] == 1 else "corto",
        "senal_utc": pos.get("senal_utc", ""), "entrada_utc": iso(pos["t_entrada_ms"]),
        "salida_utc": iso(res["t_ms"]), "precio_entrada": pos["precio_entrada"],
        "precio_salida": round(res["precio_salida"], 8), "cantidad": pos["cantidad"],
        "stop_inicial": pos["stop_inicial"], "stop_final": pos["stop"],
        "riesgo_eur": round(pos["riesgo_eur"], 4), "pnl_neto": round(pnl, 4), "R": round(r, 3),
        "motivo_salida": motivo, "capital_tras": round(estado["capital"], 4), "modo": modo,
    }, ruta_trades)
    avisar(f"{'✅' if pnl > 0 else '❌'} CIERRE {simbolo} {'largo' if pos['direccion'] == 1 else 'corto'} "
           f"({motivo}) a {res['precio_salida']:.4f}: {pnl:+.2f} USDT ({r:+.2f} R). "
           f"Capital {estado['capital']:.2f} USDT.")


# ============================================================================ adaptadores de ejecución
class EjecutorSimulado:
    """Dry-run: mismas decisiones, cero órdenes. Supone abiertas las posiciones del estado."""

    modo = "dry-run"

    def __init__(self):
        self.acciones: list[str] = []
        self._n = 0

    def _id(self):
        self._n += 1
        return f"sim-{self._n}"

    def preparar(self, simbolos):
        pass

    def posiciones(self, simbolos, estado):
        return {s: (estado["posiciones"][s]["cantidad"] * estado["posiciones"][s]["direccion"]
                    if s in estado["posiciones"] else 0.0) for s in simbolos}

    def stops_abiertos(self, simbolo):
        return None                                 # desconocido: no se repone nada

    def resultado_cierre(self, simbolo, pos):
        raise RuntimeError("En dry-run no se detectan cierres")

    def abrir(self, simbolo, direccion, cantidad_txt, precio_ref):
        self.acciones.append(f"MARKET {'BUY' if direccion == 1 else 'SELL'} {cantidad_txt} {simbolo}")
        return {"id": self._id(), "precio": precio_ref, "cantidad": float(cantidad_txt), "t_ms": ahora_ms()}

    def colocar_stop(self, simbolo, direccion, precio_txt):
        self.acciones.append(f"STOP_MARKET {'SELL' if direccion == 1 else 'BUY'} {simbolo} @ {precio_txt} "
                             "(closePosition, MARK_PRICE)")
        return {"id": self._id(), "via": "sim"}

    def cancelar_stop(self, simbolo, orden):
        self.acciones.append(f"CANCELAR stop {simbolo} {orden.get('id') if orden else ''}")

    def cerrar_mercado(self, simbolo, direccion, cantidad_txt):
        self.acciones.append(f"MARKET reduceOnly {'SELL' if direccion == 1 else 'BUY'} {cantidad_txt} {simbolo}")


class EjecutorTestnet:
    """Live en testnet: traduce las decisiones a órdenes reales del ClienteTestnet."""

    modo = "live-testnet"

    def __init__(self, cliente: ClienteTestnet):
        self.c = cliente

    def preparar(self, simbolos):
        self.c.sincronizar_hora()
        for s in simbolos:
            self.c.configurar_simbolo(s)

    def posiciones(self, simbolos, estado):
        return self.c.posiciones(simbolos)

    def stops_abiertos(self, simbolo):
        return self.c.stops_abiertos(simbolo)

    def resultado_cierre(self, simbolo, pos):
        res = self.c.resultado_cierre(simbolo, pos["t_entrada_ms"] - 2000, pos["direccion"])
        self.c.cancelar_todo(simbolo)               # restos de órdenes del símbolo
        return res

    def abrir(self, simbolo, direccion, cantidad_txt, precio_ref):
        r = self.c.orden_mercado(simbolo, "BUY" if direccion == 1 else "SELL", cantidad_txt)
        if r["precio"] <= 0:                        # algunas respuestas traen avgPrice 0
            r["precio"] = self.c.precio_entrada_posicion(simbolo) or precio_ref
        return r

    def colocar_stop(self, simbolo, direccion, precio_txt):
        return self.c.colocar_stop(simbolo, "SELL" if direccion == 1 else "BUY", precio_txt)

    def cancelar_stop(self, simbolo, orden):
        self.c.cancelar_stop(simbolo, orden)

    def cerrar_mercado(self, simbolo, direccion, cantidad_txt):
        self.c.orden_mercado(simbolo, "SELL" if direccion == 1 else "BUY", cantidad_txt, reduce_only=True)


# ============================================================================ ciclo
def proteger(ej, simbolo: str, pos: dict, precio_stop: float, filtro: dict, avisar) -> bool:
    """Coloca el STOP_MARKET; si el precio ya lo cruzó (-2021), cierra a mercado. True si sigue abierta."""
    txt = formato_num(precio_stop, filtro["tick_size"])
    try:
        pos["stop_orden"] = ej.colocar_stop(simbolo, pos["direccion"], txt)
        return True
    except ErrorBinance as e:
        log.error("No se pudo colocar el stop de %s a %s: %s", simbolo, txt, e)
        ej.cerrar_mercado(simbolo, pos["direccion"], formato_num(pos["cantidad"], filtro["step_size"]))
        avisar(f"⚠️ {simbolo}: stop {txt} rechazado ({e.codigo}); posición cerrada a mercado por seguridad.")
        pos["stop_orden"] = None
        return False


def cierre_emergencia(estado: dict, ej, simbolo: str, pos: dict, ahora: int, avisar, ruta_trades: Path) -> None:
    res = ({"pnl_neto": 0.0, "precio_salida": 0.0, "t_ms": ahora} if ej.modo == "dry-run"
           else ej.resultado_cierre(simbolo, pos))
    registrar_cierre(estado, simbolo, pos, res, "cierre_emergencia", ej.modo, avisar, ruta_trades)
    del estado["posiciones"][simbolo]


def ejecutar_ciclo(estado: dict, ej, velas: dict, filtros: dict, ahora: int, forzar: bool = False,
                   avisar=None, ruta_trades: Path = RUTA_TRADES, registro: RegistroAgentes | None = None) -> dict:
    """Un ciclo completo sobre la última vela 4h cerrada. Devuelve un resumen (y muta ``estado``).

    velas: {símbolo: (df4h_cerrado, df1d_cerrado)} ya sin la vela en curso.
    """
    avisar = avisar or (lambda txt: log.info("AVISO: %s", txt))
    simbolos = list(velas)
    resumen = {"procesada": False, "vela_utc": None, "cierres": [], "stops_movidos": [],
               "entradas": [], "descartadas": [], "motivo": ""}

    # --- 0) Idempotencia: vela 4h cerrada común a todos los símbolos
    ultima = min(v[0].index[-1] for v in velas.values())
    vela_iso = ultima.isoformat()
    resumen["vela_utc"] = vela_iso
    if estado.get("ultima_vela_utc") == vela_iso and not forzar:
        resumen["motivo"] = f"vela {vela_iso} ya procesada"
        return resumen
    senales = {s: preparar_senales(velas[s][0].loc[:ultima], velas[s][1]) for s in simbolos}
    reg = registro if registro is not None else RegistroAgentes(estado.get("pipeline"))
    t_reg = ultima

    # --- 1) Sincronizar con el exchange y registrar cierres ocurridos fuera de ciclo
    reales = ej.posiciones(simbolos, estado)
    for s, pos in list(estado["posiciones"].items()):
        if abs(reales.get(s, 0.0)) > 0:
            if not math.isclose(abs(reales[s]), pos["cantidad"], rel_tol=1e-6):
                log.warning("%s: cantidad en exchange %s ≠ estado %s; se adopta la del exchange",
                            s, reales[s], pos["cantidad"])
                pos["cantidad"] = abs(reales[s])
            continue
        res = ej.resultado_cierre(s, pos)
        motivo = "stop_inicial" if pos["stop"] == pos["stop_inicial"] else "trailing_stop"
        registrar_cierre(estado, s, pos, res, motivo, ej.modo, avisar, ruta_trades)
        reg("RISK", t_reg, s, f"{_corto(s)}: saltó el {motivo.replace('_', ' ')} en el exchange", total=1)
        reg("EXECUTOR", t_reg, s, f"cierre {_corto(s)} {'largo' if pos['direccion'] == 1 else 'corto'} "
            f"a {res['precio_salida']:g} ({res['pnl_neto']:+.2f} USDT)", cierres=1)
        del estado["posiciones"][s]
        resumen["cierres"].append(s)
    nuevo_dia(estado, pd.Timestamp(ahora, unit="ms", tz="UTC").strftime("%Y-%m-%d"))
    huerfanas = {s: q for s, q in reales.items() if q != 0 and s not in estado["posiciones"]}
    for s, q in huerfanas.items():
        avisar(f"⚠️ {s}: posición {q} en el exchange que el bot no reconoce; no se toca (revisar a mano).")

    # --- 2) Trailing stop (solo si mejora) y comprobación de que el stop sigue en el servidor
    for s, pos in list(estado["posiciones"].items()):
        f = filtros[s]
        nuevo = trailing(pos, senales[s], f["tick_size"])
        abiertos = ej.stops_abiertos(s)
        sin_stop = abiertos is not None and not abiertos
        if mejora(nuevo, pos["stop"], pos["direccion"]):
            antes = pos["stop"]
            ej.cancelar_stop(s, pos.get("stop_orden"))
            if proteger(ej, s, pos, nuevo, f, avisar):
                pos["stop"] = nuevo
                resumen["stops_movidos"].append((s, antes, nuevo))
                avisar(f"🔁 {s}: trailing stop {antes:g} → {nuevo:g}")
                reg("RISK", t_reg, s, f"{_corto(s)}: trailing stop {antes:g} → {nuevo:g}", total=1)
            else:
                cierre_emergencia(estado, ej, s, pos, ahora, avisar, ruta_trades)
        elif sin_stop:
            avisar(f"⚠️ {s}: no había STOP_MARKET en el servidor; se repone a {pos['stop']:g}")
            if not proteger(ej, s, pos, pos["stop"], f, avisar):
                cierre_emergencia(estado, ej, s, pos, ahora, avisar, ruta_trades)

    # --- 3) Entradas nuevas
    registrar_scout_filter(reg, t_reg, simbolos, senales, set(estado["posiciones"]) | set(huerfanas))
    if estado["parada_global"] or estado["kill_switch_dia"]:
        resumen["motivo"] = "parada global" if estado["parada_global"] else "kill-switch diario"
        reg("RISK", t_reg, "ALL", f"{resumen['motivo']} activo: sin entradas nuevas", total=1)
        reg("ANALYST", t_reg, "ALL", "sin análisis: entradas bloqueadas por RISK")
    else:
        reg("RISK", t_reg, "ALL", f"kill-switch OK · parada OK · {len(estado['posiciones'])} stops vigilados")
        candidatos = []
        for s in simbolos:
            if s in estado["posiciones"] or s in huerfanas:
                continue
            c = candidato_de(s, senales[s])
            if c is not None:
                candidatos.append(c)
        por_dir: dict[int, int] = {}
        for p in estado["posiciones"].values():
            por_dir[p["direccion"]] = por_dir.get(p["direccion"], 0) + 1
        for q in huerfanas.values():
            d = 1 if q > 0 else -1
            por_dir[d] = por_dir.get(d, 0) + 1
        elegidos, descartados = priorizar(candidatos, por_dir, RIESGO.max_pos_misma_dir)
        registrar_analyst(reg, t_reg, candidatos, descartados)
        resumen["descartadas"] = [(c.simbolo, "misma_direccion") for c in descartados]
        for c in elegidos:
            f = filtros[c.simbolo]
            nocional = sum(p["cantidad"] * float(senales[s]["close"].iloc[-1])
                           for s, p in estado["posiciones"].items())
            cantidad, motivo = tamano_posicion(estado["capital"], c.atr, c.cierre, nocional, f)
            if cantidad <= 0:
                resumen["descartadas"].append((c.simbolo, motivo))
                reg("RISK", t_reg, c.simbolo, f"veto {_corto(c.simbolo)}: {motivo.replace('_', ' ')}", total=1)
                continue
            r = ej.abrir(c.simbolo, c.direccion, formato_num(cantidad, f["step_size"]), c.cierre)
            precio = r["precio"]
            dist = CFG.atr_stop * c.atr
            stop = stop_redondeado(precio - c.direccion * dist, c.direccion, f["tick_size"])
            pos = {"direccion": c.direccion, "cantidad": r["cantidad"] or cantidad, "precio_entrada": precio,
                   "t_entrada_ms": r["t_ms"], "senal_utc": c.t_senal.isoformat(), "atr_entrada": c.atr,
                   "stop_inicial": stop, "stop": stop, "extremo": precio,
                   "riesgo_eur": (r["cantidad"] or cantidad) * abs(precio - stop),
                   "ultima_vela_ms": int(c.t_senal.value // 1_000_000), "orden_entrada": r["id"],
                   "stop_orden": None, "fuerza": round(c.fuerza, 4)}
            estado["posiciones"][c.simbolo] = pos
            resumen["entradas"].append((c.simbolo, c.direccion, pos["cantidad"], precio, stop))
            txt_dir = "LARGO" if c.direccion == 1 else "CORTO"
            reg("EXECUTOR", t_reg, c.simbolo, f"abre {txt_dir.lower()} {_corto(c.simbolo)} {pos['cantidad']:g} "
                f"a {precio:g} · stop {stop:g}", entradas=1)
            if proteger(ej, c.simbolo, pos, stop, f, avisar):
                avisar(f"🚀 ENTRADA {txt_dir} {c.simbolo}: {pos['cantidad']:g} a {precio:g}, stop {stop:g} "
                       f"(riesgo {pos['riesgo_eur']:.2f} USDT, fuerza {c.fuerza:.2f}).")
            else:
                cierre_emergencia(estado, ej, c.simbolo, pos, ahora, avisar, ruta_trades)

    estado["ultima_vela_utc"] = vela_iso
    estado["actualizado_utc"] = iso(ahora)
    reg("LOGGER", t_reg, "ALL", f"ciclo guardado · capital {estado['capital']:.2f} USDT · "
        f"{len(estado['posiciones'])} abiertas")
    estado["pipeline"] = reg.pipeline
    estado.setdefault("comisiones_totales", 0.0)
    estado.setdefault("slippage_total", 0.0)
    resumen["procesada"] = True
    resumen["senales"] = {s: int(senales[s]["senal"].iloc[-1]) for s in simbolos}
    resumen["diagnostico"] = {s: diagnostico(senales[s]) for s in simbolos}
    resumen["hipotetico"] = {s: tamano_hipotetico(estado["capital"], senales[s], filtros[s]) for s in simbolos}
    return resumen


def tamano_hipotetico(capital: float, sen: pd.DataFrame, filtro: dict) -> dict:
    """Tamaño y stop que tendría una entrada larga en la última vela (para revisar los cálculos)."""
    u = sen.iloc[-1]
    cantidad, motivo = tamano_posicion(capital, float(u["atr"]), float(u["close"]), 0.0, filtro)
    stop = stop_redondeado(float(u["close"]) - CFG.atr_stop * float(u["atr"]), 1, filtro["tick_size"])
    return {"cantidad": cantidad, "motivo": motivo, "stop_largo": stop,
            "riesgo": cantidad * (float(u["close"]) - stop), "nocional": cantidad * float(u["close"])}


def diagnostico(sen: pd.DataFrame) -> dict:
    u = sen.iloc[-1]
    return {"cierre": float(u["close"]), "atr": round(float(u["atr"]), 6),
            "canal_sup": float(u["canal_sup"]), "canal_inf": float(u["canal_inf"]),
            "regimen_ema200d": int(u.get("regimen", 0)), "senal": int(u["senal"])}


# ============================================================================ paper trading local (sin claves)
def _ms(t: pd.Timestamp) -> int:
    return int(pd.Timestamp(t).as_unit("ns").value // 1_000_000)


def velas_pendientes(estado: dict, indice: pd.DatetimeIndex) -> list[pd.Timestamp]:
    """Velas 4h cerradas aún no procesadas, en orden cronológico.

    Sin estado previo solo se procesa la ÚLTIMA vela cerrada (no se opera en el pasado). Con
    ``ultima_vela_utc`` se devuelven todas las posteriores (catch-up tras horas o días apagado).
    """
    if len(indice) == 0:
        return []
    previa = estado.get("ultima_vela_utc")
    if not previa:
        return [indice[-1]]
    t_prev = pd.Timestamp(previa)
    if t_prev.tzinfo is None:
        t_prev = t_prev.tz_localize("UTC")
    if t_prev < indice[0]:
        log.warning("ultima_vela_utc %s es anterior a la primera vela descargada (%s): el catch-up "
                    "empieza en %s", previa, indice[0].isoformat(), indice[0].isoformat())
    return list(indice[indice > t_prev])


def comprobar_stop_vela(pos: dict, fila) -> float | None:
    """Precio de referencia de salida si el stop salta en esta vela (None si no salta).

    Mismo criterio que el backtest: largo si ``low <= stop``, corto si ``high >= stop``; si la vela
    ABRE ya más allá del stop (gap) se sale a la apertura, que es el peor precio.
    """
    o, h, l = float(fila["open"]), float(fila["high"]), float(fila["low"])
    if pos["direccion"] == 1 and l <= pos["stop"]:
        return min(o, pos["stop"])
    if pos["direccion"] == -1 and h >= pos["stop"]:
        return max(o, pos["stop"])
    return None


def cerrar_simulado(estado: dict, simbolo: str, pos: dict, precio_ref: float, t_ms: int, motivo: str,
                    avisar, ruta_trades: Path) -> float:
    """Cierre virtual con slippage y comisión taker; anota el trade y actualiza capital/paradas."""
    d = pos["direccion"]
    precio = precio_ref * (1 - d * SLIPPAGE)
    bruto = pos["cantidad"] * (precio - pos["precio_entrada"]) * d
    com_salida = pos["cantidad"] * precio * COMISION_TAKER
    neto = bruto - com_salida - pos.get("comision_entrada", 0.0)
    estado["comisiones_totales"] = estado.get("comisiones_totales", 0.0) + com_salida
    estado["slippage_total"] = estado.get("slippage_total", 0.0) + pos["cantidad"] * precio_ref * SLIPPAGE
    registrar_cierre(estado, simbolo, pos, {"pnl_neto": neto, "pnl_capital": bruto - com_salida,
                                            "precio_salida": precio, "t_ms": t_ms},
                     motivo, "paper-local", avisar, ruta_trades)
    return neto


def ejecutar_paper_local(estado: dict, velas: dict, filtros: dict, ahora: int, avisar=None,
                         ruta_trades: Path = RUTA_TRADES, registro: RegistroAgentes | None = None,
                         forzar: bool = False) -> dict:
    """Paper trading local: procesa EN ORDEN cada vela 4h cerrada pendiente. Muta ``estado``.

    Por cada vela t (mismo orden que ``backtest.simular``):
      1) día UTC de la vela → reinicia el kill-switch si cambia de día;
      2) stops intravela de las posiciones abiertas antes de t (prioridad conservadora, gap);
      3) cierre de t: actualiza extremo y trailing 3,5×ATR (solo mejora);
      4) señales al cierre de t → entrada virtual al cierre de t (≈ apertura de t+1) con slippage
         0,05 % y comisión 0,05 %, máx. 1 posición por dirección (prioridad por fuerza) y tope x5.
    No hay órdenes ni claves: todo es aritmética sobre velas públicas ya cerradas.

    ``forzar`` sin velas nuevas: repasa la última vela SOLO para el registro de agentes (no opera
    ni toca capital ni posiciones; ``resumen["solo_registro"]``).
    """
    avisar = avisar or (lambda txt: log.info("AVISO: %s", txt))
    simbolos = list(velas)
    resumen = {"procesada": False, "vela_utc": None, "velas_procesadas": [], "cierres": [],
               "stops_movidos": [], "entradas": [], "descartadas": [], "motivo": ""}

    ultima = min(v[0].index[-1] for v in velas.values())
    resumen["vela_utc"] = ultima.isoformat()
    indice = velas[simbolos[0]][0].loc[:ultima].index
    for s in simbolos[1:]:
        indice = indice.intersection(velas[s][0].loc[:ultima].index)
    pendientes = velas_pendientes(estado, indice)
    reg = registro if registro is not None else RegistroAgentes(estado.get("pipeline"))
    if not pendientes:
        resumen["motivo"] = f"vela {ultima.isoformat()} ya procesada (sin velas 4h nuevas)"
        if forzar and len(indice):
            t = indice[-1]
            senales = {s: preparar_senales(velas[s][0].loc[:ultima], velas[s][1]) for s in simbolos}
            registrar_scout_filter(reg, t, simbolos, senales, set(estado["posiciones"]))
            cands = [c for s in simbolos if s not in estado["posiciones"]
                     for c in [candidato_de(s, senales[s].loc[:t])] if c is not None]
            registrar_analyst(reg, t, cands, [])
            reg("RISK", t, "ALL", f"kill-switch {'ACTIVO' if estado['kill_switch_dia'] else 'OK'} · "
                f"parada {'ACTIVA' if estado['parada_global'] else 'OK'} (repaso --forzar, sin operar)")
            reg("LOGGER", t, "ALL", f"repaso --forzar guardado · capital {estado['capital']:.2f} USDT · "
                f"{len(estado['posiciones'])} abiertas")
            estado["pipeline"] = reg.pipeline
            estado.setdefault("comisiones_totales", 0.0)
            estado.setdefault("slippage_total", 0.0)
            resumen["solo_registro"] = True
        return resumen

    senales = {s: preparar_senales(velas[s][0].loc[:ultima], velas[s][1]) for s in simbolos}
    estado.setdefault("comisiones_totales", 0.0)
    estado.setdefault("slippage_total", 0.0)

    for t in pendientes:
        t_ms = _ms(t)
        nuevo_dia(estado, t.strftime("%Y-%m-%d"))

        # --- stops intravela (el stop vigente se fijó al cierre de la vela anterior)
        for s, pos in list(estado["posiciones"].items()):
            if s not in senales or t not in senales[s].index or pos["ultima_vela_ms"] >= t_ms:
                continue
            ref = comprobar_stop_vela(pos, senales[s].loc[t])
            if ref is None:
                continue
            motivo = "stop_inicial" if pos["stop"] == pos["stop_inicial"] else "trailing_stop"
            neto = cerrar_simulado(estado, s, pos, ref, t_ms, motivo, avisar, ruta_trades)
            reg("RISK", t, s, f"{_corto(s)}: salta el {motivo.replace('_', ' ')} en {pos['stop']:g}", total=1)
            reg("EXECUTOR", t, s, f"cierra {'largo' if pos['direccion'] == 1 else 'corto'} {_corto(s)} "
                f"{pos['cantidad']:g} a ~{ref:g} ({neto:+.2f} USDT)", cierres=1)
            del estado["posiciones"][s]
            resumen["cierres"].append((s, t.isoformat(), motivo, round(neto, 4)))

        # --- cierre de la vela: extremo y trailing de las que siguen abiertas
        for s, pos in estado["posiciones"].items():
            if s not in senales or t not in senales[s].index:
                continue
            nuevo = trailing(pos, senales[s].loc[t:t], filtros[s]["tick_size"])
            if mejora(nuevo, pos["stop"], pos["direccion"]):
                resumen["stops_movidos"].append((s, pos["stop"], nuevo))
                avisar(f"🔁 {s}: trailing stop {pos['stop']:g} → {nuevo:g} (vela {t.isoformat()})")
                reg("RISK", t, s, f"{_corto(s)}: trailing stop {pos['stop']:g} → {nuevo:g}", total=1)
                pos["stop"] = nuevo
            else:
                reg("RISK", t, s, f"{_corto(s)}: trailing comprobado, stop {pos['stop']:g} se mantiene")

        # --- entradas nuevas al cierre de t
        registrar_scout_filter(reg, t, simbolos, senales, set(estado["posiciones"]))
        if estado["parada_global"] or estado["kill_switch_dia"]:
            resumen["motivo"] = "parada global" if estado["parada_global"] else "kill-switch diario"
            reg("RISK", t, "ALL", f"{resumen['motivo']} activo: sin entradas nuevas", total=1)
            reg("ANALYST", t, "ALL", "sin análisis: entradas bloqueadas por RISK")
        else:
            reg("RISK", t, "ALL", f"kill-switch OK · parada OK · {len(estado['posiciones'])} stops vigilados")
            candidatos = []
            for s in simbolos:
                if s in estado["posiciones"] or t not in senales[s].index:
                    continue
                c = candidato_de(s, senales[s].loc[:t])
                if c is not None:
                    candidatos.append(c)
            por_dir: dict[int, int] = {}
            for p in estado["posiciones"].values():
                por_dir[p["direccion"]] = por_dir.get(p["direccion"], 0) + 1
            elegidos, descartados = priorizar(candidatos, por_dir, RIESGO.max_pos_misma_dir)
            registrar_analyst(reg, t, candidatos, descartados)
            resumen["descartadas"] += [(c.simbolo, "misma_direccion") for c in descartados]
            for c in elegidos:
                f = filtros[c.simbolo]
                nocional = sum(p["cantidad"] * float(senales[s].loc[t, "close"])
                               for s, p in estado["posiciones"].items() if t in senales[s].index)
                cantidad, motivo = tamano_posicion(estado["capital"], c.atr, c.cierre, nocional, f)
                if cantidad <= 0:
                    resumen["descartadas"].append((c.simbolo, motivo))
                    reg("RISK", t, c.simbolo, f"veto {_corto(c.simbolo)}: {motivo.replace('_', ' ')}", total=1)
                    continue
                precio = c.cierre * (1 + c.direccion * SLIPPAGE)
                com = cantidad * precio * COMISION_TAKER
                stop = stop_redondeado(precio - c.direccion * CFG.atr_stop * c.atr, c.direccion, f["tick_size"])
                pos = {"direccion": c.direccion, "cantidad": cantidad, "precio_entrada": precio,
                       "precio_ref_entrada": c.cierre, "t_entrada_ms": t_ms + MS_4H,
                       "senal_utc": c.t_senal.isoformat(), "atr_entrada": c.atr,
                       "stop_inicial": stop, "stop": stop, "extremo": precio,
                       "riesgo_eur": cantidad * abs(precio - stop), "ultima_vela_ms": t_ms,
                       "orden_entrada": f"paper-{c.simbolo}-{t_ms}", "stop_orden": None,
                       "comision_entrada": com, "fuerza": round(c.fuerza, 4)}
                estado["posiciones"][c.simbolo] = pos
                aplicar_pnl(estado, -com, avisar)   # la comisión de entrada se paga al abrir
                estado["comisiones_totales"] += com
                estado["slippage_total"] += cantidad * c.cierre * SLIPPAGE
                resumen["entradas"].append((c.simbolo, c.direccion, cantidad, precio, stop))
                reg("EXECUTOR", t, c.simbolo, f"abre {'largo' if c.direccion == 1 else 'corto'} {_corto(c.simbolo)} "
                    f"{cantidad:g} a {precio:g} · stop {stop:g}", entradas=1)
                avisar(f"🚀 ENTRADA {'LARGO' if c.direccion == 1 else 'CORTO'} {c.simbolo} (paper): "
                       f"{cantidad:g} a {precio:g}, stop {stop:g} (riesgo {pos['riesgo_eur']:.2f} USDT, "
                       f"fuerza {c.fuerza:.2f}, vela {t.isoformat()}).")
        resumen["velas_procesadas"].append(t.isoformat())
        estado["ultima_vela_utc"] = t.isoformat()
        reg("LOGGER", t, "ALL", f"ciclo guardado · capital {estado['capital']:.2f} USDT · "
            f"{len(estado['posiciones'])} abiertas")

    estado["modo"] = "paper-local"
    estado["actualizado_utc"] = iso(ahora)
    estado["pipeline"] = reg.pipeline
    resumen["procesada"] = True
    resumen["senales"] = {s: int(senales[s]["senal"].iloc[-1]) for s in simbolos}
    resumen["diagnostico"] = {s: diagnostico(senales[s]) for s in simbolos}
    resumen["hipotetico"] = {s: tamano_hipotetico(estado["capital"], senales[s], filtros[s]) for s in simbolos}
    return resumen


def sincronizar_dashboard(ruta_estado: Path = RUTA_ESTADO, ruta_trades: Path = RUTA_TRADES,
                          destino: Path = DIR_DASHBOARD, ruta_agentes: Path | None = None) -> list[Path]:
    """Copia ``estado_bot.json``, ``paper_trades.csv`` y ``agents_log.json`` (si existen) a ``dashboard/data/``.

    Sin ``ruta_agentes`` se busca ``agents_log.json`` junto a ``paper_trades.csv``.
    """
    destino.mkdir(parents=True, exist_ok=True)
    ruta_agentes = ruta_agentes or ruta_trades.parent / "agents_log.json"
    copiados = []
    for origen in (ruta_estado, ruta_trades, ruta_agentes):
        if origen.exists():
            copiados.append(Path(shutil.copy2(origen, destino / origen.name)))
    return copiados


# ============================================================================ CLI
def descargar_velas(datos: DatosMercado, simbolos: list[str], ahora: int) -> dict:
    return {s: (datos.velas(s, "4h", ahora), datos.velas(s, "1d", ahora)) for s in simbolos}


def imprimir_resumen(resumen: dict, estado: dict, ej) -> None:
    print(f"\n=== Ciclo {ej.modo} · vela 4h cerrada {resumen['vela_utc']} ===")
    if not resumen["procesada"]:
        extra = "" if ej.modo == "paper-local" else " (usa --forzar para repetir)"
        print(f"Nada que hacer: {resumen['motivo']}{extra}")
        return
    if resumen.get("velas_procesadas"):
        v = resumen["velas_procesadas"]
        print(f"Velas 4h procesadas: {len(v)} ({v[0]} → {v[-1]})")
    for c in resumen.get("cierres", []):
        if isinstance(c, tuple):
            print(f"  CIERRE {c[0]} vela {c[1]} ({c[2]}): {c[3]:+.2f} USDT")
    for s, d in resumen["diagnostico"].items():
        reg = {1: "alcista", -1: "bajista", 0: "sin dato"}[d["regimen_ema200d"]]
        sen = {1: "LARGO", -1: "CORTO", 0: "—"}[d["senal"]]
        print(f"  {s:8s} cierre {d['cierre']:>12g} · ATR {d['atr']:>10g} · canal [{d['canal_inf']:g}, "
              f"{d['canal_sup']:g}] · EMA200d {reg:8s} · señal {sen}")
    for s, h in resumen.get("hipotetico", {}).items():
        if h["cantidad"] > 0:
            print(f"  {s:8s} si hubiera largo: {h['cantidad']:g} uds (nocional {h['nocional']:.2f}), "
                  f"stop {h['stop_largo']:g}, riesgo {h['riesgo']:.2f} USDT")
        else:
            print(f"  {s:8s} si hubiera largo: no entraría ({h['motivo']})")
    print(f"Capital asignado {estado['capital']:.2f} USDT (pico {estado['pico_capital']:.2f}) · "
          f"kill-switch {'SÍ' if estado['kill_switch_dia'] else 'no'} · "
          f"parada global {'SÍ' if estado['parada_global'] else 'no'}")
    for s, p in estado["posiciones"].items():
        print(f"  abierta {s} {'largo' if p['direccion'] == 1 else 'corto'} {p['cantidad']:g} "
              f"@ {p['precio_entrada']:g} · stop {p['stop']:g} · extremo {p['extremo']:g}")
    for e in resumen["entradas"]:
        print(f"  ENTRADA {e[0]} {'largo' if e[1] == 1 else 'corto'} {e[2]:g} @ ~{e[3]:g} · stop {e[4]:g}")
    for d in resumen["descartadas"]:
        print(f"  descartada {d[0]} ({d[1]})")
    if resumen["motivo"]:
        print(f"Sin entradas nuevas: {resumen['motivo']}")
    if getattr(ej, "acciones", None):
        print("Órdenes que se enviarían:")
        for a in ej.acciones:
            print(f"  - {a}")
    elif ej.modo == "dry-run":
        print("Órdenes que se enviarían: ninguna")


def main(argv: list[str] | None = None) -> int:
    for flujo in (sys.stdout, sys.stderr):
        if hasattr(flujo, "reconfigure"):
            flujo.reconfigure(encoding="utf-8")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser(description="Bot 4h prudente en Binance Futures Testnet")
    modo = ap.add_mutually_exclusive_group()
    modo.add_argument("--dry-run", action="store_true", help="calcula y muestra; sin órdenes ni guardar estado")
    modo.add_argument("--live-testnet", action="store_true", help="opera en testnet.binancefuture.com")
    modo.add_argument("--paper-local", action="store_true",
                      help="paper trading local con datos públicos: sin claves ni cuenta; guarda estado")
    ap.add_argument("--forzar", action="store_true", help="reprocesa la última vela (solo pruebas manuales)")
    args = ap.parse_args(argv)
    if args.paper_local:
        return main_paper_local(forzar=args.forzar)

    key = os.environ.get("BINANCE_TESTNET_API_KEY", "").strip()
    secret = os.environ.get("BINANCE_TESTNET_API_SECRET", "").strip()
    live = args.live_testnet
    if live and not (key and secret):
        log.error("--live-testnet sin BINANCE_TESTNET_API_KEY/SECRET en el entorno: paso a --dry-run")
        live = False

    avisar = Notificador(os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")) \
        if live else (lambda txt: log.info("(dry-run, sin Telegram) %s", txt))
    ahora = ahora_ms()
    datos = DatosMercado()
    estado = cargar_estado()
    if live and estado.get("modo") == "paper-local":
        log.error("estado_bot.json es del modo --paper-local; muévelo o bórralo antes de --live-testnet")
        return 1
    velas = descargar_velas(datos, SIMBOLOS, ahora)
    log.info("Velas de %s (última 4h cerrada: %s)", datos.fuente_usada,
             min(v[0].index[-1] for v in velas.values()).isoformat())

    try:
        if live:
            cliente = ClienteTestnet(key, secret)
            ej = EjecutorTestnet(cliente)
            ej.preparar(SIMBOLOS)
            filtros = cliente.filtros(SIMBOLOS)
        else:
            ej = EjecutorSimulado()
            filtros = datos.filtros(SIMBOLOS)
        # En dry-run siempre se calcula (no se guarda nada); en live se respeta la idempotencia.
        registro = RegistroAgentes(estado.get("pipeline"))
        resumen = ejecutar_ciclo(estado, ej, velas, filtros, ahora, forzar=args.forzar or not live,
                                 avisar=avisar, registro=registro)
        estado["fuente_velas"] = datos.fuente_usada
        imprimir_resumen(resumen, estado, ej)
        if live and resumen["procesada"]:
            estado["modo"] = "live-testnet"
            guardar_estado(estado)
            guardar_agentes(registro, RUTA_TRADES.parent / "agents_log.json")
            sincronizar_dashboard(RUTA_ESTADO, RUTA_TRADES, DIR_DASHBOARD)
    except ErrorSeguridad:
        raise
    except Exception as e:  # noqa: BLE001
        log.exception("Ciclo abortado")
        if live:
            avisar(f"❗ Error en el ciclo: {e}")
            guardar_estado(estado)                  # conserva lo que ya se hizo (órdenes enviadas)
        return 1
    return 0


class ModoPaperLocal:
    """Etiqueta del modo para ``imprimir_resumen`` (no envía nada a ningún exchange)."""

    modo = "paper-local"
    acciones: list[str] = []


def main_paper_local(forzar: bool = False) -> int:
    """--paper-local: velas públicas → simulación → estado + CSV → copia a dashboard/data/."""
    avisar = Notificador(os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID"),
                         titulo="Bot 4h paper local")
    ahora = ahora_ms()
    estado = cargar_estado(RUTA_ESTADO)
    if estado.get("modo") not in (None, "paper-local"):
        log.error("estado_bot.json es del modo %s; muévelo o bórralo antes de --paper-local", estado["modo"])
        return 1
    try:
        datos = DatosMercado()
        velas = descargar_velas(datos, SIMBOLOS, ahora)
        log.info("Velas de %s (última 4h cerrada: %s)", datos.fuente_usada,
                 min(v[0].index[-1] for v in velas.values()).isoformat())
        filtros = datos.filtros(SIMBOLOS)
        registro = RegistroAgentes(estado.get("pipeline"))
        resumen = ejecutar_paper_local(estado, velas, filtros, ahora, avisar=avisar, ruta_trades=RUTA_TRADES,
                                       registro=registro, forzar=forzar)
        if resumen["procesada"] or resumen.get("solo_registro"):
            estado["fuente_velas"] = datos.fuente_usada
            guardar_estado(estado, RUTA_ESTADO)
            guardar_agentes(registro, RUTA_TRADES.parent / "agents_log.json")
        imprimir_resumen(resumen, estado, ModoPaperLocal())
    except Exception:  # noqa: BLE001
        log.exception("Ciclo paper-local abortado (no se guardó nada nuevo)")
        return 1
    finally:
        copiados = sincronizar_dashboard(RUTA_ESTADO, RUTA_TRADES, DIR_DASHBOARD)
        log.info("Dashboard sincronizado: %s", ", ".join(c.name for c in copiados) or "nada que copiar")
    return 0


if __name__ == "__main__":
    sys.exit(main())
