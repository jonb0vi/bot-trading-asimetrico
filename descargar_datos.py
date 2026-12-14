"""
Descarga de datos reales para el backtest (Fase 1).

- Velas 15m y 1h de los perpetuos SOLUSDT y ETHUSDT (12 meses).
- Tasas de funding históricas.
- Filtros de contrato (paso de cantidad, cantidad mínima, nocional mínimo).

Fuente principal: Binance USDⓈ-M Futures (fapi.binance.com, API pública, sin claves).
Si Binance responde 451/403 (bloqueo geográfico) o no es accesible, se usa
automáticamente Bybit v5 (api.bybit.com, categoría linear).

Uso:
    python descargar_datos.py                      # 12 meses hasta hoy 00:00 UTC
    python descargar_datos.py --fin 2026-12-14     # fija la fecha final (reproducible)
    python descargar_datos.py --fuente bybit       # fuerza la fuente

Salida en datos/:
    {SIMBOLO}_{15m|1h}.csv, {SIMBOLO}_funding.csv, exchange_info.json,
    metadata.json (periodo, fuente) y verificacion_datos.md
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import requests

BASE = Path(__file__).resolve().parent
DATOS = BASE / "datos"
SIMBOLOS = ["SOLUSDT", "ETHUSDT"]
INTERVALOS = {
    "15m": 15 * 60_000,
    "1h": 60 * 60_000,
    "4h": 4 * 60 * 60_000,
    "1d": 24 * 60 * 60_000,
}
SESION = requests.Session()
SESION.headers.update({"User-Agent": "backtest-research-client/1.0"})


class BloqueoGeo(Exception):
    """La API ha respondido con un bloqueo (451/403) o no es accesible."""


def _get(url: str, params: dict, reintentos: int = 5) -> dict | list:
    for intento in range(reintentos):
        try:
            r = SESION.get(url, params=params, timeout=20)
        except requests.RequestException as exc:
            if intento == reintentos - 1:
                raise BloqueoGeo(f"sin conexión con {url}: {exc}") from exc
            time.sleep(1.5 * (intento + 1))
            continue
        if r.status_code in (451, 403):
            raise BloqueoGeo(f"{url} respondió {r.status_code}")
        if r.status_code == 429 or r.status_code >= 500:
            time.sleep(2.0 * (intento + 1))
            continue
        r.raise_for_status()
        return r.json()
    raise RuntimeError(f"demasiados reintentos en {url}")


# --------------------------------------------------------------------------- Binance
class Binance:
    nombre = "binance"
    url = "https://fapi.binance.com"

    def klines(self, simbolo: str, intervalo: str, inicio: int, fin: int) -> pd.DataFrame:
        paso = INTERVALOS[intervalo]
        filas, desde = [], inicio
        while desde < fin:
            datos = _get(f"{self.url}/fapi/v1/klines", {
                "symbol": simbolo, "interval": intervalo, "startTime": desde,
                "endTime": fin - 1, "limit": 1500})
            if not datos:
                break
            filas.extend(datos)
            desde = int(datos[-1][0]) + paso
            time.sleep(0.15)
        df = pd.DataFrame(filas, columns=[
            "open_time", "open", "high", "low", "close", "volume", "close_time",
            "quote_volume", "trades", "taker_buy_base", "taker_buy_quote", "ignore"])
        return df[["open_time", "open", "high", "low", "close", "volume", "quote_volume", "trades"]]

    def funding(self, simbolo: str, inicio: int, fin: int) -> pd.DataFrame:
        filas, desde = [], inicio
        while desde < fin:
            datos = _get(f"{self.url}/fapi/v1/fundingRate", {
                "symbol": simbolo, "startTime": desde, "endTime": fin - 1, "limit": 1000})
            if not datos:
                break
            filas.extend(datos)
            desde = int(datos[-1]["fundingTime"]) + 1
            if len(datos) < 1000:
                break
            time.sleep(0.15)
        df = pd.DataFrame(filas)
        df = df.rename(columns={"fundingTime": "funding_time", "fundingRate": "funding_rate",
                                "markPrice": "mark_price"})
        df["mark_price"] = pd.to_numeric(df.get("mark_price"), errors="coerce")
        return df[["funding_time", "funding_rate", "mark_price"]]

    def filtros(self, simbolos: list[str]) -> dict:
        info = _get(f"{self.url}/fapi/v1/exchangeInfo", {})
        salida = {}
        for s in info["symbols"]:
            if s["symbol"] not in simbolos:
                continue
            f = {x["filterType"]: x for x in s["filters"]}
            salida[s["symbol"]] = {
                "step_size": float(f["MARKET_LOT_SIZE"]["stepSize"]),
                "min_qty": float(f["MARKET_LOT_SIZE"]["minQty"]),
                "min_notional": float(f["MIN_NOTIONAL"]["notional"]),
                "contract_type": s.get("contractType"),
            }
        return salida


# --------------------------------------------------------------------------- Bybit
class Bybit:
    nombre = "bybit"
    url = "https://api.bybit.com"
    _iv = {"15m": "15", "1h": "60", "4h": "240", "1d": "D"}

    def _check(self, d: dict) -> dict:
        if d.get("retCode") != 0:
            raise RuntimeError(f"Bybit error: {d.get('retMsg')}")
        return d["result"]

    def klines(self, simbolo: str, intervalo: str, inicio: int, fin: int) -> pd.DataFrame:
        paso = INTERVALOS[intervalo]
        filas, desde = [], inicio
        while desde < fin:
            hasta = min(fin - 1, desde + paso * 1000 - 1)
            res = self._check(_get(f"{self.url}/v5/market/kline", {
                "category": "linear", "symbol": simbolo, "interval": self._iv[intervalo],
                "start": desde, "end": hasta, "limit": 1000}))
            filas.extend(res["list"])
            desde = hasta + 1
            time.sleep(0.12)
        df = pd.DataFrame(filas, columns=["open_time", "open", "high", "low", "close",
                                          "volume", "quote_volume"])
        df["trades"] = pd.NA
        return df

    def funding(self, simbolo: str, inicio: int, fin: int) -> pd.DataFrame:
        filas, hasta = [], fin - 1
        while hasta > inicio:
            res = self._check(_get(f"{self.url}/v5/market/funding/history", {
                "category": "linear", "symbol": simbolo, "startTime": inicio,
                "endTime": hasta, "limit": 200}))
            lista = res["list"]
            if not lista:
                break
            filas.extend(lista)
            hasta = min(int(x["fundingRateTimestamp"]) for x in lista) - 1
            if len(lista) < 200:
                break
            time.sleep(0.12)
        df = pd.DataFrame(filas).rename(columns={"fundingRateTimestamp": "funding_time",
                                                 "fundingRate": "funding_rate"})
        df["mark_price"] = float("nan")
        return df[["funding_time", "funding_rate", "mark_price"]]

    def filtros(self, simbolos: list[str]) -> dict:
        salida = {}
        for s in simbolos:
            res = self._check(_get(f"{self.url}/v5/market/instruments-info",
                                   {"category": "linear", "symbol": s}))
            lot = res["list"][0]["lotSizeFilter"]
            salida[s] = {"step_size": float(lot["qtyStep"]), "min_qty": float(lot["minOrderQty"]),
                         "min_notional": float(lot.get("minNotionalValue", 5) or 5),
                         "contract_type": res["list"][0].get("contractType")}
        return salida


# --------------------------------------------------------------------------- limpieza
def limpiar_velas(df: pd.DataFrame, intervalo: str, inicio: int, fin: int) -> tuple[pd.DataFrame, dict]:
    paso = INTERVALOS[intervalo]
    df = df.copy()
    for c in ["open_time", "trades"]:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    for c in ["open", "high", "low", "close", "volume", "quote_volume"]:
        df[c] = pd.to_numeric(df[c], errors="coerce").astype(float)
    df["open_time"] = df["open_time"].astype("int64")
    n_bruto = len(df)
    duplicados = int(df.duplicated("open_time").sum())
    df = df.drop_duplicates("open_time").sort_values("open_time")
    df = df[(df["open_time"] >= inicio) & (df["open_time"] < fin)].reset_index(drop=True)
    # La última vela solo es válida si ya ha cerrado: fin <= ahora.
    nulos = int(df[["open", "high", "low", "close", "volume"]].isna().any(axis=1).sum())
    incoherentes = int(((df["high"] < df[["open", "close"]].max(axis=1)) |
                        (df["low"] > df[["open", "close"]].min(axis=1))).sum())
    esperado = (fin - inicio) // paso
    difs = df["open_time"].diff().dropna()
    huecos = difs[difs != paso]
    velas_faltantes = int(((huecos // paso) - 1).sum()) if len(huecos) else 0
    hueco_max = int(huecos.max() // paso - 1) if len(huecos) else 0
    df.insert(1, "datetime_utc", pd.to_datetime(df["open_time"], unit="ms", utc=True)
              .dt.strftime("%Y-%m-%d %H:%M"))
    informe = {"velas_brutas": n_bruto, "velas_limpias": len(df), "velas_esperadas": int(esperado),
               "duplicados_eliminados": duplicados, "velas_faltantes": velas_faltantes,
               "hueco_maximo_velas": hueco_max, "filas_con_nulos": nulos,
               "velas_ohlc_incoherentes": incoherentes,
               "primera": df["datetime_utc"].iloc[0] if len(df) else None,
               "ultima": df["datetime_utc"].iloc[-1] if len(df) else None}
    informe["cobertura_pct"] = round(100 * len(df) / esperado, 3) if esperado else 0
    informe["ok"] = (informe["cobertura_pct"] >= 99.5 and hueco_max <= 12 and nulos == 0
                     and incoherentes == 0)
    return df, informe


def limpiar_funding(df: pd.DataFrame, inicio: int, fin: int) -> tuple[pd.DataFrame, dict]:
    df = df.copy()
    df["funding_time"] = pd.to_numeric(df["funding_time"]).astype("int64")
    df["funding_rate"] = pd.to_numeric(df["funding_rate"], errors="coerce")
    duplicados = int(df.duplicated("funding_time").sum())
    df = df.drop_duplicates("funding_time").sort_values("funding_time")
    df = df[(df["funding_time"] >= inicio) & (df["funding_time"] < fin)].reset_index(drop=True)
    df.insert(1, "datetime_utc", pd.to_datetime(df["funding_time"], unit="ms", utc=True)
              .dt.strftime("%Y-%m-%d %H:%M:%S"))
    difs_h = df["funding_time"].diff().dropna() / 3_600_000
    informe = {"registros": len(df), "duplicados_eliminados": duplicados,
               "intervalo_mediano_h": round(float(difs_h.median()), 2) if len(difs_h) else None,
               "intervalo_maximo_h": round(float(difs_h.max()), 2) if len(difs_h) else None,
               "tasa_media_pct": round(100 * float(df["funding_rate"].mean()), 5),
               "tasa_min_pct": round(100 * float(df["funding_rate"].min()), 5),
               "tasa_max_pct": round(100 * float(df["funding_rate"].max()), 5),
               "primera": df["datetime_utc"].iloc[0] if len(df) else None,
               "ultima": df["datetime_utc"].iloc[-1] if len(df) else None}
    informe["ok"] = len(df) > 0 and (informe["intervalo_maximo_h"] or 99) <= 8.5
    return df, informe


def restar_meses(fecha: datetime, meses: int) -> datetime:
    total = fecha.year * 12 + (fecha.month - 1) - meses
    return fecha.replace(year=total // 12, month=total % 12 + 1)


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--fin", help="fecha final exclusiva AAAA-MM-DD (UTC). Por defecto hoy 00:00 UTC")
    ap.add_argument("--meses", type=int, default=12)
    ap.add_argument("--intervalos", default="1h,4h,1d", help="lista separada por comas (15m,1h,4h,1d)")
    ap.add_argument("--fuente", choices=["auto", "binance", "bybit"], default="auto")
    args = ap.parse_args()
    intervalos = [x.strip() for x in args.intervalos.split(",") if x.strip()]
    for iv in intervalos:
        if iv not in INTERVALOS:
            print(f"Intervalo no soportado: {iv}")
            return 1

    ahora = datetime.now(timezone.utc)
    fin_dt = (datetime.strptime(args.fin, "%Y-%m-%d").replace(tzinfo=timezone.utc) if args.fin
              else ahora.replace(hour=0, minute=0, second=0, microsecond=0))
    if fin_dt > ahora:
        print("La fecha final no puede ser futura (velas sin cerrar).")
        return 1
    ini_dt = restar_meses(fin_dt, args.meses)
    inicio, fin = int(ini_dt.timestamp() * 1000), int(fin_dt.timestamp() * 1000)
    print(f"Periodo: {ini_dt:%Y-%m-%d} -> {fin_dt:%Y-%m-%d} (UTC, fin exclusivo)")

    fuentes = {"binance": [Binance()], "bybit": [Bybit()], "auto": [Binance(), Bybit()]}[args.fuente]
    DATOS.mkdir(exist_ok=True)
    for fuente in fuentes:
        try:
            print(f"Fuente: {fuente.nombre}")
            filtros = fuente.filtros(SIMBOLOS)
            informe: dict = {"velas": {}, "funding": {}}
            for s in SIMBOLOS:
                for iv in intervalos:
                    print(f"  {s} {iv} ...", end=" ", flush=True)
                    df, inf = limpiar_velas(fuente.klines(s, iv, inicio, fin), iv, inicio, fin)
                    df.to_csv(DATOS / f"{s}_{iv}.csv", index=False)
                    informe["velas"][f"{s}_{iv}"] = inf
                    print(f"{inf['velas_limpias']} velas, cobertura {inf['cobertura_pct']}%")
                print(f"  {s} funding ...", end=" ", flush=True)
                df, inf = limpiar_funding(fuente.funding(s, inicio, fin), inicio, fin)
                df.to_csv(DATOS / f"{s}_funding.csv", index=False)
                informe["funding"][s] = inf
                print(f"{inf['registros']} registros")
            break
        except BloqueoGeo as exc:
            print(f"  {fuente.nombre} no disponible ({exc}); probando la siguiente fuente")
    else:
        print("Ninguna fuente disponible.")
        return 1

    (DATOS / "exchange_info.json").write_text(json.dumps(filtros, indent=2), encoding="utf-8")
    meta = {"fuente": fuente.nombre, "inicio_utc": f"{ini_dt:%Y-%m-%d}", "fin_utc": f"{fin_dt:%Y-%m-%d}",
            "inicio_ms": inicio, "fin_ms": fin, "descargado_utc": f"{ahora:%Y-%m-%d %H:%M}",
            "simbolos": SIMBOLOS, "intervalos": intervalos, "verificacion": informe}
    (DATOS / "metadata.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    escribir_verificacion(meta, filtros)
    todo_ok = all(v["ok"] for v in informe["velas"].values()) and all(v["ok"] for v in informe["funding"].values())
    print("Verificación:", "OK" if todo_ok else "CON INCIDENCIAS (ver datos/verificacion_datos.md)")
    return 0 if todo_ok else 2


def escribir_verificacion(meta: dict, filtros: dict) -> None:
    v = meta["verificacion"]
    l = [f"# Verificación de datos", "",
         f"- Fuente: **{meta['fuente']}** (API pública, futuros perpetuos USDT-M)",
         f"- Periodo: {meta['inicio_utc']} → {meta['fin_utc']} (UTC, fin exclusivo)",
         f"- Descargado: {meta['descargado_utc']} UTC", "",
         "## Velas", "",
         "| Serie | Velas | Esperadas | Cobertura | Duplicados | Faltantes | Hueco máx. | Nulos | OHLC incoherentes | OK |",
         "|---|---:|---:|---:|---:|---:|---:|---:|---:|:-:|"]
    for k, x in v["velas"].items():
        l.append(f"| {k} | {x['velas_limpias']} | {x['velas_esperadas']} | {x['cobertura_pct']}% | "
                 f"{x['duplicados_eliminados']} | {x['velas_faltantes']} | {x['hueco_maximo_velas']} | "
                 f"{x['filas_con_nulos']} | {x['velas_ohlc_incoherentes']} | {'✔' if x['ok'] else '✘'} |")
    l += ["", "## Funding", "",
          "| Símbolo | Registros | Intervalo mediano (h) | Intervalo máx. (h) | Media % | Mín % | Máx % | OK |",
          "|---|---:|---:|---:|---:|---:|---:|:-:|"]
    for k, x in v["funding"].items():
        l.append(f"| {k} | {x['registros']} | {x['intervalo_mediano_h']} | {x['intervalo_maximo_h']} | "
                 f"{x['tasa_media_pct']} | {x['tasa_min_pct']} | {x['tasa_max_pct']} | {'✔' if x['ok'] else '✘'} |")
    l += ["", "## Filtros del contrato (para redondear cantidades)", "",
          "| Símbolo | Paso cantidad | Cantidad mín. | Nocional mín. (USDT) |", "|---|---:|---:|---:|"]
    for k, x in filtros.items():
        l.append(f"| {k} | {x['step_size']} | {x['min_qty']} | {x['min_notional']} |")
    (DATOS / "verificacion_datos.md").write_text("\n".join(l) + "\n", encoding="utf-8")


if __name__ == "__main__":
    sys.exit(main())
