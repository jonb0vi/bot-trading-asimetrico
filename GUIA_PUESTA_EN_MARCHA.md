# Guía de puesta en marcha — Fase 2 (*Paper Trading* 24/7 con el PC apagado)

Esta guía sirve para activar el bot en **Binance Futures Testnet** (dinero 100 % ficticio, precios reales) y que se ejecute solo cada 4 horas en **GitHub Actions** por **0 €/mes**, aunque apagues tu ordenador.

---

## Paso 1 — Sacar claves gratuitas de Binance Futures Testnet (3 min)
1. Entra en [https://testnet.binancefuture.com](https://testnet.binancefuture.com) e inicia sesión (puedes entrar con tu cuenta de GitHub o crear una cuenta de prueba; no usa dinero real).
2. Verás un saldo ficticio inicial (normalmente 3.000 o 15.000 USDT). **El bot está capado en código a operar solo con un presupuesto asignado de 300 USDT** (riesgo 2 % = 6 USDT/operación) para replicar exactamente tu prueba.
3. Abajo en la pestaña **API Key** copia:
   - `API Key`
   - `API Secret`

*(Nota de seguridad: el código de `bot_testnet.py` tiene bloqueada la URL exclusivamente a `testnet.binancefuture.com`; es imposible que envíe una orden a dinero real aunque alguien pusiera claves reales por error).*

---

## Paso 2 — (Opcional) Crear avisos en Telegram (2 min)
1. Abre Telegram, busca **`@BotFather`** y envía `/newbot`. Sigue los pasos y guarda el **Token** (`TELEGRAM_BOT_TOKEN`).
2. Envía un mensaje cualquiera a tu nuevo bot y luego busca **`@userinfobot`** para ver tu número de ID (`TELEGRAM_CHAT_ID`).
3. Si prefieres no usar Telegram al principio, deja estos dos secretos vacíos: el bot funcionará igual y guardará todo en `resultados/paper_trades.csv` y en los logs de GitHub.

---

## Paso 3 — Subir el bot a un repositorio privado de GitHub (3 min)
1. Crea un repositorio **privado** nuevo en GitHub (ej. `bot-trading-asimetrico`).
2. Desde PowerShell dentro de `C:\Users\esano\Proyectos\5 Proyectos personales\Bot Trading Asimetrico`:
   ```powershell
   git init
   git add bot_testnet.py backtest.py requirements.txt .gitignore .github/workflows/bot_4h.yml README.md GUIA_PUESTA_EN_MARCHA.md dashboard/index.html
   git commit -m "Fase 2: bot 4h prudente en testnet"
   git branch -M main
   git remote add origin https://github.com/<TU_USUARIO>/bot-trading-asimetrico.git
   git push -u origin main
   ```
3. En GitHub, entra en tu repositorio → **Settings → Secrets and variables → Actions → New repository secret** y añade:
   - `BINANCE_TESTNET_API_KEY`
   - `BINANCE_TESTNET_API_SECRET`
   - *(Opcional)* `TELEGRAM_BOT_TOKEN`
   - *(Opcional)* `TELEGRAM_CHAT_ID`

---

## Paso 4 — Probar y dejar funcionando 24/7
1. En GitHub ve a la pestaña **Actions → Bot Trading Asimetrico 4h (Testnet) → Run workflow**.
2. Lanza primero una ejecución en modo `dry-run` para ver en el log que descarga velas y calcula las señales sin error.
3. Si todo sale verde, lanza `live-testnet` o simplemente déjalo: el *cron* (`2 */4 * * *`) se despertará solo cada 4 horas (00:02, 04:02, 08:02, 12:02, 16:02 y 20:02 UTC), actualizará `estado_bot.json` y `resultados/paper_trades.csv`, y protegerá cualquier posición abierta con una orden `STOP_MARKET` directa en el servidor del exchange.

## Paso 5 — (Opcional) Ver el dashboard desde el móvil con GitHub Pages (2 min)
1. En el repositorio: **Settings → Pages → Build and deployment → Source: Deploy from a branch**, rama `main`, carpeta **`/ (root)`** → *Save*. (GitHub solo deja elegir `/ (root)` o `/docs`, no `/dashboard`; con raíz basta.)
2. A los 1-2 minutos el dashboard queda en `https://<TU_USUARIO>.github.io/bot-trading-asimetrico/dashboard/`. Guárdalo en la pantalla de inicio del móvil.
3. El workflow copia en cada ejecución `estado_bot.json` y `paper_trades.csv` a `dashboard/data/`, que es lo que lee la página; los precios y el régimen EMA200d los saca en vivo de la API pública de Binance.

> ⚠️ **Repositorio privado:** GitHub Pages en repos privados exige GitHub Pro (gratis con el *GitHub Student Developer Pack*), y aun así **la web queda pública** para quien tenga la URL. Solo expone capital y operaciones de testnet, nunca las claves (están en *Secrets*). Si no quieres eso, abre `dashboard/index.html` en local.
> *No verificado:* si la web no se refresca tras los commits automáticos del bot, revisa en **Actions** que se ejecute *pages-build-deployment* tras cada commit.

---

## Criterios de parada de la Fase 2 (escritos antes de empezar)
- **Duración mínima de prueba:** 3 a 6 meses (o al menos 25–30 operaciones cerradas).
- **Parada automática en código:**
  - *Kill-switch* diario: pérdida realizada ≥ **−6 %** en un día UTC → no abre más operaciones hasta el día siguiente.
  - Parada global de cuenta: drawdown ≥ **−25 %** desde el pico de equity → el bot deja de abrir entradas nuevas y avisa por Telegram.
- **Evaluación al cerrar la Fase 2:** si tras 25+ operaciones `E[R] <= 0` o el *slippage* real en testnet se come la ventaja, **se descarta pasar a dinero real**.
