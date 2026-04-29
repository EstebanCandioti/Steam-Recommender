# Steam Recommender

Aplicacion local para analizar tu biblioteca de Steam y recomendar que jugar a continuacion.

La app descarga metadata de tus juegos, permite valorar y organizar la biblioteca, aprende de tus listas y descartes, y genera recomendaciones explicables basadas en tags, ratings, actividad reciente, Metacritic, subperfiles y progreso de logros.

## Estado actual

- Recomendaciones enfocadas exclusivamente en **Jugar a continuacion**.
- Modo "Para comprar" eliminado de la interfaz y del flujo principal.
- Biblioteca propia y biblioteca compartida con actualizacion incremental.
- Perfil de gustos con decay temporal, ratings, feedback implicito y logros.
- Subperfiles dinamicos persistidos para intereses como souls-like, horror, puzzle, roguelike, etc.
- Pantallas V2 para Listas, Estadisticas y Recomendaciones.
- Instalador Windows con Inno Setup.

## Funcionalidades principales

- Descarga tu biblioteca desde Steam usando Steam Web API.
- Enriquece cada juego con tags, generos, Metacritic, imagen, descripcion, precio y logros cuando estan disponibles.
- Permite agregar bibliotecas compartidas por SteamID64 o vanity URL.
- Muestra filtros por fuente, genero/tag, horas, Metacritic, juegos ocultos, gratuitos y Early Access.
- Permite valorar juegos de 1 a 5 estrellas y guardar comentarios.
- Permite organizar juegos en listas personalizadas.
- Genera recomendaciones para retomar juegos poco jugados.
- Explica por que se recomienda cada juego con desglose de afinidad, ratings, calidad, tendencia, perfil activo y subperfil.
- Guarda preferencias y filtros localmente.

## Como calcula recomendaciones

El recomendador combina varias senales:

- **Afinidad:** coincidencia ponderada entre tags del juego y tu perfil.
- **Ratings:** tags de juegos que valoraste bien o mal.
- **Calidad:** Metacritic o senales equivalentes cuando existen.
- **Tendencia:** juegos y tags que tocaste recientemente.
- **Perfil activo:** intencion elegida en la UI, como Equilibrado, Algo relajante, Sorprendeme o Alta calidad.
- **Subperfil:** cluster dinamico de gustos construido a partir de tus juegos, ratings y actividad.
- **Logros:** los juegos con mayor progreso de achievements amplifican suavemente los tags del perfil.

## Datos locales

Los datos del usuario se guardan localmente. En desarrollo se usa la carpeta `data/`; en la app instalada se usa:

```text
%LOCALAPPDATA%\Steam Recommender\data
```

El desinstalador elimina la aplicacion, pero no borra automaticamente los datos del usuario.

## Desarrollo

Requisitos:

- Python 3.11+
- Dependencias de runtime:

```powershell
pip install -r requirements.txt
```

Ejecutar en desarrollo:

```powershell
python main.py
```

Para empaquetar tambien hacen falta las dependencias de build:

```powershell
pip install -r requirements-build.txt
```

## Generar instalador Windows

Requiere Inno Setup 6 instalado.

```powershell
powershell -ExecutionPolicy Bypass -File .\installer\windows\build_installer.ps1
```

Salida esperada:

```text
release\SteamRecommender-Setup.exe
```

## Archivos importantes

- `main.py`: API local y conexion entre UI, fetchers y recomendador.
- `steam_fetcher.py`: obtencion de biblioteca, metadata y logros desde Steam.
- `recommender.py`: algoritmo de recomendacion, perfiles, subperfiles y scoring.
- `ui/index.html`: interfaz completa de la aplicacion.
- `app_paths.py`: rutas de datos para modo desarrollo y modo empaquetado.
- `installer/windows/`: scripts e Inno Setup para generar instalador.

## Privacidad

El proyecto no necesita servidor propio. Las credenciales y datos de biblioteca se guardan localmente. No subas `.env`, `config.json` ni archivos personales de `data/` a repositorios publicos.
