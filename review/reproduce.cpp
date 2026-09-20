#include "mock/Arduino.h"
#include <iostream>
#include <cassert>
#include "../main/state.h"
#include "../main/pins.h"
#include "../main/gcode.h"
#include "../main/temp_control.h"
unsigned long clockUs=1000000; long pulses[30]={}; int pwm=0,adc=512; MockSerial Serial;
bool useAbsoluteXYZ=true,useRelativeE=false; int displayMode=0,currentFeedrate=1200;
float stepsPerMM_X=25,stepsPerMM_Y=25,stepsPerMM_Z=25,stepsPerMM_E=25,feedrateMultiplier=1,flowrateMultiplier=1;
unsigned long heatStableStart=0; extern const unsigned long stableHoldTime=3000;
void checkButton(){} void updateLCD(){} void runTemperatureTask(){} void saveSettingsToEEPROM(){} void enterPauseMode(){printer.paused=true;} void simpleBeep(int,int,int){}
void cmd(const char* s){Serial.input=std::string(s)+"\n";processGcode();}
void reset(){resetPrinterState();useAbsoluteXYZ=true;useRelativeE=false;flowrateMultiplier=1;memset(pulses,0,sizeof(pulses));Serial.output.clear();}
int main(){
 reset();cmd("M83");cmd("G91");for(int i=0;i<100;i++)cmd("G1 X0.4 E0.015 F600");
 std::cout<<"Short segments: logical E="<<printer.posE<<", E pulses="<<pulses[stepPinE]<<" (ideal rounded total: 38)\n";assert(pulses[stepPinE]==0);
 reset();cmd("M109 S200");cmd("G92 E123");std::cout<<"During M109: input consumed="<<Serial.input.empty()<<", E="<<printer.posE<<" (expected queued or executed after ready: 123)\n";assert(Serial.input.empty()&&printer.posE==0);
 reset();cmd("G1 X1 ; E10");std::cout<<"Inline comment: E="<<printer.posE<<" (expected 0)\n";assert(printer.posE==10);
 reset();cmd("M221 S50");cmd("G1 E10");cmd("G1 E20");std::cout<<"50% absolute flow: E pulses="<<pulses[stepPinE]<<" (expected 250)\n";assert(pulses[stepPinE]==313);
 reset();cmd("G92 E100");cmd("G91");cmd("G1 E-2 F300");std::cout<<"README end retract: E pulses="<<pulses[stepPinE]<<" (expected 50 for 2mm; actual 102mm)\n";assert(pulses[stepPinE]==2550);
 reset();printer.currentTemp=190;printer.setTemp=200;printer.extrusionTotalMM=100;controlHeater();clockUs+=181000000;controlHeater();std::cout<<"Heat timeout with progress enabled: target="<<printer.setTemp<<", PWM="<<pwm<<" (expected fault/off)\n";assert(printer.setTemp==200&&pwm>0);
 printer.extrusionTotalMM=-1;controlHeater();std::cout<<"Same elapsed time without progress: target="<<printer.setTemp<<", PWM="<<pwm<<"\n";assert(printer.setTemp==0&&pwm==0);
 std::cout<<"All 6 defect reproductions confirmed. No printer connected.\n";
}
