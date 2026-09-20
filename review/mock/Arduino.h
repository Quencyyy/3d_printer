#pragma once
#include <cmath>
#include <algorithm>
#include <string>
#include <cstring>
#include <cstdlib>
#include <cstdint>
using std::isfinite; using std::isnan;
struct __FlashStringHelper {};
#define F(s) reinterpret_cast<const __FlashStringHelper*>(s)
#define HIGH 1
#define LOW 0
#define A0 14
#define A1 15
#define A2 16
#define A3 17
#define min(a,b) ((a)<(b)?(a):(b))
#define max(a,b) ((a)>(b)?(a):(b))
#define constrain(v,a,b) ((v)<(a)?(a):((v)>(b)?(b):(v)))
extern unsigned long clockUs; extern long pulses[30]; extern int pwm; extern int adc;
inline unsigned long millis(){return clockUs/1000;}
inline void delayMicroseconds(unsigned long n){clockUs+=n;}
inline void delay(unsigned long n){clockUs+=1000*n;}
inline void digitalWrite(int pin,int v){if(v)pulses[pin]++;}
inline int digitalRead(int){return LOW;}
inline int analogRead(int){return adc;}
inline void analogWrite(int,int v){pwm=v;}
struct MockSerial {
 std::string input, output;
 int available(){return !input.empty();}
 size_t readBytesUntil(char c,char* b,size_t n){size_t end=input.find(c); if(end==std::string::npos)end=input.size(); size_t k=(std::min)(n,end); memcpy(b,input.data(),k);input.erase(0,k+(k==end&&end<input.size()));return k;}
 void print(const __FlashStringHelper* s){output+=reinterpret_cast<const char*>(s);}
 void print(const char* s){output+=s;}
 void print(char* s){output+=s;}
 void print(char c){output+=c;}
 template<class T> void print(T v){output+=std::to_string(v);}
 void print(float v,int){print(v);}
 void println(){output+='\n';}
 template<class T> void println(T v){print(v);println();}
};
extern MockSerial Serial;
