# Revisión de backtest.py y resultados/resumen_backtest.md — 2026-12-14 — Gemini
Veredicto: APTO CON CAMBIOS

| # | Severidad (alta/media/baja) | Ubicación (apartado/línea) | Problema | Propuesta |
|---|---|---|---|---|
| 1 | media | `backtest.py:249-286` y `resumen_backtest.md` | **Riesgo correlacionado duplicado (SOL + ETH).** Al permitir 2 % simultáneo en dos activos muy correlacionados (>0,80), una ruptura conjunta supone en la práctica un **4 % de riesgo en un solo evento de mercado** (ej. las dos operaciones de agosto 2026 cierran exactamente en la misma vela `2026-08-22 05:00`, y explican tanto el pico a 614 € como parte del drawdown de −44,5 %). | Añadir en la siguiente iteración un tope de riesgo por dirección (p. ej. máx. 2–3 % total en largos o cortos simultáneos) o elegir solo el activo con mayor fuerza relativa si rompen a la vez. |
| 2 | media | `backtest.py:240, 261-269` | **Denominador de `R` usa riesgo objetivo, no real.** Si el tope de apalancamiento `x5` o el redondeo de `step_size` recortan `cantidad`, `p.riesgo_eur` sigue guardando el 2 % teórico en lugar del riesgo efectivo (`cantidad * dist`), lo que infravalora las pérdidas en `R` y distorsiona `E[R]` y `SQN` en configuraciones con stops más estrechos. (En OOS de la config. #1 se verificó que la diferencia máxima fue solo 0,5 % porque el apalancamiento máximo fue 2,32×, así que no invalida el veredicto). | Guardar `riesgo_real = cantidad * dist` (o `cantidad * abs(precio - stop)`) y calcular `R = neto / riesgo_real`. |
| 3 | baja | `backtest.py:218, 261-265` | **Dimensionamiento y kill-switch solo sobre capital realizado.** Con posiciones abiertas muy ganadoras o perdedoras, el tamaño de una segunda posición y el límite diario (−6 %) ignoran el PnL no realizado (MTM). | Documentado ya parcialmente en limitaciones; para Fase 2 (*paper trading*) conviene calcular tanto el kill-switch como el margen disponible sobre `equity` MTM. |
| 4 | baja | `resumen_backtest.md` (tabla 15m/1h) | **Cortos muy negativos en OOS (−110,16 € frente a +173,72 € en largos en la #1).** El informe lo cita, pero no plantea como hipótesis explícita filtrar por tendencia superior (p. ej. 4h/diario) antes de operar contra-tendencia. | En la siguiente pasada (3–4 años de datos y 4h), probar filtro de régimen macro (ej. solo largos sobre EMA200 4h/1d y cortos debajo) y órdenes límite para recortar comisiones/slippage. |

Comprobado sin hallazgos:
- Ejecutados independientemente los 17 tests de `tests/test_backtest.py` (`python -m unittest`): **17/17 OK** en 0,09 s.
- Auditado el bucle vela a vela en `backtest.py`: sin *look-ahead bias* (Donchian y media de volumen con `.shift(1)`, entrada en apertura de `t+1` con slippage desfavorable, prioridad conservadora del stop intravela y actualización de trailing solo al cierre).
- Recalculados los totales OOS sobre `resultados/trades_oos.csv`: 52 operaciones, +63,56 € netos, `E[R] = 0,4932`, top 2 operaciones exactas (+149,87 € en ETH y +133,10 € en SOL). Coincide al céntimo con `resumen_backtest.md`.
- Veredicto de Claude (**POSITIVA PERO NO DEMOSTRADA**, no pasar aún a dinero real ni a paper trading sin ampliar histórico) totalmente respaldado por los números.

No verificado:
- Descarga en vivo contra Bybit fallback (`descargar_datos.py`), aunque los CSV descargados de Binance Futures tienen cobertura verificada del 100 % y estructura íntegra.


---

# Revisión de walk_forward.py y resultados/resumen_fase1b.md — 2026-12-14 — Gemini
Veredicto: APTO

| # | Severidad (alta/media/baja) | Ubicación (apartado/línea) | Problema | Propuesta |
|---|---|---|---|---|
| 1 | media | `resumen_fase1b.md` (líneas 34, 72) | **Cautela sobre la configuración «prudente» 4h (+83,8 %, DD −16,7 %, PF 1,97, bootstrap 3,2 %).** Aunque fue declarada a priori y 41/48 combinaciones 4h superan los criterios, SOL y ETH están muy correlacionados y comparten el mismo régimen 2023–2026. | Antes de darla por validada para dinero real, ejecutar la prueba de confirmación independiente en **activos no vistos** (BTCUSDT + 2–3 altcoins líquidas como AVAX/LINK/BNB) con los mismos parámetros congelados sin tocar nada. |
| 2 | baja | `backtest.py` (`max_pos_misma_dir = 1`) | Cuando SOL y ETH rompen en la misma vela, entra siempre SOL por orden fijo de lista (`SIMBOLOS`). | En una prueba multi-activo o en Fase 2 (*paper trading*), priorizar el activo con mayor expansión relativa de volumen o fuerza (ratio cierre/Donchian) en lugar del orden alfabético/fijo. |

Comprobado sin hallazgos:
- Ejecutados independientemente los **31 tests** de `tests/test_backtest.py`: **31/31 OK** en 0,15 s (incluyendo los 14 nuevos: `R` con riesgo real, EMA diaria con `.shift(1)` sin look-ahead, tope de dirección y orden límite conservadora).
- Todos los hallazgos de la Fase 1 en `REVISION_GEMINI.md` fueron atendidos y verificados con tests.
- Diagnóstico sólido: la re-optimización walk-forward cada 6 meses empeora frente a reglas fijas (percentil mediano 42 % en OOS = sobreajuste al ruido); 1h queda descartado y 4h muestra una meseta amplia (41/48 combinaciones).

No verificado:
- Comportamiento de la configuración prudente 4h fuera de SOL/ETH (BTC y otras altcoins líquidas) ni en el régimen bajista 2022.
