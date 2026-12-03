#!/usr/bin/env python3
"""Recepción, visualización, etiquetado y almacenamiento EMG + FMG, con visor de grabaciones.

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
VREF = 3.1            # volts aprox. a plena escala con atenuación de 11 dB (calibrar)
ADC_MAX = 4095
VENTANA_S = 5.0
COLOR_EMG, COLOR_FMG = "#0E8A8A", "#D9731A"
SIMULADO = "(simulación)"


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
        lay.addWidget(self.p_emg)
        lay.addWidget(self.p_fmg)

        # Visor y estado
        f4 = QtWidgets.QHBoxLayout()
        self.btn_abrir = QtWidgets.QPushButton("Abrir grabación…")
        self.btn_abrir.clicked.connect(self.abrir_grabacion)
        self.btn_vivo = QtWidgets.QPushButton("Volver a Real-Time")
        self.btn_vivo.setEnabled(False)
        self.btn_vivo.clicked.connect(self.volver_en_vivo)
        self.estado = QtWidgets.QLabel("Sin conexión")
        f4.addWidget(self.btn_abrir)
        f4.addWidget(self.btn_vivo)
        f4.addWidget(self.estado, 1)
        lay.addLayout(f4)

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
        if QtCore.Qt.Key_1 <= k <= QtCore.Qt.Key_5 and not self.grabando:
            self.combo.setCurrentIndex(k - QtCore.Qt.Key_1)
        elif k == QtCore.Qt.Key_Space and self.btn_grabar.isEnabled():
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
            self.archivo.close()
            self.btn_grabar.setText("Iniciar captura")
            for w in (self.combo, self.ed_sujeto, self.chk_excel, self.btn_carpeta):
                w.setEnabled(True)

    def _fila_v(self, x):
        s = f"{x / ADC_MAX * VREF:.4f}"
        return s.replace(".", ",") if self.excel else s

    # ---------- visor ----------
    def abrir_grabacion(self):
        ruta, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "Abrir grabación", self.carpeta, "CSV (*.csv)")
        if not ruta:
            return
        try:
            df = leer_grabacion(ruta)
            t = (df["t_us"].to_numpy(float) - df["t_us"].iloc[0]) / 1e6
            emg = df["emg_adc"].to_numpy(float)
            fmg = df["fmg_adc"].to_numpy(float)
            ok = ~np.isnan(fmg)          # filas donde el FMG sí fue muestreado
        except Exception as e:
            QtWidgets.QMessageBox.warning(self, "Archivo no válido", f"{ruta}\n\n{e}")
            return
        self.revisando = True
        self.btn_vivo.setEnabled(True)
        self.c_emg.setData(t, emg)
        self.c_fmg.setData(t[ok], fmg[ok])
        for p in (self.p_emg, self.p_fmg):
            p.setXRange(0, max(t[-1], 1e-3))
        rms_e = np.sqrt(np.mean((emg / ADC_MAX * VREF) ** 2))
        rms_f = np.sqrt(np.mean((fmg[ok] / ADC_MAX * VREF) ** 2))
        etiqueta = f"{df['sujeto'].iloc[0]} · {df['movimiento'].iloc[0]} · rep {df['repeticion'].iloc[0]}"
        self.estado.setText(f"VIENDO {os.path.basename(ruta)} — {etiqueta} · {t[-1]:.1f} s · "
                            f"{len(df)} muestras EMG, {int(ok.sum())} FMG · RMS EMG {rms_e:.3f} V · RMS FMG {rms_f:.3f} V")

    def volver_en_vivo(self):
        self.revisando = False
        self.btn_vivo.setEnabled(False)
        for p in (self.p_emg, self.p_fmg):
            p.setXRange(0, VENTANA_S)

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
