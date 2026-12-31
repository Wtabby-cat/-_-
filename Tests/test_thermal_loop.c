#include "ih_thermal_loop.h"
#include "ih_config.h"
#include <assert.h>
#include <math.h>
#include <stdio.h>

int main(void)
{
  int mode;
  for (mode=HEAT_LADRC;mode<=HEAT_FUZZY_LADRC;++mode) {
    HeatProgram program={2,mode,100,{60,90},{20,20}};
    /* Thesis model with normalized power, 147.61 s time constant and
     * 12.8 s transport delay at 200 ms sampling. */
    float delay[64]={0};
    float temperature=20.0f, max_error_on_hold=0.0f;
    unsigned step, reached_second=0U;
    uint32_t tick=UINT32_MAX-150U;
    ThermalLoop_WaitForRegion(&program);
    assert(ThermalLoop_Phase()==THERMAL_WAIT_REGION && ThermalLoop_PowerW()==0.0f);
    ThermalLoop_Start(temperature,tick);
    assert(ThermalLoop_TargetC()==60);
    for (step=0;step<9000U && ThermalLoop_Phase()!=THERMAL_DONE;++step) {
      float power=ThermalLoop_PowerW(), delayed=delay[step%64U];
      assert(power>=0.0f && power<=100.0f && isfinite(power));
      delay[step%64U]=power;
      temperature+=0.2f/147.61f*(20.0f+163.78f*delayed/IH_THERMAL_POWER_BASE_W-temperature);
      tick+=200U;
      if (ThermalLoop_Phase()==THERMAL_HOLDING)
        max_error_on_hold=fmaxf(max_error_on_hold,fabsf(temperature-(float)ThermalLoop_TargetC()));
      ThermalLoop_Update(temperature,tick,power);
      reached_second |= ThermalLoop_TargetC()==90;
    }
    assert(reached_second && ThermalLoop_Phase()==THERMAL_DONE && ThermalLoop_PowerW()==0.0f);
    assert(step==200U);
    printf("mode %d: two stages completed at %.1f s, %.2f C, hold edge %.2f C\n",
           mode,step*0.2f,temperature,max_error_on_hold);
    program.target_c[0]=500;
    program.power_limit_w=237;
    ThermalLoop_WaitForRegion(&program);
    ThermalLoop_Start(20.0f,0);
    assert(ThermalLoop_PowerW()==237.0f);
  }
  {
    HeatProgram program={3,HEAT_LADRC,50,{80,100,60},{1,1,1}};
    ThermalLoop_WaitForRegion(&program);
    ThermalLoop_Start(40.0f,100U);
    ThermalLoop_Update(41.0f,600U,0.0f);
    ThermalLoop_Update(41.0f,600U,0.0f);
    assert(ThermalLoop_TargetC()==80 && dbg_thermal_hold_ms==500);
    ThermalLoop_Update(42.0f,1300U,0.0f);
    assert(ThermalLoop_TargetC()==100 && dbg_thermal_hold_ms==200);
    assert(!ThermalLoop_Update(42.0f,1300U+IH_WORKPIECE_STALE_MS,0.0f));
    ThermalLoop_Update(43.0f,2200U,0.0f);
    assert(ThermalLoop_TargetC()==60 && dbg_thermal_hold_ms==100);
    ThermalLoop_Update(44.0f,3100U,0.0f);
    assert(ThermalLoop_Phase()==THERMAL_DONE && ThermalLoop_PowerW()==0);
  }
  puts("PASS: normalized controllers, power ceiling, timed stages, cached-sample rejection and tick wrap");
  return 0;
}
