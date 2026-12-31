/* Exercise the production CRC parser and sender through the UART mock. */
#define main Workpiece_TransportTest
#include "test_workpiece.c"
#undef main
#include "ih_program.h"
#include "ih_vision.h"
#include "ih_thermal_loop.h"
volatile uint32_t dbg_power_using_compensation,dbg_power_state;
volatile float dbg_power_filtered_w;
#if IH_PIPE_FIXTURE
#include "ih_app.h"
#include "ih_tracking.h"
#include "ih_power.h"
PowerError Power_Error(void) { return POWER_REVERSE; }
volatile uint32_t dbg_pwm_en,dbg_bus_valid=1,dbg_trip_phase_reject=9;
volatile float dbg_bus_v=22.1f,dbg_trip_bus_v=22.0f,dbg_trip_phase_quality_i=0.18218f;
static IhState state;
IhState App_State(void) { return state; }
const ProtectionParams *App_Protection(void)
{ static const ProtectionParams p={50,1,60,85,90,150}; return &p; }
uint32_t App_StartBlockReasons(void) { return IH_START_WINDOW; }
TrackState Tracking_State(void) { return TRACK_OFF; }
TrackError Tracking_Error(void) { return TRACK_SIGNAL; }
#endif

static void inject(const char *packet)
{
  while (*packet) receive((uint8_t)*packet++);
  Workpiece_Task();
}

static void expect_sent(const char *packet)
{
  assert(tx_len==strlen(packet) && memcmp(tx_data,packet,tx_len)==0);
  HAL_UART_TxCpltCallback(&huart2);
}

int main(void)
{
  WorkpieceTemperature t;
  Workpiece_Init(); Program_Init();
  tick=100;
  inject("$T,8000,9000,7000*9968\n");
  inject("$START*0000\n");
  Workpiece_Get(&t,tick); assert(!t.valid);
  inject("discard$T,8000,90");
  inject("00,7000*9969\r\n");
  Workpiece_Get(&t,tick);
  assert(t.region_valid && t.mean_c==80 && t.high_c==90 && t.low_c==70);
  tick=200;
#if IH_TEMPERATURE_OUTER_LOOP
  ThermalLoop_WaitForRegion(Program_Get());
#endif
  Vision_Task(tick,1,100,1,0);
#if IH_TEMPERATURE_OUTER_LOOP
  expect_sent("$S,1,1,100,200,0,1,40,4*27DA\n");
#else
  expect_sent("$S,1,1,100,200,0,1*61E8\n");
#endif
  Vision_Task(tick+1,1,100,1,0);
#if IH_TEMPERATURE_OUTER_LOOP
  expect_sent("$P,1,0,2,40,60*BF57\n");
#if IH_PIPE_FIXTURE
  Vision_Task(tick+2,1,100,1,0);
  expect_sent("$P,1,1,2,30,30*CC55\n");
  Vision_Task(tick+3,1,100,1,0);
  expect_sent("$L,1,300,300,150*0513\n");
#endif
#else
  expect_sent("$P,1,0,3,60,600*FBF4\n");
#endif
#if IH_TEMPERATURE_OUTER_LOOP
  ThermalLoop_Start(t.mean_c,t.sample_tick);
  Vision_Task(220,1,100,1,0);
  expect_sent("$S,1,1,100,220,0,1,40,1*D7CC\n");
  ThermalLoop_Stop();
  Vision_Task(300,1,100,0,0);
  expect_sent("$S,1,0,100,300,0,1,0,0*265C\n");
  Vision_Task(500,1,100,0,0);
  expect_sent("$S,1,0,100,500,0,1,0,0*D7A8\n");
  Vision_Task(501,1,100,0,0);
  expect_sent("$M,1,0,300,0,0,0,501*3127\n");
#if IH_PIPE_FIXTURE
  Vision_Task(502,1,100,0,0);
  expect_sent("$D,1,502,0,4096,221,0,0,0,0,0*BB1D\n");
  state=IH_FAULT;
  Vision_Task(503,1,100,0,IH_FAULT_TRACK);
  HAL_UART_TxCpltCallback(&huart2);
  Vision_Task(504,1,100,0,IH_FAULT_TRACK);
  expect_sent("$D,1,504,3,0,220,0,0,1,9,182*6D86\n");
  dbg_trip_bus_v=21.8f; dbg_trip_phase_quality_i=0.129801f;
  Vision_Task(505,1,100,0,IH_FAULT_POWER);
  HAL_UART_TxCpltCallback(&huart2);
  Vision_Task(506,1,100,0,IH_FAULT_POWER);
  expect_sent("$D,1,506,3,0,218,0,0,2,9,130*7488\n");
#endif
  Vision_Task(UINT32_MAX,UINT32_MAX,UINT32_MAX,0,UINT32_MAX);
  expect_sent("$S,4294967295,0,4294967295,4294967295,FFFFFFFF,1,0,0*EC46\n");
#else
  Vision_Task(300,1,100,0,0);
  expect_sent("$S,1,0,100,300,0,1*9CEA\n");
#endif
  tick=100+IH_WORKPIECE_STALE_MS;
  Workpiece_Get(&t,tick); assert(!t.valid);
  inject("$T,-100,200,-500*6905\n");
  Workpiece_Get(&t,tick);
  assert(t.region_valid && t.mean_c==-1 && t.high_c==2 && t.low_c==-5);
  inject("$T,8000,7000,9000*4844\n");
  Workpiece_Get(&t,tick); assert(!t.valid);
  puts("PASS: vision serial framing, CRC, fragmented samples, expiry, run transitions and applied plan");
  return 0;
}
