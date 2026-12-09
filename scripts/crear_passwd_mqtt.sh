#!/usr/bin/env bash
# Crea mosquitto/config/passwd con el usuario MQTT usando mosquitto_passwd
# dentro de la imagen de Mosquitto (no hace falta instalarlo en tu máquina).
# Uso (desde la carpeta IoTBancario):   bash scripts/crear_passwd_mqtt.sh
set -euo pipefail

USUARIO="${MQTT_USER:?Define MQTT_USER en tu .env o en la terminal}"
DESTINO="mosquitto/config/passwd"

mkdir -p mosquitto/config
# -c crea el archivo de nuevo; te pedirá la contraseña dos veces.
docker run --rm -it \
  -v "$(pwd)/mosquitto/config:/mosquitto/config" \
  eclipse-mosquitto:2 \
  mosquitto_passwd -c /mosquitto/config/passwd "$USUARIO"

echo "Listo: $DESTINO creado para el usuario $USUARIO."
