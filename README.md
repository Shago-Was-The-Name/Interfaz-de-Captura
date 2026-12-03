# Interfaz de adquisición EMG + FMG (ESP32)

Interfaz de bajo costo para capturar de forma simultánea una señal EMG (envolvente) y una señal FMG (FSR402) con un ESP32, visualizarlas en tiempo real, etiquetarlas por movimiento y repetición, y guardarlas en CSV para entrenar algoritmos más adelante.

Proyecto de Bioingeniería Médica, Hito III. Estudiante: Santiago Garcia Espinosa. Profesor guía: Roberto Diaz Amador.

## Estructura
- `firmware/interfaz_adq/` — sketch de Arduino IDE para el ESP32 (muestreo y envío serial)
- `software/interfaz_gui.py` — recepción, visualización, etiquetado, almacenamiento y visor de grabaciones
- `capturas/` — CSV generados, uno por repetición (no se suben al repositorio)

## Cómo funciona
**Firmware.** Un timer (`esp_timer`) dispara cada 1 ms. En cada disparo lee el EMG (1000 Hz) y, cuando el contador `n` es múltiplo de 5, también el FMG (200 Hz). Las muestras pasan por una cola y `loop()` las envía por USB a 921600 baudios, una línea por muestra:

    n,t_us,emg,fmg

`n` es el contador de muestras (sirve para detectar pérdidas), `t_us` es el tiempo en microsegundos, `emg` y `fmg` son lecturas crudas del ADC (0–4095). El campo `fmg` va vacío en las líneas donde no se muestreó.

**Conexiones.**

| Señal | Pin ESP32 | Qué entra |
|---|---|---|
| EMG | GPIO 34 (ADC1) | envolvente, ya rectificada y protegida |
| FMG | GPIO 35 (ADC1) | salida del seguidor del FSR402 |

El ADC trabaja a 12 bits con atenuación de 11 dB (rango útil ≈ 0–3,1 V). Las dos entradas deben quedar dentro de ese rango.

**Software.** Lee el puerto cada 30 ms, descarta líneas inválidas, detecta pérdidas con `n`, grafica ambas señales en una ventana móvil de 5 s y, si hay una captura activa, escribe cada muestra en un CSV con sujeto, movimiento y repetición.

## Entorno (una sola vez)
Windows (PowerShell): `.\setup.ps1`
Linux/macOS: `./setup.sh`
Si PowerShell bloquea el script: `Set-ExecutionPolicy -Scope Process Bypass`

En VS Code: Ctrl+Shift+P → *Python: Select Interpreter* → elegir `.venv`.
Requiere Python 3 y las dependencias de `requirements.txt` (pyserial, pyqtgraph, PyQt5, numpy, pandas).

## Firmware
1. Abrir `firmware/interfaz_adq/interfaz_adq.ino` en Arduino IDE.
2. Placa: ESP32 (ESP32 Dev Module). Cargar el sketch.
3. Los parámetros editables (pines, `FS_EMG_HZ`, `FS_FMG_HZ`, `BAUD`) están al inicio del archivo. `FS_EMG_HZ` debe ser múltiplo de `FS_FMG_HZ`.

## Ejecutar el software
- Sin hardware: `python software/interfaz_gui.py --simulate`
- Con el ESP32: `python software/interfaz_gui.py --port COM3 --sujeto S01`
- Todo se puede elegir también desde la ventana.

Opciones: `--port`, `--fs-emg` (por defecto 1000), `--fs-fmg` (por defecto 200), `--sujeto`, `--out` (carpeta de salida, por defecto `capturas`), `--simulate`. `--fs-emg` y `--fs-fmg` deben coincidir con el firmware.

## Formato de las grabaciones
Un CSV por repetición, con nombre `SUJETO_FECHA_movimiento_repN.csv` y columnas:

`sujeto, movimiento, repeticion, n, t_us, emg_adc, fmg_adc, emg_V, fmg_V`

Movimientos: reposo, flexión, extensión, pronación, supinación. Hay una opción para guardar con `;` y coma decimal (Excel en español). El visor integrado abre ambos formatos.

## Datos
Las grabaciones contienen datos de voluntarios y no deben subirse al repositorio (están excluidas en `.gitignore`).
