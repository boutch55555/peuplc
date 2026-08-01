// Pin definitions for the OV2640 sensor on common ESP32-CAM boards.
//
// We default to the AI-Thinker pinout (the cheap green PCB sold under that
// name on AliExpress / Amazon). The macros gated by other CAMERA_MODEL_*
// flags are listed for reference so the firmware can be retargeted to a
// different board with a single build flag change in platformio.ini.

#pragma once

#if defined(CAMERA_MODEL_AI_THINKER)

#define PWDN_GPIO_NUM     32
#define RESET_GPIO_NUM    -1
#define XCLK_GPIO_NUM      0
#define SIOD_GPIO_NUM     26
#define SIOC_GPIO_NUM     27

#define Y9_GPIO_NUM       35
#define Y8_GPIO_NUM       34
#define Y7_GPIO_NUM       39
#define Y6_GPIO_NUM       36
#define Y5_GPIO_NUM       21
#define Y4_GPIO_NUM       19
#define Y3_GPIO_NUM       18
#define Y2_GPIO_NUM        5
#define VSYNC_GPIO_NUM    25
#define HREF_GPIO_NUM     23
#define PCLK_GPIO_NUM     22

// The built-in white flash LED. Pulled to GND by default; HIGH = on.
// We use it as a low-brightness status indicator via PWM in main.cpp.
#define FLASH_LED_GPIO     4

#elif defined(CAMERA_MODEL_M5STACK_WIDE)
// Reserved — fill in when supporting M5Stack Wide cameras.
#error "CAMERA_MODEL_M5STACK_WIDE pin map not implemented yet"
#else
#error "No CAMERA_MODEL_* defined in platformio.ini build_flags"
#endif
