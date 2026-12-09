"""Administradores de la web: usuario y contraseña propios, separados de los trabajadores."""
from sqlalchemy import select
from werkzeug.security import check_password_hash, generate_password_hash

from .db import SesionLocal
from .modelos import UsuarioWeb
from .servicios import ErrorDeNegocio

LONGITUD_MINIMA_PASSWORD = 10


def crear_usuario_web(usuario: str, password: str) -> None:
    usuario = usuario.strip().lower()
    if not usuario:
        raise ErrorDeNegocio("El usuario no puede estar vacío.")
    if len(password) < LONGITUD_MINIMA_PASSWORD:
        raise ErrorDeNegocio(f"La contraseña debe tener al menos {LONGITUD_MINIMA_PASSWORD} caracteres.")
    with SesionLocal() as s:
        if s.scalar(select(UsuarioWeb).where(UsuarioWeb.usuario == usuario)) is not None:
            raise ErrorDeNegocio("Ese usuario ya existe.")
        s.add(UsuarioWeb(usuario=usuario, password_hash=generate_password_hash(password)))
        s.commit()


def verificar_usuario_web(usuario: str, password: str) -> bool:
    with SesionLocal() as s:
        u = s.scalar(select(UsuarioWeb).where(UsuarioWeb.usuario == usuario.strip().lower()))
        return u is not None and check_password_hash(u.password_hash, password)
