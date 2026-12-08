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
