"""Compras con varios productos (sección GASTOS de AP ADMIN).

Una compra tiene fecha, proveedor, medio de pago y una o más líneas (producto, categoría,
precio por unidad, cantidad, subtotal = precio × cantidad). El TOTAL GENERAL es la suma de los subtotales.

Cómo se contabiliza (una sola vez):
- Línea VINCULADA a un insumo: suma al stock y actualiza el costo, igual que una compra hecha desde
  Inventario (queda como «Compra de inventario»; el material pesa en la ganancia cuando se usa).
- Línea NO vinculada: se registra como gasto variable, agrupado por categoría.
Todo se guarda con el detalle completo, y el total de la compra = suma de todo lo que se contó.
"""
from flask import abort, flash, redirect, render_template, request, url_for

MAX_LINEAS = 60


def register_compras(app, A):
    q, q1, db, num, pdate, iso, hoy, bad = A.q, A.q1, A.db, A.num, A.pdate, A.iso, A.hoy, A.bad
    login_required, lista = A.login_required, A.lista

    def cats_gasto():
        return [r["nombre"] for r in q("SELECT nombre FROM categorias WHERE tipo='gasto' ORDER BY id")]

    def insumos_activos():
        return q("SELECT id,nombre,unidad,marca FROM insumos WHERE activo=1 ORDER BY nombre")

    # ------------------------------------------------------------ lectura del formulario
    def leer(f):
        """Devuelve (cabecera, líneas). Valida todo antes de tocar la base. Lanza ValueError con mensaje claro."""
        fecha = pdate(f.get("fecha"))
        if not fecha:
            raise ValueError("Elegí una fecha válida.")
        cab = {"fecha": iso(fecha), "proveedor": f.get("proveedor", "").strip(), "medio_pago": f.get("medio_pago") or None,
               "observaciones": f.get("observaciones", "").strip()}
        nombres, cats = f.getlist("it_nombre"), f.getlist("it_categoria")
        insu, precios = f.getlist("it_insumo"), f.getlist("it_precio")
        cants, factores = f.getlist("it_cant"), f.getlist("it_factor")
        n = len(nombres)
        if not (len(cats) == len(insu) == len(precios) == len(cants) == len(factores) == n):
            raise ValueError("El formulario llegó incompleto. Volvé a cargar la página.")
        if n > MAX_LINEAS:
            raise ValueError("Demasiados productos en una sola compra.")
        lineas = []
        for i in range(n):
            nom = nombres[i].strip()
            if not nom and not precios[i].strip() and not cants[i].strip():
                continue  # línea vacía: se ignora
            pos = len(lineas) + 1
            if not nom:
                raise ValueError("Producto %d: escribí el nombre." % (i + 1))
            try:
                p = num(precios[i], None, 0)
            except ValueError:
                p = None
            try:
                c = num(cants[i], None, 0)
            except ValueError:
                c = None
            if p is None:
                raise ValueError("«%s»: ingresá el precio por unidad." % nom)
            if not c or c <= 0:
                raise ValueError("«%s»: la cantidad comprada tiene que ser mayor a 0." % nom)
            ins_id, factor = None, 1.0
            if insu[i].strip():
                try:
                    ins_id = int(insu[i])
                except ValueError:
                    raise ValueError("«%s»: insumo inválido." % nom)
                if not q1("SELECT 1 FROM insumos WHERE id=? AND activo=1", ins_id):
                    raise ValueError("«%s»: el insumo elegido ya no existe en el inventario." % nom)
                try:
                    factor = num(factores[i], 1.0, 0)
                except ValueError:
                    factor = 0
                if not factor or factor <= 0:
                    raise ValueError("«%s»: lo que suma al stock por unidad tiene que ser mayor a 0." % nom)
            lineas.append({"nombre": nom, "categoria": cats[i].strip() or "Otros", "precio_unit": p, "cantidad": c,
                           "subtotal": round(p * c, 2), "insumo_id": ins_id, "factor": factor})
        if not lineas:
            raise ValueError("Agregá al menos un producto con precio y cantidad.")
        return cab, lineas

    # ------------------------------------------------------------ escritura (todo o nada)
    def aplicar(gcid, cab, lineas):
        """Registra las líneas de la compra gcid: stock + gastos, sin duplicar nada."""
        obs = cab["observaciones"]
        sin_insumo = {}
        for ln in lineas:
            if ln["insumo_id"]:
                ins = q1("SELECT * FROM insumos WHERE id=?", ln["insumo_id"])
                stock_qty = ln["cantidad"] * ln["factor"]
                cid = A.registrar_compra(ins, cab["fecha"], ln["subtotal"], stock_qty,
                                         cab["proveedor"] or ins["proveedor"], obs, como_gasto=True, medio=cab["medio_pago"])
                db().execute("""INSERT INTO gasto_items(gc_id,nombre,categoria,precio_unit,cantidad,subtotal,insumo_id,factor,compra_id)
                                VALUES(?,?,?,?,?,?,?,?,?)""",
                             (gcid, ln["nombre"], ln["categoria"], ln["precio_unit"], ln["cantidad"], ln["subtotal"],
                              ln["insumo_id"], ln["factor"], cid))
            else:
                sin_insumo.setdefault(ln["categoria"], []).append(ln)
        for cat, lst in sin_insumo.items():
            nombres = [x["nombre"] for x in lst]
            desc = "Compra: " + ", ".join(nombres[:3]) + (" y %d más" % (len(nombres) - 3) if len(nombres) > 3 else "")
            gid = db().execute("""INSERT INTO gastos(fecha,descripcion,categoria,importe,proveedor,medio_pago,tipo,observaciones)
                                  VALUES(?,?,?,?,?,?,'variable',?)""",
                               (cab["fecha"], desc, cat, round(sum(x["subtotal"] for x in lst), 2), cab["proveedor"],
                                cab["medio_pago"], obs)).lastrowid
            for ln in lst:
                db().execute("""INSERT INTO gasto_items(gc_id,nombre,categoria,precio_unit,cantidad,subtotal,gasto_id)
                                VALUES(?,?,?,?,?,?,?)""",
                             (gcid, ln["nombre"], ln["categoria"], ln["precio_unit"], ln["cantidad"], ln["subtotal"], gid))

    def revertir(gcid):
        """Deshace stock, compras y gastos de la compra gcid y borra sus líneas (la cabecera queda)."""
        tocados = set()
        for it in q("SELECT * FROM gasto_items WHERE gc_id=?", gcid):
            if it["compra_id"]:
                c = q1("SELECT * FROM compras WHERE id=?", it["compra_id"])
                if c:
                    db().execute("UPDATE insumos SET cantidad_disponible=cantidad_disponible-? WHERE id=?",
                                 (c["cantidad"], c["insumo_id"]))
                    if c["gasto_id"]:
                        db().execute("DELETE FROM gastos WHERE id=?", (c["gasto_id"],))
                    db().execute("DELETE FROM compras WHERE id=?", (c["id"],))
                    tocados.add(c["insumo_id"])
            if it["gasto_id"]:
                db().execute("DELETE FROM gastos WHERE id=?", (it["gasto_id"],))
        db().execute("DELETE FROM gasto_items WHERE gc_id=?", (gcid,))
        for iid in tocados:
            A.refrescar_costo_unitario(iid)

    def lineas_de(gcid):
        return q("""SELECT gi.*, i.nombre insumo_nombre, i.unidad insumo_unidad, i.activo insumo_activo
                    FROM gasto_items gi LEFT JOIN insumos i ON i.id=gi.insumo_id WHERE gi.gc_id=? ORDER BY gi.id""", gcid)

    def contexto_form(cab, lineas, gcid):
        total = sum((float(x.get("subtotal") or 0) for x in lineas), 0.0)
        return dict(cab=cab, lineas=lineas, gcid=gcid, cats=cats_gasto(), medios=lista("medios_pago"),
                    insumos=insumos_activos(), total=total)

    def lineas_desde_form(f):
        """Para volver a mostrar lo escrito cuando hay un error."""
        out = []
        for i, nom in enumerate(f.getlist("it_nombre")):
            g = lambda k: (f.getlist(k) + [""] * (i + 1))[i]
            try:
                sub = round(num(g("it_precio"), 0) * num(g("it_cant"), 0), 2)
            except ValueError:
                sub = 0
            out.append({"nombre": nom, "categoria": g("it_categoria"), "insumo_id": g("it_insumo"),
                        "precio_unit": g("it_precio"), "cantidad": g("it_cant"), "factor": g("it_factor") or 1,
                        "subtotal": sub})
        return out or [{}]

    # ------------------------------------------------------------ rutas
    @app.route("/gastos/compra/nueva", methods=["GET", "POST"])
    @app.route("/gastos/compra/<int:gcid>/editar", methods=["GET", "POST"])
    @login_required
    def compra_form(gcid=None):
        gc = q1("SELECT * FROM gasto_compras WHERE id=?", gcid) if gcid else None
        if gcid and not gc:
            abort(404)
        if request.method == "POST":
            f = request.form
            try:
                cab, lineas = leer(f)
            except ValueError as e:
                bad(str(e))
                return render_template("compra_form.html", **contexto_form(dict(f), lineas_desde_form(f), gcid)), 400
            if gcid:
                revertir(gcid)
                db().execute("UPDATE gasto_compras SET fecha=?,proveedor=?,medio_pago=?,observaciones=? WHERE id=?",
                             (cab["fecha"], cab["proveedor"], cab["medio_pago"], cab["observaciones"], gcid))
            else:
                gcid = db().execute("INSERT INTO gasto_compras(fecha,proveedor,medio_pago,observaciones) VALUES(?,?,?,?)",
                                    (cab["fecha"], cab["proveedor"], cab["medio_pago"], cab["observaciones"])).lastrowid
            aplicar(gcid, cab, lineas)
            db().commit()
            total = sum(x["subtotal"] for x in lineas)
            en_stock = [x for x in lineas if x["insumo_id"]]
            msg = "Compra guardada: %d producto(s), total %s." % (len(lineas), A.ars(total))
            if en_stock:
                msg += " %d se sumaron al inventario." % len(en_stock)
            flash(msg, "ok")
            return redirect(url_for("compra_detalle", gcid=gcid))
        if gc:
            lineas = [dict(r) for r in lineas_de(gcid)]
            return render_template("compra_form.html", **contexto_form(dict(gc), lineas, gcid))
        return render_template("compra_form.html", **contexto_form({"fecha": iso(hoy())}, [{}], None))

    @app.route("/gastos/compra/<int:gcid>")
    @login_required
    def compra_detalle(gcid):
        gc = q1("SELECT * FROM gasto_compras WHERE id=?", gcid)
        if not gc:
            abort(404)
        lineas = lineas_de(gcid)
        total = sum(x["subtotal"] for x in lineas)
        a_inv = sum(x["subtotal"] for x in lineas if x["insumo_id"])
        return render_template("compra_detalle.html", gc=gc, lineas=lineas, total=total, a_inv=a_inv, a_gasto=total - a_inv)

    @app.post("/gastos/compra/<int:gcid>/eliminar")
    @login_required
    def compra_eliminar(gcid):
        if not q1("SELECT 1 FROM gasto_compras WHERE id=?", gcid):
            abort(404)
        revertir(gcid)
        db().execute("DELETE FROM gasto_compras WHERE id=?", (gcid,))
        db().commit()
        flash("Compra eliminada: se restó lo que había sumado al stock y se quitaron sus gastos.", "ok")
        return redirect(url_for("gastos"))
