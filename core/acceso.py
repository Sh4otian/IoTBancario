"""Validación de acceso a las puertas. Es la lógica que usará el worker MQTT (Fase 3)."""
import hmac
import json
import secrets
import threading
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from werkzeug.security import check_password_hash, generate_password_hash

from .db import SesionLocal
from .modelos import Boveda, Enrolamiento, EventoPuerta, Puerta, ReporteSensor, Trabajador, ahora
from .servicios import ErrorDeNegocio

# Motivos que entiende el sketch del ESP32
NO_REGISTRADO = "NO_REGISTRADO"
PIN_INVALIDO = "PIN_INVALIDO"
SIN_PERMISO = "SIN_PERMISO"
PUERTA_DESCONOCIDA = "PUERTA_DESCONOCIDA"
HUELLA_INVALIDA = "HUELLA_INVALIDA"
BOVEDA_OCUPADA = "BOVEDA_OCUPADA"
SIN_IDENTIDAD = "SIN_IDENTIDAD"   # Bodo no recibió ningún trabajador seleccionado
SIN_PASE_BODO = "SIN_PASE_BODO"   # la puerta 6 no tiene un pase vigente de Bodo para esta persona


# ---------- Configuración de credenciales (lo usará la web en la Fase 6) ----------

def establecer_pin(trabajador_id: int, pin: str) -> None:
    if not pin.isdigit() or not 4 <= len(pin) <= 8:
        raise ErrorDeNegocio("El PIN debe tener entre 4 y 8 dígitos.")
    with SesionLocal() as s:
        t = s.get(Trabajador, trabajador_id)
        if t is None:
            raise ErrorDeNegocio("Trabajador no encontrado.")
        t.pin_hash = generate_password_hash(pin)
        s.commit()


def establecer_rfid(trabajador_id: int, uid: str) -> None:
    uid = uid.strip().upper()
    with SesionLocal() as s:
        t = s.get(Trabajador, trabajador_id)
        if t is None:
            raise ErrorDeNegocio("Trabajador no encontrado.")
        t.rfid_uid = uid
        try:
            s.commit()
        except IntegrityError:
            raise ErrorDeNegocio("Esa tarjeta ya está asignada a otro trabajador.")


def establecer_huella(trabajador_id: int, huella_id: int) -> None:
    with SesionLocal() as s:
        t = s.get(Trabajador, trabajador_id)
        if t is None:
            raise ErrorDeNegocio("Trabajador no encontrado.")
        t.huella_id = huella_id
        try:
            s.commit()
        except IntegrityError:
            raise ErrorDeNegocio("Esa huella ya está asignada a otro trabajador.")


# ---------- Comprobaciones ----------

def validar_pin(t: Trabajador, pin: str) -> bool:
    return bool(t.pin_hash) and check_password_hash(t.pin_hash, pin)


def validar_huella(t: Trabajador, huella_id: int) -> bool:
    return t.huella_id is not None and t.huella_id == huella_id


def puede_entrar_boveda(s, t: Trabajador) -> bool:
    b = s.scalar(select(Boveda).limit(1))
    return b is not None and t in b.trabajadores


def buscar_por_rfid(uid: str) -> Trabajador | None:
    """Devuelve el trabajador dueño de la tarjeta, o None. Retorna un dict para no ligar la sesión."""
    with SesionLocal() as s:
        t = s.scalar(select(Trabajador).where(Trabajador.rfid_uid == uid.strip().upper()))
        return {"id": t.id, "codigo": t.codigo} if t else None


# ---------- Validación principal ----------

def _registrar_evento(s, puerta_id: int, trabajador_id: int | None, tipo: str,
                      permitido: bool, motivo: str | None) -> None:
    s.add(EventoPuerta(puerta_id=puerta_id, trabajador_id=trabajador_id, tipo=tipo,
                       resultado="permitido" if permitido else "denegado",
                       motivo=None if permitido else motivo))


def validar_acceso_puerta(codigo: str, pin: str, nombre_puerta: str,
                          tipo: str = "entrada") -> tuple[bool, str | None]:
    """Valida código + PIN para una puerta. Devuelve (permitido, motivo) y registra el intento."""
    if tipo not in ("entrada", "salida"):
        raise ErrorDeNegocio("Tipo de evento inválido.")
    with SesionLocal() as s:
        puerta = s.scalar(select(Puerta).where(Puerta.nombre == nombre_puerta))
        if puerta is None:
            return False, PUERTA_DESCONOCIDA

        t = s.scalar(select(Trabajador).where(Trabajador.codigo == codigo))
        trabajador_id = t.id if t else None

        if t is None:
            permitido, motivo = False, NO_REGISTRADO
        elif not validar_pin(t, pin):
            permitido, motivo = False, PIN_INVALIDO
        elif not t.activo or (puerta.requiere_boveda and not puede_entrar_boveda(s, t)):
            permitido, motivo = False, SIN_PERMISO
        else:
            permitido, motivo = True, None

        _registrar_evento(s, puerta.id, trabajador_id, tipo, permitido, motivo)
        s.commit()
        return permitido, motivo


def registrar_salida(codigo: str, nombre_puerta: str) -> None:
    """Registra una salida que la puerta ya ejecutó (el worker la recibe por MQTT).
    Solo la puerta 6 libera la bóveda, y solo si sale quien la ocupa."""
    if nombre_puerta == "bodo":
        _consumir_pase_bodo()   # salir de Bodo cancela un pase pendiente
    with SesionLocal() as s:
        puerta = s.scalar(select(Puerta).where(Puerta.nombre == nombre_puerta))
        if puerta is None:
            return
        t = s.scalar(select(Trabajador).where(Trabajador.codigo == codigo))
        trabajador_id = t.id if t else None
        if nombre_puerta == "puerta6":
            b = _boveda_unica(s)
            if b is not None and b.ocupada_por_id is not None:
                if trabajador_id == b.ocupada_por_id:
                    b.ocupada_por_id = None
                    b.ocupada_desde = None
                    _registrar_evento(s, puerta.id, trabajador_id, "salida", True, None)
                else:
                    _registrar_evento(s, puerta.id, trabajador_id, "salida", False, "NO_ES_OCUPANTE")
                s.commit()
                return
        _registrar_evento(s, puerta.id, trabajador_id, "salida", True, None)
        s.commit()


def validar_acceso_boveda(uid: str, pin: str, huella_id: int,
                          nombre_puerta: str) -> tuple[bool, str | None, str | None]:
    """Puerta 6: tarjeta + PIN + huella del mismo trabajador.
    Devuelve (permitido, motivo, codigo) y registra el intento."""
    with SesionLocal() as s:
        puerta = s.scalar(select(Puerta).where(Puerta.nombre == nombre_puerta))
        if puerta is None:
            return False, PUERTA_DESCONOCIDA, None

        t = s.scalar(select(Trabajador).where(Trabajador.rfid_uid == uid.strip().upper()))
        if t is None:
            permitido, motivo = False, NO_REGISTRADO
        elif not validar_pin(t, pin):
            permitido, motivo = False, PIN_INVALIDO
        elif not validar_huella(t, huella_id):
            permitido, motivo = False, HUELLA_INVALIDA
        elif not t.activo or (puerta.requiere_boveda and not puede_entrar_boveda(s, t)):
            permitido, motivo = False, SIN_PERMISO
        else:
            permitido, motivo = True, None

        # REQ-03: una sola persona dentro; la marca la pone solo esta puerta.
        # Además, la persona debe ser la que Bodo aprobó (pase vigente, de un solo uso).
        if permitido:
            b = _boveda_unica(s)
            if b.ocupada_por_id is not None:
                permitido, motivo = False, BOVEDA_OCUPADA
            elif pase_bodo_trabajador() != t.id:
                permitido, motivo = False, SIN_PASE_BODO
            else:
                b.ocupada_por_id = t.id
                b.ocupada_desde = ahora()
                _consumir_pase_bodo()

        codigo = t.codigo if (t is not None and permitido) else None
        _registrar_evento(s, puerta.id, t.id if t else None, "entrada", permitido, motivo)
        s.commit()
        return permitido, motivo, codigo


# ---------- Token de sesión de administrador (ADMIN_OK) ----------
# El servidor emite un token al confirmar al admin; la puerta 6 lo devuelve en cada paso
# de enrolamiento. Así un mensaje MQTT suelto no basta para registrar trabajadores.
TOKEN_ADMIN_VIGENCIA = timedelta(seconds=60)   # igual que la sesión en la puerta
_tokens_admin: dict[str, tuple[str, datetime]] = {}   # codigo -> (token, vence)
_token_lock = threading.Lock()


def emitir_token_admin(codigo: str) -> str:
    token = secrets.token_hex(8)
    with _token_lock:
        _tokens_admin[codigo] = (token, datetime.now(timezone.utc) + TOKEN_ADMIN_VIGENCIA)
    return token


def token_admin_valido(codigo: str, token: str) -> bool:
    with _token_lock:
        item = _tokens_admin.get(codigo)
        if item is None:
            return False
        valor, vence = item
        if datetime.now(timezone.utc) >= vence:
            del _tokens_admin[codigo]
            return False
        return hmac.compare_digest(valor.encode(), (token or "").encode())


# ---------- Bloque 2: bóveda, Bodo y enrolamiento ----------

def _boveda_unica(s) -> Boveda | None:
    return s.scalar(select(Boveda).limit(1))


# Pase de Bodo: un solo trabajador a la vez, válido 60 s, se consume al entrar a la bóveda.
# Vive en memoria del worker (las validaciones de Bodo y de la puerta 6 corren ahí).
# El admin tiene 5 min: debe pasar Bodo y completar su sesión en la puerta 6.
# Se cancela también al salir por el botón de Bodo.
PASE_BODO_VIGENCIA = timedelta(seconds=60)
PASE_ADMIN_VIGENCIA = timedelta(minutes=5)
_pase_bodo: dict | None = None   # {"trabajador_id": int, "vence": datetime}
_pase_lock = threading.Lock()


def _otorgar_pase_bodo(trabajador_id: int, vigencia: timedelta = PASE_BODO_VIGENCIA) -> None:
    global _pase_bodo
    with _pase_lock:
        _pase_bodo = {"trabajador_id": trabajador_id, "vence": datetime.now(timezone.utc) + vigencia}


def pase_bodo_trabajador() -> int | None:
    """Trabajador con pase de Bodo vigente, o None."""
    global _pase_bodo
    with _pase_lock:
        if _pase_bodo is None:
            return None
        if datetime.now(timezone.utc) >= _pase_bodo["vence"]:
            _pase_bodo = None
            return None
        return _pase_bodo["trabajador_id"]


def _consumir_pase_bodo() -> None:
    global _pase_bodo
    with _pase_lock:
        _pase_bodo = None


def registrar_verificacion_simulada(nombre_puerta: str,
                                    codigo: str | None) -> tuple[bool, str | None]:
    """Puerta de Bodo en simulación. El trabajador lo elige el operador (botón o web);
    no es reconocimiento facial. Niega si no hay trabajador, si no existe, si no tiene
    permiso para la bóveda o si la bóveda ya está ocupada.
    No ocupa la bóveda: eso lo hace la puerta 6 con tarjeta, PIN y huella."""
    with SesionLocal() as s:
        puerta = s.scalar(select(Puerta).where(Puerta.nombre == nombre_puerta))
        if puerta is None:
            return False, PUERTA_DESCONOCIDA

        t = s.scalar(select(Trabajador).where(Trabajador.codigo == codigo)) if codigo else None
        b = _boveda_unica(s)

        if not codigo:
            permitido, motivo = False, SIN_IDENTIDAD
        elif t is None:
            permitido, motivo = False, NO_REGISTRADO
        elif not t.activo or not (puede_entrar_boveda(s, t) or t.nivel_acceso >= NIVEL_ADMIN):
            permitido, motivo = False, SIN_PERMISO   # el admin pasa Bodo, pero no obtiene acceso a la bóveda
        elif b is not None and b.ocupada_por_id is not None:
            permitido, motivo = False, BOVEDA_OCUPADA
        else:
            permitido, motivo = True, None

        es_admin_pase = t is not None and t.nivel_acceso >= NIVEL_ADMIN
        _registrar_evento(s, puerta.id, t.id if t else None, "entrada", permitido, motivo)
        s.commit()
        if permitido:
            # el pase se da solo después de registrar la entrada
            _otorgar_pase_bodo(t.id, PASE_ADMIN_VIGENCIA if es_admin_pase else PASE_BODO_VIGENCIA)
        return permitido, motivo


def codigo_trabajador(trabajador_id: int) -> str | None:
    """Código de 6 dígitos del trabajador, para que la web arme la solicitud de Bodo."""
    with SesionLocal() as s:
        t = s.get(Trabajador, trabajador_id)
        return t.codigo if t else None


def estado_enrolamiento(t: Trabajador) -> str:
    """Derivado de los datos: tarjeta, huella y PIN. No se guarda aparte."""
    if not t.rfid_uid:
        return "pendiente_tarjeta"
    if t.huella_id is None:
        return "pendiente_huella"
    if not t.pin_hash:
        return "pendiente_pin"
    return "completo"


def preparar_huella(trabajador_id: int, huella_id: int) -> None:
    """Reserva un ID del sensor para este trabajador antes de enrolarlo."""
    if not 1 <= huella_id <= 127:
        raise ErrorDeNegocio("El ID de huella debe estar entre 1 y 127.")
    with SesionLocal() as s:
        t = s.get(Trabajador, trabajador_id)
        if t is None:
            raise ErrorDeNegocio("Trabajador no encontrado.")
        en_uso = s.scalar(select(Trabajador.id).where(
            (Trabajador.huella_id == huella_id) | (Trabajador.huella_id_pendiente == huella_id),
            Trabajador.id != trabajador_id))
        if en_uso is not None:
            raise ErrorDeNegocio("Ese ID de huella ya está asignado a otro trabajador.")
        t.huella_id_pendiente = huella_id
        s.commit()


def asignar_huella_enrolada(huella_id: int) -> int | None:
    """Llega ENROLADA desde el ESP32: asigna el ID al trabajador que lo esperaba."""
    with SesionLocal() as s:
        t = s.scalar(select(Trabajador).where(Trabajador.huella_id_pendiente == huella_id))
        if t is None:
            return None
        t.huella_id = huella_id
        t.huella_id_pendiente = None
        s.commit()
        return t.id


def conciliar_huellas(ids_sensor: list[int]) -> dict:
    """Compara los IDs del sensor con los de los trabajadores."""
    ids_sensor = set(ids_sensor)
    with SesionLocal() as s:
        asignados = set(s.scalars(select(Trabajador.huella_id).where(Trabajador.huella_id.is_not(None))))
    return {
        "huerfanas": sorted(ids_sensor - asignados),   # en el sensor, sin trabajador
        "faltantes": sorted(asignados - ids_sensor),   # asignadas, pero no están en el sensor
    }


# ---------- Bloque 4: administración de enrolamiento ----------
NIVEL_ADMIN = 4
NO_ES_ADMIN = "NO_ES_ADMIN"
SEPARACION_FUNCIONES = "SEPARACION_FUNCIONES"


def es_admin(uid: str) -> bool:
    """La tarjeta pertenece a un trabajador activo con nivel de administrador."""
    with SesionLocal() as s:
        t = s.scalar(select(Trabajador).where(Trabajador.rfid_uid == uid.strip().upper()))
        return t is not None and t.activo and t.nivel_acceso >= NIVEL_ADMIN


def validar_admin(uid: str, pin: str, huella_id: int,
                  nombre_puerta: str) -> tuple[bool, str | None, str | None]:
    """Confirma a un administrador en la puerta 6. No abre la puerta.
    Un administrador no puede tener acceso a la bóveda (separación de funciones)."""
    with SesionLocal() as s:
        puerta = s.scalar(select(Puerta).where(Puerta.nombre == nombre_puerta))
        if puerta is None:
            return False, PUERTA_DESCONOCIDA, None
        t = s.scalar(select(Trabajador).where(Trabajador.rfid_uid == uid.strip().upper()))
        if t is None:
            permitido, motivo = False, NO_REGISTRADO
        elif not validar_pin(t, pin):
            permitido, motivo = False, PIN_INVALIDO
        elif not validar_huella(t, huella_id):
            permitido, motivo = False, HUELLA_INVALIDA
        elif not t.activo or t.nivel_acceso < NIVEL_ADMIN:
            permitido, motivo = False, NO_ES_ADMIN
        elif puede_entrar_boveda(s, t):
            permitido, motivo = False, SEPARACION_FUNCIONES
        elif pase_bodo_trabajador() != t.id:
            permitido, motivo = False, SIN_PASE_BODO   # el admin debe haber pasado Bodo antes
        else:
            permitido, motivo = True, None
        codigo = t.codigo if (t is not None and permitido) else None
        _registrar_evento(s, puerta.id, t.id if t else None, "admin", permitido, motivo)
        s.commit()
        return permitido, motivo, codigo


# ---------- Bloque 5: enrolamiento completo en una sesión de administrador ----------
# Flujo: la web deja pendiente al trabajador (iniciar_enrolamiento). En la puerta, un administrador
# con sesión abierta pulsa A y se hace: tarjeta -> huella -> PIN. Una acción por sesión (opción A).
VIGENCIA_ENROLAMIENTO = timedelta(minutes=15)
PIN_MIN, PIN_MAX = 4, 8
SIN_ENROLAMIENTO_PENDIENTE = "SIN_ENROLAMIENTO_PENDIENTE"
TARJETA_EN_USO = "TARJETA_EN_USO"
ID_HUELLA_NO_VALIDO = "ID_HUELLA_NO_VALIDO"
ID_HUELLA_EN_USO = "ID_HUELLA_EN_USO"
TARJETA_PENDIENTE = "TARJETA_PENDIENTE"
HUELLA_PENDIENTE = "HUELLA_PENDIENTE"
PIN_NO_VALIDO = "PIN_NO_VALIDO"
ENROLAMIENTO_OK = "ENROLAMIENTO_OK"


def _aware(dt: datetime) -> datetime:
    """SQLite devuelve fechas sin zona horaria; Postgres sí. Se normaliza para comparar."""
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _es_admin_en(s, codigo: str) -> bool:
    """Administrador activo, sin acceso a la bóveda (separación de funciones)."""
    t = s.scalar(select(Trabajador).where(Trabajador.codigo == codigo))
    return t is not None and t.activo and t.nivel_acceso >= NIVEL_ADMIN and not puede_entrar_boveda(s, t)


def _pendiente_vigente(s) -> Enrolamiento | None:
    """El alta pendiente más antigua que todavía no caduca."""
    limite = ahora() - VIGENCIA_ENROLAMIENTO
    for pend in s.scalars(select(Enrolamiento).order_by(Enrolamiento.creado_en)):
        if _aware(pend.creado_en) >= limite:
            return pend
    return None


def _huella_en_uso(s, huella_id: int, trabajador_id: int) -> bool:
    return s.scalar(select(Trabajador.id).where(
        (Trabajador.huella_id == huella_id) | (Trabajador.huella_id_pendiente == huella_id),
        Trabajador.id != trabajador_id)) is not None


def _tarjeta_en_uso(s, uid: str, trabajador_id: int) -> bool:
    return s.scalar(select(Trabajador.id).where(
        Trabajador.rfid_uid == uid, Trabajador.id != trabajador_id)) is not None


def iniciar_enrolamiento(trabajador_id: int) -> None:
    """Deja pendiente el alta de un trabajador. La llamará la web (Fase 6).
    La tarjeta, la huella y el PIN se capturan después, en la puerta 6, en una sesión de administrador."""
    with SesionLocal() as s:
        t = s.get(Trabajador, trabajador_id)
        if t is None:
            raise ErrorDeNegocio("Trabajador no encontrado.")
        if not t.activo:
            raise ErrorDeNegocio("El trabajador está inactivo.")
        if estado_enrolamiento(t) == "completo":
            raise ErrorDeNegocio("El trabajador ya tiene su enrolamiento completo.")
        if t.nivel_acceso >= NIVEL_ADMIN and puede_entrar_boveda(s, t):
            raise ErrorDeNegocio("Un administrador no puede tener acceso a la bóveda.")
        pend = s.get(Enrolamiento, trabajador_id)
        if pend is None:
            s.add(Enrolamiento(trabajador_id=trabajador_id))
        else:
            pend.creado_en = ahora()   # volver a iniciarlo renueva la vigencia
        s.commit()


def paso_tarjeta_enrolamiento(codigo_admin: str, uid: str, huella_propuesta: int,
                              nombre_puerta: str) -> str:
    """Paso 1 de la sesión: asocia la tarjeta leída al trabajador pendiente y confirma el ID de huella.
    Devuelve lo que recibe el ESP32:
      ENROLAR_HUELLA:<id>:<codigo>  falta la huella; el ID queda reservado
      ENROLAR_PIN:<codigo>          la huella ya existía (reanudación); falta el PIN
      DENEGAR:<motivo>              no se cambió nada
    Las validaciones van antes de cualquier cambio, así que un rechazo no deja datos a medias."""
    uid = uid.strip().upper()
    with SesionLocal() as s:
        puerta = s.scalar(select(Puerta).where(Puerta.nombre == nombre_puerta))
        if puerta is None:
            return f"DENEGAR:{PUERTA_DESCONOCIDA}"
        if not _es_admin_en(s, codigo_admin):
            return f"DENEGAR:{NO_ES_ADMIN}"
        pend = _pendiente_vigente(s)
        if pend is None:
            return f"DENEGAR:{SIN_ENROLAMIENTO_PENDIENTE}"
        t = s.get(Trabajador, pend.trabajador_id)

        motivo, respuesta = None, ""
        if _tarjeta_en_uso(s, uid, t.id):
            motivo = TARJETA_EN_USO
        elif t.huella_id is not None:
            respuesta = f"ENROLAR_PIN:{t.codigo}"
        elif not 1 <= huella_propuesta <= 127:
            motivo = ID_HUELLA_NO_VALIDO
        elif _huella_en_uso(s, huella_propuesta, t.id):
            motivo = ID_HUELLA_EN_USO
        else:
            respuesta = f"ENROLAR_HUELLA:{huella_propuesta}:{t.codigo}"

        if motivo is not None:
            _registrar_evento(s, puerta.id, t.id, "admin", False, motivo)
            s.commit()
            return f"DENEGAR:{motivo}"

        t.rfid_uid = uid
        if respuesta.startswith("ENROLAR_HUELLA:"):
            t.huella_id_pendiente = huella_propuesta
        _registrar_evento(s, puerta.id, t.id, "admin", True, None)
        s.commit()
        return respuesta


def paso_pin_enrolamiento(codigo_admin: str, pin: str, nombre_puerta: str) -> str:
    """Último paso: el trabajador teclea su PIN. Devuelve ENROLAMIENTO_OK o DENEGAR:<motivo>.
    Al terminar, el alta pendiente se borra y el trabajador queda completo.
    El PIN no se registra en la bitácora."""
    with SesionLocal() as s:
        puerta = s.scalar(select(Puerta).where(Puerta.nombre == nombre_puerta))
        if puerta is None:
            return f"DENEGAR:{PUERTA_DESCONOCIDA}"
        if not _es_admin_en(s, codigo_admin):
            return f"DENEGAR:{NO_ES_ADMIN}"
        pend = _pendiente_vigente(s)
        if pend is None:
            return f"DENEGAR:{SIN_ENROLAMIENTO_PENDIENTE}"
        t = s.get(Trabajador, pend.trabajador_id)

        if t.rfid_uid is None:
            motivo = TARJETA_PENDIENTE
        elif t.huella_id is None:
            motivo = HUELLA_PENDIENTE
        elif not (pin.isdigit() and PIN_MIN <= len(pin) <= PIN_MAX):
            motivo = PIN_NO_VALIDO
        else:
            motivo = None

        if motivo is not None:
            _registrar_evento(s, puerta.id, t.id, "admin", False, motivo)
            s.commit()
            return f"DENEGAR:{motivo}"

        t.pin_hash = generate_password_hash(pin)
        s.delete(pend)
        _registrar_evento(s, puerta.id, t.id, "admin", True, None)
        s.commit()
        return ENROLAMIENTO_OK


# ---------- Bloque 7: datos para la web ----------

def guardar_reporte_sensor(tipo: str, datos: dict) -> None:
    """El worker guarda aquí el último CONTEO o LISTA que reportó la puerta 6."""
    with SesionLocal() as s:
        s.add(ReporteSensor(tipo=tipo, contenido=json.dumps(datos, ensure_ascii=False)))
        s.commit()


def ultimo_reporte(tipo: str) -> dict | None:
    with SesionLocal() as s:
        r = s.scalar(select(ReporteSensor).where(ReporteSensor.tipo == tipo)
                     .order_by(ReporteSensor.id.desc()).limit(1))
        if r is None:
            return None
        return {"contenido": json.loads(r.contenido), "creado_en": _aware(r.creado_en)}


def estados_enrolamiento() -> dict[int, str]:
    """Estado de cada trabajador: pendiente_tarjeta, pendiente_huella, pendiente_pin o completo."""
    with SesionLocal() as s:
        return {t.id: estado_enrolamiento(t) for t in s.scalars(select(Trabajador))}


def enrolamientos_pendientes() -> list[dict]:
    """Altas iniciadas desde la web que todavía no caducan, con su hora de vencimiento."""
    limite = ahora() - VIGENCIA_ENROLAMIENTO
    salida = []
    with SesionLocal() as s:
        for pend in s.scalars(select(Enrolamiento).order_by(Enrolamiento.creado_en)):
            creado = _aware(pend.creado_en)
            if creado < limite:
                continue
            t = s.get(Trabajador, pend.trabajador_id)
            salida.append({"codigo": t.codigo, "nombre": t.nombre, "estado": estado_enrolamiento(t),
                           "vence": (creado + VIGENCIA_ENROLAMIENTO).strftime("%d/%m %H:%M") + " UTC"})
    return salida


def ocupante_boveda() -> dict | None:
    with SesionLocal() as s:
        b = _boveda_unica(s)
        if b is None or b.ocupada_por_id is None:
            return None
        t = s.get(Trabajador, b.ocupada_por_id)
        return {"nombre": t.nombre, "codigo": t.codigo,
                "desde": _aware(b.ocupada_desde).strftime("%d/%m %H:%M") + " UTC"}


def listar_eventos_puerta(limite: int = 200) -> list[dict]:
    with SesionLocal() as s:
        filas = s.execute(
            select(EventoPuerta, Puerta.nombre, Trabajador.nombre)
            .join(Puerta, Puerta.id == EventoPuerta.puerta_id)
            .outerjoin(Trabajador, Trabajador.id == EventoPuerta.trabajador_id)
            .order_by(EventoPuerta.id.desc()).limit(limite)
        ).all()
        return [{"fecha": _aware(e.creado_en).strftime("%d/%m %H:%M:%S"), "puerta": p,
                 "trabajador": n or "—", "tipo": e.tipo, "resultado": e.resultado,
                 "motivo": e.motivo or ""} for e, p, n in filas]
