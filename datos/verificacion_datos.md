# Verificación de datos

- Fuente: **binance** (API pública, futuros perpetuos USDT-M)
- Periodo: 2022-12-14 → 2026-12-14 (UTC, fin exclusivo)
- Descargado: 2026-12-14 19:54 UTC

## Velas

| Serie | Velas | Esperadas | Cobertura | Duplicados | Faltantes | Hueco máx. | Nulos | OHLC incoherentes | OK |
|---|---:|---:|---:|---:|---:|---:|---:|---:|:-:|
| SOLUSDT_1h | 35064 | 35064 | 100.0% | 0 | 0 | 0 | 0 | 0 | ✔ |
| SOLUSDT_4h | 8766 | 8766 | 100.0% | 0 | 0 | 0 | 0 | 0 | ✔ |
| SOLUSDT_1d | 1461 | 1461 | 100.0% | 0 | 0 | 0 | 0 | 0 | ✔ |
| ETHUSDT_1h | 35064 | 35064 | 100.0% | 0 | 0 | 0 | 0 | 0 | ✔ |
| ETHUSDT_4h | 8766 | 8766 | 100.0% | 0 | 0 | 0 | 0 | 0 | ✔ |
| ETHUSDT_1d | 1461 | 1461 | 100.0% | 0 | 0 | 0 | 0 | 0 | ✔ |

## Funding

| Símbolo | Registros | Intervalo mediano (h) | Intervalo máx. (h) | Media % | Mín % | Máx % | OK |
|---|---:|---:|---:|---:|---:|---:|:-:|
| SOLUSDT | 4383 | 8.0 | 8.0 | 0.00288 | -0.92708 | 0.11926 | ✔ |
| ETHUSDT | 4383 | 8.0 | 8.0 | 0.00653 | -0.03653 | 0.10172 | ✔ |

## Filtros del contrato (para redondear cantidades)

| Símbolo | Paso cantidad | Cantidad mín. | Nocional mín. (USDT) |
|---|---:|---:|---:|
| ETHUSDT | 0.001 | 0.001 | 20.0 |
| SOLUSDT | 0.01 | 0.01 | 5.0 |
