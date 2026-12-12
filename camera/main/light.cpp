#include "light.h"

#include "board.h"
#include "driver/ledc.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "settings.h"

static const char *TAG = "light";

// LTR-308 registers (DFRobot_LTR308 library)
#define REG_CONTR     0x00
#define REG_MEAS_RATE 0x04
#define REG_GAIN      0x05
#define REG_PART_ID   0x06
#define REG_DATA_0    0x0D
#define PART_ID       0xB1
// gain 3x, 100 ms / 18 bit conversion, every 500 ms  ->  lux = raw * 0.6 / 3
#define GAIN_3X       0x01
#define MEAS_100MS_500MS ((2 << 4) | 3)
#define LUX_PER_COUNT (0.6f / 3.0f)

static i2c_master_dev_handle_t s_dev;
static volatile float s_lux = -1;
static volatile bool s_ir = false;

static bool wr(uint8_t reg, uint8_t val)
{
    uint8_t b[2] = {reg, val};
    return i2c_master_transmit(s_dev, b, 2, 100) == ESP_OK;
}

static bool rd(uint8_t reg, uint8_t *buf, size_t n)
{
    return i2c_master_transmit_receive(s_dev, &reg, 1, buf, n, 100) == ESP_OK;
}

static float read_lux()
{
    uint8_t d[3];
    if (!s_dev || !rd(REG_DATA_0, d, 3)) return -1;
    uint32_t raw = ((uint32_t)(d[2] & 0x0F) << 16) | ((uint32_t)d[1] << 8) | d[0];
    return raw * LUX_PER_COUNT;
}

static void set_ir(bool on, int duty_pct)
{
    uint32_t duty = on ? (uint32_t)(duty_pct * 255 / 100) : 0;
    ledc_set_duty(LEDC_LOW_SPEED_MODE, LEDC_CHANNEL_1, duty);
    ledc_update_duty(LEDC_LOW_SPEED_MODE, LEDC_CHANNEL_1);
    if (on != s_ir) ESP_LOGI(TAG, "IR %s (lux %.1f)", on ? "on" : "off", s_lux);
    s_ir = on;
}

bool light_init(i2c_master_bus_handle_t bus)
{
    ledc_timer_config_t t = {};
    t.speed_mode = LEDC_LOW_SPEED_MODE;
    t.duty_resolution = LEDC_TIMER_8_BIT;
    t.timer_num = LEDC_TIMER_1;
    t.freq_hz = 5000;
    t.clk_cfg = LEDC_AUTO_CLK;
    ESP_ERROR_CHECK(ledc_timer_config(&t));
    ledc_channel_config_t c = {};
    c.gpio_num = IR_LED_PIN;
    c.speed_mode = LEDC_LOW_SPEED_MODE;
    c.channel = LEDC_CHANNEL_1;
    c.timer_sel = LEDC_TIMER_1;
    c.duty = 0;
    ESP_ERROR_CHECK(ledc_channel_config(&c));

    i2c_device_config_t dc = {};
    dc.dev_addr_length = I2C_ADDR_BIT_LEN_7;
    dc.device_address = LTR308_ADDR;
    dc.scl_speed_hz = 100000;
    if (i2c_master_bus_add_device(bus, &dc, &s_dev) != ESP_OK) {
        s_dev = nullptr;
        ESP_LOGE(TAG, "cannot add LTR-308 to the I2C bus");
        return false;
    }
    vTaskDelay(pdMS_TO_TICKS(50));
    uint8_t id = 0;
    if (!rd(REG_PART_ID, &id, 1) || id != PART_ID) {
        ESP_LOGE(TAG, "LTR-308 not found (part id 0x%02x, want 0x%02x); IR auto mode keeps the LED off", id, PART_ID);
        i2c_master_bus_rm_device(s_dev);
        s_dev = nullptr;
        return false;
    }
    wr(REG_CONTR, 0x02);  // ALS active
    vTaskDelay(pdMS_TO_TICKS(10));
    wr(REG_GAIN, GAIN_3X);
    wr(REG_MEAS_RATE, MEAS_100MS_500MS);
    ESP_LOGI(TAG, "LTR-308 ready");
    return true;
}

static void task(void *)
{
    int dark_count = 0;
    int64_t next_probe = 0;
    for (;;) {
        Settings s = settings_get();
        int64_t now = esp_timer_get_time() / 1000;

        if (s.ir_mode == 1) {
            set_ir(true, s.ir_duty);
            s_lux = s_dev ? s_lux : -1;
        } else if (s.ir_mode == 2 || !s_dev) {
            set_ir(false, s.ir_duty);
            s_lux = read_lux();
        } else if (!s_ir) {
            // LED off: the reading is the room light.
            s_lux = read_lux();
            dark_count = (s_lux >= 0 && s_lux < s.ir_on_lux) ? dark_count + 1 : 0;
            if (dark_count >= 3) {
                set_ir(true, s.ir_duty);
                next_probe = now + 60000;
            }
        } else {
            // LED on: its reflection may reach the sensor, so check the room light with the LED
            // briefly off once a minute (one dim frame; presence ignores that).
            set_ir(true, s.ir_duty);  // picks up duty changes
            if (now >= next_probe) {
                set_ir(false, s.ir_duty);
                vTaskDelay(pdMS_TO_TICKS(700));
                s_lux = read_lux();
                dark_count = 0;
                set_ir(!(s_lux > s.ir_off_lux), s.ir_duty);
                next_probe = now + 60000;
            }
        }
        vTaskDelay(pdMS_TO_TICKS(1000));
    }
}

void light_start()
{
    xTaskCreate(task, "light", 3072, nullptr, 3, nullptr);
}

float light_lux() { return s_lux; }
bool light_ir_on() { return s_ir; }
