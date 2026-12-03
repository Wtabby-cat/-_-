"""Compare reported DC input with archived firmware history; never control hardware.

This is a sensitivity calculation, not an output-power calibration. It assumes
the nominal ADC amplitude gains and a fundamental-dominated load. Input watts
bound output watts; unknown losses prevent identifying a unique channel delay.
"""
import argparse
import json
import math
from pathlib import Path
from statistics import mean


def corrected_power(point, delay_us):
    phase = math.radians(point['phase_deg'])
    correction = 2 * math.pi * point['frequency_hz'] * delay_us * 1e-6
    return point['power_w'] * math.cos(phase + correction) / math.cos(phase)


def analyze(history, references):
    result = []
    for reference in references:
        lo, hi = reference['history_seconds']
        rows = [p for p in history if lo <= p['second'] < hi
                and p['flags'] & 68 == 68]
        if not rows or any(not (0 < p['phase_deg'] < 90
                               and p['frequency_hz'] > 0 and p['power_w'] > 0)
                           for p in rows):
            raise ValueError('Need valid positive-lag, positive-power history')
        pin = reference['supply_voltage_v'] * reference['supply_current_a']
        if pin <= 0:
            raise ValueError('Input reference must be positive')
        power = lambda delay: mean(corrected_power(p, delay) for p in rows)
        # Stop at the first row reaching 90 degrees; this model's chosen
        # positive-power branch is monotonic over the entire search interval.
        left = 0.0
        right = min((90 - p['phase_deg']) / (360 * p['frequency_hz']) * 1e6
                    for p in rows)
        if power(0) <= pin:
            minimum_delay = 0.0
        elif power(right) > pin:
            minimum_delay = None
        else:
            for _ in range(60):
                middle = (left + right) / 2
                if power(middle) > pin:
                    left = middle
                else:
                    right = middle
            minimum_delay = (left + right) / 2
        result.append({
            **reference,
            'input_power_w': pin,
            'valid_history_rows': len(rows),
            'history_mean_feedback_w': power(0),
            'history_mean_frequency_hz': mean(p['frequency_hz'] for p in rows),
            'history_mean_phase_deg': mean(p['phase_deg'] for p in rows),
            'input_to_indicated_power_ratio': pin / reference['indicated_power_w'],
            'conditional_zero_loss_minimum_delay_us': minimum_delay,
            'hypothetical_delay_sweep': [
                {'relative_delay_us': delay,
                 'model_output_w': power(delay),
                 'input_minus_model_output_w': pin - power(delay)}
                for delay in (0, 1.6, 2.0, 2.3, 2.5, 3.0)],
        })
    return {
        'status': 'diagnostic_only_not_calibrated_output',
        'assumptions': [
            'User input readings are paired with stable stages of the last run; exact timestamps were not supplied.',
            'ADC voltage/current amplitude scales are assumed correct, not independently calibrated.',
            'Fundamental model: P_corrected=P_measured*cos(phi+2*pi*f*delay)/cos(phi).',
            'History stores watts to 1 W and phase to 0.1 deg; use stable-stage averages.',
            'The minimum delay sets output equal to input with zero loss; real losses need a larger delay under this model.',
            'Multiple delays and loss/gain combinations can satisfy the same input data. No delay is selected for firmware.',
        ],
        'references': result,
    }


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path,
                        help='Contains history.json and supply_references.json')
    args = parser.parse_args()
    report = analyze(json.loads((args.directory / 'history.json').read_text()),
                     json.loads((args.directory / 'supply_references.json').read_text()))
    (args.directory / 'reference_analysis.json').write_text(json.dumps(report, indent=2))
    for row in report['references']:
        minimum = row['conditional_zero_loss_minimum_delay_us']
        bound = f'>= {minimum:.3f} us' if minimum is not None else 'not identified in the positive-power branch'
        print(f"Display {row['indicated_power_w']:g} W: input {row['input_power_w']:.2f} W; "
              f"conditional delay {bound}")
