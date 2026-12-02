#pragma once
#include <Arduino.h>

bool homeAxis(uint8_t axis, int endstopPin, unsigned long timeoutMs);
void moveAxes(float targetX, float targetY, float targetZ, float targetE, int feedrate);
void runMotorHoldTask();
