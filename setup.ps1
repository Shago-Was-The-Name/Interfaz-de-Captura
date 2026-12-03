# Windows (PowerShell): crea el entorno virtual e instala dependencias
Set-Location $PSScriptRoot
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\pip.exe install -r requirements.txt
Write-Host "Listo. Activa con: .\.venv\Scripts\Activate.ps1"
