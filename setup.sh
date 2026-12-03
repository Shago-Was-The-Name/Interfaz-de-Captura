#!/usr/bin/env bash
# Linux / macOS: crea el entorno virtual e instala dependencias
set -e
cd "$(dirname "$0")"
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt
echo "Listo. Activa con: source .venv/bin/activate"
