// Camera capture + Espressif cat_detect model + NEAR/LEAVE presence logic.
#pragma once
#include <stddef.h>
#include <stdint.h>

struct DetStatus {
    bool ok;              // camera + model initialised
    bool cat;             // debounced presence (what polard sees)
    float score;          // best score in the last frame, 0 if none
    int box[4];           // its box in frame px (x1, y1, x2, y2)
    int64_t last_cat_ms;  // uptime of the last frame at/above the threshold, -1 never
    float fps;
    uint32_t frames;
    int infer_ms;         // model time of the last frame
    int night;            // night_boost level in use (0 = day exposure)
};

bool detector_init();   // camera on the already created shared I2C port, then the model
void detector_start();  // detection task on core 1
DetStatus detector_status();
// Next frame as JPEG with the ROI (blue) and detections (red = counts, yellow = below threshold).
// Caller frees *jpg with free(). False on timeout or if the camera is not running.
bool detector_snapshot(uint8_t **jpg, size_t *len, int timeout_ms);
