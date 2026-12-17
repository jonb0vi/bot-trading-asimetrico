# Fase 1C — Backtest intradía de sesión (100 % plano a las 21:00 UTC)

- **Datos reales**: Binance Futures SOLUSDT y ETHUSDT (15m), 2025-12-14 → 2026-12-14 (IS 8 m / OOS 4 m).
- **Regla operativa**: el bot opera solo en horario despierto y **cierra todas las posiciones a las 21:00 UTC (22:00 España)**. Máx. 1 operación/día por símbolo, tope 1 posición en la misma dirección, riesgo real 2 % (6 €), apalancamiento máx. x5.
- **Costes**: comisión taker 0,05 %/lado + slippage 0,05 %/lado (funding 0 € al no dormir con posiciones abiertas).

## Panorama por familia (54 combinaciones: 18 por familia)

| Familia | IS positivos | Mediana IS % | Mejor IS % | OOS positivos | Mediana OOS % | Mejor OOS % |
|---|---:|---:|---:|---:|---:|---:|
| ORB_NY | 0/18 | -53.9 % | -19.8 % | 3/18 | -16.8 % | 6.0 % |
| ASIAN_BO | 0/18 | -79.8 % | -46.9 % | 2/18 | -46.2 % | 12.7 % |
| SQUEEZE_15M | 0/18 | -83.7 % | -61.4 % | 2/18 | -42.6 % | 20.1 % |

## Mejor configuración de cada familia (elegida solo en IS por SQN)

| Familia y configuración | Fase | Neto € | Neto % | Max DD % | Win rate | PF | E[R] | Ops | Comis.+Slip € | P(E[R]≤0) | OOS sin costes % |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| ORB_NY · stop 2.5×ATR · hold hasta 21h · EMA200d · tope 1 | IS (8m) | -59.40 | -19.8 % | -42.7 % | 39.6 % | 0.86 | -0.062 | 139 | 151.77 | 72.3 % | — |
| ↳ (intacta en OOS) | OOS (4m) | 11.57 | 3.9 % | -16.8 % | 45.5 % | 1.06 | 0.034 | 77 | 92.67 | 39.0 % | 37.9 % |
| ASIAN_BO · stop 2.5×ATR · hold hasta 21h · EMA200d · tope 1 | IS (8m) | -140.71 | -46.9 % | -52.6 % | 29.8 % | 0.76 | -0.161 | 168 | 180.00 | 87.8 % | — |
| ↳ (intacta en OOS) | OOS (4m) | -136.90 | -45.6 % | -49.3 % | 30.1 % | 0.58 | -0.323 | 93 | 97.67 | 98.3 % | -5.1 % |
| SQUEEZE_15M · stop 2.5×ATR · hold hasta 21h · EMA200d · tope 1 | IS (8m) | -184.28 | -61.4 % | -62.5 % | 27.2 % | 0.70 | -0.225 | 191 | 182.13 | 95.5 % | — |
| ↳ (intacta en OOS) | OOS (4m) | -61.16 | -20.4 % | -40.3 % | 35.4 % | 0.82 | -0.106 | 99 | 114.93 | 73.9 % | 39.4 % |
