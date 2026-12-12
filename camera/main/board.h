// DFRobot DFR1154 ESP32-S3 AI Camera, PCB V1.1 (pins from DFRobot's CameraWebServer example).
#pragma once

#define FW_VERSION "0.1.0"

// Camera (OV3660, DVP). No PWDN/RESET lines.
#define CAM_PIN_PWDN   -1
#define CAM_PIN_RESET  -1
#define CAM_PIN_XCLK   5
#define CAM_PIN_SIOD   8   // shared I2C bus: camera SCCB + LTR-308
#define CAM_PIN_SIOC   9
#define CAM_PIN_D7     4   // Y9
#define CAM_PIN_D6     6   // Y8
#define CAM_PIN_D5     7   // Y7
#define CAM_PIN_D4     14  // Y6
#define CAM_PIN_D3     17  // Y5
#define CAM_PIN_D2     21  // Y4
#define CAM_PIN_D1     18  // Y3
#define CAM_PIN_D0     16  // Y2
#define CAM_PIN_VSYNC  1
#define CAM_PIN_HREF   2
#define CAM_PIN_PCLK   15
#define CAM_XCLK_HZ    20000000

#define I2C_PORT_SHARED 1  // must match CONFIG_SCCB_HARDWARE_I2C_PORT1

// Capture size. RGB565 so detection needs no JPEG decode. The model sees 224x224, so a bigger
// frame only helps when the ROI crops a part of it. If the log shows frame errors (FB-OVF,
// NO-EOI), drop to FRAMESIZE_HVGA (480x320) or FRAMESIZE_QVGA (320x240) and adjust FRAME_W/H.
#define CAM_FRAMESIZE  FRAMESIZE_VGA
#define FRAME_W        640
#define FRAME_H        480

#define IR_LED_PIN     47  // 940 nm IR illumination, PWM via LEDC timer 1 (camera XCLK uses timer 0)
#define LTR308_ADDR    0x53
