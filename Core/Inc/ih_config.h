#ifndef IH_CONFIG_H
#define IH_CONFIG_H

/* Board calibration. ADC voltage = physical quantity * SCALE + BIAS. */
/* User measured MCU VDDA/VREF+ at 3.37 V. ADC AND DAC share this reference.
 * This is separate from the analogue 3.3 V/V gains and the 3.3-ohm burden. */
#define IH_ADC_VREF_V             3.370f
/* User-measured common midpoint / zero-crossing reference. */
#define IH_SAMPLE_MIDPOINT_V      1.632f
/* CT 1:1000, new 3.3-ohm burden (formerly 10 ohms), unchanged 5.6 gain. */
#define IH_CURRENT_SCALE          (3.3f * 5.6f / 1000.0f)
#define IH_CURRENT_BIAS_V         IH_SAMPLE_MIDPOINT_V
/* User confirmed the CT at JP7 and LC_C_A -> PA0 are connected. This is an
 * explicit board configuration, NOT automatic unplug detection. Set to 0
 * when intentionally testing without the CT. Gates DISPLAY validity only;
 * ADC acquisition and fixed-reference peak overcurrent checks stay active. */
#ifndef IH_CURRENT_SENSOR_CONNECTED
#define IH_CURRENT_SENSOR_CONNECTED 1
#endif
/* Both voltage dividers: 3 Mohm upper, 7.5 kohm lower; keep amplifier gains. */
#define IH_VOLTAGE_DIVIDER        (7.5f / 3007.5f)
#define IH_RESONANT_SCALE         (IH_VOLTAGE_DIVIDER * 0.4f * 3.3f)
#define IH_RESONANT_BIAS_V        IH_SAMPLE_MIDPOINT_V
/* Field-verified for this CT: red -> JP7-1, black -> JP7-2.
 * Swapping the previous connection changed ~+163 deg / negative watts
 * to ~-17 deg / positive watts. Retain +1 and preserve signed power.
 * The analogue-path relative delay below is a provisional bench setting. */
#define IH_POWER_POLARITY         1.0f
/* User-authorized fixed-delay trial, NOT a completed calibration. Positive
 * means the voltage path lags the current path. Delay current samples for
 * covariance and rotate the fitted voltage/current phase by +360*f*delay.
 * Power control uses the estimate after first lock. Positive power limits
 * use the same estimate. Phase tracking keeps its established raw constraint.
 * Set to 0 to restore uncompensated operation. Keep within the history size. */
#ifndef IH_SAMPLE_REL_DELAY_NS
#define IH_SAMPLE_REL_DELAY_NS    2400U
#endif
#if IH_SAMPLE_REL_DELAY_NS > 4000U
#error Relative delay must be between 0 and 4000 ns
#endif
#define IH_ADC_CLIP_MARGIN        8U
/* 170 MHz / 4 / (12.5 sampling + 12.5 conversion). Phase capture rejects
 * blocks interrupted by the injected PA7/temperature conversions. */
#define IH_ADC_REGULAR_SAMPLE_HZ  1700000.0f
#define IH_PHASE_SAMPLES          256U
#define IH_PHASE_MIN_RMS_ADC_V    0.010f
#define IH_PHASE_MIN_CURRENT_QUALITY 0.70f
/* Phase-shifted bridge voltage is pulsed: its fundamental need not contain
 * most of its total energy. Current is expected to be close to sinusoidal. */
#define IH_PHASE_MIN_VOLTAGE_QUALITY 0.35f
#define IH_ZC_THRESHOLD_V         IH_SAMPLE_MIDPOINT_V
#define IH_DAC_CODE(v)            ((uint32_t)((v) / IH_ADC_VREF_V * 4095.0f))

/* PA7 feeds COMP2 and ADC2_IN4: Vadc = Vbus * 7.5 / 3007.5 * 3.3. */
#define IH_BUS_SCALE              (IH_VOLTAGE_DIVIDER * 3.3f)
#define IH_BUS_BIAS_V             0.0f
/* User requested nominal conversion only: no empirical gain, offset,
 * piecewise fit, zero suppression or trim. Display/mean/peak share it. */
/* User-selected maxima, shared by MCU validation and the HMI keypad. */
#define IH_LIMIT_OV_MAX_V         380
#define IH_LIMIT_UV_MAX_V         379
#define IH_LIMIT_OC_PEAK_MAX_A    70
#define IH_LIMIT_OT_MAX_C         999
/* Fixed hardware ceiling; saved parameters set lower software trips.
 * Nominal 380 V ceiling is ~3.127182 V (DAC 3799 at VREF+=3.37 V).
 * Physical protection accuracy still depends on the analogue chain. */
#define IH_HW_OVP_V               ((float)IH_LIMIT_OV_MAX_V * IH_BUS_SCALE + IH_BUS_BIAS_V)
#define IH_HW_OCP_V               (IH_CURRENT_BIAS_V + (float)IH_LIMIT_OC_PEAK_MAX_A * IH_CURRENT_SCALE)
#define IH_BUS_SAMPLE_MS          10U
#define IH_BUS_BURST_PERIOD_MS    20U
#define IH_BUS_BURST_SCANS        32U
#define IH_ADC_STALE_MS           100U
#define IH_BUS_STALE_MS           100U
/* Continuous low samples, not a blind delay after START. Start/reset still
 * require bus > UV immediately; invalid data and other trips are immediate. */
#define IH_UV_CONFIRM_MS          40U
/* PA2/PA3 COMPONENT temperature front ends are not populated yet. Do not interpret
 * floating ADC inputs as temperatures. Set both connected and gain only
 * after the circuit/calibration is known. Celsius = Vadc * gain + offset. */
#ifndef IH_TEMP1_CONNECTED
#define IH_TEMP1_CONNECTED        0
#define IH_TEMP1_GAIN_C_PER_V     0.0f
#define IH_TEMP1_OFFSET_C         0.0f
#endif
#ifndef IH_TEMP2_CONNECTED
#define IH_TEMP2_CONNECTED        0
#define IH_TEMP2_GAIN_C_PER_V     0.0f
#define IH_TEMP2_OFFSET_C         0.0f
#endif
#define IH_TEMP_FILTER_ALPHA      0.25f
/* USART2 PC vision link: PA15 RX, PB3 TX, 115200 8N1. */
#ifndef IH_WORKPIECE_UART_ENABLED
#define IH_WORKPIECE_UART_ENABLED  1
#endif
#define IH_WORKPIECE_UART_BAUD     115200U
#define IH_WORKPIECE_STALE_MS      2000U
/* One-shot NTC bypass: wait for fresh valid DC bus >= 10 V after MCU boot. */
#define IH_RELAY_ON_V             10.0f
#define IH_RELAY_SETTLE_MS        20U
#define IH_PWM_PRIME_MS           2U
#define IH_PWM_SOFTSTART_MS       500U
#define IH_PWM_START_MDEG         2000U
#define IH_PWM_RAMP_MAX_STEP_MS   5U
/* Frequency is kHz * 100. Display phase uses IH_SAMPLE_REL_DELAY_NS. */
#define IH_TRACK_MIN_FREQ100     1100U
#define IH_TRACK_MAX_FREQ100     4000U
#define IH_TRACK_DEFAULT_LO100   1500U
#define IH_TRACK_DEFAULT_HI100   4000U
/* Probe ceiling before the power controller takes over after phase lock. */
#define IH_PWM_FIXED_PHASE10     600U
/* 25-30 V bench: high-frequency narrow pulses have poor current SNR.
 * Descend at 20 degrees first, then ramp at 30 kHz before phase acquisition.
 * Signed-power, ADC, voltage and current protections remain active. */
#ifndef IH_LOW_BUS_STARTUP
#define IH_LOW_BUS_STARTUP        1
#endif
#define IH_LOW_BUS_MIN_V          25.0f
#define IH_LOW_BUS_MAX_V          30.0f
#define IH_LOW_BUS_PROBE100       3000U
#define IH_LOW_BUS_PROBE_PHASE10  200U
#define IH_LOW_BUS_ACQUIRE_PHASE10 1200U
#define IH_LOW_BUS_SWEEP_MS       10U
#define IH_LOW_BUS_COARSE_STEP100 20U
/* Watt base for the tuned thermal model and gains. */
#define IH_THERMAL_POWER_BASE_W   150.0f
/* Set to 0 for constant-power control at the applied HMI limit. */
#ifndef IH_TEMPERATURE_OUTER_LOOP
#define IH_TEMPERATURE_OUTER_LOOP  1
#endif
/* Keep the pipe tuning when the operator edits a stage. */
#ifndef IH_PIPE_FIXTURE
#define IH_PIPE_FIXTURE (IH_TEMPERATURE_OUTER_LOOP && IH_LOW_BUS_STARTUP)
#endif
#define IH_THERMAL_HOLD_BAND_C      2.0f
#define IH_THERMAL_SAMPLE_MS       100U
/* From a stopped bridge, let cooling build enough demand for phase acquisition.
 * The HMI ceiling can lower this threshold. Running power can still taper to zero. */
#define IH_THERMAL_RESTART_W        20.0f
/* Initial tuning from thesis table 3-2. Validate against the real workpiece. */
#define IH_THERMAL_B0               3.0f
#define IH_THERMAL_WC               0.025f
#define IH_THERMAL_WO               0.11f
#define IH_THERMAL_FUZZY_E          0.03f
#define IH_THERMAL_FUZZY_EC         0.008f
#define IH_THERMAL_FUZZY_WC         0.0065f
#define IH_THERMAL_FUZZY_WO         0.03f
#define IH_THERMAL_PID_KP           0.012f
#define IH_THERMAL_PID_KI           0.00013f
#define IH_THERMAL_PID_KD           0.03f
#define IH_THERMAL_RATE_TAU_S       2.0f
/* Pipe ROI mean, tuned against the 2026-12-30 power/temperature records.
 * PID output and LADRC input are normalized by IH_THERMAL_POWER_BASE_W. */
#define IH_PIPE_PID_KP              0.080f
#define IH_PIPE_PID_KI              0.0005f
#define IH_PIPE_PID_KD              0.050f
#define IH_PIPE_B0                  2.0f
#define IH_PIPE_WC                  0.18f
#define IH_PIPE_WO                  0.45f
#define IH_PIPE_FUZZY_WC            0.025f
#define IH_PIPE_FUZZY_WO            0.065f
/* Trip on valid power feedback at the applied HMI ceiling plus this margin. */
#define IH_POWER_TRIP_MARGIN_W   100.0f
#define IH_POWER_MIN_PHASE10     20U
#define IH_POWER_MAX_PHASE10     1800U
#define IH_POWER_KP_PHASE10_W    1.5f
#define IH_POWER_KI_PHASE10_WS   5.0f
#define IH_POWER_FILTER_ALPHA    0.20f
#define IH_POWER_RISE_W_S        25.0f
#define IH_POWER_UP_PHASE10_S    200.0f
#define IH_POWER_DOWN_PHASE10_S  600.0f
#define IH_POWER_FRESH_MS        30U
#define IH_POWER_STALE_MS        100U
#define IH_POWER_REVERSE_W       (-2.0f)
#define IH_POWER_REVERSE_MS      100U
#define IH_SEARCH_STEP100        10U
#define IH_TRACK_SETTLE_MS       50U
#define IH_TRACK_SIGNAL_MS       250U
#define IH_SEARCH_TIMEOUT_MS     15000U
#define IH_PLL_TIMEOUT_MS        12000U
#define IH_PLL_MIN_TARGET_DEG    10.0f
/* Test tuning: extra angular reserve beyond dead time and the lock band. */
#define IH_ZVS_RESERVE_DEG       5.0f
#define IH_ZVS_LAG_ADVANCE_MAX_DEG 4.0f
#define IH_PWM_DEADTIME_TICKS    85U /* DIV1, 170 MHz */
#define IH_BUS_FEEDFORWARD_TAU_S 0.10f
#define IH_PLL_BAND_DEG          3.0f
#define IH_PLL_FINE_BAND_DEG     0.5f
#define IH_PLL_MIN_PHASE_DEG     3.0f
#define IH_PLL_LOCK_MS           300U
#define IH_PLL_KP_HZ_PER_DEG     8.0f
#define IH_PLL_KI_HZ_PER_DEG_S   160.0f
#define IH_PLL_MAX_STEP100       5.0f
#define IH_RESET_STABLE_MS        200U
#define IH_ADC_BUF_SIZE           256U
#define IH_HMI_BAUD               9600U
#define IH_HMI_REFRESH_MS         1000U
#define IH_HMI_BOOT_MS            1500U
#define IH_HMI_QUERY_TIMEOUT_MS   600U
#define IH_HMI_RESYNC_MS          3000U
/* Visible build identifier for field diagnostics. */
#if IH_TEMPERATURE_OUTER_LOOP
#define IH_FW_DIAG_VERSION        120230U
#else
#define IH_FW_DIAG_VERSION        120219U
#endif

/* No guessed physical protection thresholds: configure/save on page 5. */
#define IH_DEFAULT_OV_V           0
#define IH_DEFAULT_UV_V           0
#define IH_DEFAULT_OC_A           0
#define IH_DEFAULT_OT1_C          0
#define IH_DEFAULT_OT2_C          0
#define IH_DEFAULT_OT3_C          0

#define IH_POWER_OUTPUTS (HRTIM_OUTPUT_TA1 | HRTIM_OUTPUT_TA2 | HRTIM_OUTPUT_TB1 | HRTIM_OUTPUT_TB2)
#define IH_POWER_TIMERS  (HRTIM_TIMERID_MASTER | HRTIM_TIMERID_TIMER_A | HRTIM_TIMERID_TIMER_B)
#endif
