#include "temp_control.h"
#include "pins.h"
#include <Arduino.h>
#include <math.h>
#include <avr/wdt.h>
#include "state.h"
#include "tunes.h"
#include "config.h"

// Simple 100k thermistor using B=3950 equation
// Returns temperature in Celsius
float readThermistor(int pin) {
#if defined(SIMULATE_HEATER) || defined(SIMULATE_GCODE_INPUT)
    // In debug mode simulate a simple linear temperature ramp
    static float simTemp = 25.0f;
    if (printer.setTemp > simTemp) {
        simTemp += 1.0f;  // increase 1 degC per call
        if (simTemp > printer.setTemp) simTemp = printer.setTemp;
    } else if (printer.setTemp <= 0.0f && simTemp > 25.0f) {
        simTemp -= 1.0f;  // cool down when heater off
        if (simTemp < 25.0f) simTemp = 25.0f;
    }
    printer.rawTemp = (int)(simTemp * 2);  // dummy value for debugging
    return simTemp;
#else
    int sum = 0;
    for (uint8_t i = 0; i < 4; i++) sum += analogRead(pin);
    float raw4 = sum / 4.0f; // oversample to reduce noise
    int raw = sum / 4;
    printer.rawTemp = raw; // keep raw reading for debugging
    if (raw <= 1 || raw >= 1022) {
        return -1000.0f;
    }
    float voltage = raw4 * 5.0f / 1023.0f;
    if (voltage <= 0.0f) {
        return -1000.0f; // invalid reading
    }
    float resistance = (5.0f - voltage) * SERIES_RESISTOR / voltage;
    float tempK = 1.0f / (log(resistance / THERMISTOR_NOMINAL) / BCOEFFICIENT +
                         1.0f / (TEMPERATURE_NOMINAL + 273.15f));
    return tempK - 273.15f;
#endif
}

// External state variables defined in main.ino
extern unsigned long heatStableStart;
extern const unsigned long stableHoldTime;


// Pins from pins.h
extern const int heaterPin;
extern const int tempPin;
extern const int buzzerPin;

void readTemperature() {
    float tempC = readThermistor(tempPin);
    printer.sensorTemp = tempC;
    if (tempC < MIN_HOTEND_TEMP_C) return; // keep invalid samples out of the filter
    static float filtered = 0.0f;
    static bool filterInit = false;
    if (!filterInit) {
        filtered = tempC;
        filterInit = true;
    } else {
        filtered = filtered * 0.7f + tempC * 0.3f;
    }
    printer.currentTemp = filtered;

    #ifdef DEBUG_LOGS
    static unsigned long lastLog = 0;
    unsigned long now = millis();
    if (now - lastLog >= 1000) {
        float voltage = printer.rawTemp * 5.0f / 1023.0f;

        float error = printer.setTemp - printer.currentTemp;
        float pwm = printer.pwmValue; // 請確認在 controlHeater 裡有設這值

        Serial.print(now);
        Serial.print(", ");
        Serial.print(printer.currentTemp);
        Serial.print(", ");
        Serial.print(printer.setTemp);
        Serial.print(", ");
        Serial.print((int)pwm);
        Serial.print(", ");
        Serial.print(printer.heaterOn ? "ON" : "OFF");
        Serial.print(", ");
        Serial.print(printer.Kp);
        Serial.print(", ");
        Serial.print(printer.Ki);
        Serial.print(", ");
        Serial.print(printer.Kd);
        Serial.print(", ");
        Serial.print(error);
        Serial.print(", ");
        Serial.println(printer.pwmValue);

        lastLog = now;
    }
    #endif

}

// Turn the heater off and refuse to heat again until the board is reset.
static void latchFault(const __FlashStringHelper* reason) {
    digitalWrite(heaterPin, LOW); // also detaches PWM from the pin
    printer.setTemp = 0.0f;
    printer.heaterOn = false;
    printer.pwmValue = 0.0f;
    printer.waitingForHeat = false;
    if (!printer.heaterFault) {
        printer.heaterFault = true;
        Serial.print(F("Error: "));
        Serial.print(reason);
        Serial.println(F(" - heater locked, reset board"));
    }
}

static void writeHeater(int pwm) {
#if !(defined(SIMULATE_HEATER) || defined(SIMULATE_GCODE_INPUT))
    analogWrite(heaterPin, pwm);
#endif
    printer.pwmValue = pwm;
    printer.heaterOn = pwm > 0;
}

// Thermal protection, runs on every temperature sample while heating.
// Returns false if a fault was latched.
static bool checkThermalProtection(unsigned long now) {
    enum Phase { HEATING, COOLING, REGULATING };
    static Phase phase = HEATING;
    static unsigned long phaseTarget = 0; // target in centi-degC, 0 = heater was off
    static unsigned long timer = 0;
    static float watchTemp = 0.0f;

    float temp = printer.currentTemp;
    float target = printer.setTemp;
    unsigned long targetKey = target > 0.0f ? (unsigned long)(target * 100.0f) + 1UL : 0UL;

    if (targetKey != phaseTarget) {
        phaseTarget = targetKey;
        timer = now;
        watchTemp = temp;
        phase = (temp > target) ? COOLING : HEATING;
    }
    if (targetKey == 0) return true;

    switch (phase) {
        case HEATING:
            if (temp >= target - TEMP_REACHED_WINDOW_C) {
                phase = REGULATING;
                timer = now;
            } else if (temp >= watchTemp + HEAT_WATCH_INCREASE_C) {
                watchTemp = temp; // still climbing, start a new window
                timer = now;
            } else if (now - timer >= HEAT_WATCH_PERIOD_MS) {
                latchFault(F("Heating failed"));
                return false;
            }
            break;
        case COOLING: // lowered target: being above it is expected
            if (temp <= target + TEMP_REACHED_WINDOW_C) {
                phase = REGULATING;
                timer = now;
            } else if (temp <= watchTemp - HEAT_WATCH_INCREASE_C) {
                watchTemp = temp;
                timer = now;
            } else if (temp >= watchTemp + RUNAWAY_ABOVE_C) {
                latchFault(F("Thermal runaway"));
                return false;
            }
            break;
        case REGULATING:
            if (temp > target - RUNAWAY_BELOW_C && temp < target + RUNAWAY_ABOVE_C) {
                timer = now;
            } else if (now - timer >= RUNAWAY_PERIOD_MS) {
                latchFault(F("Thermal runaway"));
                return false;
            }
            break;
    }
    return true;
}

static void updatePid(unsigned long now) {
    static float lastTemp = 0.0f;
    static float dTerm = 0.0f;
    static bool active = false;

    if (printer.setTemp <= 0.0f) {
        active = false;
        writeHeater(0);
        return;
    }
    if (!active) {
        active = true;
        printer.integral = 0.0f;
        dTerm = 0.0f;
        lastTemp = printer.currentTemp;
        printer.lastTime = now - PID_INTERVAL_MS;
    }
    if (now - printer.lastTime < PID_INTERVAL_MS) return;

    float elapsed = (now - printer.lastTime) / 1000.0f;
    printer.lastTime = now;

    float error = printer.setTemp - printer.currentTemp;
    // Derivative on measurement, low-passed: one ADC count is ~0.9 degC at 200 degC
    float rate = (printer.currentTemp - lastTemp) / elapsed;
    lastTemp = printer.currentTemp;
    dTerm += 0.25f * (rate - dTerm);

    float base = printer.Kp * error - printer.Kd * dTerm;
    float integral = printer.integral + error * elapsed;
    float output = base + printer.Ki * integral;
    // Anti-windup: do not integrate further into saturation
    if (!((output > 1.0f && error > 0.0f) || (output < 0.0f && error < 0.0f))) {
        printer.integral = constrain(integral, -PID_INTEGRAL_LIMIT, PID_INTEGRAL_LIMIT);
    }
    output = constrain(base + printer.Ki * printer.integral, 0.0f, 1.0f);
    writeHeater((int)(output * 255.0f + 0.5f));
}

static void updateHeatStable(unsigned long now) {
    if (printer.setTemp <= 0.0f) {
        printer.heatDoneBeeped = false;
        heatStableStart = 0;
        return;
    }
    if (fabs(printer.currentTemp - printer.setTemp) >= TEMP_REACHED_WINDOW_C) {
        heatStableStart = 0;
        return;
    }
    if (heatStableStart == 0) heatStableStart = now;
    if (!printer.heatDoneBeeped && now - heatStableStart >= stableHoldTime) {
#ifndef NO_TUNES
        playTune(TUNE_HEAT_DONE);
#else
        simpleBeep(buzzerPin, 1000, 200);
#endif
        printer.heatDoneBeeped = true;
    }
}

void controlHeater() {
    static uint8_t badReadings = 0;
    unsigned long now = millis();
    heaterWatchdogKick();

    if (printer.heaterFault) {
        writeHeater(0);
        return;
    }
    if (printer.setTemp > MAX_HOTEND_TEMP_C) printer.setTemp = MAX_HOTEND_TEMP_C;

    // Sensor and over-temperature checks use the unfiltered reading
    float t = printer.sensorTemp;
    bool sensorBad = !isfinite(t) || t < MIN_HOTEND_TEMP_C;
    bool tooHot = !sensorBad && t > MAX_HOTEND_TEMP_C + 15.0f;
    if ((sensorBad && printer.setTemp > 0.0f) || tooHot) {
        writeHeater(0);
        if (++badReadings >= SENSOR_FAULT_SAMPLES) {
            latchFault(sensorBad ? F("Temp sensor fault") : F("Over temperature"));
        }
        return;
    }
    badReadings = 0;

    if (!checkThermalProtection(now)) return;
    updatePid(now);
    updateHeatStable(now);
}

// ----- Watchdog -----
// Interrupt-then-reset mode. The ISR cuts the heater and halts, so a hung
// firmware never restarts mid-print and old Nano bootloaders (which do not
// clear the watchdog) are not sent into a reset loop. If interrupts are
// blocked, the second timeout resets the MCU, which also releases the pin.
void heaterWatchdogBegin() {
    noInterrupts();
    wdt_reset();
    MCUSR &= ~_BV(WDRF);
    WDTCSR = _BV(WDCE) | _BV(WDE);
    WDTCSR = _BV(WDIE) | _BV(WDE) | _BV(WDP3); // 4 s
    interrupts();
}

void heaterWatchdogKick() { wdt_reset(); }

ISR(WDT_vect) {
    digitalWrite(heaterPin, LOW);
    wdt_disable();
    noInterrupts();
    for (;;) {}
}
