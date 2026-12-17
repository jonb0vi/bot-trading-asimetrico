# Resumen del backtest — Estrategia asimétrica de ruptura (Fase 1)

- **Datos reales**: binance USDT-M perpetuos SOLUSDT y ETHUSDT, velas 15m y 1h, 2025-12-14 → 2026-12-14 (UTC), cobertura 100.0 % sin duplicados; funding histórico real cada 8 h.
- **In-Sample (IS)**: 2025-12-14 → 2026-08-14 (8 meses). **Out-of-Sample (OOS)**: 2026-08-14 → 2026-12-14 (4 meses). Cada fase arranca con 300 USDT.
- **Unidad**: USDT; se asume 1 € ≈ 1 USDT (no se modela el cambio EUR/USDT).
- **Cuenta única** para los dos símbolos (máx. una posición por símbolo), riesgo 2 % del capital realizado por operación, nocional total ≤ 5× capital, kill-switch diario −6 % (pérdidas realizadas, día UTC).
- **Costes**: comisión taker 0,05 %/lado, slippage 0,05 %/lado, funding real; cantidades redondeadas a los filtros reales del contrato (paso y nocional mínimo).
- **Sin look-ahead**: señal al cierre de t, entrada en la apertura de t+1; stop intravela con prioridad conservadora; trailing actualizado solo al cierre.

## Estrategia

Ruptura del canal Donchian (cierre por encima del máximo / por debajo del mínimo de las N velas anteriores) en largo y corto, filtrada por expansión de volumen (≥ 1,5× media de 20 velas) y de volatilidad (ATR14 ≥ su media de 100 velas). Stop inicial a k·ATR y trailing a m·ATR desde el extremo favorable. Sin take-profit: las ganancias solo se cortan por el trailing.

## Rejilla In-Sample (108 configuraciones)

Ejes: temporalidad {15m, 1h} × Donchian {20, 40, 80} × stop {1,5; 2; 3}·ATR × trailing {2; 3,5; 5}·ATR × sesión {24/7, Londres-NY 07–21 UTC}.

- Configuraciones con beneficio neto en IS: **3 de 108** (mediana del retorno IS: -55,9 %).
- Que cumplen todos los filtros de robustez (≥ 30 ops, PF > 1, positivas en ambas mitades del IS): **1**.

Retorno IS mediano por grupo (todas las combinaciones de Donchian/stop/trailing):

| Temporalidad | Sesión | Mediana neto IS | Mejor neto IS | Mediana comisiones € | Mediana nº ops |
|---|---|---:|---:|---:|---:|
| 15m | 24/7 | -94,7 % | -75,6 % | 120,10 | 550 |
| 15m | Lon-NY | -88,2 % | -64,0 % | 98,86 | 413 |
| 1h | 24/7 | -33,4 % | -3,9 % | 38,97 | 149 |
| 1h | Lon-NY | -16,6 % | 21,5 % | 32,88 | 113 |

**Criterio de selección (solo IS)**: SQN medio de la configuración y sus vecinas en la rejilla (se premia una meseta de parámetros, no un pico aislado), entre las que cumplen los filtros.

| # | Configuración | Cumple filtros | SQN | SQN vecindad | Neto IS 1.ª mitad € | Neto IS 2.ª mitad € |
|---|---|:-:|---:|---:|---:|---:|
| 1 | 1h · Donchian 40 · stop 2.0×ATR · trailing 5.0×ATR · Lon-NY | sí | 0,62 | 0,19 | 1,63 | 45,11 |
| 2 | 1h · Donchian 20 · stop 2.0×ATR · trailing 5.0×ATR · Lon-NY | NO | 0,63 | 0,22 | -15,51 | 79,94 |
| 3 | 1h · Donchian 20 · stop 1.5×ATR · trailing 5.0×ATR · Lon-NY | NO | -0,04 | 0,07 | -27,76 | -23,08 |

## Resultados IS vs OOS de las configuraciones elegidas

### #1 — 1h · Donchian 40 · stop 2.0×ATR · trailing 5.0×ATR · Lon-NY

| Fase | Neto € | Neto % | Max DD % | Win rate | Profit factor | Esperanza R | Gan. media R / Pérd. media R | Racha pérd. | Nº ops | Comisiones € | Slippage € | Funding € |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| IS (8 m) | 46,74 | 15,6 % | -29,2 % | 37,3 % | 1,12 | 0,149 | 1,98 / -0,94 | 8 | 102 | 36,01 | 36,01 | 4,13 |
| OOS (4 m) | 63,56 | 21,2 % | -44,5 % | 23,1 % | 1,19 | 0,493 | 5,18 / -0,91 | 12 | 52 | 25,04 | 25,04 | 2,80 |

OOS por símbolo: SOL 16,07 € (26 ops), ETH 47,49 € (26 ops). Largos 173,72 € (24), cortos -110,16 € (28). Mejor operación 26,24 R; el 10 % mejor de las operaciones aporta 94 % del beneficio bruto ganador.
Señales no ejecutadas en OOS: kill-switch 0, mínimo del exchange 0, sin margen x5 0.

### #2 — 1h · Donchian 20 · stop 2.0×ATR · trailing 5.0×ATR · Lon-NY

| Fase | Neto € | Neto % | Max DD % | Win rate | Profit factor | Esperanza R | Gan. media R / Pérd. media R | Racha pérd. | Nº ops | Comisiones € | Slippage € | Funding € |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| IS (8 m) | 64,43 | 21,5 % | -34,2 % | 36,2 % | 1,14 | 0,142 | 1,93 / -0,87 | 8 | 127 | 44,32 | 44,32 | 5,07 |
| OOS (4 m) | 89,53 | 29,8 % | -43,2 % | 27,9 % | 1,24 | 0,432 | 3,79 / -0,87 | 13 | 68 | 32,32 | 32,32 | 2,27 |

OOS por símbolo: SOL 50,24 € (32 ops), ETH 39,29 € (36 ops). Largos 142,50 € (32), cortos -52,97 € (36). Mejor operación 26,24 R; el 10 % mejor de las operaciones aporta 85 % del beneficio bruto ganador.
Señales no ejecutadas en OOS: kill-switch 0, mínimo del exchange 0, sin margen x5 0.

### #3 — 1h · Donchian 20 · stop 1.5×ATR · trailing 5.0×ATR · Lon-NY

| Fase | Neto € | Neto % | Max DD % | Win rate | Profit factor | Esperanza R | Gan. media R / Pérd. media R | Racha pérd. | Nº ops | Comisiones € | Slippage € | Funding € |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| IS (8 m) | -50,84 | -16,9 % | -42,0 % | 28,9 % | 0,91 | -0,009 | 2,44 / -1,00 | 10 | 135 | 54,01 | 54,01 | 5,45 |
| OOS (4 m) | 124,64 | 41,5 % | -43,4 % | 26,5 % | 1,27 | 0,552 | 4,75 / -0,96 | 13 | 68 | 45,29 | 45,29 | 2,87 |

OOS por símbolo: SOL 109,70 € (32 ops), ETH 14,94 € (36 ops). Largos 154,77 € (32), cortos -30,13 € (36). Mejor operación 31,03 R; el 10 % mejor de las operaciones aporta 84 % del beneficio bruto ganador.
Señales no ejecutadas en OOS: kill-switch 0, mínimo del exchange 0, sin margen x5 0.

## Diagnóstico (no usado para elegir)

- **Toda la rejilla en OOS**: 56 de 108 configuraciones ganan dinero; mediana del retorno OOS 8,3 %. Sirve para ver si el resultado de las elegidas es suerte o es general.
- **Peso de los costes** (config. #1 sin comisiones, slippage ni funding): IS 41,8 % (E[R] 0,251), OOS 41,4 % (E[R] 0,660) frente a 15,6 % / 21,2 % con costes.
- **Posición de la #1 dentro de la rejilla OOS**: mejor que el 59 % de las 108 configuraciones (si la selección IS aportara información, debería estar muy arriba).

## Robustez de la configuración #1 (OOS)

| Prueba | Valor |
|---|---:|
| Esperanza R | 0,493 |
| Esperanza R sin las 2 mejores operaciones | -0,477 |
| Neto € sin las 2 mejores operaciones (aprox., sin recalcular tamaños) | -219,41 |
| P(esperanza ≤ 0) por bootstrap (5.000 remuestreos) | 26,5 % |
| Max drawdown | -44,5 % |

## Veredicto

**POSITIVA PERO NO DEMOSTRADA**: gana dinero en OOS, pero no supera las pruebas de robustez fijadas: profit factor OOS 1,19 (≤ 1,2); probabilidad bootstrap de esperanza ≤ 0 del 27 % (≥ 10 %); sin sus 2 mejores operaciones el OOS queda en -219,41 €; drawdown OOS de -44,5 %; el 52 % de toda la rejilla también gana en OOS (el periodo OOS favorece a la estrategia en general, no a la selección). Con esta evidencia no se puede afirmar una esperanza matemática positiva; no justifica dinero real.

Limitaciones: 12 meses de un único régimen de mercado; 4 meses de OOS dan pocas operaciones; el slippage real en velas de ruptura puede ser mayor que 0,05 %; el kill-switch usa pérdidas realizadas; no se modelan liquidaciones (con stop y x5 máximo no deberían alcanzarse salvo gaps extremos).

Archivos: `trades_oos.csv` (operaciones OOS de la #1), `equity_curves.json` (equity diaria y por operación, IS y OOS, de las 3 elegidas), `rejilla_is.csv` (las 108 configuraciones en IS).
