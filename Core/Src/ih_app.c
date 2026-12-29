#include "ih_app.h"
#include "ih_config.h"
#include "ih_hmi.h"
#include "ih_settings.h"
#include "ih_pwm.h"
#include "ih_program.h"
#include "ih_workpiece.h"
#include "ih_vision.h"
#include "ih_history.h"
#include "ih_tracking.h"
#include "ih_power.h"
#include "ih_thermal_loop.h"
#include <math.h>

extern HRTIM_HandleTypeDef hhrtim1;
extern COMP_HandleTypeDef hcomp2, hcomp3, hcomp5, hcomp6;
extern DAC_HandleTypeDef hdac1, hdac4;
static ProtectionParams protection = {IH_DEFAULT_OV_V, IH_DEFAULT_UV_V, IH_DEFAULT_OC_A,
                                     IH_DEFAULT_OT1_C, IH_DEFAULT_OT2_C, IH_DEFAULT_OT3_C};
static IhState state;
static uint32_t fault_mask, start_tick, elapsed_ms, measure_tick, led_tick;
static uint32_t clear_since;
static uint32_t relay_tick;
static uint8_t clear_tracking;
static uint8_t uv_tracking;
static uint32_t uv_since;
static uint32_t pwm_prime_tick;
static uint8_t pwm_priming;
#if IH_PIPE_FIXTURE
static uint8_t primed_probe;
#endif
volatile uint32_t dbg_relay, dbg_pwm_en, dbg_ovp, dbg_ocp;
volatile uint32_t dbg_ovp_fault, dbg_ocp_fault, dbg_zc_i, dbg_zc_v, dbg_state, dbg_fault_mask;
volatile uint32_t dbg_app_init_stage, dbg_start_block;
volatile uint32_t dbg_trip_mask, dbg_trip_bus_raw, dbg_trip_elapsed_ms, dbg_trip_bus_tick;
volatile float dbg_trip_bus_v, dbg_trip_uv_v;
volatile uint32_t dbg_start_count, dbg_trip_count, dbg_trip_pwm_en;
volatile uint32_t dbg_pwm_start_count;
volatile float dbg_start_bus_v;
volatile uint32_t dbg_trip_bus_rank1_raw, dbg_trip_bus_rank2_raw;
volatile uint32_t dbg_trip_state, dbg_trip_phase10, dbg_trip_sample_age_ms;
volatile uint32_t dbg_trip_inputs, dbg_trip_adc_age_ms;
volatile int32_t dbg_ov_limit_v;
volatile uint32_t dbg_trip_ov_source;
volatile float dbg_trip_ov_limit_v, dbg_trip_bus_peak_v;
volatile uint32_t dbg_trip_bus_min_raw, dbg_trip_bus_max_raw;
volatile uint32_t dbg_trip_phase_reject,dbg_trip_phase_samples,dbg_trip_phase_age_ms;
volatile uint32_t dbg_trip_phase_freq100,dbg_trip_pwm_freq100;
volatile float dbg_trip_phase_quality_i,dbg_trip_phase_quality_v;
volatile float dbg_trip_phase_rms_i_adc_v,dbg_trip_phase_rms_v_adc_v;
volatile float dbg_trip_phase_deg,dbg_trip_power_w,dbg_trip_fundamental_w;
/* ST-Link bench mailbox. Every start goes through the normal interlocks.
 * No boot auto-start or automatic fault retry. A lost host stops after 10 s. */
volatile uint32_t dbg_bench_request,dbg_bench_result,dbg_bench_active;
volatile uint32_t dbg_bench_probe100=4000U,dbg_bench_last_request;
volatile uint32_t dbg_bench_probe_phase10=200U;
static uint32_t bench_tick,bench_start;

static void DisableGate(void)
{
  /* Direct register writes are usable even with interrupts/HAL unavailable. */
  __HAL_RCC_GPIOB_CLK_ENABLE();
  GPIOB->BSRR = PWM_EN_N_Pin;
  MODIFY_REG(GPIOB->MODER, GPIO_MODER_MODE1, GPIO_MODER_MODE1_0);
  if ((RCC->APB2ENR & RCC_APB2ENR_HRTIM1EN) != 0U)
    HRTIM1->sCommonRegs.ODISR = IH_POWER_OUTPUTS;
}
void App_EmergencyOff(void)
{
  /* Initialization / fatal CPU errors only. Heating alarms use StopOutputs()
   * and must not switch the independent NTC bypass relay. */
  DisableGate();
  GPIOB->BSRR = (uint32_t)RELAY_CTRL_Pin << 16U;
  MODIFY_REG(GPIOB->MODER, GPIO_MODER_MODE0, GPIO_MODER_MODE0_0);
  dbg_relay = 0U; dbg_pwm_en = 0U;
}
static int HeatingActive(void)
{ return state==IH_PRECHARGE || state==IH_RUNNING || state==IH_COAST || state==IH_WAIT_REGION; }

static void StopBridge(void)
{
  Tracking_Stop();
  Power_Stop();
#if IH_TEMPERATURE_OUTER_LOOP
  Power_SetTargetW(0.0f);
#endif
  /* Both normal STOP and heating faults preserve the NTC bypass. */
  DisableGate();
  Pwm_Cancel(); pwm_priming = 0U;
  HAL_HRTIM_WaveformOutputStop(&hhrtim1, IH_POWER_OUTPUTS);
  HAL_HRTIM_WaveformCountStop(&hhrtim1, IH_POWER_TIMERS);
  dbg_pwm_en = 0U;
}
static void StopOutputs(void)
{
  StopBridge();
  History_Stop();
#if IH_TEMPERATURE_OUTER_LOOP
  ThermalLoop_Stop();
#endif
}
static void CapturePhase(const Measurement *m)
{
  Measurement_SetPhaseDiagnosticsFrozen(1U);
  dbg_trip_phase_reject=dbg_phase_reject; dbg_trip_phase_samples=dbg_phase_samples;
  dbg_trip_phase_quality_i=dbg_phase_quality_i; dbg_trip_phase_quality_v=dbg_phase_quality_v;
  dbg_trip_phase_rms_i_adc_v=dbg_phase_rms_i_adc_v; dbg_trip_phase_rms_v_adc_v=dbg_phase_rms_v_adc_v;
  dbg_trip_phase_age_ms=HAL_GetTick()-m->phase_sample_tick;
  dbg_trip_phase_freq100=m->phase_frequency100; dbg_trip_pwm_freq100=App_Frequency100();
  dbg_trip_phase_deg=m->phase_deg; dbg_trip_power_w=m->active_power_w;
  dbg_trip_fundamental_w=dbg_fundamental_power_w;
}
void App_Stop(void)
{
  if (HeatingActive()) elapsed_ms = HAL_GetTick() - start_tick;
  StopOutputs();
  uv_tracking = 0U;
  state = fault_mask ? IH_FAULT : IH_IDLE;
}
static void Trip(uint32_t faults)
{
  Measurement m;
  if ((faults & ~fault_mask) == 0U) return;
  Measurement_Get(&m);
  if (fault_mask == 0U) {
    CapturePhase(&m);
  }
  /* Keep the initiating fault frozen. Later hardware/link faults while stopped
   * still latch, but must not overwrite the evidence from the original trip. */
  if (fault_mask == 0U) {
    ++dbg_trip_count; dbg_trip_pwm_en = dbg_pwm_en;
    dbg_trip_state = (uint32_t)state; dbg_trip_phase10 = dbg_pwm_phase10;
    dbg_trip_sample_age_ms = HAL_GetTick() - m.bus_sample_tick;
    dbg_trip_adc_age_ms = HAL_GetTick() - m.power_sample_tick;
    dbg_trip_inputs = (m.adc_valid ? 1U : 0U) | (m.bus_valid ? 2U : 0U) |
                      (m.power_valid ? 4U : 0U) | (m.adc_clipped ? 8U : 0U);
    dbg_trip_mask = faults;
    dbg_trip_bus_v = m.bus_v; dbg_trip_uv_v = (float)protection.uv;
    dbg_trip_ov_limit_v = (float)protection.ov; dbg_trip_bus_peak_v = m.bus_peak_v;
    dbg_trip_ov_source = 0U;
    if (faults & IH_FAULT_OV) {
      if (m.bus_valid && protection.ov > 0) {
        if (m.bus_v >= (float)protection.ov) dbg_trip_ov_source |= IH_OV_SOFTWARE_MEAN;
        if (m.bus_peak_v >= (float)protection.ov) dbg_trip_ov_source |= IH_OV_SOFTWARE_PEAK;
      }
      if (dbg_ovp) dbg_trip_ov_source |= IH_OV_COMP2_LEVEL;
      if (dbg_ovp_fault) dbg_trip_ov_source |= IH_OV_HRTIM_FLT1;
    }
    dbg_trip_bus_raw = (uint32_t)(m.bus_adc_v * 4095.0f / IH_ADC_VREF_V + 0.5f);
    dbg_trip_bus_rank1_raw = m.bus_rank1_raw; dbg_trip_bus_rank2_raw = m.bus_rank2_raw;
    dbg_trip_bus_min_raw = m.bus_min_raw; dbg_trip_bus_max_raw = m.bus_max_raw;
    dbg_trip_bus_tick = m.bus_sample_tick;
    dbg_trip_elapsed_ms = HeatingActive() ? HAL_GetTick() - start_tick : 0U;
  }
  fault_mask |= faults;
  App_Stop(); clear_tracking = 0U;
}
void App_CommunicationFault(void) { Trip(IH_FAULT_COM); }

static uint32_t PresentFaults(uint8_t check_running)
{
  Measurement m;
  ProtectionInputs in;
  uint32_t flags = hhrtim1.Instance->sCommonRegs.ISR;
  Measurement_Get(&m);
  dbg_ov_limit_v = protection.ov;
  dbg_ovp = HAL_COMP_GetOutputLevel(&hcomp2);
  dbg_ocp = HAL_COMP_GetOutputLevel(&hcomp6);
  dbg_ovp_fault = (flags & HRTIM_ISR_FLT1) != 0U;
  dbg_ocp_fault = (flags & HRTIM_ISR_FLT3) != 0U;
  dbg_zc_i = HAL_COMP_GetOutputLevel(&hcomp3);
  dbg_zc_v = HAL_COMP_GetOutputLevel(&hcomp5);
  in.bus_v = m.bus_v; in.current_peak_a = m.current_peak_a;
  in.bus_valid = m.bus_valid; in.adc_valid = m.adc_valid;
  in.hw_ov = (uint8_t)dbg_ovp; in.hw_oc = (uint8_t)dbg_ocp;
  in.running = check_running;
  flags = Protection_Evaluate(&protection, &in);
#if IH_TEMPERATURE_OUTER_LOOP
  /* Additional low-voltage fixture guards. Never relax saved limits. */
  if (Program_IsPipe(Program_Get()) && check_running) {
    if (m.bus_valid && (m.bus_peak_v>=50.0f || m.bus_v>=50.0f)) flags|=IH_FAULT_OV;
    if (m.adc_valid && m.current_peak_a>=25.0f) flags|=IH_FAULT_OC;
  }
#endif
  /* UV uses the DC mean; preserve software OV against any sampled peak. */
  if (m.bus_valid && protection.ov > 0 && m.bus_peak_v >= (float)protection.ov) flags |= IH_FAULT_OV;
  return flags;
}
static int InputsReady(void)
{
  Measurement m;
  Measurement_Get(&m);
  return Protection_ParamsValid(&protection) && m.adc_valid && m.bus_valid &&
         m.power_valid && !m.adc_clipped && isfinite(m.active_power_w) &&
         (uint32_t)(HAL_GetTick()-m.power_sample_tick)<IH_POWER_STALE_MS &&
         m.bus_v > (float)protection.uv && m.bus_v < (float)protection.ov &&
         PresentFaults(1U) == 0U;
}
#if IH_TEMPERATURE_OUTER_LOOP
static uint32_t TemperatureFault(const WorkpieceTemperature *m, uint32_t now)
{
  if (!m->valid || !m->region_valid || now-m->sample_tick>=IH_WORKPIECE_STALE_MS)
    return IH_FAULT_TEMP_LOST;
  if (Program_IsPipe(Program_Get()) && m->high_c>=50.0f) return IH_FAULT_WORKPIECE_HOT;
  if (m->high_c>=(float)protection.ot3) return IH_FAULT_WORKPIECE_HOT;
  return 0U;
}

static void TemperatureTask(void)
{
  Measurement m;
  uint32_t now=HAL_GetTick(), fault;
  float delivered_w=0.0f, request;
  Measurement_Get(&m);
  if (Program_IsPipe(Program_Get()) && now-start_tick>=600000U) { App_Stop(); return; }
  fault=TemperatureFault(&m.workpiece,now);
  if (state==IH_WAIT_REGION) {
    /* Use a new region packet from this START request. During the wait the
     * bridge is off and no temperature/hold controller time has elapsed. */
    if (fault==IH_FAULT_TEMP_LOST || (int32_t)(m.workpiece.sample_tick-start_tick)<=0) return;
    if (!fault) {
      ThermalLoop_Start(m.workpiece.mean_c,m.workpiece.sample_tick);
      state=IH_COAST;
    }
  }
  if (fault) { Trip(fault); return; }
  if (dbg_pwm_en && m.compensated_power_valid && now-m.compensated_power_tick<IH_POWER_STALE_MS)
    delivered_w=m.compensated_power_w;
  if (!ThermalLoop_Update(m.workpiece.mean_c,m.workpiece.sample_tick,delivered_w)) {
    Trip(IH_FAULT_TEMP_LOST); return;
  }
  request=ThermalLoop_PowerW();
  if (ThermalLoop_Phase()==THERMAL_DONE) {
    App_Stop();
  } else if (request<=0.0f) {
    /* A heating-only actuator can coast during the same run. Reacquire
     * through the normal relay/prime/search path before switching again. */
    if (state!=IH_COAST) { StopBridge(); state=IH_COAST; }
  } else if (state==IH_COAST) {
    if (request>=fminf(IH_THERMAL_RESTART_W,(float)Program_Get()->power_limit_w)) {
      state=IH_PRECHARGE;
      Tracking_Start(now);
    }
  } else if (state==IH_RUNNING && Power_TargetW()!=request) {
    Power_SetTargetW(request);
  }
}
#endif
static uint32_t QualifyRunningUV(uint32_t faults)
{
  Measurement m;
  if (state != IH_RUNNING || !(faults & IH_FAULT_UV)) {
    uv_tracking = 0U;
    return faults;
  }
  Measurement_Get(&m);
  if (!uv_tracking) { uv_tracking = 1U; uv_since = m.bus_sample_tick; }
  /* Compare acquisition timestamps, not the number of foreground calls:
   * one cached low result cannot satisfy the persistence check. */
  if ((uint32_t)(m.bus_sample_tick - uv_since) < IH_UV_CONFIRM_MS)
    faults &= ~IH_FAULT_UV;
  return faults;
}
#if IH_PIPE_FIXTURE
static uint32_t PipeStartBlocks(const Measurement *m)
{
  uint32_t blocked=0U;
  if (Program_NeedsConfirmation() || !Program_IsPipe(Program_Get())) blocked|=IH_START_PROGRAM;
  if (Tracking_Lower100()>IH_LOW_BUS_PROBE100 || Tracking_Upper100()<=IH_LOW_BUS_PROBE100)
    blocked|=IH_START_SWEEP;
  if (!m->bus_valid || !isfinite(m->bus_v) || HAL_GetTick()-m->bus_sample_tick>=IH_BUS_STALE_MS)
    blocked|=IH_START_BUS;
  /* Bus voltage selects the ramp. Never combine a prepared PWM ramp with
   * a different tracking profile if the selection changes during priming. */
  else if (pwm_priming && dbg_bench_active!=2U &&
           (Tracking_StartupPhase10(m->bus_v)==IH_LOW_BUS_PROBE_PHASE10)!=primed_probe) blocked|=IH_START_BUS;
  return blocked;
}
#endif
uint32_t App_StartBlockReasons(void)
{
  Measurement m;
  uint32_t blocked = 0U;
  Measurement_Get(&m);
#if IH_PIPE_FIXTURE
  blocked |= PipeStartBlocks(&m);
#endif
  if (!Protection_ParamsValid(&protection)) blocked |= IH_START_PARAMS;
  if (!m.adc_valid || !m.power_valid || m.adc_clipped || !isfinite(m.active_power_w) ||
      (uint32_t)(HAL_GetTick()-m.power_sample_tick)>=IH_POWER_STALE_MS) blocked |= IH_START_ADC;
  if (!m.bus_valid) blocked |= IH_START_BUS;
  if (m.bus_valid && protection.uv > 0 && m.bus_v <= (float)protection.uv) blocked |= IH_START_UV;
  if (m.bus_valid && protection.ov > 0 &&
      (m.bus_v >= (float)protection.ov || m.bus_peak_v >= (float)protection.ov)) blocked |= IH_START_OV;
  if (m.adc_valid && protection.oc > 0 && m.current_peak_a >= (float)protection.oc) blocked |= IH_START_OC;
  if (HAL_COMP_GetOutputLevel(&hcomp2) != 0U || HAL_COMP_GetOutputLevel(&hcomp6) != 0U ||
      (hhrtim1.Instance->sCommonRegs.ISR & (HRTIM_ISR_FLT1 | HRTIM_ISR_FLT3)) != 0U)
    blocked |= IH_START_HW;
  if (fault_mask != 0U) blocked |= IH_START_LATCHED;
  if (!Hmi_LinkHealthy()) blocked |= IH_START_LINK;
  if (state != IH_IDLE) blocked |= IH_START_STATE;
  return blocked;
}
int App_Start(void)
{
  Measurement m;
  dbg_start_block = App_StartBlockReasons();
  if (dbg_start_block != 0U) return 0;
  Measurement_Get(&m);
  dbg_start_bus_v = m.bus_v; ++dbg_start_count;
  StopOutputs();
  start_tick = HAL_GetTick(); elapsed_ms = 0U;
#if IH_TEMPERATURE_OUTER_LOOP
  ThermalLoop_WaitForRegion(Program_Get());
  state = IH_WAIT_REGION;
#else
  state = IH_PRECHARGE;
  Tracking_Start(HAL_GetTick());
#endif
  History_Start(HAL_GetTick());
  return 1;
}
int App_StartSearch(uint32_t lo100,uint32_t hi100)
{
  if (state!=IH_IDLE) { dbg_start_block=App_StartBlockReasons(); return 0; }
  if (!Tracking_SetBounds(lo100,hi100)) return 0;
  return App_Start();
}
int App_ResetFault(void)
{
  if (HeatingActive()) return 0;
  if (!InputsReady() || !Hmi_LinkHealthy() || !clear_tracking ||
      (uint32_t)(HAL_GetTick() - clear_since) < IH_RESET_STABLE_MS) return 0;
#if IH_TEMPERATURE_OUTER_LOOP
  if (fault_mask & (IH_FAULT_TEMP_LOST | IH_FAULT_WORKPIECE_HOT)) {
    Measurement m;
    Measurement_Get(&m);
    if (TemperatureFault(&m.workpiece,HAL_GetTick())) return 0;
  }
#endif
  StopOutputs();
  /* Fault inputs stay armed. Only clear flags after the sources are inactive. */
  hhrtim1.Instance->sCommonRegs.ICR = HRTIM_ICR_FLT1C | HRTIM_ICR_FLT3C;
  __DSB();
  if (PresentFaults(1U) != 0U ||
      (hhrtim1.Instance->sCommonRegs.ISR & (HRTIM_ISR_FLT1 | HRTIM_ISR_FLT3)) != 0U) return 0;
  fault_mask = 0U; state = IH_IDLE;
  return 1; /* restart always needs a separate START request */
}
int App_SaveProtection(const ProtectionParams *params)
{
  if (HeatingActive() || !Protection_ParamsValid(params)) return 0;
  StopOutputs();
  if (!Settings_Save(params)) return 0;
  protection = *params;
  dbg_ov_limit_v = protection.ov;
  clear_tracking = 0U;
  return 1;
}
void App_Init(void)
{
  dbg_app_init_stage = 1U;
  Program_Init();
  History_Reset(HAL_GetTick());
  App_EmergencyOff();
  StopOutputs();
  if (!Pwm_Init()) Error_Handler();
  Tracking_Init();
  Power_Init();
#if IH_TEMPERATURE_OUTER_LOOP
  Power_SetTargetW(0.0f);
#endif
  HAL_DAC_SetValue(&hdac1, DAC_CHANNEL_2, DAC_ALIGN_12B_R, IH_DAC_CODE(IH_HW_OVP_V));
  HAL_DAC_SetValue(&hdac4, DAC_CHANNEL_2, DAC_ALIGN_12B_R, IH_DAC_CODE(IH_HW_OCP_V));
  HAL_DAC_SetValue(&hdac1, DAC_CHANNEL_1, DAC_ALIGN_12B_R, IH_DAC_CODE(IH_ZC_THRESHOLD_V));
  HAL_DAC_SetValue(&hdac4, DAC_CHANNEL_1, DAC_ALIGN_12B_R, IH_DAC_CODE(IH_ZC_THRESHOLD_V));
  if (HAL_DAC_Start(&hdac1, DAC_CHANNEL_1) != HAL_OK || HAL_DAC_Start(&hdac1, DAC_CHANNEL_2) != HAL_OK ||
      HAL_DAC_Start(&hdac4, DAC_CHANNEL_1) != HAL_OK || HAL_DAC_Start(&hdac4, DAC_CHANNEL_2) != HAL_OK)
    Error_Handler();
  HAL_Delay(1U);
  dbg_app_init_stage = 2U;
  if (HAL_COMP_Start(&hcomp2) != HAL_OK || HAL_COMP_Start(&hcomp3) != HAL_OK ||
      HAL_COMP_Start(&hcomp5) != HAL_OK || HAL_COMP_Start(&hcomp6) != HAL_OK)
    Error_Handler();
  HAL_Delay(1U);
  hhrtim1.Instance->sCommonRegs.ICR = HRTIM_ICR_FLT1C | HRTIM_ICR_FLT3C;
  HAL_HRTIM_FaultModeCtl(&hhrtim1, HRTIM_FAULT_1, HRTIM_FAULTMODECTL_ENABLED);
  HAL_HRTIM_FaultModeCtl(&hhrtim1, HRTIM_FAULT_3, HRTIM_FAULTMODECTL_ENABLED);
  dbg_app_init_stage = 3U;
  Settings_Load(&protection);
  dbg_ov_limit_v = protection.ov;
  dbg_app_init_stage = 4U;
  Measurement_Init();
  dbg_app_init_stage = 5U;
  Hmi_Init();
  Workpiece_Init();
  dbg_app_init_stage = 6U;
}
static void BenchTask(uint32_t now)
{
  uint32_t request=dbg_bench_request;
  Measurement m;
  dbg_bench_request=0U;
  if (dbg_bench_active==2U && now-bench_start>=650U) {
    if (fault_mask==0U) { Measurement_Get(&m); CapturePhase(&m); }
    App_Stop(); dbg_bench_active=0U; dbg_bench_result=4U;
  }
  if (dbg_bench_active && (now-bench_tick>=10000U || now-bench_start>=240000U)) {
    App_Stop(); dbg_bench_active=0U; dbg_bench_result=3U;
  }
  if (!request) return;
  dbg_bench_last_request=request;
  dbg_bench_result=2U;
  if (request==0x53544F50U) { /* STOP */
    App_Stop(); dbg_bench_active=0U; dbg_bench_result=1U;
  } else if (request==0x52455345U) { /* RESE */
    dbg_bench_result=App_ResetFault() ? 1U : 2U;
  } else if (request==0x4B454550U && dbg_bench_active) { /* KEEP */
    bench_tick=now; dbg_bench_result=1U;
  } else if ((request==0x53544152U || request==0x50524F42U) && !dbg_bench_active) {
    uint32_t upper=request==0x50524F42U ? dbg_bench_probe100 : 4000U;
    Measurement_Get(&m);
    if (upper>=2500U && upper<=4000U && dbg_bench_probe_phase10>=20U && dbg_bench_probe_phase10<=900U &&
        m.bus_valid && m.bus_v>=25.0f && m.bus_v<=30.0f &&
        Program_Get()->power_limit_w<=IH_PROGRAM_DEFAULT_POWER_LIMIT_W && App_StartSearch(1500U,upper)) {
      bench_tick=bench_start=now; dbg_bench_active=request==0x50524F42U ? 2U : 1U; dbg_bench_result=1U;
    }
  }
}
void App_Task(void)
{
  Measurement start_sample;
  uint32_t now = HAL_GetTick(), faults;
  Workpiece_Task();
  Measurement_BusTask();
  if ((uint32_t)(now - measure_tick) >= IH_BUS_SAMPLE_MS) {
    measure_tick = now;
    Measurement_SetFrequency(App_Frequency100());
    Measurement_Task();
    Power_SetLimitW((float)Program_Get()->power_limit_w);
  }
  faults = PresentFaults(state == IH_RUNNING || state == IH_PRECHARGE || state == IH_WAIT_REGION);
  /* A short comparator pulse must also remain visible via the HRTIM flags. */
  if (dbg_ovp_fault) faults |= IH_FAULT_OV;
  if (dbg_ocp_fault) faults |= IH_FAULT_OC;
  Trip(QualifyRunningUV(faults));
  /* One-shot NTC bypass on the fresh DC MEAN, independent of START/HMI or
   * saved thresholds. Do not use the sampled peak or a stale cached value.
   * Once closed, STOP/heating alarms/bus dips keep it closed as before. */
  if (!dbg_relay) {
    Measurement m;
    Measurement_Get(&m);
    if (m.bus_valid && isfinite(m.bus_v) &&
        (uint32_t)(now - m.bus_sample_tick) < IH_BUS_STALE_MS &&
        m.bus_v >= IH_RELAY_ON_V) {
      HAL_GPIO_WritePin(RELAY_CTRL_GPIO_Port, RELAY_CTRL_Pin, GPIO_PIN_SET);
      dbg_relay = 1U; relay_tick = now;
    }
  }
  if (InputsReady() && Hmi_LinkHealthy()) {
    if (!clear_tracking) { clear_tracking = 1U; clear_since = now; }
  } else clear_tracking = 0U;
#if IH_TEMPERATURE_OUTER_LOOP
  /* A stale bus sample while selecting an ROI cancels the request. */
#if IH_PIPE_FIXTURE
  if (state==IH_WAIT_REGION) {
    Measurement_Get(&start_sample);
    dbg_start_block=PipeStartBlocks(&start_sample);
    if (dbg_start_block!=0U) App_Stop();
  }
#endif
  if (HeatingActive()) TemperatureTask();
#endif
  if (state == IH_PRECHARGE) {
    Measurement_Get(&start_sample);
    /* Preserve the actual cause rather than relabelling OV/OC/UV as BUS. */
    if (!InputsReady()) {
      faults = PresentFaults(1U);
      Trip(faults ? faults : IH_FAULT_BUS);
    }
#if IH_PIPE_FIXTURE
    /* Recheck after ROI, on coast restart and through the final prime tick.
     * Never arm a delayed start or silently fall back to a different ramp. */
    else if ((dbg_start_block=PipeStartBlocks(&start_sample))!=0U) {
      App_Stop();
    }
#endif
    else if (dbg_relay && (uint32_t)(now - relay_tick) >= IH_RELAY_SETTLE_MS) {
      if (!pwm_priming) {
        uint32_t phase10=dbg_bench_active==2U ? dbg_bench_probe_phase10 :
                         Tracking_StartupPhase10(start_sample.bus_v);
#if IH_PIPE_FIXTURE
        primed_probe=(phase10==IH_LOW_BUS_PROBE_PHASE10);
#endif
        if (!Pwm_PrepareAt(Tracking_Upper100(),phase10)) Error_Handler();
        __HAL_HRTIM_SETCOUNTER(&hhrtim1, HRTIM_TIMERINDEX_MASTER, 0U);
        __HAL_HRTIM_SETCOUNTER(&hhrtim1, HRTIM_TIMERINDEX_TIMER_A, 0U);
        __HAL_HRTIM_SETCOUNTER(&hhrtim1, HRTIM_TIMERINDEX_TIMER_B, 0U);
        if (HAL_HRTIM_WaveformOutputStart(&hhrtim1, IH_POWER_OUTPUTS) != HAL_OK ||
            HAL_HRTIM_WaveformCountStart(&hhrtim1, IH_POWER_TIMERS) != HAL_OK) Error_Handler();
        pwm_priming = 1U; pwm_prime_tick = HAL_GetTick();
      } else if ((uint32_t)(now - pwm_prime_tick) >= IH_PWM_PRIME_MS) {
#if IH_TEMPERATURE_OUTER_LOOP
        const float startup_w=ThermalLoop_PowerW();
#else
        const float startup_w=IH_POWER_TARGET_W;
#endif
        faults = PresentFaults(1U);
        if (dbg_ovp_fault) faults |= IH_FAULT_OV;
        if (dbg_ocp_fault) faults |= IH_FAULT_OC;
        if (faults != 0U) Trip(faults);
        else if (!Power_Start(HAL_GetTick(),startup_w,(float)Program_Get()->power_limit_w))
          Trip(IH_FAULT_POWER);
        else {
          /* Waiting for the bus/relay may take seconds. Search/ramp timing
           * starts from actual gate enable, not the earlier START request. */
          if (dbg_bench_active==2U) Tracking_Start(HAL_GetTick());
          else Tracking_StartAtBus(HAL_GetTick(),start_sample.bus_v);
          Measurement_SetPhaseDiagnosticsFrozen(0U);
          HAL_GPIO_WritePin(PWM_EN_N_GPIO_Port, PWM_EN_N_Pin, GPIO_PIN_RESET);
          ++dbg_pwm_start_count;
          dbg_pwm_en = 1U; state = IH_RUNNING; pwm_priming = 0U;
          Pwm_RampStart(HAL_GetTick());
        }
      }
    }
  }
  if (state == IH_RUNNING) {
    Measurement m;
    Measurement_Get(&m);
    Tracking_SetLagAdvance(Power_LagAdvanceDeg());
    Tracking_Task(HAL_GetTick(),&m);
    if (Tracking_State()==TRACK_FAILED) Trip(IH_FAULT_TRACK);
    else {
      Power_Task(HAL_GetTick(),&m,Tracking_Locked(),dbg_track_target_deg);
      if (Power_State()==POWER_FAILED) Trip(IH_FAULT_POWER);
      else if (Power_State()==POWER_STOP_REQUEST) App_Stop();
      else Pwm_Task(HAL_GetTick(), m.bus_valid && m.bus_v > (float)protection.uv &&
                    Tracking_AllowRamp() && Power_AllowStartupRise(HAL_GetTick()));
    }
  }
  Hmi_Task();
  BenchTask(HAL_GetTick());
  Vision_Task(HAL_GetTick(),History_Generation(),start_tick,(uint8_t)History_Recording(),fault_mask);
  if ((uint32_t)(now - led_tick) >= 500U) {
    led_tick = now; HAL_GPIO_TogglePin(GPIOC, GPIO_PIN_13);
  }
  dbg_state = (uint32_t)state; dbg_fault_mask = fault_mask;
}
const ProtectionParams *App_Protection(void) { return &protection; }
uint32_t App_Faults(void) { return fault_mask; }
IhState App_State(void) { return state; }
uint32_t App_ElapsedSeconds(void)
{
  return (HeatingActive() ? HAL_GetTick() - start_tick : elapsed_ms) / 1000U;
}
uint32_t App_Frequency100(void)
{
  uint32_t period = __HAL_HRTIM_GETPERIOD(&hhrtim1, HRTIM_TIMERINDEX_TIMER_A);
  /* The existing A/B setup uses HRTIM_PRESCALERRATIO_MUL4. kHz * 100. */
  return period ? (HAL_RCC_GetSysClockFreq() / 10U * 4U + period / 2U) / period : 0U;
}
