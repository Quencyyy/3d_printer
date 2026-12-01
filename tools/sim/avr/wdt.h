#pragma once
inline void wdt_reset(){} inline void wdt_disable(){} inline void noInterrupts(){} inline void interrupts(){}
#define _BV(x) (1<<(x))
enum{WDRF,WDCE,WDE,WDIE,WDP3}; static int MCUSR,WDTCSR;
#define ISR(x) void x##_f()
