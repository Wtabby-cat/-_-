#ifndef IH_THERMAL_LOOP_H
#define IH_THERMAL_LOOP_H
#include "ih_program.h"

typedef enum { THERMAL_OFF, THERMAL_HEATING, THERMAL_HOLDING, THERMAL_DONE, THERMAL_WAIT_REGION } ThermalPhase;

void ThermalLoop_WaitForRegion(const HeatProgram *program);
/* Start the controller with the first valid region sample after arming. */
void ThermalLoop_Start(float mean_c, uint32_t sample_tick);
void ThermalLoop_Stop(void);
/* Returns 0 if the interval between temperature samples timed out. Watts are
 * those actually delivered by the actuator, including bridge-off periods. */
int ThermalLoop_Update(float mean_c, uint32_t sample_tick, float delivered_w);
float ThermalLoop_PowerW(void);
int32_t ThermalLoop_TargetC(void);
ThermalPhase ThermalLoop_Phase(void);

extern volatile uint32_t dbg_thermal_stage, dbg_thermal_phase, dbg_thermal_hold_ms;
extern volatile float dbg_thermal_target_c, dbg_thermal_power_w;
extern volatile float dbg_thermal_z1, dbg_thermal_z2, dbg_thermal_wc, dbg_thermal_wo;
#endif
