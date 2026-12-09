#!/usr/bin/env bash
# Crea mosquitto/config/passwd con dos usuarios:
#   - dispositivos (ESP32 de las puertas): DEVICE_USER, por defecto banco_BBVA.
#     Usa la MISMA contraseña que ya tienen los firmwares, así no hay que reflashear.
#   - servidor (api y worker): MQTT_USER de tu .env (por ejemplo: servidor).
# Uso (desde la carpeta IoTBancario):   bash scripts/crear_usuarios_mqtt.sh
set -euo pipefail

DEVICE_USER="${DEVICE_USER:-banco_BBVA}"
SERVER_USER="${MQTT_USER:?Define MQTT_USER en tu .env (usuario del servidor, distinto de $DEVICE_USER)}"
[ "$SERVER_USER" != "$DEVICE_USER" ] || { echo "MQTT_USER debe ser distinto de $DEVICE_USER"; exit 1; }

mkdir -p mosquitto/config
# -c crea el archivo; te pedirá la contraseña de los dispositivos dos veces
docker run --rm -it -v "$(pwd)/mosquitto/config:/mosquitto/config" eclipse-mosquitto:2 \
  mosquitto_passwd -c /mosquitto/config/passwd "$DEVICE_USER"
# Sin -c agrega el segundo usuario al mismo archivo
docker run --rm -it -v "$(pwd)/mosquitto/config:/mosquitto/config" eclipse-mosquitto:2 \
  mosquitto_passwd /mosquitto/config/passwd "$SERVER_USER"
docker run --rm --user 0 -v "$(pwd)/mosquitto/config:/mosquitto/config" eclipse-mosquitto:2 \
  chmod 644 /mosquitto/config/passwd

echo "Listo: usuarios $DEVICE_USER (dispositivos) y $SERVER_USER (servidor) en mosquitto/config/passwd."
