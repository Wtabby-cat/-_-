/* Reuse the board/HAL fixture. Its zero-compensation regression runs separately. */
#define main uncompensated_regression_main
#include "test_measurement.c"
#undef main

static void check_delayed_wave(float frequency,float true_phase)
{
  uint32_t j;
  Measurement m;
  float k=IH_ADC_VREF_V/4095.0f;
  float omega=6.28318530718f*frequency/IH_ADC_REGULAR_SAMPLE_HZ;
  float delay=IH_ADC_REGULAR_SAMPLE_HZ*(float)IH_SAMPLE_REL_DELAY_NS*1.0e-9f;
  double sum_i=0,sum_v=0,product=0,n=0;
  double raw_i=0,raw_v=0,raw_product=0;
  float correction=frequency*360.0e-9f*(float)IH_SAMPLE_REL_DELAY_NS;
  float expected_raw_phase=true_phase-correction;
  if (expected_raw_phase<-180.0f) expected_raw_phase+=360.0f;
  /* No old delay line / accumulated statistics from another synthetic run. */
  Measurement_Task(); aligned_seen=0; aligned_count=0;
  phase_capture=1; callback_epoch=injection_epoch; callback_injected_busy=bus_pending=0;
  Measurement_SetFrequency((uint32_t)(frequency/10.0f+0.5f));
  for(j=0;j<256;++j) {
    float theta=omega*(float)j+0.73f;
    float v=450*sinf(theta+true_phase*0.01745329252f-omega*delay);
    float aligned=240*sinf(theta-omega*delay);
    int ri=(int)lroundf(1800+240*sinf(theta));
    int rv=(int)lroundf(2200+v);
    dma_buffer[j]=(uint32_t)ri|((uint32_t)rv<<16);
    raw_i+=ri;raw_v+=rv;raw_product+=(double)ri*rv;
    if(j>DELAY_WHOLE) {
      double w=0.5*(1-cos(6.283185307179586*(double)j/255.0));
      sum_i+=w*aligned;sum_v+=w*v;product+=w*(double)aligned*v;n+=w;
    }
  }
  HAL_ADC_ConvHalfCpltCallback(&hadc1);HAL_ADC_ConvCpltCallback(&hadc1);
  ++tick;Measurement_Task();Measurement_Get(&m);
  {
    float expected=(float)(product/n-sum_i*sum_v/n/n)*k*k/IH_CURRENT_SCALE/IH_RESONANT_SCALE;
    float raw_expected=(float)(raw_product/256-raw_i*raw_v/(256.0*256.0))*k*k/IH_CURRENT_SCALE/IH_RESONANT_SCALE;
    float expected_fundamental=0.5f*240*450*cosf(true_phase*0.01745329252f)*k*k/IH_CURRENT_SCALE/IH_RESONANT_SCALE;
    assert(m.power_valid && m.phase_valid && m.compensated_power_valid);
    /* Linear fractional interpolation attenuates a 40 kHz sine by <0.21%.
     * Bound against full-scale sinusoidal power, including ADC rounding. */
    assert(fabsf(m.compensated_power_w-expected)<0.003f*(0.5f*240*450*k*k/IH_CURRENT_SCALE/IH_RESONANT_SCALE)+0.20f);
    assert(fabsf(m.active_power_w-raw_expected)<0.02f);
    /* Quantizing the two analogue waves permits 0.2% full-scale fit error. */
    assert(fabsf(dbg_fundamental_power_w-expected_fundamental)<0.002f*(0.5f*240*450*k*k/IH_CURRENT_SCALE/IH_RESONANT_SCALE));
    assert(fabsf(m.compensated_phase_deg-true_phase)<0.12f);
    assert(fabsf(dbg_phase_compensation_deg-correction)<0.001f);
    assert(fabsf(m.phase_deg-expected_raw_phase)<0.12f);
    assert(dbg_power_w==m.active_power_w);
  }
}

int main(void)
{
  ADC_TypeDef regs1={0},regs2={0};
  static const float frequencies[]={15000,25000,30000,40000};
  static const float phases[]={-25,10,50,90,150,170,-170};
  Measurement m;
  uint32_t f,p,sequence,sample_tick;
  hadc1.Instance=&regs1;hadc2.Instance=&regs2;
  assert(IH_SAMPLE_REL_DELAY_NS==2400U);
  for(f=0;f<4;++f) for(p=0;p<7;++p) check_delayed_wave(frequencies[f],phases[p]);
  /* Signed negative output survives compensation; it is not clamped to zero. */
  assert(dbg_power_compensated_w<0);
  check_delayed_wave(25000,50);
  Measurement_Get(&m);sequence=m.power_sequence;sample_tick=m.compensated_power_tick;
  /* Injected pauses invalidate the time grid. No corrected samples may span
   * the gap, and repeatedly publishing raw data must not refresh its age. */
  bus_pending=1; regs1.ISR=regs2.ISR=0;
  HAL_ADC_ConvHalfCpltCallback(&hadc1);++tick;Measurement_Task();Measurement_Get(&m);
  assert(m.power_sequence==sequence+1 && m.compensated_power_tick==sample_tick);
  ++injection_epoch;
  regs1.ISR=regs2.ISR=ADC_FLAG_JEOS;
  HAL_ADC_ConvCpltCallback(&hadc1);++tick;Measurement_Task();Measurement_Get(&m);
  assert(m.power_sequence==sequence+2 && m.compensated_power_tick==sample_tick);
  bus_pending=0;
  HAL_ADC_ConvHalfCpltCallback(&hadc1);HAL_ADC_ConvCpltCallback(&hadc1);
  tick+=6;Measurement_Task();
  HAL_ADC_ConvHalfCpltCallback(&hadc1);HAL_ADC_ConvCpltCallback(&hadc1);
  tick+=6;Measurement_Task();Measurement_Get(&m);
  assert(m.power_sequence==sequence+4 && m.compensated_power_valid && m.compensated_power_tick>sample_tick);
  bus_pending=1;regs1.ISR=regs2.ISR=0;
  tick+=IH_POWER_STALE_MS;
  HAL_ADC_ConvCpltCallback(&hadc1);Measurement_Task();Measurement_Get(&m);
  assert(m.adc_valid && m.power_valid && !m.compensated_power_valid);
  bus_pending=0;regs1.ISR=regs2.ISR=ADC_FLAG_JEOS;
  check_delayed_wave(25000,50);
  dma_buffer[50]=0U;
  HAL_ADC_ConvHalfCpltCallback(&hadc1);HAL_ADC_ConvCpltCallback(&hadc1);
  ++tick;Measurement_Task();Measurement_Get(&m);
  assert(m.adc_clipped && !m.power_valid && !m.compensated_power_valid && m.current_peak_a>80.0f);
  assert(dbg_phase_reject==PHASE_WINDOW_CLIPPED && !aligned_seen);
  puts("PASS: 2.4 us waveform alignment and phase/fundamental rotation at 15-40 kHz; signed W, raw comparison, injected gaps, freshness and raw peak protection");
  return 0;
}
