/* Host-only comparison. No serial port, SWD or GPIO access. */
#include "ih_thermal_loop.h"
#include "ih_config.h"
#include <assert.h>
#include <math.h>
#include <stdio.h>
int main(void)
{
  int mode;
  Program_Init();
  assert(Program_IsPipe(Program_Get()));
  puts("mode,t_s,target_C,mean_C,request_W,model_W,phase,hold_ms");
  for (mode=0;mode<3;++mode) {
    HeatProgram p=*Program_Get();
    /* Initial-rise fit only, 2026-12-15 16:45:21. Keep the thesis
     * time constant fixed. Long-term gain and cooling remain unverified. */
    float temp=18.15f, delay[12]={0}, watts=0.0f;
    unsigned i, start=0, changed=0;
    p.mode=mode;
    ThermalLoop_WaitForRegion(&p);
    ThermalLoop_Start(temp,0);
    /* Allow 20 simulated minutes for both stages including passive cooling. */
    for (i=0;i<6000 && ThermalLoop_Phase()!=THERMAL_DONE;++i) {
      float request=ThermalLoop_PowerW(), old=delay[i%12];
      assert(isfinite(request) && request>=0 && request<=p.power_limit_w);
      printf("%d,%.1f,%d,%.4f,%.3f,%.3f,%d,%u\n",mode,i*.2,ThermalLoop_TargetC(),temp,request,watts,ThermalLoop_Phase(),dbg_thermal_hold_ms);
      if (request==0) { watts=0; start=0; }
      else if (start || request>=20) {
        if (++start==27) watts=fminf(131.18f,request);
        else if (start>27) watts+=fminf(5.0f,request-watts);
      }
      delay[i%12]=watts;
      temp+=0.2f/147.61f*(18.15f+0.36059f*old-temp);
      assert(ThermalLoop_Update(temp,(i+1)*200U,watts));
      if (!changed && ThermalLoop_TargetC()==30) {
        assert(i+1==300 && ThermalLoop_PowerW()==0);
        changed=i+1;
      }
    }
    fprintf(stderr,"mode %d switch %.1f finish %.1f T=%.2f\n",mode,.2*changed,.2*i,temp);
    assert(changed && ThermalLoop_Phase()==THERMAL_DONE);
  }
  return 0;
}
