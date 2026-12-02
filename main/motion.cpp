#include "motion.h"
#include "pins.h"
#include "state.h"
#include "gcode.h"
#include "config.h"
#include <Arduino.h>
#include <math.h>

extern void checkButton();
extern void runTemperatureTask();
extern int displayMode;
extern void updateLCD();

static const int stepPins[4] = {stepPinX, stepPinY, stepPinZ, stepPinE};
static const int dirPins[4] = {dirPinX, dirPinY, dirPinZ, dirPinE};
// Fraction of a step still owed to each axis. Without it every short segment
// would be rounded on its own and the error would add up over the print.
static float residual[4] = {0, 0, 0, 0};
static unsigned long lastPoll = 0;

static float stepsPerMM(uint8_t axis) {
    switch (axis) {
        case 0: return stepsPerMM_X;
        case 1: return stepsPerMM_Y;
        case 2: return stepsPerMM_Z;
        default: return stepsPerMM_E;
    }
}

static void enableMotors() {
    digitalWrite(motorEnablePin, LOW);
    printer.motorsEnabled = true;
    printer.lastMoveTime = millis();
}

void runMotorHoldTask() {
    if (!printer.motorsEnabled) return;
    unsigned long now = millis();
    // Releasing the motors loses the position: hold them while a job is alive
    if (printer.setTemp > 0.0f || printer.waitingForHeat || printer.dwellActive || printer.paused) {
        printer.lastMoveTime = now;
        return;
    }
    if (now - printer.lastMoveTime >= MOTOR_HOLD_IDLE_MS) {
        digitalWrite(motorEnablePin, HIGH);
        printer.motorsEnabled = false;
    }
}

// Keeps heater, button and serial alive. Returns false when the move must stop.
static bool service() {
    unsigned long now = millis();
    if (now - lastPoll >= 20) {
        lastPoll = now;
        checkButton();
        runTemperatureTask();
        if (displayMode == 1) updateLCD();
    }
    return !printer.halted;
}

// Waits for the next step time. Absolute deadlines keep the commanded speed
// regardless of how long the code between two steps takes.
static bool waitStep(unsigned long& next, unsigned long period) {
    next += period;
    do {
        if (!service()) return false;
    } while ((long)(micros() - next) < 0);
    // Too late: continue from now instead of rushing to catch up
    unsigned long now = micros();
    if ((long)(now - next) > (long)(period / 2)) next = now;
    return true;
}

static void setDir(uint8_t axis, bool positive) {
    digitalWrite(dirPins[axis], positive ? HIGH : LOW);
}

static void pulse(uint8_t axis) {
    digitalWrite(stepPins[axis], HIGH);
    delayMicroseconds(STEP_PULSE_HIGH_US);
    digitalWrite(stepPins[axis], LOW);
}

// ----- Homing -----

static bool endstopHit(int pin) {
    return digitalRead(pin) == LOW && digitalRead(pin) == LOW;
}

// Steps until the endstop reads 'wanted' or the travel is used up.
static bool seek(uint8_t axis, int pin, bool positive, bool wanted, float mm, float speed,
                 unsigned long start, unsigned long timeoutMs) {
    long maxSteps = lroundf(mm * stepsPerMM(axis));
    unsigned long period = (unsigned long)(1000000.0f / (speed * stepsPerMM(axis)));
    setDir(axis, positive);
    unsigned long next = micros();
    for (long i = 0; endstopHit(pin) != wanted; i++) {
        if (i >= maxSteps || millis() - start >= timeoutMs || printer.paused) return false;
        pulse(axis);
        if (!waitStep(next, period)) return false;
    }
    return true;
}

bool homeAxis(uint8_t axis, int endstopPin, unsigned long timeoutMs) {
    enableMotors();
    unsigned long start = millis();
    // Fast approach, back off until released, then touch again slowly
    bool ok = seek(axis, endstopPin, false, true, HOMING_MAX_TRAVEL_MM, HOMING_FAST_MM_S, start, timeoutMs) &&
              seek(axis, endstopPin, true, false, HOMING_BACKOFF_MM, HOMING_SLOW_MM_S, start, timeoutMs) &&
              seek(axis, endstopPin, false, true, HOMING_BACKOFF_MM, HOMING_SLOW_MM_S, start, timeoutMs);
    residual[axis] = 0;
    printer.lastMoveTime = millis();
    return ok;
}

// ----- Moves -----

void moveAxes(float targetX, float targetY, float targetZ, float targetE, int feedrate) {
    float* pos[4] = {&printer.posX, &printer.posY, &printer.posZ, &printer.posE};
    float target[4] = {targetX, targetY, targetZ, targetE};
    float dist[4];
    for (uint8_t i = 0; i < 4; i++) {
        bool relative = (i == 3) ? useRelativeE : !useAbsoluteXYZ;
        if (relative) target[i] += *pos[i];
        dist[i] = target[i] - *pos[i];
    }

    if (dist[3] != 0 && !printer.isExtrusionStartSynced) {
        printer.extrusionStartMM = printer.posE;
        printer.isExtrusionStartSynced = true;
    }

    // Flow scaling changes the steps only; posE stays what the file asked for
    float stepDist[4] = {dist[0], dist[1], dist[2], dist[3] * flowrateMultiplier};
#ifndef SIMULATE_EXTRUDER
    static bool coldWarned = false;
    if (dist[3] != 0) {
        if (printer.currentTemp < MIN_EXTRUDE_TEMP_C) {
            if (!coldWarned) Serial.println(F("echo:cold extrusion prevented"));
            coldWarned = true;
            stepDist[3] = 0;
        } else {
            coldWarned = false;
        }
    }
#else
    stepDist[3] = 0;
#endif

    long steps[4];
    long maxSteps = 0;
    for (uint8_t i = 0; i < 4; i++) {
        float exact = stepDist[i] * stepsPerMM(i) + residual[i];
        long n = lroundf(exact);
        residual[i] = exact - n;
        if (n != 0) setDir(i, n > 0);
        steps[i] = n < 0 ? -n : n;
        if (steps[i] > maxSteps) maxSteps = steps[i];
    }

    float length = sqrtf(dist[0] * dist[0] + dist[1] * dist[1] + dist[2] * dist[2]);
    if (length < 0.0001f) length = fabsf(stepDist[3]);

    if (maxSteps > 0) {
        // A step may be due only because of earlier residuals
        if (length < 0.0001f) length = 0.0001f;
        float speed = feedrate / 60.0f;
        static const float maxSpeed[4] = {MAX_SPEED_X, MAX_SPEED_Y, MAX_SPEED_Z, MAX_SPEED_E};
        for (uint8_t i = 0; i < 4; i++) {
            float part = fabsf(stepDist[i]) / length;
            if (part * speed > maxSpeed[i]) speed = maxSpeed[i] / part;
        }
        // Everything below is in steps of the dominant axis. The rate is also
        // capped for tiny moves whose step comes from a residual.
        float perMM = maxSteps / length;
        float cruise = speed * perMM;
        float cap = 0;
        for (uint8_t i = 0; i < 4; i++)
            if (steps[i] == maxSteps) cap = maxSpeed[i] * stepsPerMM(i);
        if (cruise > cap) cruise = cap;
        float v0 = min(cruise, START_SPEED_MM_S * perMM);
        float accel2 = 2.0f * ACCEL_MM_S2 * perMM;
        long ramp = 0;
        if (cruise > v0) ramp = (long)min((cruise * cruise - v0 * v0) / accel2, maxSteps / 2.0f);

        enableMotors();
        long err[4];
        for (uint8_t i = 0; i < 4; i++) err[i] = maxSteps / 2;
        unsigned long cruisePeriod = (unsigned long)(1000000.0f / cruise);
        unsigned long next = micros();
        for (long s = 0; s < maxSteps; s++) {
            uint8_t mask = 0;
            for (uint8_t i = 0; i < 4; i++) {
                err[i] -= steps[i];
                if (err[i] < 0) {
                    err[i] += maxSteps;
                    mask |= 1 << i;
                    digitalWrite(stepPins[i], HIGH);
                }
            }
            delayMicroseconds(STEP_PULSE_HIGH_US);
            for (uint8_t i = 0; i < 4; i++)
                if (mask & (1 << i)) digitalWrite(stepPins[i], LOW);

            long edge = min(s, maxSteps - 1 - s); // distance to the nearer end
            unsigned long period = cruisePeriod;
            if (edge < ramp) period = (unsigned long)(1000000.0f / sqrtf(v0 * v0 + accel2 * edge));
            if (!waitStep(next, period)) return;
        }
    }

    uint8_t shown = 0;
    for (uint8_t i = 0; i < 4; i++) {
        *pos[i] = target[i];
        if (fabsf(dist[i]) > fabsf(dist[shown])) shown = i;
    }
    updateProgress();
    printer.movingAxis = "XYZE"[shown];
    printer.movingDir = dist[shown] >= 0 ? 1 : -1;
    printer.lastMoveTime = millis();
}
