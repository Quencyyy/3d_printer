// Minimal Arduino stand-in: runs the real firmware sources on a PC, with
// virtual time, a simple hotend model and stdin/stdout as the serial port.
#pragma once
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
using std::isfinite; using std::isnan; using std::max; using std::min;
#define HIGH 1
#define LOW 0
#define INPUT_PULLUP 2
#define OUTPUT 1
#define CHANGE 1
#define A0 14
#define A1 15
#define A2 16
#define A3 17
#define constrain(x, a, b) ((x) < (a) ? (a) : ((x) > (b) ? (b) : (x)))
struct __FlashStringHelper;
#define F(s) ((const __FlashStringHelper*)(s))
typedef uint8_t byte;
unsigned long millis();
unsigned long micros();
void delay(unsigned long ms);
void delayMicroseconds(unsigned int us);
inline void pinMode(int, int) {}
void digitalWrite(int pin, int value);
int digitalRead(int pin);
int analogRead(int pin);
void analogWrite(int pin, int value);
struct SerialPort {
    int available();
    int peek();
    int read();
    void write(const char* s);
    void print(const __FlashStringHelper* s) { write((const char*)s); }
    void print(const char* s) { write(s); }
    void print(char c) { char b[2] = {c, 0}; write(b); }
    void print(double v, int d = 2) { char b[40]; snprintf(b, 40, "%.*f", d, v); write(b); }
    void print(long v) { char b[24]; snprintf(b, 24, "%ld", v); write(b); }
    void print(int v) { print((long)v); }
    void print(unsigned long v) { print((long)v); }
    template <class T> void println(T v) { print(v); println(); }
    void println(double v, int d) { print(v, d); println(); }
    void println() { write("\r\n"); }
};
extern SerialPort Serial;
