# Interfaz de adquisición EMG + FMG (ESP32)

## Estructura
- `firmware/interfaz_adq/` — sketch de Arduino IDE para el ESP32 (muestreo y envío serial)
- `software/interfaz_gui.py` — captura, visualización, etiquetado, almacenamiento y visor de grabaciones (versión base, sin métricas)
- `software/interfaz_gui_metricas.py` — lo mismo, más tablas de métricas al abrir grabaciones: RMS, SNR, pendiente de subida y CV entre repeticiones
- `capturas/` — CSV generados (uno por repetición)
- `docs/` — informe, diagramas, notas

## Entorno (una sola vez)
Windows (PowerShell): `.\setup.ps1`
Linux/macOS: `./setup.sh`
Si PowerShell bloquea el script: `Set-ExecutionPolicy -Scope Process Bypass`

En VS Code: Ctrl+Shift+P → *Python: Select Interpreter* → elegir `.venv`.

## Ejecutar
- Sin hardware: `python software/interfaz_gui.py --simulate`
- Con el ESP32: `python software/interfaz_gui.py --port COM3 --sujeto S01 --fs 200`
- Con métricas: `python software/interfaz_gui_metricas.py --simulate` (acepta las mismas opciones). Al abrir una o varias grabaciones con «Abrir grabación(es)…» calcula las métricas por archivo y la repetibilidad por sujeto y movimiento; «Reposo de referencia…» fija el nivel de reposo para el SNR y «Exportar tabla…» guarda los resultados en CSV.

`FS_HZ` del firmware y `--fs` deben coincidir.
