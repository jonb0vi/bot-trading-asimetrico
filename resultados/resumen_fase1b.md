# Fase 1B — Walk-forward encadenado de 3 años (SOLUSDT + ETHUSDT)

Generado por `walk_forward.py` el 2026-12-14 20:03 UTC con datos reales de binance (perpetuos USDT-M, 2022-12-14 → 2026-12-14, cobertura 100 %, 0 huecos; funding real cada 8 h).

## Método

- **6 ventanas** de 12 meses In-Sample (IS) + 6 meses Out-of-Sample (OOS), rodando cada 6 meses. OOS puro concatenado: **2023-12-14 → 2026-12-14** (3 años). La curva arranca con 300 USDT y el capital pasa de una ventana a la siguiente. Al final de cada ventana OOS se cierran las posiciones abiertas.
- **Rejilla IS (96 combinaciones)**: temporalidad {1h, 4h} × Donchian {20, 40} × stop {2, 3}·ATR × trailing {3,5; 5}·ATR × filtro EMA diaria {0 = no, 100, 200} × tope por dirección {1, 2 = sin tope}. Resto igual que la Fase 1 (filtros de volumen 1,5× y expansión de ATR, 24/7, riesgo 2 %, x5, kill-switch −6 %).
- **Selección (solo IS, reglas fijadas antes de ejecutar)**: SQN medio de la combinación y sus vecinas (Donchian, stop, trailing). Filtros: ≥ 20 operaciones, PF > 1 y beneficio en las dos mitades del IS. **Si ninguna combinación pasa los filtros, esa ventana OOS no se opera** (se queda en liquidez). Como diagnóstico se muestra también la versión *forzada* (la mejor puntuación aunque no pase filtros).
- **Cambios del motor respecto a la Fase 1** (revisión de Gemini): R = neto / riesgo **real** (cantidad · distancia al stop, tras redondeo y tope x5); filtro macro con la EMA de cierres diarios del **día anterior ya cerrado** (largos solo por encima, cortos solo por debajo); tope de posiciones simultáneas en la misma dirección (con 1, si hay un largo en SOL no se abre otro en ETH; si las dos señales llegan a la vez, entra SOL por orden fijo); temporalidad 4h.
- **Entrada límite (maker)**: en t+1 se coloca un límite al cierre de t (o a la apertura de t+1 si es mejor). Solo se llena si el precio lo **atraviesa** (mínimo < límite en largos; máximo > límite en cortos): tocarlo no basta, más conservador que `≤`. Si no se llena, se cancela. Comisión 0,02 % y sin slippage en la entrada; los stops siguen siendo taker 0,05 % + slippage 0,05 %. Sigue siendo optimista: no modela la cola del libro ni llenados parciales.
- **Costes taker** (por defecto): 0,05 % por lado + slippage 0,05 % por lado + funding real.

## Resultado principal: walk-forward estricto (taker)

| Ventana | IS | OOS | Combinación elegida (solo IS) | IS: neto · PF · ops | Pasan filtros IS | OOS: neto € | OOS % | PF | E[R] | Ops | Max DD | Capital fin |
|---|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | 2022-12-14 → 2023-12-14 | 2023-12-14 → 2024-06-14 | 1h · Donchian 20 · stop 2.0×ATR · trailing 5.0×ATR · 24/7 · EMA100d · tope 2 | 97,3 % · 1,78 · 90 | 41/96 | -19,84 | -6,6 % | 0,93 | -0,021 | 63 | -37,1 % | 280,16 |
| 2 | 2023-06-14 → 2024-06-14 | 2024-06-14 → 2024-12-14 | 1h · Donchian 20 · stop 2.0×ATR · trailing 3.5×ATR · 24/7 · EMA200d · tope 1 | 61,9 % · 1,59 · 91 | 82/96 | -29,10 | -10,4 % | 0,86 | -0,063 | 65 | -18,4 % | 251,06 |
| 3 | 2023-12-14 → 2024-12-14 | 2024-12-14 → 2025-06-14 | 1h · Donchian 40 · stop 2.0×ATR · trailing 5.0×ATR · 24/7 · tope 1 | 85,0 % · 1,44 · 118 | 48/96 | 30,41 | 12,1 % | 1,11 | 0,145 | 68 | -34,6 % | 281,46 |
| 4 | 2024-06-14 → 2025-06-14 | 2025-06-14 → 2025-12-14 | 4h · Donchian 20 · stop 3.0×ATR · trailing 3.5×ATR · 24/7 · tope 2 | 22,4 % · 1,52 · 63 | 21/96 | 78,00 | 27,7 % | 3,36 | 0,467 | 28 | -7,0 % | 359,46 |
| 5 | 2024-12-14 → 2025-12-14 | 2025-12-14 → 2026-06-14 | 4h · Donchian 40 · stop 2.0×ATR · trailing 3.5×ATR · 24/7 · tope 2 | 77,5 % · 3,14 · 43 | 42/96 | 69,25 | 19,3 % | 1,84 | 0,456 | 23 | -16,3 % | 428,71 |
| 6 | 2025-06-14 → 2026-06-14 | 2026-06-14 → 2026-12-14 | 4h · Donchian 20 · stop 3.0×ATR · trailing 3.5×ATR · 24/7 · EMA200d · tope 2 | 57,4 % · 7,33 · 27 | 48/96 | -26,92 | -6,3 % | 0,63 | -0,164 | 18 | -10,8 % | 401,79 |

**Curva OOS concatenada (3 años)**

| Variante | Capital final | Neto % | Max DD | Ops | Win rate | PF | E[R] | SQN | P(E[R] ≤ 0) bootstrap | E[R] sin top 3 | Neto sin top 3 € |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **WF estricto · taker (principal)** | 401,79 | 33,9 % | -47,4 % | 265 | 32,1 % | 1,11 | 0,094 | 0,46 | 23,7 % | -0,046 | -91,29 |
| WF estricto · límite maker | 432,12 | 44,0 % | -44,8 % | 265 | 31,7 % | 1,13 | 0,108 | 0,52 | 20,0 % | -0,032 | -70,40 |
| WF forzado · taker (diagnóstico) | 401,79 | 33,9 % | -47,4 % | 265 | 32,1 % | 1,11 | 0,094 | 0,46 | 23,7 % | -0,046 | -91,29 |
| Fija Fase 1 · taker (1h · Donchian 40 · stop 2.0×ATR · trailing 5.0×ATR · Lon-NY · tope 2) | 915,08 | 205,0 % | -44,6 % | 486 | 34,0 % | 1,16 | 0,199 | 0,75 | 4,3 % | 0,066 | -280,66 |
| Fija Fase 1 · maker (1h · Donchian 40 · stop 2.0×ATR · trailing 5.0×ATR · Lon-NY · tope 2) | 1.344,48 | 348,2 % | -40,0 % | 481 | 34,5 % | 1,23 | 0,242 | 0,91 | 1,6 % | 0,107 | -167,88 |
| Fija prudente · taker (4h · Donchian 20 · stop 2.0×ATR · trailing 3.5×ATR · 24/7 · EMA200d · tope 1) | 551,30 | 83,8 % | -16,7 % | 67 | 38,8 % | 1,97 | 0,508 | 1,77 | 3,2 % | 0,150 | 62,04 |
| Fija prudente · maker (4h · Donchian 20 · stop 2.0×ATR · trailing 3.5×ATR · 24/7 · EMA200d · tope 1) | 555,26 | 85,1 % | -16,4 % | 67 | 38,8 % | 1,99 | 0,516 | 1,79 | 3,1 % | 0,157 | 65,32 |

- Ventanas OOS en positivo: **3 de 6** (negativas: 3; sin operar o planas: 0).
- Costes pagados en el WF principal: comisiones 57,72 €, slippage 57,72 €, funding 20,50 €.
- Largos -114,44 € (159 ops) · cortos 216,24 € (106 ops) · SOL -105,09 € · ETH 206,89 €.
- Las 3 mejores operaciones del WF principal: SOLUSDT largo 2023-12-20 → 2023-12-26: 74,97 € (13,3 R); ETHUSDT largo 2025-05-08 → 2025-05-12: 59,84 € (12,5 R); SOLUSDT largo 2025-01-15 → 2025-01-19: 58,28 € (11,2 R).
- La configuración *Fase 1* es la elegida en la Fase 1 (1h · Donchian 40 · stop 2 · trailing 5 · Londres-NY), nunca re-optimizada aquí. La *prudente* (4h · Donchian 20 · stop 2 · trailing 3,5 · EMA200 diaria · tope 1) se fijó a priori, antes de ejecutar, como versión «sensata» de baja frecuencia.
- **Referencia de mercado (comprar y mantener, sin apalancar)**: SOLUSDT 75,75 → 57,43 (-24,2 %), ETHUSDT 2.316,54 → 1.469,21 (-36,6 %). La estrategia opera en largo y corto; su resultado no es simplemente la deriva del mercado.

Configuraciones fijas por ventana OOS (misma partición de 6 meses):

| Configuración fija | V1 | V2 | V3 | V4 | V5 | V6 |
|---|---:|---:|---:|---:|---:|---:|
| Fase 1 · taker | 14,5 % | 32,2 % | 23,1 % | 26,1 % | 30,6 % | -0,7 % |
| Fase 1 · maker | 25,0 % | 37,3 % | 24,2 % | 39,5 % | 36,4 % | 10,5 % |
| Prudente · taker | 24,6 % | -4,9 % | 7,4 % | 20,7 % | 25,9 % | -5,0 % |
| Prudente · maker | 24,9 % | -4,3 % | 7,6 % | 19,6 % | 26,3 % | -4,6 % |

### Variantes por ventana (capital encadenado de cada variante)

| Ventana | WF estricto taker | WF estricto maker | WF forzado taker | Elegida forzada | Rejilla IS en positivo | Rejilla OOS en positivo | Mediana rejilla OOS | Percentil de la elegida en la rejilla OOS |
|---|---:|---:|---:|---|---:|---:|---:|---:|
| 1 | -6,6 % | -3,7 % | -6,6 % | 1h · Donchian 20 · stop 2.0×ATR · trailing 5.0×ATR · 24/7 · EMA100d · tope 2 | 91/96 | 92/96 | 15,3 % | 0 % |
| 2 | -10,4 % | -6,7 % | -10,4 % | 1h · Donchian 20 · stop 2.0×ATR · trailing 3.5×ATR · 24/7 · EMA200d · tope 1 | 93/96 | 51/96 | 0,6 % | 8 % |
| 3 | 12,1 % | 12,4 % | 12,1 % | 1h · Donchian 40 · stop 2.0×ATR · trailing 5.0×ATR · 24/7 · tope 1 | 87/96 | 48/96 | -0,1 % | 82 % |
| 4 | 27,7 % | 26,1 % | 27,7 % | 4h · Donchian 20 · stop 3.0×ATR · trailing 3.5×ATR · 24/7 · tope 2 | 55/96 | 96/96 | 28,6 % | 47 % |
| 5 | 19,3 % | 20,2 % | 19,3 % | 4h · Donchian 40 · stop 2.0×ATR · trailing 3.5×ATR · 24/7 · tope 2 | 95/96 | 64/96 | 13,0 % | 67 % |
| 6 | -6,3 % | -5,9 % | -6,3 % | 4h · Donchian 20 · stop 3.0×ATR · trailing 3.5×ATR · 24/7 · EMA200d · tope 2 | 91/96 | 32/96 | -4,9 % | 38 % |

El percentil compara la elegida (estricta, o forzada si no hubo) con las 96 combinaciones en la misma ventana OOS, cada una arrancando con 300 USDT. Si la selección IS aportara información, debería quedar sistemáticamente por encima del 50 %.

## Impacto de cada factor (diagnóstico, no usado para elegir)

Cada una de las 96 combinaciones se simula **fija** durante los 3 años OOS (300 USDT al inicio). Se comparan pares idénticos salvo en el factor indicado. Como el periodo es el mismo que el OOS, esto describe el periodo; no es una validación independiente.

- De las 96 combinaciones fijas (taker), **94** ganan dinero en 3 años; mediana 63,9 %, mejor 252,1 %, peor -6,0 %.

- Combinaciones fijas que superarían **todos** los criterios del veredicto (taker): **41 de 96** — 41 de 48 en 4h y 0 de 48 en 1h. Mediana del drawdown: 4h -17,6 %, 1h -38,8 %.

| Cambio A → B | Pares | Mediana neto A | Mediana neto B | En positivo A | En positivo B | % pares en que B mejora | Mediana Δ neto (p.p.) | Mediana Δ E[R] | Mediana Δ Max DD (p.p.) | Ops medianas A → B |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 1h → 4h | 48 | 51,8 % | 70,4 % | 46 | 48 | 60 % | 14,5 | 0,243 | 19,0 | 352 → 88 |
| sin EMA → EMA100 diaria | 32 | 81,4 % | 50,5 % | 32 | 30 | 16 % | -29,1 | 0,018 | 5,9 | 268 → 152 |
| sin EMA → EMA200 diaria | 32 | 81,4 % | 56,0 % | 32 | 32 | 25 % | -25,7 | 0,034 | 5,7 | 268 → 142 |
| sin tope (2) → tope 1 por dirección | 48 | 68,2 % | 56,6 % | 46 | 48 | 35 % | -8,3 | 0,036 | 4,9 | 232 → 153 |
| taker → límite maker | 96 | 63,9 % | 76,0 % | 94 | 96 | 97 % | 15,8 | 0,020 | 0,7 | 185 → 184 |

Señales no ejecutadas en el WF principal: tope por dirección 108, kill-switch 0, mínimo del exchange 0, sin margen x5 0. En la versión maker, límites no llenados: 5.

## Veredicto

Criterios fijados antes de ejecutar: ≥ 30 operaciones OOS, beneficio y E[R] > 0, PF > 1,2, P(E[R] ≤ 0) bootstrap < 10 %, positivo sin las 3 mejores operaciones, drawdown no peor que −35 % y al menos 4 de 6 ventanas OOS en positivo.

**NO PASA**: profit factor 1,11 (≤ 1,2); P(E[R] ≤ 0) por bootstrap del 23,7 % (≥ 10 %); sin sus 3 mejores operaciones queda en -91,29 €; drawdown máximo -47,4 % (peor que −35 %); solo 3 de 6 ventanas OOS terminan en positivo (< 4).

### Lectura honesta

1. **La re-optimización no aporta información.** El percentil mediano de la combinación elegida dentro de la rejilla OOS es 42 % (por azar se esperaría ~50 %). Lo que gana en un año IS no es lo que gana en los 6 meses siguientes; el walk-forward salta de 1h a 4h y de filtro en filtro y acaba comprando el ruido. Con este método la estrategia **no** está demostrada.
2. **Pero la familia, en 4h, sí muestra algo.** En los mismos 3 años, 41 de las 48 combinaciones de 4h fijas (sin elegir nada) superan todos los criterios, con el mercado a la baja. No es un pico aislado: es casi toda la región de 4h. Advertencias: (a) esto se ha mirado a posteriori sobre el mismo periodo, aunque 4h era una hipótesis escrita antes (Fase 1 y revisión de Gemini); (b) SOL y ETH están muy correlacionados, así que la muestra efectiva es menor de lo que parece; (c) 2023–2026 tuvo tendencias largas, el régimen favorable para un seguidor de tendencia; en 2026 (Fase 1) la versión 1h sufrió.
3. **Filtro EMA diaria y tope de correlación**: reducen operaciones y drawdown y suben algo E[R], pero en la mediana **bajan el beneficio total** (se pierden rupturas buenas). Son palancas de riesgo, no de rentabilidad. **Maker vs taker**: mejora casi siempre, pero el modelo de llenado es optimista (casi todos los límites se llenan porque el precio casi siempre cae por debajo de la apertura en algún momento de la vela); trátalo como cota superior. En 4h el efecto es pequeño porque hay pocas operaciones.
4. **La configuración Fase 1 fija** (205,0 % en 3 años) tiene un drawdown del -44,6 % y depende de las colas: sin sus 3 mejores operaciones queda en -280,66 €. No es apta para una cuenta pequeña.

### Recomendación

- **Dinero real: NO.** El método completo (re-optimizar cada 6 meses) no supera los criterios fijados.
- **No descartar la familia, pero sí cambiar el plan**: dejar de re-optimizar y congelar UNA configuración 4h elegida a priori — la *prudente* (4h · Donchian 20 · stop 2 · trailing 3,5 · EMA200 diaria · tope 1), declarada antes de ejecutar este análisis.
- **Fase 2 = paper trading sin capital** de esa configuración congelada, 6 meses, con criterios de parada escritos antes de empezar (p. ej. drawdown > 25 % o E[R] < 0 tras 25 operaciones → se para).
- **En paralelo, una prueba de confirmación independiente**: las mismas reglas 4h congeladas sobre otros perpetuos no usados hasta ahora (BTC, y 2–3 altcoins líquidas) y, si es posible, sobre 2020–2022. Si ahí tampoco aparece esperanza positiva, se descarta la familia.
- La temporalidad 1h y el walk-forward con re-optimización se abandonan.
