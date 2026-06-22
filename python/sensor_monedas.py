# sensor_monedas.py
#
# Este es el componente central del sistema. Hace tres cosas al mismo tiempo:
#
#   1. Cada 30 segundos consulta los precios de BTC y SOL a la API pública
#      de CoinGecko y los publica al broker HiveMQ por MQTT, para que el
#      ESP8266 los reciba y los muestre en la pantalla LCD.
#
#   2. Escucha el tópico de configuración MQTT para saber si el Configurador
#      cambió algo, y se mantiene sincronizado con esos cambios.
#
#   3. Corre un bot de Telegram que permite consultar precios, configurar
#      alertas del buzzer y controlar el dispositivo desde el celular,
#      todo en tiempo real.
#
# La publicación MQTT y el bot de Telegram corren en hilos separados para
# que ninguno bloquee al otro. Si el bot se cuelga esperando un mensaje,
# los precios siguen publicándose, y viceversa.

import time          # Para pausar 30 segundos entre cada consulta a CoinGecko
import json          # Para convertir la configuración a JSON antes de enviarla por MQTT
import threading     # Para correr la publicación MQTT y el bot de Telegram en paralelo
import requests      # Para hacer las peticiones HTTP a CoinGecko y a la API de Telegram
from datetime import datetime  # Para mostrar la hora en los mensajes y alertas

import paho.mqtt.client as mqtt  # Librería MQTT. Usamos la versión 1.6.1 obligatoriamente.
                                 # La versión 2.x cambió su API y rompe este código.

# Estas son las partes del framework python-telegram-bot que usamos para el bot
from telegram import Update, InlineKeyboardMarkup, InlineKeyboardButton
from telegram.ext import (
    Application,          # El objeto principal que gestiona todo el bot
    CommandHandler,       # Para manejar comandos como /start, /precio, /alerta
    CallbackQueryHandler, # Para manejar cuando el usuario toca un botón inline
    ConversationHandler,  # Para manejar flujos de varios pasos, como pedirle un número al usuario
    MessageHandler,       # Para manejar cuando el usuario escribe texto libre
    filters,              # Para filtrar qué tipo de mensajes maneja cada función
    ContextTypes          # Para el tipado de los parámetros de los handlers
)

# ─── Datos de conexión al broker MQTT ────────────────────────────────────────
# Usamos HiveMQ porque es público, gratuito y no requiere registro.
# El puerto 1883 es MQTT estándar sin cifrado. Los precios de cripto son
# datos públicos, así que no necesitamos cifrado en este proyecto.
MQTT_BROKER  = "broker.hivemq.com"
MQTT_PORT    = 1883
MQTT_CLIENT  = "sensor_monedas_01"  # Nombre único con el que nos identificamos ante el broker

# Los tópicos son los "canales" del sistema MQTT.
# sensor_monedas publica los precios en btc y sol.
# Se suscribe a config para recibir cambios del Configurador.
TOPIC_BTC    = "cripto/precios/btc"
TOPIC_SOL    = "cripto/precios/sol"
TOPIC_CONFIG = "cripto/config/monitor"

# ─── Datos del bot de Telegram ────────────────────────────────────────────────
# El token identifica a nuestro bot ante la API de Telegram.
# El chat ID es el destinatario de las alertas automáticas de precio.
TELEGRAM_TOKEN   = "TU_TOKEN_TELEGRAM"
TELEGRAM_CHAT_ID = "TU_CHAT_ID"
DASHBOARD_URL    = "http://172.18.1.149:8080/krypto_monitor_dashboard.html"  # IP local del PC

# ─── Monedas disponibles en el bot ───────────────────────────────────────────
# El bot puede mostrar precios en estas monedas consultando CoinGecko
# con el parámetro correspondiente. Esto es solo para el bot de Telegram;
# el dispositivo físico solo trabaja con USD.
MONEDAS_SOPORTADAS = [
    "usd", "cop", "eur", "gbp", "jpy", "brl", "mxn", "ars",
    "cad", "aud", "chf", "cny", "inr", "krw", "sgd"
]

# Símbolo de cada moneda para mostrar los precios bien formateados en Telegram
SIMBOLOS = {
    "usd": "$", "cop": "$", "eur": "€", "gbp": "£", "jpy": "¥",
    "brl": "R$", "mxn": "$", "ars": "$", "cad": "CA$", "aud": "A$",
    "chf": "Fr", "cny": "¥", "inr": "₹", "krw": "₩", "sgd": "S$"
}

# ─── Estados del flujo de conversación del bot ───────────────────────────────
# Cuando el bot le pide al usuario que escriba un valor (como un precio límite),
# el ConversationHandler necesita saber en qué paso del flujo está.
# Estas constantes son los nombres de esos pasos.
ESPERANDO_LIMITE   = 1  # El bot espera que el usuario escriba un precio
ESPERANDO_HORARIO  = 2  # El bot espera que el usuario escriba un rango de horas

# ─── Estado global del sistema ────────────────────────────────────────────────
# Este diccionario centraliza toda la información dinámica del sistema.
# Al tenerla en un solo lugar, tanto el hilo de publicación MQTT como
# el bot de Telegram pueden leer y escribir los mismos datos sin problemas.
estado = {
    # Últimos precios recibidos de CoinGecko en USD
    "precios": {"BTC": None, "SOL": None},

    # Precios del ciclo anterior. Se usan para calcular si el precio cambió
    # lo suficiente como para enviar una alerta por Telegram.
    "precios_anteriores": {"BTC": None, "SOL": None},

    # Porcentaje mínimo de cambio para disparar una alerta por Telegram.
    # Si BTC cambia menos del 2%, no se notifica al usuario.
    "alerta_porcentaje": 2.0,

    # Copia de la configuración que tiene el dispositivo físico en este momento.
    # Se actualiza cuando el Configurador envía cambios o cuando el usuario
    # cambia algo desde el bot de Telegram.
    "config_monitor": {
        "moneda1": "BTC",
        "moneda2": "SOL",
        "limite1": -1.0,   # -1.0 significa que el buzzer está desactivado para esa moneda
        "limite2": -1.0,
        "duracion": 5,
        "alerta_porcentaje": 2.0
    },

    # Rango de horas en el que no se envían alertas de Telegram.
    # None significa que las alertas están activas todo el tiempo.
    "horario_silencio": None,

    # Hora del último precio publicado, para mostrarlo en el comando /estado
    "ultimo_precio_ts": None,

    # Marca de tiempo hasta la cual no debemos consultar CoinGecko.
    # Se activa cuando la API nos responde con error 429 (demasiadas peticiones).
    # El tier gratuito de CoinGecko tiene un límite de consultas por minuto.
    "rate_limit_hasta": 0,

    # Caché de precios en monedas distintas a USD (COP, EUR, etc.).
    # Evita consultar CoinGecko cada vez que alguien pide el precio en otra moneda.
    # Cada entrada guarda el precio y cuándo se obtuvo, y expira a los 2 minutos.
    "cache_tasas": {}
}

# Cliente MQTT global, se inicializa cuando arranca el hilo de publicación
mqtt_client    = None
mqtt_conectado = False


# ─── Funciones de apoyo ───────────────────────────────────────────────────────

def en_horario_silencio():
    # Verifica si ahora mismo estamos dentro del horario de silencio configurado.
    # Funciona con rangos que cruzan la medianoche, como "22:00 a 07:00".
    # La comparación de strings HH:MM funciona porque el orden alfabético
    # coincide con el orden cronológico en ese formato.
    h = estado["horario_silencio"]
    if h is None:
        return False  # No hay horario configurado, nunca está en silencio
    ahora = datetime.now().strftime("%H:%M")
    inicio, fin = h["inicio"], h["fin"]
    if inicio <= fin:
        return inicio <= ahora <= fin  # Rango normal: ej. 08:00 a 22:00
    return ahora >= inicio or ahora <= fin  # Rango que cruza medianoche: ej. 22:00 a 07:00

def obtener_precios_api(moneda_vs="usd"):
    # Consulta los precios de BTC y SOL a la API de CoinGecko.
    # La URL que usa es exactamente esta:
    # https://api.coingecko.com/api/v3/simple/price?ids=bitcoin,solana&vs_currencies=usd
    # Se puede verificar abriéndola en el navegador: devuelve un JSON con los precios reales.
    #
    # Si la API responde con error 429 (rate limit), esperamos 60 segundos antes
    # de intentar de nuevo, para no seguir generando errores.
    # Si hay cualquier otro problema de red, devolvemos None sin detener el sistema.
    if time.time() < estado["rate_limit_hasta"]:
        return None, None  # Todavía en período de espera por rate limit

    url = "https://api.coingecko.com/api/v3/simple/price"
    params = {"ids": "bitcoin,solana", "vs_currencies": moneda_vs}
    try:
        r = requests.get(url, params=params, timeout=10)
        if r.status_code == 200:
            datos = r.json()
            # La API devuelve algo como: {"bitcoin": {"usd": 76699}, "solana": {"usd": 84.97}}
            return datos["bitcoin"][moneda_vs], datos["solana"][moneda_vs]
        elif r.status_code == 429:
            print("[CoinGecko] Rate limit. Esperando 60s.")
            estado["rate_limit_hasta"] = time.time() + 60  # No consultar por 60 segundos
            return None, None
        else:
            print(f"[CoinGecko] Error {r.status_code}")
            return None, None
    except Exception as e:
        print(f"[CoinGecko] Excepcion: {e}")
        return None, None

def obtener_precios_con_cache(moneda_vs):
    # Versión inteligente de obtener_precios_api que evita consultas innecesarias.
    #
    # Para USD: los precios ya están en el estado (se actualizan cada 30s en el loop),
    # así que los devuelve directamente sin llamar a la API.
    #
    # Para otras monedas (COP, EUR, etc.): guarda el resultado en caché por 2 minutos.
    # Si alguien pide el precio en COP dos veces seguidas, la segunda vez
    # usa el dato guardado y no hace una nueva petición a CoinGecko.
    if moneda_vs == "usd":
        return estado["precios"]["BTC"], estado["precios"]["SOL"]

    cache = estado["cache_tasas"].get(moneda_vs)
    if cache and (time.time() - cache["ts"]) < 120:
        return cache["btc"], cache["sol"]  # El dato tiene menos de 2 minutos, usarlo

    # La caché expiró o no existe: consultar la API y guardar el resultado
    btc, sol = obtener_precios_api(moneda_vs)
    if btc is not None:
        estado["cache_tasas"][moneda_vs] = {"btc": btc, "sol": sol, "ts": time.time()}
    return btc, sol

def enviar_telegram_sync(mensaje):
    # Envía un mensaje de Telegram usando la API HTTP directamente,
    # sin pasar por el framework python-telegram-bot.
    # Se usa para las alertas automáticas que se generan en el hilo de publicación,
    # donde no tenemos acceso al objeto del bot del framework.
    # parse_mode="HTML" permite usar etiquetas como <b> (negrita) y <code> (código).
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    try:
        requests.post(url, data={
            "chat_id": TELEGRAM_CHAT_ID,
            "text": mensaje,
            "parse_mode": "HTML"
        }, timeout=10)
    except Exception as e:
        print(f"[Telegram] Excepcion: {e}")

def publicar_precio(topic, precio):
    # Publica un precio en el broker MQTT si hay conexión activa.
    # QoS 1 garantiza que el broker confirme que recibió el mensaje.
    # retain=True hace que el broker guarde el último precio publicado
    # y lo entregue automáticamente al ESP8266 cuando se conecte o reconecte,
    # sin tener que esperar el siguiente ciclo de 30 segundos.
    if mqtt_client and mqtt_conectado:
        mqtt_client.publish(topic, str(precio), qos=1, retain=True)
        print(f"[MQTT] Publicado en {topic}: {precio}")

def publicar_config():
    # Publica la configuración actual al broker para que el ESP8266 la reciba.
    # Se llama cada vez que el usuario cambia algo desde el bot de Telegram,
    # para que el dispositivo físico se actualice de inmediato.
    if mqtt_client and mqtt_conectado:
        payload = json.dumps(estado["config_monitor"])
        mqtt_client.publish(TOPIC_CONFIG, payload, qos=1, retain=True)
        print(f"[MQTT] Config publicada.")

def formatear_precio(valor, moneda):
    # Formatea un número como precio con el símbolo y convención de cada moneda.
    # No todas las monedas usan el mismo formato:
    # - COP, JPY, KRW no tienen decimales (no tiene sentido decir $314,523,000.50 COP)
    # - COP, EUR, BRL usan punto para miles y coma para decimales (convención europea)
    #   Ejemplo BTC en COP: $314.523.000 (sin decimales, punto de miles)
    #   Ejemplo BTC en EUR: €71.234,50 (decimales con coma)
    # - USD y otras usan coma para miles y punto para decimales (convención anglosajona)
    #   Ejemplo BTC en USD: $76,606.00
    simbolo = SIMBOLOS.get(moneda, "$")
    sin_decimales = {"cop", "jpy", "krw", "inr", "cny"}
    punto_miles   = {"cop", "eur", "brl", "mxn", "ars"}

    if moneda in sin_decimales:
        entero = int(round(valor))
        if moneda in punto_miles:
            formateado = f"{entero:,}".replace(",", ".")  # Python usa coma; reemplazar por punto
        else:
            formateado = f"{entero:,}"
        return f"{simbolo}{formateado}"
    else:
        if moneda in punto_miles:
            partes  = f"{valor:,.2f}".split(".")
            entero  = partes[0].replace(",", ".")
            decimal = partes[1]
            return f"{simbolo}{entero},{decimal}"
        else:
            return f"{simbolo}{valor:,.2f}"

def texto_precios(moneda):
    # Genera el texto completo con los precios de BTC y SOL en la moneda pedida,
    # listo para enviarse como mensaje de Telegram.
    # Si la moneda no es USD, agrega cuántos segundos tienen los datos en caché
    # para que el usuario sepa si la información es muy reciente o no.
    btc, sol = obtener_precios_con_cache(moneda)
    ahora = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
    if btc is None:
        return "⚠️ Precio no disponible. Intenta en 1 minuto."
    fuente = ""
    if moneda != "usd":
        cache = estado["cache_tasas"].get(moneda)
        if cache:
            edad = int(time.time() - cache["ts"])
            fuente = f"\n<i>Datos con {edad}s de antigüedad</i>"
    return (
        f"💰 <b>Precios actuales — {moneda.upper()}</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"₿  BTC <code>{formatear_precio(btc, moneda)}</code>\n"
        f"◎  SOL <code>{formatear_precio(sol, moneda)}</code>\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"🕐 {ahora}{fuente}"
    )


# ─── Teclados de botones inline del bot ──────────────────────────────────────
# Cada función construye un teclado de botones para una pantalla del bot.
# El callback_data de cada botón es la cadena que recibe cb_menu()
# cuando el usuario lo toca, para saber qué acción ejecutar.

def teclado_menu_principal():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("💰 Precios",            callback_data="menu_precios")],
        [InlineKeyboardButton("🔔 Alertas buzzer",     callback_data="menu_alertas")],
        [InlineKeyboardButton("📟 Configurar LCD",     callback_data="menu_lcd")],
        [InlineKeyboardButton("📊 Estado del sistema", callback_data="menu_estado")],
        [InlineKeyboardButton("🖥 Abrir Dashboard",    url=DASHBOARD_URL)],  # Este abre el navegador directamente
    ])

def teclado_precios():
    # Botones organizados en filas de 3 para que quepan bien en el celular
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🇺🇸 USD", callback_data="precio_usd"),
            InlineKeyboardButton("🇨🇴 COP", callback_data="precio_cop"),
            InlineKeyboardButton("🇪🇺 EUR", callback_data="precio_eur"),
        ],
        [
            InlineKeyboardButton("🇬🇧 GBP", callback_data="precio_gbp"),
            InlineKeyboardButton("🇯🇵 JPY", callback_data="precio_jpy"),
            InlineKeyboardButton("🇧🇷 BRL", callback_data="precio_brl"),
        ],
        [
            InlineKeyboardButton("🇲🇽 MXN", callback_data="precio_mxn"),
            InlineKeyboardButton("🇦🇷 ARS", callback_data="precio_ars"),
            InlineKeyboardButton("🇨🇳 CNY", callback_data="precio_cny"),
        ],
        [InlineKeyboardButton("⬅️ Volver", callback_data="volver_menu")],
    ])

def teclado_alertas():
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("₿ Alerta BTC", callback_data="alerta_BTC"),
            InlineKeyboardButton("◎ Alerta SOL", callback_data="alerta_SOL"),
        ],
        [InlineKeyboardButton("🔕 Quitar alerta BTC", callback_data="quitar_alerta_BTC")],
        [InlineKeyboardButton("🔕 Quitar alerta SOL", callback_data="quitar_alerta_SOL")],
        [InlineKeyboardButton("⬅️ Volver", callback_data="volver_menu")],
    ])

def teclado_lcd():
    # Muestra las monedas que tiene asignadas cada botón del dispositivo en este momento
    config = estado["config_monitor"]
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(f"Botón 1 — {config['moneda1']}  (cambiar)", callback_data="lcd_btn1")],
        [InlineKeyboardButton(f"Botón 2 — {config['moneda2']}  (cambiar)", callback_data="lcd_btn2")],
        [InlineKeyboardButton("⬅️ Volver", callback_data="volver_menu")],
    ])

def teclado_lcd_moneda(boton):
    # El parámetro boton ("btn1" o "btn2") se mete dentro del callback_data
    # para que cb_menu() sepa cuál botón del dispositivo físico hay que cambiar
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("₿ BTC", callback_data=f"lcd_set_{boton}_BTC"),
            InlineKeyboardButton("◎ SOL", callback_data=f"lcd_set_{boton}_SOL"),
        ],
        [InlineKeyboardButton("⬅️ Volver", callback_data="menu_lcd")],
    ])

def teclado_horario():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🔇 Configurar horario silencio", callback_data="horario_set")],
        [InlineKeyboardButton("🔔 Quitar horario silencio",     callback_data="horario_off")],
        [InlineKeyboardButton("⬅️ Volver",                     callback_data="menu_estado")],
    ])


# ─── Callbacks de la conexión MQTT ────────────────────────────────────────────

def on_connect(client, userdata, flags, rc):
    # La librería paho llama esta función automáticamente cuando el broker
    # responde a nuestra conexión. Si rc es 0, conectó bien.
    # Al conectar, nos suscribimos al tópico de configuración para recibir
    # los cambios que envíe el Configurador externo.
    # La condición 'not mqtt_conectado' evita suscribirse dos veces si el
    # cliente se reconecta automáticamente después de una caída.
    global mqtt_conectado
    if rc == 0 and not mqtt_conectado:
        mqtt_conectado = True
        print("[MQTT] Conectado al broker HiveMQ.")
        client.subscribe(TOPIC_CONFIG)
    elif rc != 0:
        mqtt_conectado = False

def on_disconnect(client, userdata, rc):
    # Paho avisa cuando se pierde la conexión. Actualizamos el flag.
    global mqtt_conectado
    mqtt_conectado = False

def on_message(client, userdata, msg):
    # Se ejecuta cuando llega un mensaje en el tópico de configuración.
    # Actualiza el estado local para que el bot de Telegram refleje
    # la misma configuración que tiene el dispositivo físico.
    if msg.topic == TOPIC_CONFIG:
        try:
            config = json.loads(msg.payload.decode())
            estado["config_monitor"].update(config)
            # alerta_porcentaje también vive en el nivel raíz del estado,
            # así que hay que actualizarlo por separado
            if "alerta_porcentaje" in config:
                estado["alerta_porcentaje"] = float(config["alerta_porcentaje"])
            print(f"[Config] Recibida: {config}")
        except Exception as e:
            print(f"[Config] Error: {e}")

def verificar_alerta(moneda, precio_actual):
    # Compara el precio actual con el del ciclo anterior.
    # Si el cambio supera el porcentaje configurado y no estamos en horario
    # de silencio, envía una alerta por Telegram.
    #
    # Esta función se llama ANTES de actualizar precios_anteriores.
    # Eso es intencional: así la comparación es siempre entre el ciclo actual
    # y el inmediatamente anterior, no acumulada desde el inicio.
    anterior = estado["precios_anteriores"].get(moneda)
    if anterior is None:
        return  # Primera ejecución: no hay precio anterior con qué comparar
    cambio = ((precio_actual - anterior) / anterior) * 100
    if abs(cambio) >= estado["alerta_porcentaje"]:
        if en_horario_silencio():
            return  # No enviar alerta en horario de silencio
        flecha = "📈" if cambio > 0 else "📉"
        direccion = "subió" if cambio > 0 else "bajó"
        ahora = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
        enviar_telegram_sync(
            f"{flecha} <b>Alerta de precio — {moneda}</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"El precio <b>{direccion} {abs(cambio):.2f}%</b>\n\n"
            f"Anterior: <code>${anterior:,.2f} USD</code>\n"
            f"Actual:   <code>${precio_actual:,.2f} USD</code>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"🕐 {ahora}"
        )


# ─── Comandos del bot de Telegram ─────────────────────────────────────────────
# Cada función maneja un comando específico que el usuario puede escribir.
# Son funciones async porque el framework usa asyncio para manejar
# múltiples usuarios sin bloquear el programa.

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # Responde al comando /start con un saludo y el menú principal
    nombre = update.effective_user.first_name or "trader"
    await update.message.reply_text(
        f"👋 Hola, <b>{nombre}</b>. Bienvenido a <b>Krypto Monitor</b>.\n"
        f"━━━━━━━━━━━━━━━━━━\n\n"
        f"Estoy monitoreando <b>BTC</b> y <b>SOL</b> en tiempo real y\n"
        f"enviando los precios al dispositivo físico cada 30s.\n\n"
        f"Usa el menú para navegar o escribe /ayuda.\n"
        f"━━━━━━━━━━━━━━━━━━",
        parse_mode="HTML",
        reply_markup=teclado_menu_principal()
    )

async def cmd_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # Muestra el menú principal con todos los botones disponibles
    await update.message.reply_text(
        "🪙 <b>Krypto Monitor</b> — ¿Qué quieres hacer?",
        parse_mode="HTML",
        reply_markup=teclado_menu_principal()
    )

async def cmd_ayuda(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # Lista todos los comandos del bot con ejemplos de uso
    await update.message.reply_text(
        "🪙 <b>Krypto Monitor</b> — Comandos disponibles\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "💰 <b>Precios</b>\n"
        "/precio — BTC y SOL en USD\n"
        "/precio COP — En otra moneda\n"
        "<i>Monedas: usd cop eur gbp jpy brl mxn ars cad aud chf cny inr krw sgd</i>\n\n"
        "🔔 <b>Alertas del buzzer</b>\n"
        "/alerta BTC 95000 — Limite para BTC\n"
        "/alerta SOL 200 — Limite para SOL\n\n"
        "📟 <b>Configurar LCD</b>\n"
        "/moneda BTC — Boton 1 del dispositivo\n"
        "/moneda2 SOL — Boton 2 del dispositivo\n\n"
        "🔇 <b>Horario silencio</b>\n"
        "/horario 22:00 07:00 — Silencia en ese rango\n"
        "/horario off — Desactiva el silencio\n\n"
        "📊 <b>Sistema</b>\n"
        "/estado — Ver estado completo\n"
        "/menu — Abrir menú interactivo\n"
        "/ayuda — Esta lista\n"
        "━━━━━━━━━━━━━━━━━━",
        parse_mode="HTML"
    )

async def cmd_precio(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # Muestra los precios actuales de BTC y SOL.
    # Si el usuario escribió /precio COP, context.args contiene ["COP"]
    # y se usan esos datos. Si no escribió nada, se usa USD por defecto.
    moneda = "usd"
    if context.args:
        moneda = context.args[0].lower()
        if moneda not in MONEDAS_SOPORTADAS:
            await update.message.reply_text(
                f"⚠️ Moneda no soportada.\nOpciones: {', '.join(MONEDAS_SOPORTADAS)}"
            )
            return
    await update.message.reply_text(texto_precios(moneda), parse_mode="HTML")

async def cmd_alerta(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # Configura el precio límite del buzzer para una moneda desde Telegram.
    # Uso: /alerta BTC 95000
    # Actualiza la configuración local y la publica al broker para que
    # el ESP8266 la reciba y aplique de inmediato.
    if len(context.args) < 2:
        await update.message.reply_text("Uso: /alerta BTC 95000")
        return
    moneda = context.args[0].upper()
    try:
        limite = float(context.args[1])
    except ValueError:
        await update.message.reply_text("⚠️ El valor debe ser un número. Ejemplo: /alerta BTC 95000")
        return
    if moneda == estado["config_monitor"]["moneda1"]:
        estado["config_monitor"]["limite1"] = limite
    elif moneda == estado["config_monitor"]["moneda2"]:
        estado["config_monitor"]["limite2"] = limite
    else:
        await update.message.reply_text(
            f"⚠️ {moneda} no está en el monitor.\n"
            f"Monedas activas: {estado['config_monitor']['moneda1']} y {estado['config_monitor']['moneda2']}"
        )
        return
    publicar_config()
    await update.message.reply_text(
        f"🔔 <b>Limite configurado — {moneda}</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"Precio limite: <code>${limite:,.2f} USD</code>\n"
        f"El buzzer sonará cuando el precio alcance ese valor.\n"
        f"━━━━━━━━━━━━━━━━━━",
        parse_mode="HTML"
    )

async def cmd_moneda(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # Cambia la moneda asignada al botón 1 del dispositivo físico.
    # Actualiza el estado y publica la nueva configuración al broker.
    if not context.args:
        await update.message.reply_text("Uso: /moneda BTC")
        return
    moneda = context.args[0].upper()
    estado["config_monitor"]["moneda1"] = moneda
    publicar_config()
    await update.message.reply_text(
        f"📟 <b>Boton 1 actualizado</b>\nAhora muestra: <code>{moneda}</code>",
        parse_mode="HTML"
    )

async def cmd_moneda2(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # Cambia la moneda asignada al botón 2 del dispositivo físico.
    if not context.args:
        await update.message.reply_text("Uso: /moneda2 SOL")
        return
    moneda = context.args[0].upper()
    estado["config_monitor"]["moneda2"] = moneda
    publicar_config()
    await update.message.reply_text(
        f"📟 <b>Boton 2 actualizado</b>\nAhora muestra: <code>{moneda}</code>",
        parse_mode="HTML"
    )

async def cmd_horario(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # Configura o desactiva el horario en que no se envían alertas por Telegram.
    # Útil para no recibir notificaciones de madrugada.
    # Uso: /horario 22:00 07:00  →  silencia de 10pm a 7am
    #      /horario off          →  desactiva el silencio
    if not context.args:
        await update.message.reply_text("Uso: /horario 22:00 07:00 o /horario off")
        return
    if context.args[0].lower() == "off":
        estado["horario_silencio"] = None
        await update.message.reply_text(
            "🔔 <b>Horario silencio desactivado</b>\nEl buzzer responderá a todas las alertas.",
            parse_mode="HTML"
        )
        return
    if len(context.args) < 2:
        await update.message.reply_text("Uso: /horario 22:00 07:00")
        return
    estado["horario_silencio"] = {"inicio": context.args[0], "fin": context.args[1]}
    await update.message.reply_text(
        f"🔇 <b>Horario silencio activado</b>\n"
        f"De <code>{context.args[0]}</code> a <code>{context.args[1]}</code>\n"
        f"El buzzer no sonará en ese rango.",
        parse_mode="HTML"
    )

async def cmd_estado(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # Muestra un resumen completo del sistema: precios actuales, qué monedas
    # están en el dispositivo, los límites del buzzer y el estado del silencio.
    config = estado["config_monitor"]
    silencio = estado["horario_silencio"]
    btc = estado["precios"].get("BTC")
    sol = estado["precios"].get("SOL")
    ahora = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
    lim1 = f"${config['limite1']:,.0f}" if config['limite1'] > 0 else "sin límite"
    lim2 = f"${config['limite2']:,.0f}" if config['limite2'] > 0 else "sin límite"
    rango = f"{silencio['inicio']} a {silencio['fin']}" if silencio else "desactivado"
    en_silencio = "🔇 Sí" if en_horario_silencio() else "🔔 No"
    await update.message.reply_text(
        "📊 <b>Estado del sistema</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "💰 <b>Precios</b>\n"
        f"₿  BTC  <code>{'${:,.2f}'.format(btc) if btc else 'sin datos'}</code>\n"
        f"◎  SOL  <code>{'${:,.2f}'.format(sol) if sol else 'sin datos'}</code>\n\n"
        "📟 <b>Dispositivo LCD</b>\n"
        f"Boton 1: <code>{config['moneda1']}</code> — limite: <code>{lim1}</code>\n"
        f"Boton 2: <code>{config['moneda2']}</code> — limite: <code>{lim2}</code>\n\n"
        "🔔 <b>Alertas Telegram</b>\n"
        f"Horario silencio: <code>{rango}</code>\n"
        f"En silencio ahora: {en_silencio}\n\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"🕐 {ahora}",
        parse_mode="HTML"
    )


# ─── Handler central de botones inline ───────────────────────────────────────

async def cb_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # Esta función recibe todos los clics en botones inline del bot.
    # El campo data contiene el callback_data del botón que tocó el usuario,
    # y con eso decidimos qué pantalla mostrar o qué acción ejecutar.
    #
    # query.answer() debe llamarse siempre primero para que Telegram
    # quite el indicador de carga del botón en el celular.
    #
    # query.edit_message_text() reemplaza el mensaje anterior en lugar
    # de enviar uno nuevo, así el chat no se llena de mensajes.
    #
    # Algunos casos retornan ESPERANDO_LIMITE o ESPERANDO_HORARIO.
    # Eso le indica al ConversationHandler que el siguiente mensaje de texto
    # del usuario debe ir a recibir_limite() o recibir_horario().
    query = update.callback_query
    await query.answer()  # Confirmar a Telegram que el clic fue procesado
    data = query.data     # La cadena del callback_data del botón tocado

    if data == "volver_menu":
        await query.edit_message_text(
            "🪙 <b>Krypto Monitor</b> — ¿Qué quieres hacer?",
            parse_mode="HTML",
            reply_markup=teclado_menu_principal()
        )

    elif data == "menu_precios":
        await query.edit_message_text(
            "💰 <b>Precios</b> — Elige la moneda",
            parse_mode="HTML",
            reply_markup=teclado_precios()
        )

    elif data.startswith("precio_"):
        # El callback_data tiene formato "precio_usd", "precio_cop", etc.
        # Extraemos la moneda del sufijo y la pasamos a texto_precios()
        moneda = data.split("_")[1]
        await query.edit_message_text(
            texto_precios(moneda),
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🔄 Actualizar", callback_data=data)],  # Reusar el mismo callback para refrescar
                [InlineKeyboardButton("⬅️ Volver", callback_data="menu_precios")],
            ])
        )

    elif data == "menu_alertas":
        config = estado["config_monitor"]
        lim1 = f"${config['limite1']:,.0f}" if config['limite1'] > 0 else "sin límite"
        lim2 = f"${config['limite2']:,.0f}" if config['limite2'] > 0 else "sin límite"
        await query.edit_message_text(
            f"🔔 <b>Alertas del buzzer</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"BTC: <code>{lim1}</code>\n"
            f"SOL: <code>{lim2}</code>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"¿Para cuál moneda quieres configurar la alerta?",
            parse_mode="HTML",
            reply_markup=teclado_alertas()
        )

    elif data.startswith("quitar_alerta_"):
        # Desactiva el límite de una moneda poniéndolo en -1.0 y publica el cambio
        moneda = data.split("_")[2]
        if moneda == estado["config_monitor"]["moneda1"]:
            estado["config_monitor"]["limite1"] = -1.0
        else:
            estado["config_monitor"]["limite2"] = -1.0
        publicar_config()
        await query.edit_message_text(
            f"🔕 <b>Alerta de {moneda} desactivada</b>\n"
            f"El buzzer no sonará por precio de {moneda}.",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("⬅️ Volver", callback_data="menu_alertas")],
            ])
        )

    elif data.startswith("alerta_"):
        # Guardamos en context.user_data para qué moneda se está configurando,
        # porque el usuario va a escribir el valor en el siguiente mensaje
        moneda = data.split("_")[1]
        context.user_data["alerta_moneda"] = moneda
        precio_actual = estado["precios"].get(moneda)
        referencia = f"\nPrecio actual: <code>${precio_actual:,.2f} USD</code>" if precio_actual else ""
        await query.edit_message_text(
            f"🔔 <b>Alerta para {moneda}</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"Escribe el precio límite en USD.{referencia}\n\n"
            f"<i>Solo el número, sin símbolos ni letras.\n"
            f"Ejemplo: si BTC está en $103,000 y quieres\n"
            f"que suene al llegar a $105,000, escribe:\n"
            f"<b>105000</b></i>",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("❌ Cancelar", callback_data="menu_alertas")],
            ])
        )
        return ESPERANDO_LIMITE  # Le decimos al ConversationHandler que espere un número

    elif data == "menu_lcd":
        config = estado["config_monitor"]
        await query.edit_message_text(
            f"📟 <b>Configurar LCD</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"Botón 1 muestra: <code>{config['moneda1']}</code>\n"
            f"Botón 2 muestra: <code>{config['moneda2']}</code>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"¿Cuál botón quieres cambiar?",
            parse_mode="HTML",
            reply_markup=teclado_lcd()
        )

    elif data == "lcd_btn1":
        await query.edit_message_text(
            "📟 <b>Botón 1</b> — Elige la moneda a mostrar",
            parse_mode="HTML",
            reply_markup=teclado_lcd_moneda("btn1")
        )

    elif data == "lcd_btn2":
        await query.edit_message_text(
            "📟 <b>Botón 2</b> — Elige la moneda a mostrar",
            parse_mode="HTML",
            reply_markup=teclado_lcd_moneda("btn2")
        )

    elif data.startswith("lcd_set_"):
        # El callback_data tiene formato "lcd_set_btn1_BTC"
        # Lo separamos para saber qué botón y qué moneda cambiar
        partes = data.split("_")
        boton  = partes[2]   # "btn1" o "btn2"
        moneda = partes[3]   # "BTC" o "SOL"
        if boton == "btn1":
            estado["config_monitor"]["moneda1"] = moneda
        else:
            estado["config_monitor"]["moneda2"] = moneda
        publicar_config()  # Enviar la nueva config al ESP8266 por MQTT
        num = "1" if boton == "btn1" else "2"
        await query.edit_message_text(
            f"📟 <b>Botón {num} actualizado</b>\n"
            f"Ahora muestra: <code>{moneda}</code>\n\n"
            f"El LCD se actualizará en los próximos segundos.",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("⬅️ Volver a LCD",   callback_data="menu_lcd")],
                [InlineKeyboardButton("🏠 Menú principal", callback_data="volver_menu")],
            ])
        )

    elif data == "menu_estado":
        config = estado["config_monitor"]
        silencio = estado["horario_silencio"]
        btc = estado["precios"].get("BTC")
        sol = estado["precios"].get("SOL")
        ahora = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
        lim1 = f"${config['limite1']:,.0f}" if config['limite1'] > 0 else "sin límite"
        lim2 = f"${config['limite2']:,.0f}" if config['limite2'] > 0 else "sin límite"
        rango = f"{silencio['inicio']} a {silencio['fin']}" if silencio else "desactivado"
        en_silencio = "🔇 Sí" if en_horario_silencio() else "🔔 No"
        await query.edit_message_text(
            "📊 <b>Estado del sistema</b>\n"
            "━━━━━━━━━━━━━━━━━━\n\n"
            "💰 <b>Precios</b>\n"
            f"₿  BTC  <code>{'${:,.2f}'.format(btc) if btc else 'sin datos'}</code>\n"
            f"◎  SOL  <code>{'${:,.2f}'.format(sol) if sol else 'sin datos'}</code>\n\n"
            "📟 <b>Dispositivo LCD</b>\n"
            f"Boton 1: <code>{config['moneda1']}</code> — limite: <code>{lim1}</code>\n"
            f"Boton 2: <code>{config['moneda2']}</code> — limite: <code>{lim2}</code>\n\n"
            "🔔 <b>Alertas Telegram</b>\n"
            f"Horario silencio: <code>{rango}</code>\n"
            f"En silencio ahora: {en_silencio}\n\n"
            "━━━━━━━━━━━━━━━━━━\n"
            f"🕐 {ahora}",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🔄 Actualizar",       callback_data="menu_estado")],
                [InlineKeyboardButton("🔇 Horario silencio", callback_data="menu_horario")],
                [InlineKeyboardButton("⬅️ Volver",           callback_data="volver_menu")],
            ])
        )

    elif data == "menu_horario":
        silencio = estado["horario_silencio"]
        actual = f"{silencio['inicio']} a {silencio['fin']}" if silencio else "no configurado"
        await query.edit_message_text(
            f"🔇 <b>Horario silencio</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"Estado actual: <code>{actual}</code>\n"
            f"━━━━━━━━━━━━━━━━━━",
            parse_mode="HTML",
            reply_markup=teclado_horario()
        )

    elif data == "horario_off":
        estado["horario_silencio"] = None
        await query.edit_message_text(
            "🔔 <b>Horario silencio desactivado</b>\n"
            "El buzzer responderá a todas las alertas.",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("⬅️ Volver", callback_data="menu_horario")],
            ])
        )

    elif data == "horario_set":
        await query.edit_message_text(
            "🔇 <b>Configurar horario silencio</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "Escribe el rango en este formato:\n\n"
            "<code>HH:MM HH:MM</code>\n\n"
            "<i>Ejemplo: para silenciar de 10pm a 7am escribe:\n"
            "<b>22:00 07:00</b></i>",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("❌ Cancelar", callback_data="menu_horario")],
            ])
        )
        return ESPERANDO_HORARIO  # Esperar que el usuario escriba el rango horario


# ─── Handlers de texto libre (ConversationHandler) ────────────────────────────

async def recibir_limite(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # Se ejecuta cuando el ConversationHandler está en estado ESPERANDO_LIMITE
    # y el usuario escribe un mensaje de texto.
    # Limpia el texto de símbolos ($, comas) para tolerar entradas como
    # "$105,000" además del formato simple "105000".
    # Si el valor no es válido, vuelve a ESPERANDO_LIMITE para pedir de nuevo.
    # Si es válido, actualiza la config y la publica al broker.
    texto = update.message.text.strip()
    moneda = context.user_data.get("alerta_moneda", "BTC")
    try:
        limite = float(texto.replace(",", "").replace("$", ""))
        if limite <= 0:
            raise ValueError
    except ValueError:
        await update.message.reply_text(
            "⚠️ Valor inválido. Escribe solo el número, sin símbolos.\n"
            "Ejemplo: <code>105000</code>",
            parse_mode="HTML"
        )
        return ESPERANDO_LIMITE  # Pedir de nuevo

    if moneda == estado["config_monitor"]["moneda1"]:
        estado["config_monitor"]["limite1"] = limite
    else:
        estado["config_monitor"]["limite2"] = limite
    publicar_config()

    await update.message.reply_text(
        f"🔔 <b>Alerta configurada — {moneda}</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"El buzzer sonará cuando {moneda} llegue a\n"
        f"<code>${limite:,.2f} USD</code>\n"
        f"━━━━━━━━━━━━━━━━━━",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🏠 Menú principal", callback_data="volver_menu")],
        ])
    )
    return ConversationHandler.END  # Terminar el flujo, volver al modo normal

async def recibir_horario(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # Se ejecuta cuando el ConversationHandler está en estado ESPERANDO_HORARIO.
    # Espera exactamente dos palabras separadas por espacio en formato HH:MM.
    # Si el formato es incorrecto, pide de nuevo.
    texto = update.message.text.strip()
    partes = texto.split()
    if len(partes) != 2:
        await update.message.reply_text(
            "⚠️ Formato incorrecto.\n"
            "Escribe dos horarios separados por espacio.\n"
            "Ejemplo: <code>22:00 07:00</code>",
            parse_mode="HTML"
        )
        return ESPERANDO_HORARIO  # Pedir de nuevo

    estado["horario_silencio"] = {"inicio": partes[0], "fin": partes[1]}
    await update.message.reply_text(
        f"🔇 <b>Horario silencio activado</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"De <code>{partes[0]}</code> a <code>{partes[1]}</code>\n"
        f"El buzzer no sonará en ese rango.\n"
        f"━━━━━━━━━━━━━━━━━━",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🏠 Menú principal", callback_data="volver_menu")],
        ])
    )
    return ConversationHandler.END

async def cancelar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # Cancela cualquier flujo de conversación activo si el usuario escribe /cancelar
    await update.message.reply_text("Operación cancelada.")
    return ConversationHandler.END


# ─── Loop de publicación MQTT ─────────────────────────────────────────────────

def loop_publicacion():
    # Esta función corre en un hilo separado para no bloquear el bot de Telegram.
    # Al ser daemon=True, se cierra automáticamente cuando el programa principal termina.
    #
    # Hace tres cosas en orden:
    #   1. Se conecta al broker MQTT y suscribe al tópico de configuración
    #   2. Envía el mensaje de inicio por Telegram
    #   3. Entra en el loop infinito: consultar CoinGecko → publicar → esperar 30s
    #
    # El orden dentro del loop importa: verificar_alerta() se llama ANTES
    # de actualizar precios_anteriores, para que la comparación sea entre
    # el precio nuevo y el del ciclo anterior, no acumulada desde el inicio.
    global mqtt_client
    mqtt_client = mqtt.Client(client_id=MQTT_CLIENT)
    mqtt_client.on_connect    = on_connect
    mqtt_client.on_disconnect = on_disconnect
    mqtt_client.on_message    = on_message

    print(f"[MQTT] Conectando a {MQTT_BROKER}:{MQTT_PORT}...")
    mqtt_client.connect(MQTT_BROKER, MQTT_PORT, keepalive=60)
    mqtt_client.loop_start()  # Lanza el hilo de red de paho en segundo plano
    time.sleep(2)             # Esperar a que on_connect() se ejecute y actualice el flag

    # Notificar al usuario por Telegram que el sistema arrancó
    url_api = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    try:
        requests.post(url_api, json={
            "chat_id": TELEGRAM_CHAT_ID,
            "text": (
                "🟢 <b>Krypto Monitor en linea</b>\n"
                "━━━━━━━━━━━━━━━━━━\n"
                "📡 Conectado a HiveMQ\n"
                "📊 Publicando BTC y SOL cada 30s\n"
                "━━━━━━━━━━━━━━━━━━\n"
                "Escribe /menu para abrir el menú interactivo."
            ),
            "parse_mode": "HTML",
            "reply_markup": {
                "inline_keyboard": [[
                    {"text": "🖥 Abrir Dashboard", "url": DASHBOARD_URL}
                ]]
            }
        }, timeout=10)
    except Exception as e:
        print(f"[Telegram] Error inicio: {e}")

    # Loop principal: consultar CoinGecko y publicar cada 30 segundos
    while True:
        btc, sol = obtener_precios_api("usd")
        if btc is not None:
            verificar_alerta("BTC", btc)                                    # Comparar con ciclo anterior
            estado["precios_anteriores"]["BTC"] = estado["precios"]["BTC"]  # Guardar el actual como anterior
            estado["precios"]["BTC"] = btc                                  # Actualizar al nuevo precio
            estado["ultimo_precio_ts"] = datetime.now().strftime("%H:%M:%S")
            publicar_precio(TOPIC_BTC, btc)                                 # Enviar al ESP8266
        if sol is not None:
            verificar_alerta("SOL", sol)
            estado["precios_anteriores"]["SOL"] = estado["precios"]["SOL"]
            estado["precios"]["SOL"] = sol
            publicar_precio(TOPIC_SOL, sol)
        time.sleep(30)  # Esperar 30 segundos antes de la siguiente consulta


# ─── Función principal ────────────────────────────────────────────────────────

def main():
    # Arranca el sistema en dos partes que corren en paralelo:
    #
    # 1. El hilo de publicación MQTT (loop_publicacion) corre en segundo plano
    #    y se encarga de consultar CoinGecko y publicar los precios cada 30s.
    #
    # 2. El bot de Telegram (app.run_polling) corre en el hilo principal
    #    y escucha los mensajes del usuario indefinidamente.
    #    run_polling() le pregunta a Telegram cada cierto tiempo si hay
    #    mensajes nuevos, sin necesitar un servidor público ni webhook.
    #
    # Si el hilo de publicación falla, el bot sigue funcionando.
    # Si el bot falla, los precios siguen publicándose.

    hilo = threading.Thread(target=loop_publicacion, daemon=True)
    hilo.start()

    # Construir la aplicación del bot con timeouts generosos
    # para evitar errores en conexiones lentas o inestables
    app = (
        Application.builder()
        .token(TELEGRAM_TOKEN)
        .connect_timeout(30)
        .read_timeout(30)
        .write_timeout(30)
        .build()
    )

    # El ConversationHandler maneja los flujos de varios pasos donde el bot
    # necesita que el usuario escriba un valor libre (no un botón).
    # entry_points: qué dispara el inicio del flujo (cualquier botón inline)
    # states: qué función maneja el texto del usuario en cada paso
    # fallbacks: cómo salir del flujo si el usuario escribe /cancelar
    conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(cb_menu)],
        states={
            ESPERANDO_LIMITE:  [MessageHandler(filters.TEXT & ~filters.COMMAND, recibir_limite)],
            ESPERANDO_HORARIO: [MessageHandler(filters.TEXT & ~filters.COMMAND, recibir_horario)],
        },
        fallbacks=[CommandHandler("cancelar", cancelar)],
        per_message=False,
    )

    # Registrar todos los comandos y el ConversationHandler en la aplicación.
    # El conv va al final para que los CommandHandler tengan prioridad
    # y no sean interceptados por el handler de botones.
    app.add_handler(CommandHandler("start",   cmd_start))
    app.add_handler(CommandHandler("menu",    cmd_menu))
    app.add_handler(CommandHandler("ayuda",   cmd_ayuda))
    app.add_handler(CommandHandler("precio",  cmd_precio))
    app.add_handler(CommandHandler("alerta",  cmd_alerta))
    app.add_handler(CommandHandler("moneda",  cmd_moneda))
    app.add_handler(CommandHandler("moneda2", cmd_moneda2))
    app.add_handler(CommandHandler("horario", cmd_horario))
    app.add_handler(CommandHandler("estado",  cmd_estado))
    app.add_handler(conv)

    print("[Telegram] Bot iniciado. Esperando comandos...")
    app.run_polling()  # Bloquea el hilo principal hasta que el programa se cierre

# Solo ejecutar main() si corremos este archivo directamente.
# Si alguien lo importara desde otro script, main() no se ejecutaría.
if __name__ == "__main__":
    main()