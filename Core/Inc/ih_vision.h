#ifndef IH_VISION_H
#define IH_VISION_H
#include <stdint.h>

/* Report the accepted HMI run and applied temperature plan on USART2.
 * The inbound protocol accepts temperature samples only. */
void Vision_Task(uint32_t now, uint32_t run_id, uint32_t start_tick,
                 uint8_t recording, uint32_t faults);
#endif
