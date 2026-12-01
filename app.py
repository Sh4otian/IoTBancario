import os

from flask import Flask
from sqlalchemy import text

import core.modelos  # noqa: F401  (registra las tablas en Base.metadata)
from core.db import Base, engine
from web.rutas import bp


def inicializar_bd():
    # Solo un worker a la vez crea las tablas; los demás esperan y luego no hacen nada.
    with engine.begin() as conn:
        conn.execute(text("SELECT pg_advisory_xact_lock(4242)"))
        Base.metadata.create_all(conn)  # reemplazar por Alembic en producción


def create_app():
    app = Flask(__name__)
    app.secret_key = os.environ["SECRET_KEY"]
    inicializar_bd()
    app.register_blueprint(bp)
    return app


app = create_app()
