"""Módulo DEUDAS Y CUOTAS de AP ADMIN.

Se registra desde app.py y reutiliza sus utilidades (base de datos, login, formatos).
Reglas clave:
- Una cuota NUNCA pasa a «pagada» sola: solo cuando se registra el pago.
- «Vencida» se calcula al mostrar (pendiente + fecha pasada); no cambia ningún dato.
- Un pago nunca crea un gasto si ya está vinculado a un gasto existente (no se cuenta dos veces).
"""
import calendar
import csv
import io
from datetime import date, timedelta

from flask import Response, abort, flash, redirect, render_template, request, url_for

TRATAMIENTOS = {
    "sin_gasto": "No es un gasto (préstamo, devolución, deuda personal…)",
    "ya_registrado": "La compra ya está cargada en Gastos",
    "registrar_cuotas": "La compra NO está cargada: registrar cada cuota que pague como gasto",
}


def add_months(base, k):
    m0 = base.month - 1 + k
    y, m = base.year + m0 // 12, m0 % 12 + 1
    return date(y, m, min(base.day, calendar.monthrange(y, m)[1]))


def register_deudas(app, A):
    q, q1, db, num, pdate, iso, hoy, bad = A.q, A.q1, A.db, A.num, A.pdate, A.iso, A.hoy, A.bad
    login_required, lista = A.login_required, A.lista

    # ------------------------------------------------------------ utilidades
    def dias_aviso():
        try:
            return max(1, min(90, int(float(A.get_settings().get("deudas_aviso_dias") or 7))))
        except ValueError:
            return 7

    def estado_cuota(c, hoy_, aviso):
        if c["estado"] == "pagada":
            return "pagada"
        v = pdate(c["vencimiento"])
        if v < hoy_:
            return "vencida"
        if v <= hoy_ + timedelta(days=aviso):
            return "proxima"
        return "pendiente"

    def saldo_deuda(did):
        return q1("SELECT COALESCE(SUM(importe),0) s FROM cuotas WHERE deuda_id=? AND estado='pendiente'", did)["s"]

    def log(did, tipo, detalle, importe=None):
        db().execute("INSERT INTO deuda_historial(deuda_id,momento,tipo,detalle,importe,saldo_posterior) VALUES(?,?,?,?,?,?)",
                     (did, A.datetime.now(A.TZ).strftime("%Y-%m-%d %H:%M"), tipo, detalle, importe, saldo_deuda(did)))

    def deudas_stats(hoy_, aviso):
        lim = iso(hoy_ + timedelta(days=aviso))
        rows = q("""SELECT d.*, c.nombre cat_nombre,
          (SELECT COUNT(*) FROM cuotas WHERE deuda_id=d.id) n_cuotas,
          (SELECT COUNT(*) FROM cuotas WHERE deuda_id=d.id AND estado='pagada') n_pagadas,
          (SELECT COALESCE(SUM(importe),0) FROM cuotas WHERE deuda_id=d.id) suma_cuotas,
          (SELECT COALESCE(SUM(importe),0) FROM cuotas WHERE deuda_id=d.id AND estado='pendiente') saldo,
          (SELECT COALESCE(SUM(importe_pagado),0) FROM cuotas WHERE deuda_id=d.id AND estado='pagada') pagado,
          (SELECT COUNT(*) FROM cuotas WHERE deuda_id=d.id AND estado='pendiente' AND vencimiento<?) n_venc,
          (SELECT COUNT(*) FROM cuotas WHERE deuda_id=d.id AND estado='pendiente' AND vencimiento>=? AND vencimiento<=?) n_prox,
          (SELECT MIN(vencimiento) FROM cuotas WHERE deuda_id=d.id AND estado='pendiente') prox_venc
          FROM deudas d LEFT JOIN deuda_categorias c ON c.id=d.categoria_id ORDER BY d.id DESC""",
                 iso(hoy_), iso(hoy_), lim)
        out = []
        for r in rows:
            d = dict(r)
            d["n_pend"] = d["n_cuotas"] - d["n_pagadas"]
            d["saldada"] = d["n_pend"] == 0
            out.append(d)
        return out

    def filtros():
        a = request.args
        return {"categoria": a.get("categoria", ""), "texto": a.get("texto", "").strip().lower(),
                "persona": a.get("persona", "").strip().lower(), "estado": a.get("estado", ""),
                "ambito": a.get("ambito", "") if a.get("ambito") in ("negocio", "personal") else ""}

    def cat_ok(f, categoria_id):
        if not f["categoria"]:
            return True
        if f["categoria"] == "sin":
            return categoria_id is None
        return str(categoria_id) == f["categoria"]

    def gastos_para_vincular():
        return q("SELECT id,fecha,descripcion,importe FROM gastos ORDER BY fecha DESC, id DESC LIMIT 300")

    def categorias():
        return q("SELECT * FROM deuda_categorias ORDER BY nombre COLLATE NOCASE")

    def leer_gasto(gid):
        if not gid or not str(gid).isdigit():
            return None
        g = q1("SELECT * FROM gastos WHERE id=?", int(gid))
        if not g:
            raise ValueError("El gasto elegido ya no existe.")
        return g["id"]

    # ------------------------------------------------------------ pantalla principal
    @app.route("/deudas")
    @login_required
    def deudas():
        f, h, aviso = filtros(), hoy(), dias_aviso()
        todas = deudas_stats(h, aviso)
        base = [d for d in todas if f["ambito"] in ("", d["ambito"])]
        res = {"n": len(base), "saldadas": sum(1 for d in base if d["saldada"]),
               "adeudado": sum(d["suma_cuotas"] for d in base), "pagado": sum(d["pagado"] for d in base),
               "saldo": sum(d["saldo"] for d in base), "cuotas_pend": sum(d["n_pend"] for d in base),
               "prox": sum(d["n_prox"] for d in base), "venc": sum(d["n_venc"] for d in base)}
        lst = []
        for d in base:
            if not cat_ok(f, d["categoria_id"]):
                continue
            if f["texto"] and f["texto"] not in d["nombre"].lower():
                continue
            if f["persona"] and f["persona"] not in d["acreedor"].lower():
                continue
            e = f["estado"]
            if (e == "pendientes" and d["saldada"]) or (e == "pagadas" and not d["saldada"]) or \
               (e == "vencidas" and not d["n_venc"]) or (e == "proximas" and not d["n_prox"]):
                continue
            lst.append(d)
        return render_template("deudas.html", res=res, lista=lst, f=f, cats=categorias(), aviso=aviso,
                               hay_deudas=bool(todas), hoy_=iso(h))

    @app.post("/deudas/aviso")
    @login_required
    def deudas_aviso():
        try:
            n = int(num(request.form.get("dias"), 7, 1))
            if n > 90:
                raise ValueError
        except ValueError:
            bad("Elegí entre 1 y 90 días.")
            return redirect(url_for("deudas"))
        A.set_setting("deudas_aviso_dias", n)
        db().commit()
        flash("Aviso de vencimientos: %d días antes." % n, "ok")
        return redirect(request.referrer or url_for("deudas"))

    # ------------------------------------------------------------ listado de cuotas (todas las deudas)
    @app.route("/deudas/cuotas")
    @login_required
    def deudas_cuotas():
        f, h, aviso = filtros(), hoy(), dias_aviso()
        rows = q("""SELECT c.*, d.nombre dnombre, d.acreedor, d.ambito, d.categoria_id, d.cuotas_total,
                    k.nombre cat_nombre FROM cuotas c JOIN deudas d ON d.id=c.deuda_id
                    LEFT JOIN deuda_categorias k ON k.id=d.categoria_id ORDER BY c.vencimiento, c.id""")
        out = []
        for r in rows:
            x = dict(r)
            x["st"] = estado_cuota(r, h, aviso)
            if f["ambito"] and x["ambito"] != f["ambito"]:
                continue
            if not cat_ok(f, x["categoria_id"]):
                continue
            if f["texto"] and f["texto"] not in x["dnombre"].lower():
                continue
            if f["persona"] and f["persona"] not in x["acreedor"].lower():
                continue
            e = f["estado"]
            if (e == "pendientes" and x["st"] == "pagada") or (e == "pagadas" and x["st"] != "pagada") or \
               (e == "vencidas" and x["st"] != "vencida") or (e == "proximas" and x["st"] != "proxima"):
                continue
            out.append(x)
        if f["estado"] == "pagadas":
            out.sort(key=lambda z: z["pagada_en"] or "", reverse=True)
        tot = sum(z["importe"] for z in out)
        return render_template("deuda_cuotas.html", rows=out, f=f, cats=categorias(), aviso=aviso, tot=tot)

    # ------------------------------------------------------------ categorías
    @app.route("/deudas/categorias")
    @login_required
    def deudas_categorias():
        h, aviso = hoy(), dias_aviso()
        st = deudas_stats(h, aviso)
        cats = []
        for c in categorias():
            ds = [d for d in st if d["categoria_id"] == c["id"]]
            cats.append({"c": c, "n": len(ds), "saldo": sum(d["saldo"] for d in ds)})
        sin = [d for d in st if d["categoria_id"] is None]
        return render_template("deuda_categorias.html", cats=cats, sin_n=len(sin), sin_saldo=sum(d["saldo"] for d in sin))

    @app.post("/deudas/categorias/nueva")
    @login_required
    def deudas_cat_add():
        nombre = request.form.get("nombre", "").strip()
        if not nombre:
            bad("Escribí el nombre de la categoría.")
        elif q1("SELECT id FROM deuda_categorias WHERE nombre=?", nombre):
            bad("Ya existe una categoría con ese nombre.")
        else:
            db().execute("INSERT INTO deuda_categorias(nombre) VALUES(?)", (nombre,))
            db().commit()
            flash("Categoría «%s» creada." % nombre, "ok")
        return redirect(url_for("deudas_categorias"))

    @app.post("/deudas/categorias/<int:cid>/editar")
    @login_required
    def deudas_cat_edit(cid):
        c = q1("SELECT * FROM deuda_categorias WHERE id=?", cid)
        if not c:
            abort(404)
        nombre = request.form.get("nombre", "").strip()
        otra = q1("SELECT id FROM deuda_categorias WHERE nombre=? AND id<>?", nombre, cid)
        if not nombre:
            bad("El nombre no puede quedar vacío.")
        elif otra:
            bad("Ya existe otra categoría con ese nombre.")
        else:
            db().execute("UPDATE deuda_categorias SET nombre=? WHERE id=?", (nombre, cid))
            db().commit()
            flash("Categoría renombrada. Las deudas que contiene no cambiaron.", "ok")
        return redirect(url_for("deudas_categorias"))

    @app.post("/deudas/categorias/<int:cid>/eliminar")
    @login_required
    def deudas_cat_del(cid):
        c = q1("SELECT * FROM deuda_categorias WHERE id=?", cid)
        if not c:
            abort(404)
        n = q1("SELECT COUNT(*) n FROM deudas WHERE categoria_id=?", cid)["n"]
        # Las deudas se conservan completas; solo pierden la etiqueta (queda anotada la categoría anterior).
        db().execute("UPDATE deudas SET categoria_previa=?, categoria_id=NULL WHERE categoria_id=?", (c["nombre"], cid))
        db().execute("DELETE FROM deuda_categorias WHERE id=?", (cid,))
        db().commit()
        flash("Categoría eliminada. %d deuda(s) se conservaron y quedaron «Sin categoría»." % n if n
              else "Categoría eliminada.", "ok")
        return redirect(url_for("deudas_categorias"))

    # ------------------------------------------------------------ alta / edición de deudas
    def leer_form(f, nueva):
        nombre, acreedor = f.get("nombre", "").strip(), f.get("acreedor", "").strip()
        if not nombre or not acreedor:
            raise ValueError("Completá el nombre de la deuda y a quién se la debés.")
        try:
            n = int(num(f.get("cuotas_total"), None, 1) or 0)
            total = num(f.get("total"), None, 0)
            valor = num(f.get("valor_cuota"), None, 0)
        except ValueError:
            raise ValueError("Revisá los números: cuotas, total y valor de cuota deben ser positivos.")
        if n < 1 or n > 360:
            raise ValueError("La cantidad de cuotas debe estar entre 1 y 360.")
        if total is None and valor is None:
            raise ValueError("Indicá el valor total de la deuda o el valor de cada cuota (el otro se calcula solo).")
        aviso = None
        if valor is None:
            valor = round(total / n, 2)
        elif total is None:
            total = round(valor * n, 2)
        elif abs(total - valor * n) > 0.5:
            aviso = ("El total (%s) no coincide con cuotas × valor (%s). Se respetan los dos datos y el saldo se "
                     "calcula con el valor de las cuotas." % (A.ars(total), A.ars(valor * n)))
        ambito = f.get("ambito") if f.get("ambito") in ("negocio", "personal") else "negocio"
        trat = f.get("tratamiento") if f.get("tratamiento") in TRATAMIENTOS else "sin_gasto"
        if ambito == "personal":
            trat = "sin_gasto"  # una deuda personal nunca genera gastos del negocio
        gid = None
        if trat == "ya_registrado":
            gid = leer_gasto(f.get("gasto_id"))
            if not gid:
                raise ValueError("Elegí el gasto de Gastos con el que se corresponde esta compra.")
        cat = f.get("categoria_id", "")
        cat = int(cat) if cat.isdigit() and q1("SELECT id FROM deuda_categorias WHERE id=?", int(cat)) else None
        gcat = f.get("gasto_categoria") or "Otros"
        v = {"nombre": nombre, "acreedor": acreedor, "categoria_id": cat, "ambito": ambito,
             "descripcion": f.get("descripcion", "").strip(), "total": total, "cuotas_total": n, "valor_cuota": valor,
             "fecha_inicio": f.get("fecha_inicio") or None, "observaciones": f.get("observaciones", "").strip(),
             "tratamiento": trat, "gasto_id": gid, "gasto_categoria": gcat if trat == "registrar_cuotas" else None}
        if v["fecha_inicio"] and not pdate(v["fecha_inicio"]):
            raise ValueError("La fecha de inicio no es válida.")
        proximo = pdate(f.get("proximo_venc"))
        if f.get("proximo_venc") and not proximo:
            raise ValueError("La fecha del próximo vencimiento no es válida.")
        pagadas = 0
        if nueva:
            try:
                pagadas = int(num(f.get("cuotas_pagadas"), 0, 0))
            except ValueError:
                raise ValueError("Las cuotas ya pagadas deben ser un número de 0 o más.")
            if pagadas > n:
                raise ValueError("Las cuotas pagadas no pueden superar el total de cuotas.")
        return v, proximo, pagadas, aviso

    def ctx_form():
        return {"cats": categorias(), "gastos": gastos_para_vincular(), "gcats": lista_cats_gasto(),
                "tratamientos": TRATAMIENTOS}

    def lista_cats_gasto():
        return [r["nombre"] for r in q("SELECT nombre FROM categorias WHERE tipo='gasto' ORDER BY id")]

    @app.route("/deudas/nueva", methods=["GET", "POST"])
    @login_required
    def deuda_nueva():
        if request.method == "POST":
            f = request.form
            try:
                v, proximo, pagadas, aviso = leer_form(f, True)
                pend = v["cuotas_total"] - pagadas
                if pend > 0 and not proximo:
                    raise ValueError("Indicá la fecha del próximo vencimiento.")
            except ValueError as e:
                bad(str(e))
                return render_template("deuda_form.html", reg=f, did=None, **ctx_form()), 400
            cols = list(v.keys())
            did = db().execute("INSERT INTO deudas(%s) VALUES(%s)" % (",".join(cols), ",".join("?" * len(cols))),
                               [v[c] for c in cols]).lastrowid
            n = v["cuotas_total"]
            base = proximo or pdate(v["fecha_inicio"]) or hoy()
            for i in range(1, n + 1):
                imp = v["valor_cuota"]
                if i == n and abs(v["total"] - v["valor_cuota"] * n) <= 0.5 and not f.get("valor_cuota"):
                    imp = round(v["total"] - v["valor_cuota"] * (n - 1), 2)  # ajusta centavos en la última
                pagada = i <= pagadas
                db().execute("""INSERT INTO cuotas(deuda_id,numero,importe,vencimiento,estado,importe_pagado,pago_previo)
                                VALUES(?,?,?,?,?,?,?)""",
                             (did, i, imp, iso(add_months(base, i - (pagadas + 1))), "pagada" if pagada else "pendiente",
                              imp if pagada else None, 1 if pagada else 0))
            log(did, "creacion", "Deuda creada: %d cuotas de %s%s" % (n, A.ars(v["valor_cuota"]),
                                                                     (", %d ya pagadas antes de cargarla" % pagadas) if pagadas else ""),
                v["total"])
            db().commit()
            flash("Deuda creada con sus %d cuotas." % n, "ok")
            if aviso:
                flash(aviso, "info")
            return redirect(url_for("deuda_detalle", did=did))
        return render_template("deuda_form.html", reg={"ambito": "negocio", "tratamiento": "sin_gasto", "cuotas_pagadas": 0,
                                                       "fecha_inicio": iso(hoy())}, did=None, **ctx_form())

    @app.route("/deudas/<int:did>/editar", methods=["GET", "POST"])
    @login_required
    def deuda_editar(did):
        d = q1("SELECT * FROM deudas WHERE id=?", did)
        if not d:
            abort(404)
        cuotas = q("SELECT * FROM cuotas WHERE deuda_id=? ORDER BY numero", did)
        pend = [c for c in cuotas if c["estado"] == "pendiente"]
        prox_actual = pend[0]["vencimiento"] if pend else None
        pagadas_n = len(cuotas) - len(pend)
        if request.method == "POST":
            f = request.form
            try:
                v, proximo, _, aviso = leer_form(f, False)
                n = v["cuotas_total"]
                if any(c["estado"] == "pagada" and c["numero"] > n for c in cuotas):
                    raise ValueError("Hay cuotas ya pagadas con número mayor a %d. Primero corregí esos pagos." % n)
            except ValueError as e:
                bad(str(e))
                return render_template("deuda_form.html", reg=f, did=did, prox_actual=prox_actual,
                                       pagadas=pagadas_n, **ctx_form()), 400
            cambios = []
            etq = {"nombre": "Nombre", "acreedor": "Acreedor", "categoria_id": "Categoría", "ambito": "Tipo",
                   "descripcion": "Descripción", "total": "Total", "cuotas_total": "Cuotas", "valor_cuota": "Valor de cuota",
                   "fecha_inicio": "Fecha de inicio", "observaciones": "Observaciones", "tratamiento": "Tratamiento contable",
                   "gasto_id": "Gasto vinculado", "gasto_categoria": "Categoría del gasto"}
            for k, nuevo in v.items():
                if (d[k] or None) != (nuevo or None) and not (isinstance(nuevo, float) and d[k] is not None and abs(d[k] - nuevo) < 1e-9):
                    cambios.append("%s: %s → %s" % (etq[k], d[k] if d[k] not in (None, "") else "—", nuevo if nuevo not in (None, "") else "—"))
            cols = list(v.keys())
            db().execute("UPDATE deudas SET %s WHERE id=?" % ",".join(c + "=?" for c in cols), [v[c] for c in cols] + [did])
            # cuotas: agregar o quitar pendientes del final
            viejo_n = d["cuotas_total"]
            if n < viejo_n:
                db().execute("DELETE FROM cuotas WHERE deuda_id=? AND numero>? AND estado='pendiente'", (did, n))
            elif n > viejo_n:
                ult = q1("SELECT vencimiento FROM cuotas WHERE deuda_id=? ORDER BY numero DESC LIMIT 1", did)
                base = pdate(ult["vencimiento"]) if ult else (proximo or hoy())
                for i in range(viejo_n + 1, n + 1):
                    db().execute("INSERT INTO cuotas(deuda_id,numero,importe,vencimiento) VALUES(?,?,?,?)",
                                 (did, i, v["valor_cuota"], iso(add_months(base, i - viejo_n))))
            # valor de cuota nuevo -> solo cuotas pendientes (las pagadas no se tocan)
            if d["valor_cuota"] is None or abs((d["valor_cuota"] or 0) - v["valor_cuota"]) > 1e-9:
                db().execute("UPDATE cuotas SET importe=? WHERE deuda_id=? AND estado='pendiente'", (v["valor_cuota"], did))
                cambios.append("Importe de las cuotas pendientes actualizado a %s" % A.ars(v["valor_cuota"]))
            # próximo vencimiento nuevo -> reprograma las pendientes mes a mes
            if proximo and prox_actual and iso(proximo) != prox_actual:
                for i, c in enumerate(q("SELECT id FROM cuotas WHERE deuda_id=? AND estado='pendiente' ORDER BY numero", did)):
                    db().execute("UPDATE cuotas SET vencimiento=? WHERE id=?", (iso(add_months(proximo, i)), c["id"]))
                cambios.append("Vencimientos pendientes reprogramados desde %s" % A.fecha_es(iso(proximo)))
            if cambios:
                log(did, "edicion", "; ".join(cambios))
            db().commit()
            flash("Deuda actualizada. Las cuotas ya pagadas no se modificaron.", "ok")
            if aviso:
                flash(aviso, "info")
            return redirect(url_for("deuda_detalle", did=did))
        reg = dict(d)
        reg["categoria_id"] = d["categoria_id"] or ""
        reg["proximo_venc"] = prox_actual
        return render_template("deuda_form.html", reg=reg, did=did, prox_actual=prox_actual,
                               pagadas=pagadas_n, **ctx_form())

    @app.post("/deudas/<int:did>/eliminar")
    @login_required
    def deuda_eliminar(did):
        d = q1("SELECT * FROM deudas WHERE id=?", did)
        if not d:
            abort(404)
        # Los gastos que se generaron en Gastos NO se borran: fueron plata realmente gastada.
        db().execute("DELETE FROM cuotas WHERE deuda_id=?", (did,))
        db().execute("DELETE FROM deuda_historial WHERE deuda_id=?", (did,))
        db().execute("DELETE FROM deudas WHERE id=?", (did,))
        db().commit()
        flash("Deuda «%s» eliminada. Los gastos ya cargados en Gastos no se borran." % d["nombre"], "ok")
        return redirect(url_for("deudas"))

    # ------------------------------------------------------------ detalle
    @app.route("/deudas/<int:did>")
    @login_required
    def deuda_detalle(did):
        h, aviso = hoy(), dias_aviso()
        d = next((x for x in deudas_stats(h, aviso) if x["id"] == did), None)
        if not d:
            abort(404)
        cuotas = []
        for c in q("SELECT * FROM cuotas WHERE deuda_id=? ORDER BY numero", did):
            x = dict(c)
            x["st"] = estado_cuota(c, h, aviso)
            x["gasto"] = (q1("SELECT id,descripcion FROM gastos WHERE id=?", c["gasto_vinculado_id"])
                          if c["gasto_vinculado_id"] else None)
            x["gasto_nuevo"] = bool(c["gasto_creado_id"] and q1("SELECT id FROM gastos WHERE id=?", c["gasto_creado_id"]))
            cuotas.append(x)
        hist = q("SELECT * FROM deuda_historial WHERE deuda_id=? ORDER BY id DESC", did)
        gasto = q1("SELECT * FROM gastos WHERE id=?", d["gasto_id"]) if d["gasto_id"] else None
        return render_template("deuda_detalle.html", d=d, cuotas=cuotas, hist=hist, gasto=gasto, trat=TRATAMIENTOS)

    # ------------------------------------------------------------ pagos de cuotas
    def sync_gasto(c, d, fecha, importe, medio, gid_link):
        """Decide el vínculo con Gastos. Devuelve (gasto_vinculado_id, gasto_creado_id)."""
        creado = c["gasto_creado_id"]
        existe = bool(creado and q1("SELECT id FROM gastos WHERE id=?", creado))
        if gid_link:  # ya está registrado: se vincula y NO se crea nada
            if existe:
                db().execute("DELETE FROM gastos WHERE id=?", (creado,))
            return gid_link, None
        if d["ambito"] == "negocio" and d["tratamiento"] == "registrar_cuotas":
            desc = "Cuota %d/%d — %s" % (c["numero"], d["cuotas_total"], d["nombre"])
            vals = (fecha, desc, d["gasto_categoria"] or "Otros", importe, d["acreedor"], medio,
                    "Generado desde Deudas y cuotas")
            if existe:
                db().execute("UPDATE gastos SET fecha=?,descripcion=?,categoria=?,importe=?,proveedor=?,medio_pago=?,"
                             "observaciones=? WHERE id=?", vals + (creado,))
                return None, creado
            gid = db().execute("""INSERT INTO gastos(fecha,descripcion,categoria,importe,proveedor,medio_pago,tipo,observaciones)
                                  VALUES(?,?,?,?,?,?,'variable',?)""", vals).lastrowid
            return None, gid
        if existe:
            db().execute("DELETE FROM gastos WHERE id=?", (creado,))
        return None, None

    @app.route("/deudas/cuota/<int:cid>/pagar", methods=["GET", "POST"])
    @login_required
    def cuota_pagar(cid):
        c = q1("SELECT * FROM cuotas WHERE id=?", cid)
        if not c:
            abort(404)
        d = q1("SELECT * FROM deudas WHERE id=?", c["deuda_id"])
        editando = c["estado"] == "pagada"
        if editando and c["pago_previo"]:
            flash("Esta cuota figuraba como pagada antes de cargar la deuda. Para registrar su pago real, deshacé el pago previo.", "info")
        medios = lista("medios_pago")
        if request.method == "POST":
            f = request.form
            try:
                fecha = pdate(f.get("fecha_pago"))
                imp = num(f.get("importe_pagado"), None, 0)
                if not fecha or imp is None:
                    raise ValueError("Completá la fecha de pago y el importe abonado.")
                if fecha > hoy() + timedelta(days=1):
                    raise ValueError("La fecha de pago no puede ser futura.")
                link = leer_gasto(f.get("gasto_id"))
            except ValueError as e:
                bad(str(e) if len(str(e)) > 20 else "Revisá el importe abonado.")
                return render_template("cuota_pagar.html", c=c, d=d, reg=f, medios=medios, editando=editando,
                                       gastos=gastos_para_vincular()), 400
            vinc, creado = sync_gasto(c, d, iso(fecha), imp, f.get("medio_pago"), link)
            db().execute("""UPDATE cuotas SET estado='pagada', pagada_en=?, importe_pagado=?, medio_pago=?, observaciones=?,
                            pago_previo=0, gasto_vinculado_id=?, gasto_creado_id=? WHERE id=?""",
                         (iso(fecha), imp, f.get("medio_pago"), f.get("observaciones", "").strip() or c["observaciones"],
                          vinc, creado, cid))
            nota = (" · vinculado al gasto #%d (no se cuenta de nuevo)" % vinc if vinc else
                    " · registrado también como gasto en Gastos" if creado else "")
            log(c["deuda_id"], "correccion_pago" if editando else "pago",
                "%s de la cuota %d/%d%s" % ("Pago corregido" if editando else "Pago", c["numero"], d["cuotas_total"], nota), imp)
            db().commit()
            flash("Pago de la cuota %d registrado. El saldo se actualizó." % c["numero"] if not editando
                  else "Pago corregido.", "ok")
            return redirect(url_for("deuda_detalle", did=c["deuda_id"]))
        reg = {"fecha_pago": c["pagada_en"] or iso(hoy()), "importe_pagado": c["importe_pagado"] if editando else c["importe"],
               "medio_pago": c["medio_pago"], "observaciones": c["observaciones"],
               "gasto_id": c["gasto_vinculado_id"] or (d["gasto_id"] if d["tratamiento"] == "ya_registrado" else "")}
        return render_template("cuota_pagar.html", c=c, d=d, reg=reg, medios=medios, editando=editando,
                               gastos=gastos_para_vincular())

    @app.post("/deudas/cuota/<int:cid>/deshacer")
    @login_required
    def cuota_deshacer(cid):
        c = q1("SELECT * FROM cuotas WHERE id=?", cid)
        if not c:
            abort(404)
        if c["estado"] != "pagada":
            return redirect(url_for("deuda_detalle", did=c["deuda_id"]))
        if c["gasto_creado_id"]:
            db().execute("DELETE FROM gastos WHERE id=?", (c["gasto_creado_id"],))
        db().execute("""UPDATE cuotas SET estado='pendiente', pagada_en=NULL, importe_pagado=NULL, medio_pago=NULL,
                        pago_previo=0, gasto_vinculado_id=NULL, gasto_creado_id=NULL WHERE id=?""", (cid,))
        d = q1("SELECT cuotas_total FROM deudas WHERE id=?", c["deuda_id"])
        log(c["deuda_id"], "correccion_pago", "Pago deshecho (registrado por error) de la cuota %d/%d" % (c["numero"], d["cuotas_total"]),
            c["importe_pagado"])
        db().commit()
        flash("Pago deshecho: la cuota volvió a pendiente y el saldo se recalculó.", "ok")
        return redirect(url_for("deuda_detalle", did=c["deuda_id"]))

    @app.post("/deudas/cuota/<int:cid>/editar")
    @login_required
    def cuota_editar(cid):
        c = q1("SELECT * FROM cuotas WHERE id=?", cid)
        if not c:
            abort(404)
        f = request.form
        try:
            venc = pdate(f.get("vencimiento"))
            imp = num(f.get("importe"), None, 0)
            if not venc or imp is None:
                raise ValueError
        except ValueError:
            bad("Revisá el vencimiento y el importe de la cuota.")
            return redirect(url_for("deuda_detalle", did=c["deuda_id"]))
        cambios = []
        if iso(venc) != c["vencimiento"]:
            cambios.append("vencimiento %s → %s" % (A.fecha_es(c["vencimiento"]), A.fecha_es(iso(venc))))
        if abs(imp - c["importe"]) > 1e-9:
            cambios.append("importe %s → %s" % (A.ars(c["importe"]), A.ars(imp)))
        obs = f.get("observaciones", "").strip()
        if obs != (c["observaciones"] or ""):
            cambios.append("observaciones actualizadas")
        db().execute("UPDATE cuotas SET vencimiento=?, importe=?, observaciones=? WHERE id=?", (iso(venc), imp, obs, cid))
        if cambios:
            log(c["deuda_id"], "cuota_editada", "Cuota %d: %s" % (c["numero"], "; ".join(cambios)))
        db().commit()
        flash("Cuota actualizada.", "ok")
        return redirect(url_for("deuda_detalle", did=c["deuda_id"]))

    # ------------------------------------------------------------ flujo de dinero
    @app.route("/deudas/flujo")
    @login_required
    def deudas_flujo():
        h = hoy()
        desde = pdate(request.args.get("desde"), h.replace(day=1))
        hasta = pdate(request.args.get("hasta"), h)
        ambito = request.args.get("ambito", "") if request.args.get("ambito") in ("negocio", "personal") else ""
        rows = q("""SELECT c.*, d.nombre dnombre, d.acreedor, d.ambito, d.cuotas_total, g.descripcion gdesc
                    FROM cuotas c JOIN deudas d ON d.id=c.deuda_id LEFT JOIN gastos g ON g.id=c.gasto_vinculado_id
                    WHERE c.estado='pagada' AND c.pago_previo=0 AND c.pagada_en BETWEEN ? AND ?
                    ORDER BY c.pagada_en DESC, c.id DESC""", iso(desde), iso(hasta))
        out, t = [], {"total": 0.0, "nuevo": 0.0, "vinculado": 0.0, "sin": 0.0}
        for r in rows:
            if ambito and r["ambito"] != ambito:
                continue
            x = dict(r)
            if r["gasto_vinculado_id"]:
                x["trat"], k = "vinculado", "vinculado"
            elif r["gasto_creado_id"]:
                x["trat"], k = "nuevo", "nuevo"
            else:
                x["trat"], k = "sin", "sin"
            t["total"] += r["importe_pagado"]
            t[k] += r["importe_pagado"]
            out.append(x)
        return render_template("deuda_flujo.html", rows=out, t=t, desde=desde, hasta=hasta, ambito=ambito)

    # ------------------------------------------------------------ exportar
    @app.route("/deudas/exportar.csv")
    @login_required
    def deudas_exportar():
        rows = q("""SELECT d.nombre deuda, d.acreedor, COALESCE(k.nombre, d.categoria_previa, '') categoria, d.ambito,
                    c.numero cuota, c.importe, c.vencimiento, c.estado, c.pagada_en fecha_pago, c.importe_pagado,
                    c.medio_pago, c.observaciones FROM cuotas c JOIN deudas d ON d.id=c.deuda_id
                    LEFT JOIN deuda_categorias k ON k.id=d.categoria_id ORDER BY d.nombre, c.numero""")
        buf = io.StringIO()
        w = csv.writer(buf, delimiter=";")
        w.writerow(["deuda", "acreedor", "categoria", "tipo", "cuota", "importe", "vencimiento", "estado", "fecha_pago",
                    "importe_pagado", "medio_pago", "observaciones"])
        for r in rows:
            w.writerow([("" if v is None else (str(v).replace(".", ",") if isinstance(v, float) else v)) for v in tuple(r)])
        return Response("﻿" + buf.getvalue(), mimetype="text/csv; charset=utf-8",
                        headers={"Content-Disposition": "attachment; filename=ap_deudas_%s.csv" % iso(hoy())})
