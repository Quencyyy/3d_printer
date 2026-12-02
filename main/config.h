#pragma once

// Uncomment to feed predefined G-code without host software
// When enabled the heater output is mocked and test G-code is fed
// automatically. Motors will move according to the commands unless
// SIMULATE_EXTRUDER is also defined.
//#define SIMULATE_GCODE_INPUT

// Uncomment to bypass real heater control and simulate temperature readings
//#define SIMULATE_HEATER

// Skip real extruder movement when simulating
//#define SIMULATE_EXTRUDER

// Uncomment to enable verbose serial logging from readTemperature()
//#define DEBUG_LOGS

// Safety limits
#define MAX_HOTEND_TEMP_C 280.0f
#define MIN_HOTEND_TEMP_C -20.0f       // below this the sensor is considered broken
#define SENSOR_FAULT_SAMPLES 3
#define MIN_EXTRUDE_TEMP_C 170.0f      // E moves are ignored below this
#define TEMP_REACHED_WINDOW_C 2.0f
// Heating up: must gain this many degC in every period
#define HEAT_WATCH_INCREASE_C 2.0f
#define HEAT_WATCH_PERIOD_MS 30000UL
// At temperature: leaving this band for the whole period is a runaway
#define RUNAWAY_BELOW_C 10.0f
#define RUNAWAY_ABOVE_C 15.0f
#define RUNAWAY_PERIOD_MS 20000UL

// PID gains produce a 0.0-1.0 output ratio
#define DEFAULT_KP 0.086f
#define DEFAULT_KI 0.0042f
#define DEFAULT_KD 0.45f
#define PID_INTERVAL_MS 100UL
#define HOMING_TIMEOUT_MS 15000UL

// Heater on, nothing running and no serial data for this long: halt
#define HOST_TIMEOUT_MS 600000UL

// PID anti-windup integral clamp
#define PID_INTEGRAL_LIMIT 300.0f

// Multi-rate cooperative scheduler intervals
#define TEMP_TASK_INTERVAL_MS 20UL
#define INPUT_TASK_INTERVAL_MS 10UL
#define GCODE_TASK_INTERVAL_MS 5UL
#define DISPLAY_TASK_INTERVAL_MS 100UL

// Motors stay on while heating, paused or dwelling; released after this idle time
#define MOTOR_HOLD_IDLE_MS 120000UL

// Motion limits, mm/s and mm/s^2. Conservative until measured on the machine.
#define MAX_SPEED_X 40.0f
#define MAX_SPEED_Y 40.0f
#define MAX_SPEED_Z 20.0f
#define MAX_SPEED_E 25.0f
#define START_SPEED_MM_S 10.0f
#define ACCEL_MM_S2 400.0f

// Homing: fast touch, back off, slow touch
#define HOMING_FAST_MM_S 15.0f
#define HOMING_SLOW_MM_S 3.0f
#define HOMING_MAX_TRAVEL_MM 60.0f
#define HOMING_BACKOFF_MM 5.0f

// Step pulse timing (microseconds)
#define STEP_PULSE_HIGH_US 10UL
