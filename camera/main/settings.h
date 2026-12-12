// Runtime settings: stored in NVS, editable on the camera's web page (no reflash needed).
#pragma once
#include <stddef.h>
#include <stdint.h>

struct Settings {
    float score = 0.6f;     // a detection at or above this score counts as "cat"
    int near_frames = 2;    // consecutive cat frames before NEAR
    int leave_s = 10;       // seconds without a cat frame before LEAVE
    int roi_x = 0, roi_y = 0, roi_w = 0, roi_h = 0;  // region the model looks at (frame px); w/h 0 = whole frame
    int ir_mode = 0;        // 0 auto (by light sensor), 1 always on, 2 always off
    float ir_on_lux = 3.0f; // auto: switch IR on below this
    float ir_off_lux = 10.0f; // auto: switch IR off above this
    int ir_duty = 100;      // IR LED brightness, percent
    bool ir_gray = true;    // feed the model a grayscale image while IR is on
    bool vflip = false, hmirror = false;
};

void settings_load();
Settings settings_get();      // a copy, safe from any task
uint32_t settings_generation(); // bumps on every change
char *settings_to_json();     // malloc'd, caller frees
bool settings_update_json(const char *json, char *err, size_t errlen);  // validate, apply, save
