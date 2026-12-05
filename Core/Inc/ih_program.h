#ifndef IH_PROGRAM_H
#define IH_PROGRAM_H
#include <stdint.h>
#define IH_PROGRAM_STAGES 12U
#define IH_PROGRAM_POWER_LIMIT_MAX_W 9999
#define IH_PROGRAM_DEFAULT_POWER_LIMIT_W 50
typedef enum { HEAT_LADRC, HEAT_PID, HEAT_FUZZY_LADRC } HeatControlMode;
typedef struct {
  int32_t count, mode, power_limit_w;
  int32_t target_c[IH_PROGRAM_STAGES], hold_s[IH_PROGRAM_STAGES];
} HeatProgram;
/* The temperature controller snapshots the applied plan on START. */
void Program_Init(void);
int Program_Apply(const HeatProgram *program);
const HeatProgram *Program_Get(void);
uint32_t Program_Revision(void);
#endif
