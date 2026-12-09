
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
