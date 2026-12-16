#include "status.h"

#include <stdio.h>

#include "board.h"
#include "cJSON.h"
#include "detector.h"
#include "esp_netif.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "light.h"
#include "net.h"

char *status_json()
{
    DetStatus d = detector_status();
    int64_t now = esp_timer_get_time() / 1000;
    cJSON *o = cJSON_CreateObject();
    cJSON_AddStringToObject(o, "fw", FW_VERSION);
    cJSON_AddNumberToObject(o, "up_s", (double)(now / 1000));
    cJSON_AddBoolToObject(o, "camera_ok", d.ok);
    cJSON_AddBoolToObject(o, "cat", d.cat);
    cJSON_AddNumberToObject(o, "score", (int)(d.score * 100) / 100.0);
    cJSON *b = cJSON_AddArrayToObject(o, "box");
    for (int i = 0; i < 4; i++) cJSON_AddItemToArray(b, cJSON_CreateNumber(d.score > 0 ? d.box[i] : 0));
    cJSON_AddNumberToObject(o, "last_cat_s", d.last_cat_ms < 0 ? -1 : (double)((now - d.last_cat_ms) / 1000));
    cJSON_AddNumberToObject(o, "fps", (int)(d.fps * 10) / 10.0);
    cJSON_AddNumberToObject(o, "infer_ms", d.infer_ms);
    float lux = light_lux();
    cJSON_AddNumberToObject(o, "lux", lux < 0 ? -1 : (int)(lux * 10) / 10.0);
    cJSON_AddBoolToObject(o, "ir", light_ir_on());
    cJSON_AddNumberToObject(o, "night", d.night);
    cJSON_AddBoolToObject(o, "mqtt", net_mqtt_up());
    cJSON_AddBoolToObject(o, "tls", net_tls());

    wifi_ap_record_t ap;
    if (esp_wifi_sta_get_ap_info(&ap) == ESP_OK) cJSON_AddNumberToObject(o, "rssi", ap.rssi);
    esp_netif_ip_info_t ip;
    esp_netif_t *sta = esp_netif_get_handle_from_ifkey("WIFI_STA_DEF");
    if (sta && esp_netif_get_ip_info(sta, &ip) == ESP_OK) {
        char s[16];
        snprintf(s, sizeof(s), IPSTR, IP2STR(&ip.ip));
        cJSON_AddStringToObject(o, "ip", s);
    }
    char *out = cJSON_PrintUnformatted(o);
    cJSON_Delete(o);
    return out;
}
