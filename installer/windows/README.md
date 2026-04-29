# Instalación Windows

## Requisitos

- Python disponible en PATH
- Dependencias de runtime instaladas
- Dependencias de build:

```powershell
pip install -r requirements-build.txt
```

- Inno Setup 6 para generar el instalador:
  - `ISCC.exe` en PATH, o
  - instalado en `C:\Program Files (x86)\Inno Setup 6\ISCC.exe`

## Solo empaquetar el ejecutable

```powershell
powershell -ExecutionPolicy Bypass -File installer\windows\build_windows.ps1
```

Salida:

- `dist\Steam Recommender\`

## Generar instalador

```powershell
powershell -ExecutionPolicy Bypass -File installer\windows\build_installer.ps1
```

Salida:

- `release\SteamRecommender-Setup.exe`

## Desinstalador

El instalador se genera con Inno Setup, así que Windows crea automáticamente:

- entrada en `Agregar o quitar programas`
- desinstalador del programa
- acceso directo de `Desinstalar Steam Recommender` en el menú Inicio

## Datos de usuario

La app guarda datos del usuario fuera de la carpeta del programa, en:

- `%LOCALAPPDATA%\Steam Recommender\data`

Por diseño, el desinstalador elimina la app instalada, pero no borra automáticamente los datos del usuario.
