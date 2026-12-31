#include "ih_thermal_loop.h"
#include "ih_config.h"
#include <math.h>

static HeatProgram plan;
static ThermalPhase phase;
static uint32_t stage, last_sample, hold_ms;
static float z1, z2, integral, previous_mean, rate, request_w;
volatile uint32_t dbg_thermal_stage, dbg_thermal_phase, dbg_thermal_hold_ms;
volatile float dbg_thermal_target_c, dbg_thermal_power_w;
volatile float dbg_thermal_z1, dbg_thermal_z2, dbg_thermal_wc, dbg_thermal_wo;

static float Clamp(float x, float min, float max) { return fminf(fmaxf(x,min),max); }
ThermalPhase ThermalLoop_Phase(void) { return phase; }
int32_t ThermalLoop_TargetC(void) { return phase==THERMAL_OFF ? 0 : plan.target_c[stage]; }
float ThermalLoop_PowerW(void) { return request_w; }

static void Publish(void)
{
  dbg_thermal_stage=phase==THERMAL_OFF ? 0U : stage+1U;
  dbg_thermal_phase=phase; dbg_thermal_hold_ms=hold_ms;
  dbg_thermal_target_c=(float)ThermalLoop_TargetC(); dbg_thermal_power_w=request_w;
  dbg_thermal_z1=z1; dbg_thermal_z2=z2;
}

/* Thesis table 3-1, indexed NB through PB. Observer corrections are the
 * opposite sign of the controller corrections, with ZO/ZO requesting PB. */
static const int8_t controller_rules[7][7] = {
  { 3, 3, 2, 2, 1, 0, 0},
  { 3, 2, 2, 1, 1, 0, 0},
  { 2, 2, 1, 0,-1,-1,-2},
  { 2, 1,-1, 0,-1, 1, 2},
  {-2,-1,-1, 0, 1, 2, 2},
  { 0, 0, 1, 1, 2, 2, 3},
  { 0, 0, 1, 2, 2, 3, 3}
};

static float Triangle(float x) { return fmaxf(0.0f,1.0f-fabsf(x)); }

static void FuzzyBandwidths(float error, float error_rate, int pipe, float *wc, float *wo)
{
  float inputs[2]={Clamp(error*IH_THERMAL_FUZZY_E,-3.0f,3.0f),
                   Clamp(error_rate*IH_THERMAL_FUZZY_EC,-3.0f,3.0f)};
  float member[2][7], clipped[2][7]={{0}}, numerator[2]={0}, denominator[2]={0};
  unsigned axis, index, i, j;
  for (axis=0;axis<2U;++axis) {
    for (i=0;i<7U;++i) {
      float distance=inputs[axis]-((float)i-3.0f);
      member[axis][i]=(i==0U || i==6U) ? expf(-2.0f*distance*distance) : Triangle(distance);
    }
  }
  for (i=0;i<7U;++i) {
    for (j=0;j<7U;++j) {
      int c=controller_rules[i][j];
      int o=(i==3U && j==3U) ? 3 : -c;
      float strength=fminf(member[0][i],member[1][j]);
      clipped[0][c+3]=fmaxf(clipped[0][c+3],strength);
      clipped[1][o+3]=fmaxf(clipped[1][o+3],strength);
    }
  }
  /* Mamdani max/min aggregation and centroid over [-3, 3]. */
  for (index=0;index<=60U;++index) {
    float x=-3.0f+0.1f*(float)index;
    for (axis=0;axis<2U;++axis) {
      float activity=0.0f;
      for (i=0;i<7U;++i)
        activity=fmaxf(activity,fminf(clipped[axis][i],Triangle(x-((float)i-3.0f))));
      if (index==0U || index==60U) activity*=0.5f;
      numerator[axis]+=x*activity; denominator[axis]+=activity;
    }
  }
  *wc+=(pipe ? IH_PIPE_FUZZY_WC : IH_THERMAL_FUZZY_WC)*numerator[0]/denominator[0];
  *wo+=(pipe ? IH_PIPE_FUZZY_WO : IH_THERMAL_FUZZY_WO)*numerator[1]/denominator[1];
}

static void UpdateRequest(float mean, float dt, float delivered_w)
{
  float target=(float)ThermalLoop_TargetC();
  float limit=(float)plan.power_limit_w/IH_THERMAL_POWER_BASE_W;
  int pipe=IH_PIPE_FIXTURE || Program_IsPipe(&plan);
  float b0=pipe ? IH_PIPE_B0 : IH_THERMAL_B0;
  float command;
  if (plan.mode==HEAT_PID) {
    float error=target-mean;
    float kp=pipe ? IH_PIPE_PID_KP : IH_THERMAL_PID_KP;
    float ki=pipe ? IH_PIPE_PID_KI : IH_THERMAL_PID_KI;
    float kd=pipe ? IH_PIPE_PID_KD : IH_THERMAL_PID_KD;
    float pd=kp*error-kd*rate;
    float next=Clamp(integral+dt*ki*error,0.0f,limit);
    /* Integrate toward the available range when positive-only heating saturates. */
    if ((pd+next>=0.0f || error>0.0f) && (pd+next<=limit || error<0.0f)) integral=next;
    command=pd+integral;
    dbg_thermal_wc=dbg_thermal_wo=0.0f;
  } else {
    float wc=IH_THERMAL_WC, wo=IH_THERMAL_WO;
    float correction=mean-z1;
    if (pipe) { wc=IH_PIPE_WC; wo=IH_PIPE_WO; }
    if (plan.mode==HEAT_FUZZY_LADRC) FuzzyBandwidths((pipe ? 5.0f : 1.0f)*(target-z1),-rate,pipe,&wc,&wo);
    z1+=dt*(z2+b0*fmaxf(delivered_w,0.0f)/IH_THERMAL_POWER_BASE_W+2.0f*wo*correction);
    z2+=dt*wo*wo*correction;
    command=(wc*(target-z1)-z2)/b0;
    dbg_thermal_wc=wc; dbg_thermal_wo=wo;
  }
  request_w=Clamp(command*IH_THERMAL_POWER_BASE_W,0.0f,(float)plan.power_limit_w);
  if (pipe && mean>=target+0.8f) request_w=0.0f;
}

void ThermalLoop_WaitForRegion(const HeatProgram *program)
{
  plan=*program; stage=hold_ms=0U;
  z1=z2=request_w=0.0f;
  phase=THERMAL_WAIT_REGION;
  Publish();
}

void ThermalLoop_Start(float mean_c, uint32_t sample_tick)
{
  last_sample=sample_tick;
  z1=previous_mean=mean_c; z2=integral=rate=0.0f;
  phase=THERMAL_HEATING;
  UpdateRequest(mean_c,0.0f,0.0f);
  Publish();
}

void ThermalLoop_Stop(void)
{
  if (phase!=THERMAL_DONE) { phase=THERMAL_OFF; hold_ms=0U; }
  request_w=0.0f;
  Publish();
}

int ThermalLoop_Update(float mean_c, uint32_t sample_tick, float delivered_w)
{
  uint32_t elapsed=sample_tick-last_sample;
  float dt;
  if ((phase!=THERMAL_HEATING && phase!=THERMAL_HOLDING) || elapsed<IH_THERMAL_SAMPLE_MS) return 1;
  if (elapsed>=IH_WORKPIECE_STALE_MS) return 0;
  dt=(float)elapsed*0.001f;
  last_sample=sample_tick;
  rate+=(dt/(IH_THERMAL_RATE_TAU_S+dt))*((mean_c-previous_mean)/dt-rate);
  previous_mean=mean_c;
  /* A stage starts with the first valid region sample. Preserve a sample's
   * overrun at boundaries so the schedule does not drift between stages. */
  hold_ms+=elapsed;
  while (hold_ms>=(uint32_t)plan.hold_s[stage]*1000U) {
    uint32_t duration=(uint32_t)plan.hold_s[stage]*1000U;
    if (stage+1U==(unsigned)plan.count) {
      hold_ms=duration; phase=THERMAL_DONE; request_w=0.0f; Publish(); return 1;
    }
    hold_ms-=duration;
    ++stage;
    if (plan.target_c[stage]<plan.target_c[stage-1U]) {
      z1=mean_c; z2=integral=rate=0.0f;
    }
  }
  phase=fabsf(mean_c-(float)ThermalLoop_TargetC())<=
        ((IH_PIPE_FIXTURE || Program_IsPipe(&plan)) ? 0.8f : IH_THERMAL_HOLD_BAND_C)
        ? THERMAL_HOLDING : THERMAL_HEATING;
  UpdateRequest(mean_c,dt,delivered_w);
  Publish();
  return 1;
}
