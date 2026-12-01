from decimal import Decimal, InvalidOperation

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from .db import SesionLocal
from .modelos import Boveda, Movimiento, Trabajador

TIPOS_VALIDOS = {"deposito", "retiro", "transferencia"}


class ErrorDeNegocio(Exception):
    """Regla de negocio incumplida. El mensaje es apto para mostrarse al usuario."""


# ---------- Conversión a diccionarios ----------

def _trabajador_dict(t: Trabajador) -> dict:
    return {"id": t.id, "nombre": t.nombre, "puesto": t.puesto,
            "email": t.email, "activo": t.activo}


def _boveda_dict(b: Boveda) -> dict:
    return {"id": b.id, "nombre": b.nombre, "nivel_seguridad": b.nivel_seguridad,
            "trabajadores": [_trabajador_dict(t) for t in b.trabajadores]}


def _movimiento_dict(m: Movimiento) -> dict:
    return {"id": m.id, "cuenta": m.cuenta, "tipo": m.tipo, "monto": float(m.monto),
            "trabajador_id": m.trabajador_id, "boveda_id": m.boveda_id,
            "creado_en": m.creado_en.isoformat() if m.creado_en else None}


# ---------- Trabajadores ----------

def listar_trabajadores() -> list[dict]:
    with SesionLocal() as s:
        return [_trabajador_dict(t) for t in
                s.scalars(select(Trabajador).order_by(Trabajador.nombre))]


def crear_trabajador(nombre: str, puesto: str, email: str) -> dict:
    with SesionLocal() as s:
        t = Trabajador(nombre=nombre, puesto=puesto, email=email)
        s.add(t)
        try:
            s.commit()
        except IntegrityError:
            raise ErrorDeNegocio("Ya existe un trabajador con ese correo.")
        return _trabajador_dict(t)


# ---------- Bóvedas y accesos ----------

def listar_bovedas() -> list[dict]:
    with SesionLocal() as s:
        return [_boveda_dict(b) for b in s.scalars(select(Boveda).order_by(Boveda.nombre))]


def crear_boveda(nombre: str, nivel_seguridad: int) -> dict:
    with SesionLocal() as s:
        b = Boveda(nombre=nombre, nivel_seguridad=nivel_seguridad)
        s.add(b)
        s.commit()
        return _boveda_dict(b)


def otorgar_acceso(boveda_id: int, trabajador_id: int) -> bool:
    """Devuelve True si el acceso se otorgó, False si ya lo tenía."""
    with SesionLocal() as s:
        b = s.get(Boveda, boveda_id)
        t = s.get(Trabajador, trabajador_id)
        if b is None or t is None:
            raise ErrorDeNegocio("Bóveda o trabajador no encontrado.")
        if t in b.trabajadores:
            return False
        b.trabajadores.append(t)
        s.commit()
        return True


def revocar_acceso(boveda_id: int, trabajador_id: int) -> bool:
    with SesionLocal() as s:
        b = s.get(Boveda, boveda_id)
        t = s.get(Trabajador, trabajador_id)
        if b is None or t is None:
            raise ErrorDeNegocio("Bóveda o trabajador no encontrado.")
        if t not in b.trabajadores:
            return False
        b.trabajadores.remove(t)
        s.commit()
        return True


# ---------- Movimientos ----------

def registrar_movimiento(cuenta: str, tipo: str, monto: str,
                         trabajador_id: int, boveda_id: int | None = None) -> dict:
    if tipo not in TIPOS_VALIDOS:
        raise ErrorDeNegocio(f"Tipo inválido. Use uno de: {', '.join(sorted(TIPOS_VALIDOS))}.")
    try:
        monto_dec = Decimal(monto)
    except InvalidOperation:
        raise ErrorDeNegocio("El monto no es un número válido.")
    if monto_dec <= 0:
        raise ErrorDeNegocio("El monto debe ser mayor que cero.")

    with SesionLocal() as s:
        t = s.get(Trabajador, trabajador_id)
        if t is None:
            raise ErrorDeNegocio("Trabajador no encontrado.")
        if not t.activo:
            raise ErrorDeNegocio("El trabajador está inactivo.")

        if boveda_id is not None:
            b = s.get(Boveda, boveda_id)
            if b is None:
                raise ErrorDeNegocio("Bóveda no encontrada.")
            if t not in b.trabajadores:
                raise ErrorDeNegocio("El trabajador no tiene acceso a esta bóveda.")

        m = Movimiento(cuenta=cuenta, tipo=tipo, monto=monto_dec,
                       trabajador_id=trabajador_id, boveda_id=boveda_id)
        s.add(m)
        s.commit()
        return _movimiento_dict(m)


def listar_movimientos(limite: int = 100) -> list[dict]:
    with SesionLocal() as s:
        query = select(Movimiento).order_by(Movimiento.creado_en.desc()).limit(limite)
        return [_movimiento_dict(m) for m in s.scalars(query)]