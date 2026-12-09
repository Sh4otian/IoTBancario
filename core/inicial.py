from sqlalchemy import text

# Puertas del sistema. Se crean al iniciar si aún no existen.
PUERTAS_BASE = [
    {"nombre": "puerta2", "descripcion": "Entrada con teclado matricial", "metodo": "pin", "requiere_boveda": False},
    {"nombre": "puerta6", "descripcion": "Acceso a la bóveda", "metodo": "rfid+huella+pin", "requiere_boveda": True},
    {"nombre": "bodo", "descripcion": "Puerta de Bodo (simulada)", "metodo": "simulado", "requiere_boveda": True},
]


def sembrar_datos_base(conn) -> None:
    """Crea la bóveda única y las puertas base, sin duplicarlas. Llamar dentro de una transacción."""
    conn.execute(text(
        "INSERT INTO boveda (nombre, nivel_seguridad) "
        "SELECT 'Bóveda principal', 1 WHERE NOT EXISTS (SELECT 1 FROM boveda)"
    ))
    for puerta in PUERTAS_BASE:
        conn.execute(text(
            "INSERT INTO puertas (nombre, descripcion, metodo, requiere_boveda) "
            "SELECT :nombre, :descripcion, :metodo, :requiere_boveda "
            "WHERE NOT EXISTS (SELECT 1 FROM puertas WHERE nombre = :nombre)"
        ), puerta)
