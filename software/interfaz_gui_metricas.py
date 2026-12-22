#!/usr/bin/env python3
"""Recepción, visualización, etiquetado y almacenamiento EMG + FMG, con visor de grabaciones.
y cálculo de métricas de comparación (RMS, SNR, pendiente de subida y CV entre repeticiones).

Dependencias: pip install pyserial pyqtgraph PyQt5 numpy pandas
"""
import argparse, csv, os, sys, time
from collections import deque
from datetime import datetime

import numpy as np
import pandas as pd
from PyQt5 import QtCore, QtWidgets
import pyqtgraph as pg

MOVIMIENTOS = ["reposo", "flexion", "extension", "pronacion", "supinacion"]
VREF = 3.1            # volts aprox. a plena escala con atenuación de 11 dB
ADC_MAX = 4095
VENTANA_S = 5.0
COLOR_EMG, COLOR_FMG = "#0E8A8A", "#D9731A"
SIMULADO = "(simulación)"

# --- métricas de comparación para grabaciones ---
LSB_V = VREF / ADC_MAX     # resolución del ADC en volts (1 cuenta)
VENT_RMS_S = 0.25          # ventana del RMS móvil
VENT_PEND_S = 0.10         # ventana de suavizado para la pendiente de subida
MIN_RAFAGA_S = 0.30        # duración mínima de una contracción
UNION_S = 0.30             # separaciones menores a esto unen dos contracciones


def parse_line(line: str):
    """'n,t_us,emg,fmg' -> (n, t_us, emg, fmg); fmg es None si el campo viene vacío."""
    parts = line.strip().split(",")
    if len(parts) != 4:
        return None
    try:
        n, t, e = int(parts[0]), int(parts[1]), int(parts[2])
        f = int(parts[3]) if parts[3] != "" else None
    except ValueError:
        return None
    if not (0 <= e <= ADC_MAX) or (f is not None and not (0 <= f <= ADC_MAX)):
        return None
    return n, t, e, f


def listar_puertos():
    try:
        from serial.tools import list_ports
        return [p.device for p in list_ports.comports()]
    except Exception:
        return []


def leer_grabacion(ruta):
    """Lee CSV de captura, sea con ',' o con ';' (formato Excel)."""
    with open(ruta, newline="", encoding="utf-8") as f:
        cabecera = f.readline()
    excel = ";" in cabecera
    return pd.read_csv(ruta, sep=";" if excel else ",", decimal="," if excel else ".")


def rms_movil(v, w):
    """RMS móvil de ventana w muestras (bordes replicados)."""
    c = np.pad(v ** 2, (w // 2, w - 1 - w // 2), mode="edge")
    return np.sqrt(np.convolve(c, np.ones(w) / w, mode="valid"))


def segmentar(act, fs, min_s=MIN_RAFAGA_S, union_s=UNION_S):
    """Lista de (i0, i1) donde 'act' es True; une huecos cortos y descarta tramos breves."""
    idx = np.flatnonzero(np.diff(np.r_[0, act.astype(int), 0]))
    segs = []
    for a, b in zip(idx[::2], idx[1::2]):
        if segs and a - segs[-1][1] <= union_s * fs:
            segs[-1][1] = b
        else:
            segs.append([a, b])
    return [(a, b) for a, b in segs if (b - a) >= min_s * fs]


def nivel_rms(df):
    """RMS global (V) de una grabación; sirve como nivel de una grabación de reposo."""
    v = df["emg_adc"].to_numpy(float) / ADC_MAX * VREF
    return float(np.sqrt(np.mean(v ** 2)))


def calcular_metricas(df, rms_reposo_ref=None):
    """Métricas de comparación de una grabación (sobre la envolvente que entrega el hardware).

    - Contracciones: tramos donde el RMS móvil (250 ms) supera un umbral = reposo + 15 % de (p95 - reposo);
      el reposo es 'rms_reposo_ref' si se entrega, o el percentil 10 del propio archivo.
    - rms_contr: RMS (V) dentro de las contracciones; rms_reposo: RMS (V) fuera de ellas.
    - SNR (dB) = 20·log10(rms_contr / rms_reposo). Si el reposo queda bajo 1 cuenta del ADC,
      se usa 1 cuenta y el resultado es una cota inferior (snr_cota = True).
    - pend (V/s): subida 10 % -> 90 % del pico de cada contracción (promedio).
    - cv_rafagas (%): desviación estándar / media del RMS de cada contracción dentro del archivo.
    """
    t_us = df["t_us"].to_numpy(float)
    t = (t_us - t_us[0]) / 1e6
    v = df["emg_adc"].to_numpy(float) / ADC_MAX * VREF
    n = df["n"].to_numpy(np.int64) if "n" in df else np.arange(len(df))
    fs = 1e6 / float(np.median(np.diff(t_us)))
    w = max(1, int(round(VENT_RMS_S * fs)))
    r = rms_movil(v, w)
    p95 = float(np.percentile(r, 95))
    base = float(np.percentile(r, 10)) if rms_reposo_ref is None else float(rms_reposo_ref)

    rafagas, umbral = [], float("nan")
    if p95 >= 5 * LSB_V:                      # hay actividad apreciable
        umbral = max(base + 0.15 * (p95 - base), 2 * LSB_V)
        rafagas = segmentar(r > umbral, fs)

    mask_rest = np.ones(len(v), bool)
    mask_act = np.zeros(len(v), bool)
    for a, b in rafagas:
        mask_rest[max(0, a - w):b + w] = False
        mask_act[a:b] = True
    rms_rest = float(np.sqrt(np.mean(v[mask_rest] ** 2))) if mask_rest.sum() >= 0.5 * fs else float("nan")
    rms_act = float(np.sqrt(np.mean(v[mask_act] ** 2))) if rafagas else float("nan")
    if not rafagas:                           # grabación sin contracciones: todo es reposo
        rms_rest = float(np.sqrt(np.mean(v ** 2)))

    ref = rms_rest if rms_reposo_ref is None else float(rms_reposo_ref)
    snr, cota = float("nan"), False
    if rafagas and not np.isnan(ref):
        cota = ref < LSB_V
        snr = 20 * np.log10(rms_act / max(ref, LSB_V))

    rms_b = [float(np.sqrt(np.mean(v[a:b] ** 2))) for a, b in rafagas]
    cv_b = float(np.std(rms_b, ddof=1) / np.mean(rms_b) * 100) if len(rms_b) >= 2 else float("nan")

    pend = []
    wp = max(1, int(round(VENT_PEND_S * fs)))
    rs = rms_movil(v, wp)
    piso = max(ref if not np.isnan(ref) else 0.0, 0.0)
    for a, b in rafagas:
        i0 = max(0, a - int(0.4 * fs))
        ipk = i0 + int(np.argmax(rs[i0:b]))
        pico = rs[ipk]
        if pico - piso <= 0:
            continue
        seg = rs[i0:ipk + 1]
        i10 = np.flatnonzero(seg >= piso + 0.1 * (pico - piso))
        i90 = np.flatnonzero(seg >= piso + 0.9 * (pico - piso))
        if len(i10) and len(i90) and i90[0] > i10[0]:
            pend.append(0.8 * (pico - piso) / ((i90[0] - i10[0]) / fs))
    pend = float(np.mean(pend)) if pend else float("nan")

    rms_fmg = fmg_max = float("nan")
    if "fmg_adc" in df:
        f = df["fmg_adc"].to_numpy(float)
        ok = ~np.isnan(f)
        if ok.any():
            vf = f[ok] / ADC_MAX * VREF
            rms_fmg, fmg_max = float(np.sqrt(np.mean(vf ** 2))), float(vf.max())

    def campo(c, d):
        return df[c].iloc[0] if c in df else d
    return {
        "sujeto": str(campo("sujeto", "")), "movimiento": str(campo("movimiento", "")),
        "rep": campo("repeticion", ""), "dur_s": float(t[-1]), "fs_hz": fs,
        "perdidas": int(np.sum(np.maximum(np.diff(n) - 1, 0))),
        "rms_emg": float(np.sqrt(np.mean(v ** 2))), "rms_reposo": rms_rest, "rms_contr": rms_act,
        "snr_db": float(snr), "snr_cota": bool(cota), "pend": pend,
        "n_rafagas": len(rafagas), "cv_rafagas": cv_b, "rms_fmg": rms_fmg, "fmg_max": fmg_max,
        "rafagas": [(float(t[a]), float(t[min(b, len(t)) - 1])) for a, b in rafagas], "umbral": umbral,
    }


def resumen_repetibilidad(filas):
    """Agrupa por (sujeto, movimiento) y calcula media, DE y CV entre repeticiones (archivos)."""
    df = pd.DataFrame(filas)
    if df.empty:
        return []
    out = []
    for (suj, mov), g in df.groupby(["sujeto", "movimiento"], sort=False):
        x = g["rms_contr"].dropna() if mov != "reposo" else g["rms_reposo"].dropna()
        m = float(x.mean()) if len(x) else float("nan")
        sd = float(x.std(ddof=1)) if len(x) >= 2 else float("nan")
        out.append({"sujeto": suj, "movimiento": mov, "n": int(len(g)), "nivel_medio": m, "de": sd,
                    "cv": sd / m * 100 if len(x) >= 2 and m > 0 else float("nan"),
                    "snr_medio": float(g["snr_db"].mean()) if g["snr_db"].notna().any() else float("nan"),
                    "pend_media": float(g["pend"].mean()) if g["pend"].notna().any() else float("nan")})
    return out


def _fmt(x, d=3):
    return "—" if x is None or (isinstance(x, float) and np.isnan(x)) else f"{x:.{d}f}"


COLS_REC = [  # (clave, encabezado, formateador)
    ("archivo", "Archivo", str), ("sujeto", "Sujeto", str), ("movimiento", "Movimiento", str),
    ("rep", "Rep.", str), ("dur_s", "Dur. (s)", lambda x: _fmt(x, 1)),
    ("perdidas", "Pérdidas", str), ("rms_emg", "RMS EMG (V)", _fmt),
    ("rms_reposo", "RMS reposo (V)", _fmt), ("rms_contr", "RMS contr. (V)", _fmt),
    ("snr_db", "SNR (dB)", None), ("pend", "Pend. subida (V/s)", _fmt),
    ("n_rafagas", "N° contr.", str), ("cv_rafagas", "CV contr. (%)", lambda x: _fmt(x, 1)),
    ("rms_fmg", "RMS FMG (V)", _fmt), ("fmg_max", "FMG máx (V)", _fmt)]
COLS_RES = [("sujeto", "Sujeto", str), ("movimiento", "Movimiento", str), ("n", "N° rep.", str),
            ("nivel_medio", "Nivel medio (V)", _fmt), ("de", "DE (V)", _fmt),
            ("cv", "CV entre rep. (%)", lambda x: _fmt(x, 1)), ("snr_medio", "SNR medio (dB)", lambda x: _fmt(x, 1)),
            ("pend_media", "Pend. media (V/s)", _fmt)]


def _celda_rec(m, clave, fmt):
    if clave == "snr_db":
        return ("≥ " if m["snr_cota"] else "") + _fmt(m["snr_db"], 1)
    return fmt(m[clave])


class FuenteSerial:
    def __init__(self, port, baud=921600):
        import serial
        self.ser = serial.Serial(port, baud, timeout=0)
        self.buf = b""

    def leer(self):
        self.buf += self.ser.read(self.ser.in_waiting or 1)
        *lineas, self.buf = self.buf.split(b"\n")
        out = []
        for l in lineas:
            r = parse_line(l.decode(errors="ignore"))
            if r:
                out.append(r)
        return out

    def cerrar(self):
        self.ser.close()


class FuenteSimulada:
    """Simula EMG y presión FMG para probar visualización, sin conexion a hardware"""
    def __init__(self, fs_emg=1000, fs_fmg=200):
        self.fs = fs_emg
        self.div = max(1, round(fs_emg / fs_fmg))   # el FMG se genera 1 de cada 'div' muestras
        self.n, self.t0 = 0, time.time()

    def leer(self):
        out = []
        objetivo = int((time.time() - self.t0) * self.fs)
        while self.n < objetivo:
            t = self.n / self.fs
            act = max(0.0, np.sin(2 * np.pi * 0.25 * t))
            emg = 300 + 1500 * act + np.random.randn() * 30
            fmg = None
            if self.n % self.div == 0:
                fmg = int(np.clip(100 + 2200 * act + np.random.randn() * 15, 0, ADC_MAX))
            out.append((self.n, int(t * 1e6), int(np.clip(emg, 0, ADC_MAX)), fmg))
            self.n += 1
        return out

    def cerrar(self):
        pass


class Ventana(QtWidgets.QWidget):
    def __init__(self, args):
        super().__init__()
        self.fuente = None
        self.grabando = False
        self.revisando = False
        self.rep = 0
        self.archivo = self.writer = None
        self.carpeta = os.path.abspath(args.out)
        self.grabaciones = []        # grabaciones abiertas en el visor: {"ruta", "df", "m"}
        self._resumen = []
        self.ref_reposo = None       # nivel RMS (V) de una grabación de reposo de referencia
        self._extras = []            # regiones / líneas dibujadas sobre el gráfico EMG
        self._ui(args)
        self._reiniciar_buffers()
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self.actualizar)
        self.timer.start(30)
        if args.simulate or args.port:
            self.toggle_conexion()

    # ---------- interfaz ----------
    def _ui(self, args):
        self.setWindowTitle("Interfaz de adquisición EMG + FMG")
        lay = QtWidgets.QVBoxLayout(self)

        # Conexión
        f1 = QtWidgets.QHBoxLayout()
        self.cb_puerto = QtWidgets.QComboBox()
        self.cb_puerto.setMinimumWidth(160)
        self.btn_refrescar = QtWidgets.QPushButton("Actualizar")
        self.btn_refrescar.clicked.connect(self.cargar_puertos)
        self.spin_fs_emg = QtWidgets.QSpinBox()
        self.spin_fs_emg.setRange(10, 5000)
        self.spin_fs_emg.setValue(args.fs_emg)
        self.spin_fs_emg.setSuffix(" Hz")
        self.spin_fs_fmg = QtWidgets.QSpinBox()
        self.spin_fs_fmg.setRange(10, 5000)
        self.spin_fs_fmg.setValue(args.fs_fmg)
        self.spin_fs_fmg.setSuffix(" Hz")
        self.btn_conectar = QtWidgets.QPushButton("Conectar")
        self.btn_conectar.clicked.connect(self.toggle_conexion)
        for w in (QtWidgets.QLabel("Puerto:"), self.cb_puerto, self.btn_refrescar,
                  QtWidgets.QLabel("fs EMG:"), self.spin_fs_emg,
                  QtWidgets.QLabel("fs FMG:"), self.spin_fs_fmg,
                  self.btn_conectar):
            f1.addWidget(w)
        f1.addStretch(1)
        lay.addLayout(f1)
        self.cargar_puertos(preferido=args.port or (SIMULADO if args.simulate else None))

        # Captura
        f2 = QtWidgets.QHBoxLayout()
        self.ed_sujeto = QtWidgets.QLineEdit(args.sujeto)
        self.ed_sujeto.setMaximumWidth(100)
        self.combo = QtWidgets.QComboBox()
        self.combo.addItems(MOVIMIENTOS)
        self.btn_carpeta = QtWidgets.QPushButton("Carpeta…")
        self.btn_carpeta.clicked.connect(self.elegir_carpeta)
        self.lbl_carpeta = QtWidgets.QLabel(self.carpeta)
        self.chk_excel = QtWidgets.QCheckBox("CSV para Excel en español (;)")
        self.btn_grabar = QtWidgets.QPushButton("Iniciar captura")
        self.btn_grabar.setEnabled(False)
        self.btn_grabar.clicked.connect(self.toggle_grabacion)
        for w in (QtWidgets.QLabel("Sujeto:"), self.ed_sujeto,
                  QtWidgets.QLabel("Movimiento:"), self.combo,
                  self.chk_excel, self.btn_grabar):
            f2.addWidget(w)
        f2.addStretch(1)
        lay.addLayout(f2)
        f3 = QtWidgets.QHBoxLayout()
        f3.addWidget(QtWidgets.QLabel("Guardar en:"))
        f3.addWidget(self.lbl_carpeta, 1)
        f3.addWidget(self.btn_carpeta)
        lay.addLayout(f3)

        # Gráficos
        self.p_emg = pg.PlotWidget(title="EMG (envolvente)")
        self.p_fmg = pg.PlotWidget(title="FMG (FSR402)")
        for p in (self.p_emg, self.p_fmg):
            p.setYRange(0, ADC_MAX)
            p.setLabel("bottom", "tiempo (s)")
            p.showGrid(x=True, y=True)
        self.c_emg = self.p_emg.plot(pen=pg.mkPen(COLOR_EMG, width=2))
        self.c_fmg = self.p_fmg.plot(pen=pg.mkPen(COLOR_FMG, width=2))
        lay.addWidget(self.p_emg, 3)
        lay.addWidget(self.p_fmg, 3)

        # Visor y estado
        f4 = QtWidgets.QHBoxLayout()
        self.btn_abrir = QtWidgets.QPushButton("Abrir grabación(es)…")
        self.btn_abrir.clicked.connect(self.abrir_grabacion)
        self.btn_ref = QtWidgets.QPushButton("Reposo de referencia…")
        self.btn_ref.clicked.connect(self.elegir_reposo)
        self.btn_export = QtWidgets.QPushButton("Exportar tabla…")
        self.btn_export.clicked.connect(self.exportar_tabla)
        self.btn_limpiar = QtWidgets.QPushButton("Limpiar")
        self.btn_limpiar.clicked.connect(self.limpiar_visor)
        self.btn_vivo = QtWidgets.QPushButton("Volver a Real-Time")
        self.btn_vivo.setEnabled(False)
        self.btn_vivo.clicked.connect(self.volver_en_vivo)
        self.estado = QtWidgets.QLabel("Sin conexión")
        for w in (self.btn_abrir, self.btn_ref, self.btn_export, self.btn_limpiar, self.btn_vivo):
            f4.addWidget(w)
        f4.addWidget(self.estado, 1)
        lay.addLayout(f4)

        # Tablas de métricas de las grabaciones abiertas
        self.tab_rec = self._tabla(COLS_REC)
        self.tab_rec.itemSelectionChanged.connect(self.mostrar_seleccion)
        self.tab_res = self._tabla(COLS_RES)
        self.tabs = QtWidgets.QTabWidget()
        self.tabs.addTab(self.tab_rec, "Por grabación")
        self.tabs.addTab(self.tab_res, "Repetibilidad (por sujeto y movimiento)")
        self.tabs.setMaximumHeight(230)
        lay.addWidget(self.tabs)

    def _tabla(self, cols):
        t = QtWidgets.QTableWidget(0, len(cols))
        t.setHorizontalHeaderLabels([c[1] for c in cols])
        t.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        t.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        t.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.SingleSelection)
        cab = t.horizontalHeader()
        if cab is not None:
            cab.setSectionResizeMode(QtWidgets.QHeaderView.ResizeToContents)
        return t

    def cargar_puertos(self, preferido=None):
        actual = preferido if isinstance(preferido, str) else self.cb_puerto.currentText()
        self.cb_puerto.clear()
        self.cb_puerto.addItems(listar_puertos() + [SIMULADO])
        i = self.cb_puerto.findText(actual) if actual else -1
        if i >= 0:
            self.cb_puerto.setCurrentIndex(i)
        elif actual:
            self.cb_puerto.addItem(actual)
            self.cb_puerto.setCurrentText(actual)

    def elegir_carpeta(self):
        d = QtWidgets.QFileDialog.getExistingDirectory(self, "Carpeta de capturas", self.carpeta)
        if d:
            self.carpeta = d
            self.lbl_carpeta.setText(d)

    def keyPressEvent(self, ev):
        k = ev.key()
        if QtCore.Qt.Key.Key_1 <= k <= QtCore.Qt.Key.Key_5 and not self.grabando:
            self.combo.setCurrentIndex(k - QtCore.Qt.Key.Key_1)
        elif k == QtCore.Qt.Key.Key_Space and self.btn_grabar.isEnabled():
            self.toggle_grabacion()

    # ---------- conexión ----------
    def _reiniciar_buffers(self):
        self.fs_emg = self.spin_fs_emg.value()
        self.fs_fmg = self.spin_fs_fmg.value()
        self.N_emg = int(VENTANA_S * self.fs_emg)
        self.N_fmg = int(VENTANA_S * self.fs_fmg)
        self.emg = deque([0] * self.N_emg, maxlen=self.N_emg)
        self.fmg = deque([0] * self.N_fmg, maxlen=self.N_fmg)
        self.ultimo_n = None
        self.perdidas = self.recibidas = self.recibidas_fmg = 0
        self.t_ini = time.time()

    def toggle_conexion(self):
        if self.fuente is not None:
            if self.grabando:
                self.toggle_grabacion()
            self.fuente.cerrar()
            self.fuente = None
            self.btn_conectar.setText("Conectar")
            self.btn_grabar.setEnabled(False)
            self.cb_puerto.setEnabled(True)
            self.spin_fs_emg.setEnabled(True)
            self.spin_fs_fmg.setEnabled(True)
            self.estado.setText("Sin conexión")
            return
        self._reiniciar_buffers()
        puerto = self.cb_puerto.currentText()
        try:
            self.fuente = FuenteSimulada(self.fs_emg, self.fs_fmg) if puerto == SIMULADO else FuenteSerial(puerto)
        except Exception as e:
            QtWidgets.QMessageBox.warning(self, "No se pudo conectar", f"{puerto}\n\n{e}")
            return
        self.t_ini = time.time()
        self.btn_conectar.setText("Desconectar")
        self.btn_grabar.setEnabled(True)
        self.cb_puerto.setEnabled(False)
        self.spin_fs_emg.setEnabled(False)
        self.spin_fs_fmg.setEnabled(False)

    # ---------- grabación ----------
    def toggle_grabacion(self):
        if not self.grabando:
            os.makedirs(self.carpeta, exist_ok=True)
            self.rep += 1
            self.sujeto = self.ed_sujeto.text().strip() or "S01"
            self.etiqueta = self.combo.currentText()
            nombre = f"{self.sujeto}_{datetime.now():%Y%m%d_%H%M%S}_{self.etiqueta}_rep{self.rep}.csv"
            self.excel = self.chk_excel.isChecked()
            self.archivo = open(os.path.join(self.carpeta, nombre), "w", newline="", encoding="utf-8")
            self.writer = csv.writer(self.archivo, delimiter=";" if self.excel else ",")
            self.writer.writerow(["sujeto", "movimiento", "repeticion", "n", "t_us",
                                  "emg_adc", "fmg_adc", "emg_V", "fmg_V"])
            self.grabando = True
            self.btn_grabar.setText("Detener captura (ESPACIO)")
            for w in (self.combo, self.ed_sujeto, self.chk_excel, self.btn_carpeta):
                w.setEnabled(False)
        else:
            self.grabando = False
            if self.archivo is not None:
                self.archivo.close()
            self.archivo = self.writer = None
            self.btn_grabar.setText("Iniciar captura")
            for w in (self.combo, self.ed_sujeto, self.chk_excel, self.btn_carpeta):
                w.setEnabled(True)

    def _fila_v(self, x):
        s = f"{x / ADC_MAX * VREF:.4f}"
        return s.replace(".", ",") if self.excel else s

    # ---------- visor ----------
    def abrir_grabacion(self):
        rutas, _ = QtWidgets.QFileDialog.getOpenFileNames(
            self, "Abrir grabación(es)", self.carpeta, "CSV (*.csv)")
        if not rutas:
            return
        fallos = []
        for ruta in sorted(rutas):
            try:
                df = leer_grabacion(ruta)
                if not {"t_us", "emg_adc"} <= set(df.columns) or len(df) < 3:
                    raise ValueError("faltan columnas t_us / emg_adc o hay muy pocas filas")
                self.grabaciones.append({"ruta": ruta, "df": df})
            except Exception as e:
                fallos.append(f"{os.path.basename(ruta)}: {e}")
        if fallos:
            QtWidgets.QMessageBox.warning(self, "Archivos no válidos", "\n".join(fallos))
        self.recalcular()
        if self.grabaciones:
            self.tab_rec.selectRow(self.tab_rec.rowCount() - 1)

    def elegir_reposo(self):
        ruta, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "Grabación de reposo de referencia", self.carpeta, "CSV (*.csv)")
        if not ruta:
            return
        try:
            self.ref_reposo = nivel_rms(leer_grabacion(ruta))
        except Exception as e:
            QtWidgets.QMessageBox.warning(self, "Archivo no válido", f"{ruta}\n\n{e}")
            return
        self.btn_ref.setText(f"Reposo ref.: {os.path.basename(ruta)} ({self.ref_reposo:.4f} V)")
        self.recalcular()

    def recalcular(self):
        """Calcula las métricas de cada grabación abierta y rellena las dos tablas."""
        filas = []
        for g in self.grabaciones:
            g["m"] = calcular_metricas(g["df"], self.ref_reposo)
            g["m"]["archivo"] = os.path.basename(g["ruta"])
            filas.append(g["m"])
        self.tab_rec.blockSignals(True)
        self.tab_rec.setRowCount(len(filas))
        for i, m in enumerate(filas):
            for j, (clave, _, fmt) in enumerate(COLS_REC):
                self.tab_rec.setItem(i, j, QtWidgets.QTableWidgetItem(_celda_rec(m, clave, fmt)))
        self.tab_rec.blockSignals(False)
        res = resumen_repetibilidad(filas)
        self.tab_res.setRowCount(len(res))
        for i, r in enumerate(res):
            for j, (clave, _, fmt) in enumerate(COLS_RES):
                self.tab_res.setItem(i, j, QtWidgets.QTableWidgetItem(fmt(r[clave])))
        self._resumen = res

    def mostrar_seleccion(self):
        i = self.tab_rec.currentRow()
        if not (0 <= i < len(self.grabaciones)):
            return
        g = self.grabaciones[i]
        df, m = g["df"], g["m"]
        t = (df["t_us"].to_numpy(float) - df["t_us"].iloc[0]) / 1e6
        emg = df["emg_adc"].to_numpy(float)
        fmg = df["fmg_adc"].to_numpy(float) if "fmg_adc" in df else np.full(len(df), np.nan)
        ok = ~np.isnan(fmg)
        self.revisando = True
        self.btn_vivo.setEnabled(True)
        self.c_emg.setData(t, emg)
        self.c_fmg.setData(t[ok], fmg[ok])
        for p, y in ((self.p_emg, emg), (self.p_fmg, fmg[ok])):
            p.setXRange(0, max(t[-1], 1e-3))
            p.setYRange(0, max(float(np.nanmax(y)) * 1.15 if len(y) else 0, 50))   # autoescala del visor
        for x in self._extras:                       # contracciones detectadas y umbral
            self.p_emg.removeItem(x)
        self._extras = []
        for t0, t1 in m["rafagas"]:
            reg = pg.LinearRegionItem(values=(t0, t1), movable=False, brush=pg.mkBrush(14, 138, 138, 45))
            for ln in reg.lines:
                ln.setPen(pg.mkPen(None))
            self.p_emg.addItem(reg)
            self._extras.append(reg)
        if not np.isnan(m["umbral"]):
            lin = pg.InfiniteLine(pos=m["umbral"] / VREF * ADC_MAX, angle=0,
                                  pen=pg.mkPen("#999999", style=QtCore.Qt.PenStyle.DashLine))
            self.p_emg.addItem(lin)
            self._extras.append(lin)
        self.estado.setText(f"VIENDO {m['archivo']} — {m['sujeto']} · {m['movimiento']} · rep {m['rep']} · "
                            f"{m['dur_s']:.1f} s · {len(df)} muestras · zonas sombreadas = contracciones detectadas")

    def limpiar_visor(self):
        self.grabaciones = []
        self.ref_reposo = None
        self.btn_ref.setText("Reposo de referencia…")
        self.recalcular()
        self.volver_en_vivo()

    def exportar_tabla(self):
        if not self.grabaciones:
            QtWidgets.QMessageBox.information(self, "Exportar", "Abre al menos una grabación.")
            return
        ruta, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Guardar tabla de métricas", os.path.join(self.carpeta, "metricas.csv"), "CSV (*.csv)")
        if not ruta:
            return
        excel = self.chk_excel.isChecked()
        sep, dec = (";", ",") if excel else (",", ".")
        claves = [c[0] for c in COLS_REC if c[0] != "snr_db"] + ["snr_db", "snr_cota"]
        pd.DataFrame([{k: g["m"][k] for k in claves} for g in self.grabaciones]).to_csv(
            ruta, index=False, encoding="utf-8-sig", sep=sep, decimal=dec)
        base = os.path.splitext(ruta)[0]
        pd.DataFrame(self._resumen).to_csv(
            base + "_repetibilidad.csv", index=False, encoding="utf-8-sig", sep=sep, decimal=dec)
        self.estado.setText(f"Tablas guardadas: {os.path.basename(ruta)} y {os.path.basename(base)}_repetibilidad.csv")

    def volver_en_vivo(self):
        self.revisando = False
        self.btn_vivo.setEnabled(False)
        for x in self._extras:
            self.p_emg.removeItem(x)
        self._extras = []
        for p in (self.p_emg, self.p_fmg):
            p.setXRange(0, VENTANA_S)
            p.setYRange(0, ADC_MAX)

    # ---------- ciclo principal ----------
    def actualizar(self):
        if self.fuente is None:
            return
        for n, t, e, f in self.fuente.leer():
            if self.ultimo_n is not None and n != self.ultimo_n + 1:
                self.perdidas += max(0, n - self.ultimo_n - 1)
            self.ultimo_n = n
            self.recibidas += 1
            self.emg.append(e)
            if f is not None:
                self.fmg.append(f)
                self.recibidas_fmg += 1
            if self.grabando and self.writer is not None:
                self.writer.writerow([self.sujeto, self.etiqueta, self.rep, n, t, e,
                                      "" if f is None else f,
                                      self._fila_v(e), "" if f is None else self._fila_v(f)])
        if self.revisando:
            return
        self.c_emg.setData(np.arange(self.N_emg) / self.fs_emg, np.array(self.emg))
        self.c_fmg.setData(np.arange(self.N_fmg) / self.fs_fmg, np.array(self.fmg))
        dt = max(time.time() - self.t_ini, 1e-6)
        self.estado.setText(f"{'● GRABANDO ' if self.grabando else ''}fs medida: "
                            f"EMG {self.recibidas / dt:.0f} Hz · FMG {self.recibidas_fmg / dt:.0f} Hz · pérdidas: {self.perdidas} · reps: {self.rep}")

    def closeEvent(self, ev):
        if self.fuente is not None:
            self.toggle_conexion()
        ev.accept()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", help="valor inicial del puerto (opcional)")
    ap.add_argument("--fs-emg", type=int, default=1000, help="debe coincidir con FS_EMG_HZ del firmware")
    ap.add_argument("--fs-fmg", type=int, default=200, help="debe coincidir con FS_FMG_HZ del firmware")
    ap.add_argument("--sujeto", default="S01")
    ap.add_argument("--out", default="capturas")
    ap.add_argument("--simulate", action="store_true")
    args = ap.parse_args()
    app = QtWidgets.QApplication(sys.argv)
    w = Ventana(args)
    w.resize(1150, 780)
    w.show()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
