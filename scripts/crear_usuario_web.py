"""Crea un administrador de la web. La contraseña se pide en la terminal y no se muestra.

Uso (con el servicio api arriba, desde la carpeta del proyecto):
  docker compose exec api python -m scripts.crear_usuario_web NOMBRE_DE_USUARIO
"""
import getpass
import sys

from core.servicios import ErrorDeNegocio
from core.usuarios_web import crear_usuario_web


def main() -> int:
    if len(sys.argv) != 2:
        print("Uso: python -m scripts.crear_usuario_web NOMBRE_DE_USUARIO")
        return 2
    password = getpass.getpass("Contraseña (mínimo 10 caracteres): ")
    if password != getpass.getpass("Repite la contraseña: "):
        print("Las contraseñas no coinciden.")
        return 1
    try:
        crear_usuario_web(sys.argv[1], password)
    except ErrorDeNegocio as e:
        print(f"No se creó: {e}")
        return 1
    print(f"Usuario '{sys.argv[1].strip().lower()}' creado.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
