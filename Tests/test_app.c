/* Execute the real application state machine against mock peripheral registers. */
#include "ih_app.h"
#include "ih_hmi.h"
#include "ih_config.h"
#include "ih_settings.h"
#include "ih_tracking.h"
#include "ih_power.h"
#include "ih_thermal_loop.h"
#include "ih_phase.h"
#include <math.h>
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static RCC_TypeDef fake_rcc;
static GPIO_TypeDef fake_gpio;
static HRTIM_TypeDef fake_hrtim;
#undef RCC
#undef GPIOB
#undef HRTIM1
#define RCC (&fake_rcc)
#define GPIOB (&fake_gpio)
#define HRTIM1 (&fake_hrtim)
static void hardware_barrier(void);
#define __DSB() hardware_barrier()
#include "../Core/Src/ih_app.c"
#include "../Core/Src/ih_pwm.c"

HRTIM_HandleTypeDef hhrtim1;
COMP_HandleTypeDef hcomp2,hcomp3,hcomp5,hcomp6;
DAC_HandleTypeDef hdac1,hdac4;
static uint32_t tick;
static int comparator_ov,comparator_oc,link_ok=1,timer_starts,output_starts,save_ok=1;
static int load_ok;
static uint32_t dac_oc_code,dac_ov_code,dac_zc_code;
static unsigned relay_closes;
/* Saved OC affects software protection; hardware stays at the 70 A ceiling. */
#define EXPECT_OCP_CODE(peak) IH_DAC_CODE(IH_HW_OCP_V)
static int freeze_bus_tick;
static int phase_enabled=1;
static uint8_t vision_recording;
static uint32_t vision_run,vision_fault;
static uint32_t invalid_phase_at100=4001U;
static uint8_t phase_diagnostics_frozen;
static int force_power;
static float forced_power;
static float load_ohm=2.0f, tank_cap_f=0.66e-6f;
static float phase_noise_deg;
#if IH_PIPE_FIXTURE
/* Host-only sensitivity check. The simulated drive amplitude is independent
 * of the bus measurement used by the production start interlocks. */
static float model_drive_v;
#endif
static Measurement sample;
volatile float dbg_i_mean_adc_v=IH_CURRENT_BIAS_V;
volatile uint32_t dbg_phase_reject,dbg_phase_samples;
volatile float dbg_phase_quality_i,dbg_phase_quality_v;
volatile float dbg_phase_rms_i_adc_v,dbg_phase_rms_v_adc_v;
volatile float dbg_fundamental_power_w;
static ProtectionParams saved={28,18,10,85,90,150};
static void hardware_barrier(void)
{
  fake_hrtim.sCommonRegs.ISR &= ~fake_hrtim.sCommonRegs.ICR;
  fake_hrtim.sCommonRegs.ICR = 0;
}
uint32_t HAL_GetTick(void) { return tick; }
void HAL_Delay(uint32_t ms) { tick+=ms; }
uint32_t HAL_RCC_GetSysClockFreq(void) { return 170000000U; }
void Error_Handler(void) { abort(); }
void Hmi_Init(void) { }
void Hmi_Task(void) { }
void Workpiece_Init(void) { }
void Workpiece_Task(void) { }
void Vision_Task(uint32_t now,uint32_t run,uint32_t origin,uint8_t recording,uint32_t fault)
{ (void)now; (void)origin; vision_recording=recording; vision_run=run; vision_fault=fault; }
int Hmi_LinkHealthy(void) { return link_ok; }
void Measurement_Init(void) { }
void Measurement_Task(void) {
  float sine=sinf((float)dbg_pwm_phase10*0.001745329252f/2.0f);
  /* Series RLC fundamental model, independent of the control law:
   * L=92 uH, C=0.66 uF, R=2 ohm. */
  float omega=6.2831853f*(float)Pwm_Frequency100()*10.0f;
  float detuning=omega>0.0f ? (omega*92e-6f-1.0f/(omega*tank_cap_f))/load_ohm : 0.0f;
  float fundamental=0.9003163f*sample.bus_v*sine;
#if IH_PIPE_FIXTURE
  if (model_drive_v>0) fundamental=0.9003163f*model_drive_v*sine;
#endif
  sample.active_power_w=force_power ? forced_power : dbg_pwm_en ? fundamental*fundamental/(load_ohm*(1.0f+detuning*detuning)) : 0;
  sample.power_valid=sample.adc_valid && !sample.adc_clipped;
  ++sample.power_sequence; sample.power_sample_tick=tick;
  sample.phase_frequency100=Pwm_Frequency100(); sample.phase_sample_tick=tick;
  ++sample.phase_sequence;
  sample.phase_valid=phase_enabled && sample.phase_frequency100<invalid_phase_at100;
#if IH_PIPE_FIXTURE
  sample.compensated_power_valid=sample.power_valid && sample.phase_valid;
  sample.compensated_power_tick=tick;
  sample.compensated_power_w=sample.active_power_w;
#endif
  sample.phase_deg=atan2f(detuning,1.0f)*57.29578f;
  if (tick%130U<10U) sample.phase_deg-=phase_noise_deg;
}
void Measurement_SetFrequency(uint32_t f) { assert(f>=1100 && f<=4000); }
void Measurement_BusTask(void) { }
void Measurement_Get(Measurement *m) { *m=sample; }
void Measurement_SetPhaseDiagnosticsFrozen(uint8_t frozen) { phase_diagnostics_frozen=frozen; }
int Settings_Load(ProtectionParams *p) { if(!load_ok) return 0; *p=saved; return 1; }
int Settings_Save(const ProtectionParams *p) { if(!save_ok) return 0; saved=*p; return 1; }
uint32_t HAL_COMP_GetOutputLevel(const COMP_HandleTypeDef *c)
{ return c==&hcomp2 ? (uint32_t)comparator_ov : c==&hcomp6 ? (uint32_t)comparator_oc : 0U; }
HAL_StatusTypeDef HAL_COMP_Start(COMP_HandleTypeDef *c) { (void)c; return HAL_OK; }
HAL_StatusTypeDef HAL_DAC_Start(DAC_HandleTypeDef *d,uint32_t c) { (void)d;(void)c;return HAL_OK; }
HAL_StatusTypeDef HAL_DAC_SetValue(DAC_HandleTypeDef *d,uint32_t c,uint32_t a,uint32_t v)
{
  assert(a==DAC_ALIGN_12B_R && v<=4095U);
  if (d==&hdac4 && c==DAC_CHANNEL_2) {
    assert(!dbg_pwm_en); dac_oc_code=v;
  }
  if (d==&hdac1 && c==DAC_CHANNEL_1) dac_zc_code=v;
  if (d==&hdac1 && c==DAC_CHANNEL_2) dac_ov_code=v;
  return HAL_OK;
}
void HAL_HRTIM_FaultModeCtl(HRTIM_HandleTypeDef *h,uint32_t f,uint32_t e)
{ (void)h;(void)f;(void)e; }
HAL_StatusTypeDef HAL_HRTIM_WaveformCountStart(HRTIM_HandleTypeDef *h,uint32_t mask)
{ (void)h;(void)mask;++timer_starts;return HAL_OK; }
HAL_StatusTypeDef HAL_HRTIM_WaveformOutputStart(HRTIM_HandleTypeDef *h,uint32_t mask)
{ (void)h;(void)mask;++output_starts;return HAL_OK; }
HAL_StatusTypeDef HAL_HRTIM_SoftwareUpdate(HRTIM_HandleTypeDef *h,uint32_t timers)
{ assert(!dbg_pwm_en && timers==UPDATE_ALL); h->Instance->sCommonRegs.CR2=timers; return HAL_OK; }
HAL_StatusTypeDef HAL_HRTIM_WaveformOutputStop(HRTIM_HandleTypeDef *h,uint32_t mask)
{ (void)h;(void)mask;return HAL_OK; }
HAL_StatusTypeDef HAL_HRTIM_WaveformCountStop(HRTIM_HandleTypeDef *h,uint32_t mask)
{ (void)h;(void)mask;return HAL_OK; }
void HAL_GPIO_WritePin(GPIO_TypeDef *p,uint16_t pin,GPIO_PinState v)
{
  if(pin==RELAY_CTRL_Pin && v==GPIO_PIN_SET) ++relay_closes;
  if(pin==PWM_EN_N_Pin && v==GPIO_PIN_RESET) {
    assert(pwm_priming && tick-pwm_prime_tick>=IH_PWM_PRIME_MS);
    assert(timer_starts>0 && dbg_pwm_phase10==20U);
  }
  if(v==GPIO_PIN_SET) p->ODR|=pin; else p->ODR&=~pin;
}
void HAL_GPIO_TogglePin(GPIO_TypeDef *p,uint16_t pin) { (void)p;(void)pin; }
static void step(unsigned ms)
{ while(ms--) { ++tick; if (!freeze_bus_tick && tick%20U==0U) sample.bus_sample_tick=tick; App_Task(); } }
static void start_and_wait(void)
{ uint32_t generation=History_Generation(),wait; assert(App_Start());
  assert(History_Recording() && History_Generation()==generation+1U);
  for(wait=0;wait<30000 && (!Tracking_Locked() || dbg_pwm_softstart || App_State()!=IH_RUNNING);++wait) step(1);
  assert(App_State()==IH_RUNNING && Tracking_Locked() && !dbg_pwm_softstart);
  assert(vision_recording && vision_run==History_Generation() && !vision_fault);
  assert(dbg_pwm_phase10>=IH_POWER_MIN_PHASE10 && dbg_pwm_phase10<=IH_POWER_MAX_PHASE10); }
static void reset(void)
{ step(IH_RESET_STABLE_MS+1U); assert(App_ResetFault()); assert(App_State()==IH_IDLE); }
int main(int argc, char **argv)
{
  ProtectionParams changed={27,17,9,80,85,140};
  int wide_profile=argc>1 && strcmp(argv[1],"power_profile_wide")==0;
  hhrtim1.Instance=&fake_hrtim;
  fake_rcc.APB2ENR=RCC_APB2ENR_HRTIM1EN;
  fake_hrtim.sTimerxRegs[HRTIM_TIMERINDEX_TIMER_A].PERxR=33830;
  fake_hrtim.sTimerxRegs[HRTIM_TIMERINDEX_TIMER_A].CMP1xR=16915;
  fake_hrtim.sTimerxRegs[HRTIM_TIMERINDEX_TIMER_B].PERxR=33830;
  fake_hrtim.sTimerxRegs[HRTIM_TIMERINDEX_TIMER_B].CMP1xR=5638;
  fake_hrtim.sTimerxRegs[HRTIM_TIMERINDEX_TIMER_B].CMP2xR=22553;
  sample.bus_valid=sample.adc_valid=sample.power_valid=1; sample.bus_v=0; sample.current_peak_a=1; link_ok=0;
  if (argc>1 && strcmp(argv[1],"boot_saved")==0) load_ok=1;
  if(argc>1 && strcmp(argv[1],"relay_wrap")==0) tick=0xFFFFFFF0U;
  if(argc>1 && strcmp(argv[1],"power_profile")==0) tick=0xffff8000U;
  App_Init(); hardware_barrier();
#if IH_TEMPERATURE_OUTER_LOOP
#if IH_PIPE_FIXTURE
  if (argc>1 && strcmp(argv[1],"pipe_replay")==0) {
    ProtectionParams limits={50,1,60,85,90,150};
    uint32_t pairs[IH_PHASE_SAMPLES];
    PhaseResult result;
    unsigned i,j,ri,rv;
    FILE *wave=fopen("Tests/fixtures/ct_20261226_145400.csv","r");
    assert(wave);
    for (i=0;i<IH_PHASE_SAMPLES;i++) {
      assert(fscanf(wave,"%u,%u",&ri,&rv)==2 && ri<4096U && rv<4096U);
      pairs[i]=ri|(rv<<16);
    }
    fclose(wave);
    assert(!Phase_Calculate(pairs,IH_PHASE_SAMPLES,40000.0f,&result));
    assert(result.reject==PHASE_CURRENT_QUALITY && fabsf(result.quality_i-0.129801f)<0.00001f);
    printf("Measured 40 kHz window: quality=%.6f reject=%u\n",result.quality_i,result.reject);
    link_ok=1; sample.bus_v=21.7f;
    assert(App_SaveProtection(&limits)); step(100);
    for (i=0;i<2;i++) {
      sample.bus_v=i==0 ? 21.7f : 22.2f; step(50);
      assert(App_StartSearch(1500,4000) && !dbg_start_block);
      assert(Tracking_StartupPhase10(sample.bus_v)==IH_PWM_FIXED_PHASE10);
      assert(App_State()==IH_WAIT_REGION && !dbg_pwm_en);
      App_Stop();
      assert(!dbg_pwm_start_count && !dbg_pwm_en && !History_Recording());
      printf("Host start check: bus=%.1f V blocked=0x%lx waiting for ROI, PWM off\n",
             sample.bus_v,(unsigned long)dbg_start_block);
    }
    sample.bus_v=28; load_ohm=3.25715f; tank_cap_f=0.585895e-6f;
    invalid_phase_at100=3001; step(100);
    /* No historical waveform exists for the rest of the sweep. Exercise
     * the measured trip value as a synthetic transient / persistent fault
     * separately from the clean RLC trajectory. */
    for (i=0;i<3;i++) {
      model_drive_v=21.7f;
      assert(App_StartSearch(1500,4000)); step(50);
      sample.workpiece=(WorkpieceTemperature){29.42f,29.42f,29.59f,29.21f,tick,1,1};
      for(j=0;j<1000 && !(dbg_pwm_en && !dbg_pwm_softstart);j++) step(1);
      assert(dbg_pwm_en && !dbg_pwm_softstart && Pwm_Frequency100()==4000 && dbg_pwm_phase10==200);
      if (i!=0) {
        force_power=1; forced_power=-2.1276f;
        sample.active_power_w=forced_power;
        dbg_phase_reject=result.reject; dbg_phase_quality_i=result.quality_i;
        step(60);
        assert(dbg_pwm_en && Pwm_Frequency100()==4000 && dbg_pwm_phase10==200);
        if (i==2) {
          step(60);
          assert(!dbg_pwm_en && App_Faults()==IH_FAULT_POWER && Power_Error()==POWER_REVERSE);
          assert(dbg_power_trip_w==forced_power && dbg_trip_pwm_freq100==4000);
          step(500); assert(!dbg_pwm_en && dbg_pwm_start_count==3);
          printf("Injected persistent negative reading: PWM off, no retry, trip=%.4f W\n",dbg_power_trip_w);
          break;
        }
        force_power=0;
      }
      for(j=0;j<15000 && !App_Faults() && !Tracking_Locked();j+=10) {
        sample.workpiece.sample_tick=tick;
        step(10);
      }
      assert(Tracking_Locked() && dbg_pwm_en && !App_Faults());
      printf("RLC only: eligible bus 28 V, modeled drive %.1f V, injected dip %u ms, lock %.2f kHz\n",
             model_drive_v,i*60U,Pwm_Frequency100()/100.0f);
      App_Stop(); step(100);
    }
    puts("PASS: measured phase replay, bus ramp selection, transient recovery and signed-power shutdown");
    return 0;
  }
  if (argc>1 && strcmp(argv[1],"pipe_start")==0) {
    ProtectionParams limits={50,1,60,85,90,150};
    HeatProgram program=*Program_Get();
    int mode;
    unsigned elapsed;
    load_ohm=3.25715f; tank_cap_f=0.585895e-6f;
    link_ok=1; sample.bus_v=22.1f;
    assert(App_SaveProtection(&limits)); step(100);
    assert(App_StartSearch(1500,4000) && !dbg_start_block);
    assert(Tracking_StartupPhase10(sample.bus_v)==IH_PWM_FIXED_PHASE10);
    App_Stop();
    sample.bus_v=31.0f; step(50);
    assert(App_StartSearch(1500,4000) && !dbg_start_block);
    assert(Tracking_StartupPhase10(sample.bus_v)==IH_PWM_FIXED_PHASE10);
    App_Stop();
    assert(Tracking_StartupPhase10(25.0f)==IH_LOW_BUS_PROBE_PHASE10);
    assert(Tracking_StartupPhase10(30.0f)==IH_LOW_BUS_PROBE_PHASE10);
    sample.bus_v=28.0f; step(100);
    assert(App_StartSearch(1500,3000) && Tracking_Upper100()==3000);
    assert(Tracking_StartupPhase10(sample.bus_v)==IH_PWM_FIXED_PHASE10);
    App_Stop();
    program.count=13;
    assert(!Program_Apply(&program) && Program_Revision()==1 && Program_IsPipe(Program_Get()));
    assert(!App_StartSearch(1500,4000) && dbg_start_block==IH_START_PROGRAM);
    program=*Program_Get();
    program.target_c[0]=100; program.target_c[1]=60;
    program.hold_s[0]=601;
    assert(Program_Apply(&program) && Program_Get()->target_c[0]==100);
    limits.ov=70;
    assert(App_SaveProtection(&limits));
    sample.bus_v=55; sample.current_peak_a=28; step(50);
    assert(App_StartSearch(3100,4000) && Tracking_Lower100()==3100);
    step(1);
    sample.workpiece=(WorkpieceTemperature){100,100,101,99,tick,1,1};
    for (elapsed=0;elapsed<601600;elapsed+=200) {
      sample.workpiece.sample_tick=tick;
      step(200);
      assert(!App_Faults() && History_Recording());
    }
    assert(ThermalLoop_TargetC()==60);
    sample.workpiece.high_c=150; sample.workpiece.sample_tick=tick; step(1);
    assert(App_Faults()==IH_FAULT_WORKPIECE_HOT);
    sample.workpiece.high_c=101; sample.bus_v=28; sample.current_peak_a=1; reset();
    program.target_c[0]=42; program.target_c[1]=150;
    assert(Program_Apply(&program) && !App_StartSearch(1500,4000) && dbg_start_block==IH_START_TEMP_LIMIT);
    program.target_c[1]=32; program.hold_s[0]=45; program.count=3;
    program.target_c[2]=27; program.hold_s[2]=20;
    assert(Program_Apply(&program) && App_StartSearch(1500,4000));
    assert(ThermalLoop_TargetC()==42 && !dbg_pwm_en);
    App_Stop();
    program.count=2; program.target_c[0]=40; program.target_c[1]=30; program.hold_s[0]=60;
    assert(Program_Apply(&program) && App_StartSearch(1500,4000));
    sample.bus_v=22.1f; step(1);
    assert(App_State()==IH_WAIT_REGION && History_Recording() && !dbg_start_block && !dbg_pwm_en);
    freeze_bus_tick=1; step(IH_BUS_STALE_MS);
    assert(App_State()==IH_IDLE && !History_Recording() && dbg_start_block==IH_START_BUS);
    freeze_bus_tick=0;
    sample.bus_v=28.0f; step(50);
    assert(!dbg_pwm_en && App_StartSearch(1500,4000));
    step(100);
    sample.workpiece=(WorkpieceTemperature){27,27,28,26,tick,1,1};
    step(1);
    assert(pwm_priming && !dbg_pwm_en);
    sample.bus_v=22.0f; step(100);
    assert(App_State()==IH_IDLE && !dbg_pwm_start_count && dbg_start_block==IH_START_BUS);
    sample.bus_v=28.0f; step(200);
    assert(!dbg_pwm_en && !History_Recording());
    /* At the field bus value an unqualified start must not abort the
     * bounded soft start. Use valid, synthetic RLC phase only after it. */
    sample.bus_v=22.2f; phase_enabled=0; step(50);
    assert(App_StartSearch(1500,4000)); step(50);
    for (elapsed=0;elapsed<1500 && Tracking_State()!=TRACK_SEARCH;elapsed+=10) {
      sample.workpiece.sample_tick=tick; step(10);
      assert(!sample.phase_valid && !App_Faults() && !Tracking_Locked());
    }
    assert(dbg_pwm_en && Tracking_State()==TRACK_SEARCH && !dbg_pwm_softstart);
    assert(dbg_pwm_phase10==IH_PWM_FIXED_PHASE10 && Pwm_Frequency100()==4000);
    phase_enabled=1;
    for (elapsed=0;elapsed<10000 && !Tracking_Locked() && !App_Faults();elapsed+=10) {
      sample.workpiece.sample_tick=tick; step(10);
    }
    assert(Tracking_Locked() && dbg_pwm_en && !App_Faults());
    App_Stop();
    puts("PASS: RLC only, 22.2 V, invalid phase throughout ramp, valid phase required for lock");
    phase_enabled=0; step(50);
    assert(App_StartSearch(1500,4000)); step(50);
    for (elapsed=0;elapsed<1500 && Tracking_State()!=TRACK_SEARCH;elapsed++) {
      sample.workpiece.sample_tick=tick; step(1);
    }
    assert(Tracking_State()==TRACK_SEARCH && dbg_pwm_en && !sample.phase_valid);
    for (elapsed=0;elapsed<IH_TRACK_SIGNAL_MS && !App_Faults();elapsed++) {
      sample.workpiece.sample_tick=tick; step(1);
      assert(!Tracking_Locked());
    }
    assert(elapsed==IH_TRACK_SIGNAL_MS && !dbg_pwm_en && App_Faults()==IH_FAULT_TRACK);
    assert(Tracking_Error()==TRACK_SIGNAL);
    step(IH_RESET_STABLE_MS+100U);
    assert(!dbg_pwm_en && App_ResetFault());
    phase_enabled=1;
    puts("PASS: 22.2 V model, persistent invalid phase stops at search timeout, no automatic restart");
    sample.bus_v=28.0f; step(100);
    invalid_phase_at100=3001;
    for (mode=0;mode<=2;mode++) {
      program.mode=mode;
      assert(Program_Apply(&program) && App_StartSearch(1500,4000));
      step(100);
      assert(!dbg_pwm_en && App_State()==IH_WAIT_REGION);
      for (elapsed=0;elapsed<15000 && !Tracking_Locked() && !App_Faults();elapsed+=100) {
        sample.workpiece.sample_tick=tick;
        step(100);
        assert(ThermalLoop_PowerW()>=20 && ThermalLoop_PowerW()<=program.power_limit_w);
      }
      printf("pipe mode %d: t=%u ms request=%.1f W, track=%u faults=%lu\n",
             mode,elapsed,ThermalLoop_PowerW(),Tracking_State(),(unsigned long)App_Faults());
      assert(Tracking_Locked() && dbg_pwm_en);
      for (elapsed=0;elapsed<1000;elapsed+=100) {
        sample.workpiece.sample_tick=tick; step(100);
        assert(!App_Faults() && dbg_pwm_en);
      }
      App_Stop();
    }
    phase_enabled=0; assert(App_StartSearch(1500,4000)); step(50);
    for (elapsed=0;elapsed<5000 && !App_Faults();elapsed+=100) {
      sample.workpiece.sample_tick=tick; step(100);
    }
    assert(!dbg_pwm_en && App_Faults()==IH_FAULT_TRACK && Tracking_Error()==TRACK_SIGNAL);
    puts("PASS: pipe program, bus, prime, three controller starts, phase failure");
    return 0;
  }
#endif
  if (argc>1 && strcmp(argv[1],"temperature_cascade")==0) {
    ProtectionParams limits={50,1,60,85,90,150};
    HeatProgram program=*Program_Get();
    uint32_t run, elapsed;
    unsigned gate_starts;
    sample.bus_v=28.0f; link_ok=1;
    assert(App_SaveProtection(&limits));
    step(60);
    assert(App_Start());
    step(IH_WORKPIECE_STALE_MS+250U);
    assert(App_State()==IH_WAIT_REGION && App_Faults()==0U && !dbg_pwm_en);
    assert(History_Recording() && vision_recording && ThermalLoop_Phase()==THERMAL_WAIT_REGION);
    assert(!App_Start() && !App_ResetFault());
    App_Stop();
    sample.workpiece=(WorkpieceTemperature){25,25,26,24,tick,1,1};
    step(200);
    assert(App_State()==IH_IDLE && !dbg_pwm_en && !History_Recording());
    program.mode=HEAT_PID; program.power_limit_w=40; program.target_c[0]=60;
    assert(Program_Apply(&program));
    assert(App_StartSearch(1500,4000));
    run=History_Generation();
    step(200);
    assert(App_State()==IH_WAIT_REGION && !dbg_pwm_en); /* pre-START region cannot arm the bridge */
    for (elapsed=0;elapsed<30000U && !Tracking_Locked() && !App_Faults();elapsed+=200U) {
      sample.workpiece.sample_tick=tick;
      step(200);
    }
    if (!Tracking_Locked()) fprintf(stderr,"temperature startup: t=%u fault=%u track=%u target=%.2f\n",
      elapsed,App_Faults(),Tracking_Error(),Power_TargetW());
    assert(Tracking_Locked() && dbg_pwm_en && Power_TargetW()==40.0f);
    assert(vision_recording && vision_run==run);
    gate_starts=dbg_pwm_start_count;
    sample.workpiece=(WorkpieceTemperature){82,82,83,81,tick,1,1};
    step(200);
    assert(App_State()==IH_COAST && !dbg_pwm_en && History_Recording());
    assert(Power_TargetW()==0.0f && History_Generation()==run);
    sample.workpiece=(WorkpieceTemperature){25,25,26,24,tick,1,1};
    step(250);
    assert(dbg_pwm_en && dbg_pwm_start_count==gate_starts+1U && History_Generation()==run);
    step(IH_WORKPIECE_STALE_MS);
    assert(App_Faults()==IH_FAULT_TEMP_LOST && !dbg_pwm_en && !vision_recording);
    sample.workpiece.sample_tick=tick;
    reset();
    assert(App_Start());
    step(5);
    sample.workpiece.sample_tick=tick;
    step(300);
    assert(dbg_pwm_en);
    sample.workpiece.high_c=150.0f; sample.workpiece.sample_tick=tick;
    step(1);
    assert(App_Faults()==IH_FAULT_WORKPIECE_HOT && !dbg_pwm_en && !History_Recording());
    puts("PASS: wait for ROI with bridge off, STOP cancels, fresh ROI advances same run, stale/hot stops");
    return 0;
  }
#endif
  if (argc>1 && (strcmp(argv[1],"low_bus_start")==0 || strcmp(argv[1],"low_bus_acquire")==0)) {
    ProtectionParams limits={35,1,10,85,90,150};
    unsigned elapsed; uint32_t previous=4000; int locked_once=0;
    assert(IH_LOW_BUS_STARTUP);
    load_ohm=3.25715f; tank_cap_f=0.585895e-6f;
    phase_noise_deg=4.5f;
    if(strcmp(argv[1],"low_bus_acquire")==0) load_ohm=20.0f;
    link_ok=1; sample.bus_v=28; invalid_phase_at100=3001U; step(50);
    assert(App_SaveProtection(&limits) && App_StartSearch(1500,4000));
    while(!dbg_pwm_en) step(1);
    assert(dbg_start_probe100==4000);
    if(strcmp(argv[1],"low_bus_acquire")==0) {
      invalid_phase_at100=4001U; step(2300);
      assert(!App_Faults() && Tracking_State()==TRACK_ACQUIRE && Pwm_Frequency100()>3000);
      App_Stop(); puts("PASS: first qualified sample below upper bound permits upward fine acquisition");
      return 0;
    }
    for(elapsed=1;elapsed<=240000;++elapsed) {
      float expected=IH_PROGRAM_DEFAULT_POWER_LIMIT_W;
      uint32_t f=Pwm_Frequency100();
      if(f>3000 && !dbg_pwm_softstart) {
        assert(f<=previous && previous-f<=10U && dbg_pwm_phase10==200U);
        previous=f;
      }
      sample.bus_v=elapsed%60000<30000 ? 25 : 30;
      step(1);
      if(App_Faults()) fprintf(stderr,"low-bus t=%u fault=%u track=%u f=%u phase=%f target=%f\n",elapsed,App_Faults(),Tracking_Error(),f,sample.phase_deg,dbg_track_target_deg);
      assert(!App_Faults() && dbg_pwm_en);
      locked_once |= Tracking_Locked();
      if(locked_once && tick==sample.phase_sample_tick)
        assert(sample.phase_deg-(90.0f-.05f*dbg_pwm_phase10)>.0018f*Pwm_Frequency100());
      if(elapsed%60000==59000) {
        assert(Tracking_Locked() && fabsf(sample.active_power_w-expected)<1.5f);
        printf("Low-bus model: target %.0f, measured %.2f W, lag %.2f, shift %.1f\n",expected,sample.active_power_w,sample.phase_deg,.1f*dbg_pwm_phase10);
      }
    }
    App_Stop(); assert(!dbg_pwm_en);
    assert(App_StartSearch(1500,4000)); step(1200); App_Stop(); step(1500);
    assert(!dbg_pwm_en && App_State()==IH_IDLE);
    puts("PASS: 40-kHz upper-bound startup, low-amplitude descent, qualified acquisition, angle margin and 50 W default ceiling");
    return 0;
  }
  if (argc>1 && strcmp(argv[1],"bench_debug")==0) {
    ProtectionParams bench={35,1,10,85,90,150};
    HeatProgram programme=*Program_Get();
    assert(App_SaveProtection(&bench)); link_ok=1;
    sample.bus_v=28; step(300);
    programme.power_limit_w=150; assert(Program_Apply(&programme));
    dbg_bench_request=0x50524F42U; step(1);
    assert(dbg_bench_result==2 && !dbg_pwm_en && !dbg_bench_active);
    dbg_bench_request=0x53544152U; step(1);
    assert(dbg_bench_result==1 && dbg_bench_active && !dbg_bench_request);
    step(1000); assert(dbg_pwm_en && !App_Faults());
    dbg_bench_request=0x4B454550U; step(1);
    step(9998); assert(dbg_pwm_en);
    step(2); assert(!dbg_pwm_en && !dbg_bench_active && dbg_bench_result==3);
    sample.bus_v=31; step(20); dbg_bench_request=0x53544152U; step(1);
    assert(dbg_bench_result==1 && dbg_bench_active);
    dbg_bench_request=0x53544F50U; step(1);
    assert(!dbg_pwm_en && !dbg_bench_active);
    sample.bus_v=28; step(20); link_ok=0;
    dbg_bench_request=0x53544152U; step(1);
    assert(dbg_bench_result==2 && !dbg_pwm_en);
    link_ok=1; dbg_bench_request=0x53544152U; step(1);
    step(1000); force_power=1; forced_power=-3; step(120);
    assert(Power_Error()==POWER_REVERSE && !dbg_pwm_en && phase_diagnostics_frozen);
    assert(dbg_trip_power_w==-3 && dbg_trip_pwm_freq100>0);
    dbg_bench_request=0x53544152U; step(1);
    assert(dbg_bench_result==2 && !dbg_pwm_en && App_Faults());
    dbg_bench_request=0x53544F50U; step(1);
    assert(!dbg_bench_active && App_Faults());
    puts("PASS: bench mailbox normal interlocks, lost-host stop and reverse-power evidence");
    return 0;
  }
  assert(dac_zc_code==IH_DAC_CODE(IH_ZC_THRESHOLD_V));
  assert(dac_ov_code==3799 && dac_oc_code==3554);
  if (load_ok) {
    assert(dac_oc_code==EXPECT_OCP_CODE(10.0f));
    assert(!dbg_pwm_en && App_Protection()->oc==10);
    assert(dbg_ov_limit_v==28);
    puts("PASS: 380 V / 70 A hardware DAC ceilings survive saved settings; common zero reference is 1.632 V");
    return 0;
  }
  assert(dac_oc_code==IH_DAC_CODE(IH_HW_OCP_V));
  assert(!History_Recording() && !History_HasData());
  if(argc>1 && strcmp(argv[1],"bench_range")==0) {
    ProtectionParams limits={35,18,10,85,90,150};
    uint32_t elapsed;
    /* Equivalent load fitting the single bench point (25 kHz, 60 deg,
     * 28.10 V, 47.75 deg, about 22.2 W), not measured component values. */
    load_ohm=3.25715f; tank_cap_f=0.585895e-6f;
    link_ok=1; sample.bus_v=28.1f; step(50);
    assert(App_SaveProtection(&limits) && App_StartSearch(1500,2500));
    step(800);
    assert(App_Faults()==IH_FAULT_TRACK && Tracking_Error()==TRACK_RANGE);
    assert(dbg_trip_pwm_freq100==2500 && dbg_trip_phase10==600);
    assert(dbg_start_lo100==1500 && dbg_start_hi100==2500);
    assert(fabsf(dbg_track_phase_deg-47.75f)<0.1f && fabsf(dbg_track_target_deg-72.5f)<0.1f);
    /* A missing phase at the chosen upper bound must not cause a false lock. */
    reset(); invalid_phase_at100=4000U;
    assert(App_StartSearch(1500,4000)); step(1500);
    assert(App_Faults()==IH_FAULT_TRACK && Tracking_Error()==TRACK_SIGNAL);
    assert(dbg_start_probe100==4000 && dbg_trip_pwm_freq100==4000 && !dbg_pwm_en);
    assert(phase_diagnostics_frozen);
    reset(); invalid_phase_at100=4001U; assert(App_StartSearch(1500,4000));
    while(!dbg_pwm_en && tick-start_tick<100U) step(1);
    assert(dbg_pwm_en && dbg_start_probe100==4000 && !phase_diagnostics_frozen);
    for(elapsed=1;elapsed<=240000U;++elapsed) {
      assert(dbg_start_lo100==1500 && dbg_start_hi100==4000);
      step(1);
      if(App_Faults()) fprintf(stderr,"t=%u fault=%u track=%u lag=%.2f target=%.2f freq=%u\n",
          elapsed,App_Faults(),Tracking_Error(),dbg_track_phase_deg,dbg_track_target_deg,Pwm_Frequency100());
      assert(App_State()==IH_RUNNING && !App_Faults());
      if(elapsed%60000U==59000U) {
        float requested=IH_PROGRAM_DEFAULT_POWER_LIMIT_W;
        printf("Bench model t=%u ms: target=%.0f W measured=%.2f W\n",elapsed,requested,sample.active_power_w);
        assert(Tracking_Locked() && fabsf(sample.active_power_w-requested)<1.5f);
      }
    }
    puts("PASS: 25-kHz field range fault and 15-40 kHz acquisition with the default power ceiling");
    return 0;
  }
  if(wide_profile || (argc>1 && strcmp(argv[1],"power_profile")==0)) {
    ProtectionParams limits={35,18,10,85,90,150};
    HeatProgram programme=*Program_Get();
    uint32_t elapsed, gate_tick;
    float expected=wide_profile ? 150.0f : 100.0f;
    int ever_locked=0;
    float margin,min_margin=180.0f;
    link_ok=1; sample.bus_v=25; step(50);
    programme.power_limit_w=(int32_t)expected;
    assert(Program_Apply(&programme));
    assert(App_SaveProtection(&limits));
    assert(wide_profile ? App_StartSearch(1500,4000) : App_Start());
    while(!dbg_pwm_en && tick-start_tick<100U) step(1);
    assert(dbg_pwm_en); gate_tick=tick;
    assert(dbg_start_probe100==4000 && dbg_start_hi100==4000);
    for(elapsed=1;elapsed<=245000U;++elapsed) {
      uint32_t within=elapsed%60000U;
      /* Hold both endpoints and ramp between them. A step from 25 to 30 V
       * at high power can legitimately cross the power trip in one sample. */
      sample.bus_v=within<25000U ? 25.0f : within<35000U ? 25.0f+0.0005f*(within-25000U) :
                   within<50000U ? 30.0f : 30.0f-0.0005f*(within-50000U);
      step(1);
      if(App_Faults()) fprintf(stderr,"profile t=%u gate=%u fault=%u power error=%u tracking error=%u power=%.2f\n",
          (unsigned)elapsed, (unsigned)(tick-gate_tick), (unsigned)App_Faults(),
          (unsigned)Power_Error(), (unsigned)Tracking_Error(),sample.active_power_w);
      assert(tick-gate_tick==elapsed && App_State()==IH_RUNNING && App_Faults()==0);
      assert(Power_TargetW()==expected);
      ever_locked |= Tracking_Locked();
      if(ever_locked && tick==sample.phase_sample_tick) {
        margin=sample.phase_deg-(90.0f-0.05f*(float)dbg_pwm_phase10);
        if(margin<min_margin) min_margin=margin;
        assert(margin>0.0018f*(float)Pwm_Frequency100());
      }
      if(within==24000U || within==49000U) {
        printf("t=%lu ms, bus=%.1f V, target=%.2f W, power=%.2f W, shift=%.1f, lag=%.1f, locked=%d\n",
               (unsigned long)elapsed,sample.bus_v,expected,sample.active_power_w,
               0.1f*(float)dbg_pwm_phase10,sample.phase_deg,Tracking_Locked());
        fflush(stdout);
        assert(Tracking_Locked() && fabsf(sample.active_power_w-expected)<0.02f*expected);
      }
    }
    App_Stop(); step(50); start_and_wait(); assert(Power_TargetW()==expected);
    printf("PASS: constant %.0f W target across 245 s, 25-30 V, and restart; minimum model edge margin %.2f deg\n",
           expected,min_margin);
    return 0;
  }
  if(argc>1 && strcmp(argv[1],"ov_sources")==0) {
    ProtectionParams limit={25,1,70,85,90,150};
    assert(dbg_ov_limit_v==0);
    link_ok=1; sample.bus_v=24; sample.bus_peak_v=24;
    assert(App_SaveProtection(&limit) && dbg_ov_limit_v==25);
    limit.ov=30; save_ok=0;
    assert(!App_SaveProtection(&limit) && dbg_ov_limit_v==25);
    save_ok=1;
    assert(App_SaveProtection(&limit) && dbg_ov_limit_v==30);
    sample.bus_v=25; sample.bus_peak_v=29.9f; step(10);
    assert(App_Faults()==0 && dbg_ov_limit_v==30);
    start_and_wait();
    sample.bus_peak_v=30.1f; sample.bus_max_raw=308; step(1);
    assert(App_Faults()==IH_FAULT_OV && dbg_trip_mask==IH_FAULT_OV);
    assert(dbg_trip_ov_source==IH_OV_SOFTWARE_PEAK && dbg_trip_pwm_en==1);
    assert(dbg_trip_bus_v==25 && dbg_trip_bus_peak_v==30.1f && dbg_trip_ov_limit_v==30);
    assert(dbg_trip_bus_max_raw==308 && dbg_relay && !dbg_pwm_en);
    sample.bus_peak_v=24.9f; sample.bus_v=24.9f; reset();
    limit.ov=25; assert(App_SaveProtection(&limit) && dbg_ov_limit_v==25);
    sample.bus_v=25; sample.bus_peak_v=25; step(1);
    assert(dbg_trip_ov_source==(IH_OV_SOFTWARE_MEAN|IH_OV_SOFTWARE_PEAK));
    assert(dbg_trip_ov_limit_v==25);
    sample.bus_v=24; sample.bus_peak_v=24; reset();
    comparator_ov=1; step(1);
    assert(dbg_trip_ov_source==IH_OV_COMP2_LEVEL && dbg_trip_bus_peak_v==24);
    comparator_ov=0; reset();
    fake_hrtim.sCommonRegs.ISR=HRTIM_ISR_FLT1; step(1);
    assert(dbg_trip_ov_source==IH_OV_HRTIM_FLT1 && dbg_trip_bus_v==24);
    limit.ov=30; assert(App_SaveProtection(&limit) && dbg_ov_limit_v==30);
    sample.bus_v=23; sample.bus_peak_v=23; step(30);
    assert(dbg_trip_ov_source==IH_OV_HRTIM_FLT1 && dbg_trip_ov_limit_v==25);
    assert(dbg_trip_bus_v==24 && dbg_trip_bus_peak_v==24);
    puts("PASS: global OV limit follows load/save only on success; 25/30 V thresholds, peak-only/mean/COMP2/FLT1 source bits and frozen first evidence");
    return 0;
  }
  if(argc>1 && strcmp(argv[1],"relay_wrap")==0) {
    freeze_bus_tick=1; sample.bus_v=10; sample.bus_sample_tick=0xFFFFFFF0U;
    tick=20; step(1);
    assert(dbg_relay && relay_closes==1 && !dbg_pwm_en && timer_starts==0);
    sample.bus_v=0; App_Stop(); step(300);
    assert(dbg_relay && relay_closes==1 && !dbg_pwm_en);
    App_EmergencyOff(); assert(!dbg_relay && !dbg_pwm_en);
    puts("PASS: 10 V relay freshness across tick wrap, one-shot hold and fatal off");
    return 0;
  }
  if(argc>1 && strcmp(argv[1],"relay_start")==0) {
    ProtectionParams low={28,1,10,85,90,150}; unsigned wait;
    link_ok=1; sample.bus_v=7;
    assert(App_SaveProtection(&low)); step(10);
    assert(App_Start()); step(3000);
    assert(App_State()==IH_PRECHARGE && !dbg_relay && !dbg_pwm_en && timer_starts==0);
    sample.bus_v=10; sample.bus_sample_tick=tick; step(1);
    assert(dbg_relay && relay_closes==1 && !dbg_pwm_en && timer_starts==0);
    step(IH_RELAY_SETTLE_MS-1U); assert(timer_starts==0 && !dbg_pwm_en);
    step(1); assert(timer_starts==1 && pwm_priming && !dbg_pwm_en);
    step(IH_PWM_PRIME_MS-1U); assert(!dbg_pwm_en);
    step(1);
    assert(App_State()==IH_RUNNING && dbg_pwm_en && Tracking_Error()==TRACK_OK);
    assert(dbg_start_probe100==4000); /* 10 V starts at the configured upper bound */
    for(wait=0;wait<30000 && !Tracking_Locked() && App_State()==IH_RUNNING;++wait) step(1);
    assert(App_State()==IH_RUNNING && Tracking_Locked());
    sample.bus_v=7; step(50); App_Stop(); step(100);
    assert(dbg_relay && relay_closes==1 && !dbg_pwm_en && App_State()==IH_IDLE);
    puts("PASS: START waits >3 s below 10 V without PWM, relay settles 20 ms, gate primes and search timing starts at enable");
    return 0;
  }
  if (argc>1 && strcmp(argv[1],"boot_fault")==0) {
    /* Heating alarms preserve independent voltage-triggered NTC bypass. */
    comparator_ov=1;
    step(1500);
    assert(App_State()==IH_FAULT && (App_Faults()&IH_FAULT_OV));
    assert(!dbg_relay && !dbg_pwm_en && timer_starts==0);
    sample.bus_v=10; sample.bus_valid=0; step(1); assert(!dbg_relay);
    sample.bus_valid=1; sample.bus_sample_tick=tick; step(1);
    assert(dbg_relay && !dbg_pwm_en && App_State()==IH_FAULT);
    App_Stop(); step(500);
    assert(dbg_relay && relay_closes==1 && !dbg_pwm_en && (App_Faults()&IH_FAULT_OV));
    puts("PASS: 10 V NTC bypass remains independent of heating alarms, but requires a valid fresh bus");
    return 0;
  }
  step(1500); /* elapsed boot time alone must NEVER close the bypass */
  assert(!dbg_relay && !dbg_pwm_en && App_State()==IH_IDLE);
  sample.bus_v=12; sample.bus_valid=0; step(1); assert(!dbg_relay);
  sample.bus_valid=1; sample.bus_v=NAN; step(1); assert(!dbg_relay);
  sample.bus_v=INFINITY; step(1); assert(!dbg_relay);
  sample.bus_v=12; freeze_bus_tick=1;
  sample.bus_sample_tick=tick-IH_BUS_STALE_MS; step(1); assert(!dbg_relay);
  sample.bus_sample_tick=tick+1000U; step(1); assert(!dbg_relay);
  sample.bus_v=9.99f; sample.bus_peak_v=12; sample.bus_sample_tick=tick;
  step(1); assert(!dbg_relay); /* mean, not the isolated sampled peak */
  sample.bus_v=10; sample.bus_peak_v=0; sample.bus_sample_tick=tick;
  step(1); freeze_bus_tick=0;
  /* Valid mean >=10 V closes even without START/HMI/saved settings. */
  assert(dbg_relay && !dbg_pwm_en && App_State()==IH_IDLE && timer_starts==0);
  assert(relay_closes==1);
  sample.bus_v=9.9f; step(5); sample.bus_v=10.1f; step(5);
  sample.bus_v=0; step(500);
  assert(dbg_relay && relay_closes==1 && !dbg_pwm_en);
  assert(!App_Start() && (dbg_start_block&IH_START_PARAMS));
  step(IH_RELAY_SETTLE_MS);
  sample.bus_v=24; link_ok=1;
  assert(App_SaveProtection(&saved) && dbg_relay && !dbg_pwm_en);
  assert(dac_oc_code==EXPECT_OCP_CODE(10.0f));
  assert(App_Frequency100()==2010);
  /* Regression for a rejected START after the automatic NTC bypass closes:
   * a zero/undervoltage bus must reject PWM without dropping the relay. */
  sample.bus_v=0;
  assert(!App_Start() && dbg_start_block==IH_START_UV);
  assert(dbg_relay && !dbg_pwm_en && App_Faults()==0U && App_State()==IH_IDLE);
  step(50);
  assert(dbg_relay && !dbg_pwm_en && App_Faults()==0U);
  sample.bus_v=24;
  sample.bus_valid=0; assert(!App_Start()); assert(dbg_start_block&IH_START_BUS); sample.bus_valid=1;
  sample.adc_valid=0; assert(!App_Start()); assert(dbg_start_block&IH_START_ADC); sample.adc_valid=1;
  link_ok=0; assert(!App_Start()); assert(dbg_start_block&IH_START_LINK); link_ok=1;
  sample.bus_v=17; assert(!App_Start()); assert(dbg_start_block&IH_START_UV); sample.bus_v=24;
  sample.bus_peak_v=28; assert(!App_Start()); assert(dbg_start_block&IH_START_OV);
  sample.bus_peak_v=0;
  assert(App_Start()); App_Stop(); step(1000);
  assert(App_State()==IH_IDLE && timer_starts==0 && dbg_relay && !dbg_pwm_en);
  assert(App_Start());
  assert(dbg_relay && !dbg_pwm_en && App_State()==IH_PRECHARGE);
  step(1);
  assert(App_State()==IH_PRECHARGE && !dbg_pwm_en && timer_starts==1);
  step(IH_PWM_PRIME_MS-1U);
  assert(App_State()==IH_PRECHARGE && !dbg_pwm_en);
  step(1);
  assert(App_State()==IH_RUNNING && dbg_relay && dbg_pwm_en && timer_starts==1);
  assert(dbg_pwm_softstart && dbg_pwm_phase10==20U);
  assert(!App_SaveProtection(&changed));
  assert(dac_oc_code==EXPECT_OCP_CODE(10.0f));
  /* Brief hardware fault is caught even after comparator output returns low. */
  fake_hrtim.sCommonRegs.ISR=HRTIM_ISR_FLT3;
  step(1); assert(App_State()==IH_FAULT && (App_Faults()&IH_FAULT_OC));
  assert(!dbg_pwm_en && dbg_relay && !App_Start());
  App_Stop(); assert(dbg_relay && !dbg_pwm_en && App_State()==IH_FAULT);
  comparator_oc=1; step(300); assert(!App_ResetFault());
  comparator_oc=0; step(199); assert(!App_ResetFault()); reset();
  step(1000); assert(dbg_relay && !dbg_pwm_en && timer_starts==1); /* reset never restarts PWM */
  start_and_wait(); sample.bus_v=17; step(19);
  assert(App_Faults()==0U && dbg_pwm_en); /* isolated low sample */
  sample.bus_v=24; step(40);
  assert(App_Faults()==0U && dbg_pwm_en);
  freeze_bus_tick=1; sample.bus_sample_tick=tick; sample.bus_v=17; step(80);
  assert(App_Faults()==0U && dbg_pwm_en); /* a cached result cannot confirm UV */
  /* Resuming with a new bus value must also supply a new acquisition time;
   * otherwise this UV test can instead reach the independent stale trip. */
  sample.bus_v=24; sample.bus_sample_tick=tick; step(1); freeze_bus_tick=0;
  sample.bus_v=17; sample.bus_adc_v=17.0f*IH_BUS_SCALE;
  step(IH_UV_CONFIRM_MS+21U);
  assert((App_Faults()&IH_FAULT_UV) && dbg_relay && !dbg_pwm_en);
  assert(dbg_trip_mask==IH_FAULT_UV && dbg_trip_bus_v==17.0f && dbg_trip_uv_v==18.0f);
  assert(dbg_trip_bus_raw==170U); /* 17 V, 1:401 divider, measured VREF+=3.37 V */
  assert(dbg_start_bus_v==24.0f && dbg_trip_pwm_en==1U);
  assert(dbg_trip_state==IH_RUNNING && dbg_trip_phase10>=IH_POWER_MIN_PHASE10 && dbg_trip_phase10<=IH_POWER_MAX_PHASE10);
  assert(dbg_trip_sample_age_ms<20U);
  assert(dbg_trip_inputs==7U && dbg_trip_adc_age_ms<20U);
  {
    uint32_t starts=dbg_start_count, pwm_starts=dbg_pwm_start_count, trips=dbg_trip_count;
    sample.bus_v=24;
    assert(!App_Start()); step(100);
    assert(dbg_start_count==starts && dbg_pwm_start_count==pwm_starts && dbg_trip_count==trips);
    assert(dbg_trip_bus_v==17.0f); /* history, not a second undervoltage */
    comparator_ov=1; step(1);
    assert((App_Faults()&IH_FAULT_OV) && (App_Faults()&IH_FAULT_UV));
    assert(dbg_trip_count==trips && dbg_trip_mask==IH_FAULT_UV);
    assert(dbg_trip_bus_v==17.0f && dbg_trip_state==IH_RUNNING && dbg_trip_pwm_en==1U);
    assert(dbg_trip_inputs==7U); /* later causes cannot overwrite first input evidence */
    comparator_ov=0;
    sample.bus_v=17;
  }
  step(500); assert(!App_ResetFault() && dbg_relay);
  sample.bus_v=24; reset();
  start_and_wait(); sample.adc_valid=0; step(1);
  assert((App_Faults()&IH_FAULT_ADC) && dbg_relay && !dbg_pwm_en);
  assert(!(dbg_trip_inputs&1U));
  assert(!App_ResetFault()); sample.adc_valid=1; reset();
  start_and_wait(); sample.bus_valid=0; step(1);
  assert((App_Faults()&IH_FAULT_BUS) && dbg_relay && !dbg_pwm_en);
  assert(!(dbg_trip_inputs&2U));
  sample.bus_valid=1; reset();
  start_and_wait(); sample.current_rms_a=5.0f; sample.current_peak_a=7.1f; step(50);
  assert(App_State()==IH_RUNNING && App_Faults()==0U);
  sample.current_peak_a=10.1f; step(1);
  assert((App_Faults()&IH_FAULT_OC) && dbg_relay && !dbg_pwm_en);
  sample.current_rms_a=0; sample.current_peak_a=0; step(20);
  sample.current_peak_a=1; reset();
  start_and_wait(); comparator_oc=1; step(1);
  assert(App_Faults()&IH_FAULT_OC);
  comparator_oc=0; reset();
  start_and_wait(); phase_enabled=0;
  dbg_phase_reject=1; dbg_phase_samples=42;
  dbg_phase_quality_i=0.82f; dbg_phase_quality_v=0.4f;
  dbg_phase_rms_i_adc_v=0.3f; dbg_phase_rms_v_adc_v=0.6f;
  step(IH_TRACK_SIGNAL_MS+30U);
  assert((App_Faults()&IH_FAULT_TRACK) && !dbg_pwm_en && dbg_relay && !Tracking_Locked());
  assert(!vision_recording && (vision_fault&IH_FAULT_TRACK));
  dbg_phase_reject=7; dbg_phase_quality_i=0; dbg_phase_rms_i_adc_v=0; step(30);
  assert(dbg_trip_phase_reject==1 && dbg_trip_phase_samples==42 && dbg_trip_phase_quality_i==0.82f);
  assert(dbg_trip_pwm_freq100>0 && dbg_track_trip_state==TRACK_ACQUIRE);
  assert(!History_Recording()); phase_enabled=1; reset();
  /* Cancelling during gate-off priming must never enable the driver later. */
  assert(App_Start()); step(1); assert(pwm_priming && !dbg_pwm_en);
  App_Stop(); step(IH_PWM_PRIME_MS+1U);
  assert(App_State()==IH_IDLE && !dbg_pwm_en && !dbg_pwm_softstart && dbg_relay);
  assert(App_Start()); step(IH_PWM_PRIME_MS+1U); step(20);
  assert(dbg_pwm_softstart && dbg_pwm_phase10>20U && dbg_pwm_phase10<IH_PWM_FIXED_PHASE10);
  sample.current_peak_a=10; step(1);
  assert((App_Faults()&IH_FAULT_OC) && !dbg_pwm_en && !dbg_pwm_softstart && dbg_relay);
  sample.current_peak_a=1; reset();
  assert(App_Start()); sample.current_peak_a=10; step(1);
  assert((App_Faults()&IH_FAULT_OC) && !(App_Faults()&IH_FAULT_BUS));
  assert(!dbg_pwm_en && dbg_relay); /* pre-PWM failure retains its true cause */
  sample.current_peak_a=1; reset();
  App_CommunicationFault(); link_ok=0; step(500); assert(!App_ResetFault());
  assert(dbg_relay && !dbg_pwm_en && (App_Faults()&IH_FAULT_COM));
  link_ok=1; reset();
  save_ok=0; assert(!App_SaveProtection(&changed) && App_Protection()->ov==28);
  assert(dac_oc_code==EXPECT_OCP_CODE(10.0f));
  save_ok=1; assert(App_SaveProtection(&changed) && App_Protection()->ov==27);
  assert(dac_oc_code==EXPECT_OCP_CODE(9.0f));
  {
    ProtectionParams limit=changed;
    limit.oc=IH_LIMIT_OC_PEAK_MAX_A;
    assert(App_SaveProtection(&limit));
    ++limit.oc;
    assert(!App_SaveProtection(&limit) && App_Protection()->oc==IH_LIMIT_OC_PEAK_MAX_A);
    limit.oc=IH_LIMIT_OC_PEAK_MAX_A; limit.ov=381;
    assert(!App_SaveProtection(&limit));
    assert(dac_oc_code==3554 && dac_ov_code==3799);
    assert(dac_zc_code==IH_DAC_CODE(IH_ZC_THRESHOLD_V));
  }
  /* Reproduce the user's exact 7 V bus / 1 V UV setting. Stable 7 V must
   * survive priming and the full ramp; a real 0.6 V input must still trip. */
  {
    ProtectionParams low_voltage={28,1,10,85,90,150};
    assert(App_SaveProtection(&low_voltage));
    sample.bus_v=7.0f; sample.bus_adc_v=7.0f*IH_BUS_SCALE;
    assert(App_Start());
    sample.bus_v=0.6f; sample.bus_adc_v=0.6f*IH_BUS_SCALE;
    step(1);
    assert((App_Faults()&IH_FAULT_UV) && !dbg_pwm_en && dbg_trip_pwm_en==0U);
    assert(dbg_trip_state==IH_PRECHARGE);
    sample.bus_v=7.0f; sample.bus_adc_v=7.0f*IH_BUS_SCALE; reset();
    start_and_wait(); step(500);
    assert(App_Faults()==0U && dbg_pwm_en && dbg_pwm_phase10>=IH_POWER_MIN_PHASE10 && dbg_pwm_phase10<=IH_POWER_MAX_PHASE10);
    sample.bus_v=0.6f; sample.bus_adc_v=0.6f*IH_BUS_SCALE;
    sample.bus_rank1_raw=80; sample.bus_rank2_raw=79;
    sample.bus_min_raw=0; sample.bus_max_raw=82;
    step(IH_UV_CONFIRM_MS+21U);
    assert((App_Faults()&IH_FAULT_UV) && !dbg_pwm_en && dbg_trip_pwm_en==1U);
    assert(dbg_trip_uv_v==1.0f && dbg_trip_bus_v==0.6f);
    assert(dbg_trip_bus_rank1_raw==80U && dbg_trip_bus_rank2_raw==79U);
    assert(dbg_trip_bus_min_raw==0U && dbg_trip_bus_max_raw==82U);
  }
  assert(output_starts==timer_starts && !dbg_pwm_en && dbg_relay);
  sample.bus_v=25.0f; sample.bus_adc_v=25.0f*IH_BUS_SCALE; reset();
  /* Upper-bound startup locks farther from resonance. Allow the coordinated
   * lag and power slew to settle with the default screen cap. */
  start_and_wait(); step(25000);
  assert(Tracking_Locked() && Power_State()==POWER_REGULATE && fabsf(sample.active_power_w-50)<1.5f);
  assert(Power_SetTargetW(0)); step(1);
  assert(App_State()==IH_IDLE && !dbg_pwm_en && dbg_relay && App_Faults()==0);
  start_and_wait(); force_power=1; forced_power=Program_Get()->power_limit_w+100.0f; step(20);
  assert((App_Faults()&IH_FAULT_POWER) && !dbg_pwm_en && dbg_relay && Power_Error()==POWER_EXCESS);
  assert(dbg_power_trip_w==forced_power);
  assert(phase_diagnostics_frozen && dbg_trip_power_w==forced_power);
  force_power=0; reset();
  start_and_wait(); sample.adc_clipped=1; step(10);
  assert((App_Faults()&IH_FAULT_POWER) && Power_Error()==POWER_FEEDBACK && (dbg_trip_inputs&8U));
  assert(!dbg_pwm_en && dbg_relay);
  sample.adc_clipped=0; step(20); reset();
  puts("PASS: exact 7 V/1 V UV startup, 0.6 V trip before/after gate and frozen raw capture");
  puts("PASS: standby/start/relay timing, hardware/software faults, stable reset and save interlocks");
  return 0;
}
