import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import registro_pruebas as rp
import robustez as rb


def velas(n=300):
    rng = np.random.default_rng(1)
    c = 100 * np.exp(np.cumsum(rng.normal(0, 0.01, n)))
    o = np.r_[100, c[:-1]]
    return pd.DataFrame({"open": o, "high": np.maximum(o, c) * 1.003, "low": np.minimum(o, c) * 0.996,
                         "close": c, "volume": rng.uniform(1, 9, n)},
                        index=pd.date_range("2024-01-01", periods=n, freq="4h", tz="UTC"))


class TestVoltear(unittest.TestCase):
    def test_signo_positivo_no_cambia_nada(self):
        v = velas()
        pd.testing.assert_frame_equal(rb.voltear(v, np.ones(len(v))), v, rtol=1e-9)

    def test_invertir_conserva_volatilidad_y_velas_validas(self):
        v = velas()
        x = rb.voltear(v, np.random.default_rng(2).choice([-1.0, 1.0], len(v)))
        r = lambda d: np.log(d["close"]).diff().abs().dropna().to_numpy()
        np.testing.assert_allclose(r(x), r(v), atol=1e-9)
        np.testing.assert_allclose(np.log(x["high"] / x["low"]), np.log(v["high"] / v["low"]), atol=1e-9)
        self.assertTrue((x["high"] >= x[["open", "close"]].max(axis=1) - 1e-9).all())
        self.assertTrue((x["low"] <= x[["open", "close"]].min(axis=1) + 1e-9).all())


class TestRegistro(unittest.TestCase):
    M = {"n_trades": 144, "sqn": 2.0, "neto_pct": -3.0, "max_dd_pct": -9.0, "profit_factor": 0.9,
         "esperanza_R": -0.1, "p_bootstrap_ER_no_positiva": 0.6}

    def test_t_sin_tope_de_100(self):
        self.assertAlmostEqual(rp.t_stat(self.M), 2.4)

    def test_no_duplica_ni_borra(self):
        with tempfile.TemporaryDirectory() as d:
            ruta = Path(d) / "r.csv"
            a = rp.fila("2026-12-20", "p", "c1", "BTC", "x", "rejilla", self.M)
            b = rp.fila("2026-12-20", "p", "c2", "BTC", "x", "rejilla", self.M)
            rp.registrar([a], ruta)
            rp.registrar([a, b], ruta)
            self.assertEqual(len(pd.read_csv(ruta)), 2)

    def test_umbral_crece_con_los_intentos(self):
        self.assertAlmostEqual(rp.t_maximo_por_azar(100), 2.51, delta=0.03)
        self.assertGreater(rp.t_maximo_por_azar(1000), rp.t_maximo_por_azar(100))


if __name__ == "__main__":
    unittest.main()
