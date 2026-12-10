"""Ingresos de la web de turnos (AP NAILS STUDIO) → AP ADMIN, con REVISIÓN MANUAL obligatoria.

Reglas (acordadas con la dueña):
- Nada entra a Ingresos sin que ella lo acepte. No hay modo automático.
- Un cobro (seña, saldo, pago) cuenta como ingreso el día que el dinero se recibió, y solo si la web lo registró como cobrado.
- «Servicio realizado» NO es plata: sirve para llevar el consumo de materiales. Se carga con importe $0 / cobrado $0
  para que nunca se cuente dos veces el mismo dinero.
- Una sola vez por cobro (web_id único): sincronizar mil veces no duplica nada.
- Si algo cambia o desaparece en la web después de aceptado, se AVISA; nunca se modifica solo.
- No se cambia el catálogo de servicios solo: las equivalencias las elige ella.
- La web solo envía «Nombre I.» (sin DNI, teléfono ni email). El token vive solo en variables de entorno.
- La conexión es solo de lectura: AP ADMIN nunca escribe en la web.
"""
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta

from flask import abort, flash, redirect, render_template, request, url_for

MAX_BYTES = 2_000_000
TIMEOUT = 15
CAT_TXT = {"sena": "Seña", "pago_final": "Saldo", "pago_completo": "Pago completo", "servicio": "Servicio", "otro": "Otro cobro"}


def config_web():
    url = (os.environ.get("WEB_TURNOS_URL") or "").strip().rstrip("/")
    tok = (os.environ.get("WEB_TURNOS_TOKEN") or "").strip()
    return url, tok


def url_valida(url):
    p = urllib.parse.urlparse(url)
    if p.scheme == "https" and p.hostname:
        return True
    return p.scheme == "http" and p.hostname in ("localhost", "127.0.0.1")  # http solo para pruebas locales


def descargar(desde, hasta):
    """Pide los datos a la web (solo lectura). Devuelve (dict, None) o (None, mensaje_de_error)."""
    url, tok = config_web()
    if not url or not tok:
        return None, "Falta configurar la conexión (WEB_TURNOS_URL y WEB_TURNOS_TOKEN en Render)."
    if not url_valida(url):
        return None, "La dirección de la web debe empezar con https://."
    req = urllib.request.Request(f"{url}/api/export/v1/ingresos?" + urllib.parse.urlencode({"desde": desde, "hasta": hasta}),
                                 headers={"Authorization": "Bearer " + tok, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            raw = r.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            return None, "La respuesta de la web es demasiado grande."
        data = json.loads(raw.decode("utf-8"))
    except urllib.error.HTTPError as e:
        msg = {401: "La web rechazó la clave (token). Revisá que sea la misma en las dos páginas.",
               404: "La web todavía no tiene activada la conexión.", 429: "La web pidió esperar unos minutos."}
        return None, msg.get(e.code, f"La web respondió con error {e.code}.")
    except (urllib.error.URLError, TimeoutError, OSError):
        return None, "No se pudo conectar con la web (puede estar dormida: probá de nuevo en un minuto)."
    except (ValueError, UnicodeDecodeError):
        return None, "La web respondió algo que no se entiende."
    if not isinstance(data, dict) or data.get("version") != 1:
        return None, "La web respondió con un formato que esta versión no conoce."
    return data, None


def register_web(app, A):
    q, q1, db, num, pdate, iso, hoy, bad = A.q, A.q1, A.db, A.num, A.pdate, A.iso, A.hoy, A.bad
    login_required = A.login_required

    def ahora():
        return datetime.now(A.TZ).strftime("%Y-%m-%d %H:%M")

    def pendientes_total():
        return (q1("SELECT COUNT(*) n FROM web_cobros WHERE estado='pendiente'")["n"]
                + q1("SELECT COUNT(*) n FROM web_realizados WHERE estado='pendiente'")["n"])

    def avisos_total():
        return (q1("SELECT COUNT(*) n FROM web_cobros WHERE aviso IS NOT NULL AND estado!='descartado'")["n"]
                + q1("SELECT COUNT(*) n FROM web_realizados WHERE aviso IS NOT NULL AND estado!='descartado'")["n"])

    @app.context_processor
    def _web_badge():
        try:
            from flask import session
            if session.get("uid"):
                return {"web_pend": pendientes_total()}
        except Exception:
            pass
        return {"web_pend": 0}

    # ------------------------------------------------------------ sincronización
    def num_o_none(v):
        try:
            return float(v)
        except (TypeError, ValueError):
            return None

    def sincronizar(data):
        """Aplica lo recibido SIN tocar Ingresos. Devuelve (nuevos, cambios)."""
        nuevos = cambios = 0
        c = db()
        # catálogo de la web: solo se guarda la lista; las equivalencias existentes se conservan
        for s in data.get("catalogo") or []:
            if not isinstance(s.get("id"), int):
                continue
            c.execute("""INSERT INTO web_servicios(web_id,nombre,categoria,activo,precio) VALUES(?,?,?,?,?)
                         ON CONFLICT(web_id) DO UPDATE SET nombre=excluded.nombre, categoria=excluded.categoria,
                         activo=excluded.activo, precio=excluded.precio""",
                      (s["id"], str(s.get("nombre") or "")[:120], str(s.get("categoria") or "")[:60],
                       1 if s.get("activo", True) else 0, num_o_none(s.get("precio"))))
        desde, hasta = data.get("desde"), data.get("hasta")
        visto = ahora()
        ids_cobros, ids_real = set(), set()
        for x in data.get("cobros") or []:
            wid = x.get("id")
            imp = num_o_none(x.get("importe"))
            if not isinstance(wid, int) or imp is None or imp <= 0 or not x.get("fecha"):
                continue
            ids_cobros.add(wid)
            t = x.get("turno") or {}
            vals = dict(fecha=str(x["fecha"])[:10], importe=imp, medio=str(x.get("medio") or "")[:40],
                        categoria=str(x.get("categoria") or "")[:30], descripcion=str(x.get("descripcion") or "")[:120],
                        turno_id=t.get("id"), turno_fecha=t.get("fecha"), servicio_web_id=t.get("servicio_id"),
                        servicio_web=str(t.get("servicio") or "")[:120], clienta=str(t.get("clienta") or "")[:60])
            cur = q1("SELECT * FROM web_cobros WHERE web_id=?", wid)
            if not cur:
                c.execute("""INSERT INTO web_cobros(web_id,fecha,importe,medio,categoria,descripcion,turno_id,turno_fecha,
                          servicio_web_id,servicio_web,clienta,visto) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                          (wid, vals["fecha"], vals["importe"], vals["medio"], vals["categoria"], vals["descripcion"],
                           vals["turno_id"], vals["turno_fecha"], vals["servicio_web_id"], vals["servicio_web"],
                           vals["clienta"], visto))
                nuevos += 1
                continue
            dif = [k for k in ("fecha", "importe", "medio") if (cur[k] != vals[k] if k != "importe" else abs(cur[k] - vals[k]) > 0.005)]
            if dif and cur["estado"] != "descartado":
                if cur["estado"] == "pendiente":
                    c.execute("UPDATE web_cobros SET fecha=?,importe=?,medio=?,aviso=? WHERE id=?",
                              (vals["fecha"], vals["importe"], vals["medio"], "Cambió en la web: revisá los datos nuevos.", cur["id"]))
                else:  # aceptado: se avisa, no se toca el ingreso
                    c.execute("UPDATE web_cobros SET aviso=? WHERE id=?",
                              (f"En la web ahora figura {vals['fecha']} · ${vals['importe']:,.0f}. Tu ingreso quedó como lo aceptaste.".replace(",", "."), cur["id"]))
                cambios += 1
            elif cur["aviso"] and cur["aviso"].startswith("Ya no aparece") and cur["estado"] != "descartado":
                c.execute("UPDATE web_cobros SET aviso=NULL WHERE id=?", (cur["id"],))
            c.execute("UPDATE web_cobros SET visto=? WHERE id=?", (visto, cur["id"]))
        for x in data.get("servicios_realizados") or []:
            tid = x.get("turno_id")
            if not isinstance(tid, int) or not x.get("fecha"):
                continue
            ids_real.add(tid)
            vals = dict(fecha=str(x["fecha"])[:10], hora=str(x.get("hora") or "")[:5], sid=x.get("servicio_id"),
                        sv=str(x.get("servicio") or "")[:120], cl=str(x.get("clienta") or "")[:60],
                        pf=num_o_none(x.get("precio_final")), cw=num_o_none(x.get("cobrado_web")),
                        ss=num_o_none(x.get("saldo_sin_cobrar")))
            cur = q1("SELECT * FROM web_realizados WHERE turno_id=?", tid)
            if not cur:
                c.execute("""INSERT INTO web_realizados(turno_id,fecha,hora,servicio_web_id,servicio_web,clienta,precio_final,
                          cobrado_web,saldo_sin_cobrar,visto) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                          (tid, vals["fecha"], vals["hora"], vals["sid"], vals["sv"], vals["cl"], vals["pf"], vals["cw"], vals["ss"], visto))
                nuevos += 1
                continue
            if cur["estado"] != "descartado" and (cur["fecha"] != vals["fecha"] or cur["servicio_web"] != vals["sv"]):
                if cur["estado"] == "pendiente":
                    c.execute("UPDATE web_realizados SET fecha=?,hora=?,servicio_web_id=?,servicio_web=?,aviso=? WHERE id=?",
                              (vals["fecha"], vals["hora"], vals["sid"], vals["sv"], "Cambió en la web: revisá los datos nuevos.", cur["id"]))
                else:
                    c.execute("UPDATE web_realizados SET aviso=? WHERE id=?",
                              (f"En la web ahora figura {vals['sv']} el {vals['fecha']}. Lo que cargaste quedó como estaba.", cur["id"]))
                cambios += 1
            # el estado de cobro puede cambiar (se cobró el saldo): es solo informativo
            c.execute("UPDATE web_realizados SET precio_final=?,cobrado_web=?,saldo_sin_cobrar=?,visto=? WHERE id=?",
                      (vals["pf"], vals["cw"], vals["ss"], visto, cur["id"]))
        # lo que estaba dentro del rango consultado y ya no llegó: se avisa (puede haberse borrado en la web)
        if desde and hasta:
            for r in q("SELECT * FROM web_cobros WHERE fecha BETWEEN ? AND ? AND estado!='descartado'", desde, hasta):
                if r["web_id"] not in ids_cobros and not (r["aviso"] or "").startswith("Ya no aparece"):
                    c.execute("UPDATE web_cobros SET aviso=? WHERE id=?",
                              ("Ya no aparece en la web (¿se borró o se corrigió?). Revisalo antes de confiar en este ingreso.", r["id"]))
                    cambios += 1
            for r in q("SELECT * FROM web_realizados WHERE fecha BETWEEN ? AND ? AND estado!='descartado'", desde, hasta):
                if r["turno_id"] not in ids_real and not (r["aviso"] or "").startswith("Ya no aparece"):
                    c.execute("UPDATE web_realizados SET aviso=? WHERE id=?",
                              ("Ya no figura como realizado en la web. Revisalo.", r["id"]))
                    cambios += 1
        c.execute("INSERT INTO web_sync_log(cuando,ok,nuevos,cambios,detalle) VALUES(?,?,?,?,?)",
                  (visto, 1, nuevos, cambios, f"{desde} a {hasta}"))
        c.commit()
        return nuevos, cambios

    # ------------------------------------------------------------ equivalencias
    def servicio_ap(web_id):
        if web_id is None:
            return None
        r = q1("""SELECT s.* FROM web_servicios w JOIN servicios s ON s.id=w.servicio_id
                  WHERE w.web_id=? AND s.activo=1""", web_id)
        return r

    # ------------------------------------------------------------ pantallas
    @app.get("/web", endpoint="web_ingresos")
    @login_required
    def web_ingresos():
        ver = request.args.get("ver", "pendiente")
        if ver not in ("pendiente", "aceptado", "descartado"):
            ver = "pendiente"
        cobros = q("SELECT * FROM web_cobros WHERE estado=? ORDER BY fecha DESC, id DESC LIMIT 300", ver)
        reales = q("SELECT * FROM web_realizados WHERE estado=? ORDER BY fecha DESC, id DESC LIMIT 300", ver)
        mapa = {r["web_id"]: servicio_ap(r["web_id"]) for r in q("SELECT web_id FROM web_servicios")}
        cuentas = {e: q1("SELECT (SELECT COUNT(*) FROM web_cobros WHERE estado=?)+(SELECT COUNT(*) FROM web_realizados WHERE estado=?) n", e, e)["n"]
                   for e in ("pendiente", "aceptado", "descartado")}
        url, tok = config_web()
        ult = q1("SELECT * FROM web_sync_log ORDER BY id DESC LIMIT 1")
        return render_template("web_ingresos.html", ver=ver, cobros=cobros, reales=reales, mapa=mapa, cuentas=cuentas,
                               configurado=bool(url and tok), ult=ult, avisos=avisos_total(), CAT_TXT=CAT_TXT,
                               desde_def=iso(hoy() - timedelta(days=60)), hasta_def=iso(hoy()))

    @app.post("/web/sincronizar", endpoint="web_sincronizar")
    @login_required
    def web_sincronizar():
        d = pdate(request.form.get("desde")) or hoy() - timedelta(days=60)
        h = pdate(request.form.get("hasta")) or hoy()
        if h < d or (h - d).days > 400:
            bad("El rango de fechas no es válido (máximo 400 días).")
            return redirect(url_for("web_ingresos"))
        data, err = descargar(iso(d), iso(h))
        if err:
            db().execute("INSERT INTO web_sync_log(cuando,ok,detalle) VALUES(?,0,?)", (ahora(), err))
            db().commit()
            bad(err)
            return redirect(url_for("web_ingresos"))
        n, cam = sincronizar(data)
        flash(f"Listo: {n} novedad(es) para revisar" + (f" y {cam} cambio(s) en la web para mirar." if cam else "."), "ok")
        return redirect(url_for("web_ingresos"))

    def crear_ingreso_de_cobro(r):
        ap = servicio_ap(r["servicio_web_id"])
        nombre = (ap["nombre"] if ap else None) or r["servicio_web"] or r["descripcion"] or CAT_TXT.get(r["categoria"], "Cobro de la web")
        tipo = CAT_TXT.get(r["categoria"], "Cobro")
        obs = f"Desde la web · {tipo}" + (f" · turno #{r['turno_id']}" if r["turno_id"] else "") + (f" · {r['servicio_web']}" if r["servicio_web"] and ap is None else "")
        medio = r["medio"] or None
        return db().execute("""INSERT INTO ingresos(fecha,servicio_id,servicio_nombre,clienta,cantidad,importe,descuento,cobrado,
                               medio_pago,observaciones,descontar_stock,costo_materiales) VALUES(?,?,?,?,0,?,0,?,?,?,0,0)""",
                            (r["fecha"], ap["id"] if ap else None, nombre, r["clienta"] or "", r["importe"], r["importe"],
                             medio, obs)).lastrowid

    @app.post("/web/cobros/accion", endpoint="web_cobros_accion")
    @login_required
    def web_cobros_accion():
        accion = request.form.get("accion")
        ids = [int(i) for i in request.form.getlist("ids") if i.isdigit()]
        if not ids:
            bad("No marcaste ningún cobro.")
            return redirect(url_for("web_ingresos"))
        hecho = 0
        for i in ids:
            r = q1("SELECT * FROM web_cobros WHERE id=?", i)
            if not r:
                continue
            if accion == "aceptar" and r["estado"] == "pendiente":
                nid = crear_ingreso_de_cobro(r)
                db().execute("UPDATE web_cobros SET estado='aceptado', ingreso_id=?, resuelto=?, aviso=NULL WHERE id=?", (nid, ahora(), i))
                hecho += 1
            elif accion == "descartar" and r["estado"] == "pendiente":
                db().execute("UPDATE web_cobros SET estado='descartado', resuelto=? WHERE id=?", (ahora(), i))
                hecho += 1
        db().commit()
        flash(f"{hecho} cobro(s) " + ("incorporado(s) a Ingresos." if accion == "aceptar" else "descartado(s)."), "ok")
        return redirect(url_for("web_ingresos"))

    @app.post("/web/cobros/<int:i>/pendiente", endpoint="web_cobro_pendiente")
    @login_required
    def web_cobro_pendiente(i):
        r = q1("SELECT * FROM web_cobros WHERE id=?", i)
        if not r:
            abort(404)
        if r["estado"] == "aceptado" and r["ingreso_id"]:
            db().execute("DELETE FROM ingresos WHERE id=?", (r["ingreso_id"],))
        db().execute("UPDATE web_cobros SET estado='pendiente', ingreso_id=NULL, resuelto=NULL WHERE id=?", (i,))
        db().commit()
        flash("Volvió a pendiente" + (" y se quitó el ingreso que se había creado." if r["estado"] == "aceptado" else "."), "ok")
        return redirect(url_for("web_ingresos"))

    @app.post("/web/realizados/<int:i>/descartar", endpoint="web_real_descartar")
    @login_required
    def web_real_descartar(i):
        r = q1("SELECT * FROM web_realizados WHERE id=?", i)
        if not r or r["estado"] != "pendiente":
            abort(404)
        db().execute("UPDATE web_realizados SET estado='descartado', resuelto=? WHERE id=?", (ahora(), i))
        db().commit()
        flash("Servicio descartado (no se cargó en Ingresos).", "ok")
        return redirect(url_for("web_ingresos"))

    @app.post("/web/realizados/<int:i>/pendiente", endpoint="web_real_pendiente")
    @login_required
    def web_real_pendiente(i):
        r = q1("SELECT * FROM web_realizados WHERE id=?", i)
        if not r:
            abort(404)
        if r["estado"] == "aceptado" and r["ingreso_id"]:
            A.revertir_consumo(r["ingreso_id"])
            db().execute("DELETE FROM ingresos WHERE id=?", (r["ingreso_id"],))
        db().execute("UPDATE web_realizados SET estado='pendiente', ingreso_id=NULL, resuelto=NULL WHERE id=?", (i,))
        db().commit()
        flash("Volvió a pendiente" + (" y se quitó el ingreso (con su consumo de materiales)." if r["estado"] == "aceptado" else "."), "ok")
        return redirect(url_for("web_ingresos"))

    @app.post("/web/aviso/<tipo>/<int:i>", endpoint="web_aviso_visto")
    @login_required
    def web_aviso_visto(tipo, i):
        tabla = {"cobro": "web_cobros", "real": "web_realizados"}.get(tipo)
        if not tabla:
            abort(404)
        db().execute(f"UPDATE {tabla} SET aviso=NULL WHERE id=?", (i,))
        db().commit()
        return redirect(request.referrer or url_for("web_ingresos"))

    @app.route("/web/equivalencias", methods=["GET", "POST"], endpoint="web_equivalencias")
    @login_required
    def web_equivalencias():
        propios = q("SELECT id,nombre FROM servicios WHERE activo=1 ORDER BY nombre")
        if request.method == "POST":
            validos = {p["id"] for p in propios}
            n = 0
            for w in q("SELECT web_id FROM web_servicios"):
                v = request.form.get(f"eq_{w['web_id']}", "")
                nuevo = int(v) if v.isdigit() and int(v) in validos else None
                db().execute("UPDATE web_servicios SET servicio_id=? WHERE web_id=?", (nuevo, w["web_id"]))
                n += 1
            db().commit()
            flash("Equivalencias guardadas. Los cobros que ya aceptaste no cambian.", "ok")
            return redirect(url_for("web_equivalencias"))
        return render_template("web_equivalencias.html", webs=q("SELECT * FROM web_servicios ORDER BY activo DESC, nombre"), propios=propios)

    # el formulario de ingresos usa esto para precargar un «servicio realizado» de la web
    A.web_realizado_pendiente = lambda i: q1("SELECT * FROM web_realizados WHERE id=? AND estado='pendiente'", i)
    A.web_servicio_ap = servicio_ap
