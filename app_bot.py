"""AsymBot 4H · app de escritorio (tkinter + matplotlib) para seguir el paper trading.

    python app_bot.py

Qué muestra (solo datos reales, nada inventado):
  * estado_bot.json, paper_trades.csv y agents_log.json del bot que corre en GitHub cada 4 h
    (raw.githubusercontent.com); si no hay conexión, los archivos locales de dashboard/data/.
  * Precio en vivo de BTC/ETH/SOL cada 5 s (data-api.binance.vision, hilo en segundo plano).
  * Régimen EMA 200 diaria con velas 1d cerradas (al arrancar y cada 15 min), mismo cálculo
    que backtest.regimen_diario (ewm span=200, adjust=False).

Botones:
  * Sincronizar nube: vuelve a descargar los tres archivos de GitHub.
  * Comprobar ahora: ejecuta ``bot_testnet.py --paper-local --forzar`` en local y recarga los
    archivos locales al terminar.

La lógica de datos (parseo, KPIs, formatos) está separada de la interfaz y se prueba sin
ventanas en tests/test_app_bot.py.
"""
from __future__ import annotations

import csv
import io
import json
import queue
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

BASE = Path(__file__).resolve().parent
SIMBOLOS = ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
NOMBRE = {"BTCUSDT": "BTC", "ETHUSDT": "ETH", "SOLUSDT": "SOL"}
DECIMALES_PRECIO = {"BTCUSDT": 2, "ETHUSDT": 2, "SOLUSDT": 3}
CAPITAL_INICIAL_DEFECTO = 300.0
PARADA_GLOBAL_PCT = 0.25
SEG_4H = 4 * 3600

URL_NUBE = "https://raw.githubusercontent.com/jonb0vi/bot-trading-asimetrico/main/dashboard/data/"
ARCHIVOS = {"estado": "estado_bot.json", "trades": "paper_trades.csv", "log": "agents_log.json"}
# Rutas locales en orden de preferencia (dashboard/data es la copia que deja el bot).
RUTAS_LOCALES = {
    "estado": [BASE / "dashboard" / "data" / "estado_bot.json", BASE / "estado_bot.json"],
    "trades": [BASE / "dashboard" / "data" / "paper_trades.csv", BASE / "resultados" / "paper_trades.csv"],
    "log": [BASE / "dashboard" / "data" / "agents_log.json", BASE / "resultados" / "agents_log.json"],
}
URL_PRECIOS = "https://data-api.binance.vision/api/v3/ticker/price"
URL_VELAS = "https://data-api.binance.vision/api/v3/klines"
INTERVALO_PRECIOS = 5
INTERVALO_REGIMEN = 15 * 60
EMA_DIARIA = 200


# ============================================================================ formatos (es-ES)
def fmt_num(x: float, dec: int = 2) -> str:
    """1234.5 → '1.234,50' (miles con punto, decimales con coma)."""
    return f"{x:,.{dec}f}".replace(",", "_").replace(".", ",").replace("_", ".")


def fmt_eur(x: float, signo: bool = False) -> str:
    x = round(x, 2) + 0.0                         # evita '-0,00'
    s = "+" if signo and x >= 0 else ""
    return f"{s}{fmt_num(x)} €"


def fmt_pct(x: float, dec: int = 2, signo: bool = False) -> str:
    x = round(x, dec) + 0.0
    s = "+" if signo and x >= 0 else ""
    return f"{s}{fmt_num(x, dec)} %"


def fmt_cuenta_atras(seg: int) -> str:
    seg = max(0, int(seg))
    return f"{seg // 3600:02d}:{seg % 3600 // 60:02d}:{seg % 60:02d}"


def segundos_a_vela_4h(ahora: float | None = None) -> int:
    """Segundos hasta el cierre de la próxima vela de 4 h (00/04/08/12/16/20 UTC)."""
    ahora = time.time() if ahora is None else ahora
    return int((int(ahora) // SEG_4H + 1) * SEG_4H - ahora)


# ============================================================================ parseo de archivos
def _float(v, defecto: float = 0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return defecto


def parse_fecha(txt: str) -> datetime | None:
    """'2026-12-14 16:00 UTC' (formato del CSV) o ISO → datetime UTC."""
    if not txt:
        return None
    t = txt.strip().replace(" UTC", "")
    for f in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(t, f).replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    try:
        d = datetime.fromisoformat(t)
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def parse_estado(texto: str | None) -> dict:
    estado = json.loads(texto) if texto and texto.strip() else {}
    estado.setdefault("capital_inicial", CAPITAL_INICIAL_DEFECTO)
    estado.setdefault("capital", estado["capital_inicial"])
    estado.setdefault("pico_capital", estado["capital"])
    estado.setdefault("posiciones", {})
    estado.setdefault("kill_switch_dia", False)
    estado.setdefault("parada_global", False)
    return estado


def parse_trades(texto: str | None) -> list[dict]:
    """paper_trades.csv → lista de dicts con números ya convertidos, ordenada por salida."""
    if not texto or not texto.strip():
        return []
    filas = []
    for f in csv.DictReader(io.StringIO(texto)):
        if not f.get("simbolo"):
            continue
        filas.append({
            "simbolo": f["simbolo"],
            "direccion": (f.get("direccion") or "").lower(),
            "entrada": parse_fecha(f.get("entrada_utc", "")),
            "salida": parse_fecha(f.get("salida_utc", "")),
            "precio_entrada": _float(f.get("precio_entrada")),
            "precio_salida": _float(f.get("precio_salida")),
            "pnl": _float(f.get("pnl_neto")),
            "R": _float(f.get("R")),
            "motivo": f.get("motivo_salida", ""),
            "capital_tras": _float(f.get("capital_tras"), float("nan")),
        })
    filas.sort(key=lambda x: x["salida"] or datetime.min.replace(tzinfo=timezone.utc))
    return filas


def parse_log(texto: str | None) -> list[dict]:
    if not texto or not texto.strip():
        return []
    datos = json.loads(texto)
    return [d for d in datos if isinstance(d, dict)] if isinstance(datos, list) else []


# ============================================================================ cálculos
def pnl_flotante(pos: dict, precio: float | None) -> float | None:
    """PnL bruto de una posición abierta al precio actual (la comisión de entrada ya está en capital)."""
    if precio is None:
        return None
    return (precio - _float(pos.get("precio_entrada"))) * _float(pos.get("cantidad")) * int(pos.get("direccion", 1))


def max_drawdown(curva: list[float]) -> float:
    """Máxima caída pico→valle en fracción (0.12 = 12 %)."""
    pico, peor = float("-inf"), 0.0
    for v in curva:
        pico = max(pico, v)
        if pico > 0:
            peor = max(peor, 1 - v / pico)
    return peor


def calcular_kpis(estado: dict, trades: list[dict], precios: dict[str, float]) -> dict:
    ini = _float(estado.get("capital_inicial"), CAPITAL_INICIAL_DEFECTO)
    capital = _float(estado.get("capital"), ini)
    flot = 0.0
    for sim, pos in estado.get("posiciones", {}).items():
        p = pnl_flotante(pos, precios.get(sim))
        flot += p or 0.0
    mtm = capital + flot
    ganadoras = sum(1 for t in trades if t["pnl"] > 0)
    curva = [ini] + [t["capital_tras"] for t in trades if t["capital_tras"] == t["capital_tras"]] + [mtm]
    dd = max(max_drawdown(curva), max(0.0, 1 - mtm / max(_float(estado.get("pico_capital"), ini), mtm)))
    return {
        "capital_inicial": ini,
        "capital": capital,
        "flotante": flot,
        "mtm": mtm,
        "beneficio": mtm - ini,
        "beneficio_pct": 100 * (mtm / ini - 1) if ini else 0.0,
        "cerradas": len(trades),
        "abiertas": len(estado.get("posiciones", {})),
        "win_rate": 100 * ganadoras / len(trades) if trades else None,
        "max_dd_pct": 100 * dd,
        "kill_switch": bool(estado.get("kill_switch_dia")),
        "parada": bool(estado.get("parada_global")),
        "comisiones": _float(estado.get("comisiones_totales")),
    }


def ema(valores: list[float], n: int) -> float | None:
    """EMA estilo pandas ewm(span=n, adjust=False); None si hay menos de n valores."""
    if len(valores) < n:
        return None
    a = 2 / (n + 1)
    e = valores[0]
    for v in valores[1:]:
        e = a * v + (1 - a) * e
    return e


def regimen_desde_velas(velas: list[list], ahora_ms: int | None = None) -> dict | None:
    """Velas 1d de Binance → régimen con solo velas CERRADAS (close_time < ahora)."""
    ahora_ms = int(time.time() * 1000) if ahora_ms is None else ahora_ms
    cierres = [float(v[4]) for v in velas if int(v[6]) < ahora_ms]
    e = ema(cierres, EMA_DIARIA)
    if e is None:
        return None
    ultimo = cierres[-1]
    return {"ema": e, "cierre": ultimo, "alcista": ultimo > e}


def filtrar(filas: list[dict], par: str, clave: str = "simbolo") -> list[dict]:
    return filas if par in ("", "Todos") else [f for f in filas if f.get(clave) == par]


# ============================================================================ carga de datos
def _leer_local(clave: str) -> str | None:
    for ruta in RUTAS_LOCALES[clave]:
        if ruta.exists():
            return ruta.read_text(encoding="utf-8")
    return None


def cargar_local() -> dict:
    return {
        "estado": parse_estado(_leer_local("estado")),
        "trades": parse_trades(_leer_local("trades")),
        "log": parse_log(_leer_local("log")),
        "origen": "Local",
        "hora": datetime.now(),
    }


def cargar_nube(timeout: float = 10) -> dict:
    """Descarga los tres archivos de GitHub. Un 404 de paper_trades.csv = aún sin operaciones."""
    textos = {}
    marca = int(time.time())
    for clave, nombre in ARCHIVOS.items():
        r = requests.get(f"{URL_NUBE}{nombre}?t={marca}", timeout=timeout,
                         headers={"Cache-Control": "no-cache"})
        if r.status_code == 404 and clave != "estado":
            textos[clave] = None
            continue
        r.raise_for_status()
        textos[clave] = r.text
    return {
        "estado": parse_estado(textos["estado"]),
        "trades": parse_trades(textos["trades"]),
        "log": parse_log(textos["log"]),
        "origen": "Nube (GitHub)",
        "hora": datetime.now(),
    }


def cargar_datos() -> tuple[dict, str | None]:
    """Nube con fallback a local. Devuelve (datos, aviso_si_se_usó_el_fallback)."""
    try:
        return cargar_nube(), None
    except (requests.RequestException, ValueError) as e:
        datos = cargar_local()
        datos["origen"] = "Local (sin conexión con GitHub)"
        return datos, f"No se pudo descargar de GitHub ({type(e).__name__}); se muestran los datos locales."


def descargar_precios(timeout: float = 5) -> dict[str, float]:
    r = requests.get(URL_PRECIOS, params={"symbols": json.dumps(SIMBOLOS, separators=(",", ":"))},
                     timeout=timeout)
    r.raise_for_status()
    return {d["symbol"]: float(d["price"]) for d in r.json() if d.get("symbol") in SIMBOLOS}


def descargar_regimenes(timeout: float = 10) -> dict[str, dict]:
    out = {}
    for s in SIMBOLOS:
        r = requests.get(URL_VELAS, params={"symbol": s, "interval": "1d", "limit": 1000}, timeout=timeout)
        r.raise_for_status()
        reg = regimen_desde_velas(r.json())
        if reg:
            out[s] = reg
    return out


# ============================================================================ interfaz
COL = {
    "fondo": "#0f1419", "panel": "#161c23", "borde": "#262f3a", "texto": "#e6e8eb",
    "tenue": "#8b949e", "verde": "#3fb950", "rojo": "#f85149", "ambar": "#d29922", "azul": "#58a6ff",
}
FUENTE = "Segoe UI"
MONO = "Consolas"


def _color_signo(x: float | None) -> str:
    if x is None or abs(x) < 0.005:
        return COL["texto"]
    return COL["verde"] if x > 0 else COL["rojo"]


class App:
    def __init__(self, root):
        import tkinter as tk
        from tkinter import ttk

        self.tk, self.ttk, self.root = tk, ttk, root
        self.cola: queue.Queue = queue.Queue()
        self.datos = cargar_local()
        self.precios: dict[str, float] = {}
        self.precio_previo: dict[str, float] = {}
        self.hora_precio: float | None = None
        self.regimenes: dict[str, dict] = {}
        self.ocupado = False
        self._parar = threading.Event()

        root.title("AsymBot 4H · Paper Trading")
        root.configure(bg=COL["fondo"])
        ancho = min(1500, int(root.winfo_screenwidth() * 0.85))
        alto = min(1000, int(root.winfo_screenheight() * 0.85))
        root.geometry(f"{ancho}x{alto}")
        root.minsize(min(ancho, 1000), min(alto, 680))
        self._estilos()
        self._construir()
        self.refrescar_todo()

        threading.Thread(target=self._hilo_precios, daemon=True).start()
        threading.Thread(target=self._hilo_regimen, daemon=True).start()
        self._lanzar(self._tarea_sincronizar, "Sincronizando con GitHub…")
        root.protocol("WM_DELETE_WINDOW", self.cerrar)
        root.after(200, self._bucle)

    # ------------------------------------------------------------------ estilos y estructura
    def _estilos(self):
        st = self.ttk.Style(self.root)
        st.theme_use("clam")
        f, p, t, ten, b = COL["fondo"], COL["panel"], COL["texto"], COL["tenue"], COL["borde"]
        st.configure(".", background=f, foreground=t, font=(FUENTE, 10), bordercolor=b,
                     lightcolor=b, darkcolor=b)
        st.configure("TFrame", background=f)
        st.configure("TLabel", background=f, foreground=t)
        st.configure("TButton", background=p, foreground=t, padding=(14, 6), borderwidth=1, focuscolor=b)
        st.map("TButton", background=[("disabled", f), ("active", "#1f2731")],
               foreground=[("disabled", ten)])
        st.configure("TNotebook", background=f, borderwidth=1, tabmargins=(0, 0, 0, 0))
        st.configure("TNotebook.Tab", background=f, foreground=ten, padding=(16, 7), borderwidth=1)
        st.map("TNotebook.Tab", background=[("selected", p)], foreground=[("selected", t)],
               lightcolor=[("selected", p)], bordercolor=[("selected", b)])
        st.configure("Treeview", background=p, fieldbackground=p, foreground=t, rowheight=26,
                     borderwidth=0, font=(FUENTE, 10))
        st.configure("Treeview.Heading", background=f, foreground=ten, relief="flat", font=(FUENTE, 9, "bold"))
        st.map("Treeview", background=[("selected", "#24303d")], foreground=[("selected", t)])
        st.map("Treeview.Heading", background=[("active", f)])
        st.configure("TCombobox", fieldbackground=p, background=p, foreground=t, arrowcolor=t,
                     selectbackground=p, selectforeground=t)
        st.map("TCombobox", fieldbackground=[("readonly", p)], foreground=[("readonly", t)])
        st.configure("Vertical.TScrollbar", background=p, troughcolor=f, arrowcolor=ten, borderwidth=0)
        self.root.option_add("*TCombobox*Listbox.background", p)
        self.root.option_add("*TCombobox*Listbox.foreground", t)
        self.root.option_add("*TCombobox*Listbox.selectBackground", "#24303d")

    def _lbl(self, padre, texto="", tam=10, peso="normal", color=None, fuente=FUENTE, bg=None, **kw):
        return self.tk.Label(padre, text=texto, font=(fuente, tam, peso), fg=color or COL["texto"],
                             bg=bg or COL["panel"], anchor="w", justify="left", **kw)

    def _panel(self, padre):
        return self.tk.Frame(padre, bg=COL["panel"], highlightthickness=1,
                             highlightbackground=COL["borde"], padx=16, pady=12)

    def _construir(self):
        tk, ttk = self.tk, self.ttk
        # Línea de estado (resultado de la última acción); se empaqueta primero para que no se corte
        pie = ttk.Frame(self.root, padding=(18, 0, 18, 8))
        pie.pack(side="bottom", fill="x")
        self.lbl_estado = self._lbl(pie, "", 9, color=COL["tenue"], bg=COL["fondo"])
        self.lbl_estado.pack(side="left")
        self.lbl_origen = self._lbl(pie, "", 9, color=COL["tenue"], bg=COL["fondo"])
        self.lbl_origen.pack(side="right")

        cuerpo = ttk.Frame(self.root, padding=(18, 14, 18, 8))
        cuerpo.pack(fill="both", expand=True)

        # Barra superior
        barra = ttk.Frame(cuerpo)
        barra.pack(fill="x")
        self._lbl(barra, "AsymBot 4H · Paper Trading", 15, "bold", bg=COL["fondo"]).pack(side="left")
        self.lbl_vivo = self._lbl(barra, "● Conectando…", 10, color=COL["tenue"], bg=COL["fondo"])
        self.lbl_vivo.pack(side="left", padx=(18, 0))
        self.lbl_vela = self._lbl(barra, "", 10, color=COL["tenue"], bg=COL["fondo"])
        self.lbl_vela.pack(side="left", padx=(18, 0))
        self.btn_comprobar = ttk.Button(barra, text="Comprobar ahora", command=self.comprobar_ahora)
        self.btn_comprobar.pack(side="right")
        self.btn_sync = ttk.Button(barra, text="Sincronizar nube", command=self.sincronizar)
        self.btn_sync.pack(side="right", padx=(0, 8))

        # KPIs
        fila = ttk.Frame(cuerpo)
        fila.pack(fill="x", pady=(14, 0))
        self.kpi = {}
        for i, (clave, titulo) in enumerate([("capital", "Capital (MTM)"), ("beneficio", "Beneficio neto"),
                                             ("ops", "Operaciones"), ("riesgo", "Riesgo")]):
            fila.columnconfigure(i, weight=1, uniform="kpi")
            p = self._panel(fila)
            p.grid(row=0, column=i, sticky="nsew", padx=(0 if i == 0 else 10, 0))
            self._lbl(p, titulo, 10, color=COL["tenue"]).pack(anchor="w")
            v = self._lbl(p, "—", 22, "bold")
            v.pack(anchor="w", pady=(2, 0))
            s = self._lbl(p, "", 10, color=COL["tenue"])
            s.pack(anchor="w")
            self.kpi[clave] = (v, s)

        # Tarjetas de pares
        fila = ttk.Frame(cuerpo)
        fila.pack(fill="x", pady=(10, 0))
        self.tarjeta = {}
        for i, sim in enumerate(SIMBOLOS):
            fila.columnconfigure(i, weight=1, uniform="par")
            p = self._panel(fila)
            p.grid(row=0, column=i, sticky="nsew", padx=(0 if i == 0 else 10, 0))
            cab = tk.Frame(p, bg=COL["panel"])
            cab.pack(fill="x")
            self._lbl(cab, NOMBRE[sim], 11, "bold").pack(side="left")
            reg = self._lbl(cab, "EMA 200d · …", 10, color=COL["tenue"])
            reg.pack(side="right")
            precio = self._lbl(p, "—", 20, "bold", fuente=MONO)
            precio.pack(anchor="w", pady=(4, 2))
            pos = self._lbl(p, "Sin posición", 10, color=COL["tenue"])
            pos.pack(anchor="w")
            self.tarjeta[sim] = {"precio": precio, "reg": reg, "pos": pos}

        # Pestañas
        self.nb = ttk.Notebook(cuerpo)
        self.nb.pack(fill="both", expand=True, pady=(14, 0))
        self._tab_curva()
        self._tab_operaciones()
        self._tab_registro()

    def _tab_curva(self):
        from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
        from matplotlib.figure import Figure

        marco = self.ttk.Frame(self.nb, padding=10)
        self.nb.add(marco, text="Curva de capital")
        dpi = self.root.winfo_fpixels("1i")
        self.fig = Figure(figsize=(8, 3.5), dpi=dpi, facecolor=COL["panel"], layout="constrained")
        self.ax = self.fig.add_subplot(111)
        self.canvas = FigureCanvasTkAgg(self.fig, master=marco)
        self.canvas.get_tk_widget().configure(bg=COL["panel"], highlightthickness=0)
        self.canvas.get_tk_widget().pack(fill="both", expand=True)

    def _combo_par(self, padre, comando):
        var = self.tk.StringVar(value="Todos")
        cb = self.ttk.Combobox(padre, textvariable=var, values=["Todos"] + SIMBOLOS, state="readonly", width=12)
        cb.bind("<<ComboboxSelected>>", lambda _e: comando())
        return var, cb

    def _tabla(self, padre, columnas, alto):
        marco = self.ttk.Frame(padre)
        tv = self.ttk.Treeview(marco, columns=[c for c, _, _ in columnas], show="headings", height=alto)
        for c, ancho, ali in columnas:
            tv.heading(c, text=c, anchor=ali)
            tv.column(c, width=ancho, anchor=ali, stretch=True)
        sb = self.ttk.Scrollbar(marco, orient="vertical", command=tv.yview)
        tv.configure(yscrollcommand=sb.set)
        tv.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        tv.tag_configure("pos", foreground=COL["verde"])
        tv.tag_configure("neg", foreground=COL["rojo"])
        return marco, tv

    def _tab_operaciones(self):
        marco = self.ttk.Frame(self.nb, padding=10)
        self.nb.add(marco, text="Operaciones")
        cab = self.ttk.Frame(marco)
        cab.pack(fill="x")
        self.ttk.Label(cab, text="Par").pack(side="left")
        self.var_par_ops, cb = self._combo_par(cab, self.refrescar_operaciones)
        cb.pack(side="left", padx=(8, 0))

        self.lbl_abiertas = self._lbl(marco, "Posiciones abiertas", 10, "bold", bg=COL["fondo"])
        self.lbl_abiertas.pack(anchor="w", pady=(10, 4))
        self.marco_abiertas, self.tv_abiertas = self._tabla(
            marco, [("Entrada", 150, "w"), ("Par", 90, "w"), ("Dir", 70, "w"), ("Precio entrada", 120, "e"),
                    ("Stop", 110, "e"), ("Precio actual", 120, "e"), ("PnL vivo €", 110, "e")], 3)
        self.marco_abiertas.pack(fill="x")

        self._lbl(marco, "Operaciones cerradas", 10, "bold", bg=COL["fondo"]).pack(anchor="w", pady=(12, 4))
        m, self.tv_cerradas = self._tabla(
            marco, [("Fecha", 150, "w"), ("Par", 90, "w"), ("Dir", 70, "w"), ("Motivo", 160, "w"),
                    ("R", 80, "e"), ("PnL €", 110, "e")], 10)
        m.pack(fill="both", expand=True)
        self.lbl_sin_cerradas = self._lbl(marco, "", 10, color=COL["tenue"], bg=COL["fondo"])
        self.lbl_sin_cerradas.pack(anchor="w", pady=(6, 0))

    def _tab_registro(self):
        marco = self.ttk.Frame(self.nb, padding=10)
        self.nb.add(marco, text="Registro de decisiones")
        cab = self.ttk.Frame(marco)
        cab.pack(fill="x")
        self.ttk.Label(cab, text="Par").pack(side="left")
        self.var_par_log, cb = self._combo_par(cab, self.refrescar_registro)
        cb.pack(side="left", padx=(8, 0))
        self.lbl_n_log = self._lbl(cab, "", 9, color=COL["tenue"], bg=COL["fondo"])
        self.lbl_n_log.pack(side="right")

        caja = self.ttk.Frame(marco)
        caja.pack(fill="both", expand=True, pady=(10, 0))
        self.txt_log = self.tk.Text(caja, bg=COL["panel"], fg=COL["texto"], font=(MONO, 10), wrap="word",
                                    relief="flat", padx=12, pady=10, highlightthickness=1,
                                    highlightbackground=COL["borde"], insertbackground=COL["texto"])
        sb = self.ttk.Scrollbar(caja, orient="vertical", command=self.txt_log.yview)
        self.txt_log.configure(yscrollcommand=sb.set, state="disabled")
        self.txt_log.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.txt_log.tag_configure("ts", foreground=COL["tenue"])
        self.txt_log.tag_configure("agente", foreground=COL["azul"])

    # ------------------------------------------------------------------ refresco
    def refrescar_todo(self):
        self.refrescar_kpis()
        self.refrescar_tarjetas()
        self.refrescar_curva()
        self.refrescar_operaciones()
        self.refrescar_registro()
        d = self.datos
        act = d["estado"].get("actualizado_utc", "—")
        self.lbl_origen.configure(text=f"Datos: {d['origen']} · bot actualizado {act} · "
                                       f"cargado {d['hora']:%H:%M:%S}")

    def refrescar_kpis(self):
        k = calcular_kpis(self.datos["estado"], self.datos["trades"], self.precios)
        v, s = self.kpi["capital"]
        v.configure(text=fmt_eur(k["mtm"]))
        s.configure(text=f"Realizado {fmt_eur(k['capital'])} · flotante {fmt_eur(k['flotante'], True)}")

        v, s = self.kpi["beneficio"]
        v.configure(text=f"{fmt_eur(k['beneficio'], True)} ({fmt_pct(k['beneficio_pct'], 2, True)})",
                    fg=_color_signo(k["beneficio"]))
        s.configure(text=f"Sobre {fmt_eur(k['capital_inicial'])} iniciales · comisiones {fmt_eur(k['comisiones'])}")

        v, s = self.kpi["ops"]
        wr = "—" if k["win_rate"] is None else fmt_pct(k["win_rate"], 1)
        v.configure(text=f"Win rate {wr}")
        s.configure(text=f"{k['cerradas']} cerradas · {k['abiertas']} abiertas")

        v, s = self.kpi["riesgo"]
        v.configure(text=f"Max DD {fmt_pct(k['max_dd_pct'], 1)}",
                    fg=COL["rojo"] if k["max_dd_pct"] >= 15 else COL["texto"])
        ks = "ACTIVO" if k["kill_switch"] else "OK"
        pg = "PARADO" if k["parada"] else "OK"
        s.configure(text=f"Kill-switch diario {ks} · Parada −25 % {pg}",
                    fg=COL["rojo"] if (k["kill_switch"] or k["parada"]) else COL["tenue"])

    def refrescar_tarjetas(self):
        posiciones = self.datos["estado"].get("posiciones", {})
        for sim, w in self.tarjeta.items():
            p = self.precios.get(sim)
            if p is not None:
                prev = self.precio_previo.get(sim)
                color = COL["texto"] if prev is None or prev == p else (COL["verde"] if p > prev else COL["rojo"])
                w["precio"].configure(text=fmt_num(p, DECIMALES_PRECIO[sim]), fg=color)
            reg = self.regimenes.get(sim)
            if reg:
                txt = "Alcista" if reg["alcista"] else "Bajista"
                w["reg"].configure(text=f"EMA 200d {fmt_num(reg['ema'], DECIMALES_PRECIO[sim])} · {txt}",
                                   fg=COL["verde"] if reg["alcista"] else COL["rojo"])
            pos = posiciones.get(sim)
            if not pos:
                w["pos"].configure(text="Sin posición", fg=COL["tenue"])
            else:
                lado = "LARGO" if int(pos.get("direccion", 1)) == 1 else "CORTO"
                pnl = pnl_flotante(pos, p)
                txt_pnl = "—" if pnl is None else fmt_eur(pnl, True)
                w["pos"].configure(
                    text=f"{lado} · Stop {fmt_num(_float(pos.get('stop')), DECIMALES_PRECIO[sim])} · PnL {txt_pnl}",
                    fg=_color_signo(pnl))

    def refrescar_curva(self):
        ax, k_ini = self.ax, _float(self.datos["estado"].get("capital_inicial"), CAPITAL_INICIAL_DEFECTO)
        trades = [t for t in self.datos["trades"] if t["salida"] and t["capital_tras"] == t["capital_tras"]]
        ax.clear()
        ax.set_facecolor(COL["panel"])
        for lado in ax.spines.values():
            lado.set_color(COL["borde"])
        ax.tick_params(colors=COL["tenue"], labelsize=9)
        ax.grid(True, color=COL["borde"], linewidth=0.6)
        ax.yaxis.set_major_formatter(lambda y, _p: f"{fmt_num(y, 0)} €")
        if not trades:
            ax.axhline(k_ini, color=COL["azul"], linewidth=1.6)
            ax.set_ylim(k_ini * 0.9, k_ini * 1.1)
            ax.set_xticks([])
            ax.text(0.5, 0.62, "Sin operaciones cerradas todavía — esperando primera ruptura 4h",
                    transform=ax.transAxes, ha="center", va="center", color=COL["tenue"], fontsize=11)
            ax.text(0.01, 0.53, f"Capital inicial {fmt_eur(k_ini)}", transform=ax.transAxes,
                    color=COL["azul"], fontsize=9, va="top")
        else:
            import matplotlib.dates as mdates
            x = [trades[0]["entrada"] or trades[0]["salida"]] + [t["salida"] for t in trades]
            y = [k_ini] + [t["capital_tras"] for t in trades]
            ax.step(x, y, where="post", color=COL["azul"], linewidth=1.8)
            ax.scatter(x[1:], y[1:], s=22, zorder=3,
                       c=[COL["verde"] if t["pnl"] > 0 else COL["rojo"] for t in trades])
            ax.axhline(k_ini, color=COL["tenue"], linewidth=0.8, linestyle="--")
            loc = mdates.AutoDateLocator(minticks=3, maxticks=8)
            ax.xaxis.set_major_locator(loc)
            dias = (x[-1] - x[0]).total_seconds() / 86400
            ax.xaxis.set_major_formatter(mdates.DateFormatter("%d/%m" if dias > 3 else "%d/%m %Hh"))
            margen = max(1.0, (max(y) - min(y)) * 0.15)
            ax.set_ylim(min(y) - margen, max(y) + margen)
        self.canvas.draw_idle()

    def refrescar_operaciones(self):
        par = self.var_par_ops.get()
        posiciones = self.datos["estado"].get("posiciones", {})
        self.tv_abiertas.delete(*self.tv_abiertas.get_children())
        n_abiertas = 0
        for sim, pos in posiciones.items():
            if par != "Todos" and sim != par:
                continue
            n_abiertas += 1
            p = self.precios.get(sim)
            pnl = pnl_flotante(pos, p)
            ms = pos.get("t_entrada_ms")
            entrada = datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M") if ms else ""
            d = DECIMALES_PRECIO.get(sim, 4)
            self.tv_abiertas.insert("", "end", tags=("pos" if (pnl or 0) > 0 else "neg" if (pnl or 0) < 0 else (),), values=(
                entrada, sim, "Largo" if int(pos.get("direccion", 1)) == 1 else "Corto",
                fmt_num(_float(pos.get("precio_entrada")), d), fmt_num(_float(pos.get("stop")), d),
                "—" if p is None else fmt_num(p, d), "—" if pnl is None else fmt_eur(pnl, True)))
        self.lbl_abiertas.configure(text=f"Posiciones abiertas ({n_abiertas})")
        self.tv_abiertas.configure(height=max(1, min(n_abiertas, 4)))

        self.tv_cerradas.delete(*self.tv_cerradas.get_children())
        cerradas = filtrar(self.datos["trades"], par)
        for t in reversed(cerradas):
            self.tv_cerradas.insert("", "end", tags=("pos" if t["pnl"] > 0 else "neg",), values=(
                t["salida"].strftime("%Y-%m-%d %H:%M") if t["salida"] else "", t["simbolo"],
                t["direccion"].capitalize(), t["motivo"], fmt_num(t["R"], 2), fmt_eur(t["pnl"], True)))
        self.lbl_sin_cerradas.configure(
            text="" if cerradas else "Sin operaciones cerradas todavía — esperando primera ruptura 4h.")

    def refrescar_registro(self):
        par = self.var_par_log.get()
        filas = filtrar(self.datos["log"], par)
        t = self.txt_log
        t.configure(state="normal")
        t.delete("1.0", "end")
        for e in reversed(filas):
            t.insert("end", f"{e.get('ts', '')}  ", "ts")
            t.insert("end", f"{e.get('agente', ''):<9}", "agente")
            t.insert("end", f"{e.get('simbolo', ''):<9} {e.get('texto', '')}\n")
        if not filas:
            t.insert("end", "Sin entradas en el registro.")
        t.configure(state="disabled")
        self.lbl_n_log.configure(text=f"{len(filas)} entradas · más recientes arriba")

    # ------------------------------------------------------------------ hilos y acciones
    def _hilo_precios(self):
        while not self._parar.is_set():
            try:
                self.cola.put(("precios", descargar_precios()))
            except (requests.RequestException, ValueError, KeyError) as e:
                self.cola.put(("precios_error", type(e).__name__))
            self._parar.wait(INTERVALO_PRECIOS)

    def _hilo_regimen(self):
        while not self._parar.is_set():
            try:
                self.cola.put(("regimen", descargar_regimenes()))
            except (requests.RequestException, ValueError, KeyError, IndexError):
                pass                                    # se reintenta en el siguiente ciclo
            self._parar.wait(INTERVALO_REGIMEN)

    def _lanzar(self, tarea, mensaje):
        if self.ocupado:
            return
        self.ocupado = True
        self.btn_sync.state(["disabled"])
        self.btn_comprobar.state(["disabled"])
        self.lbl_estado.configure(text=mensaje, fg=COL["tenue"])
        threading.Thread(target=tarea, daemon=True).start()

    def _tarea_sincronizar(self):
        datos, aviso = cargar_datos()
        self.cola.put(("datos", (datos, aviso or f"Sincronizado con GitHub a las {datetime.now():%H:%M:%S}.")))

    def _tarea_comprobar(self):
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            r = subprocess.run([sys.executable, str(BASE / "bot_testnet.py"), "--paper-local", "--forzar"],
                               cwd=BASE, capture_output=True, text=True, encoding="utf-8", errors="replace",
                               timeout=300, creationflags=flags)
            ok = r.returncode == 0
            ultima = (r.stderr or r.stdout).strip().splitlines()[-1:] or [""]
            msg = (f"Comprobación local terminada a las {datetime.now():%H:%M:%S}." if ok
                   else f"bot_testnet.py terminó con error ({r.returncode}): {ultima[0][:160]}")
        except (OSError, subprocess.TimeoutExpired) as e:
            msg = f"No se pudo ejecutar bot_testnet.py: {e}"
        datos = cargar_local()
        datos["origen"] = "Local (tras Comprobar ahora)"
        self.cola.put(("datos", (datos, msg)))

    def sincronizar(self):
        self._lanzar(self._tarea_sincronizar, "Sincronizando con GitHub…")

    def comprobar_ahora(self):
        self._lanzar(self._tarea_comprobar, "Ejecutando bot_testnet.py --paper-local --forzar…")

    def _bucle(self):
        """Hilo de la GUI: vacía la cola de los hilos y actualiza reloj y cuenta atrás."""
        try:
            while True:
                tipo, carga = self.cola.get_nowait()
                if tipo == "precios":
                    self.precio_previo = dict(self.precios)
                    self.precios.update(carga)
                    self.hora_precio = time.time()
                    self.refrescar_kpis()
                    self.refrescar_tarjetas()
                    if self.datos["estado"].get("posiciones"):
                        self.refrescar_operaciones()
                elif tipo == "regimen":
                    self.regimenes.update(carga)
                    self.refrescar_tarjetas()
                elif tipo == "datos":
                    self.datos, msg = carga
                    self.refrescar_todo()
                    self.lbl_estado.configure(text=msg, fg=COL["ambar"] if "error" in msg or "No se" in msg
                                              else COL["tenue"])
                    self.ocupado = False
                    self.btn_sync.state(["!disabled"])
                    self.btn_comprobar.state(["!disabled"])
        except queue.Empty:
            pass

        if self.hora_precio and time.time() - self.hora_precio < 3 * INTERVALO_PRECIOS:
            hora = datetime.fromtimestamp(self.hora_precio).strftime("%H:%M:%S")
            self.lbl_vivo.configure(text=f"● En vivo · {hora}", fg=COL["verde"])
        elif self.hora_precio:
            hora = datetime.fromtimestamp(self.hora_precio).strftime("%H:%M:%S")
            self.lbl_vivo.configure(text=f"● Sin precios desde {hora}", fg=COL["ambar"])
        self.lbl_vela.configure(text=f"Próxima vela 4h en {fmt_cuenta_atras(segundos_a_vela_4h())}")
        if not self._parar.is_set():
            self.root.after(250, self._bucle)

    def cerrar(self):
        self._parar.set()
        self.root.destroy()


def main():
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError, OSError):
            pass
    import tkinter as tk
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
