// Copy to site_config.h (gitignored) and fill in. Never commit the real file.
#pragma once

#define SITE_WIFI_SSID      "your-ssid"
#define SITE_WIFI_PASS      "your-wifi-password"

// The camera connects straight to the VPS (port 1883 is open for the home IP).
#define SITE_MQTT_URI       "mqtt://your-vps-address:1883"
#define SITE_MQTT_USER      "polarcam"
#define SITE_MQTT_PASS      "camera-broker-password"
#define SITE_TOPIC_PREFIX   "polar/cam"          // polard listens on <prefix>/presence

#define SITE_HOSTNAME       "polard-cam"
// Login for the camera's web page (snapshot, settings, firmware update). Empty password = no login.
#define SITE_WEB_USER       "admin"
#define SITE_WEB_PASS       "change-me"
