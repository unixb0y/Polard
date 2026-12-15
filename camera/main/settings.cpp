#include "settings.h"

#include <stdio.h>
#include <string.h>

#include "board.h"
#include "cJSON.h"
#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "nvs.h"

static const char *TAG = "settings";
static const uint32_t BLOB_VERSION = 2;

struct Blob {
    uint32_t version;
    Settings s;
};

static Settings s_cur;
static uint32_t s_gen = 1;
static portMUX_TYPE s_mux = portMUX_INITIALIZER_UNLOCKED;

void settings_load()
{
    nvs_handle_t h;
    if (nvs_open("cam", NVS_READONLY, &h) != ESP_OK) {
        ESP_LOGI(TAG, "no stored settings, using defaults");
        return;
    }
    Blob b;
    size_t len = sizeof(b);
    if (nvs_get_blob(h, "cfg", &b, &len) == ESP_OK && len == sizeof(b) && b.version == BLOB_VERSION) {
        s_cur = b.s;
        ESP_LOGI(TAG, "settings loaded");
    } else {
        ESP_LOGW(TAG, "stored settings missing or from another version, using defaults");
    }
    nvs_close(h);
}

static void save(const Settings &s)
{
    nvs_handle_t h;
    if (nvs_open("cam", NVS_READWRITE, &h) != ESP_OK) return;
    Blob b = {BLOB_VERSION, s};
    nvs_set_blob(h, "cfg", &b, sizeof(b));
    nvs_commit(h);
    nvs_close(h);
}

Settings settings_get()
{
    taskENTER_CRITICAL(&s_mux);
    Settings s = s_cur;
    taskEXIT_CRITICAL(&s_mux);
    return s;
}

uint32_t settings_generation()
{
    taskENTER_CRITICAL(&s_mux);
    uint32_t g = s_gen;
    taskEXIT_CRITICAL(&s_mux);
    return g;
}

char *settings_to_json()
{
    Settings s = settings_get();
    cJSON *o = cJSON_CreateObject();
    cJSON_AddNumberToObject(o, "score", s.score);
    cJSON_AddNumberToObject(o, "near_frames", s.near_frames);
    cJSON_AddNumberToObject(o, "leave_s", s.leave_s);
    cJSON_AddNumberToObject(o, "roi_x", s.roi_x);
    cJSON_AddNumberToObject(o, "roi_y", s.roi_y);
    cJSON_AddNumberToObject(o, "roi_w", s.roi_w);
    cJSON_AddNumberToObject(o, "roi_h", s.roi_h);
    cJSON_AddNumberToObject(o, "ir_mode", s.ir_mode);
    cJSON_AddNumberToObject(o, "ir_on_lux", s.ir_on_lux);
    cJSON_AddNumberToObject(o, "ir_off_lux", s.ir_off_lux);
    cJSON_AddNumberToObject(o, "ir_duty", s.ir_duty);
    cJSON_AddBoolToObject(o, "ir_gray", s.ir_gray);
    cJSON_AddBoolToObject(o, "vflip", s.vflip);
    cJSON_AddBoolToObject(o, "hmirror", s.hmirror);
    cJSON_AddNumberToObject(o, "photo_every_s", s.photo_every_s);
    cJSON_AddNumberToObject(o, "photo_max", s.photo_max);
    cJSON_AddNumberToObject(o, "night_boost", s.night_boost);
    char *out = cJSON_PrintUnformatted(o);
    cJSON_Delete(o);
    return out;
}

// Reads a number field if present. Returns false (with err) if present but not a number or out of range.
static bool num(cJSON *o, const char *key, double lo, double hi, double *out, char *err, size_t errlen)
{
    cJSON *v = cJSON_GetObjectItem(o, key);
    if (!v) return true;
    if (!cJSON_IsNumber(v) || v->valuedouble < lo || v->valuedouble > hi) {
        snprintf(err, errlen, "%s must be a number from %g to %g", key, lo, hi);
        return false;
    }
    *out = v->valuedouble;
    return true;
}

static bool flag(cJSON *o, const char *key, bool *out, char *err, size_t errlen)
{
    cJSON *v = cJSON_GetObjectItem(o, key);
    if (!v) return true;
    if (!cJSON_IsBool(v)) {
        snprintf(err, errlen, "%s must be true or false", key);
        return false;
    }
    *out = cJSON_IsTrue(v);
    return true;
}

bool settings_update_json(const char *json, char *err, size_t errlen)
{
    cJSON *o = cJSON_Parse(json);
    if (!o || !cJSON_IsObject(o)) {
        snprintf(err, errlen, "not a JSON object");
        cJSON_Delete(o);
        return false;
    }
    Settings s = settings_get();
    double v;
    bool ok = true;
#define NUM(key, lo, hi, field, type) \
    if (ok) { v = s.field; ok = num(o, key, lo, hi, &v, err, errlen); s.field = (type)v; }
    NUM("score", 0.3, 0.99, score, float);
    NUM("near_frames", 1, 20, near_frames, int);
    NUM("leave_s", 1, 600, leave_s, int);
    NUM("roi_x", 0, FRAME_W - 1, roi_x, int);
    NUM("roi_y", 0, FRAME_H - 1, roi_y, int);
    NUM("roi_w", 0, FRAME_W, roi_w, int);
    NUM("roi_h", 0, FRAME_H, roi_h, int);
    NUM("ir_mode", 0, 2, ir_mode, int);
    NUM("ir_on_lux", 0, 1000, ir_on_lux, float);
    NUM("ir_off_lux", 0, 1000, ir_off_lux, float);
    NUM("ir_duty", 0, 100, ir_duty, int);
    NUM("photo_every_s", 0, 3600, photo_every_s, int);
    NUM("photo_max", 0, 50, photo_max, int);
    NUM("night_boost", 0, 3, night_boost, int);
#undef NUM
    if (ok) ok = flag(o, "ir_gray", &s.ir_gray, err, errlen);
    if (ok) ok = flag(o, "vflip", &s.vflip, err, errlen);
    if (ok) ok = flag(o, "hmirror", &s.hmirror, err, errlen);
    cJSON_Delete(o);
    if (!ok) return false;

    if (s.ir_on_lux >= s.ir_off_lux) {
        snprintf(err, errlen, "ir_on_lux must be below ir_off_lux");
        return false;
    }
    if ((s.roi_w == 0) != (s.roi_h == 0)) {
        snprintf(err, errlen, "set both roi_w and roi_h, or both to 0 for the whole frame");
        return false;
    }
    if (s.roi_w && (s.roi_x + s.roi_w > FRAME_W || s.roi_y + s.roi_h > FRAME_H || s.roi_w < 64 || s.roi_h < 64)) {
        snprintf(err, errlen, "ROI must be at least 64x64 and inside the %dx%d frame", FRAME_W, FRAME_H);
        return false;
    }

    taskENTER_CRITICAL(&s_mux);
    s_cur = s;
    s_gen++;
    taskEXIT_CRITICAL(&s_mux);
    save(s);
    ESP_LOGI(TAG, "settings updated");
    return true;
}
