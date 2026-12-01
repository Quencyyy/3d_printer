#pragma once

struct PrinterState {
    // 溫度控制
    float setTemp;
    float currentTemp;
    float sensorTemp;    // last unfiltered reading, for safety checks
    bool heaterFault;    // latched until reset
    bool halted;         // refuses motion and heating until M999
    int rawTemp; // last raw ADC value for debugging
    bool heatDoneBeeped;
    bool waitingForHeat;
    float pwmValue;

    // 馬達與進度
    float posX, posY, posZ, posE;
    float extrusionStartMM, extrusionTotalMM;
    int progress;
    bool isExtrusionStartSynced;

    // 動態狀態
    bool heaterOn;
    bool motorsEnabled;

    // 顯示與動作
    char movingAxis;
    int movingDir;
    unsigned long lastMoveTime;

    // PID
    float Kp, Ki, Kd;
    float integral;
    unsigned long lastTime;

    // 暫停狀態 (M0)
    bool paused;

    // Non-blocking dwell (G4)
    bool dwellActive;
    unsigned long dwellUntil;

    // Upcoming and remaining move tracking
    float nextX, nextY, nextZ, nextE; // next target or relative move
    bool hasNextMove;
    long remainingStepsX, remainingStepsY, remainingStepsZ, remainingStepsE; // remaining steps during move
    int signX, signY, signZ, signE; // direction of current move

    // Last processed command for LCD serial monitor
    char currentCmd[33];
};

extern PrinterState printer;

void resetPrinterState();
void updateProgress();
