# Automatización de Galerías por País

Scripts de automatización con [Playwright](https://playwright.dev/python/) para gestionar la carga, reconciliación y verificación de galerías fotográficas en un portal web, organizadas por país (LATAM + USA).

---

## Descripción de los scripts

### `reconciliargalpaises.py`

Carga y reconcilia galerías fotográficas desde directorios locales organizados por país hacia el portal de galerías.

**Funcionalidades principales:**
- Recorre las carpetas `eventos_latam/<pais>/` y `eventos_usa/` en busca de galerías nuevas o pendientes.
- Consulta el sitio WordPress de staging (dev7) para obtener el mapeo entre nombre de carpeta y nombre real de la galería, agrupado por país.
- Sube cada galería al país correspondiente en el portal.
- Resuelve el año de cada galería primero desde el nombre de la carpeta y luego vía SFTP.
- Genera archivos de log separados para subidas, renombrados, omisiones, errores y plan de ejecución.
- Soporta modo `SOLO_LISTAR = True` para revisar el plan antes de ejecutar cualquier cambio.

### `verificarycompletar.py`

Verifica que cada galería local esté completa en el portal y, si le faltan imágenes, las sube en lotes.

**Funcionalidades principales:**
- Compara el conteo de imágenes local vs. remoto para cada galería de cada país.
- Sube imágenes faltantes en lotes de hasta `LOTE_MAX` imágenes (estrategia contra límites del servidor).
- Maneja el caso de galerías con orden roto: puede eliminar y resubir desde cero, agregar solo faltantes o abortar.
- No modifica el sitio dev7; trabaja únicamente con el portal de galerías.
- Soporta lista blanca (`LISTA_BLANCA`) para procesar solo galerías específicas.

---

## Requisitos

- Python 3.9+
- [Playwright para Python](https://playwright.dev/python/docs/intro)
- [Paramiko](https://www.paramiko.org/) (para la conexión SFTP)
- [python-dotenv](https://pypi.org/project/python-dotenv/) (recomendado para cargar el `.env`)

```bash
pip install playwright paramiko python-dotenv
playwright install chromium
```

---

## Configuración

1. Copia el archivo de ejemplo y rellena tus valores:

   ```bash
   cp .env.example .env
   ```

2. Edita `.env` con las credenciales y rutas de tu entorno (ver comentarios en el archivo).

3. **Nunca subas `.env` a git** — ya está incluido en `.gitignore`.

---

## Uso

### Reconciliar galerías (carga inicial)

```bash
# 1. Primera corrida: revisar el plan sin hacer cambios
#    Cambia SOLO_LISTAR = True en el script
python reconciliargalpaises.py

# 2. Segunda corrida: ejecutar la carga real
#    Cambia SOLO_LISTAR = False
python reconciliargalpaises.py
```

> En la primera ejecución, el script abrirá el navegador y pedirá resolver el CAPTCHA de forma manual. Después reutiliza las cookies guardadas en `dev7_cookies.json`.

### Verificar y completar galerías

```bash
# 1. Revisar sin modificar (SOLO_LISTAR = True en el script)
python verificarycompletar.py

# 2. Completar las galerías con imágenes faltantes
python verificarycompletar.py
```

---

## Archivos generados

Ambos scripts generan archivos de log en el mismo directorio desde donde se ejecutan. Están en `.gitignore` y no se versionan.

| Archivo | Descripción |
|---|---|
| `mapeo_nombres_paises.json` | Caché del mapeo carpeta → nombre real (dev7) |
| `fechas_remotas_paises.json` | Caché de fechas SFTP por país |
| `dev7_cookies.json` | Cookies de sesión WordPress (compartido entre scripts) |
| `galerias_subidas_paises.log` | Galerías subidas exitosamente |
| `galerias_renombradas_paises.log` | Galerías renombradas en el portal |
| `galerias_validadas_paises.log` | Galerías verificadas sin cambios |
| `galerias_omitidas_paises.log` | Galerías omitidas (filtros, duplicados) |
| `galerias_sin_mapeo_paises.log` | Galerías sin mapeo en dev7 |
| `galerias_sin_anio_paises.log` | Galerías sin año resuelto |
| `errores_reconciliacion_paises.log` | Errores durante la ejecución |
| `plan_reconciliacion_paises.txt` | Plan generado en modo `SOLO_LISTAR` |
| `reporte_verificacion_paises.txt` | Reporte generado por el script de verificación |

---

## Variables de entorno

Todas las credenciales y rutas se leen desde el entorno (o desde `.env`). Consulta `.env.example` para la lista completa con descripción de cada variable.

| Variable | Descripción |
|---|---|
| `DEV7_URL` | URL base del sitio WordPress de staging |
| `DEV7_USUARIO` / `DEV7_CONTRASENA` | Credenciales WordPress |
| `BT_LOGIN_URL` / `BT_TABLA_URL` | URLs del portal de galerías |
| `BT_USUARIO` / `BT_CONTRASENA` | Credenciales del portal |
| `SFTP_HOST` / `SFTP_PORT` | Host y puerto SFTP |
| `SFTP_USER` / `SFTP_PASSWORD` | Credenciales SFTP |
| `SFTP_BASE_GALERIAS` | Ruta base remota de las galerías |
| `LOCAL_DIR_EVENTOS_LATAM` | Ruta local de la carpeta `eventos_latam` |
| `LOCAL_DIR_EVENTOS_USA` | Ruta local de la carpeta `eventos_usa` |

---

## Estructura de directorios local esperada

```
eventos_latam/
  argentina/
    <nombre_galeria>/
      data1/images/
  brasil/
    <nombre_galeria>/
      data1/images/
  ...

eventos_usa/
  <nombre_galeria>/
    data1/images/
```
