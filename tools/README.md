# Agrupar fotos por perro y subirlas

`happy_tails_photos.py` busca a los perros en las fotos de la SD de la cámara, junta las fotos que parecen del mismo perro y, cuando tú les pones nombre, las sube a Happy Tails. Si un perro no existe todavía, lo crea.

Funciona en dos pasos para que nada se suba sin que lo revises:

1. **scan**: detecta perros en cada foto y arma grupos. No sube nada.
2. **upload**: sube solo los grupos a los que les pusiste nombre.

## Instalar (una sola vez, en Windows)

1. Instala Python 3.12 desde python.org y marca **Add python.exe to PATH**.
2. Abre **PowerShell** en la carpeta del repo y corre:

```powershell
python -m venv .venv-fotos
.\.venv-fotos\Scripts\Activate.ps1
pip install -r tools\requirements.txt
```

Si PowerShell no deja activar el entorno, corre antes `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`.

La primera vez que escanees se bajan dos modelos (unos 100 MB): YOLOv8n para encontrar perros y DINOv2 small para compararlos. Después funciona sin internet, salvo para subir.

## 1. Escanear la SD

Mete la SD y fíjate qué letra tiene (por ejemplo `E:`). Luego:

```powershell
python tools\happy_tails_photos.py scan E:\DCIM --out C:\HappyTails\scan --url https://happy-tails-production-16af650f.up.railway.app
```

- `--url` es opcional. Con él, te pide la contraseña y compara cada grupo con los perros que ya están en la app para sugerir el nombre.
- Si se corta, vuelve a correrlo: sigue donde se quedó.
- Las fotos repetidas (exactamente iguales) se cuentan una vez.

Al terminar, en `C:\HappyTails\scan` quedan:

- `review.html`: ábrelo en el navegador. Cada grupo (G001, G002…) muestra sus fotos.
- `groups.csv`: ábrelo en Excel. Una fila por grupo.
- `photos.csv`: qué foto quedó en qué grupo.

## 2. Ponerle nombre a cada grupo

En `groups.csv`, en la columna **dog**, escribe el nombre del perro de cada grupo:

- Si el nombre ya existe en la app, las fotos se agregan a ese perro.
- Si no existe, se crea un perro nuevo con ese nombre.
- Varios grupos pueden llevar el mismo nombre si son el mismo perro.
- Deja la celda vacía o escribe `skip` para no subir ese grupo.
- La columna **section** es opcional y debe ser una sección que ya exista en la app.
- La columna **match** es solo una pista: el perro más parecido y qué tanto se parece (de 0 a 1).

Guarda el archivo como CSV.

## 3. Subir

```powershell
python tools\happy_tails_photos.py upload https://happy-tails-production-16af650f.up.railway.app --out C:\HappyTails\scan
```

Te pide la contraseña y sube foto por foto. Si lo vuelves a correr, no repite las que ya subió (lleva la cuenta en `uploaded.json`).

## Ajustes

- Si un mismo perro queda partido en varios grupos, escanea otra vez con `--threshold 0.45` (junta más).
- Si se mezclan perros distintos en un grupo, usa `--threshold 0.25` (separa más).
- Volver a escanear con otro `--threshold` es rápido: reutiliza lo que ya analizó.
- Si no encuentra perros que sí están, prueba `--confidence 0.2`.

## Qué tan confiable es

Compara qué tan parecidos se ven los perros, no reconoce su cara como un sistema de identidad. Separa bien perros que se ven distintos, pero puede juntar dos perros de la misma raza y color, o partir a un perro en dos grupos si cambia mucho la luz o la pose. Por eso siempre revisas los grupos antes de subir.
