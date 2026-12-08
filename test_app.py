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

PAGES = ["/", "/ingresos", "/ingresos/nuevo", "/gastos", "/gastos/nuevo", "/inventario", "/inventario/nuevo", "/consumo",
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
