"""Tests del motor de backtest. Ejecutar desde la carpeta del proyecto:

    python -m unittest discover -s tests -v
    (o)  python -m pytest tests -q
"""
import math
import sys
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import backtest as bt  # noqa: E402

SIN_FUNDING = bt.Costes(funding_defecto=0.0)
INICIO = pd.Timestamp("2026-01-05 00:00", tz="UTC")


def hacer_frame(barras, atr=1.0, senales=None, inicio=INICIO):
    """barras: lista de (open, high, low, close). Devuelve un DataFrame horario listo para simular."""
    idx = pd.date_range(inicio, periods=len(barras), freq="1h")
    df = pd.DataFrame(barras, columns=["open", "high", "low", "close"], index=idx, dtype=float)
    df["volume"] = 1.0
    df["atr"] = atr
    df["senal"] = 0
    for i, d in (senales or {}).items():
        df.iloc[i, df.columns.get_loc("senal")] = d
    return df


def serie_aleatoria(n=600, semilla=7):
    rng = np.random.default_rng(semilla)
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.01, n)))
    open_ = np.r_[close[0], close[:-1]]
    high = np.maximum(open_, close) * (1 + rng.uniform(0, 0.006, n))
    low = np.minimum(open_, close) * (1 - rng.uniform(0, 0.006, n))
    idx = pd.date_range(INICIO, periods=n, freq="1h")
    return pd.DataFrame({"open": open_, "high": high, "low": low, "close": close,
                         "volume": rng.uniform(50, 150, n)}, index=idx)


class TestSinLookAhead(unittest.TestCase):
    cfg = bt.Config(timeframe="1h", donchian=10, atr_stop=2.0, atr_trail=3.0, vol_mult=0.5,
                    atr_regimen=20)

    def test_indicadores_no_cambian_si_cambia_el_futuro(self):
        df = serie_aleatoria()
        k = 300
        alterado = df.copy()
        alterado.iloc[k:, :4] *= 1.5            # futuro completamente distinto
        alterado.iloc[k:, 4] *= 10
        a, b = bt.calcular_senales(df, self.cfg), bt.calcular_senales(alterado, self.cfg)
        pd.testing.assert_series_equal(a["senal"].iloc[:k], b["senal"].iloc[:k])
        pd.testing.assert_series_equal(a["atr"].iloc[:k], b["atr"].iloc[:k])

    def test_canal_donchian_excluye_la_vela_actual(self):
        cfg = bt.Config(timeframe="1h", donchian=3, vol_mult=0.0, vol_period=1, atr_period=1,
                        atr_regimen=1, cortos=False)
        barras = [(10, 11, 9, 10), (10, 11, 9, 10), (10, 11, 9, 10),
                  (10, 12, 10, 11.5),   # cierre 11,5 > máximo previo 11 → señal
                  (11.5, 12, 11, 11.9)]  # 11,9 < máximo previo 12 → sin señal
        df = hacer_frame(barras)[["open", "high", "low", "close", "volume"]]
        sen = bt.calcular_senales(df, cfg)["senal"].tolist()
        self.assertEqual(sen[3], 1)
        self.assertEqual(sen[4], 0)

    def test_simulacion_pasada_no_depende_del_futuro(self):
        df = serie_aleatoria(800)
        k = 500
        alterado = df.copy()
        alterado.iloc[k:, :4] *= 0.7
        r1 = bt.simular({"AAA": bt.calcular_senales(df, self.cfg)}, self.cfg, costes=SIN_FUNDING)
        r2 = bt.simular({"AAA": bt.calcular_senales(alterado, self.cfg)}, self.cfg, costes=SIN_FUNDING)
        corte = df.index[k]
        t1 = [t for t in r1.trades if t["salida_utc"] < corte]
        t2 = [t for t in r2.trades if t["salida_utc"] < corte]
        self.assertGreater(len(t1), 3, "la serie de prueba debe generar operaciones")
        self.assertEqual(t1, t2)
        pd.testing.assert_series_equal(r1.equity.iloc[:k], r2.equity.iloc[:k])

    def test_entrada_en_apertura_de_la_vela_siguiente_con_slippage(self):
        barras = [(100, 101, 99, 100), (100, 100.5, 99.5, 100.2), (103, 104, 102, 103.5),
                  (103.5, 104, 103, 103.8)]
        df = hacer_frame(barras, senales={1: 1})
        res = bt.simular({"AAA": df}, bt.Config(atr_stop=2, atr_trail=3), costes=SIN_FUNDING)
        t = res.trades[0]
        self.assertEqual(t["senal_utc"], df.index[1])
        self.assertEqual(t["entrada_utc"], df.index[2])
        self.assertAlmostEqual(t["precio_entrada"], 103 * 1.0005, places=10)


class TestStopIntravela(unittest.TestCase):
    cfg = bt.Config(atr_stop=2.0, atr_trail=3.0)

    def test_stop_tiene_prioridad_sobre_extremo_favorable(self):
        barras = [(100, 100, 100, 100),
                  (100, 101, 99.5, 100.5),     # entrada 100,05; stop 98,05
                  (100.5, 120, 98.0, 115),     # toca 120 y también el stop
                  (115, 116, 114, 115)]
        df = hacer_frame(barras, senales={0: 1})
        res = bt.simular({"AAA": df}, self.cfg, costes=SIN_FUNDING)
        self.assertEqual(len(res.trades), 1)
        t = res.trades[0]
        self.assertEqual(t["motivo_salida"], "stop_inicial")
        self.assertEqual(t["salida_utc"], df.index[2])
        self.assertAlmostEqual(t["precio_ref_salida"], 98.05, places=10)
        self.assertLess(t["pnl_neto"], 0)

    def test_corto_stop_prioritario(self):
        barras = [(100, 100, 100, 100),
                  (100, 100.5, 99, 99.5),      # entrada corta 99,95; stop 101,95
                  (99.5, 102.0, 80.0, 85),     # toca 80 y también el stop
                  (85, 86, 84, 85)]
        df = hacer_frame(barras, senales={0: -1})
        t = bt.simular({"AAA": df}, self.cfg, costes=SIN_FUNDING).trades[0]
        self.assertEqual(t["motivo_salida"], "stop_inicial")
        self.assertAlmostEqual(t["precio_ref_salida"], 99.95 + 2.0, places=10)
        self.assertLess(t["pnl_neto"], 0)

    def test_gap_bajo_el_stop_sale_en_la_apertura(self):
        barras = [(100, 100, 100, 100), (100, 101, 99.5, 100.5), (95, 96, 94, 95.5)]
        df = hacer_frame(barras, senales={0: 1})
        t = bt.simular({"AAA": df}, self.cfg, costes=SIN_FUNDING).trades[0]
        self.assertAlmostEqual(t["precio_ref_salida"], 95.0, places=10)

    def test_trailing_se_actualiza_solo_al_cierre(self):
        barras = [(100, 100, 100, 100),
                  (100, 110, 99.9, 109),       # al cierre: extremo 110 → stop 110 − 3 = 107
                  (109, 109.5, 106.5, 108),    # toca 107 → salida por trailing
                  (108, 109, 107, 108)]
        df = hacer_frame(barras, senales={0: 1})
        t = bt.simular({"AAA": df}, self.cfg, costes=SIN_FUNDING).trades[0]
        self.assertEqual(t["motivo_salida"], "trailing_stop")
        self.assertAlmostEqual(t["precio_ref_salida"], 107.0, places=10)


class TestCostes(unittest.TestCase):
    def test_comisiones_y_slippage_exactos(self):
        barras = [(100, 100, 100, 100), (100, 101, 99.5, 100.5), (100.5, 101, 98.0, 99)]
        df = hacer_frame(barras, senales={0: 1})
        res = bt.simular({"AAA": df}, bt.Config(atr_stop=2.0, atr_trail=3.0), costes=SIN_FUNDING)
        t = res.trades[0]
        entrada = 100 * 1.0005
        qty = 6.0 / 2.0                                   # 2 % de 300 / (2·ATR)
        salida = 98.05 * (1 - 0.0005)
        com = qty * entrada * 0.0005 + qty * salida * 0.0005
        slip = qty * (entrada - 100) + qty * (98.05 - salida)
        neto = qty * (salida - entrada) - com
        self.assertAlmostEqual(t["cantidad"], qty, places=12)
        self.assertAlmostEqual(t["comisiones"], com, places=10)
        self.assertAlmostEqual(t["slippage_coste"], slip, places=10)
        self.assertAlmostEqual(t["pnl_neto"], neto, places=10)
        self.assertAlmostEqual(res.equity.iloc[-1], 300 + neto, places=10)
        self.assertAlmostEqual(t["R"], neto / 6.0, places=10)

    def test_funding_real_largo_paga_corto_cobra(self):
        inicio = pd.Timestamp("2026-01-05 06:00", tz="UTC")
        barras = [(100, 100, 100, 100), (100, 100.5, 99.9, 100), (100, 100.5, 99.9, 100),
                  (100, 100.5, 99.9, 100)]   # 06:00, 07:00, 08:00 (funding), 09:00
        fund = pd.DataFrame({"funding_rate": [0.001], "mark_price": [100.0]},
                            index=pd.DatetimeIndex([pd.Timestamp("2026-01-05 08:00", tz="UTC")]))
        for direccion, signo in ((1, 1), (-1, -1)):
            df = hacer_frame(barras, senales={0: direccion}, inicio=inicio)
            t = bt.simular({"AAA": df}, bt.Config(), costes=SIN_FUNDING, funding={"AAA": fund}).trades[0]
            self.assertAlmostEqual(t["funding"], signo * t["cantidad"] * 100 * 0.001, places=10)

    def test_funding_por_defecto_siempre_en_contra(self):
        inicio = pd.Timestamp("2026-01-05 06:00", tz="UTC")
        barras = [(100, 100, 100, 100)] + [(100, 100.5, 99.9, 100)] * 4
        for direccion in (1, -1):
            df = hacer_frame(barras, senales={0: direccion}, inicio=inicio)
            t = bt.simular({"AAA": df}, bt.Config(), costes=bt.Costes(), funding=None).trades[0]
            self.assertAlmostEqual(t["funding"], t["cantidad"] * 100 * 0.0001, places=10)


class TestRiesgo(unittest.TestCase):
    def test_tamano_por_riesgo(self):
        barras = [(100, 100, 100, 100), (100, 100.5, 99.5, 100), (100, 100.5, 99.5, 100)]
        df = hacer_frame(barras, atr=1.0, senales={0: 1})
        t = bt.simular({"AAA": df}, bt.Config(atr_stop=1.5), costes=SIN_FUNDING).trades[0]
        self.assertAlmostEqual(t["cantidad"], 6.0 / 1.5, places=12)

    def test_tope_apalancamiento_x5(self):
        barras = [(100, 100, 100, 100), (100, 100.01, 99.995, 100), (100, 100, 100, 100)]
        df = hacer_frame(barras, atr=0.001, senales={0: 1})   # stop minúsculo → tamaño enorme
        t = bt.simular({"AAA": df}, bt.Config(atr_stop=1.0), costes=SIN_FUNDING).trades[0]
        self.assertAlmostEqual(t["cantidad"], 5 * 300 / 100, places=9)   # 15 unidades
        self.assertLessEqual(t["cantidad"] * 100, 5 * 300 + 1e-9)

    def test_tope_x5_compartido_entre_simbolos(self):
        barras = [(100, 100, 100, 100), (100, 100.01, 99.995, 100), (100, 100, 100, 100)]
        a = hacer_frame(barras, atr=0.001, senales={0: 1})
        b = hacer_frame(barras, atr=0.001, senales={0: 1})
        res = bt.simular({"AAA": a, "BBB": b}, bt.Config(atr_stop=1.0), costes=SIN_FUNDING)
        nocional = sum(t["cantidad"] * t["precio_ref_entrada"] for t in res.trades)
        self.assertLessEqual(nocional, 5 * 300 + 1e-6)

    def test_redondeo_a_filtros_del_exchange(self):
        barras = [(100, 100, 100, 100), (100, 100.5, 99.5, 100), (100, 100.5, 99.5, 100)]
        df = hacer_frame(barras, atr=0.7, senales={0: 1})     # 6 / 1,4 = 4,2857 → 4,28
        filtros = {"AAA": {"step_size": 0.01, "min_qty": 0.01, "min_notional": 5.0}}
        t = bt.simular({"AAA": df}, bt.Config(atr_stop=2.0), costes=SIN_FUNDING, filtros=filtros).trades[0]
        self.assertAlmostEqual(t["cantidad"], 4.28, places=9)
        filtros["AAA"]["min_notional"] = 1000.0
        res = bt.simular({"AAA": df}, bt.Config(atr_stop=2.0), costes=SIN_FUNDING, filtros=filtros)
        self.assertEqual(res.trades, [])
        self.assertEqual(res.saltadas["minimo_exchange"], 1)

    def test_kill_switch_diario(self):
        # Cada vela: señal larga al cierre y la vela siguiente salta el stop → pérdida ≈ 2,2 % por operación.
        barras = [(100, 100.2, 97.0, 100)] * 48          # 2 días UTC de velas horarias
        df = hacer_frame(barras, atr=1.0, senales={i: 1 for i in range(48)})
        res = bt.simular({"AAA": df}, bt.Config(atr_stop=2.0), costes=SIN_FUNDING)
        dia1 = [t for t in res.trades if t["entrada_utc"].day == 5]
        dia2 = [t for t in res.trades if t["entrada_utc"].day == 6]
        # 2 pérdidas ≈ −4,4 % (sigue operando); la 3.ª supera −6 % → bloqueo hasta el día siguiente
        self.assertEqual(len(dia1), 3)
        perdida_dia1 = sum(t["pnl_neto"] for t in dia1)
        self.assertLessEqual(perdida_dia1, -0.06 * 300)
        self.assertGreater(sum(t["pnl_neto"] for t in dia1[:2]), -0.06 * 300)
        self.assertEqual(len(dia2), 3)                    # se reactiva al empezar el día UTC
        self.assertGreater(res.saltadas["kill_switch"], 0)

    def test_metricas_basicas(self):
        barras = [(100, 100, 100, 100), (100, 101, 99.5, 100.5), (100.5, 101, 98.0, 99)]
        res = bt.simular({"AAA": hacer_frame(barras, senales={0: 1})}, bt.Config(), costes=SIN_FUNDING)
        m = bt.metricas(res)
        self.assertEqual(m["n_trades"], 1)
        self.assertEqual(m["win_rate"], 0)
        self.assertTrue(math.isclose(m["neto_eur"], res.trades[0]["pnl_neto"], abs_tol=1e-9))


# =========================================================================== Fase 1B
class TestRiesgoReal(unittest.TestCase):
    def test_R_usa_riesgo_real_tras_tope_x5(self):
        barras = [(100, 100, 100, 100), (100, 100.01, 99.995, 100), (100, 100, 99.0, 99.5)]
        df = hacer_frame(barras, atr=0.001, senales={0: 1})   # tope x5 recorta la cantidad
        t = bt.simular({"AAA": df}, bt.Config(atr_stop=1.0), costes=SIN_FUNDING).trades[0]
        real = t["cantidad"] * 1.0 * 0.001
        self.assertAlmostEqual(t["riesgo_eur"], real, places=12)
        self.assertAlmostEqual(t["riesgo_objetivo"], 6.0, places=12)
        self.assertAlmostEqual(t["R"], t["pnl_neto"] / real, places=9)

    def test_R_usa_riesgo_real_tras_redondeo(self):
        barras = [(100, 100, 100, 100), (100, 100.5, 99.5, 100), (100, 100.5, 98.0, 99)]
        df = hacer_frame(barras, atr=0.7, senales={0: 1})     # 6 / 1,4 = 4,2857 → 4,28
        filtros = {"AAA": {"step_size": 0.01, "min_qty": 0.01, "min_notional": 5.0}}
        t = bt.simular({"AAA": df}, bt.Config(atr_stop=2.0), costes=SIN_FUNDING, filtros=filtros).trades[0]
        self.assertAlmostEqual(t["riesgo_eur"], 4.28 * 1.4, places=9)
        self.assertAlmostEqual(t["R"], t["pnl_neto"] / (4.28 * 1.4), places=9)


def diario_sintetico(cierres, inicio="2026-01-01"):
    idx = pd.date_range(pd.Timestamp(inicio, tz="UTC"), periods=len(cierres), freq="1D")
    c = np.asarray(cierres, dtype=float)
    return pd.DataFrame({"open": c, "high": c, "low": c, "close": c, "volume": 1.0}, index=idx)


class TestFiltroDiario(unittest.TestCase):
    def test_regimen_usa_solo_el_dia_anterior_cerrado(self):
        cierres = [100.0] * 5 + [110.0, 90.0, 120.0, 80.0, 100.0]
        diario = diario_sintetico(cierres)
        intradia = pd.date_range(diario.index[0], diario.index[-1] + pd.Timedelta(hours=23), freq="1h")
        reg = bt.regimen_diario(intradia, diario, 3)
        ema = diario["close"].ewm(span=3, adjust=False, min_periods=3).mean()
        for d in range(1, len(diario)):
            esperado = 0 if np.isnan(ema.iloc[d - 1]) else int(np.sign(diario["close"].iloc[d - 1] - ema.iloc[d - 1]))
            dia = reg[intradia.floor("1D") == diario.index[d]]
            self.assertTrue((dia == esperado).all(), f"día {d}")
        self.assertTrue((reg[intradia.floor("1D") == diario.index[0]] == 0).all())   # sin día previo

    def test_regimen_no_cambia_si_cambia_el_dia_en_curso_o_el_futuro(self):
        rng = np.random.default_rng(3)
        cierres = 100 * np.exp(np.cumsum(rng.normal(0, 0.03, 60)))
        diario = diario_sintetico(cierres)
        intradia = pd.date_range(diario.index[0], periods=60 * 24, freq="1h")
        base = bt.regimen_diario(intradia, diario, 10)
        k = 40
        alterado = diario.copy()
        alterado.iloc[k:, :4] *= 3.0          # el día k (en curso) y todo lo posterior cambian
        otro = bt.regimen_diario(intradia, alterado, 10)
        hasta = intradia < diario.index[k] + pd.Timedelta(days=1)   # todo el día k incluido
        pd.testing.assert_series_equal(base[hasta], otro[hasta])

    def test_senales_filtradas_por_regimen(self):
        df = serie_aleatoria(24 * 40)
        cierres = [100.0] * 20 + [200.0] * 20      # alcista desde el día 20
        diario = diario_sintetico(cierres, inicio=str(INICIO.date()))
        cfg = bt.Config(donchian=10, vol_mult=0.0, atr_regimen=1, ema_diaria=5)
        out = bt.calcular_senales(df, cfg, diario)
        self.assertTrue((out.loc[out["regimen"] != 1, "senal"] != 1).all())
        self.assertTrue((out.loc[out["regimen"] != -1, "senal"] != -1).all())
        self.assertGreater((out["senal"] == 1).sum(), 0)
        with self.assertRaises(ValueError):
            bt.calcular_senales(df, cfg)


class TestTopeMismaDireccion(unittest.TestCase):
    barras = [(100, 100, 100, 100), (100, 100.5, 99.5, 100), (100, 100.5, 99.5, 100)]

    def test_tope_1_bloquea_segundo_largo(self):
        a = hacer_frame(self.barras, senales={0: 1})
        b = hacer_frame(self.barras, senales={0: 1})
        res = bt.simular({"AAA": a, "BBB": b}, bt.Config(), costes=SIN_FUNDING,
                         riesgo=bt.Riesgo(max_pos_misma_dir=1))
        self.assertEqual([t["simbolo"] for t in res.trades], ["AAA"])
        self.assertEqual(res.saltadas["misma_direccion"], 1)

    def test_tope_1_permite_direcciones_opuestas(self):
        a = hacer_frame(self.barras, senales={0: 1})
        b = hacer_frame(self.barras, senales={0: -1})
        res = bt.simular({"AAA": a, "BBB": b}, bt.Config(), costes=SIN_FUNDING,
                         riesgo=bt.Riesgo(max_pos_misma_dir=1))
        self.assertEqual(len(res.trades), 2)

    def test_tope_1_con_posicion_ya_abierta(self):
        barras = self.barras + [(100, 100.5, 99.5, 100)] * 2
        a = hacer_frame(barras, senales={0: 1})
        b = hacer_frame(barras, senales={2: 1})     # AAA sigue abierta cuando llega la señal de BBB
        res = bt.simular({"AAA": a, "BBB": b}, bt.Config(), costes=SIN_FUNDING,
                         riesgo=bt.Riesgo(max_pos_misma_dir=1))
        self.assertEqual([t["simbolo"] for t in res.trades], ["AAA"])
        res2 = bt.simular({"AAA": a, "BBB": b}, bt.Config(), costes=SIN_FUNDING)   # por defecto 2
        self.assertEqual(sorted(t["simbolo"] for t in res2.trades), ["AAA", "BBB"])


class TestOrdenLimite(unittest.TestCase):
    cfg = bt.Config(atr_stop=2.0, atr_trail=3.0, orden_limite=True)

    def test_largo_no_se_llena_si_solo_toca_el_limite(self):
        barras = [(100, 100, 100, 100), (100.5, 102, 100.0, 101.5), (101.5, 102, 101, 101.5)]
        res = bt.simular({"AAA": hacer_frame(barras, senales={0: 1})}, self.cfg, costes=SIN_FUNDING)
        self.assertEqual(res.trades, [])
        self.assertEqual(res.saltadas["limite_no_llenada"], 1)

    def test_largo_se_llena_al_limite_con_comision_maker_sin_slippage(self):
        barras = [(100, 100, 100, 100), (100.5, 102, 99.9, 101.5), (101.5, 102, 101, 101.5)]
        res = bt.simular({"AAA": hacer_frame(barras, senales={0: 1})}, self.cfg, costes=SIN_FUNDING)
        t = res.trades[0]
        self.assertEqual(t["tipo_entrada"], "maker")
        self.assertAlmostEqual(t["precio_entrada"], 100.0, places=12)     # límite = cierre de la señal
        self.assertAlmostEqual(t["stop_inicial"], 98.0, places=12)
        com_in = t["cantidad"] * 100.0 * 0.0002
        com_out = t["cantidad"] * t["precio_salida"] * 0.0005
        self.assertAlmostEqual(t["comisiones"], com_in + com_out, places=10)
        self.assertAlmostEqual(t["precio_salida"], 101.5 * (1 - 0.0005), places=10)   # salida taker + slippage

    def test_apertura_mejor_que_el_limite(self):
        barras = [(100, 100, 100, 100), (99.0, 100.5, 98.5, 100), (100, 100.5, 99.5, 100)]
        t = bt.simular({"AAA": hacer_frame(barras, senales={0: 1})}, self.cfg, costes=SIN_FUNDING).trades[0]
        self.assertAlmostEqual(t["precio_entrada"], 99.0, places=12)

    def test_corto_limite(self):
        sin_llenar = [(100, 100, 100, 100), (99.5, 100.0, 98, 98.5), (98.5, 99, 98, 98.5)]
        res = bt.simular({"AAA": hacer_frame(sin_llenar, senales={0: -1})}, self.cfg, costes=SIN_FUNDING)
        self.assertEqual(res.trades, [])
        llena = [(100, 100, 100, 100), (99.5, 100.2, 98, 98.5), (98.5, 99, 98, 98.5)]
        t = bt.simular({"AAA": hacer_frame(llena, senales={0: -1})}, self.cfg, costes=SIN_FUNDING).trades[0]
        self.assertAlmostEqual(t["precio_entrada"], 100.0, places=12)
        self.assertEqual(t["direccion"], "corto")

    def test_stop_en_la_misma_vela_del_llenado(self):
        barras = [(100, 100, 100, 100), (100, 100.2, 97.0, 97.5), (97.5, 98, 97, 97.5)]
        t = bt.simular({"AAA": hacer_frame(barras, senales={0: 1})}, self.cfg, costes=SIN_FUNDING).trades[0]
        self.assertEqual(t["motivo_salida"], "stop_inicial")
        self.assertEqual(t["salida_utc"], t["entrada_utc"])
        self.assertLess(t["pnl_neto"], 0)


class TestTemporalidad4h(unittest.TestCase):
    def test_4h_soportado(self):
        self.assertEqual(bt.TF_MINUTOS["4h"], 240)
        idx = pd.date_range(INICIO, periods=200, freq="4h")
        df = serie_aleatoria(200).set_axis(idx)
        out = bt.calcular_senales(df, bt.Config(timeframe="4h", donchian=10, sesion=True, vol_mult=0.0,
                                                atr_regimen=1))
        horas = (out.index[out["senal"] != 0] + pd.Timedelta(hours=4)).hour
        self.assertTrue(((horas >= 7) & (horas < 21)).all())


if __name__ == "__main__":
    unittest.main()
