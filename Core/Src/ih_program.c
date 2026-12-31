#include "ih_program.h"
#include "ih_config.h"
static HeatProgram applied;
static uint32_t revision;
static uint8_t pending_confirmation;
void Program_Init(void)
{
  uint32_t i;
  pending_confirmation=0U;
  applied.mode = HEAT_LADRC;
#if IH_TEMPERATURE_OUTER_LOOP
  applied.count = 2; applied.power_limit_w = IH_PIPE_POWER_LIMIT_W;
#else
  applied.count = 3; applied.power_limit_w = IH_PROGRAM_DEFAULT_POWER_LIMIT_W;
#endif
  revision = 1U;
  for (i = 0; i < IH_PROGRAM_STAGES; ++i) {
#if IH_TEMPERATURE_OUTER_LOOP
    applied.target_c[i]=i==0U ? 40 : 30;
    applied.hold_s[i]=i==0U ? 60 : 30;
#else
    applied.target_c[i] = i == 0U ? 60 : i == 1U ? 90 : 120;
    applied.hold_s[i] = i == 0U ? 600 : i == 1U ? 1800 : i == 2U ? 3600 : 300;
#endif
  }
}
int Program_Apply(const HeatProgram *p)
{
  uint32_t i;
#if IH_PIPE_FIXTURE
  Program_RequireConfirmation();
#endif
  if (p->count < 1 || p->count > (int32_t)IH_PROGRAM_STAGES ||
      p->mode < 0 || p->mode > 2 || p->power_limit_w < 1 || p->power_limit_w > IH_PROGRAM_POWER_LIMIT_MAX_W) return 0;
  for (i = 0; i < (uint32_t)p->count; ++i)
    if (p->target_c[i] < 1 || p->target_c[i] > 999 || p->hold_s[i] < 1 || p->hold_s[i] > 9999) return 0;
  applied = *p;
  pending_confirmation=0U;
  ++revision;
  return 1;
}
int Program_ApplyPowerLimit(int32_t watts)
{
  /* The power page owns one field. Never commit or discard a stage draft. */
  if (watts<1 || watts>IH_PROGRAM_POWER_LIMIT_MAX_W) return 0;
  applied.power_limit_w=watts;
  ++revision;
  return 1;
}
int Program_TargetsBelow(int32_t trip_c)
{
  int32_t i;
  for (i=0;i<applied.count;i++) if (applied.target_c[i]>=trip_c) return 0;
  return 1;
}
int Program_NeedsConfirmation(void) { return pending_confirmation; }
void Program_RequireConfirmation(void) { pending_confirmation=1U; }
const HeatProgram *Program_Get(void) { return &applied; }
uint32_t Program_Revision(void) { return revision; }
