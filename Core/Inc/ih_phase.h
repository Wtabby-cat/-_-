#ifndef IH_PHASE_H
#define IH_PHASE_H
#include <stdint.h>

typedef enum {
  PHASE_OK, PHASE_NO_CAPTURE, PHASE_ADC_INVALID, PHASE_CT_DISABLED,
  PHASE_WINDOW_CLIPPED, PHASE_STALE, PHASE_BAD_CONFIG,
  PHASE_CURRENT_WEAK, PHASE_VOLTAGE_WEAK, PHASE_CURRENT_QUALITY,
  PHASE_VOLTAGE_QUALITY, PHASE_SNAPSHOT_CLIPPED, PHASE_FIT_FAILED
} PhaseReject;

typedef struct {
  float degrees; /* voltage phase minus current phase; [-180,180] */
  float raw_degrees, compensation_deg;
  float quality_i, quality_v;
  float fundamental_power_w;
  float raw_fundamental_power_w;
  float rms_i_adc_v, rms_v_adc_v;
  uint32_t reject; /* PhaseReject; zero only for an accepted fit */
} PhaseResult;

/* Fit DC + sine + cosine at the actual PWM frequency to a contiguous block
 * of paired ADC samples. No PLL/control action and no assumption PF=cos(phi)
 * for distorted waveforms. Returns 0 for weak, clipped or incoherent input. */
int Phase_Calculate(const uint32_t *pairs, uint32_t count, float frequency_hz, PhaseResult *out);
#endif
