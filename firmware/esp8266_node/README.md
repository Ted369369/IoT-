# ESP8266 sensor node

Reference firmware for an Aether uplink node. One sketch covers every device
kind — the identity and sensor wiring live in `config.h`.

## Wiring (NodeMCU / Wemos D1 mini + BME280)

| BME280 | ESP8266 |
| ------ | ------- |
| VIN    | 3V3     |
| GND    | GND     |
| SDA    | D2 (GPIO4) |
| SCL    | D1 (GPIO5) |

The onboard LED blinks once per publish, and `{"identify": true}` on the
command topic blinks it six times so you can find a node in a rack.

## Build

1. Arduino IDE → Boards Manager → install **esp8266** by ESP8266 Community.
2. Library Manager → install `PubSubClient`, `ArduinoJson` (v6),
   `Adafruit BME280 Library`, `Adafruit Unified Sensor`.
3. `cp config.example.h config.h`, then fill in Wi-Fi and broker credentials.
4. Select your board, set flash size to `4MB (FS:2MB)`, upload at 115200 baud.

`config.h` is gitignored. Never commit it.

## Topics

| Direction | Topic | Retained | Payload |
| --------- | ----- | -------- | ------- |
| uplink    | `aether/dev/<id>/telemetry` | no  | `{"metrics": {...}, "fw": "1.0.0"}` |
| uplink    | `aether/dev/<id>/status`    | yes | `{"online": true, "ip": "...", "fw": "..."}` |
| downlink  | `aether/dev/<id>/cmd`       | no  | `{"identify": true}` / `{"interval_ms": 5000}` / `{"reboot": true}` |

The status topic is also registered as the MQTT Last Will, so an unplugged node
flips to `{"online": false}` without any server-side timeout logic.

## Troubleshooting

* **Never connects** — the sketch prints every visible SSID with channel, RSSI
  and encryption when association fails; a missing SSID means wrong band or
  out of range, a present SSID means wrong password.
* **`mqtt: failed (state=-2)`** — network reachable but broker refused the TCP
  connection: check host, port and firewall.
* **`state=5`** — bad username/password.
* **Sensor NOT FOUND** — try address `0x77`, and confirm SDA/SCL are not
  swapped. The node still publishes `rssi`, `heap` and `uptime_s`, which is
  enough to verify the pipeline before the sensor arrives.
