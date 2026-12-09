import secrets
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, Numeric, String, Table, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


def ahora():
    return datetime.now(timezone.utc)


def generar_codigo():
    """Código de 6 dígitos, pensado para teclearse en el keypad numérico (p. ej. "048213")."""
    return "".join(secrets.choice("0123456789") for _ in range(6))


acceso_boveda = Table(
    "acceso_boveda",
    Base.metadata,
    Column("trabajador_id", ForeignKey("trabajadores.id", ondelete="CASCADE"), primary_key=True),
    Column("boveda_id", ForeignKey("boveda.id", ondelete="CASCADE"), primary_key=True),
    Column("otorgado_en", DateTime(timezone=True), default=ahora, nullable=False),
)


class Trabajador(Base):
    __tablename__ = "trabajadores"

    id: Mapped[int] = mapped_column(primary_key=True)
    codigo: Mapped[str] = mapped_column(String(16), unique=True, default=generar_codigo)
    nombre: Mapped[str] = mapped_column(String(120))
    puesto: Mapped[str] = mapped_column(String(80))
    email: Mapped[str] = mapped_column(String(120), unique=True)
    nivel_acceso: Mapped[int] = mapped_column(Integer, default=1)
    pin_hash: Mapped[str | None] = mapped_column(String(255))          # Fase 2: werkzeug.security
    rfid_uid: Mapped[str | None] = mapped_column(String(32), unique=True)
    huella_id: Mapped[int | None] = mapped_column(Integer, unique=True)  # ID en el sensor AS608
    huella_id_pendiente: Mapped[int | None] = mapped_column(Integer)     # ID que se está enrolando ahora
    activo: Mapped[bool] = mapped_column(Boolean, default=True)
    creado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=ahora)

    bovedas: Mapped[list["Boveda"]] = relationship(secondary=acceso_boveda, back_populates="trabajadores")


class Cuenta(Base):
    __tablename__ = "cuentas"

    id: Mapped[int] = mapped_column(primary_key=True)
    numero: Mapped[str] = mapped_column(String(20), unique=True)
    titular: Mapped[str] = mapped_column(String(120))
    saldo: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=Decimal("0.00"))
    activa: Mapped[bool] = mapped_column(Boolean, default=True)
    creado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=ahora)


class Boveda(Base):
    __tablename__ = "boveda"

    id: Mapped[int] = mapped_column(primary_key=True)
    nombre: Mapped[str] = mapped_column(String(80))
    nivel_seguridad: Mapped[int] = mapped_column(Integer, default=1)
    ocupada_por_id: Mapped[int | None] = mapped_column(ForeignKey("trabajadores.id"))  # quién está dentro
    ocupada_desde: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    trabajadores: Mapped[list[Trabajador]] = relationship(secondary=acceso_boveda, back_populates="bovedas")


class Puerta(Base):
    __tablename__ = "puertas"

    id: Mapped[int] = mapped_column(primary_key=True)
    nombre: Mapped[str] = mapped_column(String(40), unique=True)   # p. ej. "puerta2", "puerta6"
    descripcion: Mapped[str | None] = mapped_column(String(120))
    metodo: Mapped[str] = mapped_column(String(40))                 # p. ej. "pin", "rfid+huella+pin"
    requiere_boveda: Mapped[bool] = mapped_column(Boolean, default=False)  # solo la puerta de la bóveda


class Movimiento(Base):
    __tablename__ = "movimientos"

    id: Mapped[int] = mapped_column(primary_key=True)
    cuenta: Mapped[str] = mapped_column(String(20))                  # cuenta origen
    cuenta_destino: Mapped[str | None] = mapped_column(String(20))   # solo transferencias
    tipo: Mapped[str] = mapped_column(String(20))
    monto: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    estado: Mapped[str] = mapped_column(String(20), default="completado")  # completado | rechazado
    motivo: Mapped[str | None] = mapped_column(String(200))
    trabajador_id: Mapped[int] = mapped_column(ForeignKey("trabajadores.id"))
    boveda_id: Mapped[int | None] = mapped_column(ForeignKey("boveda.id"))
    creado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=ahora)


class EventoPuerta(Base):
    """Cada intento de paso por una puerta (RF-06 y RF-10)."""
    __tablename__ = "eventos_puerta"

    id: Mapped[int] = mapped_column(primary_key=True)
    puerta_id: Mapped[int] = mapped_column(ForeignKey("puertas.id"))
    trabajador_id: Mapped[int | None] = mapped_column(ForeignKey("trabajadores.id"))  # None si no se identificó
    tipo: Mapped[str] = mapped_column(String(10))        # entrada | salida
    resultado: Mapped[str] = mapped_column(String(12))   # permitido | denegado
    motivo: Mapped[str | None] = mapped_column(String(200))  # PIN_INVALIDO, SIN_PERMISO, TIMEOUT...
    creado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=ahora)


class Enrolamiento(Base):
    """Alta pendiente de un trabajador. Se completa en una sesión de administrador en la puerta 6:
    tarjeta, huella y PIN. Caduca a los 15 minutos (ver VIGENCIA_ENROLAMIENTO en acceso.py)."""
    __tablename__ = "enrolamientos"

    trabajador_id: Mapped[int] = mapped_column(ForeignKey("trabajadores.id", ondelete="CASCADE"), primary_key=True)
    creado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=ahora)


class UsuarioWeb(Base):
    """Administrador de la web. Usuario y contraseña propios, separados de los trabajadores."""
    __tablename__ = "usuarios_web"

    id: Mapped[int] = mapped_column(primary_key=True)
    usuario: Mapped[str] = mapped_column(String(40), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    creado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=ahora)


class ReporteSensor(Base):
    """Último resultado que la puerta 6 reportó del sensor de huellas (CONTEO o LISTA)."""
    __tablename__ = "reportes_sensor"

    id: Mapped[int] = mapped_column(primary_key=True)
    tipo: Mapped[str] = mapped_column(String(12))   # CONTEO | LISTA
    contenido: Mapped[str] = mapped_column(Text)    # JSON
    creado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=ahora)


class RegistroLogin(Base):
    """Intentos fallidos de login web por usuario (protección contra fuerza bruta)."""
    __tablename__ = "registros_login"

    usuario: Mapped[str] = mapped_column(String(40), primary_key=True)
    fallos: Mapped[int] = mapped_column(Integer, default=0)
    ventana_inicio: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    bloqueado_hasta: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
