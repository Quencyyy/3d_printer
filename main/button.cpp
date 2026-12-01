#include "button.h"
#include "pins.h"
#include <Arduino.h>

// Polled from the main loop and from long moves. A level must stay unchanged
// for the debounce time, so bounces and motor noise are ignored and a short
// tap can never be mistaken for a button that is still held down.
static bool stableState = HIGH; // pull-up button
static bool lastRaw = HIGH;
static bool justFlag = false;
static unsigned long rawSince = 0;
static unsigned long pressStart = 0;
static unsigned long debounceMsVal = 25;

void initButton(int pin, unsigned long debounceMs) {
    pinMode(pin, INPUT_PULLUP);
    stableState = lastRaw = digitalRead(pin);
    rawSince = millis();
    debounceMsVal = debounceMs;
}

void updateButton() {
    bool raw = digitalRead(buttonPin);
    unsigned long now = millis();
    if (raw != lastRaw) {
        lastRaw = raw;
        rawSince = now;
    } else if (raw != stableState && now - rawSince >= debounceMsVal) {
        stableState = raw;
        if (raw == LOW) {
            pressStart = rawSince;
            justFlag = true;
        }
    }
}

bool isPressed() {
    return stableState == LOW;
}

bool justPressed() {
    bool was = justFlag;
    justFlag = false;
    return was;
}

bool longPressed(unsigned long ms) {
    return isPressed() && (millis() - pressStart >= ms);
}
