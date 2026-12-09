// Puerta de Bodo en SIMULACIÓN (no es reconocimiento facial).
// El operador elige quién intenta entrar con el botón de selección:
//   - pulsación corta: avanza al siguiente trabajador (el LED azul parpadea tantas veces como el número)
//   - pulsación larga (2 s): envía la solicitud de entrada para el trabajador seleccionado
// El botón de salida manda SALIDA y abre la puerta 5 s.
// El servidor responde en puertas/bodo/comando: ABRIR:<código> o DENEGAR:<motivo>.
// Predeterminado al encender: trabajador 1.
//
// Pines y LED RGB: ajustar al cableado real. LED de cátodo común: HIGH = encendido.
// Credenciales: usar marcadores; no escribir contraseñas reales en este archivo.

#include <WiFi.h>
#include <PubSubClient.h>
#include <WiFiClientSecure.h>
#include <time.h>
#include "secrets.h"
#include "ca_cert.h"
#include <ESP32Servo.h>

// --- RED Y MQTT ---
const char* WIFI_SSID     = SECRET_WIFI_SSID;
const char* WIFI_PASSWORD = SECRET_WIFI_PASSWORD;
const char* MQTT_SERVER   = SECRET_MQTT_SERVER;
const int MQTT_PUERTO     = 8883;   // TLS
const char* MQTT_CLIENT_ID = "ESP32_Bodo_Simulada";
const char* MQTT_USER     = SECRET_MQTT_USER;
const char* MQTT_PASSWORD = SECRET_MQTT_PASSWORD;

const char* NOMBRE_PUERTA   = "bodo";
const char* TOPIC_SOLICITUD = "boveda/puerta/solicitud";  // ESP32 -> servidor
const char* TOPIC_EVENTO    = "boveda/puerta/evento";     // ESP32 -> servidor (salidas)
const char* TOPIC_COMANDO   = "puertas/bodo/comando";     // servidor -> ESP32

// Trabajadores de prueba, en el orden de selección (1, 2, 3...).
// Usar los códigos de 6 dígitos reales de la base de prueba.
const char* TRABAJADORES[] = {"178389", "102890", "081708"};
const int NUM_TRABAJADORES = 3;

// --- PINES (ajustar al cableado) ---
const int BOTON_SELECCION_PIN = 25;   // pull-up interno, pulsado = LOW
const int BOTON_SALIDA_PIN    = 26;   // pull-up interno, pulsado = LOW
const int LED_ROJO_PIN        = 27;
const int LED_VERDE_PIN       = 14;
const int LED_AZUL_PIN        = 12;
const int SERVO_PIN           = 33;

// --- TIEMPOS ---
const unsigned long LARGA_MS        = 2000;  // pulsación larga para confirmar
const unsigned long DEBOUNCE_MS     = 50;
const unsigned long PASO_BLINK_MS   = 250;   // duración de cada encendido/apagado del parpadeo
const unsigned long RESULTADO_MS    = 2000;  // LED verde o rojo tras la respuesta
const unsigned long PUERTA_ABIERTA_MS = 5000;

const int SERVO_CERRADA = 0;
const int SERVO_ABIERTA = 160;

WiFiClientSecure espCliente;
PubSubClient client(espCliente);
Servo puertaServo;

// --- ESTADO ---
int seleccion = 0;                 // índice 0 = trabajador 1 (predeterminado)

bool botonSeleccionAnterior = HIGH;
unsigned long botonSeleccionDesde = 0;
bool botonSeleccionPresionado = false;

bool botonSalidaAnterior = HIGH;

int parpadeosPendientes = 0;
bool azulEncendido = false;
unsigned long proximoPaso = 0;

enum EstadoLed { LED_NINGUNO, LED_VERDE, LED_ROJO, LED_AZUL_FIJO };
EstadoLed ledActual = LED_NINGUNO;
unsigned long ledHasta = 0;

unsigned long puertaCerrarEn = 0;  // 0 = cerrada
unsigned long proximoIntentoMqtt = 0;

void apagarLeds() {
  digitalWrite(LED_ROJO_PIN, LOW);
  digitalWrite(LED_VERDE_PIN, LOW);
  digitalWrite(LED_AZUL_PIN, LOW);
}

void mostrarLed(EstadoLed estado, unsigned long duracion) {
  ledActual = estado;
  ledHasta = duracion ? millis() + duracion : 0;
  apagarLeds();
  if (estado == LED_VERDE) digitalWrite(LED_VERDE_PIN, HIGH);
  if (estado == LED_ROJO) digitalWrite(LED_ROJO_PIN, HIGH);
  if (estado == LED_AZUL_FIJO) digitalWrite(LED_AZUL_PIN, HIGH);
}

void actualizarLed(unsigned long ahora) {
  // Parpadeo azul sin bloquear: un ciclo encendido/apagado por cada número de la selección
  if (parpadeosPendientes > 0 && ahora >= proximoPaso) {
    if (azulEncendido) {
      digitalWrite(LED_AZUL_PIN, LOW);
      azulEncendido = false;
      parpadeosPendientes--;
    } else {
      digitalWrite(LED_AZUL_PIN, HIGH);
      azulEncendido = true;
    }
    proximoPaso = ahora + PASO_BLINK_MS;
    return;
  }
  // Resultado (verde o rojo) temporal
  if (ledHasta && ahora >= ledHasta) {
    apagarLeds();
    ledActual = LED_NINGUNO;
    ledHasta = 0;
  }
}

void iniciarParpadeoSeleccion() {
  // Se apaga cualquier LED de resultado para que el número sea legible
  apagarLeds();
  ledActual = LED_NINGUNO;
  ledHasta = 0;
  parpadeosPendientes = seleccion + 1;
  azulEncendido = false;
  proximoPaso = millis();
}

void abrirPuerta(unsigned long ahora) {
  puertaServo.write(SERVO_ABIERTA);
  puertaCerrarEn = ahora + PUERTA_ABIERTA_MS;
}

void actualizarPuerta(unsigned long ahora) {
  if (puertaCerrarEn && ahora >= puertaCerrarEn) {
    puertaServo.write(SERVO_CERRADA);
    puertaCerrarEn = 0;
  }
}

void enviarSolicitudEntrada() {
  char payload[160];
  snprintf(payload, sizeof(payload),
           "{\"evento\":\"VERIFICACION_SIMULADA\",\"id\":\"%s\",\"puerta\":\"%s\"}",
           TRABAJADORES[seleccion], NOMBRE_PUERTA);
  client.publish(TOPIC_SOLICITUD, payload);
  Serial.printf("[SOLICITUD] trabajador %d enviado\n", seleccion + 1);
}

void enviarSalida() {
  char payload[160];
  snprintf(payload, sizeof(payload),
           "{\"evento\":\"SALIDA\",\"id\":\"%s\",\"puerta\":\"%s\"}",
           TRABAJADORES[seleccion], NOMBRE_PUERTA);
  client.publish(TOPIC_EVENTO, payload);
  Serial.println("[SALIDA] enviada");
}

// Respuestas del servidor: "ABRIR:<código>" o "DENEGAR:<motivo>"
void callbackMQTT(char* topic, byte* payload, unsigned int length) {
  if (String(topic) != TOPIC_COMANDO) return;
  String msg;
  for (unsigned int i = 0; i < length; i++) msg += (char)payload[i];

  if (msg.startsWith("ABRIR:")) {
    abrirPuerta(millis());
    mostrarLed(LED_VERDE, RESULTADO_MS);
    Serial.println("[RESPUESTA] ABRIR");
  } else if (msg.startsWith("DENEGAR:")) {
    mostrarLed(LED_ROJO, RESULTADO_MS);
    Serial.printf("[RESPUESTA] %s\n", msg.c_str());   // motivo, nunca datos sensibles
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

void mantenerMqtt(unsigned long ahora) {
    if (WiFi.status() != WL_CONNECTED) {
        Serial.println("[MQTT] WiFi desconectado");
        return;
    }

    if (!horaSincronizada) {
        sincronizarHora();

        if (!horaSincronizada) {
            Serial.println("[MQTT] No se intenta conectar: NTP fallido");
            return;
        }
    }

    if (client.connected()) return;

    if (ahora < proximoIntentoMqtt) return;

    proximoIntentoMqtt = ahora + 5000;

    Serial.println("[MQTT] Intentando conectar al broker...");

    if (client.connect(MQTT_CLIENT_ID, MQTT_USER, MQTT_PASSWORD)) {
        Serial.println("[MQTT] Conectado correctamente");

        client.subscribe(TOPIC_COMANDO);
    } else {
        Serial.print("[MQTT] Error. Estado PubSubClient: ");
        Serial.println(client.state());
    }
}

// Botón de selección: corto = siguiente trabajador, largo = enviar solicitud
void leerBotonSeleccion(unsigned long ahora) {
  bool actual = digitalRead(BOTON_SELECCION_PIN);
  if (actual == LOW && botonSeleccionAnterior == HIGH) {   // flanco de bajada
    botonSeleccionDesde = ahora;
    botonSeleccionPresionado = true;
  }
  if (actual == HIGH && botonSeleccionAnterior == LOW && botonSeleccionPresionado) {  // al soltar
    botonSeleccionPresionado = false;
    unsigned long duracion = ahora - botonSeleccionDesde;
    if (duracion >= DEBOUNCE_MS && duracion < LARGA_MS) {
      seleccion = (seleccion + 1) % NUM_TRABAJADORES;
      iniciarParpadeoSeleccion();
      Serial.printf("[SELECCION] trabajador %d\n", seleccion + 1);
    }
  }
  // Pulsación larga: se confirma mientras sigue presionado, una sola vez
  if (botonSeleccionPresionado && actual == LOW && ahora - botonSeleccionDesde >= LARGA_MS) {
    botonSeleccionPresionado = false;
    mostrarLed(LED_AZUL_FIJO, 300);
    enviarSolicitudEntrada();
  }
  botonSeleccionAnterior = actual;
}

void leerBotonSalida(unsigned long ahora) {
  bool actual = digitalRead(BOTON_SALIDA_PIN);
  if (actual == LOW && botonSalidaAnterior == HIGH) {   // una sola vez por pulsación
    abrirPuerta(ahora);
    enviarSalida();
  }
  botonSalidaAnterior = actual;
}

void setup() {
  Serial.begin(115200);

  pinMode(BOTON_SELECCION_PIN, INPUT_PULLUP);
  pinMode(BOTON_SALIDA_PIN, INPUT_PULLUP);
  pinMode(LED_ROJO_PIN, OUTPUT);
  pinMode(LED_VERDE_PIN, OUTPUT);
  pinMode(LED_AZUL_PIN, OUTPUT);
  apagarLeds();

  puertaServo.setPeriodHertz(50);
  puertaServo.attach(SERVO_PIN, 500, 2400);
  puertaServo.write(SERVO_CERRADA);

  espCliente.setCACert(CA_CERT);
  client.setServer(MQTT_SERVER, MQTT_PUERTO);
  client.setCallback(callbackMQTT);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);   // el ESP32 reconecta solo si se cae la red
  Serial.printf("[BODO] Listo. Trabajador seleccionado: %d\n", seleccion + 1);
  Serial.println("[WIFI] Conectando...");

unsigned long inicio = millis();

while (WiFi.status() != WL_CONNECTED &&
       millis() - inicio < 15000) {
    delay(500);
    Serial.print(".");
}

Serial.println();

if (WiFi.status() == WL_CONNECTED) {
    Serial.println("[WIFI] Conectado");
    Serial.println(WiFi.localIP());
    Serial.println(WiFi.gatewayIP());
    Serial.println(WiFi.subnetMask());
    Serial.println(WiFi.RSSI());
} else {
    Serial.println("[WIFI] No se pudo conectar");
}
}

void loop() {
  unsigned long ahora = millis();
  mantenerMqtt(ahora);
  client.loop();

  leerBotonSeleccion(ahora);
  leerBotonSalida(ahora);
  actualizarLed(ahora);
  actualizarPuerta(ahora);
}
