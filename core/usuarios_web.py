"""Administradores de la web: usuario y contraseña propios, separados de los trabajadores."""
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from werkzeug.security import check_password_hash, generate_password_hash

from .db import SesionLocal
from .modelos import RegistroLogin, UsuarioWeb, ahora
from .servicios import ErrorDeNegocio

LONGITUD_MINIMA_PASSWORD = 10
MAX_FALLOS = 5                          # fallos seguidos antes de bloquear
VENTANA_FALLOS = timedelta(minutes=15)  # los fallos cuentan dentro de esta ventana
DURACION_BLOQUEO = timedelta(minutes=5)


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


def _utc(dt: datetime) -> datetime:
    """SQLite devuelve fechas sin zona; se asumen UTC."""
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def intentar_login(usuario: str, password: str) -> tuple[bool, int]:
    """Login con límite de intentos. Devuelve (entró, segundos_de_bloqueo).
    Con la cuenta bloqueada no revisa la contraseña, ni siquiera si es correcta."""
    usuario = usuario.strip().lower()
    with SesionLocal() as s:
        ahora_ = ahora()
        r = s.get(RegistroLogin, usuario)
        if r is not None and r.bloqueado_hasta is not None and _utc(r.bloqueado_hasta) > ahora_:
            return False, int((_utc(r.bloqueado_hasta) - ahora_).total_seconds()) + 1

        if verificar_usuario_web(usuario, password):
            if r is not None:
                s.delete(r)
                s.commit()
            return True, 0

        if r is None or r.ventana_inicio is None or _utc(r.ventana_inicio) + VENTANA_FALLOS < ahora_:
            if r is None:
                r = RegistroLogin(usuario=usuario)
                s.add(r)
            r.fallos = 0
            r.ventana_inicio = ahora_
        r.fallos += 1
        if r.fallos >= MAX_FALLOS:
            r.bloqueado_hasta = ahora_ + DURACION_BLOQUEO
            r.fallos = 0
            r.ventana_inicio = None
        s.commit()
        return False, 0
