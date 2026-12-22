name: Compilar ZettaK Monitor 1.0 (.exe)

on:
  push:
    branches: [ main, master ]
  workflow_dispatch:

jobs:
  build-windows-exe:
    runs-on: windows-latest

    steps:
      - name: Descargar el repositorio
        uses: actions/checkout@v4

      - name: Configurar Python 3.12
        uses: actions/setup-python@v5
        with:
          python-version: "3.12"

      - name: Instalar PyInstaller
        run: |
          python -m pip install --upgrade pip
          pip install pyinstaller

      - name: Compilar zettak_monitor1.0.exe
        run: |
          pyinstaller --onefile --noconsole --uac-admin --name "zettak_monitor1.0" "zettak_monitor1.0.py"

      - name: Subir zettak_monitor1.0.exe como descarga
        uses: actions/upload-artifact@v4
        with:
          name: zettak_monitor1.0-windows-exe
          path: dist/zettak_monitor1.0.exe
          retention-days: 30
