# AP ADMIN — administración privada de AP NAILS STUDIO

App web independiente (Flask + SQLite). Español, pesos argentinos, pensada para celular y computadora.

## Probarla en tu computadora
```
pip install -r requirements.txt
python create_admin.py        # crea TU usuario (único); pide correo y contraseña
python app.py                 # abre http://127.0.0.1:5000
python -m pytest tests        # pruebas automáticas (necesita pytest)
```

## Publicarla (Render, igual que tu página de turnos)
1. Subí esta carpeta a un repositorio PRIVADO de GitHub.
2. En Render: *New Web Service* → Build `pip install -r requirements.txt` → Start `gunicorn app:app --workers 1`.
3. Agregá un **disco persistente** montado en `/var/data` (sin disco, los datos se pierden en cada despliegue).
4. Variables de entorno: `AP_DATA_DIR=/var/data`, `AP_BEHIND_PROXY=1`, `AP_COOKIE_SECURE=1`,
   `AP_SECRET_KEY=<texto largo al azar>`, y SOLO la primera vez `ADMIN_EMAIL` y `ADMIN_PASSWORD` (mín. 10 caracteres);
   después de ingresar podés borrar `ADMIN_PASSWORD` y cambiar la clave desde Configuración.
5. Usá **un solo worker** (SQLite).

## Seguridad
- Un único usuario; no existe pantalla de registro. Todas las rutas exigen sesión.
- Contraseña con hash, bloqueo 15 min tras 5 intentos fallidos, token CSRF en todos los formularios, cookies HttpOnly/SameSite.
- Copia automática diaria (últimas 30) + copias manuales descargables + restauración (con copia «previa» de resguardo). **Descargá una copia de vez en cuenta**: el disco del servidor no es un respaldo externo.

## Cómo se calcula
- Costo por unidad = precio de la última compra ÷ cantidad comprada.
- Costo de materiales de un servicio = Σ (uso por servicio × costo por unidad).
- Mano de obra = valor de hora × duración. Valor de hora independiente = ganancia deseada ÷ (días × horas con clientas).
- Gastos generales: por horas de atención, iguales por servicio, o manuales.
- Precio sugerido = costo total ÷ (1 − margen/100) (margen sobre el precio final).
- Ganancia neta = cobrado − gastos fijos y variables − materiales usados (las compras de inventario no se restan al comprar, para no contar dos veces).
- Los precios nunca cambian solos: solo con el botón «Usar … como mi precio» + confirmación.

## Módulo Deudas y cuotas
- Menú «Deudas y cuotas»: categorías propias, deudas con cuotas (una por mes), pago individual de cada cuota, historial, filtros,
  avisos de vencimiento (días configurables), flujo de dinero y exportación CSV.
- Una cuota solo pasa a «pagada» cuando registrás el pago; «vencida» se muestra pero no cambia ningún dato.
- Relación con Gastos (para no contar dos veces): *ya registrado* (el pago se vincula al gasto y no suma), *registrar cuotas como gasto*
  (cada pago crea un gasto) o *no es gasto* (préstamos, deudas personales). Una deuda personal nunca crea gastos.
- Al actualizar una instalación existente, las tablas nuevas se crean solas y tus datos no se tocan.

## Compras con varios productos (Gastos → Nueva compra)

- Una compra lleva fecha, proveedor, medio de pago y una o más líneas: producto, categoría, precio por unidad, cantidad y subtotal (= precio × cantidad). El total general es la suma de los subtotales y lo recalcula el servidor.
- Línea vinculada a un insumo: suma al stock y actualiza el costo (como una compra hecha desde Inventario). Si el insumo se mide distinto de lo que se compra, se indica cuánto suma al stock cada unidad (ej. 2 frascos de 15 ml → 30 ml).
- Línea no vinculada: se registra como gasto variable (una fila por categoría).
- Una sola contabilización: lo de inventario queda como «Compra de inventario» (no resta ganancia hasta que se usa el material) y el resto como gasto; la suma de ambos es el total de la compra.
- Editar o eliminar la compra revierte stock y gastos y los vuelve a registrar; corregir/borrar una compra desde el historial del insumo mantiene la línea al día.
- Tablas nuevas: `gasto_compras` y `gasto_items` (se crean solas en bases existentes; no se toca ningún dato). Exportación: `/exportar/compras_detalle.csv`.

## Seguridad de datos (Etapa 1)
- La base lleva **versión de estructura** (`schema_version`). Los cambios futuros de tablas se escriben como migraciones numeradas en `db.py` (`MIGRACIONES`): se aplican una sola vez y, antes, se guarda sola una copia «previa». Si una migración falla, la base queda como estaba.
- Cada copia (automática, manual o previa) se **verifica** al crearla (integridad y tablas); si no pasa, se descarta. Nunca se pisa una copia existente.
- Configuración muestra el **estado del sistema** (si el disco es permanente, tamaño, versión, copias) y un **recordatorio** si hace 14 días o más que no se descarga una copia (también en Inicio).
## Arreglos de la Etapa 2
- Números siempre legibles (cifras de igual altura; importes en tipografía sans), filtros de fecha que no se salen del celular, la unidad de un insumo no puede ser un número, y borrar una compra de inventario desde Gastos lleva directo al historial del insumo.
