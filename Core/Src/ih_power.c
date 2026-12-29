#include "ih_power.h"
#include "ih_config.h"
#include "ih_program.h"
#include "ih_pwm.h"
#include "ih_zvs.h"
#include <math.h>

static PowerState state;
static PowerError error;
static float target,limit,reference,filtered,integral,last_feedback;
static uint32_t last_sequence,last_sample,control_tick,reverse_since;
static uint8_t seen,was_locked,reverse_tracking,allow_startup;
static uint8_t acquired;
#if IH_SAMPLE_REL_DELAY_NS != 0U
static uint32_t run_start_tick,last_compensated_tick,last_compensated_good;
static uint8_t compensation_armed,compensation_seen;
#endif
static float filtered_bus;
volatile uint32_t dbg_power_state,dbg_power_error,dbg_power_saturated;
volatile uint32_t dbg_power_using_compensation;
volatile float dbg_power_limit_w;
volatile float dbg_power_target_w,dbg_power_reference_w,dbg_power_filtered_w;
volatile float dbg_power_error_w,dbg_power_phase10,dbg_power_integral10;
volatile float dbg_power_trip_w,dbg_power_trip_phase10;
static float Clamp(float x,float lo,float hi) { return x<lo ? lo : x>hi ? hi : x; }
float Power_TargetW(void) { return target<limit ? target : limit; }
float Power_LagAdvanceDeg(void)
{
  if (!acquired || state==POWER_OFF || state==POWER_FAILED || Power_TargetW()<=0.0f) return 0.0f;
  /* One degree per excess watt also clears the PLL fine deadband near the
   * setpoint; too small an advance leaves a persistent power offset. */
  return Clamp(filtered-Power_TargetW(),0.0f,IH_ZVS_LAG_ADVANCE_MAX_DEG);
}
static void Publish(void)
{
  dbg_power_state=state; dbg_power_error=error; dbg_power_target_w=Power_TargetW();
  dbg_power_limit_w=limit;
  dbg_power_reference_w=reference; dbg_power_filtered_w=filtered;
  dbg_power_phase10=(float)dbg_pwm_phase10; dbg_power_integral10=integral;
}
static void Fail(PowerError why)
{
  dbg_power_trip_w=last_feedback; dbg_power_trip_phase10=(float)dbg_pwm_phase10;
  state=POWER_FAILED; error=why; allow_startup=0U; Publish();
}
void Power_Init(void)
{
  state=POWER_OFF; error=POWER_OK; target=IH_POWER_TARGET_W; limit=IH_PROGRAM_DEFAULT_POWER_LIMIT_W;
  reference=filtered=integral=0; Publish();
}
int Power_SetTargetW(float watts)
{
  if (!isfinite(watts) || watts<0 || watts>IH_PROGRAM_POWER_LIMIT_MAX_W) return 0;
  target=watts; Publish(); return 1;
}
int Power_SetLimitW(float watts)
{
  if (!isfinite(watts) || watts<=0 || watts>IH_PROGRAM_POWER_LIMIT_MAX_W) return 0;
  limit=watts; Publish(); return 1;
}
int Power_Start(uint32_t now,float watts,float ceiling)
{
  if (!Power_SetTargetW(watts) || !Power_SetLimitW(ceiling)) { Fail(POWER_CONFIG); return 0; }
  state=POWER_WAIT_LOCK; error=POWER_OK; seen=was_locked=reverse_tracking=allow_startup=0U;
  last_sequence=0; last_sample=control_tick=now; reference=filtered=integral=last_feedback=0;
  acquired=0U; filtered_bus=0.0f;
#if IH_SAMPLE_REL_DELAY_NS != 0U
  run_start_tick=now;
  compensation_armed=compensation_seen=0U;
#endif
  dbg_power_using_compensation=0U;
  dbg_power_saturated=0; dbg_power_error_w=0; Publish(); return 1;
}
void Power_Stop(void)
{ state=POWER_OFF; seen=was_locked=reverse_tracking=allow_startup=0; reference=integral=0;
  dbg_power_using_compensation=0U; Publish(); }
PowerState Power_State(void) { return state; }
PowerError Power_Error(void) { return error; }
int Power_AllowStartupRise(uint32_t now)
{ return state==POWER_WAIT_LOCK && allow_startup && seen && now-last_sample<=IH_POWER_FRESH_MS; }
static int Command(float angle10)
{
  if (!Pwm_SetPhase10((uint32_t)(angle10+0.5f))) { Fail(POWER_PWM); return 0; }
  return 1;
}
/* Keep Vbus*sin(shift/2) continuous for a change of bus voltage at the
 * current operating point. The measured-watt PI corrects load/detuning. */
static float BusCorrection10(float angle10,float bus,float dt)
{
  const float half_angle_rad=0.000872664626f; /* 0.1 degree / 2 */
  float previous=filtered_bus, gain;
  filtered_bus+=dt/(IH_BUS_FEEDFORWARD_TAU_S+dt)*(bus-filtered_bus);
  if (filtered_bus==previous) return 0.0f;
  gain=sinf(angle10*half_angle_rad)*previous/filtered_bus;
  return asinf(Clamp(gain,0.0f,1.0f))/half_angle_rad-angle10;
}
static int FreshPhase(uint32_t now,const Measurement *m,uint32_t freq)
{
  return m->phase_valid && isfinite(m->phase_deg) && now-m->phase_sample_tick<IH_ADC_STALE_MS &&
         m->phase_frequency100+1U>=freq && m->phase_frequency100<=freq+1U;
}
/* After initial lock, lowering shift consumes commutation margin. Let the
 * frequency loop build lag before permitting the next downward step. */
static float MinimumShift10(const Measurement *m,float angle,uint32_t freq)
{
  if (!acquired) return IH_POWER_MIN_PHASE10;
  /* Leave the full noise/lock reserve after this command. Consuming down to
   * the dead-time boundary lets the next noisy sample trip the phase guard. */
  return Clamp(ceilf(20.0f*(fabsf(90.0f-m->phase_deg)+ZvsDeadTimeDeg(freq)+
                           IH_PLL_BAND_DEG+IH_ZVS_RESERVE_DEG)),IH_POWER_MIN_PHASE10,angle);
}
void Power_Task(uint32_t now,const Measurement *m,int locked,float target_lag_deg)
{
  float raw,feedback,goal,dt,angle,e,proposal,lo,hi,command,next_integral;
  uint32_t elapsed,freq;
  int feedback_valid=1;
#if IH_SAMPLE_REL_DELAY_NS != 0U
  int valid_compensation;
#endif
  if (state==POWER_OFF || state==POWER_FAILED || state==POWER_STOP_REQUEST) return;
  goal=Power_TargetW();
  if (goal<=0) { state=POWER_STOP_REQUEST; allow_startup=0; Publish(); return; }
  if (!m->bus_valid || !isfinite(m->bus_v) || m->bus_v<=0.0f || now-m->bus_sample_tick>=IH_BUS_STALE_MS ||
      !m->adc_valid || !m->power_valid || m->adc_clipped || !isfinite(m->active_power_w) ||
      now-m->power_sample_tick>=IH_POWER_STALE_MS) { Fail(POWER_FEEDBACK); return; }
  if (seen && m->power_sequence==last_sequence) {
    if (now-last_sample>=IH_POWER_STALE_MS) Fail(POWER_FEEDBACK);
    return;
  }
  raw=m->active_power_w;
  /* A cached result from the preceding run can cancel the new probe ramp.
   * Wait for the first post-enable sample before changing the PWM. */
  if (!seen && (int32_t)(m->power_sample_tick-control_tick)<=0) return;
  elapsed=now-control_tick; control_tick=now;
  if (elapsed>20U) elapsed=20U; /* never catch up after a foreground stall */
  dt=(float)elapsed/1000.0f;
  feedback=raw;
#if IH_SAMPLE_REL_DELAY_NS != 0U
  /* Weak signed estimates during the low-amplitude sweep cannot enter the
   * loop. Once armed, a brief missing window holds the command. */
  if (locked && !compensation_armed && !dbg_pwm_softstart) {
    compensation_armed=1U; last_compensated_good=now;
  }
  valid_compensation=m->compensated_power_valid &&
    isfinite(m->compensated_power_w) && now-m->compensated_power_tick<IH_POWER_FRESH_MS &&
    (int32_t)(m->compensated_power_tick-run_start_tick)>0;
  feedback_valid=valid_compensation;
  if (valid_compensation) feedback=m->compensated_power_w;
  if (compensation_armed && valid_compensation) {
    if (!compensation_seen) filtered=m->compensated_power_w;
    else if (m->compensated_power_tick!=last_compensated_tick)
      filtered+=IH_POWER_FILTER_ALPHA*(m->compensated_power_w-filtered);
    compensation_seen=1U;
    last_compensated_tick=last_compensated_good=m->compensated_power_tick;
  }
#else
  if (!seen) filtered=raw; else filtered+=IH_POWER_FILTER_ALPHA*(raw-filtered);
#endif
  if (feedback_valid) {
    last_feedback=feedback;
    if (feedback>=IH_POWER_TRIP_W) { Fail(POWER_EXCESS); return; }
  }
  seen=1; last_sequence=m->power_sequence; last_sample=m->power_sample_tick;
  angle=(float)dbg_pwm_phase10;
  if (raw<IH_POWER_REVERSE_W
#if IH_SAMPLE_REL_DELAY_NS != 0U
      || (compensation_armed && valid_compensation && feedback<IH_POWER_REVERSE_W)
#endif
     ) {
    allow_startup=0; was_locked=0; state=POWER_WAIT_LOCK;
    if (!reverse_tracking) { reverse_tracking=1; reverse_since=m->power_sample_tick; }
    if (m->power_sample_tick-reverse_since>=IH_POWER_REVERSE_MS) {
      /* A raw trip can precede the first valid compensated sample. */
      last_feedback=raw<IH_POWER_REVERSE_W ? raw : feedback;
      Fail(POWER_REVERSE); return;
    }
    Publish(); return; /* never take abs(P) or increase with reversed feedback */
  }
  reverse_tracking=0;
#if IH_SAMPLE_REL_DELAY_NS != 0U
  if (compensation_armed && !valid_compensation) {
    allow_startup=0U; dbg_power_using_compensation=0U;
    if (now-last_compensated_good>=IH_POWER_STALE_MS) Fail(POWER_FEEDBACK);
    else Publish();
    return;
  }
#endif
  freq=Pwm_Frequency100();
  if ((acquired || locked) && !FreshPhase(now,m,freq)) {
    /* A frequency update briefly invalidates the old phase. Hold the last
     * command and PI state; resetting it every update prevents coordination. */
    allow_startup=0U; Publish(); return;
  }
  if ((!locked && !acquired) || dbg_pwm_softstart) {
    state=POWER_WAIT_LOCK; was_locked=0; integral=angle;
    reference=Clamp(filtered,0,goal); dbg_power_error_w=goal-filtered;
    /* A weak probe can run its bounded angle schedule while it builds a
     * usable signal. Once measured, apply the same limit used after lock. */
    allow_startup=!feedback_valid || feedback<goal;
    if (feedback_valid && feedback>=goal) {
      command=feedback>goal+0.5f ? angle-IH_POWER_DOWN_PHASE10_S*dt : angle;
      if (!Command(Clamp(command,MinimumShift10(m,angle,freq),IH_POWER_MAX_PHASE10))) return;
    }
    Publish(); return;
  }
  allow_startup=0;
#if IH_SAMPLE_REL_DELAY_NS != 0U
  dbg_power_using_compensation=1U;
#endif
  /* After initial acquisition, fresh phase and the application's tracking
   * guard permit coordinated PI during re-acquisition. Raising shift adds
   * commutation margin; reductions retain MinimumShift10's full reserve. */
  if (!was_locked) {
    reference=Clamp(filtered,0,goal); integral=angle-IH_POWER_KP_PHASE10_W*(reference-filtered);
    was_locked=acquired=1U; filtered_bus=m->bus_v;
  }
  if (reference<goal) reference=Clamp(reference+IH_POWER_RISE_W_S*dt,0,goal);
  else if (reference>goal) reference=goal;
  state=reference<goal ? POWER_RAMP : POWER_REGULATE;
  e=reference-filtered; dbg_power_error_w=e;
  next_integral=integral+BusCorrection10(angle,m->bus_v,dt)+IH_POWER_KI_PHASE10_WS*e*dt;
  proposal=next_integral+IH_POWER_KP_PHASE10_W*e;
  lo=Clamp(angle-IH_POWER_DOWN_PHASE10_S*dt,MinimumShift10(m,angle,freq),IH_POWER_MAX_PHASE10);
  hi=Clamp(angle+IH_POWER_UP_PHASE10_S*dt,IH_POWER_MIN_PHASE10,IH_POWER_MAX_PHASE10);
  /* More bridge shift lowers the required lag. If the frequency loop is
   * already above its band, let it catch up before moving the target again. */
  if (m->phase_deg>target_lag_deg+IH_PLL_BAND_DEG) hi=angle;
  if (feedback>goal+0.5f) hi=lo; /* immediate feedback before the PI filter */
  command=Clamp(proposal,lo,hi);
  dbg_power_saturated=(proposal<IH_POWER_MIN_PHASE10 || proposal>IH_POWER_MAX_PHASE10);
  if (!Command(command)) return;
  /* Track saturation/rate limiting, but retain sub-LSB integration when
   * unconstrained. Resetting to the integer PWM angle would leave a large
   * steady-state error for small PI increments. */
  integral=command!=proposal ? command-IH_POWER_KP_PHASE10_W*e : next_integral;
  Publish();
}
