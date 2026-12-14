"""Tests de la lógica de datos de app_bot.py (sin ventanas ni red).

    python -m unittest tests.test_app_bot -v
"""
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ))
import app_bot as app  # noqa: E402

CSV = """simbolo,direccion,senal_utc,entrada_utc,salida_utc,precio_entrada,precio_salida,cantidad,stop_inicial,stop_final,riesgo_eur,pnl_neto,R,motivo_salida,capital_tras,modo
ETHUSDT,corto,x,2026-12-12 04:00 UTC,2026-12-13 08:00 UTC,1500,1520,0.1,1530,1520,3,-2.5,-0.833,stop,309.5,paper-local
BTCUSDT,largo,x,2026-12-10 00:00 UTC,2026-12-11 12:00 UTC,46000,47000,0.012,45500,46800,6,12.0,2.0,trailing,312.0,paper-local
"""


class Formatos(unittest.TestCase):
    def test_numeros_es(self):
        self.assertEqual(app.fmt_num(1234567.891), "1.234.567,89")
        self.assertEqual(app.fmt_eur(300), "300,00 €")
        self.assertEqual(app.fmt_eur(0, signo=True), "+0,00 €")
        self.assertEqual(app.fmt_eur(-0.001, signo=True), "+0,00 €")
        self.assertEqual(app.fmt_eur(-2.5, signo=True), "-2,50 €")
        self.assertEqual(app.fmt_pct(0, 2, True), "+0,00 %")

    def test_cuenta_atras_4h(self):
        t = datetime(2026, 12, 14, 18, 30, 0, tzinfo=timezone.utc).timestamp()
        self.assertEqual(app.segundos_a_vela_4h(t), 90 * 60)
        self.assertEqual(app.fmt_cuenta_atras(90 * 60), "01:30:00")
        exacto = datetime(2026, 12, 14, 20, 0, tzinfo=timezone.utc).timestamp()
        self.assertEqual(app.segundos_a_vela_4h(exacto), 4 * 3600)


class Parseo(unittest.TestCase):
    def test_trades_ordenados(self):
        tr = app.parse_trades(CSV)
        self.assertEqual([t["simbolo"] for t in tr], ["BTCUSDT", "ETHUSDT"])
        self.assertEqual(tr[0]["pnl"], 12.0)
        self.assertEqual(tr[1]["salida"], datetime(2026, 12, 13, 8, 0, tzinfo=timezone.utc))

    def test_vacios(self):
        self.assertEqual(app.parse_trades(None), [])
        self.assertEqual(app.parse_trades(""), [])
        self.assertEqual(app.parse_log(None), [])
        e = app.parse_estado(None)
        self.assertEqual(e["capital"], 300.0)
        self.assertEqual(e["posiciones"], {})

    def test_archivos_locales_reales(self):
        d = app.cargar_local()
        self.assertIn("capital", d["estado"])
        self.assertIsInstance(d["trades"], list)
        self.assertIsInstance(d["log"], list)


class Kpis(unittest.TestCase):
    def test_sin_operaciones(self):
        k = app.calcular_kpis(app.parse_estado(None), [], {})
        self.assertEqual(k["mtm"], 300.0)
        self.assertIsNone(k["win_rate"])
        self.assertEqual(k["max_dd_pct"], 0.0)

    def test_con_operaciones_y_posicion(self):
        estado = app.parse_estado('{"capital": 309.5, "pico_capital": 312.0, "posiciones": '
                                  '{"SOLUSDT": {"direccion": -1, "cantidad": 2, "precio_entrada": 60, "stop": 63}}}')
        tr = app.parse_trades(CSV)
        k = app.calcular_kpis(estado, tr, {"SOLUSDT": 58.0})
        self.assertAlmostEqual(k["flotante"], 4.0)          # corto: (58 − 60)·2·(−1)
        self.assertAlmostEqual(k["mtm"], 313.5)
        self.assertAlmostEqual(k["beneficio"], 13.5)
        self.assertEqual(k["win_rate"], 50.0)
        self.assertAlmostEqual(k["max_dd_pct"], 100 * 2.5 / 312, places=6)
        self.assertEqual((k["cerradas"], k["abiertas"]), (2, 1))

    def test_pnl_sin_precio(self):
        self.assertIsNone(app.pnl_flotante({"precio_entrada": 1, "cantidad": 1, "direccion": 1}, None))

    def test_filtrar(self):
        log = [{"simbolo": "ALL"}, {"simbolo": "BTCUSDT"}]
        self.assertEqual(len(app.filtrar(log, "Todos")), 2)
        self.assertEqual(app.filtrar(log, "BTCUSDT"), [{"simbolo": "BTCUSDT"}])


class Regimen(unittest.TestCase):
    def test_ema_como_pandas(self):
        import pandas as pd
        v = [float(100 + (i % 7) - i * 0.1) for i in range(300)]
        esperado = pd.Series(v).ewm(span=200, adjust=False).mean().iloc[-1]
        self.assertAlmostEqual(app.ema(v, 200), esperado, places=9)
        self.assertIsNone(app.ema(v[:199], 200))

    def test_descarta_vela_abierta(self):
        velas = [[0, 0, 0, 0, 100.0, 0, i * 10] for i in range(200)] + [[0, 0, 0, 0, 1.0, 0, 10_000]]
        r = app.regimen_desde_velas(velas, ahora_ms=5_000)
        self.assertEqual(r["cierre"], 100.0)                 # la vela aún abierta no cuenta
        self.assertFalse(r["alcista"])                       # cierre == EMA → no alcista


class CargaNube(unittest.TestCase):
    def test_fallback_local_sin_red(self):
        with mock.patch.object(app.requests, "get", side_effect=app.requests.ConnectionError("sin red")):
            datos, aviso = app.cargar_datos()
        self.assertTrue(datos["origen"].startswith("Local"))
        self.assertIn("GitHub", aviso)

    def test_csv_404_es_sin_operaciones(self):
        class R:
            def __init__(self, code, text=""):
                self.status_code, self.text = code, text

            def raise_for_status(self):
                if self.status_code >= 400:
                    raise app.requests.HTTPError(str(self.status_code))

        def falso(url, **_kw):
            if "paper_trades" in url:
                return R(404)
            if "agents_log" in url:
                return R(200, "[]")
            return R(200, '{"capital": 300}')

        with mock.patch.object(app.requests, "get", side_effect=falso):
            datos = app.cargar_nube()
        self.assertEqual(datos["trades"], [])
        self.assertEqual(datos["origen"], "Nube (GitHub)")


if __name__ == "__main__":
    unittest.main()
