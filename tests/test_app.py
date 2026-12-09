"""Pruebas automáticas de AP ADMIN. Los números son de práctica y viven solo en una base temporal."""
import os
import sys
import tempfile

_tmp = tempfile.mkdtemp()
os.environ["AP_DATA_DIR"] = _tmp
os.environ["ADMIN_EMAIL"] = "duena@ejemplo.com"
os.environ["ADMIN_PASSWORD"] = "una-clave-larga-123"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

import app as appmod  # noqa: E402
import db as dbm  # noqa: E402

PAGES = ["/", "/ingresos", "/ingresos/nuevo", "/gastos", "/gastos/nuevo", "/gastos/compra/nueva", "/inventario", "/inventario/nuevo", "/consumo",
         "/servicios", "/servicios/nuevo", "/hora", "/hora/ref/nueva", "/generales", "/precios", "/informes", "/config"]


@pytest.fixture(scope="module")
def c():
    cl = appmod.app.test_client()
    return cl


def login(cl):
    cl.post("/logout", data={"_csrf": "x"})
    with cl.session_transaction() as s:
        s.clear()
    r = cl.get("/login")
    with cl.session_transaction() as s:
        tok = s["_csrf"]
    r = cl.post("/login", data={"_csrf": tok, "email": "duena@ejemplo.com", "password": "una-clave-larga-123"})
    return r


def post(cl, url, **data):
    with cl.session_transaction() as s:
        data["_csrf"] = s["_csrf"]
    return cl.post(url, data=data, follow_redirects=False)


def one(sql, *a):
    cx = dbm.connect()
    try:
        return cx.execute(sql, a).fetchone()
    finally:
        cx.close()


def test_rutas_protegidas(c):
    for p in PAGES + ["/config/backup/x/descargar", "/exportar/ingresos.csv"]:
        r = c.get(p)
        assert r.status_code == 302 and "/login" in r.headers["Location"], p
    assert c.get("/registro").status_code == 404 and c.get("/register").status_code == 404
    assert c.get("/login").status_code == 200


def test_login_malo_y_csrf(c):
    c.get("/login")
    with c.session_transaction() as s:
        tok = s["_csrf"]
    assert c.post("/login", data={"email": "a@b.c", "password": "x"}).status_code == 400  # sin CSRF
    r = c.post("/login", data={"_csrf": tok, "email": "duena@ejemplo.com", "password": "mala"})
    assert r.status_code == 200 and b"incorrectos" in r.data
    assert c.get("/").status_code == 302


def test_bloqueo_por_intentos():
    cl = appmod.app.test_client()
    cl.get("/login")
    with cl.session_transaction() as s:
        tok = s["_csrf"]
    codes = [cl.post("/login", data={"_csrf": tok, "email": "x@x.com", "password": "m"}).status_code for _ in range(7)]
    assert 429 in codes
    # aun con la clave correcta, desde esa IP queda bloqueado un rato
    r = cl.post("/login", data={"_csrf": tok, "email": "duena@ejemplo.com", "password": "una-clave-larga-123"})
    assert r.status_code == 429
    cx = dbm.connect()
    cx.execute("DELETE FROM login_attempts")
    cx.commit()
    cx.close()


def test_login_ok_y_paginas(c):
    r = login(c)
    assert r.status_code == 302
    for p in PAGES:
        r = c.get(p)
        assert r.status_code == 200, (p, r.status_code)
    assert b"Pendiente" in c.get("/hora").data  # sin datos inventados


def test_sin_datos_inventados():
    assert one("SELECT COUNT(*) n FROM ingresos")["n"] == 0
    assert one("SELECT COUNT(*) n FROM insumos")["n"] == 0
    assert one("SELECT COUNT(*) n FROM servicios WHERE precio_actual IS NOT NULL")["n"] == 0
    r = one("SELECT * FROM ref_laboral")
    assert r["vigente"] == 0  # el antecedente vencido no entra en cálculos


def test_insumo_compra_gasto_y_dashboard(c):
    r = post(c, "/inventario/nuevo", nombre="Gel prueba", marca="M", categoria="Geles", unidad="ml", fecha="2026-12-01",
             precio="12000", cantidad="30", como_gasto="1", stock_minimo="5", medio_pago="Efectivo")
    assert r.status_code == 302
    i = one("SELECT * FROM insumos WHERE nombre='Gel prueba'")
    assert i["costo_unitario"] == 400 and i["cantidad_disponible"] == 30
    g = one("SELECT * FROM gastos WHERE compra_id IS NOT NULL")
    assert g["tipo"] == "inventario" and g["importe"] == 12000
    res = appmod.app.test_request_context()
    with res:
        from flask import g as fg
        fg.db = dbm.connect()
        s = appmod.resumen(appmod.date(2026, 12, 1), appmod.date(2026, 12, 31))
        assert s["gastos"] == 0 and s["compras"] == 12000 and s["neta"] == 0  # compra NO resta dos veces
        v, _ = appmod.valor_inventario()
        assert v == 12000
        fg.db.close()


def test_consumo_y_rendimiento(c):
    i = one("SELECT id FROM insumos WHERE nombre='Gel prueba'")["id"]
    sid = one("SELECT id FROM servicios WHERE nombre='Capping'")["id"]
    post(c, f"/consumo/{sid}/linea", rol="Gel constructor", insumo_id=str(i), cantidad="2")
    with appmod.app.test_request_context():
        from flask import g as fg
        fg.db = dbm.connect()
        rec = appmod.receta_servicio(sid)
        fg.db.close()
    l = rec["lineas"][0]
    assert rec["total"] == 800 and l["costo"] == 800 and l["rinde_stock"] == 15 and l["rinde_compra"] == 15
    assert round(l["pct"]) == 100 and not rec["estimado"]
    lid = one("SELECT id FROM receta")["id"]
    post(c, f"/consumo/linea/{lid}/editar", rol="Gel constructor", insumo_id=str(i), cantidad="2", estimado="1")
    assert one("SELECT estimado FROM receta")["estimado"] == 1


def test_ingreso_descuenta_stock_edita_y_borra(c):
    sid = one("SELECT id FROM servicios WHERE nombre='Capping'")["id"]
    r = post(c, "/ingresos/nuevo", fecha="2026-12-02", servicio_id=str(sid), clienta="Ana", cantidad="1", importe="10000",
             descuento="1000", estado="parcial", cobrado="4000", medio_pago="Efectivo", descontar_stock="1")
    assert r.status_code == 302
    ing = one("SELECT * FROM ingresos")
    assert ing["costo_materiales"] == 800 and ing["materiales_estimado"] == 1 and ing["cobrado"] == 4000
    assert one("SELECT cantidad_disponible c FROM insumos")["c"] == 28
    # registrado vs cobrado
    with appmod.app.test_request_context():
        from flask import g as fg
        fg.db = dbm.connect()
        s = appmod.resumen(appmod.date(2026, 12, 1), appmod.date(2026, 12, 31))
        fg.db.close()
    assert s["registrado"] == 9000 and s["cobrado"] == 4000 and s["pendiente"] == 5000
    assert s["materiales"] == 800 and s["neta"] == 4000 - 0 - 800
    # editar a 2 servicios: devuelve el stock anterior y descuenta de nuevo
    post(c, f"/ingresos/{ing['id']}/editar", fecha="2026-12-02", servicio_id=str(sid), cantidad="2", importe="20000",
         descuento="0", estado="cobrado", descontar_stock="1")
    assert one("SELECT cantidad_disponible c FROM insumos")["c"] == 26
    assert one("SELECT costo_materiales c FROM ingresos")["c"] == 1600
    # descuento mayor al importe se rechaza
    assert post(c, "/ingresos/nuevo", fecha="2026-12-02", servicio_otro="X", importe="100", descuento="500", estado="cobrado").status_code == 400
    # eliminar devuelve stock
    post(c, f"/ingresos/{ing['id']}/eliminar")
    assert one("SELECT cantidad_disponible c FROM insumos")["c"] == 30
    assert one("SELECT COUNT(*) n FROM consumos")["n"] == 0


def test_compra_nueva_historial_y_correccion(c):
    i = one("SELECT id FROM insumos")["id"]
    post(c, f"/inventario/{i}/compra", fecha="2026-12-05", precio="15000", cantidad="30", como_gasto="1")
    ins = one("SELECT * FROM insumos")
    assert ins["costo_unitario"] == 500 and ins["cantidad_disponible"] == 60
    assert one("SELECT COUNT(*) n FROM compras")["n"] == 2
    cid = one("SELECT id FROM compras ORDER BY id DESC")["id"]
    post(c, f"/compras/{cid}/editar", fecha="2026-12-05", precio="18000", cantidad="30")
    assert one("SELECT costo_unitario c FROM insumos")["c"] == 600
    assert one("SELECT importe i FROM gastos WHERE compra_id=?", cid)["i"] == 18000
    assert b"+50" in c.get(f"/inventario/{i}").data  # variación 400 -> 600
    post(c, f"/compras/{cid}/eliminar")
    ins = one("SELECT * FROM insumos")
    assert ins["costo_unitario"] == 400 and ins["cantidad_disponible"] == 30
    assert one("SELECT COUNT(*) n FROM gastos WHERE tipo='inventario'")["n"] == 1


def test_gasto_inventario_protegido(c):
    gid = one("SELECT id FROM gastos WHERE tipo='inventario'")["id"]
    post(c, f"/gastos/{gid}/eliminar")
    assert one("SELECT COUNT(*) n FROM gastos WHERE id=?", gid)["n"] == 1
    post(c, "/gastos/nuevo", fecha="2026-12-03", descripcion="Internet", categoria="Internet", importe="5000", tipo="fijo")
    assert one("SELECT tipo FROM gastos WHERE descripcion='Internet'")["tipo"] == "fijo"
    assert post(c, "/gastos/nuevo", fecha="2026-12-03", descripcion="", importe="5").status_code == 400
    assert post(c, "/gastos/nuevo", fecha="2026-12-03", descripcion="x", importe="abc").status_code == 400


def test_hora_generales_y_precio(c):
    post(c, "/hora/independiente", hora_deseado="400000", hora_dias="20", hora_horas_dia="8", hora_atencion="5", hora_noprod="3")
    with appmod.app.test_request_context():
        from flask import g as fg
        fg.db = dbm.connect()
        h = appmod.hora_indep()
        assert h["disponibles"] == 160 and h["efectivas"] == 100 and h["valor"] == 4000 and h["ingreso"] == 400000
        fg.db.close()
    post(c, "/generales/nuevo", concepto="Alquiler", importe_mensual="100000", estimado="1")
    post(c, "/precios/margen", margen_default="40")
    sid = one("SELECT id FROM servicios WHERE nombre='Capping'")["id"]
    post(c, f"/servicios/{sid}/editar", nombre="Capping", grupo="capping", duracion_min="120", precio_actual="")
    with appmod.app.test_request_context():
        from flask import g as fg
        fg.db = dbm.connect()
        svc = fg.db.execute("SELECT * FROM servicios WHERE id=?", (sid,)).fetchone()
        f = appmod.costos_servicio(svc)
        fg.db.close()
    # materiales 800 (400/ml x 2) ; mano de obra 4000 x 2h = 8000 ; gg = 100000/100h = 1000/h x 2h = 2000
    r = f["refs"]["indep"]
    assert f["receta"]["total"] == 800 and r["mano_obra"] == 8000 and f["gg"] == 2000
    assert r["costo"] == 10800
    assert abs(r["precio"] - 10800 / 0.6) < 1e-6 and abs(r["ganancia"] - r["precio"] * 0.4) < 1e-6  # margen sobre precio final
    assert r["explica"]
    # referencia laboral no vigente -> pendiente
    assert f["refs"]["laboral"]["costo"] is None and f["refs"]["laboral"]["faltan"]


def test_ref_laboral_y_uso(c):
    rid = one("SELECT id FROM ref_laboral")["id"]
    post(c, f"/hora/ref/{rid}/editar", fuente="Prueba", sueldo_mensual="400000", adicionales="0", no_remunerativo="0",
         horas_semanales="44", fecha_vigencia="2027-12-31", categoria="Manicura", convenio="CCT prueba", vigente="1")
    with appmod.app.test_request_context():
        from flask import g as fg
        fg.db = dbm.connect()
        v = appmod.valor_ref_laboral()
        fg.db.close()
    assert v and abs(v["valor_hora"] - 400000 / (44 * 52 / 12)) < 1e-6 and not v["vencida"]
    sid = one("SELECT id FROM servicios WHERE nombre='Capping'")["id"]
    body = c.get("/precios").data.decode()
    assert "Referencia laboral" in body and "Capping" in body


def test_precio_no_cambia_solo_y_historial(c):
    sid = one("SELECT id FROM servicios WHERE nombre='Capping'")["id"]
    c.get("/precios")
    c.get("/servicios")
    assert one("SELECT precio_actual p FROM servicios WHERE id=?", sid)["p"] is None  # nada se modificó solo
    post(c, f"/precios/{sid}/aplicar", precio="18000", ref="Mi hora independiente")
    assert one("SELECT precio_actual p FROM servicios WHERE id=?", sid)["p"] == 18000
    h = one("SELECT * FROM precios_hist WHERE servicio_id=?", sid)
    assert h["precio_anterior"] is None and h["precio_nuevo"] == 18000
    assert post(c, f"/servicios/{sid}/editar", nombre="Capping", grupo="capping", duracion_min="120", precio_actual="19000", margen="100").status_code == 400
    post(c, f"/servicios/{sid}/editar", nombre="Capping", grupo="capping", duracion_min="120", precio_actual="19000")
    assert one("SELECT COUNT(*) n FROM precios_hist WHERE servicio_id=?", sid)["n"] == 2


def test_eliminar_insumo_conserva_historia(c):
    i = one("SELECT id FROM insumos")["id"]
    sid = one("SELECT id FROM servicios WHERE nombre='Capping'")["id"]
    post(c, "/ingresos/nuevo", fecha="2026-12-06", servicio_id=str(sid), cantidad="1", importe="19000", estado="cobrado",
         descontar_stock="1")
    post(c, f"/inventario/{i}/eliminar")
    ins = one("SELECT * FROM insumos WHERE id=?", i)
    assert ins["activo"] == 0  # archivado, no borrado
    assert one("SELECT COUNT(*) n FROM compras")["n"] == 1
    assert one("SELECT COUNT(*) n FROM consumos")["n"] == 1 and one("SELECT costo_materiales c FROM ingresos")["c"] == 800
    assert one("SELECT COUNT(*) n FROM receta")["n"] == 1
    assert b"Gel prueba" not in c.get("/inventario").data
    assert b"Gel prueba" in c.get("/inventario?archivados=1").data
    post(c, f"/inventario/{i}/restaurar")
    assert one("SELECT activo FROM insumos WHERE id=?", i)["activo"] == 1


def test_periodos_y_filtros(c):
    for q in ["periodo=dia&ref=2026-12-02", "periodo=semana&ref=2026-12-02", "periodo=mes&ref=2026-12-02",
              "periodo=anio&ref=2026-12-02", "periodo=custom&desde=2026-12-01&hasta=2026-12-06", "periodo=custom&desde=malo"]:
        assert c.get("/?" + q).status_code == 200, q
    p = appmod.periodo_desde_args({"periodo": "semana", "ref": "2026-12-09"})
    assert p["desde"].isoformat() == "2026-12-07" and p["hasta"].isoformat() == "2026-12-13"
    p = appmod.periodo_desde_args({"periodo": "mes", "ref": "2026-02-10"})
    assert p["hasta"].isoformat() == "2026-02-28"
    assert c.get("/ingresos?desde=2026-12-01&hasta=2026-12-31&estado=pendiente").status_code == 200
    assert c.get("/gastos?categoria=Internet&tipo=fijo").status_code == 200
    assert b"Internet" in c.get("/gastos?categoria=Internet").data


def test_informes_y_export(c):
    assert c.get("/informes?anio=2026&a=2026-12&b=2026-11&insumo=1").status_code == 200
    for n in ["ingresos", "gastos", "inventario", "compras", "consumos", "servicios", "precios"]:
        r = c.get(f"/exportar/{n}.csv")
        assert r.status_code == 200 and r.data.startswith(b"\xef\xbb\xbf"), n
    assert c.get("/exportar/users.csv").status_code == 404


def test_backup_y_restauracion(c):
    post(c, "/config/backup/crear")
    nombre = dbm.list_backups()[0]["nombre"]
    assert c.get(f"/config/backup/{nombre}/descargar").status_code == 200
    assert c.get("/config/backup/../../etc/passwd/descargar").status_code == 404
    n_gastos = one("SELECT COUNT(*) n FROM gastos")["n"]
    post(c, "/gastos/nuevo", fecha="2026-12-04", descripcion="Para borrar con restore", importe="1", tipo="variable")
    assert one("SELECT COUNT(*) n FROM gastos")["n"] == n_gastos + 1
    post(c, f"/config/backup/{nombre}/restaurar")
    assert one("SELECT COUNT(*) n FROM gastos")["n"] == n_gastos
    assert any(b["tipo"] == "previa" for b in dbm.list_backups())
    assert one("SELECT COUNT(*) n FROM users")["n"] == 1


def test_config_categorias_y_password(c):
    post(c, "/config/categoria", tipo="gasto", nombre="Capacitación")
    assert one("SELECT COUNT(*) n FROM categorias WHERE nombre='Capacitación'")["n"] == 1
    cid = one("SELECT id FROM categorias WHERE nombre='Internet'")["id"]
    post(c, f"/config/categoria/{cid}/eliminar")
    assert one("SELECT COUNT(*) n FROM categorias WHERE id=?", cid)["n"] == 1  # en uso: no se borra
    post(c, "/config/password", actual="mala", nueva="otra-clave-larga-1", repetir="otra-clave-larga-1")
    assert login(c).status_code == 302
    post(c, "/config/password", actual="una-clave-larga-123", nueva="corta", repetir="corta")
    post(c, "/config/general", studio_nombre="AP NAILS STUDIO", mostrar_decimales="no", margen_default="35", medios_pago="Efectivo\nTransferencia")
    assert appmod.fmt_num(1234.5) == "1.234,5"


def test_logout(c):
    post(c, "/logout")
    assert c.get("/").status_code == 302
    login(c)


def test_formato_pesos():
    with appmod.app.test_request_context():
        from flask import g as fg
        fg.settings = {"mostrar_decimales": "si"}
        assert appmod.ars(12000) == "$ 12.000" and appmod.ars(1234.5) == "$ 1.234,50" and appmod.ars(None) == "—"
        assert appmod.ars(-500) == "$ -500".replace("$ -", "-$ ") or appmod.ars(-500) == "-$ 500"


# ======================================================================= DEUDAS Y CUOTAS
from datetime import timedelta  # noqa: E402


def _hoy():
    return appmod.hoy()


def _rows(sql, *a):
    cx = dbm.connect()
    try:
        return cx.execute(sql, a).fetchall()
    finally:
        cx.close()


def _estado(did):
    r = one("""SELECT COUNT(*) n, SUM(estado='pagada') p, COALESCE(SUM(CASE WHEN estado='pendiente' THEN importe END),0) saldo,
               COALESCE(SUM(CASE WHEN estado='pagada' THEN importe_pagado END),0) pagado FROM cuotas WHERE deuda_id=?""", did)
    return r["n"], r["p"] or 0, r["saldo"], r["pagado"]


def test_deudas_protegidas_y_paginas(c):
    anon = appmod.app.test_client()
    for p in ["/deudas", "/deudas/cuotas", "/deudas/categorias", "/deudas/flujo", "/deudas/nueva", "/deudas/exportar.csv"]:
        r = anon.get(p)
        assert r.status_code == 302 and "/login" in r.headers["Location"], p
        assert anon.post(p, data={}).status_code in (400, 405), p
    login(c)
    for p in ["/deudas", "/deudas/cuotas", "/deudas/categorias", "/deudas/flujo", "/deudas/nueva"]:
        assert c.get(p).status_code == 200, p
    assert b"Todav" in c.get("/deudas").data  # vacío: sin datos inventados
    assert one("SELECT COUNT(*) n FROM deudas")["n"] == 0


def test_deudas_categorias(c):
    assert post(c, "/deudas/categorias/nueva", nombre="Proveedores").status_code == 302
    post(c, "/deudas/categorias/nueva", nombre="proveedores")  # duplicado (sin distinguir mayúsculas)
    post(c, "/deudas/categorias/nueva", nombre="")
    post(c, "/deudas/categorias/nueva", nombre="Tarjetas")
    assert one("SELECT COUNT(*) n FROM deuda_categorias")["n"] == 2
    cid = one("SELECT id FROM deuda_categorias WHERE nombre='Tarjetas'")["id"]
    post(c, f"/deudas/categorias/{cid}/editar", nombre="Tarjetas de crédito")
    assert one("SELECT nombre FROM deuda_categorias WHERE id=?", cid)["nombre"] == "Tarjetas de crédito"
    post(c, f"/deudas/categorias/{cid}/editar", nombre="Proveedores")  # nombre repetido: rechazado
    assert one("SELECT nombre FROM deuda_categorias WHERE id=?", cid)["nombre"] == "Tarjetas de crédito"
    assert b"Proveedores" in c.get("/deudas/categorias").data


def test_alta_deuda_cuotas_previas_y_calculos(c):
    cat = one("SELECT id FROM deuda_categorias WHERE nombre='Proveedores'")["id"]
    prox = _hoy() + timedelta(days=3)
    r = post(c, "/deudas/nueva", nombre="Heladera (prueba)", acreedor="Comercio X", categoria_id=str(cat), ambito="negocio",
             cuotas_total="6", valor_cuota="1000", cuotas_pagadas="2", proximo_venc=prox.isoformat(),
             fecha_inicio="2026-10-01", tratamiento="sin_gasto")
    assert r.status_code == 302
    d = one("SELECT * FROM deudas WHERE nombre='Heladera (prueba)'")
    assert d["total"] == 6000 and d["valor_cuota"] == 1000 and d["categoria_id"] == cat
    n, pagadas, saldo, pagado = _estado(d["id"])
    assert (n, pagadas, saldo, pagado) == (6, 2, 4000, 2000)
    cu = _rows("SELECT * FROM cuotas WHERE deuda_id=? ORDER BY numero", d["id"])
    assert cu[2]["vencimiento"] == prox.isoformat() and cu[3]["vencimiento"] == __import__('deudas').add_months(prox, 1).isoformat()
    assert [x["pago_previo"] for x in cu] == [1, 1, 0, 0, 0, 0] and cu[0]["pagada_en"] is None
    assert one("SELECT COUNT(*) n FROM deuda_historial WHERE deuda_id=? AND tipo='creacion'", d["id"])["n"] == 1
    body = c.get("/deudas").data.decode()
    assert "Heladera (prueba)" in body and "Comercio X" in body
    det = c.get(f"/deudas/{d['id']}").data.decode()
    assert "Registrar pago" in det and "Pagada antes de cargarla" in det


def test_total_sin_valor_cuota_ajusta_centavos(c):
    post(c, "/deudas/nueva", nombre="Prestamo (prueba)", acreedor="Tía", ambito="personal", total="10000", cuotas_total="3",
         proximo_venc=(_hoy() + timedelta(days=40)).isoformat(), tratamiento="registrar_cuotas")
    d = one("SELECT * FROM deudas WHERE nombre='Prestamo (prueba)'")
    assert d["valor_cuota"] == 3333.33 and d["tratamiento"] == "sin_gasto"  # personal: nunca genera gastos
    imps = [x["importe"] for x in _rows("SELECT importe FROM cuotas WHERE deuda_id=? ORDER BY numero", d["id"])]
    assert imps == [3333.33, 3333.33, 3333.34] and round(sum(imps), 2) == 10000
    # validaciones
    assert post(c, "/deudas/nueva", nombre="x", acreedor="y", cuotas_total="3").status_code == 400  # sin total ni cuota
    assert post(c, "/deudas/nueva", nombre="x", acreedor="y", cuotas_total="3", total="100", cuotas_pagadas="5",
                proximo_venc="2027-01-01").status_code == 400
    assert post(c, "/deudas/nueva", nombre="x", acreedor="y", cuotas_total="3", total="100").status_code == 400  # falta próximo venc.
    assert post(c, "/deudas/nueva", nombre="", acreedor="y", cuotas_total="3", total="100").status_code == 400
    assert post(c, "/deudas/nueva", nombre="x", acreedor="y", cuotas_total="3", total="abc").status_code == 400


def test_pago_actualiza_todo_y_vencida_no_se_paga_sola(c):
    d = one("SELECT id FROM deudas WHERE nombre='Heladera (prueba)'")["id"]
    cuota = one("SELECT id FROM cuotas WHERE deuda_id=? AND estado='pendiente' ORDER BY numero", d)["id"]
    assert c.get(f"/deudas/cuota/{cuota}/pagar").status_code == 200
    r = post(c, f"/deudas/cuota/{cuota}/pagar", fecha_pago=_hoy().isoformat(), importe_pagado="1000", medio_pago="Efectivo",
             observaciones="ok")
    assert r.status_code == 302
    assert _estado(d) == (6, 3, 3000, 3000)
    h = one("SELECT * FROM deuda_historial WHERE deuda_id=? AND tipo='pago'", d)
    assert h["importe"] == 1000 and h["saldo_posterior"] == 3000
    fl = c.get("/deudas/flujo").data.decode()
    assert "Heladera (prueba)" in fl and "No es gasto" in fl
    # corregir importe
    post(c, f"/deudas/cuota/{cuota}/pagar", fecha_pago=_hoy().isoformat(), importe_pagado="1100", medio_pago="Transferencia")
    assert _estado(d)[3] == 3100 and one("SELECT COUNT(*) n FROM deuda_historial WHERE tipo='correccion_pago'")["n"] == 1
    # deshacer
    post(c, f"/deudas/cuota/{cuota}/deshacer")
    assert _estado(d) == (6, 2, 4000, 2000)
    q_ = one("SELECT estado, pagada_en, importe_pagado FROM cuotas WHERE id=?", cuota)
    assert q_["estado"] == "pendiente" and q_["pagada_en"] is None and q_["importe_pagado"] is None
    # una cuota con vencimiento pasado queda PENDIENTE (vencida), no se marca pagada
    post(c, "/deudas/nueva", nombre="Vencida (prueba)", acreedor="Proveedor Y", ambito="negocio", cuotas_total="2",
         valor_cuota="500", proximo_venc=(_hoy() - timedelta(days=10)).isoformat())
    v = one("SELECT id FROM deudas WHERE nombre='Vencida (prueba)'")["id"]
    c.get("/deudas"); c.get("/deudas/cuotas"); c.get(f"/deudas/{v}")
    assert _estado(v)[1] == 0
    assert b"Vencida" in c.get(f"/deudas/{v}").data
    # pago futuro o importe inválido: rechazado
    cu = one("SELECT id FROM cuotas WHERE deuda_id=? ORDER BY numero", v)["id"]
    assert post(c, f"/deudas/cuota/{cu}/pagar", fecha_pago=(_hoy() + timedelta(days=30)).isoformat(), importe_pagado="500").status_code == 400
    assert post(c, f"/deudas/cuota/{cu}/pagar", fecha_pago=_hoy().isoformat(), importe_pagado="").status_code == 400
    assert _estado(v)[1] == 0


def test_filtros_y_resumen(c):
    s = c.get("/deudas?estado=vencidas").data.decode()
    assert "Vencida (prueba)" in s and "Heladera (prueba)" not in s
    s = c.get("/deudas?estado=proximas").data.decode()
    assert "Heladera (prueba)" in s and "Vencida (prueba)" not in s
    assert "Prestamo (prueba)" in c.get("/deudas?ambito=personal").data.decode()
    assert "Prestamo (prueba)" not in c.get("/deudas?ambito=negocio").data.decode()
    assert "Comercio X" in c.get("/deudas?persona=comercio").data.decode()
    assert "Heladera (prueba)" not in c.get("/deudas?texto=prestamo").data.decode()
    cat = one("SELECT id FROM deuda_categorias WHERE nombre='Proveedores'")["id"]
    s = c.get(f"/deudas?categoria={cat}").data.decode()
    assert "Heladera (prueba)" in s and "Vencida (prueba)" not in s
    assert "Vencida (prueba)" in c.get("/deudas?categoria=sin").data.decode()
    assert "Heladera (prueba)" not in c.get("/deudas?estado=pagadas").data.decode()
    cs = c.get("/deudas/cuotas?estado=vencidas").data.decode()
    assert "Vencida (prueba)" in cs and "Heladera (prueba)" not in cs
    assert "Heladera (prueba)" in c.get("/deudas/cuotas?estado=pendientes&persona=comercio").data.decode()
    pag = c.get("/deudas/cuotas?estado=pagadas").data.decode()
    assert "Heladera (prueba)" in pag and "Vencida (prueba)" not in pag  # solo tiene 2 cuotas previas pagadas
    # resumen: 3 deudas; saldo = 4000 + (10000) + 1000
    saldo = one("SELECT SUM(importe) s FROM cuotas WHERE estado='pendiente'")["s"]
    assert round(saldo, 2) == 15000
    assert c.get("/deudas").status_code == 200
    post(c, "/deudas/aviso", dias="15")
    assert one("SELECT value FROM settings WHERE key='deudas_aviso_dias'")["value"] == "15"


def test_no_duplica_gastos_vinculado(c):
    post(c, "/gastos/nuevo", fecha=_hoy().isoformat(), descripcion="Compra freidora (ya cargada)", categoria="Equipamiento",
         importe="30000", tipo="variable")
    gid = one("SELECT id FROM gastos WHERE descripcion LIKE 'Compra freidora%'")["id"]
    n_gastos = one("SELECT COUNT(*) n FROM gastos")["n"]
    suma_gastos = one("SELECT SUM(importe) s FROM gastos")["s"]
    post(c, "/deudas/nueva", nombre="Freidora (prueba)", acreedor="Tienda Z", ambito="negocio", cuotas_total="3",
         valor_cuota="10000", proximo_venc=_hoy().isoformat(), tratamiento="ya_registrado", gasto_id=str(gid))
    d = one("SELECT * FROM deudas WHERE nombre='Freidora (prueba)'")
    assert d["tratamiento"] == "ya_registrado" and d["gasto_id"] == gid
    assert post(c, "/deudas/nueva", nombre="Sin gasto", acreedor="Z", cuotas_total="2", valor_cuota="1", proximo_venc="2027-01-01",
                tratamiento="ya_registrado", gasto_id="").status_code == 400
    cuota = one("SELECT id FROM cuotas WHERE deuda_id=? ORDER BY numero", d["id"])["id"]
    form = c.get(f"/deudas/cuota/{cuota}/pagar").data.decode()
    assert f'value="{gid}" selected' in form  # viene pre-vinculado
    post(c, f"/deudas/cuota/{cuota}/pagar", fecha_pago=_hoy().isoformat(), importe_pagado="10000", gasto_id=str(gid))
    k = one("SELECT * FROM cuotas WHERE id=?", cuota)
    assert k["estado"] == "pagada" and k["gasto_vinculado_id"] == gid and k["gasto_creado_id"] is None
    assert one("SELECT COUNT(*) n FROM gastos")["n"] == n_gastos and one("SELECT SUM(importe) s FROM gastos")["s"] == suma_gastos
    fl = c.get("/deudas/flujo").data.decode()
    assert "no se cuenta de nuevo" in fl
    # el resumen del negocio no cambia por el pago (no se descuenta dos veces)
    with appmod.app.test_request_context():
        from flask import g as fg
        fg.db = dbm.connect()
        s1 = appmod.resumen(_hoy().replace(day=1), _hoy())
        fg.db.close()
    assert s1["gastos"] == one("SELECT SUM(importe) s FROM gastos WHERE tipo IN ('fijo','variable') AND fecha>=?",
                               _hoy().replace(day=1).isoformat())["s"]
    post(c, f"/deudas/cuota/{cuota}/deshacer")
    assert one("SELECT COUNT(*) n FROM gastos")["n"] == n_gastos and one("SELECT id FROM gastos WHERE id=?", gid)  # el gasto original sigue


def test_registrar_cuotas_como_gasto_y_reversion(c):
    n0 = one("SELECT COUNT(*) n FROM gastos")["n"]
    post(c, "/deudas/nueva", nombre="Mesa (prueba)", acreedor="Mueblería", ambito="negocio", cuotas_total="2", valor_cuota="2000",
         proximo_venc=_hoy().isoformat(), tratamiento="registrar_cuotas", gasto_categoria="Equipamiento")
    d = one("SELECT id FROM deudas WHERE nombre='Mesa (prueba)'")["id"]
    c1, c2 = [r["id"] for r in _rows("SELECT id FROM cuotas WHERE deuda_id=? ORDER BY numero", d)]
    post(c, f"/deudas/cuota/{c1}/pagar", fecha_pago=_hoy().isoformat(), importe_pagado="2000", medio_pago="Efectivo")
    g = one("SELECT * FROM gastos WHERE observaciones='Generado desde Deudas y cuotas'")
    assert g and g["importe"] == 2000 and g["categoria"] == "Equipamiento" and g["tipo"] == "variable" and g["proveedor"] == "Mueblería"
    assert one("SELECT COUNT(*) n FROM gastos")["n"] == n0 + 1
    post(c, f"/deudas/cuota/{c1}/pagar", fecha_pago=_hoy().isoformat(), importe_pagado="2200", medio_pago="Efectivo")  # corrección
    assert one("SELECT COUNT(*) n FROM gastos")["n"] == n0 + 1  # no se duplica
    assert one("SELECT importe FROM gastos WHERE id=?", g["id"])["importe"] == 2200
    assert "Registrado como gasto" in c.get("/deudas/flujo").data.decode()
    # si luego se vincula a un gasto existente, se elimina el creado (no queda doble)
    gid = one("SELECT id FROM gastos WHERE descripcion LIKE 'Compra freidora%'")["id"]
    post(c, f"/deudas/cuota/{c1}/pagar", fecha_pago=_hoy().isoformat(), importe_pagado="2200", gasto_id=str(gid))
    assert one("SELECT COUNT(*) n FROM gastos")["n"] == n0 and not _rows("SELECT id FROM gastos WHERE id=?", g["id"])
    # vuelve a pagarse sin vínculo y se deshace: el gasto creado desaparece
    post(c, f"/deudas/cuota/{c1}/pagar", fecha_pago=_hoy().isoformat(), importe_pagado="2000", gasto_id="")
    assert one("SELECT COUNT(*) n FROM gastos")["n"] == n0 + 1
    post(c, f"/deudas/cuota/{c1}/deshacer")
    assert one("SELECT COUNT(*) n FROM gastos")["n"] == n0
    # una deuda personal con cuotas pagadas nunca crea gastos
    p = one("SELECT id FROM deudas WHERE nombre='Prestamo (prueba)'")["id"]
    cp = one("SELECT id FROM cuotas WHERE deuda_id=? ORDER BY numero", p)["id"]
    post(c, f"/deudas/cuota/{cp}/pagar", fecha_pago=_hoy().isoformat(), importe_pagado="3333.33")
    assert one("SELECT COUNT(*) n FROM gastos")["n"] == n0
    assert "No es gasto" in c.get("/deudas/flujo?ambito=personal").data.decode()
    assert "Prestamo" not in c.get("/deudas/flujo?ambito=negocio").data.decode()


def test_editar_deuda_y_cuotas(c):
    d = one("SELECT * FROM deudas WHERE nombre='Heladera (prueba)'")
    base = dict(nombre="Heladera (prueba)", acreedor="Comercio X", categoria_id=str(d["categoria_id"]), ambito="negocio",
                cuotas_total="6", valor_cuota="1000", total="6000", proximo_venc="", tratamiento="sin_gasto")
    # no se puede bajar de las cuotas ya pagadas
    cuota = one("SELECT id FROM cuotas WHERE deuda_id=? AND estado='pendiente' ORDER BY numero", d["id"])["id"]
    post(c, f"/deudas/cuota/{cuota}/pagar", fecha_pago=_hoy().isoformat(), importe_pagado="1000")  # 3 pagadas
    r = post(c, f"/deudas/{d['id']}/editar", **{**base, "cuotas_total": "2"})
    assert r.status_code == 400 and one("SELECT cuotas_total t FROM deudas WHERE id=?", d["id"])["t"] == 6
    # cambia valor de cuota: solo pendientes; pagadas intactas
    post(c, f"/deudas/{d['id']}/editar", **{**base, "valor_cuota": "1500", "total": "7500", "observaciones": "renegociada"})
    imps = [(x["estado"], x["importe"]) for x in _rows("SELECT * FROM cuotas WHERE deuda_id=? ORDER BY numero", d["id"])]
    assert [i for e, i in imps if e == "pagada"] == [1000, 1000, 1000] and [i for e, i in imps if e == "pendiente"] == [1500] * 3
    assert one("SELECT observaciones o FROM deudas WHERE id=?", d["id"])["o"] == "renegociada"
    assert one("SELECT COUNT(*) n FROM deuda_historial WHERE deuda_id=? AND tipo='edicion'", d["id"])["n"] == 1
    # agregar cuotas
    post(c, f"/deudas/{d['id']}/editar", **{**base, "valor_cuota": "1500", "total": "9000", "cuotas_total": "8"})
    assert _estado(d["id"])[:2] == (8, 3)
    # sacar cuotas pendientes del final
    post(c, f"/deudas/{d['id']}/editar", **{**base, "valor_cuota": "1500", "total": "6000", "cuotas_total": "5"})
    assert _estado(d["id"])[:2] == (5, 3)
    # reprogramar vencimiento
    post(c, f"/deudas/{d['id']}/editar", **{**base, "valor_cuota": "1500", "cuotas_total": "5", "proximo_venc": "2027-03-31"})
    ven = [x["vencimiento"] for x in _rows("SELECT vencimiento FROM cuotas WHERE deuda_id=? AND estado='pendiente' ORDER BY numero", d["id"])]
    assert ven == ["2027-03-31", "2027-04-30"]
    # editar una cuota suelta
    cu = one("SELECT id FROM cuotas WHERE deuda_id=? AND estado='pendiente' ORDER BY numero", d["id"])["id"]
    post(c, f"/deudas/cuota/{cu}/editar", importe="1800", vencimiento="2027-04-05", observaciones="ajustada")
    k = one("SELECT * FROM cuotas WHERE id=?", cu)
    assert k["importe"] == 1800 and k["vencimiento"] == "2027-04-05"
    assert one("SELECT COUNT(*) n FROM deuda_historial WHERE deuda_id=? AND tipo='cuota_editada'", d["id"])["n"] == 1
    assert c.get(f"/deudas/{d['id']}/editar").status_code == 200


def test_eliminar_categoria_conserva_deudas_y_eliminar_deuda(c):
    cat = one("SELECT id FROM deuda_categorias WHERE nombre='Proveedores'")["id"]
    d = one("SELECT id FROM deudas WHERE nombre='Heladera (prueba)'")["id"]
    n_cuotas = one("SELECT COUNT(*) n FROM cuotas WHERE deuda_id=?", d)["n"]
    n_hist = one("SELECT COUNT(*) n FROM deuda_historial WHERE deuda_id=?", d)["n"]
    post(c, f"/deudas/categorias/{cat}/eliminar")
    assert one("SELECT COUNT(*) n FROM deuda_categorias WHERE id=?", cat)["n"] == 0
    dd = one("SELECT * FROM deudas WHERE id=?", d)
    assert dd["categoria_id"] is None and dd["categoria_previa"] == "Proveedores"
    assert one("SELECT COUNT(*) n FROM cuotas WHERE deuda_id=?", d)["n"] == n_cuotas
    assert one("SELECT COUNT(*) n FROM deuda_historial WHERE deuda_id=?", d)["n"] == n_hist
    assert b"antes: Proveedores" in c.get("/deudas").data
    # eliminar una deuda: se borra ella, no los gastos que generó
    m = one("SELECT id FROM deudas WHERE nombre='Mesa (prueba)'")["id"]
    c1 = one("SELECT id FROM cuotas WHERE deuda_id=? ORDER BY numero", m)["id"]
    post(c, f"/deudas/cuota/{c1}/pagar", fecha_pago=_hoy().isoformat(), importe_pagado="2000")
    n_g = one("SELECT COUNT(*) n FROM gastos")["n"]
    post(c, f"/deudas/{m}/eliminar")
    assert not _rows("SELECT id FROM deudas WHERE id=?", m) and not _rows("SELECT id FROM cuotas WHERE deuda_id=?", m)
    assert one("SELECT COUNT(*) n FROM gastos")["n"] == n_g
    assert c.get(f"/deudas/{m}").status_code == 404


def test_export_deudas_y_backup_con_deudas(c):
    r = c.get("/deudas/exportar.csv")
    assert r.status_code == 200 and r.data.startswith(b"\xef\xbb\xbf") and b"Heladera" in r.data
    n_d = one("SELECT COUNT(*) n FROM deudas")["n"]
    post(c, "/config/backup/crear")
    nombre = dbm.list_backups()[0]["nombre"]
    post(c, "/deudas/categorias/nueva", nombre="Solo para borrar con restore")
    post(c, f"/config/backup/{nombre}/restaurar")
    assert one("SELECT COUNT(*) n FROM deudas")["n"] == n_d  # las deudas viajan en las copias
    assert not _rows("SELECT id FROM deuda_categorias WHERE nombre='Solo para borrar con restore'")
    assert one("SELECT COUNT(*) n FROM users")["n"] == 1


def test_modulos_existentes_intactos(c):
    for p in PAGES:
        assert c.get(p).status_code == 200, p
    assert b"Deudas y cuotas" in c.get("/").data  # entrada en el menú


# ===================================================== compras con varios productos
def _postm(cl, url, **data):
    """POST con campos repetidos (listas), como los manda el formulario de compra."""
    with cl.session_transaction() as s:
        data["_csrf"] = s["_csrf"]
    return cl.post(url, data=data, follow_redirects=False)


def _mk_insumo(c, nombre, unidad):
    post(c, "/inventario/nuevo", nombre=nombre, marca="", categoria="Geles", unidad=unidad, fecha="2026-12-01",
         precio="1000", cantidad="10", como_gasto="")
    return one("SELECT * FROM insumos WHERE nombre=?", nombre)


def _tot_gastos():
    return one("SELECT COALESCE(SUM(importe),0) s FROM gastos")["s"]


def test_compra_multiple_total_stock_y_sin_duplicar(c):
    lima, gel = _mk_insumo(c, "Lima multi", "unidad"), _mk_insumo(c, "Gel multi", "unidad")
    st_l, st_g = lima["cantidad_disponible"], gel["cantidad_disponible"]
    antes_g, n_g = _tot_gastos(), one("SELECT COUNT(*) n FROM gastos")["n"]
    r = _postm(c, "/gastos/compra/nueva", fecha="2026-12-08", proveedor="Prov X", medio_pago="Efectivo", observaciones="prueba",
               it_nombre=["Limas", "Geles", "Esmaltes"], it_categoria=["Materiales", "Materiales", "Otros"],
               it_insumo=[str(lima["id"]), str(gel["id"]), ""], it_precio=["1000", "8000", "4000"], it_cant=["10", "2", "3"],
               it_factor=["1", "1", "1"])
    assert r.status_code == 302
    gc = one("SELECT * FROM gasto_compras")
    items = _rows("SELECT * FROM gasto_items WHERE gc_id=? ORDER BY id", gc["id"])
    assert [x["subtotal"] for x in items] == [10000, 16000, 12000]
    assert sum(x["subtotal"] for x in items) == 38000  # el ejemplo: total $38.000
    assert (gc["proveedor"], gc["medio_pago"]) == ("Prov X", "Efectivo")
    # stock
    assert one("SELECT cantidad_disponible c FROM insumos WHERE id=?", lima["id"])["c"] == st_l + 10
    assert one("SELECT cantidad_disponible c FROM insumos WHERE id=?", gel["id"])["c"] == st_g + 2
    assert one("SELECT costo_unitario c FROM insumos WHERE id=?", lima["id"])["c"] == 1000
    # una sola vez: lo contado en gastos = total de la compra
    assert round(_tot_gastos() - antes_g, 2) == 38000 and one("SELECT COUNT(*) n FROM gastos")["n"] == n_g + 3
    assert one("SELECT SUM(importe) s FROM gastos WHERE tipo='inventario' AND fecha='2026-12-08'")["s"] == 26000
    var = one("SELECT * FROM gastos WHERE tipo='variable' AND descripcion LIKE 'Compra: Esmaltes%'")
    assert var["importe"] == 12000 and var["categoria"] == "Otros" and var["medio_pago"] == "Efectivo"
    # pantallas
    det = c.get(f"/gastos/compra/{gc['id']}").data.decode()
    assert "38.000" in det and "Limas" in det and "Esmaltes" in det
    assert "Ver compra" in c.get("/gastos?desde=2026-12-01&hasta=2026-12-31").data.decode()
    assert c.get(f"/gastos/compra/{gc['id']}/editar").status_code == 200
    assert f"/inventario/{lima['id']}" in det


def test_compra_multiple_validaciones_y_subtotal_del_servidor(c):
    n, g0 = one("SELECT COUNT(*) n FROM gasto_compras")["n"], _tot_gastos()
    base = dict(fecha="2026-12-08", it_categoria=["Otros"], it_insumo=[""], it_factor=["1"])
    assert _postm(c, "/gastos/compra/nueva", it_nombre=[""], it_precio=["100"], it_cant=["1"], **base).status_code == 400
    assert _postm(c, "/gastos/compra/nueva", it_nombre=["A"], it_precio=["100"], it_cant=["0"], **base).status_code == 400
    assert _postm(c, "/gastos/compra/nueva", it_nombre=["A"], it_precio=[""], it_cant=["2"], **base).status_code == 400
    assert _postm(c, "/gastos/compra/nueva", it_nombre=["A"], it_precio=["-5"], it_cant=["2"], **base).status_code == 400
    assert _postm(c, "/gastos/compra/nueva", it_nombre=[""], it_precio=[""], it_cant=[""], **base).status_code == 400  # sin productos
    assert _postm(c, "/gastos/compra/nueva", fecha="", it_nombre=["A"], it_categoria=["Otros"], it_insumo=[""],
                  it_precio=["1"], it_cant=["1"], it_factor=["1"]).status_code == 400
    assert _postm(c, "/gastos/compra/nueva", fecha="2026-12-08", it_nombre=["A"], it_categoria=["Otros"], it_insumo=["99999"],
                  it_precio=["1"], it_cant=["1"], it_factor=["1"]).status_code == 400  # insumo inexistente
    r = _postm(c, "/gastos/compra/nueva", fecha="2026-12-08", it_nombre=["A"], it_categoria=["Otros", "Otros"], it_insumo=[""],
               it_precio=["1"], it_cant=["1"], it_factor=["1"])
    assert r.status_code == 400  # formulario incompleto
    assert one("SELECT COUNT(*) n FROM gasto_compras")["n"] == n and _tot_gastos() == g0  # nada se guardó a medias
    # el error conserva lo escrito
    r = _postm(c, "/gastos/compra/nueva", fecha="2026-12-08", it_nombre=["Producto X"], it_categoria=["Otros"], it_insumo=[""],
               it_precio=["50"], it_cant=["0"], it_factor=["1"])
    assert b"Producto X" in r.data and b"mayor a 0" in r.data
    # línea vacía se ignora y el subtotal lo calcula el servidor (coma decimal argentina)
    r = _postm(c, "/gastos/compra/nueva", fecha="2026-12-08", it_nombre=["", "Pinza"], it_categoria=["Otros", "Otros"],
               it_insumo=["", ""], it_precio=["", "1500,50"], it_cant=["", "2"], it_factor=["1", "1"], subtotal="999999")
    assert r.status_code == 302
    assert one("SELECT subtotal s FROM gasto_items WHERE nombre='Pinza'")["s"] == 3001
    assert _tot_gastos() == g0 + 3001


def test_compra_multiple_editar_y_eliminar(c):
    gc = one("SELECT id FROM gasto_compras ORDER BY id LIMIT 1")["id"]  # la del ejemplo de $38.000
    lima = one("SELECT * FROM insumos WHERE nombre='Lima multi'")
    gel = one("SELECT * FROM insumos WHERE nombre='Gel multi'")
    items = _rows("SELECT * FROM gasto_items WHERE gc_id=? ORDER BY id", gc)
    g0 = _tot_gastos()
    # editar: limas 12 a $1.100, se quita el gel, esmaltes igual, se agrega un producto nuevo
    r = _postm(c, f"/gastos/compra/{gc}/editar", fecha="2026-12-09", proveedor="Prov Y", medio_pago="Transferencia", observaciones="",
               it_nombre=["Limas", "Esmaltes", "Cepillo"], it_categoria=["Materiales", "Otros", "Otros"],
               it_insumo=[str(lima["id"]), "", ""], it_precio=["1100", "4000", "500"], it_cant=["12", "3", "2"],
               it_factor=["1", "1", "1"])
    assert r.status_code == 302
    assert one("SELECT cantidad_disponible c FROM insumos WHERE id=?", lima["id"])["c"] == lima["cantidad_disponible"] - 10 + 12
    assert one("SELECT cantidad_disponible c FROM insumos WHERE id=?", gel["id"])["c"] == gel["cantidad_disponible"] - 2
    nuevo = sum(x["subtotal"] for x in _rows("SELECT subtotal FROM gasto_items WHERE gc_id=?", gc))
    assert nuevo == 13200 + 12000 + 1000
    # sigue contándose una sola vez: gastos de esta compra = nuevo total
    delta = round(_tot_gastos() - g0, 2)
    assert delta == round(nuevo - 38000, 2)
    assert one("SELECT proveedor p FROM gasto_compras WHERE id=?", gc)["p"] == "Prov Y"
    assert one("SELECT COUNT(*) n FROM gasto_compras")["n"] >= 1
    # el costo del insumo sigue la última compra
    assert one("SELECT costo_unitario c FROM insumos WHERE id=?", lima["id"])["c"] == 1100
    # una fila de gasto de la compra se edita/elimina desde la compra, no suelta
    gid = one("SELECT gasto_id g FROM gasto_items WHERE gc_id=? AND gasto_id IS NOT NULL", gc)["g"]
    assert c.get(f"/gastos/{gid}/editar").status_code == 302
    n = one("SELECT COUNT(*) n FROM gastos")["n"]
    assert post(c, f"/gastos/{gid}/eliminar").status_code == 302 and one("SELECT COUNT(*) n FROM gastos")["n"] == n
    # eliminar la compra completa: revierte stock y gastos
    st = one("SELECT cantidad_disponible c FROM insumos WHERE id=?", lima["id"])["c"]
    g1 = _tot_gastos()
    post(c, f"/gastos/compra/{gc}/eliminar")
    assert one("SELECT cantidad_disponible c FROM insumos WHERE id=?", lima["id"])["c"] == st - 12
    assert round(g1 - _tot_gastos(), 2) == nuevo
    assert not one("SELECT 1 FROM gasto_compras WHERE id=?", gc) and not one("SELECT 1 FROM gasto_items WHERE gc_id=?", gc)
    assert c.get(f"/gastos/compra/{gc}").status_code == 404
    assert one("SELECT costo_unitario c FROM insumos WHERE id=?", lima["id"])["c"] == 100  # vuelve a la compra anterior


def test_compra_multiple_factor_y_cambios_desde_inventario(c):
    ml = _mk_insumo(c, "Esmalte ml", "ml")
    r = _postm(c, "/gastos/compra/nueva", fecha="2026-12-08", it_nombre=["Frasco 15 ml"], it_categoria=["Materiales"],
               it_insumo=[str(ml["id"])], it_precio=["3000"], it_cant=["2"], it_factor=["15"])
    assert r.status_code == 302
    gc = one("SELECT gc_id g FROM gasto_items WHERE nombre='Frasco 15 ml'")["g"]
    ins = one("SELECT * FROM insumos WHERE id=?", ml["id"])
    assert ins["cantidad_disponible"] == ml["cantidad_disponible"] + 30 and ins["costo_unitario"] == 200  # 6000 / 30 ml
    cmp_ = one("SELECT * FROM compras WHERE insumo_id=? ORDER BY id DESC", ml["id"])
    assert cmp_["precio_total"] == 6000 and cmp_["cantidad"] == 30
    assert b"Suma 30" in c.get(f"/gastos/compra/{gc}").data
    assert b"Parte de una compra" in c.get(f"/inventario/{ml['id']}").data
    # corregir desde Inventario mantiene la línea de la compra al día
    post(c, f"/compras/{cmp_['id']}/editar", fecha="2026-12-08", precio="7500", cantidad="30")
    it = one("SELECT * FROM gasto_items WHERE compra_id=?", cmp_["id"])
    assert it["subtotal"] == 7500 and it["cantidad"] == 2 and it["precio_unit"] == 3750
    # y al borrarla desde Inventario, la compra múltiple (sin más líneas) desaparece sin dejar rastros
    post(c, f"/compras/{cmp_['id']}/eliminar")
    assert not one("SELECT 1 FROM gasto_items WHERE gc_id=?", gc) and not one("SELECT 1 FROM gasto_compras WHERE id=?", gc)


def test_compra_multiple_no_rompe_lo_existente_y_se_exporta(c):
    _postm(c, "/gastos/compra/nueva", fecha="2026-12-08", it_nombre=["Toallas"], it_categoria=["Limpieza"], it_insumo=[""],
           it_precio=["2500"], it_cant=["4"], it_factor=["1"])
    post(c, "/gastos/nuevo", fecha="2026-12-08", descripcion="Internet (simple)", categoria="Internet", importe="9000", tipo="fijo")
    simple = one("SELECT id FROM gastos WHERE descripcion='Internet (simple)'")["id"]
    assert c.get(f"/gastos/{simple}/editar").status_code == 200  # el gasto simple se edita como siempre
    assert post(c, f"/gastos/{simple}/eliminar").status_code == 302 and not one("SELECT 1 FROM gastos WHERE id=?", simple)
    # la ganancia usa gastos variables/fijos y deja afuera lo de inventario (se cuenta al consumir)
    with appmod.app.test_request_context():
        from flask import g as fg
        fg.db = dbm.connect()
        res = appmod.resumen(_hoy().replace(year=2026, month=12, day=1), _hoy().replace(year=2026, month=12, day=31))
        fg.db.close()
    assert res["gastos"] == one("SELECT SUM(importe) s FROM gastos WHERE tipo IN ('fijo','variable') AND fecha BETWEEN '2026-12-01' AND '2026-12-31'")["s"]
    csvt = c.get("/exportar/compras_detalle.csv").data.decode("utf-8-sig")
    assert "Toallas" in csvt and "producto" in csvt
    # copia de seguridad y restauración conservan el detalle
    nombre = dbm.make_backup("manual")
    n = one("SELECT COUNT(*) n FROM gasto_items")["n"]
    dbm.restore_backup(nombre)
    assert one("SELECT COUNT(*) n FROM gasto_items")["n"] == n
    for p in PAGES + ["/gastos/compra/nueva"]:
        assert c.get(p).status_code == 200, p


# ===================================================== Etapas 1 y 2: seguridad y arreglos
def test_migraciones_versionadas_con_copia_previa_y_reversa_si_falla(c):
    cx = dbm.connect()
    try:
        assert dbm.version_actual(cx) == 1 and dbm.migrar(cx) == []  # base al día: no hace nada
        # una base «vieja» sin tabla de versiones se adopta como punto de partida sin tocar datos
        cx.execute("DROP TABLE schema_version")
        cx.commit()
        n = cx.execute("SELECT COUNT(*) FROM ingresos").fetchone()[0]
        assert dbm.migrar(cx) == [] and dbm.version_actual(cx) == 1
        assert cx.execute("SELECT COUNT(*) FROM ingresos").fetchone()[0] == n
        previas = len([b for b in dbm.list_backups() if b["tipo"] == "previa"])
        dbm.MIGRACIONES.append((2, "Prueba", lambda k: dbm.agregar_columna(k, "settings", "nota_prueba", "TEXT")))
        try:
            assert dbm.migrar(cx) == [2] and dbm.version_actual(cx) == 2
            assert "nota_prueba" in [r[1] for r in cx.execute("PRAGMA table_info(settings)")]
            assert len([b for b in dbm.list_backups() if b["tipo"] == "previa"]) == previas + 1  # copia automática antes
            assert dbm.migrar(cx) == []  # no se repite
            dbm.agregar_columna(cx, "settings", "nota_prueba", "TEXT")  # idempotente
            # si una migración falla, la base queda como estaba y se avisa
            def rota(k):
                k.execute("ALTER TABLE settings ADD COLUMN otra TEXT")
                raise ValueError("falla de prueba")
            dbm.MIGRACIONES.append((3, "Rota", rota))
            with pytest.raises(RuntimeError, match="quedó como estaba"):
                dbm.migrar(cx)
            assert dbm.version_actual(cx) == 2
        finally:
            dbm.MIGRACIONES[:] = []
    finally:
        cx.close()
    assert dbm.estado_sistema()["version"] == 2


def test_copias_verificadas_y_restaurar_actualiza_version(c):
    nombre = dbm.make_backup("manual")
    ok, msg = dbm.verificar_copia(os.path.join(dbm.BACKUP_DIR, nombre))
    assert ok and msg == "ok"
    mala = os.path.join(dbm.BACKUP_DIR, "mala.db")
    with open(mala, "wb") as f:
        f.write(b"esto no es una base de datos" * 50)
    assert dbm.verificar_copia(mala)[0] is False
    vacia = os.path.join(dbm.BACKUP_DIR, "vacia.db")
    import sqlite3 as _s
    _s.connect(vacia).close()
    assert dbm.verificar_copia(vacia)[0] is False  # base sin las tablas de AP ADMIN
    # restaurar una copia con versión anterior la pone al día
    cx = dbm.connect()
    cx.execute("DELETE FROM schema_version WHERE version>1")
    cx.commit()
    cx.close()
    viejo = dbm.make_backup("manual")
    dbm.MIGRACIONES.append((2, "Prueba", lambda k: dbm.agregar_columna(k, "settings", "nota_prueba", "TEXT")))
    try:
        dbm.restore_backup(viejo)
        cx = dbm.connect()
        assert dbm.version_actual(cx) == 2
        cx.close()
    finally:
        dbm.MIGRACIONES[:] = []


def test_estado_del_sistema_y_recordatorio_de_descarga(c):
    login(c)
    cfg = c.get("/config").data.decode()
    assert "Estado del sistema" in cfg and "Disco permanente" in cfg and "Versión de la estructura" in cfg
    assert "Todavía no descargaste ninguna copia" in c.get("/").data.decode()
    r = post(c, "/config/backup/crear")
    assert r.status_code == 302 and "verificada" in c.get("/config").data.decode()
    nombre = dbm.list_backups()[0]["nombre"]
    d = c.get(f"/config/backup/{nombre}/descargar")
    assert d.status_code == 200 and d.data[:15] == b"SQLite format 3"
    assert "Todavía no descargaste" not in c.get("/").data.decode()  # ya descargó una
    # con la descarga vieja, vuelve a avisar
    cx = dbm.connect()
    cx.execute("UPDATE settings SET value='2026-01-01T10:00:00' WHERE key='ultima_descarga_copia'")
    cx.commit()
    cx.close()
    assert "días que no descargás" in c.get("/").data.decode()
    assert c.get("/config/backup/../../etc/passwd/descargar").status_code == 404


def test_unidad_no_puede_ser_un_numero_y_mensajes_claros(c):
    base = dict(nombre="Insumo unidad", marca="", categoria="Geles", fecha="2026-12-08", precio="1000", cantidad="10",
                como_gasto="1", stock_minimo="0")
    assert post(c, "/inventario/nuevo", unidad="10", **base).status_code == 400
    assert post(c, "/inventario/nuevo", unidad="  ", **base).status_code == 400
    assert not one("SELECT 1 FROM insumos WHERE nombre='Insumo unidad'")
    assert post(c, "/inventario/nuevo", unidad="unidades", **base).status_code == 302
    ins = one("SELECT * FROM insumos WHERE nombre='Insumo unidad'")
    # un insumo que ya tenía «10» como unidad se corrige al editarlo
    cx = dbm.connect()
    cx.execute("UPDATE insumos SET unidad='10' WHERE id=?", (ins["id"],))
    cx.commit()
    cx.close()
    assert post(c, f"/inventario/{ins['id']}/editar", nombre="Insumo unidad", unidad="10", cantidad_disponible="10",
                stock_minimo="0").status_code == 400
    assert post(c, f"/inventario/{ins['id']}/editar", nombre="Insumo unidad", unidad="unidades", cantidad_disponible="10",
                stock_minimo="0").status_code == 302
    assert one("SELECT unidad u FROM insumos WHERE id=?", ins["id"])["u"] == "unidades"
    # borrar una compra de inventario desde Gastos: te lleva al historial del insumo, sin borrar nada
    gid = one("SELECT g.id i FROM gastos g JOIN compras c ON c.id=g.compra_id WHERE c.insumo_id=?", ins["id"])["i"]
    r = post(c, f"/gastos/{gid}/eliminar")
    assert r.status_code == 302 and r.headers["Location"].endswith(f"/inventario/{ins['id']}#historial")
    assert one("SELECT 1 FROM gastos WHERE id=?", gid)
    page = c.get(f"/inventario/{ins['id']}").data.decode()
    assert 'id="historial"' in page and "se borra desde el historial" in page


def test_estilos_numeros_legibles_y_fechas_en_celular(c):
    css = c.get("/static/style.css").data.decode()
    assert "lining-nums" in css and '"lnum" 1' in css
    kpi = [l for l in css.splitlines() if l.startswith(".kpi .v{")][0]
    assert "Inter" in kpi and "Cormorant" not in kpi  # los importes usan la tipografía sans, siempre legible
    assert ".filters>div{min-width:0" in css and "input[type=date]{min-width:0" in css
    assert "input[type=date]{-webkit-appearance:none" in css and ".kpi .v{white-space:nowrap" in css
