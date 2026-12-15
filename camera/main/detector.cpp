#include "detector.h"

#include <stdlib.h>
#include <string.h>

#include "board.h"
#include "cat_detect.hpp"
#include "esp_camera.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "img_converters.h"
#include "light.h"
#include "net.h"
#include "photos.h"
#include "settings.h"

static const char *TAG = "detector";

// Below this the model drops boxes; between it and the presence threshold they are only shown
// (yellow) on the snapshot, which helps when tuning.
static const float MODEL_FLOOR = 0.3f;

static CatDetect *s_model;
static uint8_t *s_rgb;  // RGB888 crop fed to the model (PSRAM)
static DetStatus s_st = {};
static SemaphoreHandle_t s_st_lock;

// Snapshot hand-off between the web server and the detection task
static SemaphoreHandle_t s_snap_lock, s_snap_done;
static volatile bool s_snap_want;
static uint8_t *s_snap_jpg;
static size_t s_snap_len;

bool detector_init()
{
    s_st_lock = xSemaphoreCreateMutex();
    s_snap_lock = xSemaphoreCreateMutex();
    s_snap_done = xSemaphoreCreateBinary();

    camera_config_t c = {};
    c.pin_pwdn = CAM_PIN_PWDN;
    c.pin_reset = CAM_PIN_RESET;
    c.pin_xclk = CAM_PIN_XCLK;
    c.pin_sccb_sda = -1;  // use the I2C bus main() created (shared with the light sensor)
    c.pin_sccb_scl = -1;
    c.sccb_i2c_port = I2C_PORT_SHARED;
    c.pin_d7 = CAM_PIN_D7;
    c.pin_d6 = CAM_PIN_D6;
    c.pin_d5 = CAM_PIN_D5;
    c.pin_d4 = CAM_PIN_D4;
    c.pin_d3 = CAM_PIN_D3;
    c.pin_d2 = CAM_PIN_D2;
    c.pin_d1 = CAM_PIN_D1;
    c.pin_d0 = CAM_PIN_D0;
    c.pin_vsync = CAM_PIN_VSYNC;
    c.pin_href = CAM_PIN_HREF;
    c.pin_pclk = CAM_PIN_PCLK;
    c.xclk_freq_hz = CAM_XCLK_HZ;
    c.ledc_timer = LEDC_TIMER_0;
    c.ledc_channel = LEDC_CHANNEL_0;
    c.pixel_format = PIXFORMAT_RGB565;
    c.frame_size = CAM_FRAMESIZE;
    c.jpeg_quality = 12;
    c.fb_count = 2;
    c.fb_location = CAMERA_FB_IN_PSRAM;
    c.grab_mode = CAMERA_GRAB_LATEST;
    esp_err_t err = esp_camera_init(&c);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "camera init failed: %s", esp_err_to_name(err));
        return false;
    }
    sensor_t *sen = esp_camera_sensor_get();
    ESP_LOGI(TAG, "camera sensor PID 0x%04x", sen ? sen->id.PID : 0);

    s_rgb = (uint8_t *)heap_caps_malloc(FRAME_W * FRAME_H * 3, MALLOC_CAP_SPIRAM);
    if (!s_rgb) {
        ESP_LOGE(TAG, "no PSRAM for the model input buffer");
        return false;
    }
    int64_t t0 = esp_timer_get_time();
    s_model = new CatDetect(CatDetect::ESPDET_PICO_224_224_CAT, false);
    s_model->set_score_thr(MODEL_FLOOR);
    ESP_LOGI(TAG, "cat_detect model loaded in %lld ms", (esp_timer_get_time() - t0) / 1000);
    s_st.ok = true;
    s_st.last_cat_ms = -1;
    return true;
}

// RGB565 from the camera is big-endian (high byte first), see esp32-camera's to_bmp.c.
static void crop_to_rgb888(const camera_fb_t *fb, int x0, int y0, int w, int h, bool gray)
{
    uint8_t *o = s_rgb;
    for (int y = 0; y < h; y++) {
        const uint8_t *p = fb->buf + ((size_t)(y0 + y) * fb->width + x0) * 2;
        for (int x = 0; x < w; x++, p += 2) {
            uint16_t v = (uint16_t)(p[0] << 8 | p[1]);
            uint8_t r = (v >> 8) & 0xF8, g = (v >> 3) & 0xFC, b = (v << 3) & 0xF8;
            if (gray) {
                uint8_t l = (uint8_t)((r * 77 + g * 150 + b * 29) >> 8);
                r = g = b = l;
            }
            *o++ = r;
            *o++ = g;
            *o++ = b;
        }
    }
}

static void put_px(camera_fb_t *fb, int x, int y, uint16_t col)
{
    if (x < 0 || y < 0 || x >= fb->width || y >= fb->height) return;
    uint8_t *p = fb->buf + ((size_t)y * fb->width + x) * 2;
    p[0] = col >> 8;
    p[1] = col & 0xFF;
}

static void rect(camera_fb_t *fb, int x1, int y1, int x2, int y2, uint16_t col)
{
    for (int t = 0; t < 2; t++) {
        for (int x = x1; x <= x2; x++) {
            put_px(fb, x, y1 + t, col);
            put_px(fb, x, y2 - t, col);
        }
        for (int y = y1; y <= y2; y++) {
            put_px(fb, x1 + t, y, col);
            put_px(fb, x2 - t, y, col);
        }
    }
}

// Exposure for the dark (OV3660 only): night mode lets the sensor lengthen the exposure (lower frame
// rate), a higher gain ceiling and a brighter exposure target. The OV3660 driver writes the gain
// ceiling as the raw register value (gain x 16, max 0x3FF = 64x), not as a gainceiling_t level.
struct Exposure {
    int night_mode, gain_ceiling, ae_level, brightness;
};
static const Exposure EXPOSURE[] = {
    {0, 0x0F8, -1, 0},  // 0 day: the driver's defaults (15.5x ceiling; ae_level -1 = its default target)
    {1, 0x200, 1, 0},   // 1: 32x
    {1, 0x3FF, 2, 1},   // 2: 64x, brighter target
    {1, 0x3FF, 4, 2},   // 3: brightest, grainiest
};

static void apply_exposure(int level)
{
    sensor_t *sen = esp_camera_sensor_get();
    if (!sen || sen->id.PID != OV3660_PID) return;
    const Exposure &e = EXPOSURE[level];
    sen->set_aec2(sen, e.night_mode);
    sen->set_gainceiling(sen, (gainceiling_t)e.gain_ceiling);
    sen->set_ae_level(sen, e.ae_level);
    sen->set_brightness(sen, e.brightness);
    ESP_LOGI(TAG, "exposure: %s", level ? "night" : "day");
}

struct Box {
    int x1, y1, x2, y2;
    float score;
};

static void task(void *)
{
    uint32_t gen = 0;
    int night = 0;  // exposure level in use (the camera starts with day exposure)
    bool dark = false;
    int hits = 0;
    bool present = false;
    int64_t last_hit = -1, fps_t0 = esp_timer_get_time() / 1000;
    uint32_t fps_frames = 0;
    float fps = 0;
    Box boxes[8];

    for (;;) {
        Settings s = settings_get();
        if (settings_generation() != gen) {
            gen = settings_generation();
            sensor_t *sen = esp_camera_sensor_get();
            if (sen) {
                sen->set_vflip(sen, s.vflip);
                sen->set_hmirror(sen, s.hmirror);
            }
        }
        // Dark like the IR switch: below ir_on_lux, light again above ir_off_lux (also with IR off);
        // without the light sensor: while the IR LED is on.
        float lux = light_lux();
        if (lux >= 0) dark = dark ? !(lux > s.ir_off_lux) : lux < s.ir_on_lux;
        else dark = light_ir_on();
        int want_night = dark ? s.night_boost : 0;
        if (want_night != night) {
            night = want_night;
            apply_exposure(night);
        }

        camera_fb_t *fb = esp_camera_fb_get();
        if (!fb) {
            ESP_LOGW(TAG, "no frame");
            vTaskDelay(pdMS_TO_TICKS(200));
            continue;
        }
        int64_t now = esp_timer_get_time() / 1000;
        if (fb->format != PIXFORMAT_RGB565 || fb->width > FRAME_W || fb->height > FRAME_H) {
            ESP_LOGE(TAG, "frame %ux%u format %d does not fit FRAME_W/FRAME_H in board.h", fb->width, fb->height,
                     fb->format);
            esp_camera_fb_return(fb);
            vTaskDelay(pdMS_TO_TICKS(5000));
            continue;
        }

        int rx = 0, ry = 0, rw = fb->width, rh = fb->height;
        if (s.roi_w && s.roi_h && s.roi_x + s.roi_w <= fb->width && s.roi_y + s.roi_h <= fb->height) {
            rx = s.roi_x, ry = s.roi_y, rw = s.roi_w, rh = s.roi_h;
        }
        crop_to_rgb888(fb, rx, ry, rw, rh, s.ir_gray && light_ir_on());

        dl::image::img_t img = {};
        img.data = s_rgb;
        img.width = (uint16_t)rw;
        img.height = (uint16_t)rh;
        img.pix_type = dl::image::DL_IMAGE_PIX_TYPE_RGB888;
        int64_t t0 = esp_timer_get_time();
        auto &res = s_model->run(img);
        int infer_ms = (int)((esp_timer_get_time() - t0) / 1000);

        int n = 0;
        Box best = {0, 0, 0, 0, 0};
        for (const auto &r : res) {
            if (r.box.size() < 4) continue;
            Box b = {rx + r.box[0], ry + r.box[1], rx + r.box[2], ry + r.box[3], r.score};
            if (n < 8) boxes[n++] = b;
            if (b.score > best.score) best = b;
        }

        // Presence: NEAR after near_frames consecutive cat frames, LEAVE after leave_s without one.
        bool hit = best.score >= s.score;
        hits = hit ? hits + 1 : 0;
        if (hit) last_hit = now;
        if (!present && hits >= s.near_frames) {
            present = true;
            ESP_LOGI(TAG, "NEAR (score %.2f)", best.score);
            net_publish_presence(true);
        } else if (present && now - last_hit > (int64_t)s.leave_s * 1000) {
            present = false;
            ESP_LOGI(TAG, "LEAVE");
            net_publish_presence(false);
        }
        photos_frame(fb, present, now);  // before the snapshot below draws boxes into the frame

        fps_frames++;
        if (now - fps_t0 >= 5000) {
            fps = fps_frames * 1000.0f / (now - fps_t0);
            fps_frames = 0;
            fps_t0 = now;
        }

        xSemaphoreTake(s_st_lock, portMAX_DELAY);
        s_st.cat = present;
        s_st.score = best.score;
        s_st.box[0] = best.x1, s_st.box[1] = best.y1, s_st.box[2] = best.x2, s_st.box[3] = best.y2;
        if (hit) s_st.last_cat_ms = now;
        s_st.fps = fps;
        s_st.frames++;
        s_st.infer_ms = infer_ms;
        s_st.night = night;
        xSemaphoreGive(s_st_lock);

        if (s_snap_want) {
            // the same picture as the photos: gray while IR is on
            if (s.ir_gray && light_ir_on()) rgb565_gray(fb->buf, fb->len / 2);
            if (rw != fb->width || rh != fb->height) rect(fb, rx, ry, rx + rw - 1, ry + rh - 1, 0x001F);
            for (int i = 0; i < n; i++) {
                rect(fb, boxes[i].x1, boxes[i].y1, boxes[i].x2, boxes[i].y2,
                     boxes[i].score >= s.score ? 0xF800 : 0xFFE0);
            }
            s_snap_jpg = nullptr;
            s_snap_len = 0;
            if (!fmt2jpg(fb->buf, fb->len, fb->width, fb->height, PIXFORMAT_RGB565, 80, &s_snap_jpg, &s_snap_len)) {
                s_snap_jpg = nullptr;
            }
            s_snap_want = false;
            xSemaphoreGive(s_snap_done);
        }
        esp_camera_fb_return(fb);
        vTaskDelay(1);  // let the idle task run (watchdog)
    }
}

void detector_start()
{
    if (!s_st.ok) return;
    xTaskCreatePinnedToCore(task, "detect", 16384, nullptr, 5, nullptr, 1);
}

DetStatus detector_status()
{
    DetStatus st;
    if (!s_st_lock) return DetStatus{};
    xSemaphoreTake(s_st_lock, portMAX_DELAY);
    st = s_st;
    xSemaphoreGive(s_st_lock);
    return st;
}

bool detector_snapshot(uint8_t **jpg, size_t *len, int timeout_ms)
{
    if (!s_st.ok) return false;
    if (xSemaphoreTake(s_snap_lock, pdMS_TO_TICKS(timeout_ms)) != pdTRUE) return false;
    // A frame that finished after an earlier timeout may have left an image and a signal behind.
    xSemaphoreTake(s_snap_done, 0);
    free(s_snap_jpg);
    s_snap_jpg = nullptr;
    s_snap_want = true;
    bool ok = xSemaphoreTake(s_snap_done, pdMS_TO_TICKS(timeout_ms)) == pdTRUE && s_snap_jpg;
    if (ok) {
        *jpg = s_snap_jpg;
        *len = s_snap_len;
        s_snap_jpg = nullptr;
    } else {
        s_snap_want = false;
    }
    xSemaphoreGive(s_snap_lock);
    return ok;
}
