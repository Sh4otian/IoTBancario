from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, Numeric, String, Table
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


def ahora():
    return datetime.now(timezone.utc)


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
    nombre: Mapped[str] = mapped_column(String(120))
    puesto: Mapped[str] = mapped_column(String(80))
    email: Mapped[str] = mapped_column(String(120), unique=True)
    activo: Mapped[bool] = mapped_column(Boolean, default=True)
    creado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=ahora)

    bovedas: Mapped[list["Boveda"]] = relationship(secondary=acceso_boveda, back_populates="trabajadores")


class Boveda(Base):
    __tablename__ = "boveda"

    id: Mapped[int] = mapped_column(primary_key=True)
    nombre: Mapped[str] = mapped_column(String(80))
    nivel_seguridad: Mapped[int] = mapped_column(Integer, default=1)

    trabajadores: Mapped[list[Trabajador]] = relationship(secondary=acceso_boveda, back_populates="bovedas")


class Movimiento(Base):
    __tablename__ = "movimientos"

    id: Mapped[int] = mapped_column(primary_key=True)
    cuenta: Mapped[str] = mapped_column(String(20))
    tipo: Mapped[str] = mapped_column(String(20))
    monto: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    trabajador_id: Mapped[int] = mapped_column(ForeignKey("trabajadores.id"))
    boveda_id: Mapped[int | None] = mapped_column(ForeignKey("boveda.id"))
    creado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=ahora)