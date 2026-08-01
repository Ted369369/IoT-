/*
 * Aether sensor node -- ESP8266 + BME280 (or any I2C sensor you swap in).
 *
 * Publishes JSON telemetry to  aether/dev/<DEVICE_ID>/telemetry
 * Retains a status document on  aether/dev/<DEVICE_ID>/status  (LWT-backed)
 * Subscribes to downlink cmds on aether/dev/<DEVICE_ID>/cmd
 *
 * Copy config.example.h to config.h and fill in your credentials.  config.h is
 * gitignored so secrets never reach the repository.
 *
 * Libraries (Arduino Library Manager):
 *   - PubSubClient        by Nick O'Leary
 *   - ArduinoJson (v6)    by Benoit Blanchon
 *   - Adafruit BME280 + Adafruit Unified Sensor
 */

#include <ESP8266WiFi.h>
#include <ESP8266WiFiMulti.h>
#include <PubSubClient.h>
#include <ArduinoJson.h>
#include <Wire.h>
#include <Adafruit_Sensor.h>
#include <Adafruit_BME280.h>

#include "config.h"

#if AETHER_MQTT_TLS
#include <WiFiClientSecure.h>
#endif

// ---------------------------------------------------------------- globals --

ESP8266WiFiMulti wifiMulti;
WiFiClient netClient;
#if AETHER_MQTT_TLS
WiFiClientSecure tlsClient;
PubSubClient mqtt(tlsClient);
#else
PubSubClient mqtt(netClient);
#endif

Adafruit_BME280 bme;
bool sensorReady = false;

char topicTelemetry[96];
char topicStatus[96];
char topicCmd[96];

unsigned long lastPublish = 0;
unsigned long lastReconnectAttempt = 0;
uint32_t bootCount = 0;

// ------------------------------------------------------------------ setup --

void buildTopics() {
  snprintf(topicTelemetry, sizeof(topicTelemetry), "%s/dev/%s/telemetry", AETHER_TOPIC_ROOT, AETHER_DEVICE_ID);
  snprintf(topicStatus, sizeof(topicStatus), "%s/dev/%s/status", AETHER_TOPIC_ROOT, AETHER_DEVICE_ID);
  snprintf(topicCmd, sizeof(topicCmd), "%s/dev/%s/cmd", AETHER_TOPIC_ROOT, AETHER_DEVICE_ID);
}

void connectWifi() {
  WiFi.mode(WIFI_STA);
  WiFi.hostname(AETHER_DEVICE_ID);
  wifiMulti.addAP(AETHER_WIFI_SSID, AETHER_WIFI_PASSWORD);
#ifdef AETHER_WIFI_SSID_FALLBACK
  wifiMulti.addAP(AETHER_WIFI_SSID_FALLBACK, AETHER_WIFI_PASSWORD_FALLBACK);
#endif

  Serial.print(F("wifi: connecting"));
  uint8_t attempts = 0;
  while (wifiMulti.run() != WL_CONNECTED && attempts < 60) {
    delay(500);
    Serial.print('.');
    attempts++;
  }
  Serial.println();

  if (WiFi.status() != WL_CONNECTED) {
    // Scanning on failure makes "wrong SSID" vs "wrong password" obvious.
    Serial.println(F("wifi: FAILED -- visible networks:"));
    int found = WiFi.scanNetworks();
    for (int i = 0; i < found; i++) {
      Serial.printf("  %-32s ch%-3d %ddBm %s\n",
                    WiFi.SSID(i).c_str(), WiFi.channel(i), WiFi.RSSI(i),
                    WiFi.encryptionType(i) == ENC_TYPE_NONE ? "open" : "secured");
    }
    return;
  }
  Serial.printf("wifi: %s  ip=%s  rssi=%d\n",
                WiFi.SSID().c_str(), WiFi.localIP().toString().c_str(), WiFi.RSSI());
}

void publishStatus(bool online) {
  StaticJsonDocument<256> doc;
  doc["online"] = online;
  doc["fw"] = AETHER_FIRMWARE_VERSION;
  doc["kind"] = AETHER_DEVICE_KIND;
  doc["ip"] = WiFi.localIP().toString();
  doc["ssid"] = WiFi.SSID();
  doc["boot"] = bootCount;

  char payload[256];
  size_t length = serializeJson(doc, payload, sizeof(payload));
  mqtt.publish(topicStatus, (const uint8_t *)payload, length, true /* retained */);
}

void onCommand(char *topic, byte *payload, unsigned int length) {
  StaticJsonDocument<256> doc;
  if (deserializeJson(doc, payload, length) != DeserializationError::Ok) {
    Serial.println(F("cmd: malformed JSON"));
    return;
  }

  if (doc["identify"] | false) {
    for (int i = 0; i < 6; i++) {
      digitalWrite(LED_BUILTIN, i % 2 == 0 ? LOW : HIGH);
      delay(120);
    }
    digitalWrite(LED_BUILTIN, HIGH);
  }
  if (doc.containsKey("interval_ms")) {
    // Rate changes are applied on the next loop iteration.
    publishIntervalMs = doc["interval_ms"].as<unsigned long>();
    Serial.printf("cmd: interval -> %lu ms\n", publishIntervalMs);
  }
  if (doc["reboot"] | false) {
    Serial.println(F("cmd: rebooting"));
    publishStatus(false);
    delay(200);
    ESP.restart();
  }
}

bool connectMqtt() {
  Serial.print(F("mqtt: connecting... "));
#if AETHER_MQTT_TLS
  tlsClient.setInsecure();  // replace with setTrustAnchors() for production
#endif
  mqtt.setServer(AETHER_MQTT_HOST, AETHER_MQTT_PORT);
  mqtt.setCallback(onCommand);
  mqtt.setBufferSize(512);

  StaticJsonDocument<96> lwt;
  lwt["online"] = false;
  lwt["fw"] = AETHER_FIRMWARE_VERSION;
  char willPayload[96];
  serializeJson(lwt, willPayload, sizeof(willPayload));

  bool ok = mqtt.connect(AETHER_DEVICE_ID, AETHER_MQTT_USERNAME, AETHER_MQTT_PASSWORD,
                         topicStatus, 1, true, willPayload);
  if (!ok) {
    Serial.printf("failed (state=%d)\n", mqtt.state());
    return false;
  }
  Serial.println(F("ok"));
  mqtt.subscribe(topicCmd, 1);
  publishStatus(true);
  return true;
}

void setup() {
  pinMode(LED_BUILTIN, OUTPUT);
  digitalWrite(LED_BUILTIN, HIGH);
  Serial.begin(115200);
  delay(200);
  Serial.println();
  Serial.printf("\nAether node %s (fw %s)\n", AETHER_DEVICE_ID, AETHER_FIRMWARE_VERSION);

  buildTopics();

  Wire.begin(AETHER_I2C_SDA, AETHER_I2C_SCL);
  sensorReady = bme.begin(AETHER_BME280_ADDRESS);
  Serial.println(sensorReady ? F("sensor: BME280 ready") : F("sensor: NOT FOUND -- publishing diagnostics only"));

  connectWifi();
  connectMqtt();
}

// ------------------------------------------------------------------- loop --

void publishTelemetry() {
  StaticJsonDocument<384> doc;
  JsonObject metrics = doc.createNestedObject("metrics");

  if (sensorReady) {
    metrics["temp"] = round(bme.readTemperature() * 100) / 100.0;
    metrics["humidity"] = round(bme.readHumidity() * 10) / 10.0;
    metrics["pressure"] = round(bme.readPressure() / 100.0 * 100) / 100.0;
  }
  metrics["rssi"] = WiFi.RSSI();
  metrics["heap"] = ESP.getFreeHeap();
  metrics["uptime_s"] = millis() / 1000;

  doc["fw"] = AETHER_FIRMWARE_VERSION;

  char payload[384];
  size_t length = serializeJson(doc, payload, sizeof(payload));
  if (!mqtt.publish(topicTelemetry, (const uint8_t *)payload, length, false)) {
    Serial.println(F("publish: FAILED"));
  }
}

void loop() {
  if (WiFi.status() != WL_CONNECTED) {
    connectWifi();
    return;
  }

  if (!mqtt.connected()) {
    unsigned long now = millis();
    if (now - lastReconnectAttempt > 5000) {
      lastReconnectAttempt = now;
      connectMqtt();
    }
    return;
  }

  mqtt.loop();

  unsigned long now = millis();
  if (now - lastPublish >= publishIntervalMs) {
    lastPublish = now;
    digitalWrite(LED_BUILTIN, LOW);
    publishTelemetry();
    digitalWrite(LED_BUILTIN, HIGH);
  }
}
