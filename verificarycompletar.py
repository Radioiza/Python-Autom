"""
verificar_y_completar_galerias_paises.py
========================================
Versión por país de verificar_y_completar_galerias_v2.py.

Verifica que cada galería local de `eventos_latam/<pais>/` y `eventos_usa/`
esté COMPLETA en bstelmex y, si no, la completa subiendo en lotes de hasta 20
imágenes (estrategia v2 contra el límite duro del servidor).

DIFERENCIAS con el script original
──────────────────────────────────
1. Local: recorre eventos_latam (anidado por país) y eventos_usa (plano).
2. Cuando hay que subir una galería desde cero (caso "no_encontrada"), elige
   el país correcto en el dropdown de bstelmex según la carpeta de origen.
3. Año: nombre primero, SFTP después (igual que el script de carga).
4. NO toca dev7asume (igual que la v2 original).
5. Filtro LISTA_BLANCA sigue funcionando por NOMBRE (no requiere especificar
   país). Si dos países tienen una galería con el mismo nombre, ambas se
   procesan.

Comparte la mayoría del comportamiento con la v2 (lectura de tabla, conteo
de imágenes en editor, lotes, manejo de orden roto, etc.).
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

# ── Portal principal de galerías ─────────────────────────────
BT_LOGIN_URL  = os.environ["BT_LOGIN_URL"]
BT_TABLA_URL  = os.environ["BT_TABLA_URL"]
BT_USUARIO    = os.environ["BT_USUARIO"]
BT_CONTRASENA = os.environ["BT_CONTRASENA"]

# ── SFTP (solo para resolver año si no está en el nombre) ────
SFTP_HOST          = os.environ["SFTP_HOST"]
SFTP_PORT          = int(os.environ.get("SFTP_PORT", "22"))
SFTP_USER          = os.environ["SFTP_USER"]
SFTP_PASSWORD      = os.environ["SFTP_PASSWORD"]
SFTP_BASE_GALERIAS = os.environ.get("SFTP_BASE_GALERIAS", "/home/media/galerias")

# ── Carpetas locales raíz ────────────────────────────────────
LOCAL_DIR_EVENTOS_LATAM = Path(os.environ["LOCAL_DIR_EVENTOS_LATAM"])
LOCAL_DIR_EVENTOS_USA   = Path(os.environ["LOCAL_DIR_EVENTOS_USA"])

# ── Configuración por país ───────────────────────────────────
# Si en tu corrida ya cambiaste los `pais_bt` en el script de carga,
# replica aquí los mismos valores para que la subida desde cero use
# la misma etiqueta.
PAISES_CONFIG = OrderedDict([
    ("argentina",            {"carpeta_local": "argentina",            "pais_bt": "Argentina",            "sftp_subdir": "eventos_latam/argentina",            "usa_estructura_plana": False}),
    ("brasil",               {"carpeta_local": "brasil",               "pais_bt": "Brasil",               "sftp_subdir": "eventos_latam/brasil",               "usa_estructura_plana": False}),
    ("chile",                {"carpeta_local": "chile",                "pais_bt": "Chile",                "sftp_subdir": "eventos_latam/chile",                "usa_estructura_plana": False}),
    ("colombia",             {"carpeta_local": "colombia",             "pais_bt": "Colombia",             "sftp_subdir": "eventos_latam/colombia",             "usa_estructura_plana": False}),
    ("costa_rica",           {"carpeta_local": "costa_rica",           "pais_bt": "Costa Rica",           "sftp_subdir": "eventos_latam/costa_rica",           "usa_estructura_plana": False}),
    ("ecuador",              {"carpeta_local": "ecuador",              "pais_bt": "Ecuador",              "sftp_subdir": "eventos_latam/ecuador",              "usa_estructura_plana": False}),
    ("guatemala",            {"carpeta_local": "guatemala",            "pais_bt": "Guatemala",            "sftp_subdir": "eventos_latam/guatemala",            "usa_estructura_plana": False}),
    ("honduras",             {"carpeta_local": "honduras",             "pais_bt": "Honduras",             "sftp_subdir": "eventos_latam/honduras",             "usa_estructura_plana": False}),
    ("nicaragua",            {"carpeta_local": "nicaragua",            "pais_bt": "Nicaragua",            "sftp_subdir": "eventos_latam/nicaragua",            "usa_estructura_plana": False}),
    ("panama",               {"carpeta_local": "panama",               "pais_bt": "Panamá",               "sftp_subdir": "eventos_latam/panama",               "usa_estructura_plana": False}),
    ("paraguay",             {"carpeta_local": "paraguay",             "pais_bt": "Paraguay",             "sftp_subdir": "eventos_latam/paraguay",             "usa_estructura_plana": False}),
    ("peru",                 {"carpeta_local": "peru",                 "pais_bt": "Perú",                 "sftp_subdir": "eventos_latam/peru",                 "usa_estructura_plana": False}),
    ("republica_dominicana", {"carpeta_local": "republica_dominicana", "pais_bt": "República Dominicana", "sftp_subdir": "eventos_latam/republica_dominicana", "usa_estructura_plana": False}),
    ("salvador",             {"carpeta_local": "salvador",             "pais_bt": "El Salvador",          "sftp_subdir": "eventos_latam/salvador",             "usa_estructura_plana": False}),
    ("uruguay",              {"carpeta_local": "uruguay",              "pais_bt": "Uruguay",              "sftp_subdir": "eventos_latam/uruguay",              "usa_estructura_plana": False}),
    ("usa",                  {"carpeta_local": "",                     "pais_bt": "Estados Unidos",       "sftp_subdir": "eventos_usa",                        "usa_estructura_plana": True}),
])

PAISES_A_PROCESAR = None  # None = todos. O p. ej. {"argentina", "usa"}.

# ── Control general ──────────────────────────────────────────
MODO_PRUEBA  = False
SOLO_LISTAR  = False     # True -> reporta sin modificar nada. Empezar SIEMPRE así.
DEBUG_DOM    = False

# ── Estrategia de lotes ──────────────────────────────────────
LOTE_MAX               = 20
MAX_CICLOS_POR_GALERIA = 20

# ── Filtro de galerías a procesar ────────────────────────────
# Lista blanca por NOMBRE de carpeta (compara con normaliza()). Vacío = todas.
LISTA_BLANCA = ["Procuraduria_General_Republica_Dominicana", "Inicio de Grupos ASUME en Procuraduría General República Dominicana"]
FILTRAR_POR_LOG = None  # Path opcional a un log previo (formato TIMESTAMP | NOMBRE | ...)

# ── Acción si las primeras N remotas no coinciden con las locales ────
#   "eliminar_y_resubir": elimina todas y vuelve a subir desde cero
#   "agregar_faltantes" : asume que están bien y solo agrega faltantes
#   "abortar"           : registra y deja la galería incompleta
ACCION_SI_ORDEN_ROTO = "eliminar_y_resubir"

# ── Cache SFTP ───────────────────────────────────────────────
FORZAR_RECARGA_FECHAS = False

# ── Patrones de año en el nombre ─────────────────────────────
PATRON_AÑO_NOMBRE  = re.compile(r'(?<!\d)(19[9]\d|20[0-3]\d)(?!\d)')
PATRON_MMYYYY      = re.compile(r'(?<!\d)(0[1-9]|1[0-2])(19[9]\d|20[0-3]\d)(?!\d)')
PATRON_IGNORAR     = re.compile(r"_borrar\d*$", re.IGNORECASE)

# ── Timeouts y pausas ────────────────────────────────────────
PAUSA_ENTRE_GALERIAS  = 2
PAUSA_TRAS_GUARDAR    = 5
TIMEOUT_NUEVO_SLOT    = 15000
TIMEOUT_GUARDAR       = 300000

# ── Archivos persistentes ────────────────────────────────────
_DIR = Path(__file__).parent
CACHE_FECHAS        = _DIR / "fechas_remotas_paises.json"  # comparte con script de carga
LOG_REPORTE         = _DIR / "reporte_verificacion_paises.log"
LOG_COMPLETADAS     = _DIR / "galerias_completadas_paises.log"
LOG_NO_ENCONTRADAS  = _DIR / "galerias_no_encontradas_paises.log"
LOG_ERRORES         = _DIR / "errores_verificacion_paises.log"
LOG_INCOMPLETAS     = _DIR / "galerias_incompletas_paises.log"
LOG_ORDEN_ROTO      = _DIR / "galerias_orden_roto_paises.log"
REPORTE_TXT         = _DIR / "reporte_verificacion_paises.txt"


# ════════════════════════════════════════════════════════════
# UTILIDADES
# ════════════════════════════════════════════════════════════

def log(msg=""):
    if msg:
        print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)
    else:
        print(flush=True)


def _ts():
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def normaliza(s: str) -> str:
    """Normaliza para comparar nombres: quita acentos, minúsculas, espacios colapsados."""
    if s is None:
        return ""
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = s.lower().strip()
    s = re.sub(r"\s+", " ", s)
    return s


def _append_log(path: Path, header: str, line: str):
    if not path.exists():
        path.write_text(header, encoding="utf-8")
    with path.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def registrar_completada(nombre, pais_clave, n_antes, n_despues, n_local):
    _append_log(
        LOG_COMPLETADAS,
        "# Galerías que tenían imágenes faltantes y fueron completadas.\n"
        "# Formato: TIMESTAMP | PAIS | NOMBRE | IMGS_ANTES -> IMGS_DESPUES (LOCAL=N)\n",
        f"{_ts()} | {pais_clave} | {nombre} | {n_antes} -> {n_despues} (LOCAL={n_local})",
    )


def registrar_no_encontrada(nombre, pais_clave):
    _append_log(
        LOG_NO_ENCONTRADAS,
        "# Galerías locales que no aparecen en bstelmex.\n"
        "# Formato: TIMESTAMP | PAIS | NOMBRE\n",
        f"{_ts()} | {pais_clave} | {nombre}",
    )


def registrar_error(contexto, mensaje):
    _append_log(
        LOG_ERRORES,
        "# Errores no recuperables durante la verificación.\n"
        "# Formato: TIMESTAMP | CONTEXTO | MENSAJE\n",
        f"{_ts()} | {contexto} | {mensaje}",
    )


def registrar_incompleta(nombre, pais_clave, n_remoto, n_local, motivo):
    _append_log(
        LOG_INCOMPLETAS,
        "# Galerías que quedaron incompletas.\n"
        "# Formato: TIMESTAMP | PAIS | NOMBRE | REMOTO/LOCAL | MOTIVO\n",
        f"{_ts()} | {pais_clave} | {nombre} | {n_remoto}/{n_local} | {motivo}",
    )


def registrar_orden_roto(nombre, pais_clave, accion_tomada, detalle=""):
    _append_log(
        LOG_ORDEN_ROTO,
        "# Galerías cuyas primeras imágenes remotas NO coinciden con las locales.\n"
        "# Formato: TIMESTAMP | PAIS | NOMBRE | ACCION | DETALLE\n",
        f"{_ts()} | {pais_clave} | {nombre} | {accion_tomada} | {detalle}",
    )


def cargar_filtro_desde_log(path: Path) -> set:
    """Lee un log con formato `TIMESTAMP | ... | NOMBRE | ...` y devuelve set
    de nombres normalizados. Intenta el campo 1 y luego 2 para tolerar logs
    con o sin columna de país."""
    nombres = set()
    if not path.exists():
        log(f"  ⚠ FILTRAR_POR_LOG = {path} no existe")
        return nombres
    for ln in path.read_text(encoding="utf-8").splitlines():
        ln = ln.strip()
        if not ln or ln.startswith("#"):
            continue
        partes = [p.strip() for p in ln.split("|")]
        if len(partes) < 2:
            continue
        # Probamos cada campo como posible nombre y agregamos todos
        # (los normaliza() filtra duplicados).
        for cand in partes[1:]:
            nombres.add(normaliza(cand))
    return nombres


def listar_imagenes(images_dir: Path):
    extensiones = {".jpg", ".jpeg", ".png", ".gif", ".webp"}
    return sorted(
        p for p in images_dir.iterdir()
        if p.is_file() and p.suffix.lower() in extensiones
    )


def año_desde_nombre(nombre: str):
    encontrados = PATRON_AÑO_NOMBRE.findall(nombre)
    if encontrados:
        return int(encontrados[-1])
    matches = PATRON_MMYYYY.findall(nombre)
    if matches:
        return int(matches[-1][1])
    return None


# ════════════════════════════════════════════════════════════
# SFTP — fechas remotas por país
# ════════════════════════════════════════════════════════════

def obtener_fechas_remotas(paises_a_procesar: list) -> dict:
    """
    Devuelve {pais_clave: {nombre_carpeta: año}} consultando SFTP.
    Cachea en CACHE_FECHAS.
    """
    if not FORZAR_RECARGA_FECHAS and CACHE_FECHAS.exists():
        log(f"📋 Usando caché de fechas remotas ({CACHE_FECHAS.name}).")
        try:
            data = json.loads(CACHE_FECHAS.read_text(encoding="utf-8"))
            return {k: {n: int(a) for n, a in v.items()} for k, v in data.items()}
        except Exception as e:
            log(f"  ⚠ Caché corrupta, recargando: {e}")

    log("── Conectando por SFTP para obtener fechas remotas ──")
    try:
        import paramiko
    except ImportError:
        log("  ❌ paramiko no está instalado. Ejecuta: pip install paramiko")
        return {}

    # Parche Latin-1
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
                    except Exception:
                        pass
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


def resolver_año(nombre: str, fechas_pais: dict):
    """Igual que en el script de carga: nombre primero, SFTP después."""
    año = año_desde_nombre(nombre)
    if año is not None:
        return año, "nombre"
    año = fechas_pais.get(nombre)
    if año is not None:
        return int(año), "sftp"
    return None, "no_resuelto"


# ════════════════════════════════════════════════════════════
# BIENESTARTELMEX — login y navegación (igual que v2 original)
# ════════════════════════════════════════════════════════════

def login_bienestartelmex(page: Page):
    log("── Login en portal de galerías ──")
    page.goto(BT_LOGIN_URL, wait_until="domcontentloaded", timeout=30000)
    page.wait_for_load_state("networkidle", timeout=15000)

    usr = page.locator("input[name='usuario'], input[name='username'], input[name='user']").first
    pwd = page.locator("input[type='password']").first
    if usr.count() == 0 or pwd.count() == 0:
        log("  ⚠ No detecto formulario de login (¿ya logueado?). Continuando.")
        return
    usr.fill(BT_USUARIO)
    pwd.fill(BT_CONTRASENA)
    btn = page.locator(
        "button[type='submit'], input[type='submit'], button:has-text('Ingresar'), button:has-text('Iniciar')"
    ).first
    btn.click()
    try:
        page.wait_for_load_state("networkidle", timeout=20000)
    except PWTimeout:
        pass
    log("  ✓ Login OK")


def ir_a_tabla(page: Page, reintentos: int = 3):
    last_err = None
    for intento in range(1, reintentos + 1):
        try:
            page.goto(BT_TABLA_URL, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_selector("table.dataTable", timeout=15000)
            return
        except Exception as e:
            last_err = e
            log(f"    ⟲ Intento {intento}/{reintentos} navegar a tabla: {type(e).__name__}")
            time.sleep(2 * intento)
    raise last_err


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


def _limpiar_busqueda(page: Page):
    try:
        cuadro = page.locator("div.dataTables_filter input[type='search']").first
        if cuadro.count():
            cuadro.fill("")
            page.wait_for_timeout(400)
    except Exception:
        pass


def buscar_en_tabla(page: Page, query: str) -> list:
    cuadro = page.locator("div.dataTables_filter input[type='search']").first
    cuadro.fill("")
    page.wait_for_timeout(300)
    cuadro.fill(query)
    page.wait_for_timeout(900)
    resultados = []
    try:
        filas = page.locator("table.dataTable tbody tr").all()
        for fila in filas:
            celdas = fila.locator("td").all()
            if len(celdas) < 7:
                continue
            try:
                nombre_actual = celdas[2].inner_text().strip()
                año_raw = celdas[5].inner_text().strip()
                if not año_raw.isdigit():
                    continue
                año = int(año_raw)
                lapiz_candidates = [
                    fila.locator("img.pointer[onclick*='editaGaleria']"),
                    fila.locator("img[onclick*='editaGaleria']"),
                ]
                edit_id = None
                for cand in lapiz_candidates:
                    if cand.count() > 0:
                        onclick = cand.first.get_attribute("onclick") or ""
                        m = re.search(r"editaGaleria\(\s*'([^']+)'\s*\)", onclick)
                        if m:
                            edit_id = m.group(1)
                            break
                if not edit_id:
                    continue
                resultados.append({
                    "nombre_actual": nombre_actual,
                    "año": año,
                    "edit_id": edit_id,
                })
            except Exception:
                continue
    finally:
        pass
    return resultados


def _abrir_editor_galeria(page: Page, edit_id: str) -> bool:
    try:
        xpath = f"//img[contains(@onclick, \"{edit_id}\")]"
        lapiz = page.locator(xpath).first
        if lapiz.count():
            lapiz.scroll_into_view_if_needed(timeout=3000)
            lapiz.click(force=True, timeout=5000)
            page.wait_for_load_state("networkidle", timeout=20000)
            return True
    except Exception:
        pass
    try:
        page.evaluate(f"editaGaleria('{edit_id}')")
        page.wait_for_load_state("networkidle", timeout=20000)
        return True
    except Exception as e:
        log(f"    ⚠ No pude abrir editor para {edit_id}: {e}")
        return False


# ════════════════════════════════════════════════════════════
# CONTEO DE IMÁGENES EN EDITOR (idéntico a v2 original)
# ════════════════════════════════════════════════════════════

def contar_imagenes_en_editor(page: Page) -> int:
    metodos_resultados = {}

    try:
        n = page.evaluate(
            """() => {
                const todos = document.querySelectorAll('*');
                let max = 0;
                const re = /^\\s*Imagen\\s+(\\d+)\\s*$/i;
                for (const el of todos) {
                    if (el.children.length > 0) continue;
                    const t = (el.textContent || '').trim();
                    const m = t.match(re);
                    if (m) {
                        const num = parseInt(m[1], 10);
                        if (num > max) max = num;
                    }
                }
                return max;
            }"""
        )
        metodos_resultados["label_Imagen_N"] = n
    except Exception as e:
        metodos_resultados["label_Imagen_N"] = f"err: {e}"

    try:
        n = page.evaluate(
            """() => {
                const inputs = document.querySelectorAll("input[type='file']");
                let llenos = 0;
                for (const inp of inputs) {
                    if (inp.value || (inp.files && inp.files.length > 0)) llenos++;
                }
                return { totales: inputs.length, llenos };
            }"""
        )
        metodos_resultados["inputs_file"] = n
    except Exception as e:
        metodos_resultados["inputs_file"] = f"err: {e}"

    try:
        n = page.evaluate(
            """() => {
                const sel = "[onclick*='eliminar'], [onclick*='quitar'], [onclick*='removeImg'], [onclick*='borrarImg']";
                const els = document.querySelectorAll(sel);
                let img_eliminadores = 0;
                for (const el of els) {
                    const oc = el.getAttribute('onclick') || '';
                    if (/galer/i.test(oc) || /registro/i.test(oc)) continue;
                    img_eliminadores++;
                }
                return img_eliminadores;
            }"""
        )
        metodos_resultados["eliminadores_img"] = n
    except Exception as e:
        metodos_resultados["eliminadores_img"] = f"err: {e}"

    try:
        n = page.evaluate(
            """() => {
                const todos = document.querySelectorAll("[id^='img'], [name^='img'], [src*='/eventos']");
                let max_id = 0;
                for (const el of todos) {
                    const id = el.id || el.name || '';
                    const m = id.match(/^img(\\d+)/);
                    if (m) {
                        const num = parseInt(m[1], 10);
                        if (num > max_id) max_id = num;
                    }
                }
                return max_id;
            }"""
        )
        metodos_resultados["id_imgN_max"] = n
    except Exception as e:
        metodos_resultados["id_imgN_max"] = f"err: {e}"

    try:
        n = page.evaluate(
            """() => {
                // /eventos, /eventos_latam y /eventos_usa
                const imgs = document.querySelectorAll("img[src*='/eventos']");
                const srcs = new Set();
                for (const im of imgs) srcs.add(im.src);
                return srcs.size;
            }"""
        )
        metodos_resultados["img_src_eventos"] = n
    except Exception as e:
        metodos_resultados["img_src_eventos"] = f"err: {e}"

    if DEBUG_DOM:
        log(f"    [DEBUG] Métodos de conteo: {metodos_resultados}")

    label_n = metodos_resultados.get("label_Imagen_N")
    id_n    = metodos_resultados.get("id_imgN_max")
    src_n   = metodos_resultados.get("img_src_eventos")
    elim_n  = metodos_resultados.get("eliminadores_img")

    candidatos = []
    if isinstance(label_n, int) and label_n > 0: candidatos.append(("label", label_n))
    if isinstance(id_n, int) and id_n > 0:       candidatos.append(("id_imgN", id_n))
    if isinstance(src_n, int) and src_n > 0:     candidatos.append(("src_eventos", src_n))
    if isinstance(elim_n, int) and elim_n > 0:   candidatos.append(("eliminadores", elim_n))

    if not candidatos:
        log(f"    ⚠ Ningún método detectó imágenes. Resultados: {metodos_resultados}")
        return -1

    valores = [v for _, v in candidatos]
    elegido_nombre, elegido = candidatos[0]
    if len(set(valores)) > 1:
        log(f"    ⚠ Conteos discrepantes: {dict(candidatos)} → uso '{elegido_nombre}'={elegido}")
    return elegido


def extraer_nombres_remotos(page: Page) -> list:
    try:
        srcs = page.evaluate(
            """() => {
                const imgs = document.querySelectorAll("img[src*='/eventos']");
                const result = [];
                for (const im of imgs) result.push(im.src);
                return result;
            }"""
        )
    except Exception as e:
        log(f"    ⚠ No pude extraer srcs remotos: {e}")
        return []

    basenames = []
    for src in srcs:
        s = src.split("?")[0].rstrip("/")
        seg = s.split("/")[-1]
        if seg:
            basenames.append(seg)
    return basenames


def verificar_orden_imagenes(remotos: list, locales: list) -> tuple:
    locales_basenames = [p.name.lower() for p in locales]
    remotos_low = [r.lower() for r in remotos]

    if not remotos_low:
        return True, 0

    n_min = min(len(remotos_low), len(locales_basenames))
    coinciden = 0
    for i in range(n_min):
        if remotos_low[i] == locales_basenames[i]:
            coinciden += 1
        else:
            break

    orden_correcto = (coinciden == len(remotos_low))
    return orden_correcto, coinciden


def eliminar_todas_imagenes(page: Page) -> bool:
    log("    🗑 Eliminando todas las imágenes existentes…")
    handler = lambda d: d.accept()
    page.on("dialog", handler)
    try:
        intentos_max = 200
        for i in range(intentos_max):
            click_ok = page.evaluate(
                """() => {
                    const sel = "[onclick*='eliminar'], [onclick*='quitar'], [onclick*='removeImg'], [onclick*='borrarImg']";
                    const els = document.querySelectorAll(sel);
                    for (const el of els) {
                        const oc = el.getAttribute('onclick') || '';
                        if (/galer/i.test(oc) || /registro/i.test(oc)) continue;
                        el.click();
                        return true;
                    }
                    return false;
                }"""
            )
            if not click_ok:
                break
            page.wait_for_timeout(400)
            if (i + 1) % 10 == 0:
                quedan = contar_imagenes_en_editor(page)
                log(f"       … {i + 1} clicks de eliminar; quedan ~{quedan}")
        else:
            log(f"    ⚠ Llegué al máximo de {intentos_max} intentos de eliminar")
    finally:
        page.remove_listener("dialog", handler)

    page.wait_for_timeout(800)
    quedan = contar_imagenes_en_editor(page)
    if quedan <= 0:
        log("    ✓ Todas las imágenes eliminadas")
        return True
    log(f"    ⚠ Quedaron {quedan} imágenes sin eliminar")
    return False


# ════════════════════════════════════════════════════════════
# AGREGAR IMÁGENES A GALERÍA EXISTENTE
# ════════════════════════════════════════════════════════════

def _slot_count_actual(page: Page) -> int:
    return page.evaluate("() => document.querySelectorAll(\"input[type='file']\").length")


def _click_boton_mas_validado(page: Page, esperado_total: int) -> bool:
    n = esperado_total - 1
    boton_id = f"img#addfm{n}"

    metodos = [
        (f"click {boton_id}",
         lambda: page.locator(boton_id).first.click(force=True, timeout=3000)),
        (f"dispatch click {boton_id}",
         lambda: page.locator(boton_id).first.dispatch_event("click")),
        (f"addImg({n}) por JS",
         lambda: page.evaluate(f"addImg({n})")),
        (f"addImg({esperado_total - 1}) por JS",
         lambda: page.evaluate(f"addImg({esperado_total - 1})")),
    ]

    for desc, accion in metodos:
        try:
            accion()
        except Exception:
            continue
        try:
            page.wait_for_function(
                f"document.querySelectorAll(\"input[type='file']\").length >= {esperado_total}",
                timeout=TIMEOUT_NUEVO_SLOT,
            )
            despues = _slot_count_actual(page)
            if despues >= esperado_total:
                return True
        except PWTimeout:
            continue

    # Último recurso: inyectar manualmente
    inyectado = page.evaluate(
        """(target) => {
            const form = document.querySelector("form");
            if (!form) return false;
            const existing = document.querySelectorAll("input[type='file']");
            if (existing.length === 0) return false;
            const ref = existing[existing.length - 1];
            const pattern = ref.name || '';
            const m = pattern.match(/^([a-zA-Z_]+)(\\d+)$/);
            let newName;
            if (m) {
                const base = m[1];
                const num = parseInt(m[2], 10) + 1;
                newName = base + num;
            } else {
                newName = "img" + target;
            }
            const newInput = document.createElement("input");
            newInput.type = "file";
            newInput.name = newName;
            newInput.className = ref.className;
            ref.parentNode.insertBefore(newInput, ref.nextSibling);
            return true;
        }""",
        esperado_total,
    )
    if inyectado:
        despues = _slot_count_actual(page)
        if despues >= esperado_total:
            log(f"    🔧 Slot {esperado_total} inyectado manualmente (último recurso)")
            return True
    return False


def _encontrar_boton_guardar(page: Page):
    candidatos = [
        "button#btnGuardar",
        "button:has-text('Guardar')",
        "input[type='submit'][value*='Guardar']",
        "input[type='button'][value*='Guardar']",
    ]
    for sel in candidatos:
        loc = page.locator(sel).first
        if loc.count() > 0:
            return loc
    return None


def agregar_imagenes_a_galeria(page: Page, edit_id: str,
                                 imagenes_faltantes: list,
                                 slot_inicial: int) -> tuple:
    n_subidas = 0
    for offset, img_path in enumerate(imagenes_faltantes):
        slot_idx_1based = slot_inicial + offset
        esperado_total  = slot_idx_1based

        actuales = _slot_count_actual(page)
        if actuales < esperado_total:
            ok = _click_boton_mas_validado(page, esperado_total)
            if not ok:
                err = (
                    f"no se pudo crear el slot {esperado_total} "
                    f"(actualmente hay {actuales} inputs file)."
                )
                return n_subidas, err

        try:
            page.locator("input[type='file']").nth(esperado_total - 1).set_input_files(
                str(img_path), timeout=15000
            )
        except Exception as e:
            return n_subidas, f"set_input_files falló en slot {esperado_total}: {type(e).__name__}: {e}"

        n_subidas += 1
        if n_subidas % 10 == 0:
            log(f"      … {n_subidas}/{len(imagenes_faltantes)} imágenes cargadas")
    return n_subidas, ""


def guardar_edicion(page: Page) -> bool:
    btn = _encontrar_boton_guardar(page)
    if btn is None:
        log("    ⚠ No encontré botón Guardar en la página de edición")
        return False

    page.once("dialog", lambda d: d.accept())
    btn.scroll_into_view_if_needed(timeout=3000)
    btn.click()
    try:
        page.wait_for_load_state("networkidle", timeout=TIMEOUT_GUARDAR)
    except PWTimeout:
        log("    ⚠ networkidle no se alcanzó al guardar; continuamos")
    time.sleep(PAUSA_TRAS_GUARDAR)
    return True


# ════════════════════════════════════════════════════════════
# MATCH DE GALERÍA EN TABLA
# ════════════════════════════════════════════════════════════

def _buscar_mejor_match(resultados: list, nombre: str, año) -> dict | None:
    """Busca el mejor resultado en la tabla para el nombre y año dados."""
    nombre_n = normaliza(nombre)
    # Priorizar coincidencias con el año correcto
    candidatos_año = [r for r in resultados if año is None or r["año"] == año]
    pool = candidatos_año if candidatos_año else resultados
    # Coincidencia exacta primero
    for r in pool:
        if normaliza(r["nombre_actual"]) == nombre_n:
            return r
    # Coincidencia parcial como fallback
    for r in pool:
        rn = normaliza(r["nombre_actual"])
        if nombre_n in rn or rn in nombre_n:
            return r
    return None


# ════════════════════════════════════════════════════════════
# CREAR GALERÍA NUEVA EN BSTELMEX
# ════════════════════════════════════════════════════════════

def crear_galeria_nueva(page: Page, nombre: str, año: int,
                        pais_bt: str, imagenes: list) -> bool:
    """
    Crea una galería desde cero en bstelmex eligiendo el país correcto.
    Devuelve True si la creación fue exitosa (todas las imágenes subidas).
    """
    log(f"    ➕ Creando galería nueva: '{nombre}' ({pais_bt}, {año})")

    # Intentar navegar al formulario de nueva galería
    nueva_url = BT_TABLA_URL.replace("inicio.php", "nueva.php")
    navegado = False
    try:
        page.goto(nueva_url, wait_until="domcontentloaded", timeout=30000)
        page.wait_for_load_state("networkidle", timeout=15000)
        if page.locator("input[name='nombre'], input[name='titulo']").count():
            navegado = True
    except Exception:
        pass

    if not navegado:
        # Intentar mediante botón en la tabla
        try:
            ir_a_tabla(page)
            btn_nueva = page.locator(
                "a:has-text('Nueva'), button:has-text('Nueva'), "
                "a:has-text('Agregar'), button:has-text('Agregar')"
            ).first
            if btn_nueva.count():
                btn_nueva.click()
                page.wait_for_load_state("networkidle", timeout=15000)
                navegado = True
        except Exception as e:
            log(f"    ❌ No pude navegar al formulario de nueva galería: {e}")
            return False

    if not navegado:
        log("    ❌ No se encontró el formulario de creación de galería")
        return False

    # Rellenar nombre de la galería
    campo_nombre = page.locator(
        "input[name='nombre'], input[name='titulo'], input[name='name']"
    ).first
    if campo_nombre.count() == 0:
        log("    ❌ No encontré campo de nombre en el formulario")
        return False
    campo_nombre.fill(nombre)

    # Seleccionar país en el dropdown
    try:
        select_pais = page.locator(
            "select[name='pais'], select[name='country'], select#pais, select#country"
        ).first
        if select_pais.count():
            try:
                select_pais.select_option(label=pais_bt)
            except Exception:
                # Intentar por valor si el label no funciona
                select_pais.select_option(value=pais_bt)
        else:
            log(f"    ⚠ No encontré selector de país; se omite")
    except Exception as e:
        log(f"    ⚠ No pude seleccionar país '{pais_bt}': {e}")

    # Rellenar año
    try:
        campo_año = page.locator(
            "input[name='año'], input[name='anio'], input[name='year'], "
            "select[name='año'], select[name='anio'], select[name='year']"
        ).first
        if campo_año.count():
            tag = campo_año.evaluate("el => el.tagName.toLowerCase()")
            if tag == "select":
                campo_año.select_option(str(año))
            else:
                campo_año.fill(str(año))
    except Exception as e:
        log(f"    ⚠ No pude rellenar año {año}: {e}")

    if SOLO_LISTAR or MODO_PRUEBA:
        log("    🔬 [MODO_PRUEBA/SOLO_LISTAR] Se omite la creación real")
        return False

    # Subir imágenes en lotes
    total = len(imagenes)
    subidas_total = 0
    lote_num = 0
    edit_id_nuevo = None

    while subidas_total < total:
        lote = imagenes[subidas_total: subidas_total + LOTE_MAX]
        lote_num += 1
        log(f"    📦 Lote {lote_num}: {len(lote)} imágenes "
            f"({subidas_total + 1}–{subidas_total + len(lote)}/{total})")

        n_sub, err = agregar_imagenes_a_galeria(
            page, edit_id_nuevo or "", lote,
            slot_inicial=subidas_total + 1
        )
        subidas_total += n_sub

        if err:
            log(f"    ⚠ Error en lote {lote_num}: {err}")
            break

        ok = guardar_edicion(page)
        if not ok:
            log(f"    ❌ No pude guardar el lote {lote_num}")
            return False

        if subidas_total < total:
            # Reabrir editor para el siguiente lote
            ir_a_tabla(page)
            resultados = buscar_en_tabla(page, nombre[:40])
            match = _buscar_mejor_match(resultados, nombre, año) if resultados else None
            if not match:
                log(f"    ❌ No encontré '{nombre}' tras guardar lote {lote_num}")
                return False
            edit_id_nuevo = match["edit_id"]
            if not _abrir_editor_galeria(page, edit_id_nuevo):
                return False

    if subidas_total == total:
        log(f"    ✓ Galería '{nombre}' creada con {subidas_total} imágenes")
        return True
    else:
        log(f"    ⚠ Galería '{nombre}' creada parcialmente ({subidas_total}/{total})")
        return False


# ════════════════════════════════════════════════════════════
# PROCESAR UNA GALERÍA (verificar y completar)
# ════════════════════════════════════════════════════════════

def procesar_galeria(page: Page, galeria_dir: Path, pais_clave: str,
                     pais_bt: str, fechas_pais: dict) -> str:
    """
    Verifica si la galería está completa en bstelmex y la completa si no.
    Retorna: 'ok' | 'completada' | 'no_encontrada' | 'incompleta' | 'error' | 'ignorada'
    """
    nombre = galeria_dir.name

    if PATRON_IGNORAR.search(nombre):
        log(f"  ⤸ Ignorando (patrón _borrar): {nombre}")
        return "ignorada"

    imagenes = listar_imagenes(galeria_dir)
    n_local = len(imagenes)
    if n_local == 0:
        log(f"  ⚠ Carpeta vacía, se omite: {nombre}")
        return "ignorada"

    año, fuente_año = resolver_año(nombre, fechas_pais)
    log(f"\n  📁 {nombre}  ({n_local} imgs locales | año={año or '?'} [{fuente_año}])")

    # Buscar galería en la tabla de bstelmex
    ir_a_tabla(page)
    query = nombre[:40]
    resultados = buscar_en_tabla(page, query)
    match = _buscar_mejor_match(resultados, nombre, año) if resultados else None

    # ── Galería no encontrada ──────────────────────────────────
    if match is None:
        log(f"  ❓ No encontrada en bstelmex: '{nombre}'")
        registrar_no_encontrada(nombre, pais_clave)

        if SOLO_LISTAR or MODO_PRUEBA:
            return "no_encontrada"

        ok = crear_galeria_nueva(
            page, nombre, año or datetime.now().year, pais_bt, imagenes
        )
        return "completada" if ok else "no_encontrada"

    # ── Galería encontrada ─────────────────────────────────────
    edit_id = match["edit_id"]
    log(f"  ✓ Encontrada: '{match['nombre_actual']}' (id={edit_id}, año={match['año']})")

    if not _abrir_editor_galeria(page, edit_id):
        registrar_error(nombre, "No pude abrir el editor")
        return "error"

    n_remoto = contar_imagenes_en_editor(page)
    log(f"    Imágenes remotas: {n_remoto}  |  locales: {n_local}")

    if n_remoto >= n_local:
        log(f"  ✅ Galería completa ({n_remoto}/{n_local})")
        return "ok"

    # ── Faltan imágenes ────────────────────────────────────────
    if SOLO_LISTAR:
        log(f"  ⚠ [SOLO_LISTAR] Faltan {n_local - n_remoto} imágenes")
        registrar_incompleta(nombre, pais_clave, n_remoto, n_local, "solo_listar")
        return "incompleta"

    # Verificar que el orden de las existentes sea correcto
    remotos = extraer_nombres_remotos(page)
    orden_ok, n_coinciden = verificar_orden_imagenes(remotos, imagenes)

    if not orden_ok and n_remoto > 0:
        log(f"    ⚠ Orden roto: solo {n_coinciden}/{n_remoto} remotas coinciden con locales")
        registrar_orden_roto(nombre, pais_clave, ACCION_SI_ORDEN_ROTO,
                             f"{n_coinciden}/{n_remoto} coinciden")

        if ACCION_SI_ORDEN_ROTO == "abortar":
            registrar_incompleta(nombre, pais_clave, n_remoto, n_local,
                                 "orden_roto_abortar")
            return "incompleta"

        elif ACCION_SI_ORDEN_ROTO == "eliminar_y_resubir":
            ok_elim = eliminar_todas_imagenes(page)
            if not ok_elim:
                log("    ⚠ Algunas imágenes no fueron eliminadas; se intenta guardar de todos modos")
            guardar_edicion(page)
            # Reabrir el editor con la galería ya vaciada
            ir_a_tabla(page)
            res2 = buscar_en_tabla(page, query)
            m2 = _buscar_mejor_match(res2, nombre, año) if res2 else None
            if not m2 or not _abrir_editor_galeria(page, m2["edit_id"]):
                registrar_error(nombre, "No pude reabrir editor tras eliminar imágenes")
                return "error"
            edit_id = m2["edit_id"]
            n_remoto = 0  # Se eliminaron todas; hay que subir todo desde cero

        # "agregar_faltantes" cae directo al flujo de subida

    # ── Subida en lotes ────────────────────────────────────────
    n_antes = n_remoto
    imagenes_faltantes = imagenes[n_remoto:]
    subidas_total = 0
    ciclo = 0

    while imagenes_faltantes and ciclo < MAX_CICLOS_POR_GALERIA:
        ciclo += 1
        lote = imagenes_faltantes[:LOTE_MAX]
        slot_inicial = n_remoto + 1

        log(f"    📦 Lote {ciclo}/{MAX_CICLOS_POR_GALERIA}: "
            f"{len(lote)} imgs (slots {slot_inicial}–{slot_inicial + len(lote) - 1})")

        if MODO_PRUEBA:
            log(f"    🔬 [MODO_PRUEBA] Subida omitida")
            break

        n_sub, err = agregar_imagenes_a_galeria(page, edit_id, lote, slot_inicial)
        subidas_total += n_sub

        if err:
            log(f"    ⚠ Error en lote {ciclo}: {err}")
            registrar_error(nombre, f"lote {ciclo}: {err}")
            break

        ok = guardar_edicion(page)
        if not ok:
            registrar_error(nombre, f"No pude guardar lote {ciclo}")
            break

        n_remoto += n_sub
        imagenes_faltantes = imagenes_faltantes[n_sub:]

        if imagenes_faltantes:
            # Reabrir editor para continuar con el siguiente lote
            ir_a_tabla(page)
            res3 = buscar_en_tabla(page, query)
            m3 = _buscar_mejor_match(res3, nombre, año) if res3 else None
            if not m3:
                log(f"    ⚠ No encontré '{nombre}' en tabla tras lote {ciclo}")
                break
            edit_id = m3["edit_id"]
            if not _abrir_editor_galeria(page, edit_id):
                log(f"    ⚠ No pude reabrir editor tras lote {ciclo}")
                break

    # Verificación final
    if not MODO_PRUEBA:
        n_despues = contar_imagenes_en_editor(page)
    else:
        n_despues = n_remoto

    log(f"    📊 {n_antes} → {n_despues} (local={n_local})")

    if n_despues >= n_local:
        registrar_completada(nombre, pais_clave, n_antes, n_despues, n_local)
        log(f"  ✅ Galería completada: '{nombre}'")
        return "completada"
    else:
        motivo = f"tras {ciclo} lotes, {subidas_total} subidas"
        registrar_incompleta(nombre, pais_clave, n_despues, n_local, motivo)
        log(f"  ⚠ Galería incompleta: '{nombre}' ({n_despues}/{n_local}) — {motivo}")
        return "incompleta"


# ════════════════════════════════════════════════════════════
# PROCESAR UN PAÍS COMPLETO
# ════════════════════════════════════════════════════════════

def procesar_pais(page: Page, pais_clave: str, cfg: dict, fechas_pais: dict,
                  lista_blanca_norm: set, filtro_log_norm: set) -> dict:
    """Recorre todas las galerías locales de un país y las verifica/completa."""
    stats: dict = defaultdict(int)

    # Resolver directorio local según estructura plana o anidada
    if cfg.get("usa_estructura_plana", False):
        base_dir = LOCAL_DIR_EVENTOS_USA
    else:
        carpeta = cfg.get("carpeta_local", pais_clave)
        base_dir = LOCAL_DIR_EVENTOS_LATAM / carpeta

    if not base_dir.exists():
        log(f"  ⚠ Carpeta local no existe, se omite: {base_dir}")
        return stats

    log(f"\n{'═' * 62}")
    log(f"🌎  PAÍS: {pais_clave.upper()}  ({cfg['pais_bt']})  —  {base_dir}")
    log(f"{'═' * 62}")

    galerias = sorted(
        d for d in base_dir.iterdir()
        if d.is_dir() and not PATRON_IGNORAR.search(d.name)
    )

    if not galerias:
        log(f"  ⚠ Sin carpetas de galerías en {base_dir}")
        return stats

    # Aplicar filtros opcionales
    if lista_blanca_norm:
        galerias = [g for g in galerias if normaliza(g.name) in lista_blanca_norm]
        log(f"  📋 Lista blanca activa → {len(galerias)} galerías")

    if filtro_log_norm:
        galerias = [g for g in galerias if normaliza(g.name) in filtro_log_norm]
        log(f"  📋 Filtro por log activo → {len(galerias)} galerías")

    total = len(galerias)
    log(f"  Total a procesar: {total} galerías\n")

    for i, galeria_dir in enumerate(galerias, 1):
        log(f"  [{i:>3}/{total}] {'─' * 40}")
        try:
            resultado = procesar_galeria(
                page, galeria_dir, pais_clave, cfg["pais_bt"], fechas_pais
            )
            stats[resultado] += 1
        except Exception as e:
            log(f"  ❌ Error inesperado en '{galeria_dir.name}': {type(e).__name__}: {e}")
            registrar_error(f"{pais_clave}/{galeria_dir.name}", str(e))
            stats["error"] += 1

        time.sleep(PAUSA_ENTRE_GALERIAS)

    return dict(stats)


# ════════════════════════════════════════════════════════════
# REPORTE FINAL EN TEXTO
# ════════════════════════════════════════════════════════════

def escribir_reporte(stats_por_pais: dict, t_inicio: datetime):
    cols = ["ok", "completada", "no_encontrada", "incompleta", "error", "ignorada"]
    ancho_col = 14
    sep = "─" * (26 + ancho_col * len(cols))

    header = f"{'País':<25} " + "".join(f"{c:>{ancho_col}}" for c in cols)
    lines = [
        f"Reporte de verificación por países",
        f"Generado : {_ts()}",
        f"Duración : {str(datetime.now() - t_inicio).split('.')[0]}",
        "",
        header,
        sep,
    ]

    totales: dict = defaultdict(int)
    for pais, st in stats_por_pais.items():
        for k, v in st.items():
            totales[k] += v
        fila = f"{pais:<25} " + "".join(f"{st.get(c, 0):>{ancho_col}}" for c in cols)
        lines.append(fila)

    lines += [
        sep,
        f"{'TOTAL':<25} " + "".join(f"{totales.get(c, 0):>{ancho_col}}" for c in cols),
    ]

    reporte_str = "\n".join(lines)
    log("\n" + reporte_str)

    try:
        REPORTE_TXT.write_text(reporte_str + "\n", encoding="utf-8")
        log(f"\n💾 Reporte guardado en: {REPORTE_TXT}")
    except Exception as e:
        log(f"  ⚠ No pude escribir el reporte: {e}")

    # También agregar al log de reporte continuo
    _append_log(
        LOG_REPORTE,
        "# Historial de ejecuciones\n",
        reporte_str + "\n" + "═" * 70,
    )


# ════════════════════════════════════════════════════════════
# PUNTO DE ENTRADA PRINCIPAL
# ════════════════════════════════════════════════════════════

def main():
    t_inicio = datetime.now()
    log(f"╔══ Inicio verificación por países: {_ts()} ══╗")
    log(f"  MODO_PRUEBA      = {MODO_PRUEBA}")
    log(f"  SOLO_LISTAR      = {SOLO_LISTAR}")
    log(f"  LOTE_MAX         = {LOTE_MAX}")
    log(f"  MAX_CICLOS       = {MAX_CICLOS_POR_GALERIA}")
    log(f"  ACCION_ORDEN_ROTO= {ACCION_SI_ORDEN_ROTO}")

    # Determinar qué países procesar
    if PAISES_A_PROCESAR is None:
        paises = list(PAISES_CONFIG.keys())
    else:
        paises = [p for p in PAISES_CONFIG if p in PAISES_A_PROCESAR]

    if not paises:
        log("  ❌ No hay países a procesar. Revisa PAISES_A_PROCESAR.")
        return

    log(f"  Países: {paises}")

    # Construir set normalizado de lista blanca
    lista_blanca_norm: set = set()
    if LISTA_BLANCA:
        lista_blanca_norm = {normaliza(n) for n in LISTA_BLANCA}
        log(f"  Lista blanca ({len(lista_blanca_norm)} entradas): {LISTA_BLANCA}")

    # Construir filtro desde log previo
    filtro_log_norm: set = set()
    if FILTRAR_POR_LOG:
        filtro_log_norm = cargar_filtro_desde_log(Path(FILTRAR_POR_LOG))
        log(f"  Filtro por log: {len(filtro_log_norm)} nombres cargados de {FILTRAR_POR_LOG}")

    # Obtener fechas remotas via SFTP (o caché)
    fechas_por_pais = obtener_fechas_remotas(paises)

    stats_por_pais: dict = {}

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=False, slow_mo=50)
        context: BrowserContext = browser.new_context(
            viewport={"width": 1280, "height": 900}
        )
        page: Page = context.new_page()

        try:
            login_bienestartelmex(page)

            for pais_clave in paises:
                cfg = PAISES_CONFIG[pais_clave]
                fechas_pais = fechas_por_pais.get(pais_clave, {})
                stats = procesar_pais(
                    page, pais_clave, cfg, fechas_pais,
                    lista_blanca_norm, filtro_log_norm,
                )
                stats_por_pais[pais_clave] = stats

        except KeyboardInterrupt:
            log("\n⚠ Ejecución interrumpida manualmente (Ctrl+C)")
        except Exception as e:
            log(f"\n❌ Error fatal en main: {type(e).__name__}: {e}")
            registrar_error("main", str(e))
        finally:
            try:
                context.close()
                browser.close()
            except Exception:
                pass

    escribir_reporte(stats_por_pais, t_inicio)
    log(f"╚══ Fin: {_ts()} ══╝")


if __name__ == "__main__":
    main()