#ifndef IH_PROGRAM_H
#define IH_PROGRAM_H
#include <stdint.h>
#define IH_PROGRAM_STAGES 12U
#define IH_PROGRAM_POWER_LIMIT_MAX_W 9999
#define IH_PROGRAM_DEFAULT_POWER_LIMIT_W 50
typedef struct {
  int32_t count, mode, power_limit_w;
  int32_t target_c[IH_PROGRAM_STAGES], hold_s[IH_PROGRAM_STAGES];
} HeatProgram;
/* Applied power limit is consumed by the power loop. Temperature settings
 * remain configuration for the future temperature controller. */
void Program_Init(void);
int Program_Apply(const HeatProgram *program);
const HeatProgram *Program_Get(void);
uint32_t Program_Revision(void);
#endif
