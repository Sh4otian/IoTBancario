#include <WiFi.h>
#include <PubSubClient.h>
#include <WiFiClientSecure.h>
#include <time.h>
#include "secrets.h"
#include "ca_cert.h"
#include <Keypad.h>
#include <ESP32Servo.h>
#include <Preferences.h>

// --- CONFIGURACIÓN DE RED Y MQTT ---
const char* ssid = SECRET_WIFI_SSID;
const char* password = SECRET_WIFI_PASSWORD;
const char* mqtt_server = SECRET_MQTT_SERVER;
const int MQTT_PUERTO = 8883;   // TLS
const char* mqtt_client_id = "ESP32_Puerta_Boveda";
// Usuario y contraseña MQTT (los mismos que MQTT_USER / MQTT_PASSWORD de .env)
const char* mqtt_user     = SECRET_MQTT_USER;
const char* mqtt_password = SECRET_MQTT_PASSWORD;

const char* NOMBRE_PUERTA  = "puerta2";  // debe coincidir con la tabla puertas
const char* TOPIC_SOLICITUD = "boveda/puerta/solicitud"; // ESP32 -> Servidor
const char* TOPIC_EVENTO    = "boveda/puerta/evento";    // ESP32 -> Servidor (salidas / alertas)
const char* TOPIC_COMANDO   = "puertas/puerta2/comando"; // Servidor -> ESP32

// --- TECLADO MATRICIAL 4x4 ---
const byte ROWS = 4;
const byte COLS = 4;
char keys[ROWS][COLS] = {
  {'1','2','3','A'},
  {'4','5','6','B'},
  {'7','8','9','C'},
  {'*','0','#','D'}
};
byte rowPins[ROWS] = {23, 22, 21, 19};
byte colPins[COLS] = {18, 4, 16, 17};
Keypad keypad = Keypad(makeKeymap(keys), rowPins, colPins, ROWS, COLS);

// --- ACTUADOR Y SENSOR ULTRASÓNICO ---
Servo puertaServo;
const int servoPin = 13;
const int trigPin  = 25;
const int echoPin  = 26;
// Botón de salida desde dentro. GPIO 34 es solo entrada: necesita pull-up externo de 10 kΩ. Pulsado = LOW.
const int botonSalidaPin = 34;

// --- COLA FREERTOS PARA MENSAJES MQTT ---
struct MensajeMQTT {
  char topic[40];
  char payload[150];
};
QueueHandle_t colaMensajes;

WiFiClientSecure espClient;
PubSubClient client(espClient);

// --- FLUJO DE CAPTURA: 1) ID -> 2) PIN -> 3) ESPERA RESPUESTA SERVIDOR ---
enum PasoCaptura { CAPTURANDO_ID, CAPTURANDO_PIN, ESPERANDO_VALIDACION };
PasoCaptura pasoCaptura = CAPTURANDO_ID;

String bufferEntrada = "";
String idActual = "";
String pinActual = "";
String ultimoIdDentro = "";
bool estaOcupado = false;

// Memoria no volátil: la ocupación sobrevive a un reinicio o corte de energía
Preferences memoria;
void guardarOcupacion(bool ocupado, const String &id) {
  memoria.putBool("ocupado", ocupado);
  memoria.putString("id", id);
}
// Presencia: el ultrasonido debe ver a alguien a menos de 25 cm en tres lecturas seguidas
// (una lectura cada 100 ms, unos 300 ms). El botón de salida no necesita confirmación.
const int LECTURAS_PRESENCIA = 3;
int lecturasPresencia = 0;

enum EstadoPuerta { CERRADA, ABIERTA_ENTRADA, OCUPADO, ABIERTA_SALIDA };
EstadoPuerta estadoActual = CERRADA;

unsigned long tiempoAccion = 0;
unsigned long tiempoSolicitud = 0;
const unsigned long tiempoAperturaMs = 5000;
const unsigned long timeoutServidorMs = 5000;

long medirDistanciaCM() {
  digitalWrite(trigPin, LOW);
  delayMicroseconds(2);
  digitalWrite(trigPin, HIGH);
  delayMicroseconds(10);
  digitalWrite(trigPin, LOW);

  long duracion = pulseIn(echoPin, HIGH, 20000);
  long distancia = duracion * 0.034 / 2;
  if (distancia == 0 || distancia > 400) return 400;
  return distancia;
}

void limpiarCaptura() {
  bufferEntrada = "";
  idActual = "";
  pinActual = "";
  pasoCaptura = CAPTURANDO_ID;
}

void encolarSolicitudAcceso(const String& id, const String& pin) {
  MensajeMQTT msg;
  snprintf(msg.topic, sizeof(msg.topic), "%s", TOPIC_SOLICITUD);
  snprintf(
    msg.payload,
    sizeof(msg.payload),
    "{\"evento\":\"SOLICITUD_ENTRADA\",\"id\":\"%s\",\"pin\":\"%s\",\"puerta\":\"%s\"}",
    id.c_str(),
    pin.c_str(),
    NOMBRE_PUERTA
  );
  xQueueSend(colaMensajes, &msg, portMAX_DELAY);
}

void encolarEventoSalida(const String& id) {
  MensajeMQTT msg;
  snprintf(msg.topic, sizeof(msg.topic), "%s", TOPIC_EVENTO);
  snprintf(
    msg.payload,
    sizeof(msg.payload),
    "{\"evento\":\"SALIDA\",\"id\":\"%s\",\"puerta\":\"%s\"}",
    id.c_str(),
    NOMBRE_PUERTA
  );
  xQueueSend(colaMensajes, &msg, portMAX_DELAY);
}

// Comandos esperados desde el servidor:
// - "ABRIR:101"            -> Usuario registrado y PIN válido
// - "DENEGAR:NO_REGISTRADO"  -> El ID no existe en la base de datos
// - "DENEGAR:PIN_INVALIDO"   -> El ID existe pero el PIN no coincide
// - "DENEGAR:SIN_PERMISO"    -> Registrado, pero sin acceso a esta puerta
void callbackMQTT(char* topic, byte* payload, unsigned int length) {
  String cmd = "";
  for (unsigned int i = 0; i < length; i++) {
    cmd += (char)payload[i];
  }
  cmd.trim();

  if (String(topic) == TOPIC_COMANDO && pasoCaptura == ESPERANDO_VALIDACION) {
    if (cmd.startsWith("ABRIR:")) {
      if (!estaOcupado && estadoActual == CERRADA) {
        ultimoIdDentro = cmd.substring(6);
        Serial.println("\n[AUTORIZADO] Persona registrada. Abriendo puerta...");
        puertaServo.write(90);
        tiempoAccion = millis();
        estadoActual = ABIERTA_ENTRADA;
      } else {
        Serial.println("\n[BLOQUEADO] No se puede abrir, ya hay alguien adentro.");
      }
      limpiarCaptura();
    } else if (cmd.startsWith("DENEGAR:")) {
      String motivo = cmd.substring(8);
      Serial.print("\n[ACCESO DENEGADO] Motivo: ");
      Serial.println(motivo);
      limpiarCaptura();
    }
  }
}

void TareaPuerta(void *parameter) {
  for (;;) {
    unsigned long ahora = millis();

    switch (estadoActual) {
      case CERRADA: {
        // Si el servidor no responde a tiempo, volvemos a pedir ID
        if (pasoCaptura == ESPERANDO_VALIDACION && (ahora - tiempoSolicitud >= timeoutServidorMs)) {
          Serial.println("\n[TIMEOUT] El servidor no respondio. Intenta de nuevo.");
          limpiarCaptura();
        }

        char tecla = keypad.getKey();
        if (tecla && pasoCaptura != ESPERANDO_VALIDACION) {
          if (tecla == '*') {
            limpiarCaptura();
            Serial.println("\n[LIMPIADO] Ingresa tu ID y presiona #:");
          } else if (tecla == '#') {
            if (pasoCaptura == CAPTURANDO_ID) {
              if (bufferEntrada.length() > 0) {
                idActual = bufferEntrada;
                bufferEntrada = "";
                pasoCaptura = CAPTURANDO_PIN;
                Serial.print("\nID [");
                Serial.print(idActual);
                Serial.println("] guardado. Ahora ingresa tu PIN y presiona #:");
              } else {
                Serial.println("\n[AVISO] Primero escribe tu ID.");
              }
            } else if (pasoCaptura == CAPTURANDO_PIN) {
              if (bufferEntrada.length() >= 4) {
                pinActual = bufferEntrada;
                bufferEntrada = "";
                pasoCaptura = ESPERANDO_VALIDACION;
                tiempoSolicitud = ahora;

                if (estaOcupado) {
                  Serial.println("\n[AVISO] Puerta ocupada. Validando / registrando intento...");
                } else {
                  Serial.println("\n[ENVIANDO] Consultando registro en el servidor...");
                }
                encolarSolicitudAcceso(idActual, pinActual);
              } else {
                Serial.println("\n[AVISO] Ingresa un PIN de al menos 4 digitos.");
              }
            }
          } else {
            if (bufferEntrada.length() < 10) {
              bufferEntrada += tecla;
              if (pasoCaptura == CAPTURANDO_ID) {
                Serial.print(tecla);
              } else {
                Serial.print("*");
              }
            }
          }
        }
        break;
      }

      case ABIERTA_ENTRADA: {
        if (ahora - tiempoAccion >= tiempoAperturaMs) {
          Serial.println("[PUERTA] Cerrando. Sistema ocupado hasta que salga.");
          puertaServo.write(0);
          estaOcupado = true;
          estadoActual = OCUPADO;
          guardarOcupacion(true, ultimoIdDentro);
        }
        break;
      }

      case OCUPADO: {
        bool botonSalida = digitalRead(botonSalidaPin) == LOW;
        long dist = medirDistanciaCM();
        Serial.printf("[DEBUG] dist=%ld cm, boton_raw=%d, lecturas=%d\n", dist, digitalRead(botonSalidaPin), lecturasPresencia);
        if (dist > 0 && dist < 8) {
          lecturasPresencia++;
        } else {
          lecturasPresencia = 0;
        }
        if (botonSalida || lecturasPresencia >= LECTURAS_PRESENCIA) {
          lecturasPresencia = 0;
          Serial.println("\n[SALIDA] Salida confirmada. Abriendo puerta...");
          puertaServo.write(90);
          tiempoAccion = ahora;
          estadoActual = ABIERTA_SALIDA;
          guardarOcupacion(false, "");   // ya no está nadie dentro, aunque se reinicie ahora
          encolarEventoSalida(ultimoIdDentro);
        }
        vTaskDelay(100 / portTICK_PERIOD_MS);
        break;
      }

      case ABIERTA_SALIDA: {
        if (ahora - tiempoAccion >= tiempoAperturaMs) {
          Serial.println("[PUERTA] Cerrando tras salida. Puerta LIBRE.");
          puertaServo.write(0);
          estaOcupado = false;
          ultimoIdDentro = "";
          estadoActual = CERRADA;
          Serial.println("Ingresa tu ID y presiona #:");
          vTaskDelay(1500 / portTICK_PERIOD_MS);
        }
        break;
      }
    }

    vTaskDelay(20 / portTICK_PERIOD_MS);
  }
}

// TLS valida la fecha del certificado; el ESP32 arranca en 1970, así que sincroniza con NTP.
bool horaSincronizada = false;
void sincronizarHora() {
  configTime(0, 0, "pool.ntp.org");   // cambiar por un servidor NTP de tu red si no hay internet
  time_t t = 0;
  for (int i = 0; i < 60 && t < 1700000000; i++) { delay(500); time(&t); }
  horaSincronizada = t >= 1700000000;
  Serial.println(horaSincronizada ? "[HORA] sincronizada" : "[HORA] sin sincronizar");
}

void TareaRedMQTT(void *parameter) {
  WiFi.begin(ssid, password);
  espClient.setCACert(CA_CERT);
  client.setServer(mqtt_server, MQTT_PUERTO);
  client.setCallback(callbackMQTT);

  MensajeMQTT msgRecibido;

  for (;;) {
    if (WiFi.status() != WL_CONNECTED) {
      vTaskDelay(1000 / portTICK_PERIOD_MS);
      continue;
    }
    if (!horaSincronizada) {
      sincronizarHora();
      if (!horaSincronizada) continue;
    }

    if (!client.connected()) {
      if (client.connect(mqtt_client_id, mqtt_user, mqtt_password)) {
        client.subscribe(TOPIC_COMANDO);
        Serial.println("[MQTT] Conectado y escuchando comandos.");
      }
    }
    client.loop();

    if (xQueueReceive(colaMensajes, &msgRecibido, 0) == pdTRUE) {
      if (client.publish(msgRecibido.topic, msgRecibido.payload)) {
        Serial.println("[EXITO] MQTT enviado.");   // no se imprime el payload: contiene el PIN
      } else {
        Serial.println("[ERROR] Fallo envio MQTT.");
      }
    }

    vTaskDelay(50 / portTICK_PERIOD_MS);
  }
}

void setup() {
  Serial.begin(115200);

  puertaServo.attach(servoPin, 500, 2400);
  puertaServo.write(0);

  pinMode(trigPin, OUTPUT);
  pinMode(echoPin, INPUT);
  pinMode(botonSalidaPin, INPUT);   // GPIO 34: sin pull-up interno, usa resistencia externa

  // Si el ESP32 se reinició con alguien dentro, la puerta sigue ocupada
  /*
  memoria.begin("puerta2", false);
  if (memoria.getBool("ocupado", false)) {
    estaOcupado = true;
    ultimoIdDentro = memoria.getString("id", "");
    estadoActual = OCUPADO;
    Serial.println("[RECUPERADO] Hay alguien dentro desde antes del reinicio. ID: " + ultimoIdDentro);
  }
*/
  colaMensajes = xQueueCreate(10, sizeof(MensajeMQTT));

  xTaskCreatePinnedToCore(TareaRedMQTT, "TareaRed", 16384, NULL, 1, NULL, 0);
  xTaskCreatePinnedToCore(TareaPuerta,  "TareaPuerta", 4096, NULL, 2, NULL, 1);

  Serial.println("=== Sistema de Puerta MQTT Iniciado ===");
  Serial.println("Ingresa tu ID y presiona #:");
}

void loop() {
  vTaskDelete(NULL);
}
