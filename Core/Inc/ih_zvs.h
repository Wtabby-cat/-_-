#ifndef IH_ZVS_H
#define IH_ZVS_H
#include "ih_config.h"

/* Near-sinusoidal tank current, symmetric 50% bridge legs. At the
 * limiting commutation the current zero follows the edge by
 * lag - (180 - bridge_shift)/2 electrical degrees. */
static inline float ZvsDeadTimeDeg(uint32_t frequency100)
{
  return (float)frequency100 * (3600.0f * IH_PWM_DEADTIME_TICKS / 170000000.0f);
}
#endif
