#include "ih_vision.h"
#include "ih_config.h"
#include "ih_program.h"
#include "ih_workpiece.h"
#include "ih_thermal_loop.h"
#include <stdio.h>

#if IH_WORKPIECE_UART_ENABLED
#define FRAME_SIZE 80U
static char input[FRAME_SIZE];
static uint8_t used, reading;
static uint32_t status_tick, last_run, last_faults;
static uint32_t plan_tick, plan_revision;
static uint8_t status_sent, last_recording, next_stage;
#if IH_TEMPERATURE_OUTER_LOOP
static ThermalPhase last_thermal_phase;
static int32_t last_target;
#endif

static uint16_t Checksum(const char *data, uint8_t length)
{
  uint16_t crc=0xFFFFU;
  while (length--) {
    uint8_t bit;
    crc^=(uint16_t)(uint8_t)*data++ << 8;
    for (bit=0;bit<8U;++bit)
      crc=(uint16_t)((crc << 1) ^ ((crc & 0x8000U) ? 0x1021U : 0U));
  }
  return crc;
}

void Workpiece_ProtocolReset(void) { reading=used=0U; }

static int HexDigit(char c)
{
  if (c>='0' && c<='9') return c-'0';
  if (c>='A' && c<='F') return c-'A'+10;
  return -1;
}

static int ReadTemperature(const char **cursor, char end, float *value)
{
  const char *p=*cursor;
  int32_t magnitude=0;
  int negative=*p=='-';
  if (negative) ++p;
  if (*p<'0' || *p>'9') return 0;
  do {
    magnitude=magnitude*10+(*p++-'0');
    if (magnitude>999900) return 0;
  } while (*p>='0' && *p<='9');
  if (*p!=end) return 0;
  *cursor=p+(end!=0);
  *value=(negative ? -magnitude : magnitude)*0.01f;
  return 1;
}

static void ReceiveFrame(uint32_t now)
{
  uint8_t i,body;
  uint16_t crc=0U;
  float mean,high,low;
  const char *cursor=input+2;
  if (used<12U || input[0]!='T' || input[1]!=',') return;
  body=used-5U;
  if (input[body]!='*') return;
  for (i=body+1U;i<used;++i) {
    int digit=HexDigit(input[i]);
    if (digit<0) return;
    crc=(uint16_t)((crc<<4)|(unsigned)digit);
  }
  if (crc!=Checksum(input,body)) return;
  input[body]='\0';
  if (ReadTemperature(&cursor,',',&mean) && ReadTemperature(&cursor,',',&high) &&
      ReadTemperature(&cursor,'\0',&low)) Workpiece_SubmitRegion(mean,high,low,now);
}

void Workpiece_ProtocolByte(uint8_t byte, uint32_t now)
{
  if (byte=='$') { reading=1U; used=0U; }
  else if (reading) {
    if (byte=='\n') { ReceiveFrame(now); reading=0U; }
    else if (byte>=32U && byte<=126U && used<sizeof(input)) input[used++]=(char)byte;
    else if (byte!='\r') reading=0U;
  }
}

static int Publish(char frame[FRAME_SIZE], int len)
{
  int suffix;
  if (len<=1 || len>(int)FRAME_SIZE-7) return 0;
  suffix=snprintf(frame+len,FRAME_SIZE-(unsigned)len,"*%04X\n",
                  (unsigned)Checksum(frame+1,(uint8_t)(len-1)));
  return suffix==6 && Workpiece_Transmit((const uint8_t *)frame,(uint16_t)(len+suffix));
}

void Vision_Task(uint32_t now,uint32_t run_id,uint32_t start_tick,uint8_t recording,uint32_t faults)
{
  char frame[FRAME_SIZE];
  int len;
  uint32_t revision=Program_Revision();
  const HeatProgram *p=Program_Get();
#if IH_TEMPERATURE_OUTER_LOOP
  ThermalPhase thermal_phase=ThermalLoop_Phase();
  int32_t target=ThermalLoop_TargetC();
#endif
  if (!status_sent || last_run!=run_id || last_recording!=recording || last_faults!=faults ||
#if IH_TEMPERATURE_OUTER_LOOP
      last_thermal_phase!=thermal_phase || last_target!=target ||
#endif
      now-status_tick>=200U) {
#if IH_TEMPERATURE_OUTER_LOOP
    len=snprintf(frame,sizeof(frame),"$S,%lu,%u,%lu,%lu,%lX,%lu,%ld,%u",
                 (unsigned long)run_id,(unsigned)recording,(unsigned long)start_tick,
                 (unsigned long)now,(unsigned long)faults,(unsigned long)revision,(long)target,(unsigned)thermal_phase);
#else
    len=snprintf(frame,sizeof(frame),"$S,%lu,%u,%lu,%lu,%lX,%lu",
                 (unsigned long)run_id,(unsigned)recording,(unsigned long)start_tick,
                 (unsigned long)now,(unsigned long)faults,(unsigned long)revision);
#endif
    if (Publish(frame,len)) {
      status_sent=1U; status_tick=now; last_run=run_id; last_recording=recording; last_faults=faults;
#if IH_TEMPERATURE_OUTER_LOOP
      last_thermal_phase=thermal_phase; last_target=target;
#endif
    }
    return;
  }
  if (revision!=plan_revision) { plan_revision=revision; next_stage=0U; }
  else if (next_stage>=(unsigned)p->count && now-plan_tick>=1000U) next_stage=0U;
  if (next_stage<(unsigned)p->count) {
    len=snprintf(frame,sizeof(frame),"$P,%lu,%u,%ld,%ld,%ld",
                 (unsigned long)revision,(unsigned)next_stage,(long)p->count,
                 (long)p->target_c[next_stage],(long)p->hold_s[next_stage]);
    if (Publish(frame,len)) { ++next_stage; plan_tick=now; }
  }
}
#else
void Vision_Task(uint32_t now,uint32_t run_id,uint32_t start_tick,uint8_t recording,uint32_t faults)
{ (void)now; (void)run_id; (void)start_tick; (void)recording; (void)faults; }
#endif
