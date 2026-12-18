# Krypto Monitor — Real-Time Cryptocurrency Monitor with MQTT

IoT system that displays live Bitcoin (BTC) and Solana (SOL) prices on a physical device built with a NodeMCU ESP8266. Prices are fetched from the CoinGecko API every 30 seconds and distributed via MQTT through the HiveMQ public broker.

Built for the Communications and Networks course at Pontificia Universidad Javeriana (2026-10).

---

## System Architecture

```
CoinGecko API
     │
     │ HTTPS
     ▼
sensor_monedas.py ──── MQTT (publish) ────► HiveMQ Broker ──── MQTT (subscribe) ────► ESP8266
                                                  │
                                                  │ MQTT (publish)
                                                  ▲
                                           configurador.py
```

Three components communicate exclusively through the broker. No direct connections between them.

---

## Components

### `firmware_monitor.ino` — ESP8266 Firmware

- Connects to WiFi and HiveMQ on startup
- Subscribes to `cripto/precios/btc`, `cripto/precios/sol`, `cripto/config/monitor`
- Shows price, trend arrow, countdown timer, and % change on a 16x2 LCD
- Green LED: price went up / Red LED: price went down / White LED: no change
- Non-blocking buzzer with 3 rhythmic patterns using `millis()` (never uses `delay()`)
- Physical buttons switch between monitored coins
- Hold both buttons 2s to open an LCD navigation menu (5 options, 10s timeout)
- GPIO16 controlled via hardware registers (`GP16E`/`GP16O`) since it does not support `digitalWrite()`

### `sensor_monedas.py` — Price Publisher + Telegram Bot

- Fetches BTC and SOL prices from CoinGecko REST API every 30 seconds
- Publishes to MQTT with QoS 1 and `retain=True`
- Runs price publishing and Telegram bot in parallel threads
- Sends Telegram alerts when price change exceeds configured threshold
- Bot supports 15 currencies, price limits, silent hours, and interactive menus

### `configurador.py` — Remote Configuration Tool

- Console app to configure the physical device without reprogramming it
- Sends a JSON payload to `cripto/config/monitor` with QoS 1 and `retain=True`
- Parameters: coin per button, buzzer price limits, alarm duration, Telegram alert threshold

### `krypto_monitor_dashboard.html` — Web Dashboard

- Standalone HTML file, no server required (served with `python -m http.server 8080`)
- Connects to HiveMQ via MQTT over WebSocket (port 8884)
- Shows live prices, interactive configuration modal, ES/EN toggle, USD/COP switch

---

## MQTT Topics

| Topic                   | Publisher                      | Subscriber                 |
| ----------------------- | ------------------------------ | -------------------------- |
| `cripto/precios/btc`    | sensor_monedas.py              | ESP8266                    |
| `cripto/precios/sol`    | sensor_monedas.py              | ESP8266                    |
| `cripto/config/monitor` | configurador.py / Telegram bot | ESP8266, sensor_monedas.py |

---

## Hardware

| Component     | ESP8266 Pin | GPIO   |
| ------------- | ----------- | ------ |
| Green LED     | D5          | GPIO14 |
| Red LED       | D6          | GPIO12 |
| White LED     | D0          | GPIO16 |
| Active buzzer | D4          | GPIO2  |
| Button 1      | D3          | GPIO0  |
| Button 2      | D7          | GPIO13 |
| LCD SDA (I2C) | D2          | GPIO4  |
| LCD SCL (I2C) | D1          | GPIO5  |

Total component cost: ~$69,000 COP (NodeMCU ESP8266 V3, LCD 16x2 I2C, buzzer, LEDs, buttons, resistors).

---

## Setup

### Python dependencies

```bash
pip install paho-mqtt==1.6.1
pip install requests
pip install python-telegram-bot
```

> Use `paho-mqtt==1.6.1` specifically. Version 2.x changed the callback signatures and is incompatible with this code.

### Arduino libraries (via Library Manager)

- `PubSubClient` by Nick O'Leary
- `LiquidCrystal I2C` v1.1.2 by Frank de Brabander
- `ArduinoJson` v6.x by Benoit Blanchon

```bash
# Terminal 1 — HTTP server for the dashboard
python3 -m http.server 8080

# Terminal 2 — Price publisher and Telegram bot
python3 python/sensor_monedas.py

# Terminal 3 (optional) — Remote configurator
python3 python/configurador.py
```

Open the dashboard at:

http://localhost:8080/dashboard/krypto_monitor_dashboard.html

Configure your own WiFi and Telegram credentials locally.
Never commit real credentials to the repository.

> This project uses a public MQTT broker for academic
> demonstration purposes and is not designed for production use.

## Buzzer Patterns

| Pattern         | Trigger             | Sequence                            |
| --------------- | ------------------- | ----------------------------------- |
| `BUZZER_SUBIO`  | Price went up       | 3 short beeps (80ms ON / 80ms OFF)  |
| `BUZZER_BAJO`   | Price went down     | 2 long beeps (400ms ON / 200ms OFF) |
| `BUZZER_LIMITE` | Price limit reached | ta-ta-TAAA (100ms, 100ms, 600ms)    |

All patterns are non-blocking. The firmware keeps processing MQTT messages and updating the LCD while the buzzer sounds.

---

## Tech Stack

`C++ (Arduino)` `Python 3.13` `MQTT` `ESP8266` `HiveMQ` `CoinGecko API` `Telegram Bot API` `WebSocket` `I2C` `ArduinoJson` `paho-mqtt`
