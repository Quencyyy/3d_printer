#include "motion.h"
#include "pins.h"
#include "state.h"
#include "gcode.h"
#include <Arduino.h>
#include "config.h"

// Access button handling from main program
extern void checkButton();
extern void runTemperatureTask();
extern bool useRelativeE;
extern int displayMode;
extern void updateLCD();


// Calculate step count and apply extrusion limits
static long calculateSteps(char axis, float currentPos, float &distance, float spm) {
    if (axis == 'E' && distance > 0) {
        extern float eMaxPositionMM;
        if (currentPos + distance > eMaxPositionMM) {
            distance = eMaxPositionMM - currentPos;
            if (distance <= 0) return 0;
        }
    }
    return lroundf(fabsf(distance * spm));
}

// Set motor direction based on travel distance
static void setMotorDirection(int dirPin, float distance) {
    int dir = (distance >= 0.0f) ? HIGH : LOW;
    digitalWrite(dirPin, dir);
}

// Simple acceleration control
static void moveWithAccel(int stepPin, long steps, long minDelay) {
    const int ACCEL_STEPS = 50;
    long startDelay = minDelay * 2;  // start slower then ramp up
    int rampSteps = min(steps / 2, (long)ACCEL_STEPS);
    long delayDelta = rampSteps > 0 ? (startDelay - minDelay) / rampSteps : 0;
    long currentDelay = startDelay;

    unsigned long lastPoll = millis();
    for (long i = 0; i < steps; i++) {
        digitalWrite(stepPin, HIGH);
        delayMicroseconds(STEP_PULSE_HIGH_US);
        digitalWrite(stepPin, LOW);

        unsigned long now = millis();
        if (now - lastPoll >= 50) {
            lastPoll = now;
            checkButton();
            runTemperatureTask();
            if (printer.heaterFault) return;
            if (displayMode == 1) updateLCD();
        }

        delayMicroseconds(currentDelay);

        if (rampSteps > 0) {
            if (i < rampSteps) {
                // acceleration zone
                currentDelay = max(minDelay, currentDelay - delayDelta);
            } else if (i >= steps - rampSteps) {
                // deceleration zone
                currentDelay = min(startDelay, currentDelay + delayDelta);
            }
        }
    }
}

void moveAxis(int stepPin, int dirPin, float& pos, float target, int feedrate, char axis) {
    float distance;
    if (axis == 'E' && useRelativeE) {
        distance = target;
    } else {
        distance = useAbsoluteXYZ ? target - pos : target;
    }

    float spm = stepsPerMM_X;
    if (axis == 'Y') spm = stepsPerMM_Y;
    else if (axis == 'Z') spm = stepsPerMM_Z;
    else if (axis == 'E') spm = stepsPerMM_E;

    long steps = calculateSteps(axis, pos, distance, spm);
#ifdef SIMULATE_EXTRUDER
    if (axis == 'E') {
        pos += distance; // update without physical movement
        return;
    }
#endif
    if (steps == 0) {
        pos += distance; // update by actual movement (likely zero)
        return;
    }

    digitalWrite(motorEnablePin, LOW);
    printer.motorsEnabled = true;
    setMotorDirection(dirPin, distance);

    long stepPeriod = (long)(60000000.0 / (feedrate * spm));
    // account for pulse high time so resulting period matches commanded F
    long minDelay = max((long)STEP_PULSE_GAP_MIN_US, stepPeriod - (long)STEP_PULSE_HIGH_US);

    moveWithAccel(stepPin, steps, minDelay);

    // Update position once using final travel distance
    pos += distance;
    printer.lastMoveTime = millis();
}

bool homeAxis(int stepPin, int dirPin, int endstopPin, const char* label, unsigned long timeoutMs) {
    digitalWrite(motorEnablePin, LOW);
    printer.motorsEnabled = true;
    digitalWrite(dirPin, LOW);
    unsigned long start = millis();
    unsigned long lastPoll = millis();
    while (digitalRead(endstopPin) == HIGH) {
        unsigned long now = millis();
        if ((long)(now - start) >= (long)timeoutMs) {
            digitalWrite(motorEnablePin, HIGH);
            printer.motorsEnabled = false;
            Serial.print(F("ERROR: "));
            Serial.print(label);
            Serial.println(F(" Homing timeout"));
            return false;
        }
        digitalWrite(stepPin, HIGH);
        delayMicroseconds(HOMING_STEP_PULSE_HIGH_US);
        digitalWrite(stepPin, LOW);
        delayMicroseconds(HOMING_STEP_GAP_US);

        if (now - lastPoll >= 20) {
            lastPoll = now;
            checkButton();
            runTemperatureTask();
            if (printer.paused || printer.heaterFault) {
                digitalWrite(motorEnablePin, HIGH);
                printer.motorsEnabled = false;
                Serial.print(F("ERROR: "));
                Serial.print(label);
                Serial.println(F(" Homing aborted"));
                return false;
            }
        }
    }
    Serial.print(F("ok ")); Serial.print(label); Serial.println(F(" Homed"));
    printer.lastMoveTime = millis();
    return true;
}

// Accelerated multi-axis movement using Bresenham/DDA
static void moveWithAccelSync(long stepsX, long stepsY, long stepsZ, long stepsE,
                              long maxSteps, long minDelay) {
    const int ACCEL_STEPS = 50;
    long startDelay = minDelay * 2;
    int rampSteps = min(maxSteps / 2, (long)ACCEL_STEPS);
    long delayDelta = rampSteps > 0 ? (startDelay - minDelay) / rampSteps : 0;
    long currentDelay = startDelay;

    long errX = maxSteps / 2;
    long errY = maxSteps / 2;
    long errZ = maxSteps / 2;
    long errE = maxSteps / 2;

    unsigned long lastPoll = millis();
    for (long i = 0; i < maxSteps; i++) {
        bool doX = false, doY = false, doZ = false, doE = false;
        if (stepsX) { errX -= stepsX; if (errX < 0) { errX += maxSteps; doX = true; } }
        if (stepsY) { errY -= stepsY; if (errY < 0) { errY += maxSteps; doY = true; } }
        if (stepsZ) { errZ -= stepsZ; if (errZ < 0) { errZ += maxSteps; doZ = true; } }
        if (stepsE) { errE -= stepsE; if (errE < 0) { errE += maxSteps; doE = true; } }

        if (doX) digitalWrite(stepPinX, HIGH);
        if (doY) digitalWrite(stepPinY, HIGH);
        if (doZ) digitalWrite(stepPinZ, HIGH);
#ifndef SIMULATE_EXTRUDER
        if (doE) digitalWrite(stepPinE, HIGH);
#endif
    if (doX || doY || doZ || doE) delayMicroseconds(STEP_PULSE_HIGH_US);
        if (doX) { digitalWrite(stepPinX, LOW); if (printer.remainingStepsX > 0) printer.remainingStepsX--; }
        if (doY) { digitalWrite(stepPinY, LOW); if (printer.remainingStepsY > 0) printer.remainingStepsY--; }
        if (doZ) { digitalWrite(stepPinZ, LOW); if (printer.remainingStepsZ > 0) printer.remainingStepsZ--; }
#ifndef SIMULATE_EXTRUDER
        if (doE) { digitalWrite(stepPinE, LOW); if (printer.remainingStepsE > 0) printer.remainingStepsE--; }
#else
        if (doE && printer.remainingStepsE > 0) printer.remainingStepsE--;
#endif

        unsigned long now = millis();
        if (now - lastPoll >= 50) {
            lastPoll = now;
            checkButton();
            runTemperatureTask();
            if (printer.heaterFault) return;
            if (displayMode == 1) updateLCD();
        }

        delayMicroseconds(currentDelay);

        if (rampSteps > 0) {
            if (i < rampSteps) {
                currentDelay = max(minDelay, currentDelay - delayDelta);
            } else if (i >= maxSteps - rampSteps) {
                currentDelay = min(startDelay, currentDelay + delayDelta);
            }
        }
    }
}

void moveAxes(float targetX, float targetY, float targetZ, float targetE, int feedrate) {
    float distX = useAbsoluteXYZ ? targetX - printer.posX : targetX;
    float distY = useAbsoluteXYZ ? targetY - printer.posY : targetY;
    float distZ = useAbsoluteXYZ ? targetZ - printer.posZ : targetZ;
    float distE;
    if (useRelativeE) {
        distE = targetE;
    } else {
        distE = targetE - printer.posE;
    }

    float spmX = stepsPerMM_X;
    float spmY = stepsPerMM_Y;
    float spmZ = stepsPerMM_Z;
    float spmE = stepsPerMM_E;

    long stepsX = calculateSteps('X', printer.posX, distX, spmX);
    long stepsY = calculateSteps('Y', printer.posY, distY, spmY);
    long stepsZ = calculateSteps('Z', printer.posZ, distZ, spmZ);
    long stepsE = calculateSteps('E', printer.posE, distE, spmE);
#ifndef SIMULATE_EXTRUDER
    if (stepsE > 0 && printer.currentTemp < MIN_EXTRUDE_TEMP_C) {
        // posE still advances so the skipped length is not extruded later
        Serial.println(F("WARN: Cold extrusion prevented"));
        stepsE = 0;
    }
#endif

    long maxSteps = max(max(stepsX, stepsY), max(stepsZ, stepsE));
    if (maxSteps == 0) {
        printer.posX += distX;
        printer.posY += distY;
        printer.posZ += distZ;
        printer.posE += distE;
        return;
    }

    if (distE != 0) {
        if (printer.extrusionTotalMM == -1) {
            Serial.println(F("WARN: extrusionTotalMM unset"));
        }
        if (!printer.isExtrusionStartSynced) {
            printer.extrusionStartMM = printer.posE;
            printer.isExtrusionStartSynced = true;
        }
    }

    digitalWrite(motorEnablePin, LOW);
    printer.motorsEnabled = true;
    setMotorDirection(dirPinX, distX);
    setMotorDirection(dirPinY, distY);
    setMotorDirection(dirPinZ, distZ);
#ifndef SIMULATE_EXTRUDER
    setMotorDirection(dirPinE, distE);
#endif

    float spmLongest = spmX;
    if (stepsY >= stepsX && stepsY >= stepsZ && stepsY >= stepsE) spmLongest = spmY;
    else if (stepsZ >= stepsX && stepsZ >= stepsY && stepsZ >= stepsE) spmLongest = spmZ;
    else if (stepsE >= stepsX && stepsE >= stepsY && stepsE >= stepsZ) spmLongest = spmE;

    long stepPeriod = (long)(60000000.0 / (feedrate * spmLongest));
    long minDelay = max((long)STEP_PULSE_GAP_MIN_US, stepPeriod - (long)STEP_PULSE_HIGH_US);

    moveWithAccelSync(stepsX, stepsY, stepsZ, stepsE, maxSteps, minDelay);

    printer.posX += distX;
    printer.posY += distY;
    printer.posZ += distZ;
    printer.posE += distE;

    updateProgress();

    char axis = 'X';
    float disp = distX;
    float absDist = fabsf(distX);
    if (fabsf(distY) > absDist) { axis='Y'; absDist=fabsf(distY); disp = distY; }
    if (fabsf(distZ) > absDist) { axis='Z'; absDist=fabsf(distZ); disp = distZ; }
    if (fabsf(distE) > absDist) { axis='E'; absDist=fabsf(distE); disp = distE; }
    printer.movingAxis = axis;
    printer.movingDir = (disp >= 0) ? 1 : -1;
    printer.lastMoveTime = millis();
}

