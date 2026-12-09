#!/usr/bin/env bash
# Crea la autoridad (CA) y el certificado del servidor para MQTT (8883) y la web (HTTPS).
# Uso (desde la carpeta IoTBancario):   bash scripts/crear_certificados.sh [IP_DEL_SERVIDOR]
#   - certs/        -> ca.crt, server.crt, server.key (se montan en los contenedores)
#   - certs_ca/     -> ca.key (la llave de la CA NO se monta en ningún contenedor)
# El certificado solo es válido para los nombres/IPs listados. Un navegador mostrará
# advertencia porque la CA no es pública: es normal en una demo.
set -euo pipefail

IP="${1:-10.100.79.13}"
mkdir -p certs certs_ca

# CA propia
openssl req -x509 -newkey rsa:2048 -nodes -days 825 \
  -keyout certs_ca/ca.key -out certs/ca.crt -subj "/CN=IoTBancario CA" 2>/dev/null

# Certificado del servidor, con los nombres por los que se conectan los contenedores y el navegador
openssl req -newkey rsa:2048 -nodes -keyout certs/server.key -out certs_ca/server.csr \
  -subj "/CN=mosquitto" 2>/dev/null
cat > certs_ca/san.ext <<EXT
subjectAltName = DNS:mosquitto, DNS:api, DNS:localhost, IP:127.0.0.1, IP:${IP}
extendedKeyUsage = serverAuth
EXT
openssl x509 -req -in certs_ca/server.csr -CA certs/ca.crt -CAkey certs_ca/ca.key -CAcreateserial \
  -out certs/server.crt -days 825 -extfile certs_ca/san.ext 2>/dev/null
rm -f certs_ca/server.csr certs_ca/san.ext

# Mosquitto corre como usuario 1883 y necesita leer la llave; nadie más debe poder leerla
docker run --rm --user 0 -v "$(pwd)/certs:/c" eclipse-mosquitto:2 \
  sh -c "chown 1883:1883 /c/server.key && chmod 400 /c/server.key"
chmod 600 certs_ca/ca.key

echo "Listo: certs/ (ca.crt, server.crt, server.key) y certs_ca/ca.key creados para ${IP}."
