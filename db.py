"""Base de datos (SQLite) y copias de seguridad de AP ADMIN."""
import os
import re
import sqlite3
import glob
from datetime import datetime, timedelta

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get("AP_DATA_DIR", os.path.join(BASE_DIR, "data"))
DB_PATH = os.path.join(DATA_DIR, "ap_admin.db")
BACKUP_DIR = os.path.join(DATA_DIR, "backups")
BACKUP_RE = re.compile(r"^ap_admin_\d{8}_\d{6}_(auto|manual|previa)\.db$")

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY, email TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS login_attempts(
  id INTEGER PRIMARY KEY, clave TEXT NOT NULL, ts REAL NOT NULL);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS categorias(
  id INTEGER PRIMARY KEY, tipo TEXT NOT NULL, nombre TEXT NOT NULL, UNIQUE(tipo, nombre));
CREATE TABLE IF NOT EXISTS insumos(
  id INTEGER PRIMARY KEY, nombre TEXT NOT NULL, marca TEXT, categoria TEXT, unidad TEXT NOT NULL,
  cantidad_disponible REAL NOT NULL DEFAULT 0, costo_unitario REAL, stock_minimo REAL NOT NULL DEFAULT 0,
  proveedor TEXT, observaciones TEXT, activo INTEGER NOT NULL DEFAULT 1,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS compras(
  id INTEGER PRIMARY KEY, insumo_id INTEGER NOT NULL, insumo_nombre TEXT NOT NULL, fecha TEXT NOT NULL,
  precio_total REAL NOT NULL, cantidad REAL NOT NULL, unidad TEXT, costo_unitario REAL NOT NULL,
  proveedor TEXT, observaciones TEXT, gasto_id INTEGER);
CREATE TABLE IF NOT EXISTS gastos(
  id INTEGER PRIMARY KEY, fecha TEXT NOT NULL, descripcion TEXT NOT NULL, categoria TEXT,
  importe REAL NOT NULL, proveedor TEXT, medio_pago TEXT, tipo TEXT NOT NULL DEFAULT 'variable',
  observaciones TEXT, compra_id INTEGER);
CREATE TABLE IF NOT EXISTS servicios(
  id INTEGER PRIMARY KEY, nombre TEXT NOT NULL, descripcion TEXT, grupo TEXT NOT NULL DEFAULT 'otros',
  duracion_min REAL, precio_actual REAL, margen REAL, gasto_general_manual REAL,
  activo INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS receta(
  id INTEGER PRIMARY KEY, servicio_id INTEGER NOT NULL, rol TEXT NOT NULL, insumo_id INTEGER,
  cantidad REAL, estimado INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS precios_hist(
  id INTEGER PRIMARY KEY, servicio_id INTEGER, servicio_nombre TEXT, fecha TEXT,
  precio_anterior REAL, precio_nuevo REAL, motivo TEXT);
CREATE TABLE IF NOT EXISTS ingresos(
  id INTEGER PRIMARY KEY, fecha TEXT NOT NULL, servicio_id INTEGER, servicio_nombre TEXT NOT NULL,
  clienta TEXT, cantidad INTEGER NOT NULL DEFAULT 1, importe REAL NOT NULL, descuento REAL NOT NULL DEFAULT 0,
  cobrado REAL NOT NULL DEFAULT 0, medio_pago TEXT, observaciones TEXT,
  costo_materiales REAL NOT NULL DEFAULT 0, materiales_estimado INTEGER NOT NULL DEFAULT 0,
  descontar_stock INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS consumos(
  id INTEGER PRIMARY KEY, ingreso_id INTEGER NOT NULL, insumo_id INTEGER, insumo_nombre TEXT NOT NULL,
  unidad TEXT, cantidad REAL NOT NULL, costo REAL NOT NULL, estimado INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS gastos_generales(
  id INTEGER PRIMARY KEY, concepto TEXT NOT NULL, importe_mensual REAL NOT NULL,
  estimado INTEGER NOT NULL DEFAULT 1, observaciones TEXT);
CREATE TABLE IF NOT EXISTS ref_laboral(
  id INTEGER PRIMARY KEY, fuente TEXT, url TEXT, fecha_publicacion TEXT, fecha_vigencia TEXT,
  fecha_consulta TEXT, convenio TEXT, categoria TEXT, sueldo_mensual REAL, adicionales REAL,
  no_remunerativo REAL, horas_semanales REAL, vigente INTEGER NOT NULL DEFAULT 0, notas TEXT);
CREATE TABLE IF NOT EXISTS deuda_categorias(
  id INTEGER PRIMARY KEY, nombre TEXT NOT NULL UNIQUE COLLATE NOCASE);
CREATE TABLE IF NOT EXISTS deudas(
  id INTEGER PRIMARY KEY, nombre TEXT NOT NULL, acreedor TEXT NOT NULL, categoria_id INTEGER, categoria_previa TEXT,
  ambito TEXT NOT NULL DEFAULT 'negocio', descripcion TEXT, total REAL, cuotas_total INTEGER NOT NULL, valor_cuota REAL,
  fecha_inicio TEXT, observaciones TEXT, tratamiento TEXT NOT NULL DEFAULT 'sin_gasto', gasto_id INTEGER,
  gasto_categoria TEXT, creada TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS cuotas(
  id INTEGER PRIMARY KEY, deuda_id INTEGER NOT NULL, numero INTEGER NOT NULL, importe REAL NOT NULL,
  vencimiento TEXT NOT NULL, estado TEXT NOT NULL DEFAULT 'pendiente', pagada_en TEXT, importe_pagado REAL,
  medio_pago TEXT, observaciones TEXT, pago_previo INTEGER NOT NULL DEFAULT 0, gasto_vinculado_id INTEGER,
  gasto_creado_id INTEGER);
CREATE TABLE IF NOT EXISTS deuda_historial(
  id INTEGER PRIMARY KEY, deuda_id INTEGER NOT NULL, momento TEXT NOT NULL, tipo TEXT NOT NULL, detalle TEXT,
  importe REAL, saldo_posterior REAL);
CREATE INDEX IF NOT EXISTS i_cuo_deuda ON cuotas(deuda_id, numero);
CREATE INDEX IF NOT EXISTS i_cuo_venc ON cuotas(vencimiento);
CREATE INDEX IF NOT EXISTS i_ing_fecha ON ingresos(fecha);
CREATE TABLE IF NOT EXISTS gasto_compras(
  id INTEGER PRIMARY KEY, fecha TEXT NOT NULL, proveedor TEXT, medio_pago TEXT, observaciones TEXT,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS gasto_items(
  id INTEGER PRIMARY KEY, gc_id INTEGER NOT NULL, nombre TEXT NOT NULL, categoria TEXT,
  precio_unit REAL NOT NULL, cantidad REAL NOT NULL, subtotal REAL NOT NULL,
  insumo_id INTEGER, factor REAL NOT NULL DEFAULT 1, compra_id INTEGER, gasto_id INTEGER);
CREATE INDEX IF NOT EXISTS i_gi_gc ON gasto_items(gc_id);
CREATE INDEX IF NOT EXISTS i_gi_compra ON gasto_items(compra_id);
CREATE INDEX IF NOT EXISTS i_gi_gasto ON gasto_items(gasto_id);
CREATE INDEX IF NOT EXISTS i_gas_fecha ON gastos(fecha);
CREATE INDEX IF NOT EXISTS i_com_ins ON compras(insumo_id, fecha);
CREATE INDEX IF NOT EXISTS i_con_ing ON consumos(ingreso_id);
CREATE INDEX IF NOT EXISTS i_rec_serv ON receta(servicio_id);
"""

CATS_GASTO = ["Materiales", "Alquiler", "Luz", "Agua", "Internet", "Mantenimiento",
              "Limpieza", "Equipamiento", "Publicidad", "Otros"]
CATS_MATERIAL = ["Geles", "Esmaltes", "Preparadores", "Limas y pulido", "Moldes y tips",
                 "Acrílico", "Pedicuría", "Descartables", "Otros"]
ROLES = {
    "semipermanente": ["Base", "Esmalte", "Top coat", "Primer", "Deshidratador", "Lima", "Algodón", "Otros"],
    "capping": ["Preparadores", "Base", "Gel constructor", "Top coat", "Lima", "Otros"],
    "esculpidas": ["Preparadores", "Moldes o tips", "Gel o acrílico", "Top coat", "Limas", "Otros"],
    "pies": ["Productos específicos de pedicuría", "Descartables", "Otros"],
    "otros": ["Otros"],
}
GRUPOS = {"semipermanente": "Semipermanente", "capping": "Capping", "esculpidas": "Esculpidas",
          "pies": "Pies", "otros": "Otros"}
MEDIOS_PAGO = ["Efectivo", "Transferencia", "Mercado Pago", "Tarjeta de débito", "Tarjeta de crédito", "Otro"]
SERVICIOS_INICIALES = [("Semipermanente manos", "semipermanente"), ("Semipermanente pies", "pies"),
                       ("Capping", "capping"), ("Esculpidas", "esculpidas")]


def connect(path=None):
    c = sqlite3.connect(path or DB_PATH, timeout=20)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    c.execute("PRAGMA journal_mode=WAL")
    return c


def init_db():
    os.makedirs(DATA_DIR, exist_ok=True)
    os.makedirs(BACKUP_DIR, exist_ok=True)
    c = connect()
    c.executescript(SCHEMA)
    if c.execute("SELECT COUNT(*) FROM categorias").fetchone()[0] == 0:
        c.executemany("INSERT INTO categorias(tipo,nombre) VALUES('gasto',?)", [(x,) for x in CATS_GASTO])
        c.executemany("INSERT INTO categorias(tipo,nombre) VALUES('material',?)", [(x,) for x in CATS_MATERIAL])
    if c.execute("SELECT COUNT(*) FROM servicios").fetchone()[0] == 0:
        # Solo los nombres que indicaste: sin precios, duraciones ni consumos inventados.
        c.executemany("INSERT INTO servicios(nombre,grupo) VALUES(?,?)", SERVICIOS_INICIALES)
    defaults = {"studio_nombre": "AP NAILS STUDIO", "moneda": "ARS", "mostrar_decimales": "si",
                "gg_criterio": "horas", "medios_pago": "\n".join(MEDIOS_PAGO)}
    for g, lst in ROLES.items():
        defaults["roles_" + g] = "\n".join(lst)
    for k, v in defaults.items():
        c.execute("INSERT OR IGNORE INTO settings(key,value) VALUES(?,?)", (k, v))
    if c.execute("SELECT COUNT(*) FROM ref_laboral").fetchone()[0] == 0:
        # Dato real y verificado, pero VENCIDO: queda como antecedente, no se usa en cálculos.
        c.execute(
            """INSERT INTO ref_laboral(fuente,url,fecha_publicacion,fecha_vigencia,fecha_consulta,convenio,
               categoria,sueldo_mensual,vigente,notas) VALUES(?,?,?,?,?,?,?,?,0,?)""",
            ("InfoLEG - Acuerdo salarial N° 2131/25 (FeNTPEA y cámaras empresarias)",
             "https://servicios.infoleg.gob.ar/infolegInternet/anexos/420000-424999/420174/disp1700.pdf",
             "2025-04-14", "2025-06-30", "2026-12-07",
             "CCT 730/15 - Peluquería, Estética y Afines", "Manicura", 207715,
             "ANTECEDENTE VENCIDO. Sueldo básico de junio 2025 (último mes del acuerdo, vigencia hasta el "
             "30/06/2025). No incluye adicionales ni no remunerativos y la jornada no figura en el acuerdo. "
             "Falta cargar la escala vigente a diciembre 2026: consultá al sindicato (FeNTPEA) o al "
             "Boletín Oficial y reemplazá este registro."))
    c.commit()
    migrar(c)
    c.close()


# ---------------------------------------------------------------- versiones de la base
# Cada cambio de estructura (agregar una columna, etc.) se escribe acá como una migración numerada.
# Se aplican una sola vez, en orden, y ANTES se guarda una copia «previa» automática.
# Formato: (versión, descripción, función(conexión))
def _mig_web_turnos(c):
    """Versión 2: tablas para revisar los ingresos que llegan de la web de turnos. Solo agrega tablas nuevas."""
    c.execute("""CREATE TABLE IF NOT EXISTS web_cobros(
      id INTEGER PRIMARY KEY, web_id INTEGER NOT NULL UNIQUE, fecha TEXT NOT NULL, importe REAL NOT NULL,
      medio TEXT, categoria TEXT, descripcion TEXT, turno_id INTEGER, turno_fecha TEXT, servicio_web_id INTEGER,
      servicio_web TEXT, clienta TEXT, estado TEXT NOT NULL DEFAULT 'pendiente', ingreso_id INTEGER,
      aviso TEXT, nota TEXT, visto TEXT, resuelto TEXT)""")
    c.execute("""CREATE TABLE IF NOT EXISTS web_realizados(
      id INTEGER PRIMARY KEY, turno_id INTEGER NOT NULL UNIQUE, fecha TEXT NOT NULL, hora TEXT, servicio_web_id INTEGER,
      servicio_web TEXT, clienta TEXT, precio_final REAL, cobrado_web REAL, saldo_sin_cobrar REAL,
      estado TEXT NOT NULL DEFAULT 'pendiente', ingreso_id INTEGER, aviso TEXT, nota TEXT, visto TEXT, resuelto TEXT)""")
    c.execute("""CREATE TABLE IF NOT EXISTS web_servicios(
      web_id INTEGER PRIMARY KEY, nombre TEXT NOT NULL, categoria TEXT, activo INTEGER DEFAULT 1, precio REAL,
      servicio_id INTEGER)""")
    c.execute("""CREATE TABLE IF NOT EXISTS web_sync_log(
      id INTEGER PRIMARY KEY, cuando TEXT NOT NULL, ok INTEGER NOT NULL, nuevos INTEGER DEFAULT 0,
      cambios INTEGER DEFAULT 0, detalle TEXT)""")
    c.execute("CREATE INDEX IF NOT EXISTS i_wc_estado ON web_cobros(estado, fecha)")
    c.execute("CREATE INDEX IF NOT EXISTS i_wr_estado ON web_realizados(estado, fecha)")


def _mig_esculpidas_en_pies(c):
    """Versión 3: agrega «Esculpidas en pies» (servicio de la web) VACÍO: sin precio, duración ni materiales inventados.
    Solo si no existe uno con ese nombre. No renombra, no borra ni toca ningún otro servicio."""
    if not c.execute("SELECT 1 FROM servicios WHERE nombre=? COLLATE NOCASE", ("Esculpidas en pies",)).fetchone():
        c.execute("INSERT INTO servicios(nombre,grupo) VALUES(?,?)", ("Esculpidas en pies", "esculpidas"))


def _mig_inventario(c):
    """Versión 4: «presentación» del insumo y registro de cambios manuales de precio (el historial de compras no se toca)."""
    agregar_columna(c, "insumos", "presentacion", "TEXT")
    c.execute("""CREATE TABLE IF NOT EXISTS insumo_precios(
      id INTEGER PRIMARY KEY, insumo_id INTEGER NOT NULL, fecha TEXT NOT NULL, costo_unitario REAL NOT NULL,
      origen TEXT NOT NULL DEFAULT 'manual', nota TEXT, creado TEXT DEFAULT CURRENT_TIMESTAMP)""")
    c.execute("CREATE INDEX IF NOT EXISTS i_ip_insumo ON insumo_precios(insumo_id, fecha)")


def _mig_presentacion(c):
    """Versión 5: contenido por envase (insumos) y envases comprados (compras). Solo agrega columnas vacías:
    el stock y los costos siguen guardados en la unidad de medida, así que nada existente cambia."""
    agregar_columna(c, "insumos", "contenido_envase", "REAL")
    agregar_columna(c, "insumos", "envase", "TEXT")
    agregar_columna(c, "compras", "envases", "REAL")


MIGRACIONES = [(2, "Ingresos de la web de turnos (revisión manual)", _mig_web_turnos),
               (3, "Servicio «Esculpidas en pies» (vacío)", _mig_esculpidas_en_pies),
               (4, "Inventario: presentación y ajustes manuales de precio", _mig_inventario),
               (5, "Inventario: contenido por envase y envases en stock", _mig_presentacion)]
VERSION_BASE = 1


def version_actual(c):
    c.execute("CREATE TABLE IF NOT EXISTS schema_version(version INTEGER NOT NULL, aplicada TEXT, descripcion TEXT)")
    r = c.execute("SELECT MAX(version) FROM schema_version").fetchone()[0]
    return r or 0


def version_objetivo():
    return max([VERSION_BASE] + [m[0] for m in MIGRACIONES])


def migrar(c, con_copia=True):
    """Pone la base al día. No toca datos si no hay nada pendiente. Devuelve las versiones aplicadas."""
    ver = version_actual(c)
    if ver == 0:  # base existente (o nueva): se toma como punto de partida
        c.execute("INSERT INTO schema_version VALUES(?,?,?)",
                  (VERSION_BASE, datetime.now().isoformat(timespec="seconds"), "Estructura base"))
        c.commit()
        ver = VERSION_BASE
    pend = sorted((m for m in MIGRACIONES if m[0] > ver), key=lambda m: m[0])
    if not pend:
        return []
    c.commit()
    if con_copia and c.execute("SELECT COUNT(*) FROM users").fetchone()[0] > 0:
        make_backup("previa")  # red de seguridad antes de tocar la estructura
    hechas = []
    for v, desc, fn in pend:
        try:
            fn(c)
            c.execute("INSERT INTO schema_version VALUES(?,?,?)", (v, datetime.now().isoformat(timespec="seconds"), desc))
            c.commit()
        except Exception as e:
            c.rollback()
            raise RuntimeError("No se pudo aplicar el cambio de estructura %s (%s): %s. La base quedó como estaba."
                               % (v, desc, e))
        hechas.append(v)
    return hechas


def agregar_columna(c, tabla, columna, definicion):
    """Ayuda para migraciones: agrega una columna solo si todavía no existe."""
    cols = {r[1] for r in c.execute("PRAGMA table_info(%s)" % tabla)}
    if columna not in cols:
        c.execute("ALTER TABLE %s ADD COLUMN %s %s" % (tabla, columna, definicion))


# ---------------------------------------------------------------- copias de seguridad
def make_backup(kind="manual"):
    os.makedirs(BACKUP_DIR, exist_ok=True)
    ts = datetime.now()
    while True:  # nunca pisa una copia existente (si coincide el segundo, usa el siguiente)
        name = "ap_admin_%s_%s.db" % (ts.strftime("%Y%m%d_%H%M%S"), kind)
        dest = os.path.join(BACKUP_DIR, name)
        if not os.path.exists(dest):
            break
        ts += timedelta(seconds=1)
    src = connect()
    dst = sqlite3.connect(dest)
    src.backup(dst)
    dst.close()
    src.close()
    ok, msg = verificar_copia(dest)
    if not ok:
        os.remove(dest)
        raise RuntimeError("La copia no pasó la verificación (%s) y se descartó." % msg)
    if kind == "auto":
        autos = sorted(glob.glob(os.path.join(BACKUP_DIR, "ap_admin_*_auto.db")))
        for old in autos[:-30]:
            os.remove(old)
    return name


def verificar_copia(path):
    """Abre la copia y comprueba que esté sana y completa. Devuelve (ok, mensaje)."""
    try:
        cx = sqlite3.connect(path)
        try:
            if cx.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                return False, "integridad"
            tablas = {r[0] for r in cx.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            falta = {"users", "ingresos", "gastos", "insumos", "settings"} - tablas
            if falta:
                return False, "faltan tablas: " + ", ".join(sorted(falta))
            return True, "ok"
        finally:
            cx.close()
    except sqlite3.Error as e:
        return False, str(e)


def estado_sistema():
    """Datos para mostrar en Configuración: dónde se guardan los datos y cómo están las copias."""
    c = connect()
    try:
        ver = version_actual(c)
    finally:
        c.close()
    bks = list_backups()
    return {"persistente": bool(os.environ.get("AP_DATA_DIR")), "carpeta": DATA_DIR, "version": ver,
            "kb": round(os.path.getsize(DB_PATH) / 1024) if os.path.isfile(DB_PATH) else 0,
            "n_copias": len(bks), "ultima_copia": bks[0]["fecha"] if bks else None}


def list_backups():
    out = []
    for p in sorted(glob.glob(os.path.join(BACKUP_DIR, "ap_admin_*.db")), reverse=True):
        n = os.path.basename(p)
        if BACKUP_RE.match(n):
            out.append({"nombre": n, "kb": round(os.path.getsize(p) / 1024),
                        "fecha": datetime.strptime(n[9:24], "%Y%m%d_%H%M%S"), "tipo": n[25:-3]})
    return out


def has_backup_today():
    return bool(glob.glob(os.path.join(BACKUP_DIR, "ap_admin_%s_*_auto.db" % datetime.now().strftime("%Y%m%d"))))


def restore_backup(name):
    if not BACKUP_RE.match(name):
        raise ValueError("Nombre de copia inválido")
    path = os.path.join(BACKUP_DIR, name)
    if not os.path.isfile(path):
        raise ValueError("La copia no existe")
    chk = sqlite3.connect(path)
    try:
        tablas = {r[0] for r in chk.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        chk.close()
    if not {"users", "ingresos", "gastos", "insumos"} <= tablas:
        raise ValueError("El archivo no es una copia válida de AP ADMIN")
    make_backup("previa")  # red de seguridad antes de pisar los datos
    src = sqlite3.connect(path)
    dst = connect()
    src.backup(dst)
    src.close()
    dst.executescript(SCHEMA)  # copias viejas: agrega tablas de módulos nuevos sin tocar los datos
    dst.commit()
    migrar(dst, con_copia=False)  # y las pone a la versión actual (la copia «previa» ya se hizo arriba)
    dst.close()
