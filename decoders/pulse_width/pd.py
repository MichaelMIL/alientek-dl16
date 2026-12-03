##
## Example custom decoder for the ATK DL16 Plus tools (see docs/custom-decoders.md).
## SPDX-License-Identifier: MIT
##

import sigrokdecode as srd


def fmt_time(s):
    for d, u in ((1, 's'), (1e-3, 'ms'), (1e-6, 'µs')):
        if s >= d:
            return '%.3g %s' % (s / d, u)
    return '%.3g ns' % (s * 1e9)


class Decoder(srd.Decoder):
    api_version = 3
    id = 'pulse_width'
    name = 'Pulse width'
    longname = 'Pulse width and period'
    desc = 'Width of every high/low pulse, period, frequency and duty cycle.'
    license = 'mit'
    inputs = ['logic']
    outputs = ['pulse_width']
    tags = ['Util']
    channels = (
        {'id': 'data', 'name': 'Data', 'desc': 'The line to measure'},
    )
    options = (
        {'id': 'max_us', 'desc': 'Longer pulses are idle (µs)', 'default': 100000},
    )
    annotations = (
        ('high', 'High pulse'),
        ('low', 'Low pulse'),
        ('period', 'Period'),
        ('idle', 'Idle'),
    )
    annotation_rows = (
        ('pulses', 'Pulses', (0, 1, 3)),
        ('periods', 'Periods', (2,)),
    )

    def __init__(self):
        self.samplerate = None

    def metadata(self, key, value):
        if key == srd.SRD_CONF_SAMPLERATE:
            self.samplerate = value

    def start(self):
        self.out_ann = self.register(srd.OUTPUT_ANN)
        self.out_python = self.register(srd.OUTPUT_PYTHON)

    def decode(self):
        if not self.samplerate:
            raise Exception('Cannot decode without samplerate.')
        max_n = self.options['max_us'] * 1e-6 * self.samplerate
        (level,) = self.wait({0: 'e'})              # first edge: start of the first full pulse
        start, last_rise = self.samplenum, self.samplenum if level else None
        while True:
            (new,) = self.wait({0: 'e'})
            now, n = self.samplenum, self.samplenum - start
            width = n / self.samplerate
            old = 1 - new                            # the level that just ended
            if n > max_n:
                self.put(start, now, self.out_ann, [3, ['Idle %s' % fmt_time(width), 'Idle']])
            else:
                self.put(start, now, self.out_ann,
                         [0 if old else 1, ['%s %s' % ('High' if old else 'Low', fmt_time(width)),
                                            fmt_time(width)]])
                self.put(start, now, self.out_python, ['PULSE', old, width])
            if new:                                  # rising edge: a period ended
                if last_rise is not None and now - last_rise <= max_n:
                    per = (now - last_rise) / self.samplerate
                    high = (start - last_rise) / self.samplerate if old == 0 else 0
                    duty = 100.0 * high / per if per else 0
                    self.put(last_rise, now, self.out_ann,
                             [2, ['%.4g Hz, duty %.1f %%' % (1 / per, duty), '%.4g Hz' % (1 / per)]])
                last_rise = now
            start = now
