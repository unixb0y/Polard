// Wi-Fi (station, reconnects forever) + MQTT to the polard broker.
//   <prefix>/presence  NEAR | LEAVE   retained; Last Will = LEAVE, so polard never keeps a stale "cat"
//   <prefix>/state     JSON status    retained, every 30 s and on presence changes
#pragma once

void net_start();
bool net_wifi_up();
bool net_mqtt_up();
void net_publish_presence(bool cat);
void net_publish_state();
