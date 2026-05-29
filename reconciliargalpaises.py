"""
reconciliar_galerias_paises.py
==============================
Adaptación de reconciliar_galerias_v2_8.py para cargar galerías de los
directorios `eventos_latam/<pais>/...` y `eventos_usa/...`.

DIFERENCIAS CLAVE con respecto al script original
─────────────────────────────────────────────────
1. Estructura local: las galerías ya NO están agrupadas por año en carpetas
   (2016/2017/...). Están agrupadas por país:
        eventos_latam/argentina/<nombre_galeria>/data1/images/
        eventos_latam/brasil/<nombre_galeria>/data1/images/
        ...
        eventos_usa/<nombre_galeria>/data1/images/

2. País destino: ya no es siempre "México". Cada galería se sube al país
   que corresponde a su carpeta padre. La etiqueta exacta del dropdown
   está en PAISES_CONFIG[pais_clave]["pais_bt"].

3. Mapeo dev7: ahora se hace POR PAÍS. Cada país tiene su propia página en
   dev7asume (p. ej. "Galería Argentina", "Galería Brasil"...). El script
   busca cada página por título (no requiere IDs hardcodeados) y extrae
   los <option> que apunten a /eventos_latam/<pais>/... o /eventos_usa/...
   El mapeo combinado de todos los países se cachea en mapeo_nombres_paises.json.

4. Resolución del año: igual que en las "galerías sueltas" del original.
   Primero del nombre, luego del SFTP. Los paths SFTP son:
        /home/media/asume/galerias/eventos_latam/<pais>/
        /home/media/asume/galerias/eventos_usa/

5. Filtrado por año: NO hay filtro por años. Se procesan TODAS las galerías
   detectadas. (En este batch no hay restricciones similares a 2016/2017/2018).

USO
───
    Primera corrida con SOLO_LISTAR = True para validar el plan.
    Segunda corrida con SOLO_LISTAR = False para ejecutar.

    El primer scrape de dev7asume pide CAPTCHA manual una vez (igual que el
    script original). Después reutiliza cookies.

ARCHIVOS GENERADOS (independientes de los del script original)
──────────────────────────────────────────────────────────────
    mapeo_nombres_paises.json
    fechas_remotas_paises.json
    dev7_cookies.json            (compartido con el script original)
    galerias_subidas_paises.log
    galerias_renombradas_paises.log
    galerias_validadas_paises.log
    galerias_omitidas_paises.log
    galerias_sin_mapeo_paises.log
    galerias_sin_anio_paises.log
    errores_reconciliacion_paises.log
    plan_reconciliacion_paises.txt
"""

import re
import json
import stat
import time
import unicodedata
from datetime import datetime
from pathlib import Path
from collections import defaultdict, OrderedDict
from playwright.sync_api import (
    sync_playwright,
    TimeoutError as PWTimeout,
    Page,
    BrowserContext,
)

# ════════════════════════════════════════════════════════════
# CONFIGURACIÓN
# ════════════════════════════════════════════════════════════

import os

# ════════════════════════════════════════════════════════════
# VARIABLES DE ENTORNO
# Carga credenciales y rutas desde el entorno o un archivo .env
# Copia .env.example a .env y rellena tus valores antes de ejecutar
# ════════════════════════════════════════════════════════════
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass  # python-dotenv opcional; las variables deben estar en el entorno

# ── dev7asume (sitio WordPress de staging) ───────────────────
DEV7_URL        = os.environ["DEV7_URL"]
DEV7_LOGIN_URL  = os.environ.get("DEV7_LOGIN_URL", DEV7_URL + "/wp-login.php")
DEV7_USUARIO    = os.environ["DEV7_USUARIO"]
DEV7_CONTRASENA = os.environ["DEV7_CONTRASENA"]

# ── Portal principal de galerías ─────────────────────────────
BT_LOGIN_URL  = os.environ["BT_LOGIN_URL"]
BT_TABLA_URL  = os.environ["BT_TABLA_URL"]
BT_USUARIO    = os.environ["BT_USUARIO"]
BT_CONTRASENA = os.environ["BT_CONTRASENA"]

# ── SFTP ─────────────────────────────────────────────────────
SFTP_HOST          = os.environ["SFTP_HOST"]
SFTP_PORT          = int(os.environ.get("SFTP_PORT", "22"))
SFTP_USER          = os.environ["SFTP_USER"]
SFTP_PASSWORD      = os.environ["SFTP_PASSWORD"]
SFTP_BASE_GALERIAS = os.environ.get("SFTP_BASE_GALERIAS", "/home/media/galerias")

# ── Carpetas locales raíz ────────────────────────────────────
# Las dos carpetas que contienen los nuevos lotes. Pueden coexistir en
# la misma corrida; el script las descubre y procesa en orden.
LOCAL_DIR_EVENTOS_LATAM = Path(os.environ["LOCAL_DIR_EVENTOS_LATAM"])
LOCAL_DIR_EVENTOS_USA   = Path(os.environ["LOCAL_DIR_EVENTOS_USA"])

# ── Configuración por país ───────────────────────────────────
# Cada entrada describe un país que el script debe procesar:
#   - carpeta_local: subcarpeta dentro de eventos_latam/ (o el path completo
#       para USA, que es plano).
#   - pais_bt: ETIQUETA EXACTA del <option> en el dropdown de país de bstelmex.
#       ⚠ Si bstelmex usa otra etiqueta (p. ej. "Estados Unidos" vs
#       "Estados Unidos de Norteamérica" vs "USA"), ajustar aquí.
#   - wp_titulo: título a buscar en el listado de páginas de dev7asume.
#       Si el script no lo encuentra, el país queda SIN MAPEO (las galerías
#       suben con nombre técnico). El script lo reporta claramente.
#   - sftp_subdir: ruta relativa a SFTP_BASE_GALERIAS donde están las
#       carpetas remotas de ese país (para resolver año vía SFTP).
#   - usa_estructura_plana: True solo para USA. Si True, la carpeta_local
#       contiene las galerías directamente (no subcarpetas de país).
PAISES_CONFIG = OrderedDict([
    # eventos_latam (estructura anidada por país)
    ("argentina", {
        "carpeta_local":  "argentina",
        "pais_bt":        "Argentina",
        "wp_titulo":      "Galería Argentina",
        "sftp_subdir":    "eventos_latam/argentina",
        "usa_estructura_plana": False,
    }),
    ("brasil", {
        "carpeta_local":  "brasil",
        "pais_bt":        "Brasil",
        "wp_titulo":      "Galería Brasil",
        "sftp_subdir":    "eventos_latam/brasil",
        "usa_estructura_plana": False,
    }),
    ("chile", {
        "carpeta_local":  "chile",
        "pais_bt":        "Chile",
        # ⚠ En dev7asume esta página se llama "Galeria Chile" SIN tilde
        # (verificable en el listado de páginas). Por eso el wp_titulo
        # difiere del resto.
        "wp_titulo":      "Galeria Chile",
        "sftp_subdir":    "eventos_latam/chile",
        "usa_estructura_plana": False,
    }),
    ("colombia", {
        "carpeta_local":  "colombia",
        "pais_bt":        "Colombia",
        "wp_titulo":      "Galería Colombia",
        "sftp_subdir":    "eventos_latam/colombia",
        "usa_estructura_plana": False,
    }),
    ("costa_rica", {
        "carpeta_local":  "costa_rica",
        "pais_bt":        "Costa Rica",
        "wp_titulo":      "Galería Costa Rica",   # ajustar si en WP se llama distinto
        "sftp_subdir":    "eventos_latam/costa_rica",
        "usa_estructura_plana": False,
    }),
    ("ecuador", {
        "carpeta_local":  "ecuador",
        "pais_bt":        "Ecuador",
        "wp_titulo":      "Galería Ecuador",
        "sftp_subdir":    "eventos_latam/ecuador",
        "usa_estructura_plana": False,
    }),
    ("guatemala", {
        "carpeta_local":  "guatemala",
        "pais_bt":        "Guatemala",
        "wp_titulo":      "Galería Guatemala",
        "sftp_subdir":    "eventos_latam/guatemala",
        "usa_estructura_plana": False,
    }),
    ("honduras", {
        "carpeta_local":  "honduras",
        "pais_bt":        "Honduras",
        "wp_titulo":      "Galería Honduras",
        "sftp_subdir":    "eventos_latam/honduras",
        "usa_estructura_plana": False,
    }),
    ("nicaragua", {
        "carpeta_local":  "nicaragua",
        "pais_bt":        "Nicaragua",
        "wp_titulo":      "Galería Nicaragua",
        "sftp_subdir":    "eventos_latam/nicaragua",
        "usa_estructura_plana": False,
    }),
    ("panama", {
        "carpeta_local":  "panama",
        "pais_bt":        "Panamá",
        "wp_titulo":      "Galería Panamá",       # ajustar si en WP se llama distinto
        "sftp_subdir":    "eventos_latam/panama",
        "usa_estructura_plana": False,
    }),
    ("paraguay", {
        "carpeta_local":  "paraguay",
        "pais_bt":        "Paraguay",
        "wp_titulo":      "Galería Paraguay",
        "sftp_subdir":    "eventos_latam/paraguay",
        "usa_estructura_plana": False,
    }),
    ("peru", {
        "carpeta_local":  "peru",
        "pais_bt":        "Perú",
        "wp_titulo":      "Galería Perú",
        "sftp_subdir":    "eventos_latam/peru",
        "usa_estructura_plana": False,
    }),
    ("republica_dominicana", {
        "carpeta_local":  "republica_dominicana",
        "pais_bt":        "República Dominicana",
        "wp_titulo":      "Galería República Dominicana",
        "sftp_subdir":    "eventos_latam/republica_dominicana",
        "usa_estructura_plana": False,
    }),
    ("salvador", {
        "carpeta_local":  "salvador",
        # En WP la página se llama "El Salvador". En bstelmex normalmente
        # también es "El Salvador" (verificar el dropdown).
        "pais_bt":        "El Salvador",
        "wp_titulo":      "Galería El Salvador",
        "sftp_subdir":    "eventos_latam/salvador",
        "usa_estructura_plana": False,
    }),
    ("uruguay", {
        "carpeta_local":  "uruguay",
        "pais_bt":        "Uruguay",
        "wp_titulo":      "Galería Uruguay",
        "sftp_subdir":    "eventos_latam/uruguay",
        "usa_estructura_plana": False,
    }),
    # eventos_usa (estructura plana — toda la carpeta es de un solo país)
    ("usa", {
        "carpeta_local":  "",   # vacío: la carpeta raíz es directamente LOCAL_DIR_EVENTOS_USA
        # ⚠ Verificar la etiqueta exacta en el dropdown de bstelmex.
        # Las opciones comunes son "Estados Unidos", "Estados Unidos de
        # Norteamérica" o "USA". Si la primera corrida falla por país,
        # ajustar aquí.
        "pais_bt":        "Estados Unidos",
        "wp_titulo":      "Galería Estados Unidos de Norteamérica",
        "sftp_subdir":    "eventos_usa",
        "usa_estructura_plana": True,
    }),
])

# Si se quiere procesar solo un subconjunto de países en una corrida, pon
# aquí sus claves (e.g. {"argentina", "brasil"}). None = todos.
PAISES_A_PROCESAR = None

PATRON_IGNORAR_CARPETA = re.compile(r"_borrar\d*$", re.IGNORECASE)

# ── Control general ──────────────────────────────────────────
MODO_PRUEBA           = False   # True  -> navegador visible + 1 galería por tipo de acción
SOLO_LISTAR           = False    # True  -> imprime plan y NO modifica nada (RECOMENDADO 1ª corrida)
FORZAR_RECARGA_MAPEO  = False   # True  -> ignora caché del mapeo
FORZAR_RECARGA_FECHAS = False   # True  -> reconecta al SFTP aunque exista la caché
USAR_MAPEO_DEV7       = True    # True  -> consulta dev7asume para mapear carpeta→nombre real

# ── Límite total por país (modo piloto) ──────────────────────
# Formato: {pais_clave: cuántas galerías subir como máximo de ese país}.
# Aplicación: igual que LIMITES_POR_AÑO en el original; los excedentes
# se loguean en galerias_diferidas_paises.log y NO se suben.
# Dict vacío {} = sin límites (procesa todo).
LIMITES_POR_PAIS = {}

PAUSA_ENTRE_ACCIONES   = 3
ESPERA_TRAS_GUARDAR    = 3
TIMEOUT_NUEVO_INPUT    = 20000
TIMEOUT_GUARDAR_SUBIDA = 300000  # 5 min para procesar la subida en servidor

# ── Archivos persistentes ────────────────────────────────────
_DIR = Path(__file__).parent
CACHE_MAPEO     = _DIR / "mapeo_nombres_paises.json"
CACHE_FECHAS    = _DIR / "fechas_remotas_paises.json"
COOKIES_DEV7    = _DIR / "dev7_cookies.json"
LOG_SUBIDAS     = _DIR / "galerias_subidas_paises.log"
LOG_RENOMBRADAS = _DIR / "galerias_renombradas_paises.log"
LOG_VALIDADAS   = _DIR / "galerias_validadas_paises.log"
LOG_OMITIDAS    = _DIR / "galerias_omitidas_paises.log"
LOG_SIN_MAPEO   = _DIR / "galerias_sin_mapeo_paises.log"
LOG_SIN_AÑO     = _DIR / "galerias_sin_anio_paises.log"
LOG_DIFERIDAS   = _DIR / "galerias_diferidas_paises.log"
LOG_ERRORES     = _DIR / "errores_reconciliacion_paises.log"
PLAN_TXT        = _DIR / "plan_reconciliacion_paises.txt"


# ════════════════════════════════════════════════════════════
# UTILIDADES BÁSICAS
# ════════════════════════════════════════════════════════════

def log(msg: str = ""):
    if msg:
        print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)
    else:
        print(flush=True)


def normaliza(s: str) -> str:
    """Normaliza barras y espacios. No toca tildes ni mayúsculas."""
    return s.replace("\\", "/").strip("/").strip()


def normaliza_titulo(s: str) -> str:
    """Para comparar títulos de páginas WP: minúsculas, sin tildes,
    espacios colapsados, sin la m-dash inicial del WP."""
    if s is None:
        return ""
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = s.lower().strip()
    # Quitar guiones iniciales (— Galería Argentina  →  galeria argentina)
    s = re.sub(r"^[\u2014\u2013\-\s]+", "", s)
    s = re.sub(r"\s+", " ", s)
    return s


def listar_imagenes(images_dir: Path):
    extensiones = {".jpg", ".jpeg", ".png", ".gif", ".webp"}
    return sorted(
        p for p in images_dir.iterdir()
        if p.is_file() and p.suffix.lower() in extensiones
    )


def _ts() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _append_log(path: Path, encabezado: str, linea: str):
    try:
        nuevo = not path.exists()
        with path.open("a", encoding="utf-8") as f:
            if nuevo:
                f.write(encabezado)
            f.write(linea + "\n")
    except Exception as e:
        log(f"  ⚠ No pude escribir en {path.name}: {e}")


def registrar_subida(rel_path, nombre, pais_clave, n_imgs):
    _append_log(
        LOG_SUBIDAS,
        "# Log de galerías subidas con éxito (eventos_latam / eventos_usa)\n"
        "# Formato: TIMESTAMP | PAIS_CLAVE | RUTA_RELATIVA | NOMBRE | N_IMAGENES\n",
        f"{_ts()} | {pais_clave} | {normaliza(str(rel_path))} | {nombre} | {n_imgs}",
    )


def registrar_renombrada(carpeta: str, nombre_nuevo: str, pais_clave: str):
    _append_log(
        LOG_RENOMBRADAS,
        "# Log de galerías renombradas (eventos_latam / eventos_usa)\n"
        "# Formato: PAIS_CLAVE | CARPETA | NOMBRE_NUEVO | TIMESTAMP\n",
        f"{pais_clave} | {carpeta} | {nombre_nuevo} | {_ts()}",
    )


def registrar_validada(carpeta: str, nombre_en_bt: str, pais_clave: str):
    _append_log(
        LOG_VALIDADAS,
        "# Galerías que ya estaban correctas en bstelmex\n"
        "# Formato: PAIS_CLAVE | CARPETA | NOMBRE_EN_BSTELMEX | TIMESTAMP\n",
        f"{pais_clave} | {carpeta} | {nombre_en_bt} | {_ts()}",
    )


def registrar_omitida(carpeta: str, razon: str, pais_clave: str):
    _append_log(
        LOG_OMITIDAS,
        "# Galerías sin acción (existen en bstelmex con nombre técnico y no hay mapeo)\n"
        "# Formato: PAIS_CLAVE | CARPETA | RAZON | TIMESTAMP\n",
        f"{pais_clave} | {carpeta} | {razon} | {_ts()}",
    )


def registrar_sin_mapeo(rel_path, nombre, pais_clave: str):
    _append_log(
        LOG_SIN_MAPEO,
        "# Galerías subidas que NO tienen mapeo en DEV7\n"
        "# Formato: TIMESTAMP | PAIS_CLAVE | RUTA_RELATIVA | NOMBRE_TECNICO\n",
        f"{_ts()} | {pais_clave} | {normaliza(str(rel_path))} | {nombre}",
    )


def registrar_sin_año(nombre: str, motivo: str, pais_clave: str):
    _append_log(
        LOG_SIN_AÑO,
        "# Galerías cuyo año no pudo resolverse (ni del nombre ni del SFTP)\n"
        "# Formato: TIMESTAMP | PAIS_CLAVE | NOMBRE | MOTIVO\n",
        f"{_ts()} | {pais_clave} | {nombre} | {motivo}",
    )


def registrar_diferida(nombre: str, año: int, pais_clave: str, motivo: str):
    _append_log(
        LOG_DIFERIDAS,
        "# Galerías que NO se procesaron por LIMITES_POR_PAIS.\n"
        "# Formato: TIMESTAMP | PAIS_CLAVE | AÑO | NOMBRE | MOTIVO\n",
        f"{_ts()} | {pais_clave} | {año} | {nombre} | {motivo}",
    )


def registrar_error(contexto: str, mensaje: str):
    _append_log(
        LOG_ERRORES,
        "# Errores durante reconciliación\n"
        "# Formato: TIMESTAMP | CONTEXTO | MENSAJE\n",
        f"{_ts()} | {contexto} | {mensaje[:500]}",
    )


# ════════════════════════════════════════════════════════════
# DEV7ASUME - sesión + búsqueda automática de página por título
# ════════════════════════════════════════════════════════════

def guardar_cookies_dev7(context: BrowserContext):
    try:
        cookies = context.cookies()
        COOKIES_DEV7.write_text(
            json.dumps(cookies, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        log(f"  💾 Cookies guardadas → {COOKIES_DEV7.name} ({len(cookies)} cookies)")
    except Exception as e:
        log(f"  ⚠ No se pudieron guardar cookies: {e}")


def cargar_cookies_dev7(context: BrowserContext) -> bool:
    if not COOKIES_DEV7.exists():
        return False
    try:
        cookies = json.loads(COOKIES_DEV7.read_text(encoding="utf-8"))
        context.add_cookies(cookies)
        log(f"  📂 Cookies cargadas ({len(cookies)} cookies)")
        return True
    except Exception as e:
        log(f"  ⚠ No se pudieron cargar cookies: {e}")
        return False


def esta_logueado_dev7(page: Page) -> bool:
    try:
        page.goto(f"{DEV7_URL}/wp-admin/", wait_until="domcontentloaded", timeout=25000)
        page.wait_for_load_state("networkidle", timeout=15000)
        return "wp-login" not in page.url and "wp-admin" in page.url
    except Exception:
        return False


def login_dev7_con_captcha_manual(page: Page, context: BrowserContext) -> bool:
    sep = "═" * 65
    print(f"\n{sep}")
    print("  ⚠  CAPTCHA — SE REQUIERE ACCIÓN MANUAL")
    print(sep)
    print("  En la ventana del SCRIPT (Chromium) que se acaba de abrir:")
    print("    1. Lee el código CAPTCHA.")
    print("    2. Escríbelo en el campo 'CAPTCHA Code'.")
    print("    3. Haz clic en 'Acceder'.")
    print("  Cuando veas el panel de WordPress, vuelve a esta consola")
    print("  y presiona ENTER para continuar.")
    print(f"{sep}\n")

    try:
        page.goto(DEV7_LOGIN_URL, wait_until="domcontentloaded", timeout=30000)
    except Exception as e:
        log(f"  ⚠ No se pudo abrir el login: {e}")
        return False

    try:
        page.fill("input#user_login", DEV7_USUARIO)
        page.fill("input#user_pass",  DEV7_CONTRASENA)
        log("  ✓ Usuario y contraseña completados automáticamente.")
    except Exception as e:
        log(f"  ⚠ No pude rellenar credenciales: {e}")

    input("  >>> Presiona ENTER aquí tras haber iniciado sesión en el navegador del script: ")

    try:
        if "wp-login" in page.url:
            log("  ⚠ Aún en página de login. Verifica el 'Acceder'.")
            input("  >>> Si ya entraste, ENTER otra vez. Si no, Ctrl+C: ")
    except Exception:
        pass

    guardar_cookies_dev7(context)

    if esta_logueado_dev7(page):
        log("  ✓ Sesión confirmada.")
        return True
    log("  ⚠ No se pudo confirmar sesión; se intentará continuar.")
    return True


def asegurar_sesion_dev7(page: Page, context: BrowserContext) -> bool:
    log("── Asegurando sesión en DEV7 ──")
    if cargar_cookies_dev7(context):
        if esta_logueado_dev7(page):
            log("  ✓ Sesión activa (cookies reutilizadas, sin CAPTCHA)")
            return True
        log("  ⚠ Cookies expiradas — login manual nuevo")
        context.clear_cookies()
        COOKIES_DEV7.unlink(missing_ok=True)
    else:
        log("  ℹ No hay cookies guardadas — primer login manual")
    return login_dev7_con_captcha_manual(page, context)


def buscar_page_id_por_titulo(page: Page, titulo_buscar: str) -> int:
    """
    Busca una página en wp-admin/edit.php?post_type=page por título.
    Compara con normaliza_titulo() para tolerar tildes/espacios/m-dashes.
    Devuelve el post_id como int, o None si no se encuentra.

    El listado del admin tiene URLs tipo:
       {DEV7_URL}/wp-admin/post.php?post=<PAGE_ID>&action=edit
    Recorremos los anchors de los títulos y elegimos el primero cuyo
    texto normalizado coincida.
    """
    objetivo_norm = normaliza_titulo(titulo_buscar)
    log(f"  🔎 Buscando página WP con título: «{titulo_buscar}»")

    try:
        # WP soporta búsqueda por nombre con ?s=...
        # Usamos las primeras palabras significativas (sin "Galería")
        q = titulo_buscar.replace("Galería", "").replace("Galeria", "").strip()
        if not q:
            q = titulo_buscar
        url = f"{DEV7_URL}/wp-admin/edit.php?post_type=page&s={q}"
        page.goto(url, wait_until="domcontentloaded", timeout=30000)
        page.wait_for_load_state("networkidle", timeout=15000)
    except Exception as e:
        log(f"     ⚠ No pude cargar el listado: {e}")
        return None

    # Extraer pares (titulo, post_id) de la tabla
    try:
        candidatos = page.evaluate(
            """() => {
                const out = [];
                const links = document.querySelectorAll(
                    "table.wp-list-table a.row-title, "
                    + "table.wp-list-table strong a, "
                    + "table.wp-list-table td.title a[href*='post.php']"
                );
                for (const a of links) {
                    const href = a.getAttribute('href') || '';
                    const m = href.match(/[?&]post=(\\d+)/);
                    if (m) {
                        out.push({ titulo: (a.textContent || '').trim(), id: parseInt(m[1], 10) });
                    }
                }
                return out;
            }"""
        )
    except Exception as e:
        log(f"     ⚠ Error extrayendo links: {e}")
        return None

    if not candidatos:
        log("     ⚠ Sin resultados en la búsqueda.")
        return None

    # Match exacto primero
    for c in candidatos:
        if normaliza_titulo(c["titulo"]) == objetivo_norm:
            log(f"     ✓ Página encontrada: «{c['titulo']}» → ID {c['id']}")
            return c["id"]

    # Match parcial (contiene): útil si WP añade prefijos/sufijos
    for c in candidatos:
        if objetivo_norm in normaliza_titulo(c["titulo"]):
            log(f"     ✓ Página por coincidencia parcial: «{c['titulo']}» → ID {c['id']}")
            return c["id"]

    log(f"     ⚠ Ninguno de los {len(candidatos)} resultados coincide:")
    for c in candidatos[:5]:
        log(f"        • «{c['titulo']}» (ID {c['id']})")
    return None


# ════════════════════════════════════════════════════════════
# MAPEO DEV7 — extracción de <option> por país
# ════════════════════════════════════════════════════════════

def _construir_regex_pais(pais_clave: str, sftp_subdir: str):
    """
    Construye un regex que capture <option value="...{sftp_subdir}/...{carpeta}/...">{nombre}</option>.

    Para eventos_latam:  /eventos_latam/<pais>/<carpeta>/  (con o sin año intermedio)
    Para eventos_usa:    /eventos_usa/<carpeta>/           (con o sin año intermedio)

    El año intermedio es opcional para tolerar ambas variantes.
    Captura el último segmento como nombre de carpeta (clave del mapeo).
    """
    # sftp_subdir ya es algo como "eventos_latam/argentina" o "eventos_usa".
    # Lo escapamos por si tuviera caracteres especiales.
    subdir_esc = re.escape(sftp_subdir)
    patron = (
        rf'value="[^"]*?/{subdir_esc}/'
        r'(?:\d{4}/)?'                # año opcional intermedio
        r'([^"/]+?)'                  # nombre de la carpeta de la galería
        r'/?"\s*>\s*([^<]+?)\s*</option>'
    )
    return re.compile(patron, re.IGNORECASE)


def _extraer_de_html_pais(html: str, pais_clave: str, sftp_subdir: str) -> dict:
    """Devuelve {nombre_carpeta: nombre_real} extraído del HTML de la página
    WP de un país específico."""
    rex = _construir_regex_pais(pais_clave, sftp_subdir)
    mapeo = {}
    for m in rex.finditer(html):
        carpeta = m.group(1).strip().rstrip("/")
        nombre  = m.group(2).strip()
        if carpeta and nombre and "selecciona" not in nombre.lower():
            if carpeta not in mapeo:
                mapeo[carpeta] = nombre
    return mapeo


def scrape_mapeo_pais(page: Page, pais_clave: str, cfg: dict) -> dict:
    """Scrapea el mapeo de un país. Devuelve {} si no se pudo."""
    titulo = cfg["wp_titulo"]
    log(f"\n  → País '{pais_clave}': buscando página «{titulo}» en dev7asume…")

    page_id = buscar_page_id_por_titulo(page, titulo)
    if page_id is None:
        log(f"     ❌ No encontré la página de {pais_clave}; las galerías se subirán SIN mapeo.")
        return {}

    edit_url = f"{DEV7_URL}/wp-admin/post.php?post={page_id}&action=edit"
    try:
        page.goto(edit_url, wait_until="domcontentloaded", timeout=40000)
        page.wait_for_load_state("networkidle", timeout=30000)
    except Exception as e:
        log(f"     ⚠ No pude abrir el editor (post={page_id}): {e}")
        return {}

    if "wp-login" in page.url:
        log("     ⚠ Sesión caducó durante el scraping")
        return {}

    # Cambiar a vista HTML si está disponible
    for sel in ["#content-html", "a[id*='html']", "button[id*='html']"]:
        try:
            btn = page.locator(sel)
            if btn.count() and btn.first.is_visible():
                btn.first.click()
                time.sleep(1.0)
                break
        except Exception:
            pass

    html_content = ""
    for sel in ["textarea#content", "textarea[name='content']"]:
        try:
            ta = page.locator(sel)
            if ta.count():
                html_content = ta.first.input_value(timeout=5000)
                if html_content:
                    break
        except Exception:
            pass

    if not html_content:
        html_content = page.content()

    mapeo = _extraer_de_html_pais(html_content, pais_clave, cfg["sftp_subdir"])

    # Fallback: página publicada
    if len(mapeo) < 3:
        log("     ⚠ Pocos resultados desde el admin; intentando página publicada…")
        try:
            page.goto(
                f"{DEV7_URL}/?page_id={page_id}",
                wait_until="domcontentloaded",
                timeout=30000,
            )
            html2 = page.content()
            mapeo2 = _extraer_de_html_pais(html2, pais_clave, cfg["sftp_subdir"])
            if len(mapeo2) > len(mapeo):
                log(f"     ✓ Fallback OK: {len(mapeo2)} entradas desde página publicada")
                mapeo = mapeo2
        except Exception as e:
            log(f"     ⚠ Falló fallback: {e}")

    log(f"     ✓ {len(mapeo)} entradas extraídas para {pais_clave}")
    return mapeo


def obtener_mapeo_global(page: Page, context: BrowserContext, paises_a_procesar: list) -> dict:
    """
    Devuelve {pais_clave: {nombre_carpeta: nombre_real}}.
    Usa caché compartida (mapeo_nombres_paises.json) por país.
    """
    if not FORZAR_RECARGA_MAPEO and CACHE_MAPEO.exists():
        log(f"📋 Usando caché de mapeo ({CACHE_MAPEO.name}).")
        log("   Para recargar: borra el archivo o pon FORZAR_RECARGA_MAPEO = True.")
        try:
            return json.loads(CACHE_MAPEO.read_text(encoding="utf-8"))
        except Exception as e:
            log(f"  ⚠ Caché corrupta, recargando: {e}")

    log("── Fase 1: extrayendo mapeo desde DEV7 (por país) ──")
    if not asegurar_sesion_dev7(page, context):
        log("  ❌ No se pudo iniciar sesión en DEV7")
        return {}

    mapeo_global = {}
    for pais_clave in paises_a_procesar:
        cfg = PAISES_CONFIG[pais_clave]
        try:
            mapeo_global[pais_clave] = scrape_mapeo_pais(page, pais_clave, cfg)
        except Exception as e:
            log(f"  ⚠ Error scrapeando {pais_clave}: {type(e).__name__}: {e}")
            mapeo_global[pais_clave] = {}

    if mapeo_global:
        try:
            CACHE_MAPEO.write_text(
                json.dumps(mapeo_global, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            log(f"  💾 Mapeo guardado en {CACHE_MAPEO.name}")
        except Exception as e:
            log(f"  ⚠ No pude escribir caché: {e}")
    return mapeo_global


# ════════════════════════════════════════════════════════════
# BIENESTARTELMEX — login, tabla, lectura
# (calcado del script original; aquí cambia muy poco)
# ════════════════════════════════════════════════════════════

def login_bienestartelmex(page: Page):
    log("── Login en portal de galerías ──")
    page.goto(BT_LOGIN_URL, wait_until="domcontentloaded", timeout=30000)
    page.get_by_label("Usuario").fill(BT_USUARIO)
    page.get_by_label("Contraseña").fill(BT_CONTRASENA)
    page.get_by_role("button", name="Entrar").click()
    page.wait_for_load_state("networkidle", timeout=30000)
    log("  ✓ Login OK")


def _mostrar_todas_las_filas(page: Page):
    sels = [
        "select[name$='_length']",
        "select[name*='_length']",
        "select[id$='_length']",
        ".dataTables_length select",
    ]
    for sel in sels:
        for val in ["-1", "100", "200"]:
            try:
                page.select_option(sel, value=val, timeout=2000)
                time.sleep(2)
                log(f"  DataTable: '{sel}' -> '{val}'")
                return
            except Exception:
                pass

    try:
        js = """() => {
            const s = document.querySelector(
                '.dataTables_length select, select[name$=_length]');
            if (!s) return 'no-select';
            for (const v of ['-1','100','200']) {
                const o = [...s.options].find(o => o.value === v);
                if (o) {
                    s.value = v;
                    s.dispatchEvent(new Event('change', {bubbles:true}));
                    return v;
                }
            }
            return 'no-option';
        }"""
        res = page.evaluate(js)
        if res not in ("no-select", "no-option"):
            time.sleep(2)
            log(f"  DataTable via JS -> '{res}'")
            return
    except Exception:
        pass
    log("  DataTable: sin control de longitud, se usará paginación automática")


def ir_a_tabla(page: Page, reintentos: int = 3):
    last_err = None
    for intento in range(1, reintentos + 1):
        try:
            page.goto(BT_TABLA_URL, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_selector("table.dataTable tbody tr", timeout=20000)
            _mostrar_todas_las_filas(page)
            return
        except Exception as e:
            last_err = e
            log(f"    ⟲ Intento {intento}/{reintentos} de navegar a tabla falló: {type(e).__name__}")
            time.sleep(2 * intento)
    raise last_err


def _limpiar_busqueda(page: Page):
    for sel in [
        ".dataTables_filter input[type='search']",
        ".dataTables_filter input",
        "input[type='search']",
    ]:
        try:
            inp = page.locator(sel).first
            if inp.count() and inp.is_visible():
                inp.fill("")
                time.sleep(0.8)
                return
        except Exception:
            pass


def leer_todas_las_filas(page: Page) -> list:
    """
    Lee TODAS las filas del DataTable. No filtra por años (procesamos todos
    los que aparezcan en eventos_latam / eventos_usa).
    Devuelve [{nombre_actual, año, edit_id}, ...].
    """
    _limpiar_busqueda(page)
    galerias = []
    pagina = 0
    while True:
        page.wait_for_selector("table.dataTable tbody tr", timeout=15000)
        filas = page.locator("table.dataTable tbody tr").all()
        for fila in filas:
            celdas = fila.locator("td").all()
            if len(celdas) < 7:
                continue
            try:
                nombre_actual = celdas[2].inner_text().strip()
                año_raw       = celdas[5].inner_text().strip()
                if not año_raw.isdigit():
                    continue
                año = int(año_raw)

                onclick = None
                for loc in [
                    fila.locator("img[onclick*='editaGaleria']"),
                    fila.locator("img[title*='ditar']"),
                    fila.locator("img[src*='editar']"),
                ]:
                    try:
                        if loc.count():
                            onclick = loc.first.get_attribute("onclick")
                            if onclick:
                                break
                    except Exception:
                        pass
                m = re.search(r"editaGaleria\(\s*'([^']+)'\s*\)", onclick or "")
                edit_id = m.group(1) if m else None

                if edit_id and nombre_actual:
                    galerias.append({
                        "nombre_actual": nombre_actual,
                        "año":           año,
                        "edit_id":       edit_id,
                    })
            except Exception as ex:
                log(f"  ⚠ Error leyendo fila: {ex}")

        try:
            next_btn = page.locator("a.paginate_button.next:not(.disabled)")
            if next_btn.count() and next_btn.first.is_visible():
                next_btn.first.click()
                time.sleep(1.5)
                pagina += 1
                if pagina > 200:
                    break
            else:
                break
        except Exception:
            break

    return galerias


def construir_indice_bstelmex(filas: list):
    """
    Construye {nombre_exacto: [galerias...]} y devuelve también duplicados.
    """
    indice = defaultdict(list)
    for g in filas:
        indice[g["nombre_actual"]].append(g)
    duplicados = {n: gs for n, gs in indice.items() if len(gs) > 1}
    return dict(indice), duplicados


def buscar_en_tabla(page: Page, query: str) -> list:
    """Usa el filtro del DataTable para encontrar una galería tras subirla."""
    selector_input = None
    for sel in [
        ".dataTables_filter input[type='search']",
        ".dataTables_filter input",
        "input[type='search']",
    ]:
        try:
            inp = page.locator(sel).first
            if inp.count() and inp.is_visible():
                selector_input = inp
                break
        except Exception:
            pass

    if selector_input is None:
        return []

    try:
        selector_input.fill("")
        time.sleep(0.4)
        selector_input.fill(query)
        time.sleep(1.5)
    except Exception as e:
        log(f"    ⚠ No pude llenar campo de búsqueda: {e}")
        return []

    resultados = []
    try:
        filas = page.locator("table.dataTable tbody tr").all()
        for fila in filas:
            celdas = fila.locator("td").all()
            if len(celdas) < 7:
                continue
            try:
                nombre_actual = celdas[2].inner_text().strip()
                año_raw       = celdas[5].inner_text().strip()
                if not año_raw.isdigit():
                    continue
                onclick = None
                for loc in [
                    fila.locator("img[onclick*='editaGaleria']"),
                    fila.locator("img[title*='ditar']"),
                ]:
                    try:
                        if loc.count():
                            onclick = loc.first.get_attribute("onclick")
                            if onclick:
                                break
                    except Exception:
                        pass
                m = re.search(r"editaGaleria\(\s*'([^']+)'\s*\)", onclick or "")
                if m and nombre_actual:
                    resultados.append({
                        "nombre_actual": nombre_actual,
                        "año":           int(año_raw),
                        "edit_id":       m.group(1),
                    })
            except Exception:
                pass
    finally:
        try:
            selector_input.fill("")
            time.sleep(0.4)
        except Exception:
            pass

    return resultados


# ════════════════════════════════════════════════════════════
# RENOMBRADO Y SUBIDA EN BIENESTARTELMEX
# ════════════════════════════════════════════════════════════

_SELS_INPUT_NOMBRE = [
    "input[name='nombre']",
    "input#nombre",
    "#formEditar input[type='text']",
    "#modalEditar input[type='text']",
    ".modal-body input[type='text']",
    "form input[name='nombre']",
]
_SELS_GUARDAR = [
    "button#btnGuardar",
    "button[type='submit']",
    "input[type='submit']",
    "button:has-text('Guardar')",
    "input[value='Guardar']",
    "a:has-text('Guardar')",
]


def _encontrar_input_nombre(page: Page, timeout_ms: int = 10000):
    por_sel = max(timeout_ms // len(_SELS_INPUT_NOMBRE), 600)
    for sel in _SELS_INPUT_NOMBRE:
        try:
            page.wait_for_selector(sel, timeout=por_sel, state="visible")
            inp = page.locator(sel).first
            if inp.is_visible():
                return inp
        except PWTimeout:
            pass
    return None


def _click_guardar_edicion(page: Page) -> bool:
    for sel in _SELS_GUARDAR:
        try:
            btn = page.locator(sel).first
            if btn.is_visible(timeout=3000):
                page.once("dialog", lambda d: d.accept())
                btn.click(timeout=5000)
                try:
                    page.wait_for_load_state("networkidle", timeout=20000)
                except PWTimeout:
                    pass
                time.sleep(1.5)
                return True
        except Exception:
            pass
    log("    ⚠ No encontré botón Guardar")
    return False


def _abrir_editor_galeria(page: Page, edit_id: str) -> bool:
    try:
        xpath = f"//img[contains(@onclick, \"{edit_id}\")]"
        lapiz = page.locator(xpath).first
        if lapiz.count():
            lapiz.scroll_into_view_if_needed(timeout=3000)
            lapiz.click(force=True, timeout=5000)
            return True
    except Exception:
        pass

    try:
        found = page.evaluate(
            """(eid) => {
                const imgs = document.querySelectorAll('img[onclick]');
                for (const img of imgs) {
                    if (img.getAttribute('onclick').includes(eid)) {
                        img.click();
                        return true;
                    }
                }
                return false;
            }""",
            edit_id,
        )
        if found:
            return True
    except Exception:
        pass

    log(f"    ⚠ No encontré ícono por DOM; llamando editaGaleria('{edit_id}') por JS…")
    try:
        page.evaluate(f"editaGaleria('{edit_id}')")
        return True
    except Exception as e:
        log(f"    ⚠ JS directo también falló: {e}")
        return False


def renombrar_galeria(page: Page, edit_id: str, nuevo_nombre: str) -> bool:
    if not _abrir_editor_galeria(page, edit_id):
        return False
    time.sleep(1.8)
    inp = _encontrar_input_nombre(page, timeout_ms=10000)
    if inp is None:
        log("    ⚠ No encontré campo 'nombre' en formulario de edición")
        return False
    inp.click(click_count=3)
    inp.fill(nuevo_nombre)
    log(f"    ✏️  Nombre escrito: «{nuevo_nombre}»")
    return _click_guardar_edicion(page)


def ir_a_carga_galerias(page: Page, reintentos: int = 3):
    last_err = None
    for intento in range(1, reintentos + 1):
        try:
            page.goto(BT_TABLA_URL, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_selector("select#pagina", timeout=15000)
            return
        except Exception as e:
            last_err = e
            log(f"    ⟲ Intento {intento}/{reintentos} navegar a carga: {type(e).__name__}")
            time.sleep(2 * intento)
    raise last_err


def click_boton_mas(page: Page, idx_esperado: int):
    n = idx_esperado - 1
    boton_id = f"img#addfm{n}"
    boton = page.locator(boton_id)
    selector_count = f"document.querySelectorAll(\"input[type='file']\").length >= {idx_esperado}"

    try:
        boton.scroll_into_view_if_needed(timeout=3000)
    except Exception:
        pass
    try:
        boton.click(force=True, timeout=5000)
    except Exception as e:
        log(f"    ⚠ Click forzado en {boton_id} falló: {type(e).__name__}")

    try:
        page.wait_for_function(selector_count, timeout=TIMEOUT_NUEVO_INPUT // 3)
        return
    except PWTimeout:
        pass

    try:
        boton.dispatch_event("click")
        page.wait_for_function(selector_count, timeout=TIMEOUT_NUEVO_INPUT // 3)
        return
    except Exception:
        pass

    page.evaluate(f"addImg({n})")
    page.wait_for_function(selector_count, timeout=TIMEOUT_NUEVO_INPUT // 3)


def _asegurar_option_año(page: Page, año: int):
    """Inyecta la <option> de año si no existe en el dropdown."""
    resultado = page.evaluate(
        """(año) => {
            const sel = document.querySelector("select[name='anio']");
            if (!sel) return {ok: false, motivo: 'no_select'};
            for (const opt of sel.options) {
                if (opt.value === String(año) || opt.textContent.trim() === String(año)) {
                    return {ok: true, inyectada: false};
                }
            }
            const nueva = document.createElement('option');
            nueva.value = String(año);
            nueva.textContent = String(año);
            sel.appendChild(nueva);
            return {ok: true, inyectada: true};
        }""",
        año,
    )
    if not resultado.get("ok"):
        log(f"     ⚠ No se pudo asegurar la opción de año ({resultado.get('motivo')})")
        return False
    if resultado.get("inyectada"):
        log(f"     🔧 Año {año} no estaba en el dropdown; inyectado vía JS")
        return True
    return False


def _verificar_option_pais(page: Page, etiqueta: str) -> bool:
    """Verifica que la etiqueta exista en el dropdown de país. Devuelve True/False.
    Si no existe, lista las opciones disponibles para ayudar al diagnóstico."""
    res = page.evaluate(
        """(etiq) => {
            const sel = document.querySelector("select[name='pais']");
            if (!sel) return { existe: false, opciones: [] };
            const target = etiq.trim().toLowerCase();
            const opciones = [...sel.options].map(o => o.textContent.trim());
            const existe = opciones.some(o => o.toLowerCase() === target);
            return { existe, opciones };
        }""",
        etiqueta,
    )
    if not res["existe"]:
        log(f"     ⚠ La etiqueta «{etiqueta}» NO existe en el dropdown de país.")
        log("        Opciones disponibles:")
        for opt in res["opciones"][:30]:
            log(f"          • {opt}")
        return False
    return True


def subir_galeria(page: Page, año: int, nombre: str, pais_bt: str, imagenes: list) -> bool:
    log(f"  ⬆ Subiendo '{nombre}' ({año}, país={pais_bt}) — {len(imagenes)} imágenes")
    page.select_option("select#pagina", label="ASUME")
    page.wait_for_selector("select[name='pais']", timeout=5000)
    page.wait_for_selector("select[name='anio']", timeout=5000)

    page.fill("input[name='nombre']", nombre)

    if not _verificar_option_pais(page, pais_bt):
        raise RuntimeError(
            f"La etiqueta de país «{pais_bt}» no existe en el dropdown de bstelmex. "
            f"Ajusta PAISES_CONFIG[...]['pais_bt'] con uno de los valores listados arriba."
        )
    page.select_option("select[name='pais']", label=pais_bt)

    _asegurar_option_año(page, año)
    page.select_option("select[name='anio']", label=str(año))

    page.locator("input[type='file']").nth(0).set_input_files(str(imagenes[0]))

    for idx, img in enumerate(imagenes[1:], start=2):
        click_boton_mas(page, idx)
        page.locator("input[type='file']").nth(idx - 1).set_input_files(str(img))

    page.once("dialog", lambda d: d.accept())
    page.locator("button#btnGuardar").click()

    try:
        page.wait_for_load_state("networkidle", timeout=TIMEOUT_GUARDAR_SUBIDA)
    except PWTimeout:
        log("    ⚠ networkidle no se alcanzó; continuamos")

    time.sleep(ESPERA_TRAS_GUARDAR)
    log(f"  ✓ Subida finalizada: '{nombre}'")
    return True


# ════════════════════════════════════════════════════════════
# DESCUBRIMIENTO LOCAL POR PAÍS
# ════════════════════════════════════════════════════════════

# Regex para detectar año en el nombre de la carpeta (igual que el original)
_RE_AÑO_EN_NOMBRE = re.compile(r'(?<!\d)(19[9]\d|20[0-3]\d)(?!\d)')
_RE_MMYYYY        = re.compile(r'(?<!\d)(0[1-9]|1[0-2])(19[9]\d|20[0-3]\d)(?!\d)')


def año_desde_nombre(nombre: str):
    encontrados = _RE_AÑO_EN_NOMBRE.findall(nombre)
    if encontrados:
        return int(encontrados[-1])
    matches = _RE_MMYYYY.findall(nombre)
    if matches:
        return int(matches[-1][1])
    return None


def resolver_año(nombre: str, fechas_pais: dict):
    """
    1) Si el nombre contiene un año plausible, ése.
    2) Si no, el año de modificación del SFTP.
    3) Si no hay nada: (None, "no_resuelto").
    """
    año = año_desde_nombre(nombre)
    if año is not None:
        return año, "nombre"
    año = fechas_pais.get(nombre)
    if año is not None:
        return int(año), "sftp"
    return None, "no_resuelto"


def _root_local_de_pais(pais_clave: str) -> Path:
    """Devuelve la carpeta local donde están las galerías de un país."""
    cfg = PAISES_CONFIG[pais_clave]
    if cfg["usa_estructura_plana"]:
        return LOCAL_DIR_EVENTOS_USA
    return LOCAL_DIR_EVENTOS_LATAM / cfg["carpeta_local"]


def descubrir_galerias_pais(pais_clave: str, fechas_pais: dict):
    """
    Recorre la carpeta local de un país y devuelve (galerías, sin_año).
    Cada galería:
       {nombre_tecnico, rel_path, año, imagenes, fuente_año, pais_clave, pais_bt}
    """
    cfg = PAISES_CONFIG[pais_clave]
    root = _root_local_de_pais(pais_clave)
    if not root.exists():
        log(f"  ⚠ No existe la carpeta local de {pais_clave}: {root}")
        return [], []

    galerias = []
    sin_año = []

    for gal_dir in sorted(root.iterdir()):
        if not gal_dir.is_dir():
            continue
        nombre = gal_dir.name
        if PATRON_IGNORAR_CARPETA.search(nombre):
            continue
        # Saltar carpetas que sean solo año (no esperamos en esta estructura,
        # pero por si acaso)
        if nombre.isdigit() and len(nombre) == 4:
            continue

        images_dir = gal_dir / "data1" / "images"
        if not images_dir.is_dir():
            # Algunos sitios tienen otra estructura; reportar y seguir
            continue

        imagenes = listar_imagenes(images_dir)
        if not imagenes:
            log(f"  ⚠ images vacío: {pais_clave}/{nombre}")
            continue

        año, fuente = resolver_año(nombre, fechas_pais)
        if año is None:
            sin_año.append(nombre)
            registrar_sin_año(
                nombre,
                "ni el nombre contiene año ni el SFTP devolvió fecha",
                pais_clave,
            )
            continue

        rel_path = Path(cfg["sftp_subdir"]) / nombre   # informativo para logs

        galerias.append({
            "nombre_tecnico": nombre,
            "rel_path":       rel_path,
            "año":            año,
            "imagenes":       imagenes,
            "fuente_año":     fuente,
            "pais_clave":     pais_clave,
            "pais_bt":        cfg["pais_bt"],
        })

    return galerias, sin_año


# ════════════════════════════════════════════════════════════
# SFTP — fechas remotas por país
# ════════════════════════════════════════════════════════════

def obtener_fechas_remotas(paises_a_procesar: list) -> dict:
    """
    Devuelve {pais_clave: {nombre_carpeta: año}} consultando SFTP.
    Cachea en CACHE_FECHAS. Si paramiko falla devuelve {} (no aborta).
    """
    if not FORZAR_RECARGA_FECHAS and CACHE_FECHAS.exists():
        log(f"📋 Usando caché de fechas remotas ({CACHE_FECHAS.name}).")
        log("   Para recargar: borra el archivo o pon FORZAR_RECARGA_FECHAS = True.")
        try:
            data = json.loads(CACHE_FECHAS.read_text(encoding="utf-8"))
            return {k: {n: int(a) for n, a in v.items()} for k, v in data.items()}
        except Exception as e:
            log(f"  ⚠ Caché de fechas corrupta, recargando: {e}")

    log("── Conectando por SFTP para obtener fechas remotas ──")
    try:
        import paramiko
    except ImportError:
        log("  ❌ paramiko no está instalado. Ejecuta: pip install paramiko")
        return {}

    # Parche Latin-1 (mismo del script original)
    try:
        import paramiko.message as _pm
        if not getattr(_pm.Message, "_latin1_patched", False):
            def _get_text_safe(self):
                data = self.get_binary()
                try:
                    return data.decode("utf-8")
                except UnicodeDecodeError:
                    return data.decode("latin-1", errors="replace")
            _pm.Message.get_text = _get_text_safe
            _pm.Message._latin1_patched = True
    except Exception as e:
        log(f"  ⚠ No pude aplicar parche de encoding: {e}")

    fechas_por_pais = {}
    transport = None
    sftp = None
    try:
        transport = paramiko.Transport((SFTP_HOST, SFTP_PORT))
        transport.connect(username=SFTP_USER, password=SFTP_PASSWORD)
        sftp = paramiko.SFTPClient.from_transport(transport)
        log(f"  ✓ Conexión SFTP establecida ({SFTP_HOST}:{SFTP_PORT})")

        for pais_clave in paises_a_procesar:
            cfg = PAISES_CONFIG[pais_clave]
            remote_dir = f"{SFTP_BASE_GALERIAS}/{cfg['sftp_subdir']}"
            fechas_pais = {}
            try:
                log(f"  → Listando {remote_dir}…")
                entradas = sftp.listdir_attr(remote_dir)
                for entry in entradas:
                    if not stat.S_ISDIR(entry.st_mode):
                        continue
                    if entry.filename.isdigit() and len(entry.filename) == 4:
                        continue
                    try:
                        año = datetime.fromtimestamp(entry.st_mtime).year
                        if 1990 <= año <= 2099:
                            fechas_pais[entry.filename] = año
                    except Exception as e:
                        log(f"     ⚠ No pude leer fecha de '{entry.filename}': {e}")
                log(f"     ✓ {len(fechas_pais)} carpetas con fecha en {pais_clave}")
            except FileNotFoundError:
                log(f"     ⚠ {remote_dir} no existe en el servidor (saltando)")
            except Exception as e:
                log(f"     ⚠ Error listando {pais_clave}: {type(e).__name__}: {e}")
            fechas_por_pais[pais_clave] = fechas_pais

    except Exception as e:
        log(f"  ❌ Error SFTP: {type(e).__name__}: {e}")
        return fechas_por_pais
    finally:
        try:
            if sftp:      sftp.close()
        except Exception: pass
        try:
            if transport: transport.close()
        except Exception: pass

    if fechas_por_pais:
        try:
            CACHE_FECHAS.write_text(
                json.dumps(fechas_por_pais, ensure_ascii=False, indent=2, sort_keys=True),
                encoding="utf-8",
            )
            log(f"  💾 Fechas remotas guardadas en {CACHE_FECHAS.name}")
        except Exception as e:
            log(f"  ⚠ No pude escribir la caché de fechas: {e}")
    return fechas_por_pais


# ════════════════════════════════════════════════════════════
# CONSTRUCCIÓN DEL PLAN
# ════════════════════════════════════════════════════════════

def construir_plan(locales: list, mapeo_global: dict, indice_bt: dict):
    """
    Clasifica cada galería local en una de 5 acciones (mismo flujo que el
    script original):
        validada           - caso A1 (mapeo existe y bstelmex tiene el nombre real)
        renombrar          - caso A2 (mapeo existe y bstelmex tiene el nombre técnico)
        subir_y_renombrar  - caso A3 (mapeo existe pero NO está en bstelmex)
        omitida            - caso B1 (sin mapeo, pero ya está en bstelmex)
        subir_sin_mapeo    - caso B2 (sin mapeo y sin subir)

    mapeo_global: {pais_clave: {carpeta: nombre_real}}
    """
    plan = {
        "validada":          [],
        "renombrar":         [],
        "subir_y_renombrar": [],
        "omitida":           [],
        "subir_sin_mapeo":   [],
    }

    for g in locales:
        pais_clave = g["pais_clave"]
        nombre_tec = g["nombre_tecnico"]

        mapeo_pais  = mapeo_global.get(pais_clave, {})
        nombre_real = mapeo_pais.get(nombre_tec)

        en_bt_tec  = indice_bt.get(nombre_tec, [])
        en_bt_real = indice_bt.get(nombre_real, []) if nombre_real else []

        if nombre_real:
            if en_bt_real:
                plan["validada"].append({
                    **g,
                    "nombre_real":  nombre_real,
                    "edit_id":      en_bt_real[0]["edit_id"],
                    "nombre_en_bt": nombre_real,
                })
            elif en_bt_tec:
                plan["renombrar"].append({
                    **g,
                    "nombre_real": nombre_real,
                    "edit_id":     en_bt_tec[0]["edit_id"],
                })
            else:
                plan["subir_y_renombrar"].append({
                    **g,
                    "nombre_real": nombre_real,
                })
        else:
            if en_bt_tec:
                plan["omitida"].append({
                    **g,
                    "edit_id": en_bt_tec[0]["edit_id"],
                })
            else:
                plan["subir_sin_mapeo"].append(g)

    return plan


def imprimir_plan(plan: dict, escribir_archivo: bool = True):
    sep = "═" * 70
    total = sum(len(v) for v in plan.values())
    lineas = [sep, f"  PLAN DE RECONCILIACIÓN ({total} galerías)", sep]
    lineas.append(f"  ✅ Ya validadas (A1)          : {len(plan['validada']):>4d}")
    lineas.append(f"  ✏️  A renombrar (A2)           : {len(plan['renombrar']):>4d}")
    lineas.append(f"  ⬆✏ Subir + renombrar (A3)    : {len(plan['subir_y_renombrar']):>4d}")
    lineas.append(f"  ⏭  Omitir (B1)                : {len(plan['omitida']):>4d}")
    lineas.append(f"  ⬆  Subir sin mapeo (B2)       : {len(plan['subir_sin_mapeo']):>4d}")
    lineas.append(sep)

    for grupo, titulo in [
        ("renombrar",         "A renombrar (técnico → real)"),
        ("subir_y_renombrar", "Subir + renombrar"),
        ("subir_sin_mapeo",   "Subir sin mapeo"),
        ("omitida",           "Omitidas (ya en bstelmex sin mapeo)"),
        ("validada",          "Validadas (ya correctas)"),
    ]:
        items = plan[grupo]
        if not items:
            continue
        lineas.append(f"\n── {titulo} ({len(items)}) ──")
        for g in items:
            base = f"  [{g['año']}] [{g['pais_clave']}] {g['nombre_tecnico']}"
            if grupo == "renombrar":
                lineas.append(f"{base}\n        → «{g['nombre_real']}»")
            elif grupo == "subir_y_renombrar":
                lineas.append(f"{base}  ({len(g['imagenes'])} img)\n        → «{g['nombre_real']}»")
            elif grupo == "subir_sin_mapeo":
                lineas.append(f"{base}  ({len(g['imagenes'])} img)")
            elif grupo == "validada":
                lineas.append(f"{base}  ≡  «{g['nombre_en_bt']}»")
            else:
                lineas.append(base)

    texto = "\n".join(lineas)
    print(texto)

    if escribir_archivo:
        try:
            PLAN_TXT.write_text(texto, encoding="utf-8")
            log(f"\n  📝 Plan completo guardado en {PLAN_TXT.name}")
        except Exception as e:
            log(f"\n  ⚠ No pude escribir el plan: {e}")


# ════════════════════════════════════════════════════════════
# EJECUCIÓN
# ════════════════════════════════════════════════════════════

def _capturar_pantalla_error(page: Page, etiqueta: str):
    try:
        safe = re.sub(r"[^\w]", "_", etiqueta)[:80]
        fname = f"error_{safe}.png"
        page.screenshot(path=fname, full_page=True)
        log(f"    📷 Captura guardada: {fname}")
    except Exception:
        pass


def aplicar_limites_por_pais(plan: dict) -> dict:
    """Aplica LIMITES_POR_PAIS a las galerías que SUBEN (no a las que solo
    se renombran). Las excedentes se loguean en LOG_DIFERIDAS."""
    if not LIMITES_POR_PAIS:
        return {}

    log("\n── Aplicando LIMITES_POR_PAIS ──")
    for pais, cupo in sorted(LIMITES_POR_PAIS.items()):
        log(f"  {pais}: máximo {cupo} galería(s)")

    diferidas_por_pais = defaultdict(int)
    grupos_que_suben = ("subir_y_renombrar", "subir_sin_mapeo")
    contador = defaultdict(int)

    for grupo in grupos_que_suben:
        lista_original = plan.get(grupo, [])
        nueva_lista = []
        for g in lista_original:
            pais = g["pais_clave"]
            if pais in LIMITES_POR_PAIS:
                if contador[pais] < LIMITES_POR_PAIS[pais]:
                    nueva_lista.append(g)
                    contador[pais] += 1
                else:
                    diferidas_por_pais[pais] += 1
                    registrar_diferida(
                        g["nombre_tecnico"], g["año"], pais,
                        f"excede LIMITES_POR_PAIS[{pais}]={LIMITES_POR_PAIS[pais]}",
                    )
            else:
                nueva_lista.append(g)
        plan[grupo] = nueva_lista

    if diferidas_por_pais:
        total = sum(diferidas_por_pais.values())
        log(f"  ⏸ Diferidas por límite: {total} (registradas en {LOG_DIFERIDAS.name})")
    return dict(diferidas_por_pais)


def ejecutar_renombrados(page: Page, lista: list) -> tuple:
    if not lista:
        return 0, 0
    log(f"\n══ FASE: RENOMBRAR ({len(lista)}) ══")
    exitos, fallos = 0, 0
    for i, g in enumerate(lista, start=1):
        carpeta = g["nombre_tecnico"]
        nuevo   = g["nombre_real"]
        edit_id = g["edit_id"]
        pais    = g["pais_clave"]
        log(f"\n  [{i}/{len(lista)}] [{g['año']}] [{pais}] {carpeta}")
        log(f"     → «{nuevo}»")

        try:
            if BT_TABLA_URL not in page.url:
                ir_a_tabla(page)
        except Exception:
            try:
                ir_a_tabla(page)
            except Exception as e:
                log(f"     ⚠ No pude volver a la tabla: {e}")

        try:
            ok = renombrar_galeria(page, edit_id, nuevo)
            if ok:
                log("     ✓ Renombrada")
                registrar_renombrada(carpeta, nuevo, pais)
                exitos += 1
            else:
                log("     ❌ No se pudo renombrar")
                registrar_error(f"renombrar:{pais}/{carpeta}", "renombrar_galeria devolvió False")
                fallos += 1
        except Exception as e:
            log(f"     ❌ Excepción: {type(e).__name__}: {str(e)[:200]}")
            registrar_error(f"renombrar:{pais}/{carpeta}", f"{type(e).__name__}: {e}")
            _capturar_pantalla_error(page, f"rename_{pais}_{carpeta}")
            fallos += 1

        time.sleep(PAUSA_ENTRE_ACCIONES)
    return exitos, fallos


def ejecutar_subidas(page: Page, lista: list, con_renombrado: bool) -> tuple:
    if not lista:
        return 0, 0
    titulo = "SUBIR Y RENOMBRAR" if con_renombrado else "SUBIR SIN MAPEO"
    log(f"\n══ FASE: {titulo} ({len(lista)}) ══")
    exitos, fallos = 0, 0
    for i, g in enumerate(lista, start=1):
        carpeta = g["nombre_tecnico"]
        pais    = g["pais_clave"]
        pais_bt = g["pais_bt"]
        log(f"\n  [{i}/{len(lista)}] [{g['año']}] [{pais}] {carpeta}")

        # 1) Subir
        try:
            ir_a_carga_galerias(page)
            subir_galeria(page, g["año"], carpeta, pais_bt, g["imagenes"])
            registrar_subida(g["rel_path"], carpeta, pais, len(g["imagenes"]))
        except Exception as e:
            log(f"     ❌ Error al subir: {type(e).__name__}: {str(e)[:200]}")
            registrar_error(f"subir:{pais}/{carpeta}", f"{type(e).__name__}: {e}")
            _capturar_pantalla_error(page, f"subir_{pais}_{carpeta}")
            fallos += 1
            time.sleep(PAUSA_ENTRE_ACCIONES)
            continue

        if not con_renombrado:
            registrar_sin_mapeo(g["rel_path"], carpeta, pais)
            exitos += 1
            time.sleep(PAUSA_ENTRE_ACCIONES)
            continue

        # 2) Verificar en tabla y renombrar
        nuevo = g["nombre_real"]
        try:
            ir_a_tabla(page)
            encontradas = buscar_en_tabla(page, carpeta)
            coincidencias = [r for r in encontradas if r["nombre_actual"] == carpeta]
            if not coincidencias:
                log("     ⚠ Subida OK pero no aparece en tabla todavía. Reintentando…")
                time.sleep(5)
                ir_a_tabla(page)
                encontradas = buscar_en_tabla(page, carpeta)
                coincidencias = [r for r in encontradas if r["nombre_actual"] == carpeta]

            if not coincidencias:
                log("     ❌ Subida sin confirmación en tabla; no se puede renombrar")
                registrar_error(
                    f"verificar_subida:{pais}/{carpeta}",
                    "no aparece en tabla tras subir; renombrado pospuesto",
                )
                fallos += 1
                time.sleep(PAUSA_ENTRE_ACCIONES)
                continue

            edit_id = coincidencias[0]["edit_id"]
            log(f"     ✓ Confirmada en tabla (edit_id={edit_id[:12]}…)")

            ok = renombrar_galeria(page, edit_id, nuevo)
            if ok:
                log(f"     ✓ Renombrada a «{nuevo}»")
                registrar_renombrada(carpeta, nuevo, pais)
                exitos += 1
            else:
                log("     ❌ Subida OK pero falló el renombrado")
                registrar_error(
                    f"renombrar_tras_subir:{pais}/{carpeta}",
                    "renombrar_galeria devolvió False",
                )
                fallos += 1
        except Exception as e:
            log(f"     ❌ Error en verificación/renombrado: {type(e).__name__}: {str(e)[:200]}")
            registrar_error(f"verificar_renombrar:{pais}/{carpeta}", f"{type(e).__name__}: {e}")
            _capturar_pantalla_error(page, f"postsubir_{pais}_{carpeta}")
            fallos += 1

        time.sleep(PAUSA_ENTRE_ACCIONES)
    return exitos, fallos


def registrar_validadas_y_omitidas(plan: dict):
    for g in plan["validada"]:
        registrar_validada(g["nombre_tecnico"], g["nombre_en_bt"], g["pais_clave"])
    for g in plan["omitida"]:
        registrar_omitida(
            g["nombre_tecnico"],
            "existe en bstelmex con nombre técnico y no hay mapeo en dev7",
            g["pais_clave"],
        )


# ════════════════════════════════════════════════════════════
# MAIN
# ════════════════════════════════════════════════════════════

def main():
    log("════════════════════════════════════════════════════════════════")
    log("  RECONCILIACIÓN DE GALERÍAS (eventos_latam / eventos_usa)")
    log("════════════════════════════════════════════════════════════════")

    # Determinar países a procesar
    if PAISES_A_PROCESAR:
        paises = [p for p in PAISES_CONFIG if p in PAISES_A_PROCESAR]
        log(f"  PAISES_A_PROCESAR: {paises}")
    else:
        paises = list(PAISES_CONFIG.keys())
        log(f"  Países: TODOS ({len(paises)})")
    log(f"  LOCAL_DIR_EVENTOS_LATAM: {LOCAL_DIR_EVENTOS_LATAM}")
    log(f"  LOCAL_DIR_EVENTOS_USA  : {LOCAL_DIR_EVENTOS_USA}")
    log(f"  SFTP                   : {SFTP_USER}@{SFTP_HOST}:{SFTP_PORT}")
    log(f"  USAR_MAPEO_DEV7        : {USAR_MAPEO_DEV7}")
    log(f"  MODO_PRUEBA            : {MODO_PRUEBA}")
    log(f"  SOLO_LISTAR            : {SOLO_LISTAR}")
    if LIMITES_POR_PAIS:
        log(f"  LIMITES_POR_PAIS       : {dict(sorted(LIMITES_POR_PAIS.items()))}")
    else:
        log(f"  LIMITES_POR_PAIS       : sin límites")
    log("")

    # ── 1) Fechas remotas SFTP ───────────────────────────────
    log("── Obteniendo fechas remotas vía SFTP ──")
    fechas_por_pais = obtener_fechas_remotas(paises)

    # ── 2) Descubrir galerías locales por país ──────────────
    log("\n── Descubriendo galerías locales ──")
    locales = []
    sin_año_total = []
    for pais_clave in paises:
        fechas = fechas_por_pais.get(pais_clave, {})
        gal, sin = descubrir_galerias_pais(pais_clave, fechas)
        locales.extend(gal)
        sin_año_total.extend([(pais_clave, n) for n in sin])
        # Contar fuentes
        por_fuente = defaultdict(int)
        for g in gal:
            por_fuente[g["fuente_año"]] += 1
        if gal:
            fuentes = ", ".join(f"{k}={v}" for k, v in sorted(por_fuente.items()))
            log(f"  {pais_clave:<22} {len(gal):>4} galerías  ({fuentes})")
        else:
            log(f"  {pais_clave:<22}    0 galerías")

    log(f"\n  TOTAL galerías a reconciliar: {len(locales)}")

    if sin_año_total:
        log(f"  ⚠ Sin año resoluble: {len(sin_año_total)} (ver {LOG_SIN_AÑO.name})")
        for pais, n in sin_año_total[:20]:
            log(f"      • [{pais}] {n}")
        if len(sin_año_total) > 20:
            log(f"      … y {len(sin_año_total) - 20} más")

    if not locales:
        log("\nNada que reconciliar.")
        return

    # ── 3) Playwright ────────────────────────────────────────
    necesita_visible = (
        MODO_PRUEBA
        or (USAR_MAPEO_DEV7 and (FORZAR_RECARGA_MAPEO or not CACHE_MAPEO.exists()))
    )

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=not necesita_visible,
            slow_mo=250 if MODO_PRUEBA else 50,
        )
        context = browser.new_context()
        page    = context.new_page()

        # Mapeo dev7 por país
        if USAR_MAPEO_DEV7:
            mapeo_global = obtener_mapeo_global(page, context, paises)
            if not mapeo_global:
                log("⚠ Mapeo vacío. Continúo: todas las galerías se subirán sin mapeo.")
                mapeo_global = {p: {} for p in paises}
            else:
                total_entradas = sum(len(v) for v in mapeo_global.values())
                log(f"\n📖 Mapeo total: {total_entradas} entradas en {len(mapeo_global)} países")
        else:
            log("\n🚫 USAR_MAPEO_DEV7 = False → todas suben con nombre técnico")
            mapeo_global = {p: {} for p in paises}

        # Relanzar headless si se abrió visible solo por el CAPTCHA
        if necesita_visible and not MODO_PRUEBA:
            log("\n  🔄 Relanzando navegador headless…")
            browser.close()
            browser = p.chromium.launch(headless=True, slow_mo=50)
            context = browser.new_context()
            page    = context.new_page()

        # ── 4) Tabla bstelmex ───────────────────────────────
        login_bienestartelmex(page)
        log(f"\n── Leyendo tabla completa de bstelmex (todos los años) ──")
        ir_a_tabla(page)
        filas = leer_todas_las_filas(page)
        log(f"  Filas leídas: {len(filas)}")
        indice_bt, duplicados_bt = construir_indice_bstelmex(filas)
        if duplicados_bt:
            log(f"  ⚠ Nombres duplicados en bstelmex ({len(duplicados_bt)}):")
            for nombre, gs in list(duplicados_bt.items())[:20]:
                log(f"      • «{nombre}»: {len(gs)} apariciones")

        # ── 5) Plan ─────────────────────────────────────────
        plan = construir_plan(locales, mapeo_global, indice_bt)
        imprimir_plan(plan)

        if SOLO_LISTAR:
            log("\n⚠ SOLO_LISTAR = True: NO se modificó nada.")
            log(f"   Revisa {PLAN_TXT.name} y luego pon SOLO_LISTAR=False para ejecutar.")
            if MODO_PRUEBA:
                input("\nEnter para cerrar el navegador…")
            browser.close()
            return

        # ── 6) Modo prueba: 1 de cada tipo ───────────────────
        if MODO_PRUEBA:
            log("\n⚠ MODO_PRUEBA = True: procesando solo 1 de cada tipo.\n")
            for k in ("renombrar", "subir_y_renombrar", "subir_sin_mapeo"):
                plan[k] = plan[k][:1]

        # ── 7) Límites por país ──────────────────────────────
        aplicar_limites_por_pais(plan)

        # ── 8) Logs sin acción ───────────────────────────────
        registrar_validadas_y_omitidas(plan)

        # ── 9) Ejecutar ──────────────────────────────────────
        ren_ok, ren_err = ejecutar_renombrados(page, plan["renombrar"])
        sr_ok,  sr_err  = ejecutar_subidas(page, plan["subir_y_renombrar"], con_renombrado=True)
        sn_ok,  sn_err  = ejecutar_subidas(page, plan["subir_sin_mapeo"],   con_renombrado=False)

        # ── 10) Resumen ──────────────────────────────────────
        sep = "═" * 70
        log(f"\n{sep}")
        log("  RESUMEN FINAL")
        log(sep)
        log(f"  ✅ Ya validadas (A1)               : {len(plan['validada'])}")
        log(f"  ⏭  Omitidas (B1)                    : {len(plan['omitida'])}")
        log(f"  ✏️  Renombradas (A2) OK / err       : {ren_ok} / {ren_err}")
        log(f"  ⬆✏ Subir+renombrar (A3) OK / err  : {sr_ok} / {sr_err}")
        log(f"  ⬆  Subir sin mapeo (B2) OK / err   : {sn_ok} / {sn_err}")
        log(sep)
        log(f"  TOTAL acciones OK : {ren_ok + sr_ok + sn_ok}")
        log(f"  TOTAL errores     : {ren_err + sr_err + sn_err}")
        log(sep)

        if MODO_PRUEBA:
            input("\nEnter para cerrar el navegador…")
        browser.close()


if __name__ == "__main__":
    main()