
# Manual de configuración y administración del sistema

## 1. Configuración inicial de MQTT

Antes de iniciar los servicios, es necesario configurar las credenciales de MQTT.

### 1.1 Cargar variables de entorno

```bash
set -a
source .env
set +a
```

Variables necesarias:
- `MQTT_USER`
- `MQTT_PASSWORD`

### 1.2 Generar archivo de contraseñas

```bash
bash scripts/crear_passwd_mqtt.sh
```

**Importante:** Introducir exactamente la contraseña configurada en `MQTT_PASSWORD`. El script solicitará ingresarla dos veces.

### 1.3 Configurar permisos

```bash
docker run --rm \
  -v "$(pwd)/mosquitto/config:/mosquitto/config" \
  eclipse-mosquitto:2 \
  chmod 644 /mosquitto/config/passwd
```

Verificar el archivo:

```bash
ls -l mosquitto/config/passwd
```

### 1.4 Reiniciar servicios

```bash
docker compose restart mosquitto

docker compose up -d --force-recreate worker api

docker compose logs -f worker
```

---

## 2. Creación de usuarios

### 2.1 Crear usuario web

```bash
docker compose exec api python -m scripts.crear_usuario_web USUARIO
```

Reemplazar `USUARIO` por el nombre correspondiente.

---

## 3. Ejecución de pruebas

Ejecutar las pruebas de la fase 6:

```bash
docker compose exec -T api python - < entrega/prueba_fase6_docker.py
```

---

## 4. Configuración del usuario administrador

### 4.1 Asignar credenciales de acceso

```bash
docker compose exec -T api python - <<'EOF'
from core.acceso import (
    establecer_pin,
    establecer_rfid,
    establecer_huella
)

usuario_id = 1

establecer_pin(usuario_id, "1234")
establecer_rfid(usuario_id, "64C984E2")
establecer_huella(usuario_id, 1)

print("Credenciales asignadas correctamente")
EOF
```

**Nota:** Verificar que el identificador del usuario sea correcto.

### 4.2 Asignar nivel de administrador

```bash
docker compose exec -T api python - <<'EOF'
from core.servicios import listar_trabajadores
from core.db import SesionLocal
import core.modelos as m

t = next(
    x for x in listar_trabajadores()
    if x['codigo'] == '342151'
)

with SesionLocal() as s:
    s.get(m.Trabajador, t['id']).nivel_acceso = 4
    s.commit()

print('nivel 4 asignado')
EOF
```

---

## 5. Sincronización de credenciales MQTT

Cuando sea necesario regenerar el archivo de contraseñas:

### Paso 1. Cargar variables

```bash
set -a
. ./.env
set +a
```

### Paso 2. Regenerar contraseña

```bash
bash scripts/crear_passwd_mqtt.sh
```

Introducir dos veces el valor de `MQTT_PASSWORD`.

### Paso 3. Reiniciar Mosquitto

```bash
docker compose restart mosquitto
```

---

## 6. Comandos administrativos MQTT

### 6.1 Enviar comandos a las puertas

```bash
docker compose exec mosquitto mosquitto_pub \
  -h localhost \
  -u "$MQTT_USER" \
  -P "$MQTT_PASSWORD" \
  -t puertas/puerta6/comando \
  -m BORRAR:2
```

Comandos disponibles:

| Comando | Descripción |
|---|---|
| `CONTAR` | Consultar cantidad de registros. |
| `LISTAR` | Consultar registros disponibles. |
| `BORRAR:2` | Eliminar el registro identificado con el número 2. |

### 6.2 Monitorear eventos de las puertas

```bash
docker compose exec mosquitto mosquitto_sub \
  -h localhost \
  -u "$MQTT_USER" \
  -P "$MQTT_PASSWORD" \
  -t 'boveda/puerta/evento' \
  -v
```

Permite visualizar los eventos publicados por las puertas en MQTT.

---

## 7. Comandos útiles de Docker Compose

| Comando | Descripción |
|---|---|
| `docker compose up -d` | Iniciar los servicios. |
| `docker compose down` | Detener y eliminar contenedores. |
| `docker compose ps` | Consultar estado de servicios. |
| `docker compose restart mosquitto` | Reiniciar MQTT. |
| `docker compose logs -f api` | Consultar logs de API. |
| `docker compose logs -f worker` | Consultar logs de Worker. |
| `docker compose logs -f mosquitto` | Consultar logs de Mosquitto. |

---

## 8. Orden recomendado de ejecución

1. Configurar las variables de entorno en `.env`.
2. Generar el archivo de contraseñas MQTT.
3. Configurar los permisos del archivo `passwd`.
4. Reiniciar Mosquitto.
5. Recrear los contenedores `api` y `worker`.
6. Crear los usuarios web.
7. Asignar credenciales al administrador.
8. Asignar el nivel de acceso correspondiente.
9. Verificar el funcionamiento de las puertas mediante MQTT.



# Configuración de certificados y despliegue del sistema

## 1. Generación de certificados TLS

Para habilitar la comunicación segura mediante MQTT, es necesario generar los certificados correspondientes.

Ejecutar el siguiente comando, reemplazando la dirección IP por la dirección del servidor:

```bash
bash scripts/crear_certificados.sh 10.100.79.13
```

Este script genera los certificados necesarios para establecer conexiones seguras entre los dispositivos y el servidor MQTT.

**Importante:** Utilizar la dirección IP correcta del servidor donde se ejecuta Mosquitto.

---

## 2. Configuración de variables de entorno

Cargar las variables definidas en el archivo `.env`:

```bash
set -a
source .env
set +a
```

Este procedimiento permite exportar las variables de entorno necesarias para ejecutar los siguientes scripts.

---

## 3. Creación de usuarios MQTT

Ejecutar el script encargado de generar los usuarios y credenciales MQTT:

```bash
bash scripts/crear_usuarios_mqtt.sh
```

Este proceso configura los usuarios que utilizarán los dispositivos y servicios para autenticarse en el broker Mosquitto.

---

## 4. Construcción e inicio de los servicios Docker

Construir las imágenes e iniciar los servicios definidos en `docker-compose.yml`:

```bash
docker compose up -d --build
```

Reiniciar el servicio Mosquitto para aplicar la configuración:

```bash
docker compose restart mosquitto
```

Recrear los contenedores de API y Worker:

```bash
docker compose up -d --force-recreate api worker
```

---

## 5. Creación de usuario web

Para registrar un usuario dentro del sistema, ejecutar:

```bash
docker compose exec api python -m scripts.crear_usuario_web Shaotian
```

Reemplazar `Shaotian` por el nombre del usuario que se desea registrar.

---

## 6. Generación del archivo de certificado para dispositivos

Para integrar el certificado de la autoridad certificadora (CA) dentro del firmware del dispositivo, ejecutar:

```bash
printf 'const char CA_CERT[] = R"EOF(\n%s\n)EOF";\n' \
"$(cat certs/ca.crt)" > ca_cert.h
```

Este comando realiza las siguientes operaciones:

1. Lee el certificado `ca.crt` generado anteriormente.
2. Convierte su contenido en una cadena de texto compatible con C++.
3. Genera el archivo `ca_cert.h`.
4. Define el certificado como una constante llamada `CA_CERT`.

El archivo generado puede incluirse en el código fuente del firmware para que el dispositivo pueda validar el certificado del servidor MQTT.

Ejemplo de inclusión en C++:

```cpp
#include "ca_cert.h"
```

---

## 7. Orden de ejecución

Para realizar la configuración completa del entorno, seguir este orden:

1. Generar los certificados TLS.
2. Cargar las variables de entorno del archivo `.env`.
3. Crear los usuarios MQTT.
4. Construir e iniciar los servicios Docker.
5. Reiniciar Mosquitto.
6. Recrear los contenedores API y Worker.
7. Crear los usuarios web.
8. Generar el archivo `ca_cert.h` para los dispositivos.

---

## 8. Consideraciones importantes

- Verificar que la IP utilizada para generar los certificados corresponda al servidor MQTT.
- Mantener protegida la clave privada de la autoridad certificadora (CA).
- No subir claves privadas ni credenciales al repositorio.
- El archivo `ca_cert.h` contiene el certificado público de la CA, no debe confundirse con una clave privada.
- Si se modifica o renueva la CA, actualizar el certificado integrado en los dispositivos.
- Verificar que los servicios Docker estén funcionando correctamente antes de conectar los dispositivos.
