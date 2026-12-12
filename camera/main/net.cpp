#include "net.h"

#include <stdlib.h>
#include <string.h>

#include "detector.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "mqtt_client.h"
#include "site_config.h"
#include "status.h"

static const char *TAG = "net";
static const char *TOPIC_PRESENCE = SITE_TOPIC_PREFIX "/presence";
static const char *TOPIC_STATE = SITE_TOPIC_PREFIX "/state";

static esp_mqtt_client_handle_t s_mqtt;
static volatile bool s_wifi_up, s_mqtt_up, s_mqtt_started;
static esp_timer_handle_t s_retry;

static void on_mqtt(void *, esp_event_base_t, int32_t id, void *)
{
    if (id == MQTT_EVENT_CONNECTED) {
        s_mqtt_up = true;
        ESP_LOGI(TAG, "MQTT connected");
        // Replace the broker's retained value (maybe the Last Will) with the current state.
        net_publish_presence(detector_status().cat);
    } else if (id == MQTT_EVENT_DISCONNECTED) {
        if (s_mqtt_up) ESP_LOGW(TAG, "MQTT disconnected");
        s_mqtt_up = false;
    }
}

static void start_mqtt()
{
    esp_mqtt_client_config_t c = {};
    c.broker.address.uri = SITE_MQTT_URI;
    c.credentials.username = SITE_MQTT_USER;
    c.credentials.authentication.password = SITE_MQTT_PASS;
    c.credentials.client_id = SITE_HOSTNAME;
    c.session.keepalive = 30;
    c.session.last_will.topic = TOPIC_PRESENCE;
    c.session.last_will.msg = "LEAVE";
    c.session.last_will.qos = 1;
    c.session.last_will.retain = 1;
    c.network.reconnect_timeout_ms = 5000;
    s_mqtt = esp_mqtt_client_init(&c);
    esp_mqtt_client_register_event(s_mqtt, MQTT_EVENT_ANY, on_mqtt, nullptr);
    esp_mqtt_client_start(s_mqtt);
    s_mqtt_started = true;
}

static void on_wifi(void *, esp_event_base_t base, int32_t id, void *data)
{
    if (base == WIFI_EVENT && id == WIFI_EVENT_STA_START) {
        esp_wifi_connect();
    } else if (base == WIFI_EVENT && id == WIFI_EVENT_STA_DISCONNECTED) {
        if (s_wifi_up) ESP_LOGW(TAG, "Wi-Fi lost, reconnecting");
        s_wifi_up = false;
        esp_timer_start_once(s_retry, 2000 * 1000);  // don't block the event loop
    } else if (base == IP_EVENT && id == IP_EVENT_STA_GOT_IP) {
        auto *e = (ip_event_got_ip_t *)data;
        ESP_LOGI(TAG, "Wi-Fi up, IP " IPSTR, IP2STR(&e->ip_info.ip));
        s_wifi_up = true;
        if (!s_mqtt_started) start_mqtt();
    }
}

static void state_task(void *)
{
    for (;;) {
        vTaskDelay(pdMS_TO_TICKS(30000));
        net_publish_state();
    }
}

void net_start()
{
    esp_timer_create_args_t ta = {};
    ta.callback = [](void *) { esp_wifi_connect(); };
    ta.name = "wifi_retry";
    ESP_ERROR_CHECK(esp_timer_create(&ta, &s_retry));
    esp_netif_t *sta = esp_netif_create_default_wifi_sta();
    esp_netif_set_hostname(sta, SITE_HOSTNAME);
    wifi_init_config_t ic = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&ic));
    ESP_ERROR_CHECK(esp_event_handler_register(WIFI_EVENT, ESP_EVENT_ANY_ID, on_wifi, nullptr));
    ESP_ERROR_CHECK(esp_event_handler_register(IP_EVENT, IP_EVENT_STA_GOT_IP, on_wifi, nullptr));

    wifi_config_t wc = {};
    strlcpy((char *)wc.sta.ssid, SITE_WIFI_SSID, sizeof(wc.sta.ssid));
    strlcpy((char *)wc.sta.password, SITE_WIFI_PASS, sizeof(wc.sta.password));
    wc.sta.threshold.authmode = WIFI_AUTH_WPA2_PSK;
    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));
    ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_STA, &wc));
    ESP_ERROR_CHECK(esp_wifi_start());
    esp_wifi_set_ps(WIFI_PS_NONE);  // mains powered; keeps the web page and MQTT snappy

    xTaskCreate(state_task, "state", 4096, nullptr, 2, nullptr);
}

bool net_wifi_up() { return s_wifi_up; }
bool net_mqtt_up() { return s_mqtt_up; }

void net_publish_presence(bool cat)
{
    if (!s_mqtt_up) return;  // sent again on (re)connect
    esp_mqtt_client_publish(s_mqtt, TOPIC_PRESENCE, cat ? "NEAR" : "LEAVE", 0, 1, 1);
    net_publish_state();
}

void net_publish_state()
{
    if (!s_mqtt_up) return;
    char *j = status_json();
    if (!j) return;
    esp_mqtt_client_publish(s_mqtt, TOPIC_STATE, j, 0, 0, 1);
    free(j);
}
