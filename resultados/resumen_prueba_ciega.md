# Prueba ciega independiente — Configuración 4h «prudente» congelada

- **Configuración congelada (sin tocar ni un parámetro):** `4h · Donchian 20 · stop 2.0×ATR · trailing 3.5×ATR · 24/7 · EMA200d · tope 1`
- **Activos NO vistos en Fase 1/1B:** BTCUSDT, BNBUSDT, LINKUSDT, AVAXUSDT (Binance Futures USDT-M, 2023-12-14 → 2026-12-14, 3 años exactos).
- **Costes reales:** taker 0,05 %/lado + slippage 0,05 %/lado + funding histórico real.

## Resultados por activo individual (300 € cada uno)

| Activo | Buy & Hold 3a | Capital fin € | Neto % | Max DD % | Ops | Win rate | PF | E[R] | SQN | P(E[R]≤0) | Neto sin top 2 € |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| BTCUSDT | +11.3 % | 524.15 | +74.7 % | -9.2 % | 53 | 37.7 % | 2.26 | 0.640 | 2.00 | 1.7 % | +124.82 |
| BNBUSDT | +80.9 % | 383.77 | +27.9 % | -24.1 % | 51 | 37.3 % | 1.46 | 0.276 | 1.10 | 13.4 % | +7.09 |
| LINKUSDT | -51.1 % | 289.21 | -3.6 % | -15.2 % | 58 | 39.7 % | 0.93 | -0.017 | -0.10 | 55.9 % | -58.03 |
| AVAXUSDT | -85.2 % | 242.23 | -19.3 % | -21.8 % | 53 | 32.1 % | 0.58 | -0.233 | -1.56 | 93.5 % | -87.21 |

## Cartera conjunta de los 4 activos nuevos (300 € totales)

| Variante | Capital fin € | Neto % | Max DD % | Ops | Win rate | PF | E[R] | SQN | P(E[R]≤0) | Neto sin top 2 € |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 4 nuevos · tope 1 dir | 479.26 | +59.8 % | -23.3 % | 107 | 38.3 % | 1.40 | 0.295 | 1.58 | 3.9 % | +79.94 |
| 4 nuevos · tope 2 dir (diag.) | 622.39 | +107.5 % | -30.6 % | 165 | 39.4 % | 1.45 | 0.253 | 1.44 | 2.5 % | +194.19 |

Activos individuales en positivo: **2 de 4**.
