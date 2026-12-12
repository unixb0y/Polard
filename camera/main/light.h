// LTR-308 ambient light sensor + IR LED control.
#pragma once
#include "driver/i2c_master.h"

bool light_init(i2c_master_bus_handle_t bus);  // call after the camera (DFRobot: else the sensor reads 0)
void light_start();                            // 1 s control loop
float light_lux();  // last reading taken with the IR LED off; -1 if the sensor is missing
bool light_ir_on();
