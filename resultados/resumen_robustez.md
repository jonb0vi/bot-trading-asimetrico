# Robustez de la 4h «prudente» congelada

Generado por `robustez.py`. Los criterios se fijaron antes de ejecutar y están en su cabecera.
Periodo 2023-12-14/2026-12-14, 300 USDT, tope de 1 posición por dirección.

## 1. Costes ampliados (comisión y slippage; el funding es el real)

| Cartera | Ops | Costes x1 | Costes x2 | Costes x3 | Max DD (x1) | t (x1) | ¿Aguanta x2? |
|---|---:|---:|---:|---:|---:|---:|---|
| BTC+ETH+SOL | 80 | +94.0 % (PF 2.05) | +82.3 % (PF 1.90) | +68.9 % (PF 1.73) | -12.8 % | 2.07 | sí |
| SOL+ETH | 67 | +83.8 % (PF 1.97) | +73.3 % (PF 1.83) | +64.5 % (PF 1.71) | -16.7 % | 1.77 | sí |
| BTC+BNB+LINK+AVAX | 107 | +59.8 % (PF 1.40) | +45.3 % (PF 1.30) | +28.3 % (PF 1.19) | -23.3 % | 1.63 | sí |
| BTC | 53 | +74.7 % (PF 2.26) | +64.4 % (PF 2.03) | +50.4 % (PF 1.79) | -9.2 % | 2.00 | sí |
| ETH | 53 | +66.7 % (PF 2.10) | +59.1 % (PF 1.95) | +52.2 % (PF 1.82) | -14.7 % | 1.64 | sí |
| SOL | 47 | +17.0 % (PF 1.34) | +13.1 % (PF 1.25) | +6.0 % (PF 1.11) | -18.0 % | 0.75 | sí |
| BNB | 51 | +27.9 % (PF 1.46) | +20.4 % (PF 1.33) | +13.2 % (PF 1.20) | -24.1 % | 1.10 | sí |
| LINK | 58 | -3.6 % (PF 0.93) | -7.3 % (PF 0.87) | -10.9 % (PF 0.81) | -15.2 % | -0.10 | **no** |
| AVAX | 53 | -19.3 % (PF 0.58) | -20.7 % (PF 0.55) | -22.6 % (PF 0.52) | -21.8 % | -1.56 | **no** |

## 2. Frente a 1000 mercados aleatorios

Mismas velas con el signo a cara o cruz: igual volatilidad y volumen, sin tendencia predecible.
**p** es el porcentaje de mercados sin ventaja que iguala o supera el resultado real.

| Cartera | Neto real | t real | Neto mediano al azar | Percentil 95 al azar | p (por t) | p (por neto) | E[R] al azar sin costes | ¿p < 5 %? |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| BTC+ETH+SOL | +103.8 % | 2.07 | -17.0 % | +32.6 % | 0.3 % | 0.1 % | -0.015 ± 0.009 | sí |
| SOL+ETH | +84.1 % | 1.77 | -13.3 % | +39.2 % | 1.0 % | 0.4 % | -0.015 ± 0.011 | sí |
| BTC+BNB+LINK+AVAX | +75.4 % | 1.63 | -18.0 % | +37.4 % | 1.8 % | 1.7 % | -0.004 ± 0.009 | sí |
| BTC | +86.1 % | 2.00 | -13.0 % | +25.5 % | 0.2 % | 0.1 % | -0.017 ± 0.012 | sí |
| ETH | +67.2 % | 1.64 | -9.0 % | +31.1 % | 1.6 % | 0.5 % | -0.005 ± 0.013 | sí |
| SOL | +17.2 % | 0.75 | -10.3 % | +29.7 % | 11.9 % | 11.9 % | -0.022 ± 0.014 | **no** |
| BNB | +28.4 % | 1.10 | -9.3 % | +30.0 % | 5.5 % | 5.4 % | -0.002 ± 0.013 | **no** |
| LINK | -3.6 % | -0.10 | -6.7 % | +32.9 % | 44.2 % | 43.6 % | +0.006 ± 0.013 | **no** |
| AVAX | -22.9 % | -1.56 | -6.1 % | +30.7 % | 85.0 % | 84.7 % | +0.004 ± 0.014 | **no** |

## 3. Cuántas variantes se han probado

`registro_pruebas.csv` recoge **258 variantes de búsqueda**. Con ese número de ideas independientes y sin ninguna ventaja, la mejor alcanzaría t ≈ **2.85** por puro azar. Es un techo orientativo: muchas variantes se parecen entre sí, así que el número efectivo es menor.
