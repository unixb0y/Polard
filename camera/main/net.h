// Wi-Fi (station, reconnects forever) + MQTT to the polard broker, over TLS when SITE_MQTT_URI is mqtts://.
//   <prefix>/presence  NEAR | LEAVE   retained; Last Will = LEAVE, so polard never keeps a stale "cat"
//   <prefix>/state     JSON status    retained, every 30 s and on presence changes
//   photos and the live view: see photos.h
#pragma once
#include <stddef.h>
#include <stdint.h>

void net_start();
bool net_wifi_up();
bool net_mqtt_up();
bool net_tls();  // the broker URI is mqtts:// (server certificate checked against the built-in CA bundle)
void net_publish_presence(bool cat);
void net_publish_state();
// QoS 0, not retained. Blocks while sending; call it from the photo task only. False if not sent.
bool net_publish_jpeg(const char *topic, const uint8_t *jpg, size_t len);
