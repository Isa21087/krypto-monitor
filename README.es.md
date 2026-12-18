
<p align="right">
  <a href="./README.md">English</a> | <b>Español</b>
</p>

# 📡 Krypto Monitor — Monitor de criptomonedas con MQTT

Sistema IoT que visualiza los precios de Bitcoin (BTC) y Solana (SOL) mediante un dispositivo físico construido con un NodeMCU ESP8266.

Los precios se consultan desde la API de CoinGecko cada 30 segundos y se distribuyen mediante MQTT utilizando el broker público HiveMQ.

## 📚 Contexto académico

- **Universidad:** Pontificia Universidad Javeriana
- **Carrera:** Ingeniería de Sistemas
- **Asignatura:** Comunicaciones y Redes
- **Periodo académico:** 2026-10
- **Tipo de proyecto:** Académico colaborativo
- **Equipo:** Dos estudiantes

## 🏗️ Arquitectura del sistema

```
CoinGecko API
     │
     │ HTTPS
     ▼
sensor_monedas.py ── MQTT ──► HiveMQ Broker ── MQTT ──► ESP8266
                                    ▲
                                    │ MQTT
                                    │
                             configurador.py
```

Los componentes del sistema intercambian datos mediante el broker MQTT, evitando conexiones directas entre ellos.

El dashboard web se comunica con el broker mediante MQTT sobre WebSocket.

## 🧩 Componentes

### Firmware — ESP8266

Archivo: `firmware_monitor/firmware_monitor.ino`

- Conexión a WiFi y HiveMQ.
- Suscripción a los tópicos de precios y configuración.
- Visualización de precios, tendencias, temporizador y cambios porcentuales en una pantalla LCD 16x2.
- Indicadores LED según la variación del precio.
- Alertas sonoras no bloqueantes mediante `millis()`.
- Selección de monedas mediante botones físicos.
- Menú de configuración en la pantalla LCD.
- Control de GPIO16 mediante registros de hardware.

### Publicador de precios y bot de Telegram

Archivo: `python/sensor_monedas.py`

- Consulta los precios de BTC y SOL mediante la API REST de CoinGecko.
- Publica información mediante MQTT con QoS 1 y mensajes retenidos.
- Ejecuta la publicación de precios y el bot de Telegram en hilos paralelos.
- Envía notificaciones según los umbrales configurados.
- Incluye menús interactivos y opciones de configuración.

### Configurador remoto

Archivo: `python/configurador.py`

Aplicación de consola que permite configurar el dispositivo sin necesidad de reprogramarlo.

Publica configuraciones en formato JSON mediante MQTT, incluyendo:

- Monedas asignadas a los botones.
- Límites de precio.
- Duración de alarmas.
- Umbrales de notificación.

### Dashboard web

Archivo: `dashboard/krypto_monitor_dashboard.html`

- Visualización de precios en tiempo real.
- Comunicación MQTT sobre WebSocket.
- Interfaz de configuración interactiva.
- Selector de idioma español e inglés.
- Visualización monetaria en USD y COP.

## 📡 Tópicos MQTT

| Tópico | Publicador | Suscriptor |
| --- | --- | --- |
| `cripto/precios/btc` | Publicador Python | ESP8266 |
| `cripto/precios/sol` | Publicador Python | ESP8266 |
| `cripto/config/monitor` | Configurador / Bot | ESP8266 y publicador Python |

## 🔌 Hardware

| Componente | Pin ESP8266 | GPIO |
| --- | --- | --- |
| LED verde | D5 | GPIO14 |
| LED rojo | D6 | GPIO12 |
| LED blanco | D0 | GPIO16 |
| Buzzer activo | D4 | GPIO2 |
| Botón 1 | D3 | GPIO0 |
| Botón 2 | D7 | GPIO13 |
| LCD SDA | D2 | GPIO4 |
| LCD SCL | D1 | GPIO5 |

El costo aproximado de los componentes durante el desarrollo del proyecto fue de $69.000 COP.

## 📂 Estructura del repositorio

```
krypto-monitor/
├── dashboard/
│   └── krypto_monitor_dashboard.html
├── docs/
│   └── informe_final_proyecto2redes.pdf
├── firmware_monitor/
│   └── firmware_monitor.ino
├── python/
│   ├── configurador.py
│   └── sensor_monedas.py
├── README.md
└── README.es.md
```

## 🚀 Instalación y ejecución

### Dependencias de Python

```bash
pip install paho-mqtt==1.6.1
pip install requests
pip install python-telegram-bot
```

El proyecto utiliza la versión 1.6.1 de `paho-mqtt` debido a las diferencias en las firmas de las funciones de retorno entre versiones.

### Librerías de Arduino

Instalar mediante el Library Manager de Arduino IDE:

- PubSubClient — Nick O'Leary
- LiquidCrystal I2C — versión 1.1.2
- ArduinoJson — versión 6.x

### Clonar el repositorio

```bash
git clone https://github.com/Isa21087/krypto-monitor.git
cd krypto-monitor
```

### Ejecutar el sistema

Desde la raíz del repositorio:

```bash
# Terminal 1 — Servidor HTTP del dashboard
python3 -m http.server 8080

# Terminal 2 — Publicador de precios y bot de Telegram
python3 python/sensor_monedas.py

# Terminal 3 — Configurador remoto (opcional)
python3 python/configurador.py
```

Abrir el dashboard en:

http://localhost:8080/dashboard/krypto_monitor_dashboard.html

Cargar el firmware en el ESP8266 utilizando Arduino IDE.

## 🔔 Patrones de alertas sonoras

| Patrón | Evento | Secuencia |
| --- | --- | --- |
| `BUZZER_SUBIO` | Incremento del precio | Tres sonidos cortos |
| `BUZZER_BAJO` | Disminución del precio | Dos sonidos largos |
| `BUZZER_LIMITE` | Límite de precio alcanzado | Dos sonidos cortos y uno largo |

Los patrones son no bloqueantes, permitiendo que el firmware continúe procesando mensajes MQTT y actualizando la pantalla.

## 🛠️ Tecnologías

- C++ / Arduino
- Python 3.13
- MQTT
- ESP8266
- HiveMQ
- CoinGecko API
- Telegram Bot API
- WebSocket
- I2C
- ArduinoJson
- paho-mqtt
- HTML, CSS y JavaScript

## 🔐 Seguridad

Configurar las credenciales propias de WiFi y Telegram de manera local. No publicar contraseñas, tokens ni claves reales dentro del repositorio.

El sistema utiliza un broker MQTT público con fines de demostración académica. No está diseñado para utilizarse en entornos de producción.

## 📄 Documentación

[Informe final del proyecto](./docs/informe_final_proyecto2redes.pdf)

---

Desarrollado colaborativamente para la asignatura Comunicaciones y Redes de la Pontificia Universidad Javeriana.
