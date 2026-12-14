"""Tests del bot de Fase 2 (bot_testnet.py), sin red: el HTTP se simula.

    python -m unittest discover -s tests -v
    (o)  python -m pytest tests -q
"""
import csv
import hashlib
import hmac
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qsl, urlparse

import numpy as np
import pandas as pd

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ))
import backtest as bt  # noqa: E402
import bot_testnet as bot  # noqa: E402

FILTROS = {
    "BTCUSDT": {"tick_size": 0.1, "step_size": 0.001, "min_qty": 0.001, "min_notional": 50.0},
    "ETHUSDT": {"tick_size": 0.01, "step_size": 0.001, "min_qty": 0.001, "min_notional": 20.0},
    "SOLUSDT": {"tick_size": 0.01, "step_size": 0.01, "min_qty": 0.01, "min_notional": 5.0},
}
T0 = pd.Timestamp("2026-12-10 00:00", tz="UTC")
MS = 1_000_000


# =========================================================================== dobles de prueba
class Resp:
    def __init__(self, status=200, datos=None):
        self.status_code, self._d = status, datos

    def json(self):
        return self._d

    @property
    def text(self):
        return json.dumps(self._d)


class HttpFalso:
    """Sesión HTTP simulada: enruta (método, ruta) a funciones y guarda cada petición."""

    def __init__(self, rutas=None):
        self.rutas = rutas or {}
        self.peticiones = []

    def request(self, metodo, url, params=None, headers=None, timeout=None, data=None):
        u = urlparse(url)
        p = dict(parse_qsl(u.query))
        p.update(params or {})
        self.peticiones.append({"metodo": metodo, "url": url, "host": u.hostname, "ruta": u.path,
                                "params": p, "headers": headers or {}})
        h = self.rutas.get((metodo, u.path))
        if h is None:
            return Resp(200, {})
        r = h(p)
        return r if isinstance(r, Resp) else Resp(200, r)

    def de(self, metodo, ruta):
        return [x for x in self.peticiones if x["metodo"] == metodo and x["ruta"] == ruta]


class EjecutorFalso(bot.EjecutorSimulado):
    """Exchange en memoria para probar la lógica del ciclo."""

    modo = "test"

    def __init__(self, reales=None, cierres=None, stops=None, falla_stop=False):
        super().__init__()
        self.reales = reales                       # None ⇒ las del estado
        self.cierres = cierres or {}
        self.stops = stops
        self.falla_stop = falla_stop

    def posiciones(self, simbolos, estado):
        if self.reales is None:
            return super().posiciones(simbolos, estado)
        return {s: self.reales.get(s, 0.0) for s in simbolos}

    def stops_abiertos(self, simbolo):
        return self.stops

    def resultado_cierre(self, simbolo, pos):
        return self.cierres[simbolo]

    def colocar_stop(self, simbolo, direccion, precio_txt):
        if self.falla_stop:
            raise bot.ErrorBinance(-2021, "Order would immediately trigger.")
        return super().colocar_stop(simbolo, direccion, precio_txt)


def velas_planas(n=30, precio=100.0, inicio=T0, freq="4h"):
    idx = pd.date_range(inicio, periods=n, freq=freq)
    df = pd.DataFrame({"open": precio, "high": precio + 1, "low": precio - 1, "close": precio,
                       "volume": 1.0}, index=idx)
    return df


def senales_falsas(df, senal=0, atr=1.0, canal_sup=None, canal_inf=None):
    out = df.copy()
    out["atr"] = atr
    out["senal"] = 0
    out.iloc[-1, out.columns.get_loc("senal")] = senal
    out["canal_sup"] = canal_sup if canal_sup is not None else df["close"].iloc[-1] - 1
    out["canal_inf"] = canal_inf if canal_inf is not None else df["close"].iloc[-1] + 1
    out["regimen"] = senal
    return out


def ahora_tras(df):
    return int((df.index[-1] + pd.Timedelta(hours=4)).value // MS) + 120_000


def posicion(direccion=1, precio=100.0, stop=98.0, cantidad=3.0, ultima_vela=None, t_entrada=None):
    return {"direccion": direccion, "cantidad": cantidad, "precio_entrada": precio,
            "t_entrada_ms": t_entrada or int(T0.value // MS), "senal_utc": T0.isoformat(),
            "atr_entrada": 1.0, "stop_inicial": stop, "stop": stop, "extremo": precio,
            "riesgo_eur": cantidad * abs(precio - stop), "ultima_vela_ms": ultima_vela or int(T0.value // MS),
            "orden_entrada": 1, "stop_orden": {"id": 7, "via": "order"}, "fuerza": 0.5}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ruta_trades = Path(self.tmp.name) / "paper_trades.csv"
        self.avisos = []

    def tearDown(self):
        self.tmp.cleanup()

    def avisar(self, txt):
        self.avisos.append(txt)

    def ciclo(self, estado, ej, velas, senales, ahora, forzar=False, filtros=FILTROS):
        with mock.patch.object(bot, "preparar_senales", side_effect=lambda d4, d1: senales[id_de(velas, d4)]):
            return bot.ejecutar_ciclo(estado, ej, velas, filtros, ahora, forzar=forzar,
                                      avisar=self.avisar, ruta_trades=self.ruta_trades)

    def filas_csv(self):
        with self.ruta_trades.open(encoding="utf-8") as f:
            return list(csv.DictReader(f))


def id_de(velas, df4h):
    for s, (d4, _) in velas.items():
        if d4.index[-1] == df4h.index[-1] and d4["close"].iloc[-1] == df4h["close"].iloc[-1] \
                and d4.attrs.get("simbolo") == df4h.attrs.get("simbolo"):
            return s
    raise KeyError("símbolo no encontrado")


def mercado(precios, n=30):
    """{símbolo: (df4h, df1d)} con precios planos distintos por símbolo."""
    out = {}
    for s, p in precios.items():
        d4 = velas_planas(n, p)
        d4.attrs["simbolo"] = s
        out[s] = (d4, velas_planas(10, p, inicio=T0 - pd.Timedelta(days=10), freq="1D"))
    return out


# =========================================================================== 1. seguridad
class TestSeguridad(unittest.TestCase):
    def test_bloquea_urls_que_no_son_testnet(self):
        for url in ["https://fapi.binance.com", "https://api.binance.com", "http://testnet.binancefuture.com",
                    "https://testnet.binancefuture.com.evil.io", "https://fapi.binance.com/?x=testnet.binancefuture.com",
                    "https://testnet.binancefuture.com:8443"]:
            with self.subTest(url=url), self.assertRaises(bot.ErrorSeguridad):
                bot.ClienteTestnet("k", "s", base_url=url, sesion=HttpFalso())

    def test_acepta_testnet(self):
        c = bot.ClienteTestnet("k", "s", sesion=HttpFalso())
        self.assertEqual(c.base_url, "https://testnet.binancefuture.com")

    def test_bloqueo_antes_de_cada_peticion(self):
        http = HttpFalso()
        c = bot.ClienteTestnet("k", "s", sesion=http)
        c.base_url = "https://fapi.binance.com"      # manipulación tras crear el cliente
        with self.assertRaises(bot.ErrorSeguridad):
            c.orden_mercado("BTCUSDT", "BUY", "0.001")
        self.assertEqual(http.peticiones, [])        # no salió ninguna petición

    def test_sin_claves_no_hay_cliente(self):
        with self.assertRaises(ValueError):
            bot.ClienteTestnet("", "", sesion=HttpFalso())

    def test_main_sin_claves_pasa_a_dry_run(self):
        with mock.patch.dict("os.environ", {}, clear=True), \
                mock.patch.object(bot, "ClienteTestnet", side_effect=AssertionError("no debe crearse")), \
                mock.patch.object(bot, "descargar_velas", return_value=mercado({"BTCUSDT": 100.0})), \
                mock.patch.object(bot.DatosMercado, "filtros", return_value=FILTROS), \
                mock.patch.object(bot, "guardar_estado", side_effect=AssertionError("dry-run no guarda")), \
                mock.patch.object(bot, "cargar_estado", return_value=bot.estado_inicial()):
            self.assertEqual(bot.main(["--live-testnet"]), 0)


# =========================================================================== 2. firma y redondeos
class TestFirmaYRedondeo(unittest.TestCase):
    def test_firma_hmac_ejemplo_oficial(self):
        # Ejemplo de la documentación de Binance (HMAC-SHA256 estándar)
        secreto = "NhqPtmdSJYdKjVHjA7PZj4Mge3R5YNiP1e3UZjInClVN65XAbvqqM6A7H5fATj0j"
        c = bot.ClienteTestnet("k", secreto, sesion=HttpFalso())
        params = {"symbol": "LTCBTC", "side": "BUY", "type": "LIMIT", "timeInForce": "GTC", "quantity": 1,
                  "price": 0.1, "recvWindow": 5000, "timestamp": 1499827319559}
        q = c.firmar(params)
        self.assertTrue(q.endswith("&signature=c8db56825ae71d6d79447849e617115f4a920fa2acdcab2b053c4b2838bd6b71"))

    def test_peticion_firmada_lleva_cabecera_timestamp_y_firma_valida(self):
        http = HttpFalso({("POST", "/fapi/v1/order"): lambda p: {"orderId": 1, "avgPrice": "100", "executedQty": "1"}})
        c = bot.ClienteTestnet("CLAVE", "SECRETO", sesion=http)
        c.orden_mercado("BTCUSDT", "BUY", "0.001")
        pet = http.peticiones[0]
        self.assertEqual(pet["host"], "testnet.binancefuture.com")
        self.assertEqual(pet["headers"]["X-MBX-APIKEY"], "CLAVE")
        query = urlparse(pet["url"]).query
        cuerpo, firma = query.rsplit("&signature=", 1)
        self.assertEqual(firma, hmac.new(b"SECRETO", cuerpo.encode(), hashlib.sha256).hexdigest())
        self.assertIn("timestamp", pet["params"])
        self.assertNotIn("SECRETO", pet["url"])

    def test_redondeo_precio_tick(self):
        self.assertEqual(bot.redondear_precio(45086.73, 0.1, "abajo"), 45086.7)
        self.assertEqual(bot.redondear_precio(45086.71, 0.1, "arriba"), 45086.8)
        self.assertEqual(bot.redondear_precio(54.789, 0.01, "cercano"), 54.79)
        self.assertEqual(bot.redondear_precio(1389.5, 0.01, "abajo"), 1389.5)     # ya en tick: no cambia
        # stop: largo hacia abajo y corto hacia arriba (nunca más cerca del precio)
        self.assertEqual(bot.stop_redondeado(57.0549, 1, 0.01), 57.05)
        self.assertEqual(bot.stop_redondeado(57.0549, -1, 0.01), 57.06)

    def test_redondeo_cantidad_step(self):
        self.assertEqual(bot.redondear_cantidad(0.0039, 0.001), 0.003)
        self.assertEqual(bot.redondear_cantidad(2.659999, 0.01), 2.65)
        self.assertEqual(bot.redondear_cantidad(0.3, 0.1), 0.3)                    # sin 0.30000000000000004
        self.assertEqual(bot.formato_num(0.1 + 0.2, 0.01), "0.30")
        self.assertEqual(bot.formato_num(45086.7, 0.1), "45086.7")
        self.assertEqual(bot.formato_num(3.0, 1.0), "3")

    def test_tamano_igual_que_backtest(self):
        # 2 % de 300 = 6 USDT a 2×ATR; tope x5 y redondeo hacia abajo
        q, motivo = bot.tamano_posicion(300.0, atr=1.13146, precio_ref=57.06, nocional_abierto=0.0,
                                        filtro=FILTROS["SOLUSDT"])
        self.assertEqual((q, motivo), (2.65, ""))
        q, _ = bot.tamano_posicion(300.0, atr=0.01, precio_ref=100.0, nocional_abierto=0.0, filtro=FILTROS["SOLUSDT"])
        self.assertEqual(q, 15.0)                                                   # 5 × 300 / 100
        q, motivo = bot.tamano_posicion(300.0, atr=851.0, precio_ref=46789.5, nocional_abierto=1495.0,
                                        filtro=FILTROS["BTCUSDT"])
        self.assertEqual((q, motivo), (0.0, "sin_margen"))


# =========================================================================== 3. velas cerradas y consistencia
class TestVelasCerradas(unittest.TestCase):
    def fila(self, open_ms, close_ms, c=100.0):
        return [open_ms, str(c), str(c + 1), str(c - 1), str(c), "10", close_ms, "0", 1, "0", "0", "0"]

    def test_descarta_vela_en_curso(self):
        h = 4 * 3600 * 1000
        filas = [self.fila(0, h - 1), self.fila(h, 2 * h - 1), self.fila(2 * h, 3 * h - 1)]
        df = bot.klines_a_df(filas, ahora=2 * h + 60_000)                         # la 3.ª sigue abierta
        self.assertEqual(len(df), 2)
        self.assertTrue((df["close_time"] <= 2 * h + 60_000).all())
        self.assertEqual(len(bot.klines_a_df(filas, ahora=3 * h)), 3)             # ya cerrada

    def test_fuente_de_respaldo_si_la_ip_esta_bloqueada(self):
        h = 4 * 3600 * 1000
        filas = [self.fila(0, h - 1), self.fila(h, 2 * h - 1)]
        http = HttpFalso({("GET", "/fapi/v1/klines"): lambda p: Resp(451, {"msg": "restricted location"}),
                          ("GET", "/api/v3/klines"): lambda p: filas})
        d = bot.DatosMercado(sesion=http)
        df = d.velas("BTCUSDT", "4h", ahora=2 * h)
        self.assertEqual(len(df), 2)
        self.assertEqual(d.fuente_usada, "binance_spot")

    def test_regimen_de_hoy_usa_el_cierre_de_ayer(self):
        # Diario solo con días CERRADOS: el día en curso debe recibir el régimen de ayer, no 0.
        dias = pd.date_range("2026-01-01", periods=260, freq="1D", tz="UTC")
        cierres = np.linspace(100, 300, 260)                                      # tendencia alcista
        d1 = pd.DataFrame({"open": cierres, "high": cierres, "low": cierres, "close": cierres, "volume": 1.0},
                          index=dias)
        intradia = pd.date_range(dias[-1] + pd.Timedelta(days=1), periods=6, freq="4h", tz="UTC")
        sin_fila = bt.regimen_diario(intradia, d1, 200)
        con_fila = bt.regimen_diario(intradia, bot.diario_para_regimen(d1), 200)
        self.assertTrue((sin_fila == 0).all())                                     # el fallo que se evita
        self.assertTrue((con_fila == 1).all())
        # y el cierre del día en curso nunca interviene: cambiarlo no altera nada
        d1b = d1.copy()
        d1b.iloc[-1, d1b.columns.get_loc("close")] = 1.0                           # ayer se hunde...
        self.assertTrue((bt.regimen_diario(intradia, bot.diario_para_regimen(d1b), 200) == -1).all())

    @unittest.skipUnless((RAIZ / "datos" / "BTCUSDT_4h.csv").exists(), "sin datos locales")
    def test_senales_identicas_al_backtest_con_ventana_de_1500_velas(self):
        """El bot calcula con 1500 velas 4h; el backtest con 4 años: deben coincidir al final."""
        d4, d1 = bt.cargar_velas("BTCUSDT", "4h"), bt.cargar_velas("BTCUSDT", "1d")
        completo = bt.calcular_senales(d4, bot.CFG, diario=d1)
        corte = d4.index[-1]
        d4v = d4.iloc[-1500:]
        d1v = d1[d1.index < corte.floor("1D")].iloc[-1500:]                       # sin el día en curso
        bot_s = bot.preparar_senales(d4v, d1v)
        ult = 300
        pd.testing.assert_series_equal(bot_s["senal"].iloc[-ult:], completo["senal"].iloc[-ult:],
                                       check_names=False, check_dtype=False)
        np.testing.assert_allclose(bot_s["atr"].iloc[-ult:], completo["atr"].iloc[-ult:], rtol=1e-9)


# =========================================================================== 4. ciclo: idempotencia y prioridad
class TestCiclo(Base):
    def test_idempotencia_no_reprocesa_la_misma_vela(self):
        velas = mercado({"BTCUSDT": 100.0, "SOLUSDT": 50.0})
        sen = {s: senales_falsas(v[0], senal=1, atr=1.0) for s, v in velas.items()}
        estado = bot.estado_inicial()
        ahora = ahora_tras(velas["BTCUSDT"][0])
        ej = EjecutorFalso(stops=[{"id": 1}])
        r1 = self.ciclo(estado, ej, velas, sen, ahora)
        self.assertTrue(r1["procesada"])
        n_acciones = len(ej.acciones)
        self.assertGreater(n_acciones, 0)
        r2 = self.ciclo(estado, ej, velas, sen, ahora + 3_600_000)
        self.assertFalse(r2["procesada"])
        self.assertEqual(len(ej.acciones), n_acciones)                              # ninguna orden más
        self.assertEqual(estado["ultima_vela_utc"], velas["BTCUSDT"][0].index[-1].isoformat())
        r3 = self.ciclo(estado, ej, velas, sen, ahora, forzar=True)                 # --forzar
        self.assertTrue(r3["procesada"])

    def test_prioriza_mayor_fuerza_relativa_con_tope_1_por_direccion(self):
        velas = mercado({"BTCUSDT": 47000.0, "ETHUSDT": 1450.0, "SOLUSDT": 57.0})
        sen = {
            # BTC rompe 0,2 ATR por encima del canal; SOL 0,9 ATR → gana SOL
            "BTCUSDT": senales_falsas(velas["BTCUSDT"][0], 1, atr=800.0, canal_sup=47000.0 - 160.0),
            "ETHUSDT": senales_falsas(velas["ETHUSDT"][0], 0, atr=28.0),
            "SOLUSDT": senales_falsas(velas["SOLUSDT"][0], 1, atr=1.0, canal_sup=57.0 - 0.9),
        }
        estado = bot.estado_inicial()
        ej = EjecutorFalso(stops=[{"id": 1}])
        r = self.ciclo(estado, ej, velas, sen, ahora_tras(velas["BTCUSDT"][0]))
        self.assertEqual([e[0] for e in r["entradas"]], ["SOLUSDT"])
        self.assertIn(("BTCUSDT", "misma_direccion"), r["descartadas"])
        self.assertEqual(list(estado["posiciones"]), ["SOLUSDT"])
        self.assertTrue(any("MARKET BUY 3.00 SOLUSDT" in a for a in ej.acciones))
        self.assertAlmostEqual(estado["posiciones"]["SOLUSDT"]["fuerza"], 0.9, places=6)

    def test_priorizar_respeta_posicion_ya_abierta_y_permite_la_otra_direccion(self):
        c = [bot.Candidato("BTCUSDT", 1, 1, 1, 2.0, T0), bot.Candidato("ETHUSDT", -1, 1, 1, 0.1, T0),
             bot.Candidato("SOLUSDT", -1, 1, 1, 0.5, T0)]
        elegidos, descartados = bot.priorizar(c, {1: 1}, 1)                          # ya hay un largo
        self.assertEqual([x.simbolo for x in elegidos], ["SOLUSDT"])
        self.assertEqual({x.simbolo for x in descartados}, {"BTCUSDT", "ETHUSDT"})

    def test_sin_entradas_con_kill_switch_o_parada_global(self):
        velas = mercado({"SOLUSDT": 57.0})
        sen = {"SOLUSDT": senales_falsas(velas["SOLUSDT"][0], 1, atr=1.0)}
        for clave in ("kill_switch_dia", "parada_global"):
            with self.subTest(clave=clave):
                estado = bot.estado_inicial()
                ahora = ahora_tras(velas["SOLUSDT"][0])
                estado["dia_utc"] = pd.Timestamp(ahora, unit="ms", tz="UTC").strftime("%Y-%m-%d")
                estado[clave] = True
                ej = EjecutorFalso()
                r = self.ciclo(estado, ej, velas, sen, ahora)
                self.assertEqual(r["entradas"], [])
                self.assertEqual(ej.acciones, [])


# =========================================================================== 5. órdenes y trailing
class TestOrdenes(Base):
    def cliente(self, rutas):
        http = HttpFalso(rutas)
        return bot.ClienteTestnet("k", "s", sesion=http), http

    def test_market_y_stop_market_en_el_servidor(self):
        c, http = self.cliente({
            ("POST", "/fapi/v1/order"): lambda p: ({"orderId": 11, "avgPrice": "57.10", "executedQty": "2.65",
                                                    "updateTime": 1} if p["type"] == "MARKET" else {"orderId": 12}),
            ("GET", "/fapi/v2/positionRisk"): lambda p: [],
            ("GET", "/fapi/v1/openOrders"): lambda p: [{"orderId": 12, "type": "STOP_MARKET", "stopPrice": "54.81"}],
        })
        velas = mercado({"SOLUSDT": 57.06})
        sen = {"SOLUSDT": senales_falsas(velas["SOLUSDT"][0], 1, atr=1.13146)}
        estado = bot.estado_inicial()
        self.ciclo(estado, bot.EjecutorTestnet(c), velas, sen, ahora_tras(velas["SOLUSDT"][0]))
        ordenes = http.de("POST", "/fapi/v1/order")
        self.assertEqual([o["params"]["type"] for o in ordenes], ["MARKET", "STOP_MARKET"])
        mkt, stp = ordenes[0]["params"], ordenes[1]["params"]
        self.assertEqual((mkt["side"], mkt["quantity"]), ("BUY", "2.65"))
        self.assertEqual(stp["side"], "SELL")
        self.assertEqual(stp["closePosition"], "true")
        self.assertEqual(stp["workingType"], "MARK_PRICE")
        self.assertEqual(stp["stopPrice"], "54.83")                                 # 57.10 − 2·1.13146 = 54.837 → tick abajo
        self.assertNotIn("quantity", stp)
        pos = estado["posiciones"]["SOLUSDT"]
        self.assertEqual((pos["precio_entrada"], pos["stop"], pos["stop_orden"]["id"]), (57.10, 54.83, 12))
        self.assertAlmostEqual(pos["riesgo_eur"], 2.65 * (57.10 - 54.83))

    def test_stop_usa_algo_order_si_binance_lo_exige(self):
        c, http = self.cliente({
            ("POST", "/fapi/v1/order"): lambda p: Resp(400, {"code": -4120, "msg": "use algo order"}),
            ("POST", "/fapi/v1/algoOrder"): lambda p: {"algoId": 99},
        })
        r = c.colocar_stop("BTCUSDT", "SELL", "45086.7")
        self.assertEqual(r, {"id": 99, "via": "algo"})
        p = http.de("POST", "/fapi/v1/algoOrder")[0]["params"]
        self.assertEqual((p["algoType"], p["type"], p["triggerPrice"], p["closePosition"], p["workingType"]),
                         ("CONDITIONAL", "STOP_MARKET", "45086.7", "true", "MARK_PRICE"))

    def test_trailing_solo_se_mueve_si_mejora(self):
        ultima = int((T0 + pd.Timedelta(hours=4 * 28)).value // MS)                 # ya vistas hasta la 28
        velas = mercado({"SOLUSDT": 100.0})
        d4 = velas["SOLUSDT"][0]
        d4.iloc[-1, d4.columns.get_loc("high")] = 110.0                             # nuevo máximo → stop 110 − 3,5 = 106,5
        sen = {"SOLUSDT": senales_falsas(d4, 0, atr=1.0)}
        estado = bot.estado_inicial()
        estado["posiciones"]["SOLUSDT"] = posicion(1, precio=100.0, stop=98.0, ultima_vela=ultima)
        ej = EjecutorFalso(stops=[{"id": 7}])
        r = self.ciclo(estado, ej, velas, sen, ahora_tras(d4))
        self.assertEqual(r["stops_movidos"], [("SOLUSDT", 98.0, 106.5)])
        self.assertEqual(ej.acciones, ["CANCELAR stop SOLUSDT 7",
                                       "STOP_MARKET SELL SOLUSDT @ 106.50 (closePosition, MARK_PRICE)"])
        # siguiente vela: el máximo baja → el stop candidato empeora → ninguna orden
        d4b = pd.concat([d4, velas_planas(1, 104.0, inicio=d4.index[-1] + pd.Timedelta(hours=4))])
        d4b.attrs["simbolo"] = "SOLUSDT"
        velas2 = {"SOLUSDT": (d4b, velas["SOLUSDT"][1])}
        sen2 = {"SOLUSDT": senales_falsas(d4b, 0, atr=2.0)}
        ej2 = EjecutorFalso(stops=[{"id": 8}])
        r2 = self.ciclo(estado, ej2, velas2, sen2, ahora_tras(d4b))
        self.assertEqual(r2["stops_movidos"], [])
        self.assertEqual(ej2.acciones, [])
        self.assertEqual(estado["posiciones"]["SOLUSDT"]["stop"], 106.5)

    def test_trailing_corto_baja_y_redondea_hacia_arriba(self):
        ultima = int((T0 + pd.Timedelta(hours=4 * 28)).value // MS)
        velas = mercado({"ETHUSDT": 1450.0})
        d4 = velas["ETHUSDT"][0]
        d4.iloc[-1, d4.columns.get_loc("low")] = 1400.004
        sen = {"ETHUSDT": senales_falsas(d4, 0, atr=10.0)}
        estado = bot.estado_inicial()
        estado["posiciones"]["ETHUSDT"] = posicion(-1, precio=1450.0, stop=1480.0, ultima_vela=ultima)
        ej = EjecutorFalso(stops=[{"id": 7}])
        r = self.ciclo(estado, ej, velas, sen, ahora_tras(d4))
        self.assertEqual(r["stops_movidos"], [("ETHUSDT", 1480.0, 1435.01)])         # 1400.004 + 35 → arriba

    def test_stop_rechazado_cierra_a_mercado(self):
        velas = mercado({"SOLUSDT": 57.0})
        sen = {"SOLUSDT": senales_falsas(velas["SOLUSDT"][0], 1, atr=1.0)}
        estado = bot.estado_inicial()
        ahora = ahora_tras(velas["SOLUSDT"][0])
        ej = EjecutorFalso(stops=[], falla_stop=True,
                           cierres={"SOLUSDT": {"pnl_neto": -0.1, "precio_salida": 56.9, "t_ms": ahora}})
        self.ciclo(estado, ej, velas, sen, ahora)
        self.assertEqual(estado["posiciones"], {})
        self.assertTrue(any("reduceOnly" in a for a in ej.acciones))
        self.assertEqual(self.filas_csv()[0]["motivo_salida"], "cierre_emergencia")

    def test_repone_el_stop_si_desaparecio_del_servidor(self):
        ultima = int((T0 + pd.Timedelta(hours=4 * 29)).value // MS)                 # sin velas nuevas
        velas = mercado({"BTCUSDT": 100.0})
        sen = {"BTCUSDT": senales_falsas(velas["BTCUSDT"][0], 0)}
        estado = bot.estado_inicial()
        estado["posiciones"]["BTCUSDT"] = posicion(1, stop=98.0, ultima_vela=ultima)
        ej = EjecutorFalso(stops=[])
        self.ciclo(estado, ej, velas, sen, ahora_tras(velas["BTCUSDT"][0]))
        self.assertEqual(ej.acciones, ["STOP_MARKET SELL BTCUSDT @ 98.0 (closePosition, MARK_PRICE)"])


# =========================================================================== 6. cierres fuera de ciclo y paradas
class TestCierres(Base):
    def test_detecta_stop_nocturno_via_http_y_activa_kill_switch(self):
        velas = mercado({"BTCUSDT": 47000.0})
        ahora = ahora_tras(velas["BTCUSDT"][0])
        t_stop = ahora - 60_000                                                     # hoy, 00:01 UTC
        http = HttpFalso({
            ("GET", "/fapi/v2/positionRisk"): lambda p: [{"symbol": "BTCUSDT", "positionAmt": "0"}],
            ("GET", "/fapi/v1/income"): lambda p: [
                {"incomeType": "REALIZED_PNL", "income": "-18.50"}, {"incomeType": "COMMISSION", "income": "-0.70"},
                {"incomeType": "FUNDING_FEE", "income": "-0.10"}, {"incomeType": "TRANSFER", "income": "1000"}],
            ("GET", "/fapi/v1/userTrades"): lambda p: [
                {"side": "BUY", "qty": "0.003", "price": "47000", "time": 1},
                {"side": "SELL", "qty": "0.002", "price": "45000", "time": t_stop - 10},
                {"side": "SELL", "qty": "0.001", "price": "44990", "time": t_stop}],
        })
        c = bot.ClienteTestnet("k", "s", sesion=http)
        estado = bot.estado_inicial()
        estado["dia_utc"] = pd.Timestamp(t_stop, unit="ms", tz="UTC").strftime("%Y-%m-%d")
        estado["posiciones"]["BTCUSDT"] = posicion(1, precio=47000.0, stop=45000.0, cantidad=0.003)
        sen = {"BTCUSDT": senales_falsas(velas["BTCUSDT"][0], 1, atr=800.0)}       # habría señal…
        r = self.ciclo(estado, bot.EjecutorTestnet(c), velas, sen, ahora)
        self.assertEqual(r["cierres"], ["BTCUSDT"])
        self.assertAlmostEqual(estado["capital"], 300.0 - 19.30)
        self.assertTrue(estado["kill_switch_dia"])                                  # −6,4 % ≤ −6 %
        self.assertEqual(r["entradas"], [])                                         # …pero no entra
        self.assertEqual(http.de("POST", "/fapi/v1/order"), [])
        fila = self.filas_csv()[0]
        self.assertEqual((fila["simbolo"], fila["direccion"], fila["motivo_salida"]), ("BTCUSDT", "largo", "stop_inicial"))
        self.assertAlmostEqual(float(fila["pnl_neto"]), -19.30)
        self.assertAlmostEqual(float(fila["precio_salida"]), (0.002 * 45000 + 0.001 * 44990) / 0.003, places=4)
        self.assertAlmostEqual(float(fila["R"]), -19.30 / 6.0, places=3)
        self.assertNotIn("BTCUSDT", estado["posiciones"])
        self.assertTrue(any("KILL-SWITCH" in a for a in self.avisos))
        self.assertTrue(http.de("DELETE", "/fapi/v1/allOpenOrders"))               # limpia restos

    def test_parada_global_menos_25_desde_el_pico(self):
        velas = mercado({"SOLUSDT": 57.0})
        ahora = ahora_tras(velas["SOLUSDT"][0])
        estado = bot.estado_inicial()
        estado.update(capital=305.0, pico_capital=400.0, capital_inicio_dia=305.0,
                      dia_utc=pd.Timestamp(ahora, unit="ms", tz="UTC").strftime("%Y-%m-%d"))
        estado["posiciones"]["SOLUSDT"] = posicion(1, precio=57.0, stop=56.0, cantidad=5.0)
        estado["posiciones"]["SOLUSDT"]["stop"] = 56.5                              # trailing ya movido
        ej = EjecutorFalso(reales={}, cierres={"SOLUSDT": {"pnl_neto": -6.0, "precio_salida": 56.5, "t_ms": ahora}})
        sen = {"SOLUSDT": senales_falsas(velas["SOLUSDT"][0], 1, atr=1.0)}
        r = self.ciclo(estado, ej, velas, sen, ahora)
        self.assertTrue(estado["parada_global"])                                    # 299 ≤ 0,75 × 400
        self.assertFalse(estado["kill_switch_dia"])                                 # −2 % en el día: no
        self.assertEqual(r["entradas"], [])
        self.assertEqual(self.filas_csv()[0]["motivo_salida"], "trailing_stop")
        self.assertTrue(any("PARADA GLOBAL" in a for a in self.avisos))

    def test_stop_de_ayer_no_dispara_el_kill_switch_de_hoy(self):
        velas = mercado({"SOLUSDT": 57.0})
        ahora = ahora_tras(velas["SOLUSDT"][0])
        ayer = ahora - 24 * 3_600_000
        estado = bot.estado_inicial()
        estado["dia_utc"] = pd.Timestamp(ayer - 3_600_000, unit="ms", tz="UTC").strftime("%Y-%m-%d")
        estado["posiciones"]["SOLUSDT"] = posicion(1, precio=57.0, stop=56.0, cantidad=5.0)
        ej = EjecutorFalso(reales={}, cierres={"SOLUSDT": {"pnl_neto": -20.0, "precio_salida": 53.0, "t_ms": ayer}})
        sen = {"SOLUSDT": senales_falsas(velas["SOLUSDT"][0], 1, atr=1.0)}
        r = self.ciclo(estado, ej, velas, sen, ahora)
        self.assertFalse(estado["kill_switch_dia"])                                 # el día cambió
        self.assertEqual(estado["capital_inicio_dia"], 280.0)
        self.assertEqual([e[0] for e in r["entradas"]], ["SOLUSDT"])                # hoy puede entrar

    def test_posicion_huerfana_no_se_toca_y_cuenta_para_el_tope(self):
        velas = mercado({"BTCUSDT": 47000.0, "SOLUSDT": 57.0})
        sen = {"BTCUSDT": senales_falsas(velas["BTCUSDT"][0], 0, atr=800.0),
               "SOLUSDT": senales_falsas(velas["SOLUSDT"][0], 1, atr=1.0)}
        estado = bot.estado_inicial()
        ej = EjecutorFalso(reales={"BTCUSDT": 0.01})                                 # largo manual
        r = self.ciclo(estado, ej, velas, sen, ahora_tras(velas["BTCUSDT"][0]))
        self.assertEqual(r["entradas"], [])
        self.assertIn(("SOLUSDT", "misma_direccion"), r["descartadas"])
        self.assertTrue(any("no reconoce" in a for a in self.avisos))


# =========================================================================== 7. Telegram y estado
class TestTelegramYEstado(unittest.TestCase):
    def test_telegram_que_falla_no_rompe(self):
        class Rota:
            def request(self, *a, **k):
                raise ConnectionError("sin red")
        n = bot.Notificador("TOKEN", "123", sesion=Rota())
        with self.assertLogs("bot", level="WARNING"):
            n("prueba")                                                              # no lanza
        self.assertEqual(n.enviados, ["prueba"])

    def test_telegram_inactivo_sin_variables(self):
        http = HttpFalso()
        n = bot.Notificador(None, None, sesion=http)
        n("hola")
        self.assertEqual(http.peticiones, [])

    def test_estado_ida_y_vuelta(self):
        with tempfile.TemporaryDirectory() as d:
            ruta = Path(d) / "estado_bot.json"
            est = bot.estado_inicial()
            est["posiciones"]["BTCUSDT"] = posicion()
            bot.guardar_estado(est, ruta)
            self.assertEqual(bot.cargar_estado(ruta), est)
            self.assertEqual(bot.cargar_estado(Path(d) / "no_existe.json")["capital"], 300.0)


# =========================================================================== 8. paper trading local (--paper-local)
def senales_paper(df, senales=None, atr=1.0, distancia_canal=1.0):
    """Señales simuladas sobre TODA la serie: {posición: dirección}; fuerza = distancia_canal/atr."""
    out = df.copy()
    out["atr"] = atr
    out["senal"] = 0
    for i, d in (senales or {}).items():
        out.iloc[i, out.columns.get_loc("senal")] = d
    out["canal_sup"] = out["close"] - distancia_canal
    out["canal_inf"] = out["close"] + distancia_canal
    out["regimen"] = 0
    return out


def ms_de(t):
    return int(pd.Timestamp(t).value // MS)


def fijar_vela(df, i, o, h, l, c):
    for col, v in zip(("open", "high", "low", "close"), (o, h, l, c)):
        df.iloc[i, df.columns.get_loc(col)] = v


class BasePaper(Base):
    PRECIOS = {"BTCUSDT": 100.0, "ETHUSDT": 50.0, "SOLUSDT": 10.0}

    def setUp(self):
        super().setUp()
        self.velas = mercado(self.PRECIOS)
        self.idx = self.velas["BTCUSDT"][0].index
        self.sen = {}

    def preparar(self, extra=None):
        """Señales de cada símbolo, recalculadas tras modificar velas (extra: {símbolo: kwargs})."""
        extra = extra or {}
        self.sen = {s: senales_paper(self.velas[s][0], **extra.get(s, {})) for s in self.velas}

    def paper(self, estado):
        with mock.patch.object(bot, "preparar_senales",
                               side_effect=lambda d4, d1: self.sen[id_de(self.velas, d4)]):
            return bot.ejecutar_paper_local(estado, self.velas, FILTROS, ahora_tras(self.velas["BTCUSDT"][0]),
                                            avisar=self.avisar, ruta_trades=self.ruta_trades)

    def estado_con(self, ultima_i, **posiciones):
        est = bot.estado_inicial()
        est["ultima_vela_utc"] = self.idx[ultima_i].isoformat()
        est["dia_utc"] = self.idx[ultima_i].strftime("%Y-%m-%d")
        est["modo"] = "paper-local"
        for s, pos in posiciones.items():
            pos.setdefault("comision_entrada", 0.15)
            est["posiciones"][s] = pos
        return est


class TestPaperLocal(BasePaper):
    def test_inicializacion_solo_ultima_vela(self):
        # Señal antigua en la vela 10 (no se opera en el pasado) y señal real en la última (29)
        self.preparar({"BTCUSDT": {"senales": {10: 1, 29: 1}}})
        est = bot.estado_inicial()
        r = self.paper(est)
        self.assertTrue(r["procesada"])
        self.assertEqual(r["velas_procesadas"], [self.idx[-1].isoformat()])
        self.assertEqual(est["ultima_vela_utc"], self.idx[-1].isoformat())
        pos = est["posiciones"]["BTCUSDT"]
        self.assertAlmostEqual(pos["precio_entrada"], 100.0 * 1.0005)               # slippage en contra
        self.assertAlmostEqual(pos["cantidad"], 3.0)                                 # 2 % de 300 / (2·ATR)
        self.assertAlmostEqual(pos["stop"], 98.0)                                    # 98,05 → abajo al tick
        com = 3.0 * 100.05 * 0.0005
        self.assertAlmostEqual(pos["comision_entrada"], com)
        self.assertAlmostEqual(est["capital"], 300.0 - com)                          # comisión al abrir
        self.assertEqual(est["modo"], "paper-local")
        self.assertEqual(len(est["posiciones"]), 1)
        self.assertFalse(self.ruta_trades.exists())

    def test_catch_up_con_stop_saltado_y_orden_cronologico(self):
        # PC apagado desde la vela 24: cierran 25..29. El stop salta en la 27 y en la 28 hay una
        # señal nueva de BTC, que solo puede abrirse porque la 27 se procesó antes (orden).
        df = self.velas["BTCUSDT"][0]
        fijar_vela(df, 27, 100.0, 100.5, 95.0, 96.0)
        fijar_vela(df, 28, 96.0, 97.0, 95.5, 96.0)
        fijar_vela(df, 29, 96.0, 97.0, 95.5, 96.0)
        self.preparar({"BTCUSDT": {"senales": {26: 1, 28: 1}}})                      # 26: con posición → nada
        est = self.estado_con(24, BTCUSDT=posicion(1, 100.0, 98.0, 3.0, ultima_vela=ms_de(self.idx[24])))
        r = self.paper(est)

        self.assertEqual(r["velas_procesadas"], [t.isoformat() for t in self.idx[25:30]])
        salida = 98.0 * (1 - 0.0005)                                                 # stop − slippage
        bruto = 3.0 * (salida - 100.0)
        com_sal = 3.0 * salida * 0.0005
        self.assertEqual(r["cierres"][0][:3], ("BTCUSDT", self.idx[27].isoformat(), "stop_inicial"))
        filas = self.filas_csv()
        self.assertEqual(len(filas), 1)
        f = filas[0]
        self.assertEqual(f["modo"], "paper-local")
        self.assertEqual(f["motivo_salida"], "stop_inicial")
        self.assertEqual(f["salida_utc"], bot.iso(ms_de(self.idx[27])))
        self.assertAlmostEqual(float(f["precio_salida"]), salida, places=6)
        self.assertAlmostEqual(float(f["pnl_neto"]), bruto - com_sal - 0.15, places=3)
        # Reentrada en la vela 28 al cierre 96 con slippage; capital = 300 + bruto − com_sal − com nueva
        nueva = est["posiciones"]["BTCUSDT"]
        self.assertEqual(nueva["senal_utc"], self.idx[28].isoformat())
        self.assertAlmostEqual(nueva["precio_entrada"], 96.0 * 1.0005)
        com_nueva = nueva["cantidad"] * nueva["precio_entrada"] * 0.0005
        self.assertAlmostEqual(est["capital"], 300.0 + bruto - com_sal - com_nueva, places=6)
        self.assertAlmostEqual(float(f["capital_tras"]), 300.0 + bruto - com_sal, places=3)
        self.assertEqual(est["pico_capital"], 300.0)
        self.assertFalse(est["kill_switch_dia"])
        self.assertEqual(est["ultima_vela_utc"], self.idx[29].isoformat())
        # La vela 29 no toca el stop de la nueva posición (low 95,5 > stop)
        self.assertIn("BTCUSDT", est["posiciones"])

    def test_corto_trailing_y_gap_en_apertura(self):
        df = self.velas["ETHUSDT"][0]
        fijar_vela(df, 26, 47.0, 47.5, 45.0, 46.0)                                   # extremo 45 → stop 48,5
        fijar_vela(df, 27, 46.0, 47.0, 45.5, 46.0)
        fijar_vela(df, 28, 49.0, 50.0, 48.8, 49.5)                                   # abre por encima del stop
        self.preparar()
        est = self.estado_con(24, ETHUSDT=posicion(-1, 50.0, 52.0, 2.0, ultima_vela=ms_de(self.idx[24])))
        r = self.paper(est)
        self.assertIn(("ETHUSDT", 52.0, 48.5), r["stops_movidos"])
        f = self.filas_csv()[0]
        self.assertEqual(f["motivo_salida"], "trailing_stop")
        self.assertEqual(f["salida_utc"], bot.iso(ms_de(self.idx[28])))
        self.assertAlmostEqual(float(f["precio_salida"]), 49.0 * 1.0005, places=6)  # gap: apertura, no el stop
        self.assertAlmostEqual(float(f["stop_final"]), 48.5)
        self.assertNotIn("ETHUSDT", est["posiciones"])

    def test_kill_switch_y_parada_global_bloquean_entradas(self):
        df = self.velas["BTCUSDT"][0]
        fijar_vela(df, 26, 96.0, 97.0, 95.0, 96.0)                                   # gap bajo el stop 98
        self.preparar({"ETHUSDT": {"senales": {27: 1, 29: 1}}})
        est = self.estado_con(24, BTCUSDT=posicion(1, 100.0, 98.0, 20.0, ultima_vela=ms_de(self.idx[24])))
        r = self.paper(est)
        self.assertTrue(est["kill_switch_dia"])
        self.assertTrue(est["parada_global"])
        self.assertLess(est["capital"], 0.75 * 300.0)
        self.assertEqual(r["entradas"], [])
        self.assertEqual(est["posiciones"], {})
        self.assertEqual(r["motivo"], "parada global")
        self.assertTrue(any("KILL-SWITCH" in a for a in self.avisos))
        self.assertTrue(any("PARADA GLOBAL" in a for a in self.avisos))

    def test_misma_direccion_prioriza_fuerza(self):
        self.preparar({"BTCUSDT": {"senales": {29: 1}, "distancia_canal": 0.5},
                       "ETHUSDT": {"senales": {29: 1}, "distancia_canal": 0.9},
                       "SOLUSDT": {"senales": {29: -1}}})
        est = bot.estado_inicial()
        r = self.paper(est)
        self.assertEqual(set(est["posiciones"]), {"ETHUSDT", "SOLUSDT"})
        self.assertIn(("BTCUSDT", "misma_direccion"), r["descartadas"])
        nocional = sum(p["cantidad"] * p["precio_ref_entrada"] for p in est["posiciones"].values())
        self.assertLessEqual(nocional, 5 * 300.0)                                    # tope x5

    def test_idempotente_sin_velas_nuevas(self):
        self.preparar({"BTCUSDT": {"senales": {29: 1}}})
        est = bot.estado_inicial()
        self.paper(est)
        antes = json.loads(json.dumps(est))
        r = self.paper(est)
        self.assertFalse(r["procesada"])
        self.assertIn("ya procesada", r["motivo"])
        self.assertEqual(est, antes)

    def test_dashboard_copia_estado_y_trades(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "estado_bot.json").write_text("{}", encoding="utf-8")
            destino = d / "dashboard" / "data"
            copiados = bot.sincronizar_dashboard(d / "estado_bot.json", d / "paper_trades.csv", destino)
            self.assertEqual([c.name for c in copiados], ["estado_bot.json"])        # sin CSV: no falla
            (d / "paper_trades.csv").write_text("a,b\n1,2\n", encoding="utf-8")
            bot.sincronizar_dashboard(d / "estado_bot.json", d / "paper_trades.csv", destino)
            self.assertEqual((destino / "paper_trades.csv").read_text(encoding="utf-8"), "a,b\n1,2\n")


class TestMainPaperLocal(BasePaper):
    """``python bot_testnet.py --paper-local`` de punta a punta, sin red ni claves."""

    def setUp(self):
        super().setUp()
        self.dir = Path(self.tmp.name)
        self.rutas = {"RUTA_ESTADO": self.dir / "estado_bot.json",
                      "RUTA_TRADES": self.dir / "resultados" / "paper_trades.csv",
                      "DIR_DASHBOARD": self.dir / "dashboard" / "data"}

    def ejecutar_main(self):
        velas, sen = self.velas, self.sen

        class DatosFalsos:
            def __init__(self, *a, **k):
                self.fuente_usada = "binance_futuros"

            def velas(self, simbolo, intervalo, ahora):
                return velas[simbolo][0] if intervalo == "4h" else velas[simbolo][1]

            def filtros(self, simbolos):
                return {s: dict(FILTROS[s]) for s in simbolos}

        sin_claves = {k: v for k, v in bot.os.environ.items() if not k.startswith(("BINANCE", "TELEGRAM"))}
        with mock.patch.multiple(bot, **self.rutas), \
                mock.patch.object(bot, "DatosMercado", DatosFalsos), \
                mock.patch.object(bot, "ahora_ms", return_value=ahora_tras(velas["BTCUSDT"][0])), \
                mock.patch.object(bot, "preparar_senales", side_effect=lambda d4, d1: sen[id_de(velas, d4)]), \
                mock.patch.dict(bot.os.environ, sin_claves, clear=True), \
                mock.patch("sys.stdout"), self.assertLogs("bot", level="INFO"):
            return bot.main(["--paper-local"])

    def test_catch_up_guarda_sincroniza_y_es_idempotente(self):
        fijar_vela(self.velas["BTCUSDT"][0], 27, 100.0, 100.5, 95.0, 96.0)
        self.preparar()
        est = self.estado_con(24, BTCUSDT=posicion(1, 100.0, 98.0, 3.0, ultima_vela=ms_de(self.idx[24])))
        bot.guardar_estado(est, self.rutas["RUTA_ESTADO"])

        self.assertEqual(self.ejecutar_main(), 0)
        dash = self.rutas["DIR_DASHBOARD"]
        guardado = json.loads(self.rutas["RUTA_ESTADO"].read_text(encoding="utf-8"))
        self.assertEqual(guardado["ultima_vela_utc"], self.idx[29].isoformat())
        self.assertEqual(guardado["fuente_velas"], "binance_futuros")
        self.assertEqual(guardado["posiciones"], {})
        self.assertEqual(json.loads((dash / "estado_bot.json").read_text(encoding="utf-8")), guardado)
        csv_txt = self.rutas["RUTA_TRADES"].read_text(encoding="utf-8")
        self.assertEqual((dash / "paper_trades.csv").read_text(encoding="utf-8"), csv_txt)
        self.assertEqual(len(csv_txt.strip().splitlines()), 2)                       # cabecera + 1 trade

        # Segunda ejecución sin velas nuevas: no duplica nada, pero vuelve a sincronizar el dashboard
        (dash / "paper_trades.csv").unlink()
        (dash / "estado_bot.json").unlink()
        self.assertEqual(self.ejecutar_main(), 0)
        self.assertEqual(self.rutas["RUTA_TRADES"].read_text(encoding="utf-8"), csv_txt)
        self.assertEqual(json.loads(self.rutas["RUTA_ESTADO"].read_text(encoding="utf-8")), guardado)
        self.assertEqual((dash / "paper_trades.csv").read_text(encoding="utf-8"), csv_txt)
        self.assertTrue((dash / "estado_bot.json").exists())

    def test_no_mezcla_estado_de_testnet(self):
        est = bot.estado_inicial()
        est["modo"] = "live-testnet"
        bot.guardar_estado(est, self.rutas["RUTA_ESTADO"])
        self.preparar()
        self.assertEqual(self.ejecutar_main(), 1)
        self.assertEqual(json.loads(self.rutas["RUTA_ESTADO"].read_text(encoding="utf-8"))["modo"], "live-testnet")


if __name__ == "__main__":
    unittest.main()
