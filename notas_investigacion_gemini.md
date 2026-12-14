# Notas de investigación cuantitativa y análisis de vídeos — Gemini (2026-12-14)

## 1. Análisis de los dos vídeos de referencia (Adrián Sáenz)

### Vídeo 1: *Le Doy $1,000 a Claude Para Que Haga Trading Por Mí* (`4b-Q_zyHswI`)
- **Diseño:** 5 días en BTC con 1.000 $ reales (500 $ análisis fundamental + 500 $ análisis técnico), apalancamiento **x20** (operaciones de 2.000 $), pidiendo cada día a Claude Cowork qué hacer.
- **Resultado:** Fundamental +23,3 % (+116,55 $), Técnico −25,5 % (−127,31 $). Comisiones multiplicadas por el apalancamiento x20.
- **Conclusión del propio autor:** 5 días (5 operaciones) no demuestran nada; ningún trader profesional delegaría su operativa a un LLM comercial.

### Vídeo 2: *Cómo Ganar Dinero Con Cualquier Ordenador (Utilizando Claude)* (`5UWuYIaOpLM`)
- **Diseño (el más interesante a nivel arquitectura):**
  - 16 criptomonedas (BTC, ETH + 14 más), largos y cortos.
  - Pipeline completo: **Datos (mercado, derivados, volatilidad, DEX, on-chain, sentimiento, noticias, macro) → Motor de datos → Indicadores → Filtros/controles → Analista IA (Claude) → Motor de riesgo (tamaño dinámico) → Ejecución → Vigilancia de posición**.
  - Interfaz con **Modo `Operar` vs `Solo cierre`**, **slider de agresividad** y módulo de **hipótesis / "lo aprendido"**.
- **Problemas reales que sufrió en 7 días:**
  1. **Se quedó sin cuota de Claude** el día 2 (límite diario) y el día 6 (límite semanal, tuvo que comprar otra cuenta).
  2. **Bugs de sincronización** con el exchange (el día 1 el bot no reconoció su propia posición de BTC y se bloqueó 2 h).
  3. **Módulo de aprendizaje:** tardó 3 días en darse cuenta de que apuntaba aprendizajes sin aplicarlos — y auto-modificar reglas en vivo con muestras de 3–10 trades es una receta directa de *overfitting*.
  4. **Veredicto real del propio vídeo (min. 13:40–15:10):** en 7 días hizo +13 % (+130 $), pero **BTC subió +21,2 %** en la misma semana (habría ganado +214 $ sin bot). Al simularlo a largo plazo, **confirmó que el bot NO era rentable a largo plazo**.

---

## 2. Qué dicen las fuentes cuantitativas reputadas (con pruebas empíricas)

| Fuente / Estudio | Hallazgo empírico clave | Aplicación a nuestro bot |
|---|---|---|
| **Holt et al. (`arXiv:2009.12155`)** — *A Decade of Evidence of Trend Following Investing in Cryptocurrencies* | Reglas simples de seguimiento de tendencia (TSMOM / rupturas) en cripto generan alto Sharpe *walk-forward* y reducen drawdowns de >80 % a ~15–25 %. | Confirma exactamente lo que vimos en Fase 1B y prueba ciega (`4h prudente`: BTC +74,7 %, DD −9,2 %). |
| **Rob Carver** (*Systematic Trading* / *Advanced Futures Trading Strategies*) | La mayor parte del control de riesgo viene del **dimensionamiento por volatilidad** (ATR/vol targeting), no de optimizar indicadores. Mejor un **ensemble pequeño de reglas simples sin optimizar** (ej. Donchian 20 + Donchian 40) que buscar un parámetro óptimo o re-optimizar cada 6 meses. | Ya confirmamos que re-optimizar cada 6m empeora el resultado (percentil 42 %). Probar ensemble simple 20+40 en Fase 3. |
| **Schmeling, Schrimpf & Todorov (BIS / SSRN)** — *Crypto Carry* & **He et al. (arXiv)** — *Fundamentals of Perpetual Futures* | Los *funding rates* extremos junto con *Open Interest* alto señalan apalancamiento saturado (*crowded trades*) que suele preceder cascadas de liquidaciones. | Filtro cuantitativo gratis y con base económica: vetar largos cuando el *funding* esté en percentil extremo positivo (y cortos en extremo negativo). |
| **IMDEA Networks / Oxford (2025)** — *Arbitrage in Prediction Markets* & **FS-ReasoningAgent (arXiv 2025)** | Los LLMs detectan contexto/noticias, pero **>60 % de sus señales en arbitraje/trading pierden en vivo** por *slippage* y latencia. Los LLMs rinden mejor cuando se **separa el motor cuantitativo determinista** del análisis de contexto/sentimiento, y nunca como ejecutor en bucle que quema cuota. | Mantener ejecución 100 % Python determinista (0 cuota) y usar IA (Claude + Gemini) solo en revisiones semanales/mensuales validadas en 4 años de histórico. |

---

## 3. Propuesta de mejoras para Fase 3 (basadas en evidencia, sin romper Fase 2)

1. **Filtro de derivados reales (`Funding Rate` extremo, API pública gratis de Binance):** probar en los 4 años de histórico si vetar entradas con *funding* saturado mejora el Profit Factor y reduce drawdown.
2. **Ensemble simple estilo Rob Carver (50 % Donchian 20 + 50 % Donchian 40 en 4h)** sobre los **4 líderes líquidos validados** (`BTC, ETH, SOL, BNB`), evitando depender de un solo parámetro.
3. **Controles prácticos del 2.º vídeo en el bot/dashboard:**
   - Modo **`SOLO_CIERRE`** (deja de abrir entradas nuevas pero mantiene el *trailing stop* hasta cerrar todo limpio).
   - **Panel de "Bitácora de hipótesis"** alimentado por revisiones humanas/IA validadas con backtest (nunca auto-modificación ciega en producción).
