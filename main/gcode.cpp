// gcode.cpp - serial protocol and command execution (see PROTOCOL.md)
#include "gcode.h"
#include "tunes.h"
#include "state.h"
#include "pins.h"
#include "temp_control.h"
#include <string.h>
#include <stdlib.h>
#include <math.h>
#include <ctype.h>
#include "config.h"

extern int currentFeedrate;
extern void saveSettingsToEEPROM();

static const uint8_t LINE_SIZE = 96;
static const char RT_ABORT = 0x18; // Ctrl-X, acted on at any time

static char rxBuf[LINE_SIZE];
static uint8_t rxLen = 0;
static bool rxOverflow = false;
static bool rxReady = false;

static long lastLine = 0;        // last accepted line number
static bool strictLines = false; // set by M110 P1: only numbered lines are accepted
static bool cmdActive = false;   // a command is waiting for its "ok"
static bool cmdNumbered = false;
static bool waitingForButton = false;
static unsigned long lastRxTime = 0;
static unsigned long reportInterval = 0;
static unsigned long lastReport = 0;

#ifdef SIMULATE_GCODE_INPUT
static const char *debugCommands[] = {
    "M104 S200", "M290 E100", "G90", "G92 X0 Y0 Z0 E0", "G1 X10 Y10 F800",
    "G1 E50 F600", "G1 X20 Y20 F800", "G1 E100 F600", "M105", "M400",
};
static const uint8_t debugCommandCount = sizeof(debugCommands) / sizeof(debugCommands[0]);
static uint8_t debugIndex = 0;
#endif

// ----- Replies: every accepted line gets exactly one "ok" or "!!" -----

static void beginOk() {
    Serial.print(F("ok"));
    if (cmdNumbered) {
        Serial.print(F(" N"));
        Serial.print(lastLine);
    }
    cmdActive = false;
}

static void finishCommand() {
    if (!cmdActive) return; // already answered, e.g. by a halt
    beginOk();
    Serial.println();
}

static void printTemps() {
    Serial.print(F("T:"));
    Serial.print(printer.currentTemp, 1);
    Serial.print(F(" /"));
    Serial.print(printer.setTemp, 1);
}

void haltPrinter(const __FlashStringHelper* reason) {
    digitalWrite(heaterPin, LOW);
    printer.setTemp = 0.0f;
    printer.heaterOn = false;
    printer.pwmValue = 0.0f;
    printer.waitingForHeat = false;
    printer.dwellActive = false;
    printer.paused = false;
    printer.halted = true;
    waitingForButton = false;
    cmdActive = false;
    rxReady = false;
    rxLen = 0;
    rxOverflow = false;
    Serial.print(F("!! "));
    Serial.println(reason);
}

// Automatic report, also sent while a command is running. N lets the host
// tell a lost line or a lost "ok" from a command that is still busy.
static void reportStatus() {
    unsigned long now = millis();
    if (reportInterval == 0 || now - lastReport < reportInterval) return;
    lastReport = now;
    printTemps();
    Serial.print(F(" S:"));
    if (printer.halted) Serial.print(F("halted"));
    else if (printer.paused) Serial.print(F("paused"));
    else if (cmdActive) Serial.print(F("busy"));
    else Serial.print(F("idle"));
    Serial.print(F(" N"));
    Serial.println(lastLine);
}

// The heater must not stay on forever when the host disappears.
static void checkHostTimeout() {
    if (printer.setTemp <= 0.0f || (cmdActive && !printer.paused)) {
        if (cmdActive) lastRxTime = millis();
        return;
    }
    if (millis() - lastRxTime >= HOST_TIMEOUT_MS) haltPrinter(F("HOST_TIMEOUT"));
}

void pumpSerial() {
    while (Serial.available()) {
        int c = Serial.peek();
        if (c == RT_ABORT) {
            Serial.read();
            haltPrinter(F("ABORTED"));
            continue;
        }
        if (rxReady) break; // keep the rest until this line is handled
        Serial.read();
        lastRxTime = millis();
        if (c == '\n' || c == '\r') {
            if (rxLen > 0 || rxOverflow) {
                rxBuf[rxLen] = '\0';
                rxReady = true;
                // Emergency stop must work while another command is running
                if (strncmp(rxBuf, "M112", 4) == 0) haltPrinter(F("ABORTED"));
            }
        } else if (rxLen < LINE_SIZE - 1) {
            rxBuf[rxLen++] = (char)toupper(c);
        } else {
            rxOverflow = true;
        }
    }
    reportStatus();
    checkHostTimeout();
}

// ----- Parsing -----

// Parses a plain decimal. Unlike strtod it rejects exponents (X1E5), INF and NAN.
static bool parseNumber(const char* p, float& out) {
    char num[16];
    uint8_t n = 0;
    bool digit = false;
    while (*p == ' ') p++;
    while (n < sizeof(num) - 1 && (isdigit((unsigned char)*p) || *p == '.' ||
                                   (n == 0 && (*p == '-' || *p == '+')))) {
        if (isdigit((unsigned char)*p)) digit = true;
        num[n++] = *p++;
    }
    num[n] = '\0';
    if (!digit) return false;
    out = (float)atof(num);
    return true;
}

static bool param(const char* line, char key, float& out) {
    const char* p = strchr(line, key);
    return p && parseNumber(p + 1, out);
}

static bool hasParam(const char* line, char key) { return strchr(line, key) != nullptr; }

static void stripComments(char* s) {
    char* w = s;
    bool paren = false;
    for (char* r = s; *r && *r != ';'; r++) {
        if (*r == '(') paren = true;
        else if (*r == ')') paren = false;
        else if (!paren) *w++ = *r;
    }
    while (w > s && isspace((unsigned char)w[-1])) w--;
    *w = '\0';
}

static void requestResend() {
    Serial.print(F("rs N"));
    Serial.println(lastLine + 1);
}

// Validates "N<line> <command>*<checksum>". Returns the command to execute,
// or nullptr when the line was rejected or answered here.
static char* acceptLine(char* line, bool overflow) {
    cmdNumbered = false;
    while (*line == ' ') line++;
    if (overflow) { requestResend(); return nullptr; }

    if (*line != 'N') {
        // A damaged numbered line may have lost its 'N' but still has '*'
        if (strchr(line, '*') || strictLines) { requestResend(); return nullptr; }
        stripComments(line);
        cmdActive = true;
        return line;
    }

    char* star = strrchr(line, '*');
    if (!star || !isdigit((unsigned char)star[1])) { requestResend(); return nullptr; }
    uint8_t sum = 0;
    for (char* p = line; p < star; p++) sum ^= (uint8_t)*p;
    char* end;
    long given = strtol(star + 1, &end, 10);
    while (*end == ' ') end++;
    if (*end || given != sum) { requestResend(); return nullptr; }
    *star = '\0';

    long n = strtol(line + 1, &end, 10);
    char* cmd = end;
    while (*cmd == ' ') cmd++;
    stripComments(cmd);

    if (strncmp(cmd, "M110", 4) == 0 && !isdigit((unsigned char)cmd[4])) {
        char* p = strchr(cmd, 'N');
        lastLine = p ? strtol(p + 1, nullptr, 10) : n;
        strictLines = strchr(cmd, 'P') != nullptr;
    } else if (n == lastLine) {
        // The host missed our answer: acknowledge again, never run it twice
        if (printer.halted) { Serial.println(F("!! HALTED")); return nullptr; }
        cmdNumbered = true;
        cmdActive = true;
        finishCommand();
        return nullptr;
    } else if (n != lastLine + 1) {
        requestResend();
        return nullptr;
    } else {
        lastLine = n;
    }
    cmdNumbered = true;
    cmdActive = true;
    return cmd;
}

// ----- Commands -----

static void handleMove(const char* g, bool allowExtrude) {
    float f;
    if (param(g, 'F', f) && f >= 1.0f) currentFeedrate = (int)min(f, 30000.0f);

    float tx = 0, ty = 0, tz = 0, te = 0;
    bool hx = param(g, 'X', tx);
    bool hy = param(g, 'Y', ty);
    bool hz = param(g, 'Z', tz);
    bool he = allowExtrude && param(g, 'E', te);
    if (useAbsoluteXYZ) {
        if (!hx) tx = printer.posX;
        if (!hy) ty = printer.posY;
        if (!hz) tz = printer.posZ;
    }
    float distE = 0;
    if (he) distE = (useRelativeE ? te : te - printer.posE) * flowrateMultiplier;
    float targetE = useRelativeE ? distE : printer.posE + distE;

    printer.nextX = tx;
    printer.nextY = ty;
    printer.nextZ = tz;
    printer.nextE = targetE;

    float rate = constrain(currentFeedrate * feedrateMultiplier, 1.0f, 30000.0f);
    moveAxes(tx, ty, tz, targetE, (int)rate);
}

static void echoLine(const __FlashStringHelper* msg, const char* g) {
    Serial.print(F("echo:"));
    Serial.print(msg);
    Serial.println(g);
}

static bool homeOne(int stepPin, int dirPin, int endstop, const char* label, float& pos) {
    if (!homeAxis(stepPin, dirPin, endstop, label, HOMING_TIMEOUT_MS)) {
        if (!printer.halted) haltPrinter(F("HOMING_FAILED"));
        return false;
    }
    pos = 0.0f;
    echoLine(F("homed "), label);
    return true;
}

static void handleHome(const char* g) {
    bool hx = hasParam(g, 'X'), hy = hasParam(g, 'Y'), hz = hasParam(g, 'Z');
    if (!hx && !hy && !hz) hx = hy = hz = true;
    // Stop at the first failure so a lost X never drives Z into the bed
    if (hx && !homeOne(stepPinX, dirPinX, endstopX, "X", printer.posX)) return;
    if (hy && !homeOne(stepPinY, dirPinY, endstopY, "Y", printer.posY)) return;
    if (hz) homeOne(stepPinZ, dirPinZ, endstopZ, "Z", printer.posZ);
}

static void setSteps(const char* g, char axis, float& spm) {
    float v;
    if (param(g, axis, v) && v >= 1.0f && v <= 10000.0f) spm = v;
}

static void printSettings() {
    Serial.print(F("M301 P")); Serial.print(printer.Kp, 4);
    Serial.print(F(" I")); Serial.print(printer.Ki, 4);
    Serial.print(F(" D")); Serial.println(printer.Kd, 4);
    Serial.print(F("M92 X")); Serial.print(stepsPerMM_X);
    Serial.print(F(" Y")); Serial.print(stepsPerMM_Y);
    Serial.print(F(" Z")); Serial.print(stepsPerMM_Z);
    Serial.print(F(" E")); Serial.println(stepsPerMM_E);
}

static void echoValue(const __FlashStringHelper* name, float value) {
    Serial.print(F("echo:"));
    Serial.print(name);
    Serial.println(value);
}

// Commands that finish later return without calling finishCommand().
static void execute(char* g) {
    float v;
    char type = g[0];
    int code = -1;
    if ((type == 'G' || type == 'M') && isdigit((unsigned char)g[1])) code = atoi(g + 1);
    if (code >= 0 && strchr(g, '.') && g[2] == '.') code = -1; // G0.5 etc.
    const char* a = g + 1; // arguments, past the command letter

    if (printer.halted) {
        bool allowed = type == '\0' ||
            (type == 'M' && (code == 105 || code == 110 || code == 114 || code == 115 ||
                             code == 84 || code == 155 || code == 999));
        if (!allowed) {
            cmdActive = false;
            Serial.println(F("!! HALTED"));
            return;
        }
    }

    if (type == 'G') {
        switch (code) {
            case 0: handleMove(a, false); break;
            case 1: handleMove(a, true); break;
            case 4: {
                float ms = 0;
                if (param(a, 'S', v)) ms = v * 1000.0f;
                else if (param(a, 'P', v)) ms = v;
                if (ms > 0) {
                    printer.dwellUntil = millis() + (unsigned long)ms;
                    printer.dwellActive = true;
                    return;
                }
                break;
            }
            case 21: break; // millimetres, the only supported unit
            case 28: handleHome(a); break;
            case 90: useAbsoluteXYZ = true; break;
            case 91: useAbsoluteXYZ = false; break;
            case 92: {
                bool any = false;
                if (param(a, 'X', v)) { printer.posX = v; any = true; }
                if (param(a, 'Y', v)) { printer.posY = v; any = true; }
                if (param(a, 'Z', v)) { printer.posZ = v; any = true; }
                if (param(a, 'E', v)) { printer.posE = v; printer.extrusionStartMM = v; any = true; }
                if (!any) {
                    printer.posX = printer.posY = printer.posZ = printer.posE = 0.0f;
                    printer.extrusionStartMM = 0.0f;
                }
                break;
            }
            default:
                // Skipping an unknown motion command would ruin the print
                haltPrinter(F("UNSUPPORTED_G"));
                return;
        }
    } else if (type == 'M') {
        switch (code) {
            case 0:
                waitingForButton = true;
                enterPauseMode();
                Serial.println(F("echo:paused"));
                return;
            case 82: useRelativeE = false; break;
            case 83: useRelativeE = true; break;
            case 84:
                digitalWrite(motorEnablePin, HIGH);
                printer.motorsEnabled = false;
                break;
            case 92:
                setSteps(a, 'X', stepsPerMM_X);
                setSteps(a, 'Y', stepsPerMM_Y);
                setSteps(a, 'Z', stepsPerMM_Z);
                setSteps(a, 'E', stepsPerMM_E);
                printSettings();
                break;
            case 104:
            case 109:
                if (!param(a, 'S', v) && !(code == 109 && param(a, 'R', v))) {
                    echoLine(F("missing S: "), g);
                    break;
                }
                printer.setTemp = constrain(v, 0.0f, MAX_HOTEND_TEMP_C);
                printer.heatDoneBeeped = false;
                heatStableStart = 0;
                echoValue(F("target "), printer.setTemp);
                if (code == 109 && printer.setTemp > 0.0f) {
                    printer.waitingForHeat = true;
                    return;
                }
                break;
            case 105:
                beginOk();
                Serial.print(' ');
                printTemps();
                Serial.println();
                return;
            case 110: break; // handled in acceptLine()
            case 112: haltPrinter(F("ABORTED")); return;
            case 114:
                Serial.print(F("X:")); Serial.print(printer.posX);
                Serial.print(F(" Y:")); Serial.print(printer.posY);
                Serial.print(F(" Z:")); Serial.print(printer.posZ);
                Serial.print(F(" E:")); Serial.println(printer.posE);
                break;
            case 115: Serial.println(F("FIRMWARE_NAME:MiniPrinter PROTO:1")); break;
            case 155:
                if (param(a, 'S', v)) reportInterval = (unsigned long)(constrain(v, 0.0f, 60.0f) * 1000.0f);
                break;
            case 220:
                if (param(a, 'S', v) && v >= 1.0f) feedrateMultiplier = v / 100.0f;
                echoValue(F("feedrate % "), feedrateMultiplier * 100.0f);
                break;
            case 221:
                if (param(a, 'S', v) && v >= 1.0f) flowrateMultiplier = v / 100.0f;
                echoValue(F("flow % "), flowrateMultiplier * 100.0f);
                break;
            case 290:
                if (param(a, 'E', v) && v > 0) {
                    printer.extrusionTotalMM = v;
                    printer.extrusionStartMM = printer.posE;
                    printer.isExtrusionStartSynced = true;
                    printer.progress = 0;
                    echoValue(F("extrusion total "), v);
                }
                break;
            case 301:
                if (param(a, 'P', v) && v >= 0) printer.Kp = v;
                if (param(a, 'I', v) && v >= 0) printer.Ki = v;
                if (param(a, 'D', v) && v >= 0) printer.Kd = v;
                saveSettingsToEEPROM();
                printSettings();
                break;
            case 400:
#ifndef NO_TUNES
                playTune(DEFAULT_TUNE);
#else
                simpleBeep(buzzerPin, 1000, 200);
#endif
                break;
            case 500: saveSettingsToEEPROM(); break;
            case 503:
                printSettings();
                break;
            case 999: // leave halt; a heater fault still needs a reset
                if (printer.heaterFault) {
                    cmdActive = false;
                    Serial.println(F("!! HEATER_FAULT reset board"));
                    return;
                }
                printer.halted = false;
                break;
            default: echoLine(F("ignored: "), g); break;
        }
    } else if (type != '\0') {
        echoLine(F("ignored: "), g);
    }
    finishCommand();
}

void processGcode() {
    pumpSerial();

    if (printer.waitingForHeat) {
        if (printer.heatDoneBeeped &&
            fabs(printer.currentTemp - printer.setTemp) < TEMP_REACHED_WINDOW_C) {
            printer.waitingForHeat = false;
            finishCommand();
        }
        return;
    }
    if (printer.dwellActive) {
        if ((long)(millis() - printer.dwellUntil) >= 0) {
            printer.dwellActive = false;
            finishCommand();
        }
        return;
    }
    if (waitingForButton) { // M0 is answered once the button resumes
        if (printer.paused) return;
        waitingForButton = false;
        finishCommand();
        return;
    }
    if (printer.paused) return;

    char line[LINE_SIZE];
#ifdef SIMULATE_GCODE_INPUT
    if (!rxReady && debugIndex < debugCommandCount) {
        strcpy(line, debugCommands[debugIndex++]);
        Serial.print(F("DBG> "));
        Serial.println(line);
        cmdNumbered = false;
        cmdActive = true;
        execute(line);
        return;
    }
#endif
    if (!rxReady) return;
    strcpy(line, rxBuf);
    bool overflow = rxOverflow;
    rxReady = false;
    rxLen = 0;
    rxOverflow = false;

    char* cmd = acceptLine(line, overflow);
    if (!cmd) return;
    strncpy(printer.currentCmd, cmd, sizeof(printer.currentCmd) - 1);
    printer.currentCmd[sizeof(printer.currentCmd) - 1] = '\0';
    execute(cmd);
}
