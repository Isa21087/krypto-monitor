/*
 * firmware_monitor.ino
 *
 * Este es el programa que corre directamente en el ESP8266.
 * Se encarga de todo lo que hace el dispositivo físico:
 *
 *   - Al encenderse, se conecta al WiFi y al broker HiveMQ por MQTT
 *   - Se suscribe a los tópicos de precios y configuración
 *   - Muestra en la LCD el precio actual, la tendencia y un contador regresivo
 *   - Enciende el LED verde si el precio subió, rojo si bajó, blanco si no cambió
 *   - Suena el buzzer con un patrón rítmico cuando el precio supera el límite
 *   - Los botones físicos cambian la moneda que se muestra en la LCD
 *   - Manteniendo ambos botones 2 segundos se abre un menú en la LCD
 *
 * Todo funciona sin delays bloqueantes: el programa nunca se congela esperando,
 * siempre está revisando botones, buzzer, MQTT y LCD en cada ciclo del loop.
 */

// ─── Librerías ────────────────────────────────────────────────────────────────
#include <ESP8266WiFi.h>       // Para conectarse a la red WiFi
#include <PubSubClient.h>      // Cliente MQTT para recibir mensajes del broker HiveMQ
#include <Wire.h>              // Protocolo I2C para hablar con la pantalla LCD
#include <LiquidCrystal_I2C.h> // Controla la LCD 16x2 con módulo I2C en dirección 0x27
#include <ArduinoJson.h>       // Para leer el JSON de configuración que llega por MQTT

// ─── Credenciales WiFi ────────────────────────────────────────────────────────
const char* WIFI_SSID     = "TU_RED_WIFI";
const char* WIFI_PASSWORD = "TU_CONTRASEÑA";

// ─── Datos del broker MQTT ────────────────────────────────────────────────────
// HiveMQ es el intermediario entre sensor_monedas.py y este dispositivo.
// Es público y gratuito, no requiere usuario ni contraseña.
// El puerto 1883 es MQTT estándar sin cifrado.
const char* MQTT_BROKER   = "broker.hivemq.com";
const int   MQTT_PORT     = 1883;
const char* MQTT_CLIENT   = "esp8266_monitor_01"; // Nombre único con el que nos identificamos ante el broker

// Los tópicos son los "canales" a los que nos suscribimos.
// sensor_monedas.py publica los precios en btc y sol cada 30 segundos.
// El Configurador publica la configuración en config/monitor.
const char* TOPIC_BTC     = "cripto/precios/btc";
const char* TOPIC_SOL     = "cripto/precios/sol";
const char* TOPIC_CONFIG  = "cripto/config/monitor";

// ─── Pines del hardware ───────────────────────────────────────────────────────
// Cada componente físico está conectado a un pin específico del ESP8266.
// Usamos las etiquetas D5, D6, etc. que corresponden a los pines del NodeMCU.
#define PIN_LED_VERDE  D5   // GPIO14 — LED verde: precio subió respecto al inicio
#define PIN_LED_ROJO   D6   // GPIO12 — LED rojo: precio bajó respecto al inicio
#define PIN_BUZZER     D4   // GPIO2  — Buzzer activo: suena al aplicar HIGH
#define PIN_BTN1       D3   // GPIO0  — Botón 1: muestra la moneda 1
#define PIN_BTN2       D7   // GPIO13 — Botón 2: muestra la moneda 2
#define PIN_LED_BLANCO 16   // GPIO16 — LED blanco: precio sin cambio
                            // GPIO16 no soporta digitalWrite normal, por eso
                            // usamos directamente los registros GP16E y GP16O

// ─── Pantalla LCD ─────────────────────────────────────────────────────────────
// LCD de 16 columnas y 2 filas con módulo I2C en la dirección 0x27.
// Usamos I2C para no gastar pines: solo necesita SDA en D2 y SCL en D1.
LiquidCrystal_I2C lcd(0x27, 16, 2);

// ─── Caracteres personalizados para la LCD ────────────────────────────────────
// La LCD puede guardar hasta 8 caracteres diseñados por nosotros.
// Los usamos para mostrar flechas de tendencia (↑ ↓) y el símbolo de igual (=).
// Cada carácter es una cuadrícula de 5x8 píxeles, definida fila por fila en binario.
// Por ejemplo, flechaArriba tiene el pico del triángulo en la fila 1 y la base en la 3.
byte flechaArriba[8] = {0b00100,0b01110,0b11111,0b00100,0b00100,0b00100,0b00100,0b00000};
byte flechaAbajo[8]  = {0b00100,0b00100,0b00100,0b00100,0b11111,0b01110,0b00100,0b00000};
byte igualChar[8]    = {0b00000,0b11111,0b00000,0b11111,0b00000,0b00000,0b00000,0b00000};

// ─── Configuración activa del sistema ─────────────────────────────────────────
// Estos valores se actualizan cada vez que llega un JSON por el tópico de config.
// Los valores por defecto son BTC y SOL sin límite de buzzer.
String moneda1      = "BTC";  // Moneda asignada al botón 1
String moneda2      = "SOL";  // Moneda asignada al botón 2
float  limite1      = -1;     // Precio límite del buzzer para moneda1. -1 = desactivado
float  limite2      = -1;     // Precio límite del buzzer para moneda2
int    duracion     = 5;      // Duración de la alarma en segundos

// ─── Precios actuales y precios de inicio ─────────────────────────────────────
// precio_btc y precio_sol son los últimos valores recibidos por MQTT.
// precio_btc_inicio y precio_sol_inicio son los primeros valores que llegaron
// en esta sesión (desde que se encendió el dispositivo).
// La comparación entre precio actual y precio inicio es lo que define
// el color del LED: verde si subió, rojo si bajó, blanco si es igual.
float  precio_btc         = -1;  // -1 significa que aún no llegó ningún precio
float  precio_sol         = -1;
float  precio_btc_inicio  = -1;  // Se fija con el primer precio recibido y no cambia más
float  precio_sol_inicio  = -1;

// Indica cuál moneda se está mostrando: 1 = moneda1 (botón 1), 2 = moneda2 (botón 2)
int    moneda_seleccionada   = 1;

// Indica si la LCD ya fue inicializada. Antes de que esté lista no se intenta escribir.
bool   lcd_lista             = false;

// Estado anterior de los botones para detectar el momento exacto en que se presionan.
// Comparamos el estado actual con el anterior para detectar el flanco (HIGH → LOW).
bool   btn1_anterior = HIGH;
bool   btn2_anterior = HIGH;

// ─── Sistema de buzzer no bloqueante ─────────────────────────────────────────
// El buzzer es activo: suena cuando se le aplica voltaje (HIGH) y se calla con LOW.
//
// En lugar de usar delay() para los intervalos entre pitidos (lo que congelaría
// todo el programa mientras suena), usamos millis() para medir el tiempo transcurrido
// y avanzar el patrón paso a paso en cada iteración del loop().
// Así el ESP8266 puede seguir leyendo botones y actualizando la LCD mientras suena.
//
// Tenemos tres patrones definidos:
//   BUZZER_SUBIO  → tres pitidos cortos y rápidos (precio subió)
//   BUZZER_BAJO   → dos pitidos graves y largos (precio bajó)
//   BUZZER_LIMITE → ta-ta-TAAA: dos pitidos cortos y uno largo (límite alcanzado)

#define BUZZER_NINGUNO  0
#define BUZZER_SUBIO    1
#define BUZZER_BAJO     2
#define BUZZER_LIMITE   3

// Cada patrón es un arreglo de pares [duración ON en ms, duración OFF en ms].
// El último par tiene OFF = 0 para indicar que es el último pulso del patrón.
const int PATRON_SUBIO[][2]  = {{80,80}, {80,80}, {80,0}};   // ta ta ta
const int N_SUBIO = 3;

const int PATRON_BAJO[][2]   = {{400,200}, {400,0}};          // TAAA TAA
const int N_BAJO  = 2;

const int PATRON_LIMITE[][2] = {{100,100}, {100,100}, {600,0}}; // ta ta TAAAAAA
const int N_LIMITE = 3;

// Variables de estado del buzzer en el ciclo actual
int           buzzer_tipo        = BUZZER_NINGUNO; // Qué patrón está sonando ahora
int           buzzer_pulso       = 0;              // En qué pulso del patrón estamos
bool          buzzer_en_on       = false;           // Si ahora mismo está sonando (ON) o en pausa (OFF)
unsigned long buzzer_ts          = 0;              // Cuándo empezó el estado actual (ON u OFF)
bool          buzzer_disparado   = false;           // Si ya sonó el límite en esta configuración
                                                   // (para que solo suene una vez por config)
bool          buzzer_silenciado  = false;           // Si el usuario lo silenció desde el menú

// Timestamps para el contador regresivo de la LCD y la actualización periódica
unsigned long ultimo_precio            = 0; // Cuándo llegó el último precio por MQTT
unsigned long ultima_actualizacion_lcd = 0; // Cuándo se actualizó la LCD por última vez

// ─── Objetos de red ───────────────────────────────────────────────────────────
// wifiClient es la conexión TCP sobre la que viaja MQTT.
// mqtt es el cliente que usa esa conexión para hablar con el broker.
WiFiClient   wifiClient;
PubSubClient mqtt(wifiClient);

// ─── Modo del dispositivo: normal o menú ──────────────────────────────────────
// El dispositivo tiene dos modos:
//   MODO_NORMAL → muestra precio, tendencia y contador en la LCD
//   MODO_MENU   → muestra el menú de opciones en la LCD
// Algunos comportamientos cambian según el modo (ej: los botones hacen cosas distintas)
#define MODO_NORMAL  0
#define MODO_MENU    1
int modoActual = MODO_NORMAL;

// ─── Opciones del menú LCD ────────────────────────────────────────────────────
// El menú tiene 5 opciones navegables con BTN1 y seleccionables con BTN2.
#define NUM_OPCIONES 5
const char* OPCIONES_MENU[NUM_OPCIONES] = {
  "BTC/SOL",    // Alterna la moneda mostrada
  "Ver limite", // Muestra el precio límite activo
  "Ver IP",     // Muestra la IP del ESP8266 en la red local
  "Silenciar",  // Activa o desactiva el buzzer
  "Salir"       // Vuelve al modo normal
};

int opcionMenu = 0; // Índice de la opción que está resaltada con el cursor ">"

// ─── Detección del combo para entrar al menú ─────────────────────────────────
// Para entrar al menú el usuario debe mantener ambos botones presionados 2 segundos.
// Usamos un flag y un timestamp para medir ese tiempo sin bloquear el loop.
bool          ambos_presionados  = false;
unsigned long ts_ambos           = 0;
#define TIEMPO_COMBO_MS 2000  // 2 segundos presionando ambos botones para abrir el menú

// ─── Timeout de inactividad en el menú ───────────────────────────────────────
// Si el usuario no toca nada en 10 segundos dentro del menú,
// el dispositivo vuelve al modo normal automáticamente.
unsigned long ts_ultimo_input_menu = 0;
#define TIMEOUT_MENU_MS 10000

// ─── Pantalla de información temporal dentro del menú ────────────────────────
// Algunas opciones del menú muestran información por 2 segundos
// (como el límite activo o la IP) y luego vuelven a la lista de opciones.
bool          mostrando_info     = false;
unsigned long ts_info_menu       = 0;
#define DURACION_INFO_MS 2000

// ─── Funciones para el LED blanco (GPIO16) ───────────────────────────────────
// GPIO16 es especial en el ESP8266: no soporta pinMode/digitalWrite normal.
// Por eso lo controlamos directamente con los registros del hardware:
//   GP16E configura el pin como salida (bit 0 = 1 para output)
//   GP16O escribe el valor (1 = HIGH, 0 = LOW)
void ledBlancoInit() { GP16E |= 1; GP16O &= ~1; } // Configurar como salida y apagar
void ledBlancoOn()   { GP16O |= 1; }               // Encender
void ledBlancoOff()  { GP16O &= ~1; }              // Apagar

// ─── Declaraciones anticipadas ────────────────────────────────────────────────
// En Arduino/C++ una función debe declararse antes de usarse.
// Estas declaraciones le avisan al compilador que estas funciones existen,
// aunque estén definidas más abajo en el archivo.
void actualizarLCD();
void actualizarLEDs();
void verificarBuzzer();
void dibujarMenu();
void ejecutarOpcionMenu(int opcion);
void salirMenu();

// ─── Conectar al WiFi ─────────────────────────────────────────────────────────
void conectarWiFi() {
  // Intenta conectarse al WiFi y espera hasta lograrlo.
  // El while bloquea aquí, pero solo pasa una vez al arrancar.
  // Imprime puntos en el Monitor Serie para mostrar que está intentando.
  Serial.print("Conectando a WiFi");
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  while (WiFi.status() != WL_CONNECTED) {
    delay(500);
    Serial.print(".");
  }
  Serial.println();
  Serial.print("WiFi conectado. IP: ");
  Serial.println(WiFi.localIP()); // Imprime la IP asignada por el router
}

// ─── Función que se llama cada vez que llega un mensaje MQTT ─────────────────
void callbackMQTT(char* topic, byte* payload, unsigned int length) {
  // Convertir el payload (array de bytes) a un String para poder procesarlo.
  // El payload llega como bytes crudos, no como texto, por eso lo reconstruimos.
  String mensaje = "";
  for (unsigned int i = 0; i < length; i++) mensaje += (char)payload[i];
  String topico = String(topic);

  if (topico == TOPIC_BTC) {
    float nuevo = mensaje.toFloat();
    // La primera vez que llega un precio de BTC lo guardamos como precio de inicio.
    // Ese valor de inicio no cambia más en esta sesión y sirve de referencia
    // para calcular si el precio subió o bajó desde que encendimos el dispositivo.
    if (precio_btc_inicio < 0) precio_btc_inicio = nuevo;
    precio_btc    = nuevo;
    ultimo_precio = millis(); // Guardar cuándo llegó para el contador regresivo
    Serial.print("BTC: "); Serial.println(precio_btc);
  }
  else if (topico == TOPIC_SOL) {
    float nuevo = mensaje.toFloat();
    if (precio_sol_inicio < 0) precio_sol_inicio = nuevo;
    precio_sol    = nuevo;
    ultimo_precio = millis();
    Serial.print("SOL: "); Serial.println(precio_sol);
  }
  else if (topico == TOPIC_CONFIG) {
    // El Configurador envía un JSON con la nueva configuración.
    // StaticJsonDocument<256> reserva 256 bytes en la pila para parsear el JSON.
    // Es suficiente para nuestro mensaje que tiene 6 campos simples.
    StaticJsonDocument<256> doc;
    if (!deserializeJson(doc, mensaje)) {
      // El operador | define el valor por defecto si el campo no existe en el JSON
      moneda1  = doc["moneda1"] | "BTC";
      moneda2  = doc["moneda2"] | "SOL";
      limite1  = doc["limite1"] | -1.0f;
      limite2  = doc["limite2"] | -1.0f;
      duracion = doc["duracion"] | 5;

      // Al recibir nueva configuración, resetear el buzzer para que pueda
      // sonar de nuevo si el precio sigue por encima del nuevo límite.
      buzzer_disparado = false;
      buzzer_tipo      = BUZZER_NINGUNO;
      digitalWrite(PIN_BUZZER, LOW);
      Serial.println("Configuracion recibida.");
    }
  }

  // Solo actualizar la pantalla y los LEDs si estamos en modo normal.
  // Si el menú está abierto, él dibuja su propio contenido y no queremos
  // que un mensaje MQTT lo sobreescriba mientras el usuario navega.
  if (modoActual == MODO_NORMAL) {
    actualizarLCD();
    actualizarLEDs();
    verificarBuzzer();
  }
}

// ─── Conectar al broker MQTT ──────────────────────────────────────────────────
void conectarMQTT() {
  // Intenta conectarse al broker en loop hasta lograrlo.
  // Si falla, espera 3 segundos y reintenta. Imprime el código de error (rc)
  // para ayudar a diagnosticar si el problema es de red o de configuración.
  // Al conectar, se suscribe a los tres tópicos para empezar a recibir mensajes.
  while (!mqtt.connected()) {
    Serial.print("Conectando a MQTT...");
    if (mqtt.connect(MQTT_CLIENT)) {
      Serial.println("conectado.");
      mqtt.subscribe(TOPIC_BTC);     // Recibir precios de Bitcoin
      mqtt.subscribe(TOPIC_SOL);     // Recibir precios de Solana
      mqtt.subscribe(TOPIC_CONFIG);  // Recibir cambios de configuración
    } else {
      Serial.print("fallo rc=");
      Serial.print(mqtt.state());
      Serial.println(". Reintentando en 3s...");
      delay(3000);
    }
  }
}

// ─── Actualizar la pantalla LCD en modo normal ────────────────────────────────
void actualizarLCD() {
  if (!lcd_lista) return;          // No escribir si la LCD todavía no está inicializada
  if (modoActual == MODO_MENU) return; // En modo menú el menú dibuja su propio contenido

  // Determinar qué moneda mostrar según cuál botón se presionó
  float precio_actual  = -1;
  float precio_inicio  = -1;
  String nombre = "";

  if (moneda_seleccionada == 1) {
    // Botón 1 puede tener BTC o SOL asignado según la configuración
    precio_actual = (moneda1 == "BTC") ? precio_btc : precio_sol;
    precio_inicio = (moneda1 == "BTC") ? precio_btc_inicio : precio_sol_inicio;
    nombre = moneda1;
  } else {
    precio_actual = (moneda2 == "BTC") ? precio_btc : precio_sol;
    precio_inicio = (moneda2 == "BTC") ? precio_btc_inicio : precio_sol_inicio;
    nombre = moneda2;
  }

  // Calcular cuántos segundos faltan para el próximo precio.
  // sensor_monedas.py publica cada 30 segundos, así que el contador va de 30 a 0.
  // millis() devuelve el tiempo en ms desde que arrancó el ESP8266.
  int seg = 30;
  if (ultimo_precio > 0) {
    unsigned long t = (millis() - ultimo_precio) / 1000;
    seg = (t < 30) ? (30 - t) : 0;
  }

  // Calcular el porcentaje de cambio respecto al precio de inicio de la sesión.
  // El carácter de tendencia es 0 (↑), 1 (↓) o 2 (=) según el resultado.
  // El umbral de 0.01% evita que fluctuaciones muy pequeñas cambien la flecha.
  float porcentaje = 0.0;
  byte tendencia_char = 2; // Por defecto mostrar "=" hasta tener datos suficientes
  if (precio_inicio > 0 && precio_actual > 0) {
    porcentaje = ((precio_actual - precio_inicio) / precio_inicio) * 100.0;
    if (porcentaje > 0.01)       tendencia_char = 0; // Flecha arriba
    else if (porcentaje < -0.01) tendencia_char = 1; // Flecha abajo
    else                         tendencia_char = 2; // Igual
  }

  lcd.clear();

  // Línea 1: nombre de moneda + carácter de tendencia + contador
  // Ejemplo: "BTC ↑ [22s]"
  lcd.setCursor(0, 0);
  lcd.print(nombre);
  lcd.print(" ");
  lcd.write(tendencia_char); // lcd.write() muestra el carácter personalizado por su índice
  lcd.print(" [");
  lcd.print(seg);
  lcd.print("s]");

  // Línea 2: precio actual + porcentaje de cambio
  // Ejemplo: "$76606 +0.4%"
  lcd.setCursor(0, 1);
  if (precio_actual < 0) {
    lcd.print("Esperando..."); // Todavía no llegó ningún precio
  } else {
    lcd.print("$");
    lcd.print((long)precio_actual); // Mostrar como entero (sin decimales) para que quepa en 16 chars
    lcd.print(" ");
    if (porcentaje >= 0) lcd.print("+"); // Agregar el signo + manualmente para positivos
    lcd.print(porcentaje, 1);            // Mostrar con 1 decimal
    lcd.print("%");
  }
}

// ─── Actualizar los LEDs de tendencia ────────────────────────────────────────
void actualizarLEDs() {
  // Misma lógica que actualizarLCD para determinar qué moneda revisar
  float precio_actual  = -1;
  float precio_inicio  = -1;

  if (moneda_seleccionada == 1) {
    precio_actual = (moneda1 == "BTC") ? precio_btc : precio_sol;
    precio_inicio = (moneda1 == "BTC") ? precio_btc_inicio : precio_sol_inicio;
  } else {
    precio_actual = (moneda2 == "BTC") ? precio_btc : precio_sol;
    precio_inicio = (moneda2 == "BTC") ? precio_btc_inicio : precio_sol_inicio;
  }

  // Apagar todos los LEDs antes de decidir cuál encender.
  // Así nunca quedan dos LEDs encendidos al mismo tiempo.
  digitalWrite(PIN_LED_VERDE, LOW);
  digitalWrite(PIN_LED_ROJO,  LOW);
  ledBlancoOff();

  if (precio_inicio < 0 || precio_actual < 0) return; // Sin datos todavía, dejar todo apagado

  if (precio_actual > precio_inicio)      digitalWrite(PIN_LED_VERDE, HIGH); // Precio subió
  else if (precio_actual < precio_inicio) digitalWrite(PIN_LED_ROJO,  HIGH); // Precio bajó
  else                                    ledBlancoOn();                      // Sin cambio
}

// ─── Funciones del buzzer no bloqueante ──────────────────────────────────────

void activarPatron(int tipo) {
  // Inicia la reproducción de un patrón sonoro.
  // Si el buzzer ya está sonando otro patrón, no hace nada (no interrumpir).
  // Si está silenciado desde el menú, tampoco suena.
  if (buzzer_silenciado) return;
  if (buzzer_tipo != BUZZER_NINGUNO) return; // Ya está sonando algo
  buzzer_tipo   = tipo;
  buzzer_pulso  = 0;
  buzzer_en_on  = true;
  buzzer_ts     = millis(); // Registrar cuándo empezó este pulso
  digitalWrite(PIN_BUZZER, HIGH); // Encender el buzzer para el primer pulso
  Serial.print("Buzzer patron: "); Serial.println(tipo);
}

int nPulsos() {
  // Devuelve cuántos pulsos tiene el patrón activo
  if (buzzer_tipo == BUZZER_SUBIO)  return N_SUBIO;
  if (buzzer_tipo == BUZZER_BAJO)   return N_BAJO;
  if (buzzer_tipo == BUZZER_LIMITE) return N_LIMITE;
  return 0;
}

int duracionEstado() {
  // Devuelve cuántos milisegundos debe durar el estado actual del buzzer
  // (encendido u apagado) según el patrón y el pulso en curso.
  int p = buzzer_pulso;
  if (buzzer_tipo == BUZZER_SUBIO)  return buzzer_en_on ? PATRON_SUBIO[p][0]  : PATRON_SUBIO[p][1];
  if (buzzer_tipo == BUZZER_BAJO)   return buzzer_en_on ? PATRON_BAJO[p][0]   : PATRON_BAJO[p][1];
  if (buzzer_tipo == BUZZER_LIMITE) return buzzer_en_on ? PATRON_LIMITE[p][0] : PATRON_LIMITE[p][1];
  return 0;
}

void manejarBuzzer() {
  // Esta función se llama en cada iteración del loop().
  // Revisa si ya pasó el tiempo del estado actual (ON u OFF) y si es así,
  // avanza al siguiente paso del patrón. Nunca usa delay().
  if (buzzer_tipo == BUZZER_NINGUNO) return; // No hay nada sonando

  unsigned long ahora = millis();
  if (ahora - buzzer_ts < (unsigned long)duracionEstado()) return; // Todavía no es hora de cambiar

  if (buzzer_en_on) {
    // Terminó el tiempo de encendido: apagar el buzzer
    digitalWrite(PIN_BUZZER, LOW);
    buzzer_en_on = false;
    buzzer_ts    = ahora;

    if (duracionEstado() == 0) {
      // OFF = 0 significa que este era el último pulso del patrón
      buzzer_pulso++;
      if (buzzer_pulso >= nPulsos()) {
        buzzer_tipo = BUZZER_NINGUNO; // Patrón completo, terminar
        Serial.println("Buzzer patron completo.");
      } else {
        // Hay más pulsos: iniciar el siguiente inmediatamente
        digitalWrite(PIN_BUZZER, HIGH);
        buzzer_en_on = true;
        buzzer_ts    = ahora;
      }
    }
  } else {
    // Terminó el tiempo de pausa: avanzar al siguiente pulso
    buzzer_pulso++;
    if (buzzer_pulso >= nPulsos()) {
      buzzer_tipo = BUZZER_NINGUNO;
      Serial.println("Buzzer patron completo.");
    } else {
      digitalWrite(PIN_BUZZER, HIGH);
      buzzer_en_on = true;
      buzzer_ts    = ahora;
    }
  }
}

void verificarBuzzer() {
  // Revisa si el precio actual de la moneda seleccionada superó el límite configurado.
  // Si lo superó y el buzzer no ha sonado todavía en esta configuración, lo activa.
  // buzzer_disparado evita que suene repetidamente en cada ciclo.
  // Se resetea a false solo cuando llega una nueva configuración por MQTT.
  if (buzzer_tipo != BUZZER_NINGUNO) return; // Ya está sonando algo
  if (buzzer_disparado) return;              // Ya sonó en esta configuración
  if (buzzer_silenciado) return;             // El usuario lo silenció desde el menú

  float precio_actual = -1;
  float limite        = -1;

  if (moneda_seleccionada == 1) {
    precio_actual = (moneda1 == "BTC") ? precio_btc : precio_sol;
    limite        = limite1;
  } else {
    precio_actual = (moneda2 == "BTC") ? precio_btc : precio_sol;
    limite        = limite2;
  }

  if (limite < 0 || precio_actual < 0) return; // Sin límite configurado o sin precio todavía

  if (precio_actual >= limite) {
    buzzer_disparado = true; // Marcar como disparado para no sonar de nuevo
    activarPatron(BUZZER_LIMITE);
    Serial.println("Buzzer: limite alcanzado.");
  }
}

// ─── Dibujar el menú en la LCD ────────────────────────────────────────────────
void dibujarMenu() {
  // Muestra la opción actualmente seleccionada con un cursor ">"
  // y en la línea 2 indica la posición y cómo navegar.
  // Ejemplo: "> Ver limite"  /  "2/5 NAV=B1 SEL=B2"
  lcd.clear();
  lcd.setCursor(0, 0);
  lcd.print("> ");
  lcd.print(OPCIONES_MENU[opcionMenu]);
  lcd.setCursor(0, 1);
  lcd.print(opcionMenu + 1); // Mostrar posición como 1/5, 2/5, etc. (no 0/5)
  lcd.print("/");
  lcd.print(NUM_OPCIONES);
  lcd.print(" NAV=B1 SEL=B2");
}

// ─── Entrar al menú ───────────────────────────────────────────────────────────
void entrarMenu() {
  modoActual            = MODO_MENU;
  opcionMenu            = 0;          // Empezar siempre desde la primera opción
  mostrando_info        = false;
  ts_ultimo_input_menu  = millis();   // Iniciar el contador de timeout
  Serial.println("Entrando al menu.");
  dibujarMenu();
}

// ─── Salir del menú ───────────────────────────────────────────────────────────
void salirMenu() {
  // Vuelve al modo normal y redibuja la pantalla con el precio actual.
  // También actualiza los LEDs por si cambiaron mientras estaba en el menú.
  modoActual = MODO_NORMAL;
  Serial.println("Saliendo del menu.");
  actualizarLCD();
  actualizarLEDs();
}

// ─── Ejecutar la opción seleccionada en el menú ───────────────────────────────
void ejecutarOpcionMenu(int opcion) {
  lcd.clear();

  switch (opcion) {

    case 0: // BTC/SOL — alterna entre mostrar moneda1 y moneda2
      moneda_seleccionada = (moneda_seleccionada == 1) ? 2 : 1;
      Serial.print("Menu: cambio moneda a "); Serial.println(moneda_seleccionada);
      lcd.setCursor(0, 0);
      lcd.print("Moneda activa:");
      lcd.setCursor(0, 1);
      lcd.print(moneda_seleccionada == 1 ? moneda1 : moneda2);
      mostrando_info = true;  // Mostrar la info 2 segundos y luego volver al menú
      ts_info_menu   = millis();
      break;

    case 1: // Ver límite — muestra el precio límite del buzzer para la moneda actual
      {
        float lim = (moneda_seleccionada == 1) ? limite1 : limite2;
        String mon = (moneda_seleccionada == 1) ? moneda1 : moneda2;
        lcd.setCursor(0, 0);
        lcd.print("Limite ");
        lcd.print(mon);
        lcd.print(":");
        lcd.setCursor(0, 1);
        if (lim < 0) {
          lcd.print("Sin limite"); // -1 significa que no hay límite configurado
        } else {
          lcd.print("$");
          lcd.print((long)lim);
        }
        Serial.print("Menu: limite = "); Serial.println(lim);
        mostrando_info = true;
        ts_info_menu   = millis();
      }
      break;

    case 2: // Ver IP — muestra la dirección IP del ESP8266 en la red local
            // Útil para saber a qué dirección apunta el dashboard
      lcd.setCursor(0, 0);
      lcd.print("IP monitor:");
      lcd.setCursor(0, 1);
      lcd.print(WiFi.localIP().toString());
      Serial.print("Menu: IP = "); Serial.println(WiFi.localIP());
      mostrando_info = true;
      ts_info_menu   = millis();
      break;

    case 3: // Silenciar — activa o desactiva el buzzer desde el dispositivo físico
      buzzer_silenciado = !buzzer_silenciado; // Alternar entre silenciado y activo
      // Si se reactiva el buzzer y el precio sigue por encima del límite,
      // permitir que suene de nuevo reseteando el flag de disparado
      if (!buzzer_silenciado) buzzer_disparado = false;
      lcd.setCursor(0, 0);
      lcd.print("Buzzer:");
      lcd.setCursor(0, 1);
      lcd.print(buzzer_silenciado ? "SILENCIADO" : "ACTIVO");
      Serial.print("Menu: buzzer_silenciado = "); Serial.println(buzzer_silenciado);
      mostrando_info = true;
      ts_info_menu   = millis();
      break;

    case 4: // Salir — vuelve al modo normal
      salirMenu();
      return; // Retornar aquí para no ejecutar el código de mostrando_info
  }
}

// ─── Manejar botones dentro del menú ─────────────────────────────────────────
void manejarBotonesMenu(bool btn1_bajo, bool btn2_bajo) {
  ts_ultimo_input_menu = millis(); // Reiniciar el timeout cada vez que se toca algo

  if (mostrando_info) {
    // Si hay una pantalla de información visible, cualquier botón la cierra
    // y vuelve a la lista del menú
    mostrando_info = false;
    if (modoActual == MODO_MENU) dibujarMenu();
    return;
  }

  if (btn1_bajo) {
    // BTN1 navega al siguiente elemento de la lista.
    // El % hace que al llegar al final vuelva al principio (navegación circular).
    opcionMenu = (opcionMenu + 1) % NUM_OPCIONES;
    Serial.print("Menu nav: opcion "); Serial.println(opcionMenu);
    dibujarMenu();
  }
  else if (btn2_bajo) {
    // BTN2 selecciona la opción actualmente resaltada
    Serial.print("Menu sel: opcion "); Serial.println(opcionMenu);
    ejecutarOpcionMenu(opcionMenu);
  }
}

// ─── Leer botones en modo normal ──────────────────────────────────────────────
void leerBotones() {
  bool btn1_actual = digitalRead(PIN_BTN1);
  bool btn2_actual = digitalRead(PIN_BTN2);

  // Si el menú está abierto, delegar la lógica de botones al menú
  if (modoActual == MODO_MENU) {
    // Detectar flanco descendente (HIGH → LOW): el momento exacto en que se presiona
    bool btn1_bajo = (btn1_anterior == HIGH && btn1_actual == LOW);
    bool btn2_bajo = (btn2_anterior == HIGH && btn2_actual == LOW);

    if (btn1_bajo || btn2_bajo) {
      manejarBotonesMenu(btn1_bajo, btn2_bajo);
    }

    // Si pasaron 10 segundos sin tocar nada, salir del menú automáticamente
    if (millis() - ts_ultimo_input_menu >= TIMEOUT_MENU_MS) {
      Serial.println("Menu: timeout, saliendo.");
      salirMenu();
    }

    btn1_anterior = btn1_actual;
    btn2_anterior = btn2_actual;
    return;
  }

  // ── Modo normal ───────────────────────────────────────────────────────────

  // Detectar si ambos botones están presionados al mismo tiempo (combo para abrir menú)
  if (btn1_actual == LOW && btn2_actual == LOW) {
    if (!ambos_presionados) {
      ambos_presionados = true;
      ts_ambos          = millis(); // Registrar cuándo empezaron a presionarse juntos
    } else if (millis() - ts_ambos >= TIEMPO_COMBO_MS) {
      // Se mantuvieron presionados los 2 segundos requeridos: abrir menú
      ambos_presionados = false;
      entrarMenu();
      btn1_anterior = btn1_actual;
      btn2_anterior = btn2_actual;
      return;
    }
  } else {
    ambos_presionados = false; // Se soltó alguno antes de los 2 segundos
  }

  // Detectar pulsaciones individuales (solo si el otro botón NO está presionado).
  // Esto evita que al soltar el combo se dispare una pulsación individual.
  if (btn1_anterior == HIGH && btn1_actual == LOW && btn2_actual == HIGH) {
    moneda_seleccionada = 1;
    Serial.println("Boton 1.");
    actualizarLCD();
    actualizarLEDs();
    verificarBuzzer();
  }
  if (btn2_anterior == HIGH && btn2_actual == LOW && btn1_actual == HIGH) {
    moneda_seleccionada = 2;
    Serial.println("Boton 2.");
    actualizarLCD();
    actualizarLEDs();
    verificarBuzzer();
  }

  btn1_anterior = btn1_actual;
  btn2_anterior = btn2_actual;
}

// ─── Manejar el timeout de pantallas de info dentro del menú ─────────────────
void manejarInfoMenu() {
  // Si hay una pantalla de información visible y ya pasaron 2 segundos,
  // volver a la lista del menú automáticamente sin que el usuario toque nada.
  if (!mostrando_info) return;
  if (modoActual != MODO_MENU) return;
  if (millis() - ts_info_menu >= DURACION_INFO_MS) {
    mostrando_info = false;
    if (modoActual == MODO_MENU) dibujarMenu();
  }
}

// ─── Setup: se ejecuta una sola vez al encender el dispositivo ────────────────
void setup() {
  Serial.begin(115200); // Iniciar el Monitor Serie para imprimir mensajes de diagnóstico

  // Configurar los pines de salida (LEDs y buzzer) y asegurarse de que
  // estén apagados al arrancar, sin esperar el primer mensaje MQTT.
  pinMode(PIN_LED_VERDE, OUTPUT);
  pinMode(PIN_LED_ROJO,  OUTPUT);
  pinMode(PIN_BUZZER,    OUTPUT);
  // Los botones usan INPUT_PULLUP: cuando no se presionan leen HIGH,
  // cuando se presionan conectan a GND y leen LOW. No necesitan resistencia externa.
  pinMode(PIN_BTN1,      INPUT_PULLUP);
  pinMode(PIN_BTN2,      INPUT_PULLUP);

  digitalWrite(PIN_LED_VERDE, LOW);
  digitalWrite(PIN_LED_ROJO,  LOW);
  digitalWrite(PIN_BUZZER,    LOW);

  // Inicializar I2C en los pines SDA=D2 y SCL=D1
  Wire.begin(D2, D1);
  delay(500);

  // lcd.init() dos veces es intencional: en algunos módulos I2C el primer
  // init no completa correctamente y el segundo lo estabiliza.
  lcd.init();
  lcd.init();
  delay(100);

  ledBlancoInit(); // Configurar GPIO16 como salida (no soporta pinMode normal)

  // Registrar los caracteres personalizados en la memoria de la LCD.
  // Deben registrarse antes de usar lcd.write() con esos índices.
  lcd.createChar(0, flechaArriba);
  lcd.createChar(1, flechaAbajo);
  lcd.createChar(2, igualChar);

  // Mostrar pantalla de bienvenida mientras se conecta
  lcd.backlight();
  lcd.setCursor(0, 0);
  lcd.print("Krypto Monitor");
  lcd.setCursor(0, 1);
  lcd.print("Iniciando...");
  lcd_lista = true; // A partir de aquí la LCD está lista para recibir texto

  conectarWiFi();

  // Configurar el cliente MQTT con el broker y la función callback
  mqtt.setServer(MQTT_BROKER, MQTT_PORT);
  mqtt.setCallback(callbackMQTT); // callbackMQTT se llamará cada vez que llegue un mensaje

  conectarMQTT();

  // Mostrar confirmación de conexión en la LCD antes de entrar al loop
  lcd.clear();
  lcd.setCursor(0, 0);
  lcd.print("Conectado!");
  lcd.setCursor(0, 1);
  lcd.print("Esperando datos");
  delay(1000);
  actualizarLCD(); // Pasar a la pantalla normal (mostrará "Esperando..." hasta recibir precios)
}

// ─── Loop: se ejecuta continuamente mientras el dispositivo está encendido ────
void loop() {
  // Si se perdió la conexión MQTT (por caída de red o timeout del broker),
  // reconectar automáticamente antes de hacer cualquier otra cosa.
  if (!mqtt.connected()) conectarMQTT();

  // mqtt.loop() procesa los mensajes entrantes del broker y llama a callbackMQTT()
  // cuando llega alguno. Debe llamarse en cada iteración del loop.
  mqtt.loop();

  // Revisar si se presionó algún botón
  leerBotones();

  // Avanzar el patrón del buzzer si está sonando (no bloqueante)
  manejarBuzzer();

  // Revisar si expiró el tiempo de una pantalla de info dentro del menú
  manejarInfoMenu();

  // En modo normal: actualizar la LCD cada segundo para que el contador
  // regresivo se vea fluido. También reverificar el buzzer por si el
  // precio cambió entre mensajes MQTT (en caso de datos retenidos).
  if (modoActual == MODO_NORMAL) {
    if (millis() - ultima_actualizacion_lcd >= 1000) {
      ultima_actualizacion_lcd = millis();
      actualizarLCD();
      verificarBuzzer();
    }
  }
}
