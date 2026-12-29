#include "ih_tracking.h"
#include "ih_pwm.h"
#include "ih_config.h"
#include "ih_zvs.h"
#include <math.h>
static TrackState state;
static TrackError error;
static uint32_t lo,hi,started,changed,last_good,last_sequence,lock_since,acquire_since,last_control;
static uint32_t search_timeout_ms;
static uint8_t samples,first_high,lock_tracking,acquired;
static uint8_t startup_sweep,low_bus_search;
static float sum_phase,frequency,last_error;
static float lag_advance;
volatile uint32_t dbg_track_state,dbg_track_error,dbg_track_freq100;
volatile uint32_t dbg_track_trip_state;
volatile uint32_t dbg_start_lo100,dbg_start_hi100;
volatile uint32_t dbg_start_probe100;
volatile float dbg_track_phase_deg,dbg_track_error_deg;
volatile float dbg_track_target_deg,dbg_track_edge_margin_deg;
static void Publish(void)
{ dbg_track_state=state; dbg_track_error=error; dbg_track_freq100=Pwm_Frequency100(); }
static void Fail(TrackError why)
{ dbg_track_trip_state=state; state=TRACK_FAILED; error=why; Publish(); }
void Tracking_Init(void)
{ lo=IH_TRACK_DEFAULT_LO100; hi=IH_TRACK_DEFAULT_HI100; state=TRACK_OFF; error=TRACK_OK; Publish(); }
int Tracking_SetBounds(uint32_t lower,uint32_t upper)
{
  if (state!=TRACK_OFF || lower<IH_TRACK_MIN_FREQ100 || upper>IH_TRACK_MAX_FREQ100 || lower>=upper) return 0;
  lo=lower; hi=upper; return 1;
}
uint32_t Tracking_Lower100(void) { return lo; }
uint32_t Tracking_Upper100(void) { return hi; }
void Tracking_Start(uint32_t now)
{
  uint32_t points=1U+(hi-lo+IH_SEARCH_STEP100-1U)/IH_SEARCH_STEP100;
  /* Each point requires settling and three distinct snapshots. Allow two
   * foreground periods for capture/processing alignment at each frequency. */
  search_timeout_ms=points*(IH_TRACK_SETTLE_MS+5U*IH_BUS_SAMPLE_MS);
  if (search_timeout_ms<IH_SEARCH_TIMEOUT_MS) search_timeout_ms=IH_SEARCH_TIMEOUT_MS;
  state=TRACK_RAMP; error=TRACK_OK; started=changed=last_good=acquire_since=last_control=now;
  last_sequence=0U; samples=lock_tracking=acquired=0U; first_high=1U; sum_phase=last_error=0;
  startup_sweep=low_bus_search=0U;
  lag_advance=0.0f;
  dbg_start_probe100=Pwm_Frequency100();
  frequency=(float)dbg_start_probe100; Publish();
  dbg_track_trip_state=TRACK_OFF;
  dbg_start_lo100=lo; dbg_start_hi100=hi;
  dbg_track_phase_deg=dbg_track_error_deg=dbg_track_target_deg=dbg_track_edge_margin_deg=0.0f;
}
uint32_t Tracking_StartupPhase10(float bus_v)
{
  return IH_LOW_BUS_STARTUP && bus_v>=IH_LOW_BUS_MIN_V && bus_v<=IH_LOW_BUS_MAX_V &&
         lo<=IH_LOW_BUS_PROBE100 && hi>IH_LOW_BUS_PROBE100 ?
         IH_LOW_BUS_PROBE_PHASE10 : IH_PWM_FIXED_PHASE10;
}
void Tracking_StartAtBus(uint32_t now,float bus_v)
{
  Tracking_Start(now);
  low_bus_search=Tracking_StartupPhase10(bus_v)==IH_LOW_BUS_PROBE_PHASE10;
  startup_sweep=low_bus_search;
}
void Tracking_Stop(void)
{ state=TRACK_OFF; lock_tracking=0U; Publish(); /* retain error until next explicit start */ }
void Tracking_SetLagAdvance(float degrees)
{ lag_advance=isfinite(degrees) ? fminf(fmaxf(degrees,0.0f),IH_ZVS_LAG_ADVANCE_MAX_DEG) : 0.0f; }
TrackState Tracking_State(void) { return state; }
TrackError Tracking_Error(void) { return error; }
int Tracking_Locked(void) { return state==TRACK_LOCKED; }
int Tracking_AllowRamp(void) { return state==TRACK_RAMP; }
static int SetFrequency(uint32_t requested,uint32_t now)
{
  if (!Pwm_SetFrequency100(requested)) { Fail(TRACK_PWM); return 0; }
  changed=last_good=now; samples=0U; sum_phase=0; Publish(); return 1;
}
void Tracking_Task(uint32_t now,const Measurement *m)
{
  float phase,e,delta,next,dt,edge,target;
  uint32_t command,current=Pwm_Frequency100();
  if (state==TRACK_OFF || state==TRACK_FAILED) return;
  if (state==TRACK_RAMP) {
    if (now-started>2500U) { Fail(TRACK_TIMEOUT); return; }
    if (dbg_pwm_softstart) return;
    if (startup_sweep) {
      /* Power_Task supervises signed raw watts after tracking runs. Check
       * the same sample before stepping down or starting the next ramp.
       * Never reuse a pre-step window. The ramp timeout stays armed. */
      if (!m->power_valid || !m->adc_valid || m->adc_clipped ||
          !isfinite(m->active_power_w) || m->active_power_w<IH_POWER_REVERSE_W ||
          now-m->power_sample_tick>=IH_POWER_FRESH_MS ||
          (int32_t)(m->power_sample_tick-changed)<=0) return;
      if (current>IH_LOW_BUS_PROBE100) {
        if (now-changed>=IH_LOW_BUS_SWEEP_MS) {
          command=current-IH_LOW_BUS_PROBE100>IH_SEARCH_STEP100 ? current-IH_SEARCH_STEP100 : IH_LOW_BUS_PROBE100;
          SetFrequency(command,now);
        }
      } else {
        startup_sweep=0U; started=changed=now;
        Pwm_RampTo(IH_LOW_BUS_ACQUIRE_PHASE10,now);
      }
      return;
    }
    state=TRACK_SEARCH; started=changed=last_good=now; last_sequence=m->phase_sequence;
    Publish(); return;
  }
  if ((state==TRACK_SEARCH && now-started>search_timeout_ms) ||
      ((state==TRACK_ACQUIRE || state==TRACK_LOCKED) && !Tracking_Locked() && now-acquire_since>IH_PLL_TIMEOUT_MS)) {
    Fail(TRACK_TIMEOUT); return;
  }
  /* Do not reuse a cached angle to advance the sweep or declare lock. Every
   * accepted snapshot must be fresh, at this frequency, and after settling. */
  if (now-changed<IH_TRACK_SETTLE_MS) return;
  if (!m->phase_valid || now-m->phase_sample_tick>=IH_ADC_STALE_MS ||
      m->phase_frequency100+1U<current || m->phase_frequency100>current+1U) {
    samples=0U; sum_phase=0; lock_tracking=0U;
    if (state==TRACK_LOCKED) { state=TRACK_ACQUIRE; acquire_since=now; Publish(); }
    if (now-last_good>=IH_TRACK_SIGNAL_MS) Fail(TRACK_SIGNAL);
    return;
  }
  if (m->phase_sequence==last_sequence || (int32_t)(m->phase_sample_tick-changed)<(int32_t)IH_TRACK_SETTLE_MS) {
    if (now-last_good>=IH_TRACK_SIGNAL_MS) Fail(TRACK_SIGNAL);
    return;
  }
  last_sequence=m->phase_sequence; last_good=now;
  phase=m->phase_deg;
  if (!isfinite(phase) || phase<IH_PLL_MIN_PHASE_DEG || phase>120.0f) { Fail(TRACK_PHASE); return; }
  edge=(180.0f-0.1f*(float)dbg_pwm_phase10)*0.5f;
  dbg_track_edge_margin_deg=fminf(phase,180.0f-phase)-edge;
  if (acquired && dbg_track_edge_margin_deg<=ZvsDeadTimeDeg(current)) {
    Fail(TRACK_PHASE); return;
  }
  sum_phase+=phase;
  if (++samples<3U) return;
  phase=sum_phase/3.0f; samples=0U; sum_phase=0;
  target=fmaxf(IH_PLL_MIN_TARGET_DEG,edge+ZvsDeadTimeDeg(current)+IH_PLL_BAND_DEG+IH_ZVS_RESERVE_DEG);
  if (acquired) target+=lag_advance;
  dbg_track_target_deg=target; dbg_track_phase_deg=phase;
  if (target>=90.0f) { Fail(TRACK_RANGE); return; }
  e=target-phase; dbg_track_error_deg=e;
  if (state==TRACK_SEARCH) {
    /* After the low-bus probe descent, the first qualified phase is below
     * the selected upper bound. It may need upward fine acquisition. */
    if (first_high && current>=hi && e>IH_PLL_BAND_DEG) { Fail(TRACK_RANGE); return; }
    first_high=0U;
    /* The coarse search starts at the selected upper bound and only descends.
     * Fine capture and closed-loop tracking may adjust in either direction. */
    if (e < -IH_PLL_BAND_DEG) {
      if (current<=lo) { Fail(TRACK_RANGE); return; }
      /* Widen the low-bus sweep only while there is ample phase error. */
      uint32_t step=low_bus_search && e < -2.0f*IH_PLL_BAND_DEG ?
                    IH_LOW_BUS_COARSE_STEP100 : IH_SEARCH_STEP100;
      command=current-lo>step ? current-step : lo;
      SetFrequency(command,now); return;
    }
    state=TRACK_ACQUIRE; acquire_since=last_control=now; last_error=e;
    frequency=(float)current;
  }
  if (fabsf(e)<=IH_PLL_BAND_DEG) {
    if (!lock_tracking) { lock_tracking=1U; lock_since=now; }
    if (now-lock_since>=IH_PLL_LOCK_MS && state!=TRACK_LOCKED) {
      /* Lock changes frequency-control status only. Power modulation owns
       * the inter-leg angle; never increase it as a side effect of locking. */
      state=TRACK_LOCKED; acquired=1U;
    }
    if (fabsf(e)<=IH_PLL_FINE_BAND_DEG) {
      last_error=e; last_control=now; Publish(); return;
    }
  } else {
    lock_tracking=0U;
    /* Extra lag on a rising power request is on the inductive side of
     * both edges. Hysteresis avoids cycling the power loop at the band. */
    if (state==TRACK_LOCKED && (e>IH_PLL_BAND_DEG || e < -2.0f*IH_PLL_BAND_DEG)) {
      state=TRACK_ACQUIRE; acquire_since=now;
    }
  }
  dt=(float)(now-last_control)/1000.0f;
  if (dt>0.2f) dt=0.2f;
  /* Incremental PI in Hz, converted to 10 Hz units. A low phase requires
   * increasing frequency for a series resonant load. No integral windup. */
  delta=(IH_PLL_KP_HZ_PER_DEG*(e-last_error)+IH_PLL_KI_HZ_PER_DEG_S*e*dt)/10.0f;
  if (delta>IH_PLL_MAX_STEP100) delta=IH_PLL_MAX_STEP100;
  if (delta<-IH_PLL_MAX_STEP100) delta=-IH_PLL_MAX_STEP100;
  next=frequency+delta;
  if (next<(float)lo) next=(float)lo;
  if (next>(float)hi) next=(float)hi;
  if ((current<=lo && e < -IH_PLL_BAND_DEG) || (current>=hi && e>IH_PLL_BAND_DEG)) {
    Fail(TRACK_RANGE); return;
  }
  frequency=next; last_error=e; last_control=now;
  command=(uint32_t)(frequency+0.5f);
  if (command!=current) SetFrequency(command,now);
  Publish();
}
