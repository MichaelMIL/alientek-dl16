##
## Example custom decoder for the ATK DL16 Plus tools (see docs/custom-decoders.md).
## SPDX-License-Identifier: MIT
##

'''
Measures every pulse on one line: the width of each high and low phase and, for each
period (rising edge to rising edge), frequency and duty cycle. Pulses longer than
"max_us" are shown as idle. Stacked decoders get ['PULSE', level, width_s] items.
'''

from .pd import Decoder
