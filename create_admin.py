"""Crea (o restablece la contraseña de) la ÚNICA administradora de AP ADMIN.

Uso:  python create_admin.py            -> crea la administradora (si no existe)
      python create_admin.py --reset    -> cambia la contraseña de la existente
"""
import getpass
import sys

from werkzeug.security import generate_password_hash

import db as dbm

dbm.init_db()
c = dbm.connect()
existe = c.execute("SELECT * FROM users LIMIT 1").fetchone()
reset = "--reset" in sys.argv
if existe and not reset:
    sys.exit("Ya existe una administradora (%s). Usá --reset para cambiar su contraseña." % existe["email"])
if reset and not existe:
    sys.exit("Todavía no hay administradora. Ejecutá el script sin --reset.")
email = existe["email"] if existe else input("Correo electrónico: ").strip().lower()
pw = getpass.getpass("Contraseña (mínimo 10 caracteres): ")
if len(pw) < 10 or pw != getpass.getpass("Repetir contraseña: "):
    sys.exit("La contraseña es muy corta o no coincide.")
h = generate_password_hash(pw)
if existe:
    c.execute("UPDATE users SET password_hash=? WHERE id=?", (h, existe["id"]))
else:
    c.execute("INSERT INTO users(email,password_hash) VALUES(?,?)", (email, h))
c.commit()
print("Listo.")
