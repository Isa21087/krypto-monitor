# configurador.py
#
# Este archivo es la herramienta de configuración remota del sistema.
# Desde acá el usuario puede cambiar qué monedas muestra el dispositivo físico,
# a qué precio debe sonar el buzzer, y qué tan sensibles son las alertas de Telegram.
# Todo se hace desde la consola, sin tocar el ESP8266 ni reprogramarlo.
# El truco es que la configuración se envía por MQTT al mismo broker al que
# está conectado el dispositivo, y él la recibe automáticamente.

import json                      # Necesario para empaquetar la configuración como JSON antes de enviarla.
                                 # El ESP8266 espera recibir un JSON, no texto plano.
import paho.mqtt.client as mqtt  # Librería para conectarse al broker MQTT y publicar mensajes.
                                 # Usamos la versión 1.6.1 específicamente porque la 2.x
                                 # cambió su API y es incompatible con cómo está escrito este código.

# ─── Datos de conexión al broker ─────────────────────────────────────────────
# HiveMQ es el intermediario (broker) entre este programa y el ESP8266.
# Es público y gratuito, no necesita usuario ni contraseña.
# El puerto 1883 es el estándar de MQTT sin cifrado.
MQTT_BROKER  = "broker.hivemq.com"
MQTT_PORT    = 1883

# Este es el nombre con el que este programa se identifica ante el broker.
# Si dos clientes usan el mismo ID al mismo tiempo, el broker desconecta al primero.
MQTT_CLIENT  = "configurador_01"

# El tópico es como el "canal" al que se envía el mensaje.
# El ESP8266 está suscrito a este canal y recibe todo lo que se publique aquí.
TOPIC_CONFIG = "cripto/config/monitor"

# ─── Monedas que el usuario puede elegir ─────────────────────────────────────
# Solo BTC y SOL tienen precios publicándose activamente en el sistema,
# pero el configurador acepta más por si en el futuro se amplía.
MONEDAS_DISPONIBLES = ["BTC", "SOL", "ETH", "XRP", "BNB", "ADA", "DOGE"]

# ─── Estado de la conexión ───────────────────────────────────────────────────
# Esta variable se actualiza automáticamente cuando el broker confirma
# que la conexión fue exitosa. Se usa para verificar antes de enviar
# que realmente hay conexión activa.
conectado = False


# ─── Qué pasa cuando el broker responde a nuestra conexión ───────────────────
def on_connect(client, userdata, flags, rc):
    # Esta función la llama automáticamente la librería paho cuando el broker
    # responde al intento de conexión. rc == 0 significa que todo salió bien.
    # Si rc es cualquier otro número, algo falló (credenciales, red, etc.).
    global conectado
    if rc == 0:
        conectado = True
        print("[MQTT] Conectado al broker HiveMQ.")
    else:
        print(f"[MQTT] Error de conexion, codigo: {rc}")

def on_disconnect(client, userdata, rc):
    # La librería también avisa cuando se pierde la conexión.
    # Actualizamos el flag para que el resto del código sepa que ya no hay conexión.
    global conectado
    conectado = False


# ─── Funciones para pedirle datos al usuario ─────────────────────────────────

def pedir_moneda(boton):
    # Le pregunta al usuario qué moneda quiere asignar a cada botón del dispositivo.
    # El loop se repite hasta que el usuario escriba una moneda válida.
    # .upper() convierte lo que escriba a mayúsculas para que "btc", "BTC" y "Btc"
    # sean equivalentes y no generen errores.
    print(f"\nMonedas disponibles: {', '.join(MONEDAS_DISPONIBLES)}")
    while True:
        moneda = input(f"Moneda para el boton {boton}: ").strip().upper()
        if moneda in MONEDAS_DISPONIBLES:
            return moneda
        print(f"  Moneda no valida. Elige entre: {', '.join(MONEDAS_DISPONIBLES)}")

def pedir_limite(moneda):
    # Le pregunta al usuario a qué precio debe sonar el buzzer para esa moneda.
    # Si el usuario no escribe nada y presiona Enter, devuelve -1.0.
    # El -1.0 es la señal que entiende el firmware del ESP8266 para "sin límite".
    # Si escribe algo, valida que sea un número positivo antes de aceptarlo.
    while True:
        entrada = input(f"Precio limite para {moneda} (Enter para sin limite): ").strip()
        if entrada == "":
            return -1.0
        try:
            valor = float(entrada)
            if valor > 0:
                return valor
            print("  El valor debe ser mayor a 0.")
        except ValueError:
            # Si el usuario escribe letras o símbolos, float() lanza ValueError.
            # En lugar de crashear, mostramos el error y pedimos de nuevo.
            print("  Ingresa un numero valido. Ejemplo: 95000")

def pedir_duracion():
    # Pregunta cuántos segundos debe durar la alarma sonora.
    # El rango permitido es 1 a 60 segundos. Si no escribe nada, se usa 5s por defecto.
    # Se usa int() y no float() porque los segundos deben ser enteros.
    while True:
        entrada = input("Duracion de la alarma en segundos (Enter para 5s): ").strip()
        if entrada == "":
            return 5
        try:
            valor = int(entrada)
            if 1 <= valor <= 60:
                return valor
            print("  El valor debe estar entre 1 y 60 segundos.")
        except ValueError:
            print("  Ingresa un numero entero. Ejemplo: 10")

def pedir_porcentaje():
    # Pregunta qué tan grande debe ser el cambio de precio para que
    # sensor_monedas.py envíe una alerta por Telegram.
    # Este valor no lo usa directamente el ESP8266; lo usa sensor_monedas.py
    # cuando recibe esta configuración por el tópico MQTT.
    # El mínimo es 0.1% para evitar alertas por fluctuaciones insignificantes.
    while True:
        entrada = input("Porcentaje de cambio para alerta Telegram (Enter para 2.0%): ").strip()
        if entrada == "":
            return 2.0
        try:
            valor = float(entrada)
            if 0.1 <= valor <= 100:
                return valor
            print("  El valor debe estar entre 0.1 y 100.")
        except ValueError:
            print("  Ingresa un numero valido. Ejemplo: 2.5")


# ─── Función principal ────────────────────────────────────────────────────────

def main():
    print("=" * 50)
    print("   CONFIGURADOR - Monitor de Criptomonedas")
    print("=" * 50)

    # Crear el cliente MQTT y asignarle las funciones que se van a llamar
    # automáticamente cuando se conecte o desconecte del broker.
    client = mqtt.Client(client_id=MQTT_CLIENT)
    client.on_connect    = on_connect
    client.on_disconnect = on_disconnect

    print(f"\nConectando a {MQTT_BROKER}:{MQTT_PORT}...")
    try:
        # connect() inicia la conexión con el broker.
        client.connect(MQTT_BROKER, MQTT_PORT, keepalive=60)

        # loop_start() lanza un hilo en segundo plano que procesa los eventos
        # de red de la librería. Sin esto, on_connect() nunca se ejecutaría
        # y el flag 'conectado' nunca cambiaría a True.
        client.loop_start()

        import time
        # Esperamos 2 segundos para darle tiempo al hilo de red de procesar
        # la respuesta del broker y actualizar el flag 'conectado'.
        time.sleep(2)

        if not conectado:
            print("No se pudo conectar al broker. Verifica tu conexion a internet.")
            return
    except Exception as e:
        print(f"Error de conexion: {e}")
        return

    # Recopilar la configuración que el usuario quiere enviar al dispositivo.
    print("\n--- Configuracion de monedas ---")
    moneda1 = pedir_moneda(1)
    moneda2 = pedir_moneda(2)

    # Las dos monedas deben ser distintas porque cada botón físico
    # del dispositivo muestra una moneda diferente. Si fueran iguales,
    # los dos botones harían lo mismo y uno sobraría.
    while moneda1 == moneda2:
        print("  Las dos monedas deben ser diferentes.")
        moneda2 = pedir_moneda(2)

    print("\n--- Limites de precio para el buzzer ---")
    print("  (Deja en blanco para desactivar la alarma de esa moneda)")
    limite1 = pedir_limite(moneda1)
    limite2 = pedir_limite(moneda2)

    print("\n--- Configuracion de la alarma ---")
    duracion = pedir_duracion()

    print("\n--- Alerta por Telegram ---")
    print("  (Porcentaje de cambio de precio que dispara una notificacion)")
    alerta_porcentaje = pedir_porcentaje()

    # Mostrar un resumen antes de enviar para que el usuario confirme
    # que todo quedó como quería. Así se evitan errores de tipeo.
    print("\n" + "=" * 50)
    print("   RESUMEN DE CONFIGURACION")
    print("=" * 50)
    print(f"  Boton 1: {moneda1}  |  Limite: {'$' + str(limite1) if limite1 > 0 else 'Sin limite'}")
    print(f"  Boton 2: {moneda2}  |  Limite: {'$' + str(limite2) if limite2 > 0 else 'Sin limite'}")
    print(f"  Duracion alarma: {duracion}s")
    print(f"  Alerta Telegram: {alerta_porcentaje}% de cambio")
    print("=" * 50)

    confirmacion = input("\nEnviar esta configuracion al dispositivo? (s/n): ").strip().lower()

    if confirmacion != "s":
        # Si el usuario no confirma, cerramos la conexión limpiamente y salimos.
        print("Configuracion cancelada.")
        client.loop_stop()
        client.disconnect()
        return

    # Construir el diccionario con todos los parámetros y convertirlo a JSON.
    # El ESP8266 usa la librería ArduinoJson para leer este mensaje,
    # por eso el formato y los nombres de los campos deben coincidir exactamente
    # con los que el firmware espera ("moneda1", "limite1", etc.).
    config = {
        "moneda1": moneda1,
        "moneda2": moneda2,
        "limite1": limite1,        # -1.0 significa que el buzzer está desactivado para esa moneda
        "limite2": limite2,
        "duracion": duracion,
        "alerta_porcentaje": alerta_porcentaje
    }

    payload = json.dumps(config)  # Convierte el diccionario a texto JSON listo para enviar

    # Publicar la configuración en el broker con QoS 1 y retain=True.
    # QoS 1 significa que el broker confirma que recibió el mensaje,
    # lo que da más garantía que QoS 0 (dispara y olvida).
    # retain=True le dice al broker que guarde este mensaje y lo entregue
    # automáticamente al ESP8266 aunque se haya desconectado en ese momento,
    # o cuando se reinicie en el futuro. Así la config persiste sin reprogramar.
    resultado = client.publish(TOPIC_CONFIG, payload, qos=1, retain=True)

    if resultado.rc == 0:
        print("\nConfiguracion enviada exitosamente al dispositivo.")
        print("El monitor se actualizara en los proximos segundos.")
    else:
        print("\nError al enviar la configuracion.")

    # Detener el hilo de red y cerrar la conexión antes de salir.
    # Sin esto la conexión quedaría abierta y el programa no terminaría limpiamente.
    client.loop_stop()
    client.disconnect()
    print("\nSesion terminada.")

# Esta línea hace que main() solo se ejecute si corremos este archivo directamente
# con "python configurador.py". Si alguien lo importara como módulo desde otro
# script, main() no se ejecutaría automáticamente.
if __name__ == "__main__":
    main()