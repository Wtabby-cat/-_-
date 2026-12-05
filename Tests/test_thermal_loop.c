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
      temperature+=0.2f/147.61f*(20.0f+163.78f*delayed/IH_POWER_TARGET_W-temperature);
      tick+=200U;
      if (ThermalLoop_Phase()==THERMAL_HOLDING)
        max_error_on_hold=fmaxf(max_error_on_hold,fabsf(temperature-(float)ThermalLoop_TargetC()));
      ThermalLoop_Update(temperature,tick,power);
      reached_second |= ThermalLoop_TargetC()==90;
    }
    assert(reached_second && ThermalLoop_Phase()==THERMAL_DONE && ThermalLoop_PowerW()==0.0f);
    assert(fabsf(temperature-90.0f)<=IH_THERMAL_HOLD_BAND_C);
    printf("mode %d: two stages completed at %.1f s, %.2f C, hold edge %.2f C\n",
           mode,step*0.2f,temperature,max_error_on_hold);
  }
  {
    HeatProgram program={1,HEAT_LADRC,50,{60},{1}};
    ThermalLoop_WaitForRegion(&program);
    ThermalLoop_Start(60.0f,100U);
    ThermalLoop_Update(60.0f,300U,0.0f);
    ThermalLoop_Update(60.0f,1100U,0.0f);
    for (unsigned i=0;i<50;++i) ThermalLoop_Update(60.0f,1100U,0.0f);
    assert(ThermalLoop_Phase()==THERMAL_HOLDING && dbg_thermal_hold_ms==800U);
    ThermalLoop_Update(63.0f,1300U,0.0f);
    assert(ThermalLoop_Phase()==THERMAL_HEATING && dbg_thermal_hold_ms==0U);
    assert(!ThermalLoop_Update(60.0f,1300U+IH_WORKPIECE_STALE_MS,0.0f));
    ThermalLoop_Update(60.0f,1500U,0.0f);
    ThermalLoop_Update(60.0f,2500U,0.0f);
    assert(ThermalLoop_Phase()==THERMAL_DONE);
  }
  puts("PASS: normalized controllers, power ceiling, continuous soak, cached-sample rejection and tick wrap");
  return 0;
}
