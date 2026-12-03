##
## Example custom decoder for the ATK DL16 Plus tools (see docs/custom-decoders.md).
## SPDX-License-Identifier: MIT
##

import sigrokdecode as srd


class Decoder(srd.Decoder):
    api_version = 3
    id = 'text_lines'
    name = 'Text lines'
    longname = 'Text lines over UART'
    desc = 'Joins UART bytes into lines of text.'
    license = 'mit'
    inputs = ['uart']
    outputs = []
    tags = ['Util']
    options = (
        {'id': 'max_len', 'desc': 'Break lines longer than', 'default': 120},
        {'id': 'gap_ms', 'desc': 'A pause this long also ends a line (ms)', 'default': 2.0},
    )
    annotations = (
        ('rx-line', 'RX line'),
        ('tx-line', 'TX line'),
    )
    annotation_rows = (
        ('rx', 'RX lines', (0,)),
        ('tx', 'TX lines', (1,)),
    )

    def __init__(self):
        self.text = [[], []]
        self.ss = [None, None]
        self.last = [None, None]
        self.samplerate = None

    def metadata(self, key, value):
        if key == srd.SRD_CONF_SAMPLERATE:
            self.samplerate = value

    def start(self):
        self.out_ann = self.register(srd.OUTPUT_ANN)

    def flush(self, rxtx, es):
        if self.text[rxtx]:
            line = ''.join(self.text[rxtx])
            self.put(self.ss[rxtx], es, self.out_ann, [rxtx, [line, line[:16]]])
        self.text[rxtx], self.ss[rxtx] = [], None

    def decode(self, ss, es, data):
        ptype, rxtx, pdata = data
        if ptype != 'DATA':
            return
        value = pdata[0]
        last, self.last[rxtx] = self.last[rxtx], es
        if last is not None and self.samplerate and ss - last > self.options['gap_ms'] * 1e-3 * self.samplerate:
            self.flush(rxtx, last)                   # a pause ends the line too
        if value in (10, 13):                        # CR / LF end the line
            self.flush(rxtx, es)
            return
        if self.ss[rxtx] is None:
            self.ss[rxtx] = ss
        self.text[rxtx].append(chr(value) if 32 <= value < 127 else '\\x%02X' % value)
        if len(self.text[rxtx]) >= self.options['max_len']:
            self.flush(rxtx, es)
