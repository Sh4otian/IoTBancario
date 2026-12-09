import os

from flask import Flask
from sqlalchemy import text

import core.modelos  # noqa: F401  (registra las tablas en Base.metadata)
from core.db import Base, engine
from core.inicial import sembrar_datos_base
from web.rutas import bp


def inicializar_bd():
    # Solo un worker a la vez crea las tablas; los demás esperan y luego no hacen nada.
    with engine.begin() as conn:
        conn.execute(text("SELECT pg_advisory_xact_lock(4242)"))
        Base.metadata.create_all(conn)  # reemplazar por Alembic en producción
        sembrar_datos_base(conn)        # bóveda única y puertas base


def create_app():
    app = Flask(__name__)
    app.secret_key = os.environ["SECRET_KEY"]
    # La cookie de sesión no viaja en POST desde otros sitios (protección básica contra CSRF)
    app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                      SESSION_COOKIE_SECURE=True)   # la web se sirve solo por HTTPS
    inicializar_bd()
    app.register_blueprint(bp)
    return app


app = create_app()
