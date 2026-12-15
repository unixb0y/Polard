// Cat photos and the live view, sent to polard over the (TLS) MQTT connection.
//   <prefix>/photo       JPEG, on arrival (NEAR) and every photo_every_s while the cat stays (max photo_max per visit)
//   <prefix>/frame       JPEG, about one per second while polard asks for the live view
//   <prefix>/cmd/live    from polard: {"seconds": N} = send live frames for the next N seconds (max 120)
// Nothing is sent unless the broker connection is mqtts:// (no pictures in cleartext).
#pragma once
#include <stddef.h>
#include <stdint.h>

#include "esp_camera.h"

void photos_start();
// Called by the detection task for every frame, before it returns the frame buffer. Copies the
// frame only when a photo or live frame is due and the sender is idle; never blocks.
void photos_frame(const camera_fb_t *fb, bool present, int64_t now_ms);
void photos_live(int seconds);  // from the MQTT command
// RGB565 frame (big-endian, as the camera delivers it) to gray in place.
void rgb565_gray(uint8_t *p, size_t px);
