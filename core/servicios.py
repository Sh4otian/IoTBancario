from decimal import Decimal, InvalidOperation

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from .db import SesionLocal
from .modelos import Boveda, Cuenta, Movimiento, Trabajador, generar_codigo

TIPOS_VALIDOS = {"deposito", "retiro", "transferencia"}


class ErrorDeNegocio(Exception):
    """Regla de negocio incumplida. El mensaje es apto para mostrarse al usuario."""


# ---------- Conversión a diccionarios ----------

def _trabajador_dict(t: Trabajador) -> dict:
    return {"id": t.id, "codigo": t.codigo, "nombre": t.nombre, "puesto": t.puesto,
            "email": t.email, "nivel_acceso": t.nivel_acceso, "activo": t.activo,
            "tiene_pin": bool(t.pin_hash), "rfid_uid": t.rfid_uid, "huella_id": t.huella_id}


def _boveda_dict(b: Boveda) -> dict:
    return {"id": b.id, "nombre": b.nombre, "nivel_seguridad": b.nivel_seguridad,
            "trabajadores": [_trabajador_dict(t) for t in b.trabajadores]}


def _cuenta_dict(c: Cuenta) -> dict:
    return {"id": c.id, "numero": c.numero, "titular": c.titular,
            "saldo": float(c.saldo), "activa": c.activa}


def _movimiento_dict(m: Movimiento) -> dict:
    return {"id": m.id, "cuenta": m.cuenta, "cuenta_destino": m.cuenta_destino,
            "tipo": m.tipo, "monto": float(m.monto), "estado": m.estado, "motivo": m.motivo,
            "trabajador_id": m.trabajador_id, "boveda_id": m.boveda_id,
            "creado_en": m.creado_en.isoformat() if m.creado_en else None}


# ---------- Trabajadores ----------

def listar_trabajadores() -> list[dict]:
    with SesionLocal() as s:
        return [_trabajador_dict(t) for t in
                s.scalars(select(Trabajador).order_by(Trabajador.nombre))]


def _codigo_nuevo(s) -> str:
    """Genera un código numérico que aún no esté en uso."""
    while True:
        codigo = generar_codigo()
        if s.scalar(select(Trabajador.id).where(Trabajador.codigo == codigo)) is None:
            return codigo


def regenerar_codigos_no_numericos() -> list[dict]:
    """Reemplaza los códigos con letras (formato anterior) por códigos numéricos."""
    with SesionLocal() as s:
        cambios = []
        for t in s.scalars(select(Trabajador).order_by(Trabajador.id)).all():
            if not t.codigo.isdigit():
                anterior = t.codigo
                t.codigo = _codigo_nuevo(s)
                cambios.append({"nombre": t.nombre, "codigo_anterior": anterior,
                                "codigo_nuevo": t.codigo})
        s.commit()
        return cambios


def crear_trabajador(nombre: str, puesto: str, email: str) -> dict:
    with SesionLocal() as s:
        t = Trabajador(nombre=nombre, puesto=puesto, email=email, codigo=_codigo_nuevo(s))
        s.add(t)
        try:
            s.commit()
        except IntegrityError:
            raise ErrorDeNegocio("Ya existe un trabajador con ese correo.")
        return _trabajador_dict(t)


# ---------- Cuentas ----------

def listar_cuentas() -> list[dict]:
    with SesionLocal() as s:
        return [_cuenta_dict(c) for c in s.scalars(select(Cuenta).order_by(Cuenta.numero))]


def crear_cuenta(numero: str, titular: str, saldo_inicial: str = "0") -> dict:
    try:
        saldo = Decimal(saldo_inicial)
    except InvalidOperation:
        raise ErrorDeNegocio("El saldo inicial no es un número válido.")
    if not saldo.is_finite() or saldo < 0:
        raise ErrorDeNegocio("El saldo inicial no puede ser negativo.")
    with SesionLocal() as s:
        c = Cuenta(numero=numero, titular=titular, saldo=saldo)
        s.add(c)
        try:
            s.commit()
        except IntegrityError:
            raise ErrorDeNegocio("Ya existe una cuenta con ese número.")
        return _cuenta_dict(c)


# ---------- Bóvedas y accesos ----------

def obtener_boveda() -> dict:
    with SesionLocal() as s:
        b = s.scalar(select(Boveda).limit(1))
        if b is None:
            raise ErrorDeNegocio("La bóveda no está configurada.")
        return _boveda_dict(b)


def listar_bovedas() -> list[dict]:
    with SesionLocal() as s:
        return [_boveda_dict(b) for b in s.scalars(select(Boveda).order_by(Boveda.nombre))]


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
                         trabajador_id: int, cuenta_destino: str | None = None) -> dict:
    if tipo not in TIPOS_VALIDOS:
        raise ErrorDeNegocio(f"Tipo inválido. Use uno de: {', '.join(sorted(TIPOS_VALIDOS))}.")
    try:
        monto_dec = Decimal(monto)
    except InvalidOperation:
        raise ErrorDeNegocio("El monto no es un número válido.")
    if not monto_dec.is_finite() or monto_dec <= 0:
        raise ErrorDeNegocio("El monto debe ser mayor que cero.")
    if tipo == "transferencia":
        if not cuenta_destino:
            raise ErrorDeNegocio("Una transferencia requiere cuenta destino.")
        if cuenta_destino == cuenta:
            raise ErrorDeNegocio("La cuenta destino debe ser distinta a la de origen.")

    with SesionLocal() as s:
        t = s.get(Trabajador, trabajador_id)
        if t is None:
            raise ErrorDeNegocio("Trabajador no encontrado.")
        if not t.activo:
            raise ErrorDeNegocio("El trabajador está inactivo.")

        # Solo existe una bóveda: toda operación se hace dentro de ella.
        b = s.scalar(select(Boveda).limit(1))
        if b is None:
            raise ErrorDeNegocio("La bóveda no está configurada.")
        if t not in b.trabajadores:
            raise ErrorDeNegocio("El trabajador no tiene acceso a la bóveda.")
        boveda_id = b.id

        origen = s.scalar(select(Cuenta).where(Cuenta.numero == cuenta))
        if origen is None or not origen.activa:
            raise ErrorDeNegocio("Cuenta de origen no encontrada o inactiva.")

        destino = None
        if tipo == "transferencia":
            destino = s.scalar(select(Cuenta).where(Cuenta.numero == cuenta_destino))
            if destino is None or not destino.activa:
                raise ErrorDeNegocio("Cuenta destino no encontrada o inactiva.")

        # Retiros y transferencias requieren fondos suficientes.
        # El rechazo también se registra para la bitácora (RF-03).
        if tipo in {"retiro", "transferencia"} and origen.saldo < monto_dec:
            m = Movimiento(cuenta=cuenta, cuenta_destino=cuenta_destino, tipo=tipo,
                           monto=monto_dec, estado="rechazado",
                           motivo="Saldo insuficiente",
                           trabajador_id=trabajador_id, boveda_id=boveda_id)
            s.add(m)
            s.commit()
            raise ErrorDeNegocio("Saldo insuficiente en la cuenta de origen.")

        if tipo == "deposito":
            origen.saldo += monto_dec
        elif tipo == "retiro":
            origen.saldo -= monto_dec
        else:  # transferencia
            origen.saldo -= monto_dec
            destino.saldo += monto_dec

        m = Movimiento(cuenta=cuenta, cuenta_destino=cuenta_destino, tipo=tipo,
                       monto=monto_dec, estado="completado",
                       trabajador_id=trabajador_id, boveda_id=boveda_id)
        s.add(m)
        s.commit()
        return _movimiento_dict(m)


def listar_movimientos(limite: int = 100) -> list[dict]:
    with SesionLocal() as s:
        query = select(Movimiento).order_by(Movimiento.creado_en.desc()).limit(limite)
        return [_movimiento_dict(m) for m in s.scalars(query)]
