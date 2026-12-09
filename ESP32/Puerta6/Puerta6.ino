// Puerta 6 - acceso a la bóveda: tarjeta RFID + PIN + huella.
// Un solo ESP32 lee la tarjeta, pide el PIN, lee la huella y envía las tres
// credenciales juntas al servidor en una sola solicitud.
//
// La tarjeta la lee un Arduino (ArduinoRFID.ino), que envía "UID:XXXXXXXX" por
// su TX. Ese TX llega por un divisor de voltaje al GPIO 18 de este ESP32.

#include <string.h>
#include <WiFi.h>
#include <PubSubClient.h>
#include <WiFiClientSecure.h>
#include <time.h>
#include "secrets.h"
#include "ca_cert.h"
#include <Wire.h>
#include <hd44780.h>
#include <hd44780ioClass/hd44780_I2Cexp.h>
#include <Keypad.h>
#include <ESP32Servo.h>
#include <Adafruit_Fingerprint.h>

// ---------- Red y MQTT ----------
const char* ssid           = SECRET_WIFI_SSID;
const char* password       = SECRET_WIFI_PASSWORD;
const char* mqtt_server    = SECRET_MQTT_SERVER;
const int MQTT_PUERTO      = 8883;   // TLS
const char* mqtt_client_id = "ESP32_Puerta6";
const char* mqtt_user      = SECRET_MQTT_USER;      // igual que MQTT_USER en .env
const char* mqtt_password  = SECRET_MQTT_PASSWORD;  // igual que MQTT_PASSWORD en .env

const char* NOMBRE_PUERTA   = "puerta6";          // debe coincidir con la tabla puertas
const char* TOPIC_SOLICITUD = "boveda/puerta/solicitud";
const char* TOPIC_COMANDO   = "puertas/puerta6/comando";
const char* TOPIC_EVENTO    = "boveda/puerta/evento";      // respuestas de administración

// ---------- Lector RFID (Arduino por UART) ----------
const byte PIN_RFID_RX = 18;  // recibe la línea UID del Arduino

// ---------- Botón de salida (desde dentro de la bóveda) ----------
const byte PIN_BOTON_SALIDA = 19;   // pull-up interno; pulsado = LOW

// ---------- Teclado matricial 4x4 ----------
const byte FILAS = 4, COLUMNAS = 4;
char teclas[FILAS][COLUMNAS] = {
  {'1', '2', '3', 'A'},
  {'4', '5', '6', 'B'},
  {'7', '8', '9', 'C'},
  {'*', '0', '#', 'D'}
};
byte pinesFilas[FILAS]       = {32, 33, 25, 15};
byte pinesColumnas[COLUMNAS] = {13, 14, 26, 27};
Keypad teclado = Keypad(makeKeymap(teclas), pinesFilas, pinesColumnas, FILAS, COLUMNAS);

// ---------- LCD, huella y cerradura ----------
const byte PIN_SDA = 21, PIN_SCL = 22;
const byte PIN_SERVO = 4;
const byte PIN_HUELLA_RX = 16, PIN_HUELLA_TX = 17;
const byte ANGULO_CERRADO = 0, ANGULO_ABIERTO = 90;
hd44780_I2Cexp lcd;
Adafruit_Fingerprint huella = Adafruit_Fingerprint(&Serial2);
Servo cerradura;

// ---------- Tiempos y límites ----------
const unsigned long TIEMPO_PIN       = 15000;  // sin teclear por 15 s se cancela
const unsigned long TIEMPO_HUELLA    = 15000;  // sin dedo por 15 s se envía sin huella
const unsigned long TIEMPO_RESPUESTA = 5000;   // espera máxima al servidor
const unsigned long TIEMPO_ABIERTO   = 5000;
const unsigned long TIEMPO_BLOQUEO   = 30000;
const byte MAX_INTENTOS = 3;
const byte PIN_MIN = 4, PIN_MAX = 8;

// ---------- Estado ----------
enum Estado { ESPERA_TARJETA, ESPERA_PIN, ESPERA_HUELLA, ESPERANDO_SERVIDOR, ABIERTA, BLOQUEADA };
Estado estado = ESPERA_TARJETA;
String uidActual = "";
String pinIngresado = "";
int huellaId = 0;
String respuesta = "";
bool respuestaRecibida = false;
// Comandos de administración (ENROLAR, CONTAR, LISTAR, BORRAR)
String comandoAdmin = "";
bool comandoAdminPendiente = false;
bool ocupadoAdmin = false;   // true mientras se enrola o se recorre el sensor
// Sesión de administración: se abre con ADMIN_OK y dura una acción o 60 s
const unsigned long TIEMPO_SESION_ADMIN = 60000;
bool sesionAdmin = false;
unsigned long sesionAdminInicio = 0;
String adminCodigo = "";
String adminToken = "";   // token que emite el servidor con ADMIN_OK; va en cada paso de enrolamiento
// Quién está dentro de la bóveda: el código que llegó en ABRIR:<codigo>.
// Se usa al registrar la salida. Queda vacío cuando sale.
String ocupanteCodigo = "";
unsigned long ultimoBotonSalida = 0;
unsigned long tiempoEstado = 0;
byte fallos = 0;

WiFiClientSecure espClient;
PubSubClient client(espClient);

// ---------- Pantalla ----------
void mostrar(const String &linea1, const String &linea2 = "") {
  lcd.clear();
  lcd.setCursor(0, 0);
  lcd.print(linea1);
  lcd.setCursor(0, 1);
  lcd.print(linea2);
}

void pantallaPin() {
  String asteriscos = "";
  for (unsigned int i = 0; i < pinIngresado.length(); i++) asteriscos += '*';
  mostrar("Ingresa PIN:", asteriscos);
}

// ---------- Lectores ----------
// Lee líneas "UID:XXXX" que envía el Arduino. Devuelve true cuando hay un UID completo.
bool leerUIDArduino(String &uid) {
  static String buffer = "";
  while (Serial1.available()) {
    char c = Serial1.read();
    if (c == '\n') {
      buffer.trim();
      bool valido = buffer.startsWith("UID:");
      if (valido) uid = buffer.substring(4);
      buffer = "";
      if (valido) return true;
    } else if (buffer.length() < 32) {
      buffer += c;
    }
  }
  return false;
}

// Devuelve: ID (>0) si coincide, -1 sin dedo, -2 imagen mala, -3 huella no registrada
int leerHuella() {
  if (huella.getImage() != FINGERPRINT_OK) return -1;
  if (huella.image2Tz() != FINGERPRINT_OK) return -2;
  if (huella.fingerSearch() != FINGERPRINT_OK) return -3;
  return huella.fingerID;
}

void moverCerradura(byte angulo) {
  cerradura.setPeriodHertz(50);
  cerradura.attach(PIN_SERVO, 500, 2400);
  cerradura.write(angulo);
  delay(600);
  cerradura.detach();
}

// ---------- MQTT ----------
void alRecibir(char* topic, byte* payload, unsigned int length) {
  if (strcmp(topic, TOPIC_COMANDO) != 0) return;
  String cmd = "";
  for (unsigned int i = 0; i < length; i++) cmd += (char)payload[i];
  cmd.trim();

  // Respuesta del servidor a una solicitud (acceso, administrador o enrolamiento)
  if (cmd.startsWith("ABRIR") || cmd.startsWith("DENEGAR:") || cmd.startsWith("ADMIN_OK:") ||
      cmd.startsWith("ENROLAR_HUELLA:") || cmd.startsWith("ENROLAR_PIN:") || cmd.startsWith("ENROLAMIENTO_OK")) {
    if (estado != ESPERANDO_SERVIDOR) return;
    if (cmd.startsWith("ABRIR:")) { respuesta = "ABRIR"; ocupanteCodigo = cmd.substring(6); }
    else if (cmd.startsWith("ABRIR")) respuesta = "ABRIR";
    else if (cmd.startsWith("ADMIN_OK:")) {   // formato: ADMIN_OK:<codigo>:<token>
      String resto = cmd.substring(9);
      int sep = resto.indexOf(':');
      if (sep <= 0) return;
      respuesta = "ADMIN_OK";
      adminCodigo = resto.substring(0, sep);
      adminToken = resto.substring(sep + 1);
    }
    else if (cmd.startsWith("DENEGAR:")) respuesta = cmd.substring(8);
    else respuesta = cmd;   // ENROLAR_HUELLA:<id>:<codigo>, ENROLAR_PIN:<codigo>, ENROLAMIENTO_OK
    respuestaRecibida = true;
    return;
  }

  // Comando de administración: requiere una sesión abierta con tarjeta, PIN y huella de administrador
  if (!sesionAdmin) {
    publicarEvento("{\"evento\":\"NO_AUTORIZADO\",\"puerta\":\"puerta6\"}");
    return;
  }
  // Solo se acepta si el sensor está libre
  if (ocupadoAdmin || estado != ESPERA_TARJETA) {
    publicarEvento("{\"evento\":\"OCUPADO\",\"puerta\":\"puerta6\"}");
    return;
  }
  comandoAdmin = cmd;
  comandoAdminPendiente = true;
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

// Reintenta la conexión cada 3 s sin bloquear el resto del programa
void asegurarMQTT() {
  //Serial.printf("[DEBUG] wifi=%d ip=%s mqtt_state=%d\n", WiFi.status(), WiFi.localIP().toString().c_str(), client.state());
  if (WiFi.status() != WL_CONNECTED || client.connected()) return;
  if (!horaSincronizada) { sincronizarHora(); if (!horaSincronizada) return; }
  static unsigned long ultimoIntento = 0;
  if (millis() - ultimoIntento < 3000) return;
  ultimoIntento = millis();
  if (client.connect(mqtt_client_id, mqtt_user, mqtt_password)) {
    client.subscribe(TOPIC_COMANDO);
    Serial.println("[MQTT] Conectado.");
  }
}

void enviarSolicitud() {
  char payload[200];
  snprintf(payload, sizeof(payload),
           "{\"evento\":\"SOLICITUD_BOVEDA\",\"uid\":\"%s\",\"pin\":\"%s\",\"huella_id\":%d,\"puerta\":\"%s\"}",
           uidActual.c_str(), pinIngresado.c_str(), huellaId, NOMBRE_PUERTA);
  client.publish(TOPIC_SOLICITUD, payload);
}

// ---------- Administración de huellas (bloque 1) ----------
void publicarEvento(const String &json) {
  client.publish(TOPIC_EVENTO, json.c_str());
}

void publicarErrorEnrolar(uint16_t id, const char* paso, int codigo) {
  publicarEvento("{\"evento\":\"ERROR_ENROLAR\",\"puerta\":\"puerta6\",\"huella_id\":" + String(id) +
                 ",\"paso\":\"" + paso + "\",\"codigo\":" + String(codigo) + "}");
}

// Espera hasta `limite` ms a que aparezca un dedo (quiereDedo=true) o a que se retire (false).
// Mantiene viva la conexión MQTT mientras espera. Devuelve el código del sensor o -1 si se agota.
int esperarDedo(bool quiereDedo, unsigned long limite) {
  unsigned long inicio = millis();
  while (millis() - inicio < limite) {
    int p = huella.getImage();
    if (quiereDedo && p == FINGERPRINT_OK) return FINGERPRINT_OK;
    if (!quiereDedo && p == FINGERPRINT_NOFINGER) return FINGERPRINT_NOFINGER;
    client.loop();
    delay(50);
  }
  return -1;
}

void contarHuellas() {
  if (huella.getTemplateCount() != FINGERPRINT_OK) {
    publicarEvento("{\"evento\":\"ERROR_CONTAR\",\"puerta\":\"puerta6\"}");
    return;
  }
  publicarEvento("{\"evento\":\"CONTEO\",\"puerta\":\"puerta6\",\"total\":" + String(huella.templateCount) + "}");
}

void listarHuellas() {
  String ids = "";
  byte n = 0;
  for (uint16_t id = 1; id <= 127; id++) {
    if (huella.loadModel(id) == FINGERPRINT_OK) {
      if (n++) ids += ",";
      ids += String(id);
    }
    client.loop();  // evita que se caiga la conexión durante el recorrido
  }
  publicarEvento("{\"evento\":\"LISTA\",\"puerta\":\"puerta6\",\"ids\":[" + ids + "]}");
}

void borrarHuella(uint16_t id) {
  if (id < 1 || id > 127) {
    publicarEvento("{\"evento\":\"ERROR_BORRAR\",\"puerta\":\"puerta6\",\"motivo\":\"ID_INVALIDO\"}");
    return;
  }
  if (huella.deleteModel(id) == FINGERPRINT_OK) {
    publicarEvento("{\"evento\":\"BORRADA\",\"puerta\":\"puerta6\",\"huella_id\":" + String(id) + "}");
  } else {
    publicarEvento("{\"evento\":\"ERROR_BORRAR\",\"puerta\":\"puerta6\",\"huella_id\":" + String(id) +
                   ",\"motivo\":\"SENSOR\"}");
  }
}

// Registra una huella con el ID dado. Guía al usuario por la pantalla y reporta el resultado.
void enrolarHuella(uint16_t id) {
  if (id < 1 || id > 127) {
    publicarEvento("{\"evento\":\"ERROR_ENROLAR\",\"puerta\":\"puerta6\",\"motivo\":\"ID_INVALIDO\"}");
    return;
  }
  // REQ-08: no sobrescribir una huella que ya existe en el sensor
  if (huella.loadModel(id) == FINGERPRINT_OK) {
    publicarEvento("{\"evento\":\"ERROR_ENROLAR\",\"puerta\":\"puerta6\",\"huella_id\":" + String(id) +
                   ",\"motivo\":\"ID_OCUPADO\"}");
    return;
  }

  mostrar("Enrolar huella", "Coloca el dedo");
  if (esperarDedo(true, 15000) != FINGERPRINT_OK) { publicarErrorEnrolar(id, "TIEMPO_PRIMERA", 0); mostrar("Enrolamiento", "cancelado"); delay(1500); return; }
  if (huella.image2Tz(1) != FINGERPRINT_OK) { publicarErrorEnrolar(id, "IMAGEN_PRIMERA", 0); mostrar("Imagen mala", "Intenta de nuevo"); delay(1500); return; }

  mostrar("Quita el dedo");
  if (esperarDedo(false, 15000) != FINGERPRINT_NOFINGER) { publicarErrorEnrolar(id, "TIEMPO_RETIRAR", 0); mostrar("Enrolamiento", "cancelado"); delay(1500); return; }
  delay(500);

  mostrar("Mismo dedo", "otra vez");
  if (esperarDedo(true, 15000) != FINGERPRINT_OK) { publicarErrorEnrolar(id, "TIEMPO_SEGUNDA", 0); mostrar("Enrolamiento", "cancelado"); delay(1500); return; }
  if (huella.image2Tz(2) != FINGERPRINT_OK) { publicarErrorEnrolar(id, "IMAGEN_SEGUNDA", 0); mostrar("Imagen mala", "Intenta de nuevo"); delay(1500); return; }

  int p = huella.createModel();
  if (p == FINGERPRINT_ENROLLMISMATCH) { publicarErrorEnrolar(id, "NO_COINCIDEN", p); mostrar("No coinciden", "Intenta de nuevo"); delay(1500); return; }
  if (p != FINGERPRINT_OK) { publicarErrorEnrolar(id, "MODELO", p); mostrar("Error al crear", "la huella"); delay(1500); return; }

  p = huella.storeModel(id);
  if (p != FINGERPRINT_OK) { publicarErrorEnrolar(id, "GUARDAR", p); mostrar("Error al guardar", "codigo " + String(p)); delay(1500); return; }

  // REQ-10: confirmar que quedó guardada antes de reportar éxito
  if (huella.loadModel(id) != FINGERPRINT_OK) { publicarErrorEnrolar(id, "VERIFICAR", 0); mostrar("No verificada", "Intenta de nuevo"); delay(1500); return; }

  publicarEvento("{\"evento\":\"ENROLADA\",\"puerta\":\"puerta6\",\"huella_id\":" + String(id) + "}");
  mostrar("Huella guardada", "ID " + String(id));
  delay(1500);
}

void procesarComandoAdmin(const String &cmd) {
  ocupadoAdmin = true;
  if (cmd == "CONTAR") {
    contarHuellas();
  } else if (cmd == "LISTAR") {
    mostrar("Consultando", "huellas...");
    listarHuellas();
  } else if (cmd.startsWith("ENROLAR:")) {
    enrolarHuella(cmd.substring(8).toInt());
  } else if (cmd.startsWith("BORRAR:")) {
    borrarHuella(cmd.substring(7).toInt());
  } else {
    publicarEvento("{\"evento\":\"ERROR_COMANDO\",\"puerta\":\"puerta6\"}");
  }
  ocupadoAdmin = false;
  if (estado == ESPERA_TARJETA) mostrar("Pasa tu tarjeta");
}

// ---------- Enrolamiento completo (bloque 5) ----------
// Tarjeta -> huella -> PIN, dentro de la sesión de administrador (tecla A).
void errorEnrolamiento(const String &paso, const String &detalle) {
  publicarEvento("{\"evento\":\"ERROR_ENROLAMIENTO\",\"puerta\":\"puerta6\",\"paso\":\"" + paso +
                 "\",\"detalle\":\"" + detalle + "\"}");
  mostrar("Enrolamiento", "cancelado");
  delay(1500);
}

// Primer ID del sensor (1..127) sin huella. 0 si está lleno.
uint16_t primerIdLibre() {
  for (uint16_t id = 1; id <= 127; id++) {
    if (huella.loadModel(id) != FINGERPRINT_OK) return id;
    client.loop();
  }
  return 0;
}

// Publica una solicitud y espera la respuesta del servidor. Mantiene viva la conexión MQTT.
bool solicitarYEsperar(const String &payload, const char* topic) {
  respuesta = "";
  respuestaRecibida = false;
  estado = ESPERANDO_SERVIDOR;
  client.publish(topic, payload.c_str());
  unsigned long inicio = millis();
  while (!respuestaRecibida && millis() - inicio < TIEMPO_RESPUESTA) {
    client.loop();
    delay(20);
  }
  estado = ESPERA_TARJETA;
  return respuestaRecibida;
}

// Pide un PIN en el keypad: de 4 a 8 dígitos, confirmado con #. '*' borra. Devuelve "" si se agota el tiempo.
String pedirPin(const String &titulo) {
  String pin = "";
  mostrar(titulo, "");
  unsigned long ultimaTecla = millis();
  while (millis() - ultimaTecla < TIEMPO_PIN) {
    char tecla = teclado.getKey();
    if (tecla) {
      ultimaTecla = millis();
      if (tecla == '*') {
        pin = "";
      } else if (tecla == '#') {
        if (pin.length() >= PIN_MIN) return pin;
        mostrar("PIN muy corto", "Minimo 4 digitos");
        delay(1200);
      } else if (tecla >= '0' && tecla <= '9' && pin.length() < PIN_MAX) {
        pin += tecla;
      }
      String asteriscos = "";
      for (unsigned int i = 0; i < pin.length(); i++) asteriscos += '*';
      mostrar(titulo, asteriscos);
    }
    client.loop();
    delay(20);
  }
  return "";
}

// Alta completa de un trabajador. El servidor valida cada paso y no cambia nada si uno falla.
void enrolarTrabajador() {
  if (!client.connected()) { errorEnrolamiento("SIN_CONEXION", ""); return; }

  // 1. Tarjeta del nuevo trabajador
  mostrar("Acerca la tarjeta", "del nuevo");
  String uidNuevo = "";
  unsigned long inicio = millis();
  while (!leerUIDArduino(uidNuevo)) {
    if (millis() - inicio > TIEMPO_PIN) { errorEnrolamiento("TARJETA_TIEMPO", ""); return; }
    client.loop();
    delay(50);
  }

  // 2. El servidor asocia la tarjeta y confirma el ID de huella que propone este sensor
  uint16_t idLibre = primerIdLibre();
  if (idLibre == 0) { errorEnrolamiento("SENSOR_LLENO", ""); return; }
  String solicitud = "{\"evento\":\"SOLICITUD_ENROLAMIENTO\",\"admin\":\"" + adminCodigo +
                     "\",\"token\":\"" + adminToken +
                     "\",\"uid\":\"" + uidNuevo + "\",\"huella_id\":" + String(idLibre) +
                     ",\"puerta\":\"puerta6\"}";
  if (!solicitarYEsperar(solicitud, TOPIC_SOLICITUD)) { errorEnrolamiento("SIN_RESPUESTA", "tarjeta"); return; }
  if (!respuesta.startsWith("ENROLAR_HUELLA:") && !respuesta.startsWith("ENROLAR_PIN:")) {
    errorEnrolamiento("TARJETA", respuesta);   // aquí, respuesta trae el motivo
    return;
  }

  String codigo = "";
  if (respuesta.startsWith("ENROLAR_HUELLA:")) {
    String resto = respuesta.substring(15);    // <id>:<codigo>
    int sep = resto.indexOf(':');
    uint16_t idServidor = resto.substring(0, sep).toInt();
    codigo = resto.substring(sep + 1);
    mostrar("Nuevo: " + codigo, "Coloca el dedo");
    delay(1000);
    enrolarHuella(idServidor);                 // publica ENROLADA o ERROR_ENROLAR
    if (huella.loadModel(idServidor) != FINGERPRINT_OK) { errorEnrolamiento("HUELLA", ""); return; }
  } else {
    codigo = respuesta.substring(12);          // ENROLAR_PIN:<codigo>: la huella ya estaba
  }

  // 3. El trabajador teclea su PIN dos veces
  String pin1 = pedirPin("PIN nuevo:");
  if (pin1 == "") { errorEnrolamiento("PIN_TIEMPO", ""); return; }
  String pin2 = pedirPin("Repite PIN:");
  if (pin2 == "") { errorEnrolamiento("PIN_TIEMPO", ""); return; }
  if (pin1 != pin2) { errorEnrolamiento("PIN_DISTINTO", ""); return; }

  // 4. El servidor guarda el PIN y cierra el alta. Hoy el PIN viaja sin cifrar: pendiente TLS en el broker.
  String pinEnvio = "{\"evento\":\"PIN_ENROLADO\",\"admin\":\"" + adminCodigo + "\",\"token\":\"" + adminToken +
                    "\",\"pin\":\"" + pin1 +
                    "\",\"puerta\":\"puerta6\"}";
  if (!solicitarYEsperar(pinEnvio, TOPIC_EVENTO)) { errorEnrolamiento("SIN_RESPUESTA", "pin"); return; }
  if (respuesta != "ENROLAMIENTO_OK") { errorEnrolamiento("PIN", respuesta); return; }
  mostrar("Enrolado:", codigo);
  delay(1500);
}

// ---------- Sesión de administración ----------
void iniciarSesionAdmin() {
  sesionAdmin = true;
  sesionAdminInicio = millis();
  publicarEvento("{\"evento\":\"SESION_INICIO\",\"puerta\":\"puerta6\",\"admin\":\"" + adminCodigo + "\"}");
  mostrar("Modo admin", "A=enrolar 60s");
}

void cerrarSesionAdmin(const char* motivo) {
  if (!sesionAdmin) return;
  sesionAdmin = false;
  adminCodigo = "";
  adminToken = "";
  publicarEvento("{\"evento\":\"SESION_FIN\",\"puerta\":\"puerta6\",\"motivo\":\"" + String(motivo) + "\"}");
  if (estado == ESPERA_TARJETA) mostrar("Pasa tu tarjeta");
}

// ---------- Salida desde dentro (bloque 6) ----------
// Quien está dentro pulsa el botón: se abre siempre, aunque no haya conexión, y se registra
// la salida con el código del ocupante. El servidor libera la bóveda solo si coincide.
void salidaBoveda() {
  Serial.println("[SALIDA] Boton interior. Abriendo puerta...");
  mostrar("Salida", "Puerta abierta");
  moverCerradura(ANGULO_ABIERTO);
  if (client.connected()) {
    String payload = "{\"evento\":\"SALIDA\",\"id\":\"" + ocupanteCodigo + "\",\"puerta\":\"puerta6\"}";
    client.publish(TOPIC_EVENTO, payload.c_str());
  } else {
    Serial.println("[SALIDA] Sin conexion: la puerta se abre pero la salida no se registra.");
  }
  ocupanteCodigo = "";
  estado = ABIERTA;
  tiempoEstado = millis();
}

// ---------- Flujo ----------
void volverAEspera() {
  uidActual = "";
  pinIngresado = "";
  huellaId = 0;
  estado = ESPERA_TARJETA;
  mostrar("Pasa tu tarjeta");
}

void iniciarVerificacion() {
  if (!client.connected()) {
    mostrar("Sin conexion", "Intenta de nuevo");
    delay(2000);
    volverAEspera();
    return;
  }
  respuesta = "";
  respuestaRecibida = false;
  enviarSolicitud();
  estado = ESPERANDO_SERVIDOR;
  tiempoEstado = millis();
  mostrar("Verificando...");
}

void abrirPuerta() {
  fallos = 0;
  Serial.println("Acceso concedido");
  mostrar("Acceso concedido");
  moverCerradura(ANGULO_ABIERTO);
  estado = ABIERTA;
  tiempoEstado = millis();
}

void registrarFallo(const String &motivo) {
  fallos++;
  Serial.println("Acceso denegado: " + motivo);
  mostrar(motivo, "Intento " + String(fallos) + " de " + String(MAX_INTENTOS));
  delay(2000);
  if (fallos >= MAX_INTENTOS) {
    fallos = 0;
    mostrar("Bloqueado", "Espera 30 s");
    estado = BLOQUEADA;
    tiempoEstado = millis();
  } else {
    volverAEspera();
  }
}

// ---------- Arduino ----------
void setup() {
  Serial.begin(115200);
  Wire.begin(PIN_SDA, PIN_SCL);
  
  if (lcd.begin(16, 2)) {
    Serial.println("ERROR: LCD I2C no responde");
    while (true) delay(1000);
  }
  mostrar("Iniciando...");
  

  Serial1.begin(9600, SERIAL_8N1, PIN_RFID_RX, -1);  // solo recibe del Arduino
  pinMode(PIN_BOTON_SALIDA, INPUT_PULLUP);

  ESP32PWM::allocateTimer(0);
  Serial2.begin(57600, SERIAL_8N1, PIN_HUELLA_RX, PIN_HUELLA_TX);
  delay(1000);

  if (!huella.verifyPassword()) {
    Serial.println("ERROR: sensor de huella no responde");
    mostrar("Error: sensor", "de huella");
    while (true) delay(1000);
  }

  moverCerradura(ANGULO_CERRADO);

  WiFi.begin(ssid, password);
  espClient.setCACert(CA_CERT);
  client.setServer(mqtt_server, MQTT_PUERTO);
  client.setBufferSize(1024);   // la lista LISTA puede pasar de 256 bytes
  client.setCallback(alRecibir);

  volverAEspera();
}

void loop() {
  asegurarMQTT();
  client.loop();
  unsigned long ahora = millis();

  // La sesión expira sola si no se usa
  if (sesionAdmin && ahora - sesionAdminInicio > TIEMPO_SESION_ADMIN) cerrarSesionAdmin("EXPIRADA");

  if (comandoAdminPendiente && estado == ESPERA_TARJETA) {
    comandoAdminPendiente = false;
    procesarComandoAdmin(comandoAdmin);
    cerrarSesionAdmin("ACCION_TERMINADA");   // una acción por sesión (opción A)
  }

  // Botón de salida interior: solo en espera, con antirrebote de 500 ms
  if (estado == ESPERA_TARJETA && digitalRead(PIN_BOTON_SALIDA) == LOW && ahora - ultimoBotonSalida > 500) {
    ultimoBotonSalida = ahora;
    salidaBoveda();
  }

  switch (estado) {
    case ESPERA_TARJETA: {
      // Dentro de una sesión de administrador, la tecla A inicia el alta de un trabajador
      if (sesionAdmin && teclado.getKey() == 'A') {
        enrolarTrabajador();
        cerrarSesionAdmin("ACCION_TERMINADA");   // una acción por sesión (opción A)
        break;
      }
      String uid;
      if (leerUIDArduino(uid)) {
        uidActual = uid;
        Serial.println("Tarjeta leida, UID: " + uidActual);  // para registrarla en la web
        pinIngresado = "";
        estado = ESPERA_PIN;
        tiempoEstado = ahora;
        pantallaPin();
      }
      break;
    }

    case ESPERA_PIN: {
      if (ahora - tiempoEstado > TIEMPO_PIN) {
        volverAEspera();
        break;
      }
      char tecla = teclado.getKey();
      if (!tecla) break;
      tiempoEstado = ahora;
      if (tecla == '*') {
        pinIngresado = "";
        pantallaPin();
      } else if (tecla == '#') {
        if (pinIngresado.length() < PIN_MIN) {
          mostrar("PIN muy corto", "Minimo 4 digitos");
          delay(1500);
          pantallaPin();
        } else {
          estado = ESPERA_HUELLA;
          tiempoEstado = ahora;
          mostrar("Coloca tu dedo");
        }
      } else if (tecla >= '0' && tecla <= '9' && pinIngresado.length() < PIN_MAX) {
        pinIngresado += tecla;
        pantallaPin();
      }
      break;
    }

    case ESPERA_HUELLA: {
      int id = leerHuella();
      if (id > 0) {
        huellaId = id;
        iniciarVerificacion();
      } else if (id == -3) {        // huella no registrada: se envía como 0
        huellaId = 0;
        iniciarVerificacion();
      } else if (ahora - tiempoEstado > TIEMPO_HUELLA) {
        huellaId = 0;               // no hubo dedo: se envía sin huella
        iniciarVerificacion();
      } else {
        delay(50);
      }
      break;
    }

    case ESPERANDO_SERVIDOR:
      if (respuestaRecibida) {
        if (respuesta == "ABRIR") abrirPuerta();
        else if (respuesta == "ADMIN_OK") { volverAEspera(); iniciarSesionAdmin(); }
        else registrarFallo(respuesta);
      } else if (ahora - tiempoEstado > TIEMPO_RESPUESTA) {
        registrarFallo("Sin respuesta");
      }
      break;

    case ABIERTA:
      if (ahora - tiempoEstado >= TIEMPO_ABIERTO) {
        moverCerradura(ANGULO_CERRADO);
        mostrar("Puerta cerrada");
        delay(1000);
        volverAEspera();
      }
      break;

    case BLOQUEADA:
      if (ahora - tiempoEstado >= TIEMPO_BLOQUEO) volverAEspera();
      break;
  }

  delay(20);
}
