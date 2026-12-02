// usage: sim <virtual seconds per real second> <report file>
// SIM_FAULT=endstop: endstops never trigger. SIM_FAULT=sensor: thermistor falls
// out once 190 C is reached. The report is rewritten every 100 ms of real time.
#include "Arduino.h"
#include "config.h"
#include "gcode.h"
#include "motion.h"
#include "state.h"
#include "temp_control.h"
#include <poll.h>
#include <string>
#include <time.h>
#include <unistd.h>

static unsigned long long us = 1000000;
static int pins[32], pwm;
static long pos[4], pulses[4];
static const int stepPins[4] = {2, 3, 4, 12}, dirPins[4] = {5, 6, 7, 13};
static std::string rx;
static double hot = 25, sensed = 25, speed = 20;
static unsigned long long modelUs = 1000000;
static const char* fault;
static const char* reportPath;
static double realStart;
SerialPort Serial;

int currentFeedrate = 1200, displayMode = 0;
unsigned long heatStableStart = 0;
extern const unsigned long stableHoldTime = 3000;
bool useAbsoluteXYZ = true, useRelativeE = false;
float feedrateMultiplier = 1, flowrateMultiplier = 1;
float stepsPerMM_X = 25, stepsPerMM_Y = 25, stepsPerMM_Z = 25, stepsPerMM_E = 25;
void checkButton() {}
void updateLCD() {}
void simpleBeep(int, int, int) {}
void saveSettingsToEEPROM() {}
void enterPauseMode() { printer.paused = true; }
void runTemperatureTask() { readTemperature(); controlHeater(); pumpSerial(); }

static double realNow() {
    timespec t; clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec + t.tv_nsec / 1e9;
}
static void report() {
    static double last = 0;
    if (realNow() - last < 0.1) return;
    last = realNow();
    std::string tmp = std::string(reportPath) + ".tmp";
    FILE* f = fopen(tmp.c_str(), "w");
    if (!f) return;
    fprintf(f, "{\"pos\":[%ld,%ld,%ld,%ld],\"pulses\":[%ld,%ld,%ld,%ld],\"pwm\":%d,\"hot\":%.1f,"
               "\"halted\":%d,\"set\":%.1f,\"motors\":%d,\"us\":%llu}\n", pos[0], pos[1], pos[2], pos[3], pulses[0], pulses[1],
               pulses[2], pulses[3], pwm, hot, printer.halted, printer.setTemp, pins[8] == LOW, us);
    fclose(f);
    rename(tmp.c_str(), reportPath);
}
static void advance(unsigned long long d) {
    us += d;
    while (us - modelUs >= 10000) {
        modelUs += 10000;
        hot += 0.01 * (40 * pwm / 255.0 - 0.105 * (hot - 25)) / 12;
        static bool out = false;
        if (fault && !strcmp(fault, "sensor") && hot > 190) out = true;
        sensed += 0.01 * ((out ? 25 : hot) - sensed) / 4;
    }
    double ahead = (us - 1000000) / 1e6 / speed - (realNow() - realStart);
    if (ahead > 0.002) { usleep(ahead * 1e6); report(); }
}
unsigned long micros() { advance(4); return us; }
unsigned long millis() { return us / 1000; }
void delay(unsigned long ms) { advance(ms * 1000ull); }
void delayMicroseconds(unsigned int d) { advance(d); }
void digitalWrite(int pin, int v) {
    if (pin == 10 && !v) pwm = 0;
    if (v && !pins[pin])
        for (int i = 0; i < 4; i++)
            if (pin == stepPins[i]) { pos[i] += pins[dirPins[i]] ? 1 : -1; pulses[i]++; }
    pins[pin] = v;
}
int digitalRead(int pin) {
    if (pin < A0 || pin > A2) return HIGH;
    if (fault && !strcmp(fault, "endstop")) return HIGH;
    return pos[pin - A0] <= 0 ? LOW : HIGH;
}
int analogRead(int) {
    double r = 100000 * exp(3950 * (1 / (sensed + 273.15) - 1 / 298.15));
    return lround(1023 * 10000 / (r + 10000));
}
void analogWrite(int, int v) { pwm = v; }
int SerialPort::available() {
    pollfd p = {0, POLLIN, 0};
    while (rx.size() < 63 && poll(&p, 1, 0) > 0) {
        char c;
        if (::read(0, &c, 1) != 1) { report(); _exit(0); }
        rx += c;
    }
    return rx.size();
}
int SerialPort::peek() { return rx.empty() ? -1 : (unsigned char)rx[0]; }
int SerialPort::read() { int c = peek(); if (c >= 0) rx.erase(0, 1); return c; }
void SerialPort::write(const char* s) { if (::write(1, s, strlen(s)) < 0) _exit(0); }

int main(int, char** argv) {
    speed = atof(argv[1]);
    reportPath = argv[2];
    fault = getenv("SIM_FAULT");
    for (int i = 0; i < 3; i++) pos[i] = 100; // 4 mm away from the endstops
    realStart = realNow();
    resetPrinterState();
    Serial.println(F("start MiniPrinter PROTO:1"));
    for (unsigned long last = 0;;) {
        advance(1000);
        pumpSerial();
        if (millis() - last >= TEMP_TASK_INTERVAL_MS) { last = millis(); runTemperatureTask(); }
        if (millis() % 5 == 0) processGcode();
        runMotorHoldTask();
    }
}
