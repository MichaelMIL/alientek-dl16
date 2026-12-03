##
## Example custom decoder for the ATK DL16 Plus tools (see docs/custom-decoders.md).
## SPDX-License-Identifier: MIT
##

'''
Stacks on the UART decoder and joins the received bytes into text lines (ended by
CR and/or LF, or by a pause), e.g. log output or AT commands. Bytes outside printable ASCII are
shown as \\xNN.
'''

from .pd import Decoder
