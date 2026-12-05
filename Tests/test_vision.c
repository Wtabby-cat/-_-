/* Exercise the production CRC parser and sender through the UART mock. */
#define main Workpiece_TransportTest
#include "test_workpiece.c"
#undef main
#include "ih_program.h"
#include "ih_vision.h"
#include "ih_thermal_loop.h"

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
  expect_sent("$S,1,1,100,200,0,1,60,4*CAB2\n");
#else
  expect_sent("$S,1,1,100,200,0,1*61E8\n");
#endif
  Vision_Task(tick+1,1,100,1,0);
  expect_sent("$P,1,0,3,60,600*FBF4\n");
#if IH_TEMPERATURE_OUTER_LOOP
  ThermalLoop_Start(t.mean_c,t.sample_tick);
  Vision_Task(220,1,100,1,0);
  expect_sent("$S,1,1,100,220,0,1,60,1*3AA4\n");
  ThermalLoop_Stop();
  Vision_Task(300,1,100,0,0);
  expect_sent("$S,1,0,100,300,0,1,0,0*265C\n");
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
