// polard-cam: tells polard when the cat is at the feeder, using Espressif's cat_detect model.
#include "board.h"
#include "detector.h"
#include "driver/i2c_master.h"
#include "esp_event.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "esp_ota_ops.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "light.h"
#include "net.h"
#include "nvs_flash.h"
#include "photos.h"
#include "settings.h"
#include "web.h"

static const char *TAG = "main";

extern "C" void app_main(void)
{
    ESP_LOGI(TAG, "polard-cam %s", FW_VERSION);
    esp_err_t err = nvs_flash_init();
    if (err == ESP_ERR_NVS_NO_FREE_PAGES || err == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_ERROR_CHECK(nvs_flash_erase());
        err = nvs_flash_init();
    }
    ESP_ERROR_CHECK(err);
    settings_load();
    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());

    // One I2C bus for the camera's control lines and the light sensor.
    i2c_master_bus_config_t bc = {};
    bc.i2c_port = I2C_PORT_SHARED;
    bc.sda_io_num = (gpio_num_t)CAM_PIN_SIOD;
    bc.scl_io_num = (gpio_num_t)CAM_PIN_SIOC;
    bc.clk_source = I2C_CLK_SRC_DEFAULT;
    bc.glitch_ignore_cnt = 7;
    bc.flags.enable_internal_pullup = true;
    i2c_master_bus_handle_t bus;
    ESP_ERROR_CHECK(i2c_new_master_bus(&bc, &bus));

    bool cam_ok = detector_init();  // camera first, then the light sensor (DFRobot's note)
    light_init(bus);
    net_start();
    web_start();
    photos_start();
    detector_start();
    light_start();

    // After an over-the-air update: keep the new firmware only if the camera works and Wi-Fi comes
    // up within 2 minutes. Otherwise the next restart goes back to the previous firmware.
    for (int i = 0; i < 120 && !net_wifi_up(); i++) vTaskDelay(pdMS_TO_TICKS(1000));
    if (cam_ok && net_wifi_up()) {
        esp_ota_mark_app_valid_cancel_rollback();
    } else {
        ESP_LOGE(TAG, "camera %s, Wi-Fi %s", cam_ok ? "ok" : "FAILED", net_wifi_up() ? "up" : "DOWN");
        const esp_partition_t *run = esp_ota_get_running_partition();
        esp_ota_img_states_t st;
        if (esp_ota_get_state_partition(run, &st) == ESP_OK && st == ESP_OTA_IMG_PENDING_VERIFY) {
            ESP_LOGE(TAG, "new firmware failed its check, rolling back");
            esp_ota_mark_app_invalid_rollback_and_reboot();
        }
    }
}
