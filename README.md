# Bot Trading Asimétrico — Estado (2026-12-14)

## Fase 2 — *Paper trading* en Binance Futures Testnet (programado 2026-12-14, sin arrancar)
- **Qué es:** `bot_testnet.py` ejecuta la estrategia `4h prudente` **congelada** (Donchian 20 · vol ≥ 1,5× media 20 · ATR14 ≥ media ATR 100 · EMA200 diaria · stop 2×ATR · trailing 3,5×ATR · máx. 1 posición por dirección) sobre **BTCUSDT, ETHUSDT y SOLUSDT**. Usa las mismas funciones de `backtest.py` (`calcular_senales`, `atr_wilder`, `regimen_diario`, `_redondear_cantidad`); un test comprueba que sus señales coinciden con las del backtest.
- **Dinero ficticio:** solo puede firmar peticiones contra `https://testnet.binancefuture.com` (bloqueo al crear el cliente y antes de cada petición). Opera como una cuenta de **300 USDT** (capital asignado en `estado_bot.json`): riesgo 2 % ≈ 6 USDT, nocional ≤ 5×, margen ISOLATED y apalancamiento 5.
- **Cada 4 h** (cron de GitHub Actions `2 */4 * * *`, ver [GUIA_PUESTA_EN_MARCHA.md](GUIA_PUESTA_EN_MARCHA.md)) procesa **una sola vez** la última vela 4h cerrada (`ultima_vela_utc`):
  1. Si una posición del estado ya no existe en el exchange (saltó el `STOP_MARKET` con el PC apagado), lee el PnL real (PnL realizado + comisiones + funding) y el precio de salida, lo anota en `resultados/paper_trades.csv` y actualiza capital, kill-switch diario (−6 %, cuenta el día UTC del cierre) y parada global (−25 % desde el pico).
  2. Mueve el trailing (`extremo ∓ 3,5×ATR`) **solo si mejora**: cancela el `STOP_MARKET` anterior y pone el nuevo (`closePosition=true`, `workingType=MARK_PRICE`, redondeado al `tick_size` hacia el lado que no lo acerca al precio). Si falta el stop en el servidor, lo repone. Si el exchange lo rechaza por estar ya cruzado, cierra a mercado.
  3. Si no hay kill-switch ni parada global y la vela trae señal, entra con `MARKET` + `STOP_MARKET` inmediato. Si varios rompen en la misma dirección, elige el de mayor fuerza `|cierre − canal| / ATR`.
- **Sin look-ahead:** se descarta toda vela con `close_time > ahora`; el filtro EMA200 usa solo días cerrados.
- **Telegram opcional** (`TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`): entradas, stops movidos, cierres, kill-switch y errores. Si falla, solo se registra en el log.
- **Velas:** de la API pública de futuros (`fapi.binance.com`); si la IP está bloqueada (p. ej. 451 en los servidores de GitHub en EE. UU.), del spot real (`data-api.binance.vision`) y, en último caso, de la testnet (precios parecidos, **volumen artificial**). La fuente usada queda en `estado_bot.json`.
- **Comprobado (2026-12-14):** 31 tests nuevos (62 en total) y `--dry-run` con velas reales: última vela 16:00 UTC, régimen EMA200d bajista en los 3, sin señal; tamaños si hubiera largo: BTC 0,003 (stop 45.086,7), ETH 0,104, SOL 2,65.
- **No verificado aún (requiere claves de testnet):** Binance pasó las órdenes condicionales al *Algo Service* en 2025; el bot prueba `/fapi/v1/order` y, si responde `-4120`, usa `/fapi/v1/algoOrder`. El formato de `openAlgoOrders` y la limpieza de órdenes algo están sin probar contra el servidor. **La primera ejecución `--live-testnet` hay que vigilarla** y comprobar en la web de la testnet que el `STOP_MARKET` aparece.
- **Diferencias con el backtest:** la prioridad entre símbolos es por fuerza (el backtest usaba el orden de símbolos); el capital solo cambia al cerrar (la comisión de entrada se descuenta con el cierre); la entrada es `MARKET` real, no el modelo de slippage.

```powershell
python bot_testnet.py --dry-run                  # descarga velas reales y muestra qué haría (no envía ni guarda nada)
python bot_testnet.py --paper-local              # paper trading 100 % local, SIN claves ni cuenta (guarda estado y CSV)
$env:BINANCE_TESTNET_API_KEY="..."; $env:BINANCE_TESTNET_API_SECRET="..."
python bot_testnet.py --live-testnet             # un ciclo en la testnet (guarda estado_bot.json y paper_trades.csv)
python bot_testnet.py --live-testnet --forzar    # repite la última vela (solo pruebas manuales)
```
**Modo `--paper-local` (sin claves, sin cuenta):** solo usa las APIs públicas de mercado (`fapi.binance.com` → `data-api.binance.vision`). Simula las órdenes con los costes del backtest (taker 0,05 % + slippage 0,05 % por lado; la comisión de entrada se descuenta al abrir), con stops intravela (`low ≤ stop` / `high ≥ stop`, salida a la apertura si hay gap), trailing 3,5×ATR, máx. 1 posición por dirección (prioridad por fuerza) y tope x5. Si el PC estuvo apagado, procesa **en orden** todas las velas 4h cerradas desde `ultima_vela_utc` (la primera vez, solo la última vela cerrada: no opera en el pasado). Entrada al cierre de la vela de señal (≈ apertura de la siguiente). **No simula funding** (el backtest sí). Es idempotente y en cada ejecución copia `estado_bot.json` y `resultados/paper_trades.csv` a `dashboard/data/`. El estado queda marcado `"modo": "paper-local"` y `--live-testnet` se niega a usarlo (y al revés): para cambiar de modo, mover o borrar `estado_bot.json`. Ejecución real verificada el 2026-12-14 (vela 16:00 UTC, sin señales).

Sin claves en el entorno, `--live-testnet` pasa solo a `--dry-run`. Para reanudar tras una parada global hay que editar `estado_bot.json` a mano (`"parada_global": false`) después de revisarla.

## Robustez de la 4h «prudente» (2026-12-20)
Criterios fijados antes de ejecutar, en la cabecera de `robustez.py`. Detalle en [resultados/resumen_robustez.md](resultados/resumen_robustez.md).
- **Costes x2 (comisión y slippage): aguanta** en la cartera del bot, BTC+ETH+SOL (+94,0 % → +82,3 %; PF 1,90), y en la ciega (+59,8 % → +45,3 %; PF 1,30). LINK y AVAX pierden ya con costes normales.
- **Frente a 1.000 mercados aleatorios:** solo el 0,3 % iguala o supera el t de BTC+ETH+SOL y el 1,8 % el de la cartera ciega. Por separado pasan BTC y ETH; **no pasan SOL (11,9 %), BNB (5,5 %), LINK ni AVAX**. El dato más limpio es el de la cartera ciega, porque sus activos no se usaron para elegir nada.
- **Intentos:** `resultados/registro_pruebas.csv` recoge 258 variantes de búsqueda. El t de la cartera del bot (2,07) queda por debajo del máximo de ~2,85 que daría el azar con 258 ideas independientes (techo orientativo: muchas se parecen).
- **Límites:** todo es el mismo periodo 2023-2026 con activos muy correlacionados, y son 80 operaciones. Solo los datos nuevos del *paper trading* pueden confirmarla.
- **Regla:** toda variante nueva se anota con `registrar()` de `registro_pruebas.py`, también si falla. Nada de cambiar parámetros para mejorar estas cifras.

## Prueba ciega independiente — 4h «prudente» congelada (2026-12-14)
- **Activos nuevos (no vistos):** `BTCUSDT`, `BNBUSDT`, `LINKUSDT`, `AVAXUSDT` (4 años reales, 3 años de evaluación 2023-12-14 → 2026-12-14, sin tocar ni un parámetro).
- **Resultados:** **BTC +74,7 % (DD −9,2 %, PF 2,26, bootstrap 1,7 %)**, BNB +27,9 % (PF 1,46), LINK −3,6 %, AVAX −19,3 %. Cartera conjunta de los 4 nuevos (300 €, tope 1 dir): **+59,8 % (DD −23,3 %, PF 1,40, bootstrap 3,9 %, +79,94 € sin top 2)**.
- **Conclusión (matizada el 2026-12-20):** de los 4 activos no vistos **ganan 2 (BTC y BNB) y pierden 2 (LINK y AVAX)**. La cartera de los cuatro gana y supera al azar (p = 1,8 %, ver Robustez). Decir que «funciona en los grandes líquidos» es una explicación posterior al resultado, no algo que esta prueba demuestre; ETH y SOL, además, ya se habían visto en la Fase 1B. Es **prometedora, no demostrada**: justifica el *paper trading* sobre `BTCUSDT`, `ETHUSDT` y `SOLUSDT`, no el dinero real. Detalle en [resultados/resumen_prueba_ciega.md](resultados/resumen_prueba_ciega.md).

## Fase 1C — Intradía de sesión (100 % plano al irse a dormir, 21:00 UTC)
- **Motivo:** Edgar pidió que el bot opere mientras él trabaja y se apague plano al irse a dormir (sin posiciones nocturnas ni de varios días).
- **Prueba (`backtest_sesion.py`):** 54 combinaciones sobre 12 meses de velas reales 15m (SOLUSDT y ETHUSDT) en 3 familias clásicas de sesión (**ORB Nueva York**, **Ruptura Rango Asiático**, **Squeeze 15m**), máx. 1 operación/día por símbolo y cierre forzoso a las 21:00 UTC (22:00 España).
- **Resultado: 0 de 54 combinaciones ganan dinero en In-Sample (8 meses).** En OOS, `ORB_NY` (+3,9 %) y `SQUEEZE_15M` (−20,4 %) habrían ganado **+37,9 % y +39,4 % sin costes**, pero las comisiones + *slippage* (92–182 € sobre una cuenta de 300 €) se comen toda la ventaja y el cierre forzoso a las 21:00 corta las colas largas.
- Detalle en [resultados/resumen_fase1c_sesion.md](resultados/resumen_fase1c_sesion.md).

## Para la memoria de Claude
- 2026-12-14: Edgar aclaró que prefiere sesiones diarias (encender el bot mientras hace cosas y apagarlo plano al irse a dormir). Se probó Fase 1C (`backtest_sesion.py`, 54 combinaciones de ORB_NY, ASIAN_BO y SQUEEZE_15M con cierre forzoso 21:00 UTC): 0/54 positivas en IS por fricción de costes (~0,25 R por trade en taker) y recorte de colas al cerrar cada noche.

---

# Bot Trading Asimétrico — Fase 1B (walk-forward de 3 años)

**Estado (2026-12-14):** Fase 1B terminada. 4 años de datos reales (2022-12-14 → 2026-12-14, 1h/4h/1d + funding), motor corregido según `REVISION_GEMINI.md`, walk-forward encadenado de 6 ventanas (3 años de OOS puro) y 31 tests que pasan.

**Veredicto Fase 1B: NO PASA. Nada de dinero real.**
- El walk-forward re-optimizando cada 6 meses gana +33,9 % en 3 años pero con PF 1,11, drawdown −47,4 %, P(E[R] ≤ 0) del 23,7 % por bootstrap, pérdidas sin sus 3 mejores operaciones y solo 3 de 6 ventanas positivas. La combinación que elige en IS queda en el percentil mediano 42 % de la rejilla OOS: **elegir parámetros en IS no aporta información**.
- Pero la **familia en 4h** sí muestra algo: con parámetros fijos, 41 de las 48 combinaciones 4h superan todos los criterios en esos 3 años (ninguna de 1h), con SOL −24 % y ETH −37 % en el mismo periodo. Es una lectura a posteriori sobre el mismo periodo y con dos activos muy correlacionados, así que no es una prueba.
- **Siguiente paso propuesto:** congelar la configuración *prudente* fijada antes de ejecutar (4h · Donchian 20 · stop 2×ATR · trailing 3,5×ATR · EMA200 diaria · máx. 1 posición por dirección; +83,8 %, DD −16,7 %, 67 operaciones en los 3 años), hacer **paper trading sin capital durante 6 meses** con criterios de parada escritos de antemano y, en paralelo, **confirmarla en otros activos (BTC y altcoins líquidas)** sin tocar las reglas. Si ahí no aparece esperanza positiva, se descarta la familia. Se abandonan la temporalidad 1h y la re-optimización periódica.

Detalle en [resultados/resumen_fase1b.md](resultados/resumen_fase1b.md).

### Qué cambió en la Fase 1B
- **R sobre el riesgo real** (`cantidad · distancia al stop` tras redondeo y tope x5), no sobre el 2 % teórico (hallazgo #2 de Gemini).
- **Filtro macro diario** opcional (`Config.ema_diaria`): largos solo si el cierre diario de AYER está sobre su EMA, cortos solo si está debajo. Solo velas 1d ya cerradas (sin look-ahead, con test).
- **Tope de correlación** (`Riesgo.max_pos_misma_dir`): con 1, si hay un largo en SOL no se abre otro largo en ETH (hallazgo #1).
- **Entrada con orden límite maker** (`Config.orden_limite`): límite al cierre de t (o a la apertura de t+1 si es mejor), solo se llena si el precio lo atraviesa, 0,02 % y sin slippage; los stops siguen siendo taker. El modelo de llenado sigue siendo optimista (cota superior).
- **Temporalidad 4h**.

Impacto medido (pares idénticos salvo el factor, 3 años): 4h mejora a 1h en el 60 % de los pares y recorta el drawdown ~19 p.p.; EMA diaria y tope por dirección bajan drawdown y suben algo E[R], pero restan beneficio total; maker mejora en el 97 % de los pares (+15,8 p.p. de mediana, casi todo en 1h).

---

# Fase 1 (histórico, 12 meses: 2025-12-14 → 2026-12-14)

**Veredicto Fase 1:** con 12 meses no se pudo demostrar una esperanza matemática positiva.

## Qué se prueba

Una estrategia de ruptura de volatilidad en los perpetuos **SOLUSDT y ETHUSDT**, con una sola cuenta de **300 USDT** (se asume 1 € ≈ 1 USDT):

- **Entrada:** ruptura del canal Donchian (cierre por encima del máximo o por debajo del mínimo de las N velas anteriores), en largo y en corto. Se filtra por volumen (≥ 1,5× la media de 20 velas) y por expansión del ATR (ATR14 ≥ su media de 100 velas).
- **Salida:** stop inicial a k·ATR y trailing a m·ATR. No hay take-profit, para dejar correr las colas.
- **Riesgo:** 2 % del capital realizado por operación. El nocional total no pasa de 5× el capital. Kill-switch: si las pérdidas realizadas del día UTC llegan al −6 %, no se abren más operaciones ese día.
- **Costes:** comisión taker del 0,05 % por lado, slippage del 0,05 % por lado y funding histórico real de Binance. Las cantidades se redondean con los filtros reales del contrato (SOL: paso 0,01, nocional mínimo 5 USDT; ETH: paso 0,001, nocional mínimo 20 USDT).
- **Sin look-ahead:** la señal se calcula al cierre de la vela t y la entrada se hace en la apertura de t+1. Si en una vela se tocan el stop y el extremo favorable, cuenta el stop. El trailing solo se mueve al cierre de la vela. Si el precio abre con un hueco más allá del stop, la salida es en la apertura.

## Resultados (datos de Binance del 2025-12-14 al 2026-12-14)

- **IS:** los 8 primeros meses. **OOS:** los 4 últimos (2026-08-14 → 2026-12-14). Cada fase empieza con 300 USDT.
- **Rejilla IS (108 combinaciones):** solo **3 de 108** ganan dinero en IS. La mediana es del **−55,9 %**. Toda la temporalidad de 15m queda arruinada por los costes (mediana entre −88 % y −95 %). Solo una configuración pasa los filtros de robustez.

| Configuración elegida (solo con datos IS) | Neto IS | Neto OOS | PF OOS | E[R] OOS | Max DD OOS | Ops OOS |
|---|---:|---:|---:|---:|---:|---:|
| #1 · 1h · Donchian 40 · stop 2×ATR · trailing 5×ATR · Londres-NY | +15,6 % | **+21,2 %** | 1,19 | 0,49 | −44,5 % | 52 |
| #2 · 1h · Donchian 20 · stop 2×ATR · trailing 5×ATR · Londres-NY (no pasa los filtros) | +21,5 % | +29,8 % | 1,24 | 0,43 | −43,2 % | 68 |
| #3 · 1h · Donchian 20 · stop 1,5×ATR · trailing 5×ATR · Londres-NY (no pasa los filtros) | −16,9 % | +41,5 % | 1,27 | 0,55 | −43,4 % | 68 |

**Por qué el OOS positivo no basta:**

1. **Casi todo el beneficio sale de un solo movimiento.** Son dos largos simultáneos en SOL y ETH, del 18–19 al 22 de agosto de 2026, que dan +23 R y +26 R. Sin esas 2 operaciones, la #1 pierde unos 219 € en el OOS (E[R] −0,48). A las #2 y #3 les pasa lo mismo: unos −193 € cada una.
2. **Bootstrap:** si se remuestrean las operaciones al azar, hay un 26,5 % de probabilidad de que la esperanza de la #1 sea ≤ 0. Es demasiado.
3. **El periodo OOS favorece a casi cualquier configuración.** En OOS ganan 56 de las 108, frente a 3 de 108 en IS. La #1 queda solo por encima del 59 % de la rejilla. La selección en IS no aporta una ventaja clara.
4. **Después del pico, la cuenta solo baja.** La equity OOS de la #1 pasa de 300 a 614 € en una semana (el 21 de agosto) y luego cae casi sin parar hasta 364 € el 14 de diciembre. Son casi 4 meses perdiendo, con un drawdown del 44,5 % y rachas de 12–13 pérdidas seguidas. En IS pasa lo mismo: pico de 451 € en junio y cierre en 347 €.
5. **Los costes se llevan más de la mitad de la ventaja bruta.** Sin costes, la #1 haría +41,8 % en IS y +41,4 % en OOS. Con costes se queda en +15,6 % y +21,2 %. En la #1 se pagan unos 25 € de comisiones y 25 € de slippage solo en el OOS.

El perfil asimétrico sí aparece: win rate del 23 %, ganancia media de +5,2 R y pérdida media de −0,9 R. Pero con 12 meses de datos y un solo gran movimiento no se puede distinguir de la suerte.

Detalle completo en [resultados/resumen_backtest.md](resultados/resumen_backtest.md).

## Estructura

```
descargar_datos.py      descarga velas, funding y filtros del contrato (Binance; si da 451/403, pasa solo a Bybit)
backtest.py             indicadores (Donchian, ATR, EMA diaria), motor vela a vela (taker/maker, tope x5, tope por dirección), métricas
robustez.py             costes x2/x3 y 1.000 mercados aleatorios: python robustez.py
registro_pruebas.py     historial de todas las variantes probadas (regenera resultados/registro_pruebas.csv)
walk_forward.py         Fase 1B: 6 ventanas IS 12 m + OOS 6 m, rejilla de 96, OOS encadenado, diagnósticos e informe (~40 s)
bot_testnet.py          Fase 2: bot 4h (dry-run / paper-local sin claves / live-testnet), estado en estado_bot.json
tests/test_bot_testnet.py 31 tests: bloqueo testnet, firma HMAC, tick/step, velas sin cerrar, idempotencia, prioridad,
                        MARKET+STOP_MARKET, trailing solo si mejora, stop nocturno + CSV, kill-switch y parada global
tests/test_backtest.py  31 tests: look-ahead, stop intravela, gaps, trailing, costes, funding, tamaño, x5, filtros, kill-switch,
                        R con riesgo real, EMA diaria sin look-ahead, tope por dirección, llenado de la orden límite, 4h
datos/                  CSV 1h/4h/1d + funding 2022-12-14 → 2026-12-14 (15m solo del último año) + metadata.json + verificacion_datos.md
resultados/             Fase 1B: resumen_fase1b.md, walk_forward_equity.json, trades_wf_oos.csv
                        Fase 1:  resumen_backtest.md, equity_curves.json, trades_oos.csv, rejilla_is.csv, grafica_equity.html
```

## Cómo ejecutar (PowerShell, desde esta carpeta)

```powershell
python walk_forward.py                        # Fase 1B sobre los 4 años de datos/ (~40 s, usa todos los núcleos)
python -m unittest discover -s tests -v       # o: python -m pytest tests -q
```

`python backtest.py` (Fase 1) espera los datos de 12 meses con 15m; con los datos actuales de 4 años sus resultados no son comparables con los de la Fase 1.

Requisitos: Python 3.13 con `pandas`, `numpy` y `requests`. No hacen falta claves de API.

## Limitaciones conocidas

- Solo hay 12 meses, con una tendencia bajista fuerte: SOL pasa de 133 a 57 y ETH de 3.118 a 1.469.
- El slippage del 0,05 % es optimista en las velas de ruptura.
- El kill-switch solo cuenta pérdidas realizadas.
- No se modelan liquidaciones ni el cambio EUR/USDT.
- El nocional máximo se calcula con el precio de cierre de la vela de señal. Si la siguiente vela abre con un hueco, el nocional real puede pasar de 5× por muy poco.
- Los rangos de la rejilla se fijaron antes de ver los resultados. Las configuraciones #2 y #3 se muestran como relleno, porque no pasan los filtros de robustez.

## Próximos pasos que proponía la Fase 1 (1–3 hechos en la Fase 1B, salvo añadir más activos)

1. **Más historia antes de nada:** repetir con 3–4 años (2022–2026) y con más activos (BTC, por ejemplo) para tener varios regímenes de mercado y más colas. El código ya lo permite con `--meses`.
2. **Walk-forward** (varias ventanas IS/OOS encadenadas) en lugar de un único corte.
3. **Bajar costes:** probar entradas con órdenes límite (maker) o temporalidades de 4h, con menos operaciones y stops más anchos en %.
4. **Paper trading solo** si una versión supera las pruebas de robustez del informe (PF OOS > 1,2, bootstrap < 10 %, positiva sin sus 2 mejores operaciones y DD < 35 %).
