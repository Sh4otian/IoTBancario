"""Worker MQTT: atiende las solicitudes de las puertas y registra sus salidas.

Corre como proceso aparte (servicio `worker` en docker-compose), no dentro de gunicorn,
para que solo exista una suscripción y cada solicitud se responda una vez.
"""
import json
import logging
import os
import re
import time

import paho.mqtt.client as mqtt

from core.acceso import (asignar_huella_enrolada, conciliar_huellas, emitir_token_admin, es_admin,
                         guardar_reporte_sensor, paso_pin_enrolamiento, paso_tarjeta_enrolamiento,
                         registrar_salida, registrar_verificacion_simulada, token_admin_valido,
                         validar_acceso_boveda, validar_acceso_puerta, validar_admin)

TOPIC_SOLICITUD = "boveda/puerta/solicitud"   # ESP32 -> servidor
TOPIC_EVENTO = "boveda/puerta/evento"         # ESP32 -> servidor (salidas)
NOMBRE_VALIDO = re.compile(r"^[a-z0-9_]{1,40}$")

EVENTOS_ADMIN = {"ENROLADA", "ERROR_ENROLAR", "CONTEO", "ERROR_CONTAR", "LISTA",
                 "BORRADA", "ERROR_BORRAR", "ERROR_COMANDO", "OCUPADO",
                 "SESION_INICIO", "SESION_FIN", "NO_AUTORIZADO", "ERROR_ENROLAMIENTO"}

log = logging.getLogger("worker")


def _entero(valor) -> int:
    try:
        return int(valor)
    except (TypeError, ValueError):
        return 0


def topic_comando(puerta: str) -> str:
    return f"puertas/{puerta}/comando"


def procesar(topic: str, payload: bytes) -> tuple[str, str] | None:
    """Decide qué responder. Devuelve (topic_respuesta, texto) o None si no hay respuesta."""
    try:
        datos = json.loads(payload)
    except (ValueError, UnicodeDecodeError):
        log.warning("Mensaje no JSON en %s", topic)
        return None

    if not isinstance(datos, dict):
        log.warning("Mensaje con formato inesperado en %s", topic)
        return None
    puerta = datos.get("puerta")
    if not isinstance(puerta, str) or not NOMBRE_VALIDO.match(puerta):
        log.warning("Nombre de puerta inválido en %s", topic)
        return None
    codigo = str(datos.get("id", ""))
    evento = datos.get("evento")

    if topic == TOPIC_SOLICITUD and evento == "SOLICITUD_ENTRADA":
        try:
            ok, motivo = validar_acceso_puerta(codigo, str(datos.get("pin", "")), puerta, "entrada")
        except Exception:
            log.exception("Error al validar acceso de %s", puerta)
            return topic_comando(puerta), "DENEGAR:ERROR_SERVIDOR"
        # Nunca se registra el PIN en el log.
        log.info("Solicitud %s en %s: %s", codigo, puerta, "permitido" if ok else motivo)
        return topic_comando(puerta), f"ABRIR:{codigo}" if ok else f"DENEGAR:{motivo}"

    if topic == TOPIC_SOLICITUD and evento == "SOLICITUD_BOVEDA" and es_admin(str(datos.get("uid", ""))):
        try:
            ok, motivo, codigo_ok = validar_admin(
                str(datos.get("uid", "")), str(datos.get("pin", "")),
                _entero(datos.get("huella_id")), puerta)
        except Exception:
            log.exception("Error al validar administrador en %s", puerta)
            return topic_comando(puerta), "DENEGAR:ERROR_SERVIDOR"
        log.info("Administrador en %s: %s", puerta, "confirmado" if ok else motivo)
        if not ok:
            return topic_comando(puerta), f"DENEGAR:{motivo}"
        return topic_comando(puerta), f"ADMIN_OK:{codigo_ok}:{emitir_token_admin(codigo_ok)}"

    if topic == TOPIC_SOLICITUD and evento == "SOLICITUD_BOVEDA":
        try:
            ok, motivo, codigo_ok = validar_acceso_boveda(
                str(datos.get("uid", "")), str(datos.get("pin", "")),
                _entero(datos.get("huella_id")), puerta)
        except Exception:
            log.exception("Error al validar acceso a bóveda por %s", puerta)
            return topic_comando(puerta), "DENEGAR:ERROR_SERVIDOR"
        log.info("Acceso a bóveda por %s: %s", puerta, "permitido" if ok else motivo)
        return topic_comando(puerta), f"ABRIR:{codigo_ok}" if ok else f"DENEGAR:{motivo}"

    if topic == TOPIC_SOLICITUD and evento == "VERIFICACION_SIMULADA":
        try:
            ok, motivo = registrar_verificacion_simulada(puerta, codigo or None)
        except Exception:
            log.exception("Error en entrada simulada de %s", puerta)
            return topic_comando(puerta), "DENEGAR:ERROR_SERVIDOR"
        log.info("Entrada simulada en %s por %s: %s", puerta, codigo or "sin trabajador",
                 "permitido" if ok else motivo)
        return topic_comando(puerta), f"ABRIR:{codigo}" if ok else f"DENEGAR:{motivo}"

    if topic == TOPIC_SOLICITUD and evento == "SOLICITUD_ENROLAMIENTO":
        if not token_admin_valido(str(datos.get("admin", "")), str(datos.get("token", ""))):
            return topic_comando(puerta), "DENEGAR:TOKEN_ADMIN_INVALIDO"
        try:
            respuesta = paso_tarjeta_enrolamiento(str(datos.get("admin", "")), str(datos.get("uid", "")),
                                                  _entero(datos.get("huella_id")), puerta)
        except Exception:
            log.exception("Error en enrolamiento (tarjeta) en %s", puerta)
            return topic_comando(puerta), "DENEGAR:ERROR_SERVIDOR"
        log.info("Enrolamiento (tarjeta) en %s: %s", puerta, respuesta)
        return topic_comando(puerta), respuesta

    if topic == TOPIC_EVENTO and evento == "PIN_ENROLADO":
        if not token_admin_valido(str(datos.get("admin", "")), str(datos.get("token", ""))):
            return topic_comando(puerta), "DENEGAR:TOKEN_ADMIN_INVALIDO"
        try:
            respuesta = paso_pin_enrolamiento(str(datos.get("admin", "")), str(datos.get("pin", "")), puerta)
        except Exception:
            log.exception("Error en enrolamiento (PIN) en %s", puerta)
            return topic_comando(puerta), "DENEGAR:ERROR_SERVIDOR"
        log.info("Enrolamiento (PIN) en %s: %s", puerta, respuesta)   # el PIN nunca se registra
        return topic_comando(puerta), respuesta

    if topic == TOPIC_EVENTO and evento == "ENROLADA":
        trabajador_id = asignar_huella_enrolada(_entero(datos.get("huella_id")))
        if trabajador_id is None:
            log.warning("Huella %s enrolada sin trabajador esperando ese ID", datos.get("huella_id"))
        else:
            log.info("Huella %s asignada al trabajador %s", datos.get("huella_id"), trabajador_id)
        return None

    if topic == TOPIC_EVENTO and evento == "LISTA":
        ids = [_entero(x) for x in datos.get("ids", [])]
        reporte = conciliar_huellas(ids)
        guardar_reporte_sensor("LISTA", {"ids": sorted(ids), **reporte})   # lo muestra la web
        if reporte["huerfanas"] or reporte["faltantes"]:
            log.warning("Conciliación de huellas: %s", reporte)
        else:
            log.info("Conciliación de huellas: sin diferencias")
        return None

    if topic == TOPIC_EVENTO and evento == "SALIDA":
        try:
            registrar_salida(codigo, puerta)
            log.info("Salida de %s por %s", codigo, puerta)
        except Exception:
            log.exception("Error al registrar salida en %s", puerta)
        return None

    if topic == TOPIC_EVENTO and evento == "CONTEO":
        guardar_reporte_sensor("CONTEO", {"total": _entero(datos.get("total"))})   # lo muestra la web
        log.info("Administración CONTEO en %s: %s", puerta, json.dumps(datos, ensure_ascii=False))
        return None

    if topic == TOPIC_EVENTO and evento in EVENTOS_ADMIN:
        # Respuestas de administración de huellas (bloque 1). Se registran en el log;
        # la asignación a trabajadores la hará el bloque 2.
        log.info("Administración %s en %s: %s", evento, puerta, json.dumps(datos, ensure_ascii=False))
        return None

    log.warning("Evento no reconocido '%s' en %s", evento, topic)
    return None


def al_conectar(client, userdata, flags, reason_code, properties):
    if reason_code.is_failure:
        log.error("No se pudo conectar al broker: %s", reason_code)
        return
    client.subscribe([(TOPIC_SOLICITUD, 1), (TOPIC_EVENTO, 1)])
    log.info("Conectado al broker y escuchando solicitudes y salidas.")


def al_mensaje(client, userdata, msg):
    respuesta = procesar(msg.topic, msg.payload)
    if respuesta:
        topic, texto = respuesta
        client.publish(topic, texto, qos=1)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    cliente = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="banco-worker")
    cliente.username_pw_set(os.environ["MQTT_USER"], os.environ["MQTT_PASSWORD"])
    if os.environ.get("MQTT_TLS") == "1":   # conexión cifrada al broker (puerto 8883)
        cliente.tls_set(ca_certs=os.environ.get("MQTT_CA_CERT", "/app/certs/ca.crt"))
    cliente.on_connect = al_conectar
    cliente.on_message = al_mensaje
    cliente.reconnect_delay_set(min_delay=1, max_delay=30)

    host = os.environ.get("MQTT_HOST", "mosquitto")
    puerto = int(os.environ.get("MQTT_PORT", 1883))
    while True:  # reintenta si el broker aún no está listo al arrancar
        try:
            cliente.connect(host, puerto)
            break
        except OSError as e:
            log.warning("Broker no disponible (%s). Reintentando en 3 s...", e)
            time.sleep(3)
    cliente.loop_forever()


if __name__ == "__main__":
    main()
