import json
import logging
import os

import paho.mqtt.client as mqtt

log = logging.getLogger(__name__)
_client = None


def _get_client():
    global _client
    if _client is None:
        cliente = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id="banco-api",
        )
        cliente.username_pw_set(os.environ["MQTT_USER"], os.environ["MQTT_PASSWORD"])
        if os.environ.get("MQTT_TLS") == "1":   # conexión cifrada al broker (puerto 8883)
            cliente.tls_set(ca_certs=os.environ.get("MQTT_CA_CERT", "/app/certs/ca.crt"))
        # Si connect() falla, la excepción sale sin guardar _client,
        # así el siguiente publicar() vuelve a intentar la conexión.
        cliente.connect(os.environ.get("MQTT_HOST", "localhost"),
                        int(os.environ.get("MQTT_PORT", 1883)))
        cliente.loop_start()  # paho reconecta solo si el broker se reinicia
        _client = cliente
    return _client


def publicar(topic: str, payload: dict) -> None:
    """Publica un mensaje JSON. Si el broker falla, solo registra el error."""
    try:
        _get_client().publish(topic, json.dumps(payload, default=str), qos=1)
    except Exception:
        log.exception("No se pudo publicar en MQTT el tópico %s", topic)