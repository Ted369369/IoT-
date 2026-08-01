/*
 * Copy this file to config.h and fill in real values.
 * config.h is listed in .gitignore -- credentials must never be committed.
 */

#pragma once

// ---- identity -------------------------------------------------------------

#define AETHER_DEVICE_ID          "ESP-CLIMATE-01"
#define AETHER_DEVICE_KIND        "climate"
#define AETHER_FIRMWARE_VERSION   "1.0.0"

// ---- Wi-Fi ----------------------------------------------------------------

#define AETHER_WIFI_SSID          "your-ssid"
#define AETHER_WIFI_PASSWORD      "your-password"

// Optional second network -- handy when the venue Wi-Fi is unreliable and you
// fall back to a phone hotspot. Comment both lines out to disable.
#define AETHER_WIFI_SSID_FALLBACK      "hotspot-ssid"
#define AETHER_WIFI_PASSWORD_FALLBACK  "hotspot-password"

// ---- MQTT -----------------------------------------------------------------

#define AETHER_MQTT_HOST          "192.168.1.10"
#define AETHER_MQTT_PORT          1883
#define AETHER_MQTT_USERNAME      ""      // "" for anonymous brokers
#define AETHER_MQTT_PASSWORD      ""
#define AETHER_MQTT_TLS           0       // 1 for port 8883 / cloud brokers
#define AETHER_TOPIC_ROOT         "aether"

// ---- hardware -------------------------------------------------------------

#define AETHER_I2C_SDA            D2
#define AETHER_I2C_SCL            D1
#define AETHER_BME280_ADDRESS     0x76    // 0x77 on some breakouts

// ---- behaviour ------------------------------------------------------------

// Mutable at runtime via {"interval_ms": 5000} on the cmd topic.
static unsigned long publishIntervalMs = 5000;
