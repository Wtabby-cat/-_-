/* Real PI against a separate nonlinear bridge/load model and sampled sensor. */
#include "ih_power.h"
#include "ih_config.h"
#include <assert.h>
#include <math.h>
#include <stdio.h>
#include <string.h>
volatile uint32_t dbg_pwm_phase10,dbg_pwm_softstart;
static uint32_t now,commands;
static int pwm_ok=1;
static Measurement sample;
uint32_t Pwm_Frequency100(void) { return 2200U; }
int Pwm_SetPhase10(uint32_t a)
{
  assert(a>=IH_POWER_MIN_PHASE10 && a<=IH_POWER_MAX_PHASE10);
  if (!pwm_ok) return 0;
  dbg_pwm_phase10=a; dbg_pwm_softstart=0; ++commands; return 1;
}
static void start(uint32_t tick,uint32_t angle)
{
  now=tick; commands=0; pwm_ok=1; dbg_pwm_phase10=angle; dbg_pwm_softstart=0;
  memset(&sample,0,sizeof(sample)); sample.adc_valid=sample.power_valid=1;
  sample.bus_v=27.5f; sample.bus_valid=sample.phase_valid=1U;
  sample.phase_deg=89.0f; sample.phase_frequency100=Pwm_Frequency100();
  sample.bus_sample_tick=tick;
  Power_Init(); assert(Power_Start(now,50,300));
}
static void step(float watts,int locked)
{
  now+=10; ++sample.power_sequence; sample.power_sample_tick=now;
  sample.bus_sample_tick=sample.phase_sample_tick=now;
  sample.active_power_w=watts; Power_Task(now,&sample,locked,89.0f);
}
static float steady(float gain)
{
  float s=sinf((float)dbg_pwm_phase10*0.001745329252f/2.0f);
  return gain*s*s;
}
static float run(float gain,float tau,float watts,unsigned count)
{
  unsigned i;
  for(i=0;i<count;++i) {
    uint32_t angle=dbg_pwm_phase10;
    watts+=(1.0f-expf(-0.01f/tau))*(steady(gain)-watts);
    step(watts,1);
    assert(Power_State()!=POWER_FAILED);
    assert((int)dbg_pwm_phase10-(int)angle<=3);
    assert((int)angle-(int)dbg_pwm_phase10<=7);
    assert(watts<dbg_power_limit_w+100.0f);
  }
  return watts;
}
#if IH_SAMPLE_REL_DELAY_NS != 0U
static void compensated_step(float raw,float corrected,int locked)
{
  sample.compensated_power_w=corrected;
  sample.compensated_power_valid=1U;
  sample.compensated_power_tick=now+10U;
  step(raw,locked);
}
static int TestCompensatedControl(void)
{
  unsigned j,previous;
  float raw;
  start(0,600); dbg_pwm_softstart=1;
  for(j=0;j<20;++j) compensated_step(30,-6,0);
  assert(Power_Error()==POWER_OK && Power_AllowStartupRise(now) && !dbg_power_using_compensation);
  compensated_step(80,25,0);
  assert(Power_Error()==POWER_OK && Power_AllowStartupRise(now) && dbg_pwm_phase10==600);
  compensated_step(80,52,0);
  assert(dbg_pwm_phase10<600 && !dbg_pwm_softstart && !Power_AllowStartupRise(now));
  start(0,600);
  sample.compensated_power_valid=1;
  sample.compensated_power_w=10;
  sample.compensated_power_tick=0; /* pre-enable result */
  step(25,1);
  assert(!dbg_power_using_compensation && commands==0);
  raw=25;
  for(j=0;j<9000;++j) {
    if(j==5000) assert(Power_SetTargetW(40));
    if(j==7000) assert(Power_SetLimitW(33));
    raw+=0.1f*(steady(140)-raw);
    compensated_step(raw,0.55f*raw,1);
    assert(Power_Error()==POWER_OK);
    if(j==4999) assert(fabsf(sample.compensated_power_w-50)<1 && raw>85);
    if(j==6999) assert(fabsf(sample.compensated_power_w-40)<1);
  }
  assert(fabsf(sample.compensated_power_w-33)<1 && dbg_power_using_compensation && dbg_power_limit_w==33);
  assert(Power_SetLimitW(70) && dbg_power_limit_w==70 && Power_TargetW()==40);
  compensated_step(250,169.9f,1);
  assert(Power_Error()==POWER_OK);
  compensated_step(250,170.0f,1);
  assert(Power_Error()==POWER_EXCESS && dbg_power_trip_w==170.0f);
  start(0,600);
  compensated_step(405.0f,399.9f,0);
  assert(Power_Error()==POWER_OK);
  compensated_step(390.0f,400.0f,0);
  assert(Power_Error()==POWER_EXCESS && dbg_power_trip_w==400.0f);
  start(0,900);
  assert(Power_Start(now,150,150));
  raw=40;
  for(j=0;j<7000;++j) {
    raw+=0.1f*(steady(365)-raw);
    compensated_step(raw,0.55f*raw,1);
    assert(Power_Error()==POWER_OK);
    assert(Power_TargetW()==150);
    if(j>=5000) assert(fabsf(sample.compensated_power_w-150)<1.5f);
  }
  start(0,900); compensated_step(45,20,1); previous=commands;
  sample.compensated_power_valid=0;
  for(j=0;j<10;++j) step(45,1);
  assert(commands==previous && Power_Error()==POWER_FEEDBACK);
  start(0,900); compensated_step(45,20,1); previous=commands;
  for(j=0;j<12;++j) compensated_step(45,-3,1);
  assert(commands==previous && Power_Error()==POWER_REVERSE);
  assert(dbg_power_trip_w==-3.0f);
  start(0,322);
  for(j=0;j<10;++j) step(-2.1276f,0);
  assert(Power_Error()==POWER_OK && !Power_AllowStartupRise(now));
  step(-2.1276f,0);
  assert(Power_Error()==POWER_REVERSE && commands==0 && dbg_power_trip_w==-2.1276f);
  puts("PASS: constant compensated 150 W control, startup ceiling, applied 33 W cap, stale data, compensated trip and reverse power");
  return 0;
}
#endif
int main(void)
{
#if IH_SAMPLE_REL_DELAY_NS != 0U
  return TestCompensatedControl();
#endif
  static const float gains[]={60,80,150,400},taus[]={0.02f,0.08f,0.20f};
  float watts; unsigned i,j;
  for(i=0;i<sizeof(gains)/sizeof(gains[0]);++i) for(j=0;j<sizeof(taus)/sizeof(taus[0]);++j) {
    start(0,200); watts=run(gains[i],taus[j],steady(gains[i]),4000);
    assert(fabsf(watts-50)<1.5f && Power_State()==POWER_REGULATE);
    assert(dbg_power_target_w==50 && dbg_power_reference_w==50);
    if(gains[i]==60) assert(dbg_pwm_phase10>1200); /* old cap could only reach 45 W */
  }
  start(0,200); watts=run(150,0.08f,steady(150),3500);
  watts=run(100,0.08f,watts,2500); assert(fabsf(watts-50)<1.5f);
  watts=run(120,0.08f,watts,2500); assert(fabsf(watts-50)<1.5f);
  /* Infeasible load cannot wind up the integrator; a lower outer-loop target
   * must immediately leave saturation and converge, including sub-LSB steps. */
  start(0,200); watts=run(35,0.08f,steady(35),5000);
  assert(dbg_pwm_phase10==IH_POWER_MAX_PHASE10 && dbg_power_saturated);
  assert(fabsf(dbg_power_integral10)<IH_POWER_MAX_PHASE10+50);
  assert(Power_SetTargetW(20)); step(watts,1);
  assert(dbg_pwm_phase10<IH_POWER_MAX_PHASE10);
  watts=run(35,0.08f,watts,3000); assert(fabsf(watts-20)<0.6f);
  assert(Power_SetLimitW(10)); watts=run(35,0.08f,watts,2500);
  assert(Power_TargetW()==10 && fabsf(watts-10)<0.6f);
  assert(!Power_SetTargetW(-1) && !Power_SetTargetW(10000) && !Power_SetTargetW(NAN));
  assert(!Power_SetLimitW(301) && !Power_SetLimitW(0) && !Power_SetLimitW(NAN));
  assert(Power_SetTargetW(0)); step(watts,1); assert(Power_State()==POWER_STOP_REQUEST);
  /* Probe limiter prevents an increase before first lock. After acquisition,
   * valid phase permits bounded power correction while tracking re-acquires. */
  start(0,600); dbg_pwm_softstart=1; step(45,0);
  assert(Power_AllowStartupRise(now) && commands==0);
  step(52,0); assert(dbg_pwm_phase10<600 && !dbg_pwm_softstart && !Power_AllowStartupRise(now));
  i=dbg_pwm_phase10; for(j=0;j<100;++j) step(30,0);
  assert(dbg_pwm_phase10==i);
  step(30,1); assert(dbg_pwm_phase10<=i+3);
  i=dbg_pwm_phase10; for(j=0;j<100;++j) step(20,0);
  assert(dbg_pwm_phase10>i && dbg_pwm_phase10<=i+300);
  i=dbg_pwm_phase10; j=commands; watts=dbg_power_reference_w; sample.phase_valid=0;
  step(20,0); assert(dbg_pwm_phase10==i && commands==j && dbg_power_reference_w==watts);
  sample.phase_valid=1; step(20,0); assert(dbg_pwm_phase10>i && dbg_pwm_phase10<=i+3);
  assert(dbg_power_reference_w>=watts); /* a brief invalid phase cannot restart the reference ramp */
  /* Cached data never executes another PI update or advances the reference. */
  start(0,200); step(10,1); i=commands; watts=dbg_power_integral10;
  for(j=0;j<90;++j) { ++now; Power_Task(now,&sample,1,89.0f); }
  assert(commands==i && dbg_power_integral10==watts);
  now+=10; Power_Task(now,&sample,1,89.0f);
  assert(Power_State()==POWER_FAILED && Power_Error()==POWER_FEEDBACK);
  Power_Stop(); i=commands; step(10,1); assert(commands==i && Power_State()==POWER_OFF);
  /* Reject stale timestamps even if somebody supplies a new sequence. */
  start(0,200); sample.power_sequence=1; now=101;
  Power_Task(now,&sample,1,89.0f); assert(Power_Error()==POWER_FEEDBACK && commands==0);
  start(0,200); sample.adc_clipped=1; step(10,1); assert(Power_Error()==POWER_FEEDBACK);
  start(0,200); sample.power_valid=0; step(10,1); assert(Power_Error()==POWER_FEEDBACK);
  start(0,200); step(NAN,1); assert(Power_Error()==POWER_FEEDBACK);
  start(0,200); step(400.0f,1); assert(Power_Error()==POWER_EXCESS && commands==0);
  assert(dbg_power_trip_w==400.0f && dbg_power_trip_phase10==200);
  Power_Stop(); step(0,1); assert(dbg_power_trip_w==400.0f);
  /* Display estimates cannot bypass the control path's original ceiling. */
  start(0,200); sample.compensated_power_w=40; sample.compensated_power_valid=1;
  step(400.0f,1); assert(Power_Error()==POWER_EXCESS && commands==0);
  start(0,200); for(j=0;j<12;++j) step(-3,1);
  assert(Power_Error()==POWER_REVERSE && dbg_pwm_phase10==200 && commands==0);
  start(0,200); pwm_ok=0; step(10,1); assert(Power_Error()==POWER_PWM);
  start(0,200); assert(!Power_Start(now,10000,50) && Power_Error()==POWER_CONFIG);
  /* Field regression: dropping 50 -> 30 W used the entire phase margin,
   * then a new sample tripped. Hold shift until frequency builds reserve. */
  start(0,1040); sample.phase_deg=47.0f; step(50,1);
  assert(Power_SetTargetW(30)); step(50,1);
  assert(dbg_pwm_phase10==1040 && Power_LagAdvanceDeg()==4.0f);
  sample.phase_deg=52.0f;
  for(j=0;j<40;++j) step(40,1);
  assert(dbg_pwm_phase10>=1000 && dbg_pwm_phase10<1040);
  assert(sample.phase_deg-(90.0f-.05f*dbg_pwm_phase10)>=3.96f+8.0f);
  Power_Stop(); assert(Power_LagAdvanceDeg()==0.0f);
  start(0xFFFFFF00U,200); watts=run(150,0.08f,steady(150),4000);
  assert(fabsf(watts-50)<1.5f);
  puts("PASS: 50 W nonlinear plants, load steps, soft reference, slew limits, lock interlock, sub-LSB integration, anti-windup, limit/zero target, invalid/stale/reversed/overpower/PWM faults and tick wrap");
  return 0;
}
