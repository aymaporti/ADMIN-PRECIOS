"""AP ADMIN - administración privada de AP NAILS STUDIO."""
import csv
import hmac
import io
import os
import re
import secrets
import sys
import time
from datetime import date, datetime, timedelta
from functools import wraps
from zoneinfo import ZoneInfo

from flask import (Flask, Response, abort, flash, g, redirect, render_template, request, send_file,
                   session, url_for)
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

import db as dbm

TZ = ZoneInfo("America/Argentina/Buenos_Aires")
MESES = ["", "enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre",
         "octubre", "noviembre", "diciembre"]
SEMANAS_POR_MES = 52 / 12


# ============================================================ app y seguridad
def create_app():
    app = Flask(__name__)
    dbm.init_db()
    app.config["SECRET_KEY"] = _secret_key()
    app.config.update(
        SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.environ.get("AP_COOKIE_SECURE", "0") == "1",
        PERMANENT_SESSION_LIFETIME=timedelta(days=7), MAX_CONTENT_LENGTH=1024 * 1024)
    if os.environ.get("AP_BEHIND_PROXY", "0") == "1":
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)
    _bootstrap_admin()
    register(app)
    return app


def _secret_key():
    if os.environ.get("AP_SECRET_KEY"):
        return os.environ["AP_SECRET_KEY"]
    p = os.path.join(dbm.DATA_DIR, "secret.key")
    if not os.path.exists(p):
        with open(p, "w") as f:
            f.write(secrets.token_hex(32))
        os.chmod(p, 0o600)
    return open(p).read().strip()


def _bootstrap_admin():
    """La única forma de crear la administradora: variables de entorno al primer arranque o create_admin.py."""
    c = dbm.connect()
    if c.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
        e, p = os.environ.get("ADMIN_EMAIL"), os.environ.get("ADMIN_PASSWORD")
        if e and p and len(p) >= 10:
            c.execute("INSERT INTO users(email,password_hash) VALUES(?,?)",
                      (e.strip().lower(), generate_password_hash(p)))
            c.commit()
    c.close()


# ============================================================ utilidades
def hoy():
    return datetime.now(TZ).date()


def iso(d):
    return d.isoformat()


def pdate(s, default=None):
    try:
        return datetime.strptime(s, "%Y-%m-%d").date()
    except (ValueError, TypeError):
        return default


def num(s, default=None, minimo=None):
    """Convierte texto a número. Vacío -> default. Inválido -> ValueError."""
    if s is None or str(s).strip() == "":
        return default
    t = str(s).strip().replace("$", "").replace(" ", "")
    if "," in t and "." not in t:
        t = t.replace(",", ".")
    elif "," in t and "." in t:
        t = t.replace(".", "").replace(",", ".")
    v = float(t)
    if v != v or v in (float("inf"), float("-inf")):
        raise ValueError("número inválido")
    if minimo is not None and v < minimo:
        raise ValueError("valor menor al mínimo")
    return v


def fmt_num(v, dec=3):
    if v is None:
        return "—"
    s = ("%." + str(dec) + "f") % float(v)
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    ent, _, frac = s.partition(".")
    neg = ent.startswith("-")
    ent = ent.lstrip("-")
    ent = "{:,}".format(int(ent)).replace(",", ".")
    return ("-" if neg else "") + ent + ("," + frac if frac else "")


def ars(v, dec=None):
    if v is None:
        return "—"
    v = float(v)
    if dec is None:
        dec = 2 if get_settings().get("mostrar_decimales", "si") == "si" else 0
    s = ("{:,.%df}" % dec).format(abs(v)).replace(",", "X").replace(".", ",").replace("X", ".")
    if dec == 2 and s.endswith(",00"):
        s = s[:-3]
    return ("-" if v < 0 and round(abs(v), dec) != 0 else "") + "$ " + s


def fecha_es(v):
    d = pdate(v) if isinstance(v, str) else v
    return d.strftime("%d/%m/%Y") if d else "—"


def db():
    if "db" not in g:
        g.db = dbm.connect()
    return g.db


def q(sql, *a):
    return db().execute(sql, a).fetchall()


def q1(sql, *a):
    return db().execute(sql, a).fetchone()


def get_settings():
    if "settings" not in g:
        g.settings = {r["key"]: r["value"] for r in db().execute("SELECT key,value FROM settings")}
    return g.settings


def set_setting(k, v):
    db().execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (k, "" if v is None else str(v)))
    g.pop("settings", None)


def lista(key):
    return [x.strip() for x in (get_settings().get(key) or "").splitlines() if x.strip()]


def setting_num(k):
    try:
        return num(get_settings().get(k))
    except ValueError:
        return None


def csrf_token():
    if "_csrf" not in session:
        session["_csrf"] = secrets.token_hex(16)
    return session["_csrf"]


def login_required(f):
    @wraps(f)
    def w(*a, **k):
        if not session.get("uid"):
            return redirect(url_for("login", next=request.path))
        return f(*a, **k)
    return w


def bad(msg):
    flash(msg, "error")


# ============================================================ cálculos del negocio
def costo_insumo_linea(r):
    """Cálculo de una línea de receta. r: fila con cantidad, costo_unitario, disponible..."""
    cant, cu = r["cantidad"], r["costo_unitario"]
    costo = cant * cu if (cant is not None and cu is not None) else None
    return costo


def receta_servicio(sid):
    """Líneas de materiales de un servicio con todos los cálculos pedidos (puntos 1 a 6)."""
    rows = q("""SELECT r.id, r.rol, r.insumo_id, r.cantidad, r.estimado, i.nombre, i.marca, i.unidad,
                       i.costo_unitario, i.cantidad_disponible, i.activo
                FROM receta r LEFT JOIN insumos i ON i.id=r.insumo_id WHERE r.servicio_id=? ORDER BY r.id""", sid)
    lines, total, pend, est = [], 0.0, False, False
    for r in rows:
        d = dict(r)
        d["costo"] = costo_insumo_linea(r) if r["insumo_id"] else None
        if d["costo"] is None:
            pend = True
        else:
            total += d["costo"]
        if r["estimado"]:
            est = True
        d["rinde_stock"] = (int(r["cantidad_disponible"] // r["cantidad"])
                            if r["insumo_id"] and r["cantidad"] and r["cantidad"] > 0 else None)
        ult = q1("SELECT cantidad FROM compras WHERE insumo_id=? ORDER BY fecha DESC, id DESC LIMIT 1",
                 r["insumo_id"]) if r["insumo_id"] else None
        d["rinde_compra"] = (int(ult["cantidad"] // r["cantidad"])
                             if ult and r["cantidad"] and r["cantidad"] > 0 else None)
        lines.append(d)
    for d in lines:
        d["pct"] = (d["costo"] / total * 100) if d["costo"] is not None and total > 0 else None
    return {"lineas": lines, "total": total, "pendiente": pend, "estimado": est, "vacia": not lines}


def hora_indep():
    s = get_settings()
    def n(k):
        try:
            return num(s.get(k))
        except ValueError:
            return None
    deseado, dias, hdia, hat, hnp = (n("hora_deseado"), n("hora_dias"), n("hora_horas_dia"),
                                     n("hora_atencion"), n("hora_noprod"))
    r = {"deseado": deseado, "dias": dias, "horas_dia": hdia, "atencion": hat, "noprod": hnp,
         "disponibles": None, "efectivas": None, "valor": None, "ingreso": None, "aviso": None}
    if dias is not None and hdia is not None:
        r["disponibles"] = dias * hdia
    if dias is not None and hat is not None:
        r["efectivas"] = dias * hat
    if r["efectivas"] and deseado is not None:
        r["valor"] = deseado / r["efectivas"]
        r["ingreso"] = r["valor"] * r["efectivas"]
    if hdia is not None and hat is not None and hat + (hnp or 0) > hdia + 1e-9:
        r["aviso"] = "Las horas de atención + las no productivas superan las horas que trabajás por día."
    return r


def valor_ref_laboral():
    """Valor horario de la referencia laboral marcada como VIGENTE por la usuaria (o None = pendiente)."""
    r = q1("SELECT * FROM ref_laboral WHERE vigente=1 ORDER BY id DESC LIMIT 1")
    return ref_calc(r) if r else None


def ref_calc(r):
    d = dict(r)
    total = (d["sueldo_mensual"] or 0) + (d["adicionales"] or 0) + (d["no_remunerativo"] or 0)
    d["total_mensual"] = total if d["sueldo_mensual"] else None
    hs = d["horas_semanales"]
    d["horas_mes"] = hs * SEMANAS_POR_MES if hs else None
    d["valor_hora"] = total / d["horas_mes"] if d["total_mensual"] and d["horas_mes"] else None
    vig = pdate(d["fecha_vigencia"])
    d["vencida"] = bool(vig and vig < hoy())
    return d


def gastos_generales_info():
    s = get_settings()
    total = q1("SELECT COALESCE(SUM(importe_mensual),0) t, COUNT(*) n, COALESCE(SUM(estimado),0) e "
               "FROM gastos_generales")
    h = hora_indep()
    return {"total": total["t"], "n": total["n"], "hay_estimados": total["e"] > 0,
            "criterio": s.get("gg_criterio", "horas"), "servicios_mes": setting_num("gg_servicios_mes"),
            "horas_efectivas": h["efectivas"]}


def gg_para_servicio(svc, gg):
    """Gasto general asignado a UN servicio según el criterio elegido. Devuelve (monto|None, explicación)."""
    c = gg["criterio"]
    if gg["n"] == 0:
        return 0.0, "No cargaste gastos generales todavía (se toma $ 0)."
    if c == "horas":
        if not gg["horas_efectivas"]:
            return None, "Falta completar tus horas de atención en «Mi hora»."
        if not svc["duracion_min"]:
            return None, "Falta la duración del servicio."
        por_hora = gg["total"] / gg["horas_efectivas"]
        m = por_hora * svc["duracion_min"] / 60
        return m, ("Gastos generales del mes %s ÷ %s horas de atención = %s por hora × %s h del servicio"
                   % (ars(gg["total"]), fmt_num(gg["horas_efectivas"]), ars(por_hora), fmt_num(svc["duracion_min"] / 60)))
    if c == "servicios":
        if not gg["servicios_mes"]:
            return None, "Falta indicar cuántos servicios hacés por mes (en Gastos generales)."
        return gg["total"] / gg["servicios_mes"], ("Gastos generales del mes %s ÷ %s servicios por mes"
                                                  % (ars(gg["total"]), fmt_num(gg["servicios_mes"])))
    if svc["gasto_general_manual"] is None:
        return None, "Falta cargar el monto manual de gastos generales de este servicio."
    return svc["gasto_general_manual"], "Monto fijo cargado a mano para este servicio."


def costos_servicio(svc, ind=None, lab=None, gg=None):
    """Todo el costeo de un servicio para las dos referencias de mano de obra."""
    ind = ind or hora_indep()
    if lab is None:
        lab = valor_ref_laboral()
    gg = gg or gastos_generales_info()
    rec = receta_servicio(svc["id"])
    horas = svc["duracion_min"] / 60 if svc["duracion_min"] else None
    ggm, ggtxt = gg_para_servicio(svc, gg)
    margen = svc["margen"] if svc["margen"] is not None else setting_num("margen_default")
    out = {"svc": svc, "receta": rec, "horas": horas, "gg": ggm, "gg_txt": ggtxt, "margen": margen,
           "margen_propio": svc["margen"] is not None, "refs": {}}
    for clave, titulo, vh in (("laboral", "Referencia laboral", lab["valor_hora"] if lab else None),
                              ("indep", "Mi hora independiente", ind["valor"])):
        r = {"titulo": titulo, "valor_hora": vh, "mano_obra": vh * horas if vh is not None and horas else None}
        faltan = []
        if rec["vacia"]:
            faltan.append("cargar los materiales del servicio")
        elif rec["pendiente"]:
            faltan.append("completar costos/cantidades de algún material")
        if vh is None:
            faltan.append("definir el valor de la hora (" + ("referencia laboral vigente" if clave == "laboral" else "Mi hora independiente") + ")")
        if horas is None:
            faltan.append("indicar la duración del servicio")
        if ggm is None and not (horas is None and "duración" in ggtxt):
            faltan.append(ggtxt[0].lower() + ggtxt[1:].rstrip("."))
        r["faltan"] = faltan
        if not faltan:
            r["costo"] = rec["total"] + r["mano_obra"] + ggm
            if margen is not None and 0 <= margen < 100:
                r["precio"] = r["costo"] / (1 - margen / 100)
                r["ganancia"] = r["precio"] - r["costo"]
                r["explica"] = [
                    "Materiales: %s" % ars(rec["total"]),
                    "Mano de obra: %s por hora × %s h = %s" % (ars(vh), fmt_num(horas), ars(r["mano_obra"])),
                    "Gastos generales: %s (%s)" % (ars(ggm), ggtxt),
                    "Costo total = %s" % ars(r["costo"]),
                    "Margen deseado: %s%% sobre el PRECIO FINAL. Precio = costo ÷ (1 − %s/100) = %s ÷ %s = %s"
                    % (fmt_num(margen), fmt_num(margen), ars(r["costo"]), fmt_num(1 - margen / 100, 4), ars(r["precio"])),
                    "Ganancia = precio − costo = %s (%s%% del precio)" % (ars(r["ganancia"]), fmt_num(margen)),
                ]
            else:
                r["precio"] = None
                r["faltan"] = ["definir un porcentaje de ganancia deseado (entre 0 y 99,9%)"]
        else:
            r["costo"] = None
        # Lo que pasa con el precio actual
        if svc["precio_actual"] is not None and not faltan:
            r["actual_ganancia"] = svc["precio_actual"] - r["costo"]
            r["actual_margen"] = r["actual_ganancia"] / svc["precio_actual"] * 100 if svc["precio_actual"] else None
        out["refs"][clave] = r
    # "Lo que realmente te queda" con el precio actual: no depende de ninguna referencia de hora
    if svc["precio_actual"] is not None and not rec["vacia"] and not rec["pendiente"] and ggm is not None:
        queda = svc["precio_actual"] - rec["total"] - ggm
        out["queda"] = queda
        out["queda_hora"] = queda / horas if horas else None
    else:
        out["queda"] = out["queda_hora"] = None
    return out


# ============================================================ períodos del panel
def periodo_desde_args(args):
    p = args.get("periodo", "mes")
    ref = pdate(args.get("ref"), hoy())
    if p == "dia":
        d, h, et = ref, ref, ref.strftime("%d/%m/%Y")
    elif p == "semana":
        d = ref - timedelta(days=ref.weekday())
        h = d + timedelta(days=6)
        et = "Semana del %s al %s" % (d.strftime("%d/%m"), h.strftime("%d/%m/%Y"))
    elif p == "anio":
        d, h, et = date(ref.year, 1, 1), date(ref.year, 12, 31), "Año %d" % ref.year
    elif p == "custom":
        d = pdate(args.get("desde"), ref.replace(day=1))
        h = pdate(args.get("hasta"), ref)
        if h < d:
            d, h = h, d
        et = "Del %s al %s" % (d.strftime("%d/%m/%Y"), h.strftime("%d/%m/%Y"))
    else:
        p = "mes"
        d = ref.replace(day=1)
        h = (date(ref.year + (ref.month == 12), ref.month % 12 + 1, 1)) - timedelta(days=1)
        et = "%s %d" % (MESES[ref.month].capitalize(), ref.year)
    return {"p": p, "desde": d, "hasta": h, "ref": ref, "etiqueta": et}


def navegar(per, paso):
    ref, p = per["ref"], per["p"]
    if p == "dia":
        n = ref + timedelta(days=paso)
    elif p == "semana":
        n = ref + timedelta(days=7 * paso)
    elif p == "anio":
        n = ref.replace(year=ref.year + paso, day=min(ref.day, 28) if ref.month == 2 else ref.day)
    else:
        m = ref.month - 1 + paso
        y, m = ref.year + m // 12, m % 12 + 1
        n = date(y, m, min(ref.day, 28))
    return iso(n)


def resumen(desde, hasta):
    d, h = iso(desde), iso(hasta)
    ing = q1("""SELECT COALESCE(SUM(importe-descuento),0) reg, COALESCE(SUM(cobrado),0) cob,
                COALESCE(SUM(cantidad),0) n, COALESCE(SUM(costo_materiales),0) mat,
                COALESCE(MAX(materiales_estimado),0) est
                FROM ingresos WHERE fecha BETWEEN ? AND ?""", d, h)
    gas = q1("""SELECT COALESCE(SUM(CASE WHEN tipo IN ('fijo','variable') THEN importe END),0) oper,
                COALESCE(SUM(CASE WHEN tipo='inventario' THEN importe END),0) inv
                FROM gastos WHERE fecha BETWEEN ? AND ?""", d, h)
    return {"registrado": ing["reg"], "cobrado": ing["cob"], "pendiente": ing["reg"] - ing["cob"],
            "servicios": ing["n"], "materiales": ing["mat"], "mat_estimado": bool(ing["est"]),
            "gastos": gas["oper"], "compras": gas["inv"], "neta": ing["cob"] - gas["oper"] - ing["mat"]}


def serie(desde, hasta):
    """Ingresos cobrados vs gastos operativos por día (<=62 días) o por mes."""
    d, h = iso(desde), iso(hasta)
    diario = (hasta - desde).days <= 62
    f = "%Y-%m-%d" if diario else "%Y-%m"
    ing = {r["k"]: r["v"] for r in q("SELECT strftime(?,fecha) k, SUM(cobrado) v FROM ingresos "
                                     "WHERE fecha BETWEEN ? AND ? GROUP BY k", f, d, h)}
    gas = {r["k"]: r["v"] for r in q("SELECT strftime(?,fecha) k, SUM(importe) v FROM gastos "
                                     "WHERE tipo IN ('fijo','variable') AND fecha BETWEEN ? AND ? GROUP BY k", f, d, h)}
    claves = []
    cur = desde
    while cur <= hasta:
        k = cur.strftime(f)
        if not claves or claves[-1] != k:
            claves.append(k)
        if diario:
            cur += timedelta(days=1)
        else:  # primer día del mes siguiente
            cur = date(cur.year + (cur.month == 12), cur.month % 12 + 1, 1)
    pts = [{"k": k, "etq": (k[8:] if diario else MESES[int(k[5:])][:3]), "ing": ing.get(k, 0), "gas": gas.get(k, 0)}
           for k in claves]
    mx = max([p["ing"] for p in pts] + [p["gas"] for p in pts] + [1])
    for p in pts:
        p["hi"], p["hg"] = round(p["ing"] / mx * 100, 1), round(p["gas"] / mx * 100, 1)
    return pts


def mas_rentables(desde, hasta, limite=5):
    return q("""SELECT servicio_nombre n, SUM(cantidad) cant, SUM(cobrado) cob, SUM(costo_materiales) mat,
                SUM(cobrado)-SUM(costo_materiales) margen FROM ingresos WHERE fecha BETWEEN ? AND ?
                GROUP BY servicio_nombre ORDER BY margen DESC LIMIT ?""", iso(desde), iso(hasta), limite)


def valor_inventario():
    r = q1("""SELECT COALESCE(SUM(cantidad_disponible*costo_unitario),0) v,
              SUM(CASE WHEN costo_unitario IS NULL THEN 1 ELSE 0 END) sin FROM insumos WHERE activo=1""")
    return r["v"], r["sin"] or 0


# ============================================================ consumo en ingresos
def aplicar_consumo(ingreso_id, servicio_id, cantidad, descontar):
    """Registra cuánto material se usó (con costos congelados al momento) y opcionalmente descuenta stock."""
    rec = receta_servicio(servicio_id)
    total, est = 0.0, 0
    for l in rec["lineas"]:
        if not l["insumo_id"] or l["cantidad"] is None:
            est = 1
            continue
        usado = l["cantidad"] * cantidad
        costo = usado * l["costo_unitario"] if l["costo_unitario"] is not None else 0.0
        if l["costo_unitario"] is None or l["estimado"]:
            est = 1
        total += costo
        db().execute("INSERT INTO consumos(ingreso_id,insumo_id,insumo_nombre,unidad,cantidad,costo,estimado) "
                     "VALUES(?,?,?,?,?,?,?)", (ingreso_id, l["insumo_id"], l["nombre"], l["unidad"], usado, costo,
                                               1 if (l["estimado"] or l["costo_unitario"] is None) else 0))
        if descontar:
            db().execute("UPDATE insumos SET cantidad_disponible=cantidad_disponible-? WHERE id=?", (usado, l["insumo_id"]))
    db().execute("UPDATE ingresos SET costo_materiales=?, materiales_estimado=? WHERE id=?", (total, est, ingreso_id))


def revertir_consumo(ingreso_id):
    ing = q1("SELECT descontar_stock FROM ingresos WHERE id=?", ingreso_id)
    if ing and ing["descontar_stock"]:
        for c in q("SELECT insumo_id, cantidad FROM consumos WHERE ingreso_id=?", ingreso_id):
            db().execute("UPDATE insumos SET cantidad_disponible=cantidad_disponible+? WHERE id=?",
                         (c["cantidad"], c["insumo_id"]))
    db().execute("DELETE FROM consumos WHERE ingreso_id=?", (ingreso_id,))


# ============================================================ compras / costo unitario
def refrescar_costo_unitario(insumo_id):
    """El costo vigente es el del último movimiento de precio: la última compra real o un ajuste manual posterior.
    El costo cargado como «stock inicial» solo vale mientras no haya compras ni ajustes."""
    u = q1("SELECT costo_unitario, fecha FROM compras WHERE insumo_id=? ORDER BY fecha DESC, id DESC LIMIT 1", insumo_id)
    m = q1("SELECT costo_unitario, fecha FROM insumo_precios WHERE insumo_id=? AND origen='manual' "
           "ORDER BY fecha DESC, id DESC LIMIT 1", insumo_id)
    if m and (not u or m["fecha"] > u["fecha"]):
        u = m  # con la misma fecha manda la compra (es un hecho registrado)
    if not u:
        u = q1("SELECT costo_unitario, fecha FROM insumo_precios WHERE insumo_id=? AND origen='inicial' "
               "ORDER BY fecha DESC, id DESC LIMIT 1", insumo_id)
    if u:
        db().execute("UPDATE insumos SET costo_unitario=? WHERE id=?", (u["costo_unitario"], insumo_id))


def lista_unidades():
    """Unidades sugeridas (ml, litros, g, kg, unidades, pares…) más las que ya usaste. Se puede escribir cualquier otra."""
    base = ["ml", "litros", "g", "kg", "unidades", "pares", "paquetes", "cajas", "metros"]
    usadas = [r["unidad"] for r in q("SELECT DISTINCT unidad FROM insumos WHERE unidad IS NOT NULL AND unidad<>'' ORDER BY unidad")]
    return base + [u for u in usadas if u not in base]


def plural_envase(nombre, n):
    """«frasco» -> «frascos» (singular si n es 1)."""
    t = (nombre or "envase").strip() or "envase"
    if abs(n - 1) < 1e-9 or t.lower().endswith("s"):
        return t
    return t + ("s" if t[-1].lower() in "aeiou" else "es")


def pres(ins):
    """Presentación y stock de un insumo para mostrar. El stock se guarda como contenido total (en la unidad del insumo);
    los envases se calculan dividiendo por el contenido de cada uno. Sin contenido por envase, se cuenta directo en la unidad."""
    d = dict(ins)
    cont = d.get("contenido_envase")
    total, cu = d.get("cantidad_disponible") or 0, d.get("costo_unitario")
    d["tiene"] = bool(cont and cont > 0)
    d["envase_n"] = (d.get("envase") or "").strip() or "envase"
    if d["tiene"]:
        d["envases"] = total / cont
        d["envases_txt"] = "%s %s" % (fmt_num(round(d["envases"], 2)), plural_envase(d["envase_n"], d["envases"]))
        d["cont_txt"] = "%s %s por %s" % (fmt_num(cont), d["unidad"], d["envase_n"])
        d["costo_envase"] = cu * cont if cu is not None else None
    else:
        d["envases"] = None
        d["costo_envase"] = cu
    d["total_txt"] = "%s %s" % (fmt_num(round(total, 4)), d["unidad"])
    return d


def _norm(txt):
    """Nombre sin tildes, mayúsculas ni signos: 'Lima 100/180' y 'lima 100 180' se reconocen como lo mismo."""
    import unicodedata
    t = unicodedata.normalize("NFD", str(txt or "").lower())
    t = "".join(ch for ch in t if unicodedata.category(ch) != "Mn")
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


def buscar_insumos(nombre, excluir_id=None):
    """Devuelve (exactos, parecidos) entre los insumos existentes (activos y archivados), sin crear nada.
    Exacto: mismo nombre ignorando tildes, mayúsculas, signos y orden de palabras. Parecido: muy similar o uno contiene al otro."""
    import difflib
    n = _norm(nombre)
    if not n:
        return [], []
    toks = sorted(n.split())
    exactos, parecidos = [], []
    for r in q("SELECT * FROM insumos"):
        if excluir_id and r["id"] == excluir_id:
            continue
        o = _norm(r["nombre"])
        if not o:
            continue
        if o == n or sorted(o.split()) == toks:
            exactos.append(r)
            continue
        corto, largo = (n, o) if len(n) <= len(o) else (o, n)
        if (len(corto) >= 4 and corto in largo) or difflib.SequenceMatcher(None, n, o).ratio() >= 0.84:
            parecidos.append(r)
    return exactos, parecidos


def ajustar_precio_manual(insumo_id, costo, fecha=None, nota=None, origen="manual"):
    """Cambia el costo por unidad a mano y deja el cambio en el historial (las compras anteriores no se tocan)."""
    f = iso(fecha or hoy())
    db().execute("INSERT INTO insumo_precios(insumo_id,fecha,costo_unitario,origen,nota) VALUES(?,?,?,?,?)",
                 (insumo_id, f, costo, origen, nota))
    db().execute("UPDATE insumos SET costo_unitario=? WHERE id=?", (costo, insumo_id))


def registrar_compra(insumo, fecha, precio, cantidad, proveedor, obs, como_gasto=True, medio=None, envases=None):
    """cantidad = contenido que entra al stock (en la unidad del insumo); envases = cuántos envases son (solo informativo)."""
    cu = precio / cantidad
    cur = db().execute("""INSERT INTO compras(insumo_id,insumo_nombre,fecha,precio_total,cantidad,unidad,costo_unitario,
                          proveedor,observaciones,envases) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                       (insumo["id"], insumo["nombre"], fecha, precio, cantidad, insumo["unidad"], cu, proveedor, obs, envases))
    cid = cur.lastrowid
    if como_gasto:
        gid = db().execute("""INSERT INTO gastos(fecha,descripcion,categoria,importe,proveedor,medio_pago,tipo,observaciones,compra_id)
                              VALUES(?,?,'Materiales',?,?,?,'inventario',?,?)""",
                           (fecha, "Compra: " + insumo["nombre"], precio, proveedor, medio, obs, cid)).lastrowid
        db().execute("UPDATE compras SET gasto_id=? WHERE id=?", (gid, cid))
    db().execute("UPDATE insumos SET cantidad_disponible=cantidad_disponible+? WHERE id=?", (cantidad, insumo["id"]))
    refrescar_costo_unitario(insumo["id"])
    ult = q1("SELECT id FROM compras WHERE insumo_id=? ORDER BY fecha DESC, id DESC LIMIT 1", insumo["id"])
    if ult and ult["id"] == cid:  # una compra real siempre deja su precio como costo actual
        db().execute("UPDATE insumos SET costo_unitario=? WHERE id=?", (cu, insumo["id"]))
    return cid


def aviso_copia():
    """Recordatorio amable para descargar una copia fuera del servidor (None si no hace falta)."""
    if not os.environ.get("AP_DATA_DIR"):
        return ("Atención: los datos NO se están guardando en un disco permanente (falta AP_DATA_DIR). "
                "Se podrían perder al actualizar la app.")
    ult = (get_settings().get("ultima_descarga_copia") or "").strip()
    if not ult:
        return "Todavía no descargaste ninguna copia de seguridad a tu celular o computadora."
    try:
        dias = (datetime.now() - datetime.fromisoformat(ult)).days
    except ValueError:
        return None
    if dias >= 14:
        return "Hace %d días que no descargás una copia de seguridad." % dias
    return None


def gc_de_gasto(gid):
    """Compra con varios productos a la que pertenece una fila de gastos (o None)."""
    r = q1("""SELECT gi.gc_id FROM gasto_items gi WHERE gi.gasto_id=?
              UNION SELECT gi.gc_id FROM gasto_items gi JOIN gastos g ON g.compra_id=gi.compra_id
              WHERE g.id=? AND g.compra_id IS NOT NULL LIMIT 1""", gid, gid)
    return r["gc_id"] if r else None


def item_sync_compra_editada(cid, precio, cant_stock):
    """Si una compra de inventario forma parte de una compra con varios productos, actualiza su línea."""
    it = q1("SELECT * FROM gasto_items WHERE compra_id=?", cid)
    if not it:
        return
    cant_item = cant_stock / (it["factor"] or 1)
    db().execute("UPDATE gasto_items SET cantidad=?, precio_unit=?, subtotal=? WHERE id=?",
                 (cant_item, precio / cant_item, round(precio, 2), it["id"]))


def item_quitar_compra(cid):
    it = q1("SELECT * FROM gasto_items WHERE compra_id=?", cid)
    if not it:
        return
    db().execute("DELETE FROM gasto_items WHERE id=?", (it["id"],))
    if not q1("SELECT 1 FROM gasto_items WHERE gc_id=?", it["gc_id"]):
        db().execute("DELETE FROM gasto_compras WHERE id=?", (it["gc_id"],))


# ============================================================ rutas
def register(app):
    app.jinja_env.filters.update(ars=ars, n=fmt_num, fecha=fecha_es)
    app.jinja_env.globals["pres"] = pres

    @app.context_processor
    def ctx():
        return {"csrf_token": csrf_token, "hoy": iso(hoy()), "cfg": get_settings() if session.get("uid") else {},
                "grupos": dbm.GRUPOS,
                "endpoint": request.endpoint or ""}

    @app.before_request
    def seguridad():
        if request.method == "POST":
            tok = request.form.get("_csrf", "")
            if not tok or not hmac.compare_digest(tok, session.get("_csrf", "")):
                abort(400, "Sesión vencida o formulario inválido. Volvé a cargar la página.")
        if session.get("uid") and request.endpoint not in ("static", "login"):
            # copia de seguridad automática diaria
            if not getattr(app, "_bk_dia", None) == iso(hoy()):
                try:
                    if not dbm.has_backup_today():
                        dbm.make_backup("auto")
                    app._bk_dia = iso(hoy())
                except Exception:
                    pass

    @app.after_request
    def cabeceras(r):
        r.headers["Cache-Control"] = "no-store"
        r.headers["X-Frame-Options"] = "DENY"
        r.headers["X-Content-Type-Options"] = "nosniff"
        r.headers["Referrer-Policy"] = "same-origin"
        r.headers["X-Robots-Tag"] = "noindex, nofollow"
        r.headers["Content-Security-Policy"] = (
            "default-src 'self'; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
            "font-src https://fonts.gstatic.com; img-src 'self' data:; script-src 'self'; frame-ancestors 'none'; "
            "form-action 'self'")
        return r

    @app.teardown_appcontext
    def cerrar(e):
        c = g.pop("db", None)
        if c:
            c.close()

    @app.errorhandler(400)
    def e400(e):
        return render_template("error.html", titulo="No se pudo completar la acción", msg=e.description), 400

    @app.errorhandler(404)
    def e404(e):
        return render_template("error.html", titulo="No encontramos esa página", msg="Revisá el enlace o volvé al inicio."), 404

    @app.errorhandler(500)
    def e500(e):
        return render_template("error.html", titulo="Algo salió mal", msg="No se perdió nada. Probá de nuevo."), 500

    # ---------- acceso
    @app.route("/login", methods=["GET", "POST"])
    def login():
        if session.get("uid"):
            return redirect(url_for("inicio"))
        hay_admin = q1("SELECT COUNT(*) c FROM users")["c"] > 0
        if request.method == "POST":
            ip = request.remote_addr or "?"
            email = request.form.get("email", "").strip().lower()
            ahora = time.time()
            db().execute("DELETE FROM login_attempts WHERE ts<?", (ahora - 900,))
            fallos_ip = q1("SELECT COUNT(*) c FROM login_attempts WHERE clave=?", "ip:" + ip)["c"]
            fallos_em = q1("SELECT COUNT(*) c FROM login_attempts WHERE clave=?", "em:" + email)["c"]
            if fallos_ip >= 5 or fallos_em >= 8:
                db().commit()
                flash("Demasiados intentos. Esperá 15 minutos y probá de nuevo.", "error")
                return render_template("login.html", hay_admin=hay_admin), 429
            u = q1("SELECT * FROM users WHERE email=?", email)
            ok = check_password_hash(u["password_hash"] if u else generate_password_hash("x"), request.form.get("password", ""))
            if u and ok:
                db().execute("DELETE FROM login_attempts WHERE clave IN (?,?)", ("ip:" + ip, "em:" + email))
                db().commit()
                session.clear()
                session["uid"] = u["id"]
                session.permanent = True
                csrf_token()
                nxt = request.args.get("next", "")
                return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else url_for("inicio"))
            db().execute("INSERT INTO login_attempts(clave,ts) VALUES(?,?),(?,?)", ("ip:" + ip, ahora, "em:" + email, ahora))
            db().commit()
            flash("Correo o contraseña incorrectos.", "error")
        return render_template("login.html", hay_admin=hay_admin)

    @app.post("/logout")
    def logout():
        session.clear()
        return redirect(url_for("login"))

    # ---------- inicio
    @app.route("/")
    @login_required
    def inicio():
        per = periodo_desde_args(request.args)
        res = resumen(per["desde"], per["hasta"])
        inv, sin_costo = valor_inventario()
        gastos_cat = q("""SELECT categoria n, SUM(importe) t FROM gastos WHERE tipo IN ('fijo','variable')
                          AND fecha BETWEEN ? AND ? GROUP BY categoria ORDER BY t DESC LIMIT 5""",
                       iso(per["desde"]), iso(per["hasta"]))
        top_g = q("""SELECT descripcion, importe, fecha FROM gastos WHERE tipo IN ('fijo','variable')
                     AND fecha BETWEEN ? AND ? ORDER BY importe DESC LIMIT 5""", iso(per["desde"]), iso(per["hasta"]))
        bajos = q("""SELECT * FROM insumos WHERE activo=1 AND stock_minimo>0 AND cantidad_disponible<=stock_minimo
                     ORDER BY nombre""")
        return render_template("inicio.html", per=per, res=res, inv=inv, sin_costo=sin_costo, serie=serie(per["desde"], per["hasta"]),
                               rentables=mas_rentables(per["desde"], per["hasta"]), gastos_cat=gastos_cat, top_g=top_g,
                               bajos=bajos, prev=navegar(per, -1), sig=navegar(per, 1), aviso=aviso_copia())

    # ---------- ingresos
    def filtros_fecha():
        d = pdate(request.args.get("desde"), hoy().replace(day=1))
        h = pdate(request.args.get("hasta"), hoy())
        return d, h

    @app.route("/ingresos")
    @login_required
    def ingresos():
        d, h = filtros_fecha()
        sv = request.args.get("servicio", "")
        estado = request.args.get("estado", "")
        sql, a = "SELECT * FROM ingresos WHERE fecha BETWEEN ? AND ?", [iso(d), iso(h)]
        if sv:
            sql += " AND servicio_nombre=?"
            a.append(sv)
        if estado == "pendiente":
            sql += " AND cobrado < importe-descuento"
        elif estado == "cobrado":
            sql += " AND cobrado >= importe-descuento"
        rows = q(sql + " ORDER BY fecha DESC, id DESC", *a)
        tot = {"reg": sum(r["importe"] - r["descuento"] for r in rows), "cob": sum(r["cobrado"] for r in rows)}
        nombres = [r["servicio_nombre"] for r in q("SELECT DISTINCT servicio_nombre FROM ingresos ORDER BY 1")]
        return render_template("ingresos.html", rows=rows, d=d, h=h, tot=tot, sv=sv, estado=estado, nombres=nombres)

    @app.route("/ingresos/nuevo", methods=["GET", "POST"])
    @app.route("/ingresos/<int:iid>/editar", methods=["GET", "POST"])
    @login_required
    def ingreso_form(iid=None):
        reg = q1("SELECT * FROM ingresos WHERE id=?", iid) if iid else None
        if iid and not reg:
            abort(404)
        servs = q("SELECT * FROM servicios WHERE activo=1 ORDER BY nombre")
        if request.method == "POST":
            f = request.form
            try:
                fecha = pdate(f.get("fecha"))
                if not fecha:
                    raise ValueError("Elegí una fecha válida.")
                sid = int(f["servicio_id"]) if f.get("servicio_id", "").isdigit() else None
                svc = q1("SELECT * FROM servicios WHERE id=?", sid) if sid else None
                nombre = svc["nombre"] if svc else f.get("servicio_otro", "").strip()
                if not nombre:
                    raise ValueError("Elegí el servicio realizado o escribí cuál fue.")
                min_cant = 0 if (reg is not None and reg["cantidad"] == 0) else 1
                cant = int(num(f.get("cantidad"), min_cant, min_cant))
                importe = num(f.get("importe"), None, 0)
                if importe is None:
                    raise ValueError("Ingresá el importe del servicio.")
                desc = num(f.get("descuento"), 0, 0)
                if desc > importe:
                    raise ValueError("El descuento no puede ser mayor al importe.")
                total = importe - desc
                est = f.get("estado", "cobrado")
                cobrado = total if est == "cobrado" else (0 if est == "pendiente" else num(f.get("cobrado"), 0, 0))
                if cobrado > total + 0.005:
                    raise ValueError("Lo cobrado no puede superar el total a cobrar.")
            except ValueError as e:
                bad(str(e) if len(str(e)) > 25 else "Revisá los números: " + str(e))
                return render_template("ingreso_form.html", reg=f, iid=iid, servs=servs, medios=lista("medios_pago")), 400
            descontar = 1 if f.get("descontar_stock") else 0
            if iid:
                revertir_consumo(iid)
                db().execute("""UPDATE ingresos SET fecha=?,servicio_id=?,servicio_nombre=?,clienta=?,cantidad=?,importe=?,
                               descuento=?,cobrado=?,medio_pago=?,observaciones=?,descontar_stock=? WHERE id=?""",
                             (iso(fecha), sid, nombre, f.get("clienta", "").strip(), cant, importe, desc, cobrado,
                              f.get("medio_pago"), f.get("observaciones", "").strip(), descontar, iid))
                nid = iid
            else:
                nid = db().execute("""INSERT INTO ingresos(fecha,servicio_id,servicio_nombre,clienta,cantidad,importe,descuento,
                                     cobrado,medio_pago,observaciones,descontar_stock) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                                   (iso(fecha), sid, nombre, f.get("clienta", "").strip(), cant, importe, desc, cobrado,
                                    f.get("medio_pago"), f.get("observaciones", "").strip(), descontar)).lastrowid
            if sid:
                aplicar_consumo(nid, sid, cant, descontar)
            wr = f.get("web_realizado", "")
            if wr.isdigit() and not iid:
                db().execute("UPDATE web_realizados SET estado='aceptado', ingreso_id=?, resuelto=?, aviso=NULL WHERE id=? AND estado='pendiente'",
                             (nid, datetime.now(TZ).strftime("%Y-%m-%d %H:%M"), int(wr)))
            db().commit()
            flash("Ingreso guardado." if not iid else "Ingreso actualizado.", "ok")
            return redirect(url_for("ingresos", desde=iso(fecha.replace(day=1)), hasta=iso(hoy() if fecha <= hoy() else fecha)))
        if reg is None:
            reg = {"fecha": iso(hoy()), "cantidad": 1, "estado": "cobrado", "descontar_stock": 1, "descuento": 0}
            wr = request.args.get("web_realizado", "")
            fila = getattr(sys.modules[__name__], "web_realizado_pendiente", lambda i: None)(int(wr)) if wr.isdigit() else None
            if fila:
                ap = sys.modules[__name__].web_servicio_ap(fila["servicio_web_id"])
                reg.update({"fecha": fila["fecha"], "clienta": fila["clienta"], "importe": 0, "descuento": 0, "estado": "pendiente",
                            "cobrado": 0, "servicio_id": ap["id"] if ap else None, "servicio_otro": "" if ap else fila["servicio_web"],
                            "web_realizado": fila["id"],
                            "observaciones": f"Desde la web · servicio realizado (turno #{fila['turno_id']}). El dinero se registra aparte en los cobros."
                                             + (f" Precio final en la web: ${fila['precio_final']:,.0f}.".replace(",", ".") if fila["precio_final"] else "")})
        else:
            reg = dict(reg)
            tot = reg["importe"] - reg["descuento"]
            reg["estado"] = "cobrado" if reg["cobrado"] >= tot else ("pendiente" if reg["cobrado"] == 0 else "parcial")
            if not reg["servicio_id"]:
                reg["servicio_otro"] = reg["servicio_nombre"]
        precios = {s["id"]: s["precio_actual"] for s in servs}
        return render_template("ingreso_form.html", reg=reg, iid=iid, servs=servs, precios=precios, medios=lista("medios_pago"))

    @app.post("/ingresos/<int:iid>/eliminar")
    @login_required
    def ingreso_del(iid):
        revertir_consumo(iid)
        db().execute("DELETE FROM ingresos WHERE id=?", (iid,))
        db().commit()
        flash("Ingreso eliminado (si había descontado stock, se devolvió).", "ok")
        return redirect(request.referrer or url_for("ingresos"))

    @app.post("/ingresos/<int:iid>/cobrar")
    @login_required
    def ingreso_cobrar(iid):
        db().execute("UPDATE ingresos SET cobrado=importe-descuento WHERE id=?", (iid,))
        db().commit()
        flash("Marcado como cobrado por completo.", "ok")
        return redirect(request.referrer or url_for("ingresos"))

    # ---------- gastos
    @app.route("/gastos")
    @login_required
    def gastos():
        d, h = filtros_fecha()
        cat, tipo = request.args.get("categoria", ""), request.args.get("tipo", "")
        sql, a = ("SELECT gastos.*, COALESCE((SELECT gc_id FROM gasto_items WHERE gasto_id=gastos.id LIMIT 1),"
                  "(SELECT gc_id FROM gasto_items WHERE compra_id=gastos.compra_id AND gastos.compra_id IS NOT NULL LIMIT 1)) gc_id "
                  "FROM gastos WHERE fecha BETWEEN ? AND ?"), [iso(d), iso(h)]
        if cat:
            sql += " AND categoria=?"
            a.append(cat)
        if tipo:
            sql += " AND tipo=?"
            a.append(tipo)
        rows = q(sql + " ORDER BY fecha DESC, id DESC", *a)
        tot = {t: sum(r["importe"] for r in rows if r["tipo"] == t) for t in ("fijo", "variable", "inventario")}
        cats = [r["nombre"] for r in q("SELECT nombre FROM categorias WHERE tipo='gasto' ORDER BY id")]
        return render_template("gastos.html", rows=rows, d=d, h=h, cat=cat, tipo=tipo, tot=tot, cats=cats)

    @app.route("/gastos/nuevo", methods=["GET", "POST"])
    @app.route("/gastos/<int:gid>/editar", methods=["GET", "POST"])
    @login_required
    def gasto_form(gid=None):
        reg = q1("SELECT * FROM gastos WHERE id=?", gid) if gid else None
        if gid and not reg:
            abort(404)
        if reg and gc_de_gasto(gid):
            flash("Este gasto es parte de una compra con varios productos: se edita desde la compra.", "info")
            return redirect(url_for("compra_form", gcid=gc_de_gasto(gid)))
        if reg and reg["tipo"] == "inventario":
            flash("Las compras de inventario se corrigen desde Inventario (así no se cuentan dos veces).", "info")
            return redirect(url_for("insumo_detalle", iid=q1("SELECT insumo_id FROM compras WHERE id=?", reg["compra_id"])["insumo_id"]) + "#historial")
        cats = [r["nombre"] for r in q("SELECT nombre FROM categorias WHERE tipo='gasto' ORDER BY id")]
        if request.method == "POST":
            f = request.form
            try:
                fecha = pdate(f.get("fecha"))
                if not fecha:
                    raise ValueError("Elegí una fecha válida.")
                desc = f.get("descripcion", "").strip()
                if not desc:
                    raise ValueError("Escribí qué fue el gasto.")
                imp = num(f.get("importe"), None, 0)
                if imp is None:
                    raise ValueError("Ingresá el importe del gasto.")
                tipo = f.get("tipo") if f.get("tipo") in ("fijo", "variable") else "variable"
            except ValueError as e:
                bad(str(e) if len(str(e)) > 25 else "Revisá el importe.")
                return render_template("gasto_form.html", reg=f, gid=gid, cats=cats, medios=lista("medios_pago")), 400
            vals = (iso(fecha), desc, f.get("categoria"), imp, f.get("proveedor", "").strip(), f.get("medio_pago"), tipo,
                    f.get("observaciones", "").strip())
            if gid:
                db().execute("UPDATE gastos SET fecha=?,descripcion=?,categoria=?,importe=?,proveedor=?,medio_pago=?,tipo=?,"
                             "observaciones=? WHERE id=?", vals + (gid,))
            else:
                db().execute("INSERT INTO gastos(fecha,descripcion,categoria,importe,proveedor,medio_pago,tipo,observaciones) "
                             "VALUES(?,?,?,?,?,?,?,?)", vals)
            db().commit()
            flash("Gasto guardado.", "ok")
            return redirect(url_for("gastos", desde=iso(fecha.replace(day=1)), hasta=iso(max(hoy(), fecha))))
        return render_template("gasto_form.html", reg=dict(reg) if reg else {"fecha": iso(hoy()), "tipo": "variable"},
                               gid=gid, cats=cats, medios=lista("medios_pago"))

    @app.post("/gastos/<int:gid>/eliminar")
    @login_required
    def gasto_del(gid):
        r = q1("SELECT tipo FROM gastos WHERE id=?", gid)
        if r and gc_de_gasto(gid):
            flash("Este gasto es parte de una compra con varios productos. Eliminá la compra completa desde su detalle.", "error")
            return redirect(url_for("compra_detalle", gcid=gc_de_gasto(gid)))
        if r and r["tipo"] == "inventario":
            c = q1("""SELECT c.insumo_id, i.nombre FROM gastos g JOIN compras c ON c.id=g.compra_id JOIN insumos i ON i.id=c.insumo_id WHERE g.id=?""", gid)
            if c:
                flash("Esta es una compra de inventario: se borra desde el historial de «%s» (te llevé ahí) para que el stock "
                      "y el gasto se corrijan juntos." % c["nombre"], "info")
                return redirect(url_for("insumo_detalle", iid=c["insumo_id"]) + "#historial")
            flash("Para borrar una compra de inventario, hacelo desde el historial del insumo.", "error")
        else:
            db().execute("DELETE FROM gastos WHERE id=?", (gid,))
            db().commit()
            flash("Gasto eliminado.", "ok")
        return redirect(request.referrer or url_for("gastos"))

    # ---------- inventario
    @app.route("/inventario")
    @login_required
    def inventario():
        buscar = request.args.get("q", "").strip()
        cat = request.args.get("categoria", "")
        ver_arch = request.args.get("archivados") == "1"
        sql, a = "SELECT * FROM insumos WHERE activo=?", [0 if ver_arch else 1]
        if buscar:
            sql += " AND (nombre LIKE ? OR marca LIKE ?)"
            a += ["%" + buscar + "%"] * 2
        if cat:
            sql += " AND categoria=?"
            a.append(cat)
        rows = q(sql + " ORDER BY nombre", *a)
        inv, sin = valor_inventario()
        cats = [r["nombre"] for r in q("SELECT nombre FROM categorias WHERE tipo='material' ORDER BY id")]
        return render_template("inventario.html", rows=rows, q=buscar, cat=cat, cats=cats, inv=inv, sin=sin, arch=ver_arch)

    @app.route("/inventario/nuevo", methods=["GET", "POST"])
    @app.route("/inventario/<int:iid>/editar", methods=["GET", "POST"])
    @login_required
    def insumo_form(iid=None):
        reg = q1("SELECT * FROM insumos WHERE id=?", iid) if iid else None
        if iid and not reg:
            abort(404)
        cats = [r["nombre"] for r in q("SELECT nombre FROM categorias WHERE tipo='material' ORDER BY id")]
        if request.method == "POST":
            f = request.form
            dudas = []
            try:
                nombre = f.get("nombre", "").strip()
                if not nombre:
                    raise ValueError("Escribí el nombre del insumo.")
                unidad = f.get("unidad", "").strip()
                if unidad and not any(ch.isalpha() for ch in unidad):
                    raise ValueError("La unidad es cómo medís el producto (por ejemplo ml, g, unidades o pares), no un número. "
                                     "La cantidad va en su propio campo.")
                unidad = unidad or (reg["unidad"] if reg else "") or "unidades"
                minimo = num(f.get("stock_minimo"), 0, 0)
                cont = num(f.get("contenido_envase"), None, 0)
                if cont is not None and cont <= 0:
                    raise ValueError("El contenido de cada envase tiene que ser mayor a 0 (o dejalo vacío).")
                envase = f.get("envase", "").strip()[:30]
                cant_total = costo_u = None   # cant_total: contenido total en stock (unidad del insumo); costo_u: costo por unidad
                k = cont or 1                 # sin contenido por envase, 1 envase = 1 unidad
                if "stock_envases" in f:
                    s_nuevo = num(f.get("stock_envases"), None, 0)
                    s_orig = num(f.get("stock_orig"), None) if iid else None
                    if s_nuevo is not None and (not iid or s_orig is None or abs(s_nuevo - s_orig) > 1e-9):
                        cant_total = round(s_nuevo * k, 6)
                elif iid:
                    cant_total = num(f.get("cantidad_disponible"), 0, 0)
                else:
                    cant_total = num(f.get("cantidad"), None, 0)
                if "costo_envase" in f:
                    c_nuevo = num(f.get("costo_envase"), None, 0)
                    c_orig = num(f.get("costo_orig"), None) if iid else None
                    if c_nuevo is not None and (not iid or c_orig is None or abs(c_nuevo - c_orig) > 1e-9):
                        costo_u = c_nuevo / k
                else:
                    costo_u = num(f.get("costo_unitario"), None, 0)
                ex, par = buscar_insumos(nombre, excluir_id=iid)
                if iid:
                    if ex:
                        raise ValueError("Ya existe otro insumo con ese nombre («%s»). Usá un nombre distinto." % ex[0]["nombre"])
                elif (ex or par) and not f.get("confirmar_nuevo"):
                    dudas = list(ex) + list(par)
            except ValueError as e:
                bad(str(e) if len(str(e)) > 25 else "Revisá los números ingresados.")
                return render_template("insumo_form.html", reg=f, iid=iid, cats=cats, medios=lista("medios_pago"), dudas=[], unidades=lista_unidades()), 400
            if dudas:
                return render_template("insumo_form.html", reg=f, iid=iid, cats=cats, medios=lista("medios_pago"), dudas=dudas, unidades=lista_unidades())
            base = (nombre, f.get("marca", "").strip(), f.get("categoria") or None, f.get("presentacion", "").strip(), unidad,
                    minimo, f.get("proveedor", "").strip(), f.get("observaciones", "").strip())
            if iid:
                # Editar presentación o stock NUNCA crea compras ni gastos, y no toca historiales, recetas ni costos anteriores.
                # Si no cambiaste el stock, el contenido total queda igual aunque cambies la presentación.
                db().execute("UPDATE insumos SET nombre=?,marca=?,categoria=?,presentacion=?,unidad=?,stock_minimo=?,proveedor=?,"
                             "observaciones=?,contenido_envase=?,envase=? WHERE id=?", base + (cont, envase or None, iid))
                if cant_total is not None:
                    db().execute("UPDATE insumos SET cantidad_disponible=? WHERE id=?", (cant_total, iid))
                if costo_u is not None and (reg["costo_unitario"] is None or abs(costo_u - reg["costo_unitario"]) > 1e-9):
                    ajustar_precio_manual(iid, costo_u, nota="Ajuste manual desde la edición del insumo")
                flash("Insumo actualizado. Las compras, el historial de precios y los costos de servicios anteriores no cambian.", "ok")
                nid = iid
            else:
                nid = db().execute("INSERT INTO insumos(nombre,marca,categoria,presentacion,unidad,stock_minimo,proveedor,observaciones,"
                                   "contenido_envase,envase) VALUES(?,?,?,?,?,?,?,?,?,?)", base + (cont, envase or None)).lastrowid
                # Carga manual: NUNCA crea compra, gasto ni movimiento de dinero.
                if cant_total and cant_total > 0:
                    db().execute("UPDATE insumos SET cantidad_disponible=? WHERE id=?", (cant_total, nid))
                if costo_u is not None:
                    ajustar_precio_manual(nid, costo_u, nota="Stock inicial / carga manual (no es una compra)", origen="inicial")
                flash("Insumo guardado en el inventario como stock inicial / carga manual. No se registró ninguna compra ni gasto. "
                      "Cuando compres este producto, registrá la compra real desde su ficha.", "ok")
            db().commit()
            return redirect(url_for("insumo_detalle", iid=nid))
        return render_template("insumo_form.html", reg=dict(reg) if reg else {},
                               iid=iid, cats=cats, medios=lista("medios_pago"), dudas=[], unidades=lista_unidades())

    @app.route("/inventario/<int:iid>")
    @login_required
    def insumo_detalle(iid):
        ins = q1("SELECT * FROM insumos WHERE id=?", iid)
        if not ins:
            abort(404)
        compras = q("SELECT c.*, (SELECT gc_id FROM gasto_items WHERE compra_id=c.id LIMIT 1) gc_id "
                    "FROM compras c WHERE insumo_id=? ORDER BY fecha DESC, id DESC", iid)
        ajustes = q("SELECT * FROM insumo_precios WHERE insumo_id=?", iid)
        eventos = [dict(c, origen="compra") for c in compras] + [dict(a, precio_total=None, cantidad=None,
                                                                        unidad=None, proveedor=None, gc_id=None) for a in ajustes]
        eventos.sort(key=lambda e: (e["fecha"], 0 if e["origen"] == "compra" else 1, e["id"]))
        hist, prev = [], None
        for e in eventos:
            e["var"] = ((e["costo_unitario"] / prev - 1) * 100) if prev else None
            prev = e["costo_unitario"]
            hist.append(e)
        cmp_precios = None
        if len(hist) >= 2:
            cmp_precios = {"antes": hist[-2], "ahora": hist[-1], "var": hist[-1]["var"]}
        usado = q1("SELECT COALESCE(SUM(cantidad),0) c, COALESCE(SUM(costo),0) t FROM consumos WHERE insumo_id=?", iid)
        en_recetas = q("""SELECT s.nombre, r.cantidad, r.estimado FROM receta r JOIN servicios s ON s.id=r.servicio_id
                          WHERE r.insumo_id=?""", iid)
        mx = max([h["costo_unitario"] for h in hist] + [1])
        return render_template("insumo_detalle.html", ins=ins, hist=list(reversed(hist)), grafico=hist, mx=mx, usado=usado,
                               en_recetas=en_recetas, medios=lista("medios_pago"), cmp=cmp_precios)

    @app.post("/inventario/<int:iid>/compra")
    @login_required
    def compra_nueva(iid):
        ins = q1("SELECT * FROM insumos WHERE id=?", iid)
        if not ins:
            abort(404)
        f = request.form
        try:
            fecha = pdate(f.get("fecha"))
            precio = num(f.get("precio"), None, 0)
            envases = None
            if ins["contenido_envase"] and f.get("envases") not in (None, ""):
                envases = num(f.get("envases"), None, 0)  # envases comprados: se suman al stock como contenido
                cant = envases * ins["contenido_envase"] if envases else None
            else:
                cant = num(f.get("cantidad"), None, 0)
            if not fecha or precio is None or not cant or cant <= 0:
                raise ValueError
        except ValueError:
            bad("Completá fecha, precio y cantidad (mayor a 0).")
            return redirect(url_for("insumo_detalle", iid=iid))
        registrar_compra(ins, iso(fecha), precio, cant, f.get("proveedor", "").strip() or ins["proveedor"],
                         f.get("observaciones", "").strip(), como_gasto=bool(f.get("como_gasto")), medio=f.get("medio_pago"),
                         envases=envases)
        db().commit()
        if envases:
            flash("Compra registrada: se sumaron %s %s (%s %s) al stock y se actualizó el costo por %s." % (
                fmt_num(envases), plural_envase(ins["envase"] or "envase", envases), fmt_num(cant), ins["unidad"], ins["unidad"]), "ok")
        else:
            flash("Compra registrada: se sumó al stock y se actualizó el costo por %s." % ins["unidad"], "ok")
        return redirect(url_for("insumo_detalle", iid=iid))

    @app.post("/compras/<int:cid>/editar")
    @login_required
    def compra_edit(cid):
        c = q1("SELECT * FROM compras WHERE id=?", cid)
        if not c:
            abort(404)
        f = request.form
        try:
            fecha = pdate(f.get("fecha"))
            precio, cant = num(f.get("precio"), None, 0), num(f.get("cantidad"), None, 0)
            if not fecha or precio is None or not cant or cant <= 0:
                raise ValueError
        except ValueError:
            bad("Revisá fecha, precio y cantidad.")
            return redirect(url_for("insumo_detalle", iid=c["insumo_id"]))
        db().execute("UPDATE compras SET fecha=?,precio_total=?,cantidad=?,costo_unitario=? WHERE id=?",
                     (iso(fecha), precio, cant, precio / cant, cid))
        item_sync_compra_editada(cid, precio, cant)
        db().execute("UPDATE insumos SET cantidad_disponible=cantidad_disponible+? WHERE id=?", (cant - c["cantidad"], c["insumo_id"]))
        if c["gasto_id"]:
            db().execute("UPDATE gastos SET fecha=?, importe=? WHERE id=?", (iso(fecha), precio, c["gasto_id"]))
        refrescar_costo_unitario(c["insumo_id"])
        db().commit()
        flash("Compra corregida.", "ok")
        return redirect(url_for("insumo_detalle", iid=c["insumo_id"]))

    @app.post("/compras/<int:cid>/eliminar")
    @login_required
    def compra_del(cid):
        c = q1("SELECT * FROM compras WHERE id=?", cid)
        if not c:
            abort(404)
        db().execute("UPDATE insumos SET cantidad_disponible=cantidad_disponible-? WHERE id=?", (c["cantidad"], c["insumo_id"]))
        if c["gasto_id"]:
            db().execute("DELETE FROM gastos WHERE id=?", (c["gasto_id"],))
        item_quitar_compra(cid)
        db().execute("DELETE FROM compras WHERE id=?", (cid,))
        refrescar_costo_unitario(c["insumo_id"])
        db().commit()
        flash("Compra eliminada (se descontó del stock y del gasto).", "ok")
        return redirect(url_for("insumo_detalle", iid=c["insumo_id"]))

    def asociados_insumo(iid):
        """Cuántos registros dependen de este insumo (si hay alguno, no se borra: se desactiva)."""
        return {
            "compras": q1("SELECT COUNT(*) n FROM compras WHERE insumo_id=?", iid)["n"],
            "consumos": q1("SELECT COUNT(*) n FROM consumos WHERE insumo_id=?", iid)["n"],
            "recetas": q1("SELECT COUNT(*) n FROM receta WHERE insumo_id=?", iid)["n"],
            "lineas": q1("SELECT COUNT(*) n FROM gasto_items WHERE insumo_id=?", iid)["n"],
            "ajustes": q1("SELECT COUNT(*) n FROM insumo_precios WHERE insumo_id=?", iid)["n"]}

    @app.route("/inventario/<int:iid>/eliminar", methods=["GET", "POST"])
    @login_required
    def insumo_del(iid):
        ins = q1("SELECT * FROM insumos WHERE id=?", iid)
        if not ins:
            abort(404)
        aso = asociados_insumo(iid)
        con_historia = sum(aso.values()) > 0
        if request.method == "GET":
            return render_template("insumo_eliminar.html", ins=ins, aso=aso, con_historia=con_historia)
        accion = request.form.get("accion", "desactivar")
        if accion == "eliminar":
            if con_historia:
                bad("Este insumo tiene compras, consumos o recetas asociadas, así que no se puede eliminar. Podés desactivarlo.")
                return redirect(url_for("insumo_del", iid=iid))
            db().execute("DELETE FROM insumos WHERE id=?", (iid,))
            db().commit()
            flash("Insumo eliminado (no tenía compras, consumos ni recetas).", "ok")
            return redirect(url_for("inventario"))
        # desactivar (archivar): se conserva todo el historial; los servicios y consumos mantienen nombre y costo
        db().execute("UPDATE insumos SET activo=0 WHERE id=?", (iid,))
        db().commit()
        flash("Insumo desactivado. Se conserva todo su historial; podés restaurarlo desde «Ver archivados».", "ok")
        return redirect(url_for("inventario"))

    @app.post("/inventario/<int:iid>/restaurar")
    @login_required
    def insumo_restore(iid):
        db().execute("UPDATE insumos SET activo=1 WHERE id=?", (iid,))
        db().commit()
        flash("Insumo restaurado.", "ok")
        return redirect(url_for("insumo_detalle", iid=iid))

    # ---------- consumo por servicio
    @app.route("/consumo")
    @login_required
    def consumo():
        servs = q("SELECT * FROM servicios WHERE activo=1 ORDER BY nombre")
        sid = request.args.get("servicio", type=int) or (servs[0]["id"] if servs else None)
        svc = q1("SELECT * FROM servicios WHERE id=?", sid) if sid else None
        rec = receta_servicio(sid) if svc else None
        roles = lista("roles_" + svc["grupo"]) if svc else []
        insumos = q("SELECT id,nombre,marca,unidad,costo_unitario FROM insumos WHERE activo=1 ORDER BY nombre")
        return render_template("consumo.html", servs=servs, svc=svc, rec=rec, roles=roles, insumos=insumos)

    @app.post("/consumo/<int:sid>/linea")
    @login_required
    def linea_add(sid):
        f = request.form
        try:
            rol = f.get("rol", "").strip()
            ins = int(f["insumo_id"]) if f.get("insumo_id", "").isdigit() else None
            cant = num(f.get("cantidad"), None, 0)
            if not rol or not ins:
                raise ValueError
            if cant is None:
                raise ValueError
        except ValueError:
            bad("Elegí el rol, el insumo y cuánto usás por servicio.")
            return redirect(url_for("consumo", servicio=sid))
        db().execute("INSERT INTO receta(servicio_id,rol,insumo_id,cantidad,estimado) VALUES(?,?,?,?,?)",
                     (sid, rol, ins, cant, 1 if f.get("estimado") else 0))
        db().commit()
        flash("Material agregado al servicio.", "ok")
        return redirect(url_for("consumo", servicio=sid))

    @app.post("/consumo/linea/<int:lid>/editar")
    @login_required
    def linea_edit(lid):
        l = q1("SELECT * FROM receta WHERE id=?", lid)
        if not l:
            abort(404)
        f = request.form
        try:
            cant = num(f.get("cantidad"), None, 0)
            if cant is None:
                raise ValueError
        except ValueError:
            bad("Ingresá una cantidad válida (0 o más).")
            return redirect(url_for("consumo", servicio=l["servicio_id"]))
        ins = int(f["insumo_id"]) if f.get("insumo_id", "").isdigit() else l["insumo_id"]
        db().execute("UPDATE receta SET rol=?,insumo_id=?,cantidad=?,estimado=? WHERE id=?",
                     (f.get("rol", l["rol"]).strip() or l["rol"], ins, cant, 1 if f.get("estimado") else 0, lid))
        db().commit()
        flash("Consumo actualizado.", "ok")
        return redirect(url_for("consumo", servicio=l["servicio_id"]))

    @app.post("/consumo/linea/<int:lid>/eliminar")
    @login_required
    def linea_del(lid):
        l = q1("SELECT servicio_id FROM receta WHERE id=?", lid)
        if l:
            db().execute("DELETE FROM receta WHERE id=?", (lid,))
            db().commit()
            flash("Material quitado de este servicio (los ingresos ya registrados no cambian).", "ok")
        return redirect(url_for("consumo", servicio=l["servicio_id"] if l else None))

    # ---------- servicios
    @app.route("/servicios")
    @login_required
    def servicios():
        ind, lab, gg = hora_indep(), valor_ref_laboral(), gastos_generales_info()
        filas = [costos_servicio(s, ind, lab, gg) for s in q("SELECT * FROM servicios WHERE activo=1 ORDER BY nombre")]
        return render_template("servicios.html", filas=filas, ind=ind)

    @app.route("/servicios/nuevo", methods=["GET", "POST"])
    @app.route("/servicios/<int:sid>/editar", methods=["GET", "POST"])
    @login_required
    def servicio_form(sid=None):
        reg = q1("SELECT * FROM servicios WHERE id=?", sid) if sid else None
        if sid and not reg:
            abort(404)
        if request.method == "POST":
            f = request.form
            try:
                nombre = f.get("nombre", "").strip()
                if not nombre:
                    raise ValueError("Escribí el nombre del servicio.")
                dur = num(f.get("duracion_min"), None, 1)
                precio = num(f.get("precio_actual"), None, 0)
                marg = num(f.get("margen"), None, 0)
                if marg is not None and marg >= 100:
                    raise ValueError("El margen debe ser menor a 100%.")
                ggm = num(f.get("gasto_general_manual"), None, 0)
                grupo = f.get("grupo") if f.get("grupo") in dbm.GRUPOS else "otros"
            except ValueError as e:
                bad(str(e) if len(str(e)) > 25 else "Revisá los números ingresados.")
                return render_template("servicio_form.html", reg=f, sid=sid), 400
            vals = (nombre, f.get("descripcion", "").strip(), grupo, dur, marg, ggm)
            if sid:
                if precio != reg["precio_actual"]:
                    db().execute("INSERT INTO precios_hist(servicio_id,servicio_nombre,fecha,precio_anterior,precio_nuevo,motivo) "
                                 "VALUES(?,?,?,?,?,?)", (sid, nombre, iso(hoy()), reg["precio_actual"], precio, "Edición manual"))
                db().execute("UPDATE servicios SET nombre=?,descripcion=?,grupo=?,duracion_min=?,margen=?,gasto_general_manual=?,"
                             "precio_actual=? WHERE id=?", vals + (precio, sid))
            else:
                nid = db().execute("INSERT INTO servicios(nombre,descripcion,grupo,duracion_min,margen,gasto_general_manual,"
                                   "precio_actual) VALUES(?,?,?,?,?,?,?)", vals + (precio,)).lastrowid
                if precio is not None:
                    db().execute("INSERT INTO precios_hist(servicio_id,servicio_nombre,fecha,precio_anterior,precio_nuevo,motivo) "
                                 "VALUES(?,?,?,?,?,?)", (nid, nombre, iso(hoy()), None, precio, "Precio inicial"))
            db().commit()
            flash("Servicio guardado.", "ok")
            return redirect(url_for("servicios"))
        return render_template("servicio_form.html", reg=dict(reg) if reg else {"grupo": "otros"}, sid=sid)

    @app.post("/servicios/<int:sid>/eliminar")
    @login_required
    def servicio_del(sid):
        db().execute("DELETE FROM receta WHERE servicio_id=?", (sid,))
        db().execute("DELETE FROM servicios WHERE id=?", (sid,))
        db().commit()
        flash("Servicio eliminado. Los ingresos ya registrados conservan su nombre y costo.", "ok")
        return redirect(url_for("servicios"))

    # ---------- mi hora
    @app.route("/hora")
    @login_required
    def hora():
        refs = [ref_calc(r) for r in q("SELECT * FROM ref_laboral ORDER BY vigente DESC, id DESC")]
        return render_template("hora.html", h=hora_indep(), refs=refs, gg=gastos_generales_info())

    @app.post("/hora/independiente")
    @login_required
    def hora_save():
        f = request.form
        try:
            vals = {k: num(f.get(k), None, 0) for k in ("hora_deseado", "hora_dias", "hora_horas_dia", "hora_atencion", "hora_noprod")}
            if vals["hora_dias"] is not None and vals["hora_dias"] > 31:
                raise ValueError("Un mes tiene como máximo 31 días de trabajo.")
            if vals["hora_horas_dia"] is not None and vals["hora_horas_dia"] > 24:
                raise ValueError("Un día tiene 24 horas como máximo.")
        except ValueError as e:
            bad(str(e) if len(str(e)) > 25 else "Revisá los números ingresados.")
            return redirect(url_for("hora"))
        for k, v in vals.items():
            set_setting(k, "" if v is None else v)
        db().commit()
        flash("Tu valor de hora se recalculó.", "ok")
        return redirect(url_for("hora") + "#independiente")

    @app.route("/hora/ref/nueva", methods=["GET", "POST"])
    @app.route("/hora/ref/<int:rid>/editar", methods=["GET", "POST"])
    @login_required
    def ref_form(rid=None):
        reg = q1("SELECT * FROM ref_laboral WHERE id=?", rid) if rid else None
        if rid and not reg:
            abort(404)
        if request.method == "POST":
            f = request.form
            try:
                v = tuple(num(f.get(k), None, 0) for k in ("sueldo_mensual", "adicionales", "no_remunerativo", "horas_semanales"))
                if v[3] is not None and (v[3] <= 0 or v[3] > 70):
                    raise ValueError("Las horas semanales deben estar entre 1 y 70.")
                fuente = f.get("fuente", "").strip()
                if not fuente:
                    raise ValueError("Indicá la fuente consultada.")
            except ValueError as e:
                bad(str(e) if len(str(e)) > 25 else "Revisá los números ingresados.")
                return render_template("ref_form.html", reg=f, rid=rid), 400
            txt = tuple((f.get(k) or "").strip() for k in ("fuente", "url", "fecha_publicacion", "fecha_vigencia",
                                                          "fecha_consulta", "convenio", "categoria", "notas"))
            vig = 1 if f.get("vigente") else 0
            if vig:
                db().execute("UPDATE ref_laboral SET vigente=0")
            cols = "fuente,url,fecha_publicacion,fecha_vigencia,fecha_consulta,convenio,categoria,notas,sueldo_mensual,adicionales,no_remunerativo,horas_semanales,vigente"
            if rid:
                db().execute("UPDATE ref_laboral SET " + ",".join(c + "=?" for c in cols.split(",")) + " WHERE id=?", txt + v + (vig, rid))
            else:
                db().execute("INSERT INTO ref_laboral(%s) VALUES(%s)" % (cols, ",".join("?" * 13)), txt + v + (vig,))
            db().commit()
            flash("Referencia laboral guardada.", "ok")
            return redirect(url_for("hora") + "#laboral")
        return render_template("ref_form.html", reg=dict(reg) if reg else {"fecha_consulta": iso(hoy())}, rid=rid)

    @app.post("/hora/ref/<int:rid>/usar")
    @login_required
    def ref_usar(rid):
        r = q1("SELECT * FROM ref_laboral WHERE id=?", rid)
        if not r:
            abort(404)
        valor = request.form.get("usar") == "1"
        db().execute("UPDATE ref_laboral SET vigente=0")
        if valor:
            db().execute("UPDATE ref_laboral SET vigente=1 WHERE id=?", (rid,))
        db().commit()
        flash("Esta referencia se usa ahora en la calculadora de precios." if valor else "Ninguna referencia laboral se usa en los cálculos.", "ok")
        return redirect(url_for("hora") + "#laboral")

    @app.post("/hora/ref/<int:rid>/eliminar")
    @login_required
    def ref_del(rid):
        db().execute("DELETE FROM ref_laboral WHERE id=?", (rid,))
        db().commit()
        flash("Referencia eliminada.", "ok")
        return redirect(url_for("hora") + "#laboral")

    # ---------- gastos generales
    @app.route("/generales")
    @login_required
    def generales():
        rows = q("SELECT * FROM gastos_generales ORDER BY id")
        gg = gastos_generales_info()
        svcs = q("SELECT * FROM servicios WHERE activo=1 ORDER BY nombre")
        reparto = [{"s": s, "m": gg_para_servicio(s, gg)} for s in svcs]
        # comparación con los gastos reales cargados el último mes completo (solo informativa)
        ini = (hoy().replace(day=1) - timedelta(days=1)).replace(day=1)
        fin = hoy().replace(day=1) - timedelta(days=1)
        real = q1("SELECT COALESCE(SUM(importe),0) t FROM gastos WHERE tipo='fijo' AND fecha BETWEEN ? AND ?", iso(ini), iso(fin))["t"]
        return render_template("generales.html", rows=rows, gg=gg, reparto=reparto, real=real, mes_real=MESES[ini.month])

    @app.route("/generales/nuevo", methods=["POST"])
    @app.route("/generales/<int:gid>/editar", methods=["POST"])
    @login_required
    def general_save(gid=None):
        f = request.form
        try:
            c = f.get("concepto", "").strip()
            imp = num(f.get("importe_mensual"), None, 0)
            if not c or imp is None:
                raise ValueError
        except ValueError:
            bad("Completá el concepto y el importe mensual.")
            return redirect(url_for("generales"))
        est = 1 if f.get("estimado") else 0
        if gid:
            db().execute("UPDATE gastos_generales SET concepto=?,importe_mensual=?,estimado=?,observaciones=? WHERE id=?",
                         (c, imp, est, f.get("observaciones", "").strip(), gid))
        else:
            db().execute("INSERT INTO gastos_generales(concepto,importe_mensual,estimado,observaciones) VALUES(?,?,?,?)",
                         (c, imp, est, f.get("observaciones", "").strip()))
        db().commit()
        flash("Gasto general guardado.", "ok")
        return redirect(url_for("generales"))

    @app.post("/generales/<int:gid>/eliminar")
    @login_required
    def general_del(gid):
        db().execute("DELETE FROM gastos_generales WHERE id=?", (gid,))
        db().commit()
        flash("Gasto general eliminado.", "ok")
        return redirect(url_for("generales"))

    @app.post("/generales/criterio")
    @login_required
    def general_criterio():
        f = request.form
        crit = f.get("gg_criterio")
        if crit not in ("horas", "servicios", "manual"):
            abort(400)
        try:
            sm = num(f.get("gg_servicios_mes"), None, 1)
        except ValueError:
            bad("La cantidad de servicios por mes debe ser un número mayor a 0.")
            return redirect(url_for("generales"))
        set_setting("gg_criterio", crit)
        set_setting("gg_servicios_mes", "" if sm is None else sm)
        db().commit()
        flash("Criterio de reparto actualizado.", "ok")
        return redirect(url_for("generales"))

    # ---------- precios
    @app.route("/precios")
    @login_required
    def precios():
        ind, lab, gg = hora_indep(), valor_ref_laboral(), gastos_generales_info()
        filas = [costos_servicio(s, ind, lab, gg) for s in q("SELECT * FROM servicios WHERE activo=1 ORDER BY nombre")]
        return render_template("precios.html", filas=filas, ind=ind, lab=lab, gg=gg, margen=setting_num("margen_default"))

    @app.post("/precios/margen")
    @login_required
    def precios_margen():
        try:
            m = num(request.form.get("margen_default"), None, 0)
            if m is not None and m >= 100:
                raise ValueError
        except ValueError:
            bad("El margen debe estar entre 0 y 99,9%.")
            return redirect(url_for("precios"))
        set_setting("margen_default", "" if m is None else m)
        db().commit()
        flash("Porcentaje de ganancia guardado. Tus precios actuales NO se modificaron.", "ok")
        return redirect(url_for("precios"))

    @app.post("/precios/<int:sid>/aplicar")
    @login_required
    def precio_aplicar(sid):
        """Único camino para cambiar un precio desde la calculadora: botón explícito + confirmación."""
        s = q1("SELECT * FROM servicios WHERE id=?", sid)
        if not s:
            abort(404)
        try:
            nuevo = num(request.form.get("precio"), None, 0)
            if nuevo is None:
                raise ValueError
        except ValueError:
            bad("Precio inválido.")
            return redirect(url_for("precios"))
        nuevo = round(nuevo, 0)
        db().execute("INSERT INTO precios_hist(servicio_id,servicio_nombre,fecha,precio_anterior,precio_nuevo,motivo) VALUES(?,?,?,?,?,?)",
                     (sid, s["nombre"], iso(hoy()), s["precio_actual"], nuevo, "Aplicado desde la calculadora (%s)" % request.form.get("ref", "")))
        db().execute("UPDATE servicios SET precio_actual=? WHERE id=?", (nuevo, sid))
        db().commit()
        flash("Precio de «%s» actualizado a %s (autorizado por vos)." % (s["nombre"], ars(nuevo)), "ok")
        return redirect(url_for("precios"))

    # ---------- informes
    @app.route("/informes")
    @login_required
    def informes():
        anio = request.args.get("anio", type=int) or hoy().year
        meses = []
        for m in range(1, 13):
            d = date(anio, m, 1)
            h = date(anio + (m == 12), m % 12 + 1, 1) - timedelta(days=1)
            r = resumen(d, h)
            r["mes"] = m
            meses.append(r)
        mx = max([x["cobrado"] for x in meses] + [x["gastos"] for x in meses] + [1])
        for x in meses:
            x["hi"], x["hg"] = round(x["cobrado"] / mx * 100, 1), round(x["gastos"] / mx * 100, 1)
        d, h = date(anio, 1, 1), date(anio, 12, 31)
        a = request.args.get("a", "") or iso(hoy().replace(day=1))[:7]
        b = request.args.get("b", "") or iso((hoy().replace(day=1) - timedelta(days=1)))[:7]

        def mes_res(ym):
            try:
                y, m = int(ym[:4]), int(ym[5:7])
                d0 = date(y, m, 1)
                return resumen(d0, date(y + (m == 12), m % 12 + 1, 1) - timedelta(days=1))
            except (ValueError, IndexError):
                return None
        ra, rb = mes_res(a), mes_res(b)
        ind, lab, gg = hora_indep(), valor_ref_laboral(), gastos_generales_info()
        costos = [costos_servicio(s, ind, lab, gg) for s in q("SELECT * FROM servicios WHERE activo=1 ORDER BY nombre")]
        usados = q("""SELECT c.insumo_nombre n, c.unidad unidad, SUM(c.cantidad) cant, SUM(c.costo) costo,
                      COUNT(DISTINCT c.ingreso_id) veces
                      FROM consumos c JOIN ingresos i ON i.id=c.ingreso_id WHERE i.fecha BETWEEN ? AND ?
                      GROUP BY c.insumo_nombre, c.unidad ORDER BY costo DESC""", iso(d), iso(h))
        ins_id = request.args.get("insumo", type=int)
        evol = None
        if ins_id:
            ins = q1("SELECT * FROM insumos WHERE id=?", ins_id)
            if ins:
                cs = q("SELECT * FROM compras WHERE insumo_id=? ORDER BY fecha, id", ins_id)
                evol, prev = [], None
                for c in cs:
                    evol.append({"c": c, "var": ((c["costo_unitario"] / prev - 1) * 100) if prev else None})
                    prev = c["costo_unitario"]
                evol = {"ins": ins, "filas": evol}
        hist_precios = q("SELECT * FROM precios_hist ORDER BY fecha DESC, id DESC LIMIT 50")
        return render_template("informes.html", anio=anio, meses=meses, rentables=mas_rentables(d, h, 20), costos=costos,
                               usados=usados, insumos=q("SELECT id,nombre FROM insumos ORDER BY nombre"), evol=evol,
                               ins_id=ins_id, hist_precios=hist_precios, a=a, b=b, ra=ra, rb=rb)

    EXPORTS = {
        "ingresos": ("SELECT fecha,servicio_nombre servicio,clienta,cantidad,importe,descuento,importe-descuento total,cobrado,"
                     "medio_pago,costo_materiales,CASE materiales_estimado WHEN 1 THEN 'estimado' ELSE 'real' END materiales,observaciones FROM ingresos ORDER BY fecha"),
        "gastos": "SELECT fecha,descripcion,categoria,tipo,importe,proveedor,medio_pago,observaciones FROM gastos ORDER BY fecha",
        "inventario": ("SELECT nombre,marca,categoria,unidad,cantidad_disponible,costo_unitario,cantidad_disponible*costo_unitario valor,"
                       "stock_minimo,proveedor,CASE activo WHEN 1 THEN 'activo' ELSE 'archivado' END estado FROM insumos ORDER BY nombre"),
        "compras_detalle": ("SELECT c.id compra_n,c.fecha,c.proveedor,c.medio_pago,i.nombre producto,i.categoria,i.precio_unit,i.cantidad,"
                            "i.subtotal,CASE WHEN i.insumo_id IS NULL THEN 'gasto' ELSE 'inventario' END destino "
                            "FROM gasto_items i JOIN gasto_compras c ON c.id=i.gc_id ORDER BY c.fecha, c.id, i.id"),
        "compras": "SELECT fecha,insumo_nombre,cantidad,unidad,precio_total,costo_unitario,proveedor,observaciones FROM compras ORDER BY fecha",
        "consumos": ("SELECT i.fecha,c.insumo_nombre,c.cantidad,c.unidad,c.costo,CASE c.estimado WHEN 1 THEN 'estimado' ELSE 'real' END tipo "
                     "FROM consumos c JOIN ingresos i ON i.id=c.ingreso_id ORDER BY i.fecha"),
        "servicios": "SELECT nombre,grupo,duracion_min,precio_actual,margen FROM servicios ORDER BY nombre",
        "precios": "SELECT fecha,servicio_nombre,precio_anterior,precio_nuevo,motivo FROM precios_hist ORDER BY fecha",
    }

    @app.route("/exportar/<nombre>.csv")
    @login_required
    def exportar(nombre):
        if nombre not in EXPORTS:
            abort(404)
        cur = db().execute(EXPORTS[nombre])
        buf = io.StringIO()
        w = csv.writer(buf, delimiter=";")
        w.writerow([d[0] for d in cur.description])
        for r in cur:
            w.writerow([("" if v is None else (str(v).replace(".", ",") if isinstance(v, float) else v)) for v in r])
        return Response("﻿" + buf.getvalue(), mimetype="text/csv; charset=utf-8",
                        headers={"Content-Disposition": "attachment; filename=ap_%s_%s.csv" % (nombre, iso(hoy()))})

    # ---------- configuración
    @app.route("/config")
    @login_required
    def config():
        cats_g = q("""SELECT c.*, (SELECT COUNT(*) FROM gastos g WHERE g.categoria=c.nombre) usos FROM categorias c
                      WHERE tipo='gasto' ORDER BY id""")
        cats_m = q("""SELECT c.*, (SELECT COUNT(*) FROM insumos i WHERE i.categoria=c.nombre) usos FROM categorias c
                      WHERE tipo='material' ORDER BY id""")
        u = q1("SELECT email FROM users WHERE id=?", session["uid"])
        return render_template("config.html", cats_g=cats_g, cats_m=cats_m, backups=dbm.list_backups(), email=u["email"],
                               sistema=dbm.estado_sistema(), aviso=aviso_copia())

    @app.post("/config/general")
    @login_required
    def config_general():
        f = request.form
        set_setting("studio_nombre", f.get("studio_nombre", "").strip() or "AP NAILS STUDIO")
        set_setting("mostrar_decimales", "si" if f.get("mostrar_decimales") == "si" else "no")
        try:
            m = num(f.get("margen_default"), None, 0)
            if m is not None and m >= 100:
                raise ValueError
            set_setting("margen_default", "" if m is None else m)
        except ValueError:
            bad("El margen debe estar entre 0 y 99,9%.")
            return redirect(url_for("config"))
        set_setting("medios_pago", "\n".join(x.strip() for x in f.get("medios_pago", "").splitlines() if x.strip()))
        for gname in dbm.GRUPOS:
            set_setting("roles_" + gname, "\n".join(x.strip() for x in f.get("roles_" + gname, "").splitlines() if x.strip()))
        db().commit()
        flash("Configuración guardada.", "ok")
        return redirect(url_for("config"))

    @app.post("/config/categoria")
    @login_required
    def cat_add():
        tipo, nombre = request.form.get("tipo"), request.form.get("nombre", "").strip()
        if tipo not in ("gasto", "material") or not nombre:
            bad("Escribí el nombre de la categoría.")
        else:
            try:
                db().execute("INSERT INTO categorias(tipo,nombre) VALUES(?,?)", (tipo, nombre))
                db().commit()
                flash("Categoría agregada.", "ok")
            except Exception:
                bad("Esa categoría ya existe.")
        return redirect(url_for("config") + "#categorias")

    @app.post("/config/categoria/<int:cid>/eliminar")
    @login_required
    def cat_del(cid):
        c = q1("SELECT * FROM categorias WHERE id=?", cid)
        if c:
            usos = (q1("SELECT COUNT(*) n FROM gastos WHERE categoria=?", c["nombre"]) if c["tipo"] == "gasto"
                    else q1("SELECT COUNT(*) n FROM insumos WHERE categoria=?", c["nombre"]))["n"]
            if usos:
                bad("No se puede eliminar: hay %d registros que usan esta categoría." % usos)
            else:
                db().execute("DELETE FROM categorias WHERE id=?", (cid,))
                db().commit()
                flash("Categoría eliminada.", "ok")
        return redirect(url_for("config") + "#categorias")

    @app.post("/config/password")
    @login_required
    def cambiar_password():
        f = request.form
        u = q1("SELECT * FROM users WHERE id=?", session["uid"])
        if not check_password_hash(u["password_hash"], f.get("actual", "")):
            bad("La contraseña actual no es correcta.")
        elif len(f.get("nueva", "")) < 10:
            bad("La nueva contraseña debe tener al menos 10 caracteres.")
        elif f.get("nueva") != f.get("repetir"):
            bad("Las contraseñas nuevas no coinciden.")
        else:
            db().execute("UPDATE users SET password_hash=? WHERE id=?", (generate_password_hash(f["nueva"]), u["id"]))
            db().commit()
            flash("Contraseña actualizada.", "ok")
        return redirect(url_for("config") + "#seguridad")

    @app.post("/config/backup/crear")
    @login_required
    def backup_crear():
        db().commit()
        try:
            flash("Copia creada y verificada: %s. Descargala para tenerla fuera del servidor." % dbm.make_backup("manual"), "ok")
        except RuntimeError as e:
            bad(str(e))
        return redirect(url_for("config") + "#copias")

    @app.get("/config/backup/<nombre>/descargar")
    @login_required
    def backup_descargar(nombre):
        if not dbm.BACKUP_RE.match(nombre) or not os.path.isfile(os.path.join(dbm.BACKUP_DIR, nombre)):
            abort(404)
        set_setting("ultima_descarga_copia", datetime.now().isoformat(timespec="seconds"))
        db().commit()
        return send_file(os.path.join(dbm.BACKUP_DIR, nombre), as_attachment=True)

    @app.post("/config/backup/<nombre>/restaurar")
    @login_required
    def backup_restaurar(nombre):
        db().commit()
        try:
            dbm.restore_backup(nombre)
            flash("Datos restaurados desde la copia. Antes se guardó una copia «previa» por seguridad.", "ok")
        except ValueError as e:
            bad(str(e))
        return redirect(url_for("config") + "#copias")

    # Módulo independiente: Deudas y cuotas (usa las mismas tablas de login/gastos, no modifica otros módulos)
    from deudas import register_deudas
    register_deudas(app, sys.modules[__name__])
    from compras_gasto import register_compras
    register_compras(app, sys.modules[__name__])
    from web_turnos import register_web
    register_web(app, sys.modules[__name__])


app = create_app()

if __name__ == "__main__":
    app.run(debug=False, host="127.0.0.1", port=int(os.environ.get("PORT", 5000)))
