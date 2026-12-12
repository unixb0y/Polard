# polard-cam: cat detection camera for polard (DFRobot DFR1154 ESP32-S3 AI Camera, PCB V1.1)
cmake_minimum_required(VERSION 3.16)

if(NOT EXISTS "${CMAKE_CURRENT_LIST_DIR}/main/site_config.h")
  message(FATAL_ERROR "main/site_config.h is missing: copy main/site_config.example.h to main/site_config.h "
                      "and fill in Wi-Fi, MQTT and web login (the file is gitignored).")
endif()

include($ENV{IDF_PATH}/tools/cmake/project.cmake)
project(polard-cam)
