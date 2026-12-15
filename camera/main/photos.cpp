#include "photos.h"

#include <stdlib.h>
#include <string.h>

#include "board.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "img_converters.h"
#include "light.h"
#include "net.h"
#include "settings.h"
#include "site_config.h"

static const char *TAG = "photos";
static const char *TOPIC_PHOTO = SITE_TOPIC_PREFIX "/photo";
static const char *TOPIC_FRAME = SITE_TOPIC_PREFIX "/frame";
static const int LIVE_INTERVAL_MS = 1000;
static const int QUALITY_PHOTO = 80, QUALITY_LIVE = 60;  // fmt2jpg writes into a fixed 128 KB buffer

enum Kind { NONE, PHOTO, LIVE };

static uint8_t *s_buf;           // one RGB565 frame copy (PSRAM), owned by the sender while busy
static uint16_t s_w, s_h;
static bool s_gray;
static volatile Kind s_busy = NONE;  // set by the detection task, cleared by the sender
static TaskHandle_t s_task;
static volatile int64_t s_live_until;

// detection-task-only state
static bool s_was_present;
static int s_visit_photos;
static int64_t s_next_photo = -1, s_last_live;
static bool s_warned;

// RGB565 (big-endian, as the camera delivers it) to gray in place; the IR picture has no real colour.
void rgb565_gray(uint8_t *p, size_t px)
{
    for (size_t i = 0; i < px; i++, p += 2) {
        uint16_t v = (uint16_t)(p[0] << 8 | p[1]);
        uint8_t r = (v >> 8) & 0xF8, g = (v >> 3) & 0xFC, b = (v << 3) & 0xF8;
        uint8_t l = (uint8_t)((r * 77 + g * 150 + b * 29) >> 8);
        uint16_t o = (uint16_t)((l & 0xF8) << 8 | (l & 0xFC) << 3 | l >> 3);
        p[0] = o >> 8;
        p[1] = o & 0xFF;
    }
}

static void sender(void *)
{
    for (;;) {
        ulTaskNotifyTake(pdTRUE, portMAX_DELAY);
        Kind k = s_busy;
        if (k == NONE) continue;
        if (s_gray) rgb565_gray(s_buf, (size_t)s_w * s_h);
        uint8_t *jpg = nullptr;
        size_t len = 0;
        int64_t t0 = esp_timer_get_time();
        bool ok = fmt2jpg(s_buf, (size_t)s_w * s_h * 2, s_w, s_h, PIXFORMAT_RGB565,
                          k == PHOTO ? QUALITY_PHOTO : QUALITY_LIVE, &jpg, &len);
        s_busy = NONE;  // the frame copy is free again; the JPEG is ours
        if (!ok) {
            ESP_LOGW(TAG, "JPEG encoding failed");
            continue;
        }
        int enc_ms = (int)((esp_timer_get_time() - t0) / 1000);
        bool sent = net_publish_jpeg(k == PHOTO ? TOPIC_PHOTO : TOPIC_FRAME, jpg, len);
        if (k == PHOTO) {
            ESP_LOGI(TAG, "photo %u bytes (%d ms) %s", (unsigned)len, enc_ms, sent ? "sent" : "NOT sent");
        }
        free(jpg);
    }
}

void photos_start()
{
    s_buf = (uint8_t *)heap_caps_malloc(FRAME_W * FRAME_H * 2, MALLOC_CAP_SPIRAM);
    if (!s_buf) {
        ESP_LOGE(TAG, "no PSRAM for the photo buffer, photos off");
        return;
    }
    // core 0: the detection task has core 1 to itself
    xTaskCreatePinnedToCore(sender, "photos", 12288, nullptr, 3, &s_task, 0);  // the JPEG encoder lives on the stack
}

void photos_live(int seconds)
{
    if (seconds < 0) seconds = 0;
    if (seconds > 120) seconds = 120;
    s_live_until = esp_timer_get_time() / 1000 + (int64_t)seconds * 1000;
    ESP_LOGI(TAG, "live view for %d s", seconds);
}

void photos_frame(const camera_fb_t *fb, bool present, int64_t now)
{
    if (!s_task) return;
    if (!net_tls()) {
        if (!s_warned) ESP_LOGW(TAG, "broker connection is not mqtts://, so no photos or live view are sent");
        s_warned = true;
        return;
    }
    Settings s = settings_get();

    // a new visit: first photo right away
    if (present && !s_was_present) {
        s_visit_photos = 0;
        s_next_photo = s.photo_max > 0 ? now : -1;
    }
    s_was_present = present;
    if (!present) s_next_photo = -1;

    Kind want = NONE;
    if (s_next_photo >= 0 && now >= s_next_photo) {
        want = PHOTO;
    } else if (now < s_live_until && now - s_last_live >= LIVE_INTERVAL_MS) {
        want = LIVE;
    }
    if (want == NONE || s_busy != NONE || !net_mqtt_up()) return;  // a due photo waits for the next frame
    if (fb->len > (size_t)FRAME_W * FRAME_H * 2) return;

    memcpy(s_buf, fb->buf, fb->len);
    s_w = fb->width;
    s_h = fb->height;
    s_gray = s.ir_gray && light_ir_on();
    if (want == PHOTO) {
        s_visit_photos++;
        s_next_photo = (s.photo_every_s > 0 && s_visit_photos < s.photo_max)
                           ? now + (int64_t)s.photo_every_s * 1000 : -1;
    } else {
        s_last_live = now;
    }
    s_busy = want;
    xTaskNotifyGive(s_task);
}
