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

// Keep serial line reads from blocking the control loop for too long
#define SERIAL_READ_TIMEOUT_MS 5UL

// Return `error:` for unsupported commands (Marlin-like host behavior)
#define STRICT_UNKNOWN_GCODE

// PID anti-windup integral clamp
#define PID_INTEGRAL_LIMIT 300.0f

// Multi-rate cooperative scheduler intervals
#define TEMP_TASK_INTERVAL_MS 20UL
#define INPUT_TASK_INTERVAL_MS 10UL
#define GCODE_TASK_INTERVAL_MS 5UL
#define DISPLAY_TASK_INTERVAL_MS 100UL

// Keep stepper drivers enabled for a short idle window to prevent Z drop,
// then release automatically to reduce heat.
#define MOTOR_HOLD_IDLE_MS 3000UL

// Step pulse timing (microseconds)
#define STEP_PULSE_HIGH_US 10UL
#define STEP_PULSE_GAP_MIN_US 20UL
#define HOMING_STEP_PULSE_HIGH_US 10UL
#define HOMING_STEP_GAP_US 400UL
