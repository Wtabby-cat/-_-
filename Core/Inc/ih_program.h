#ifndef IH_PROGRAM_H
#define IH_PROGRAM_H
#include <stdint.h>
#define IH_PROGRAM_STAGES 12U
#define IH_PROGRAM_POWER_LIMIT_MAX_W 300
#define IH_PROGRAM_DEFAULT_POWER_LIMIT_W 50
#define IH_PIPE_POWER_LIMIT_W 300
typedef enum { HEAT_LADRC, HEAT_PID, HEAT_FUZZY_LADRC } HeatControlMode;
typedef struct {
  int32_t count, mode, power_limit_w;
  int32_t target_c[IH_PROGRAM_STAGES], hold_s[IH_PROGRAM_STAGES];
} HeatProgram;
static inline int Program_IsPipe(const HeatProgram *p)
{
  return p->count==2 && p->target_c[0]==40 && p->target_c[1]==30 &&
         p->hold_s[0]==60 && p->hold_s[1]==30;
}
/* The temperature controller snapshots the applied plan on START. */
void Program_Init(void);
int Program_Apply(const HeatProgram *program);
int Program_ApplyPowerLimit(int32_t watts);
int Program_TargetsBelow(int32_t trip_c);
int Program_NeedsConfirmation(void);
void Program_RequireConfirmation(void);
const HeatProgram *Program_Get(void);
uint32_t Program_Revision(void);
#endif
