# Writing your own protocol decoder

The protocol library (web app: **Decoders → + add → Protocol library**, MCP:
`list_sigrok_decoders` / `sigrok_decode`, Python: `atk.sigrok`) runs decoders written for
**libsigrokdecode** — the format PulseView and ATK-Logic use. Your own go into the repo's
[`decoders/`](../decoders/) folder (or the folder in `$ATK_DECODERS`), which is searched first, so
a custom decoder can also replace an installed one of the same id.

Two working examples to copy from:

| Decoder | Kind | What it shows |
|---|---|---|
| [`decoders/pulse_width`](../decoders/pulse_width/pd.py) | base (reads a channel) | `wait()` for edges, `samplenum`, the sample rate, annotation rows, an output for stacked decoders |
| [`decoders/text_lines`](../decoders/text_lines/pd.py) | upper layer (stacks on UART) | `decode(ss, es, data)` on another decoder's output, options |

## 1. The folder

```
decoders/
  my_proto/
    __init__.py     # the description (docstring) and: from .pd import Decoder
    pd.py           # class Decoder(srd.Decoder)
```

The folder name doesn't matter; the decoder is known by its `id`.

## 2. A base decoder: reads channels

```python
import sigrokdecode as srd

class Decoder(srd.Decoder):
    api_version = 3
    id = 'my_proto'                 # unique; what sigrok_decode() and saved decoders use
    name = 'My proto'               # short name in lists and row names
    longname = 'My protocol'
    desc = 'One line shown in the protocol picker.'
    license = 'mit'
    inputs = ['logic']              # 'logic' = reads channels: a base protocol
    outputs = ['my_proto']          # what stacked decoders can take (may be empty)
    tags = ['Embedded/industrial']  # searched by the picker
    channels = (                    # required channels (the user assigns CH01-CH16)
        {'id': 'clk', 'name': 'CLK', 'desc': 'Clock'},
        {'id': 'data', 'name': 'DATA', 'desc': 'Data'},
    )
    optional_channels = ()
    options = (                     # shown as fields; the type follows the default
        {'id': 'bits', 'desc': 'Bits per word', 'default': 8},
        {'id': 'order', 'desc': 'Bit order', 'default': 'msb-first',
         'values': ('msb-first', 'lsb-first')},          # 'values' → a drop-down
    )
    annotations = (                 # (id, description); the index is the class
        ('bit', 'Bit'),
        ('word', 'Word'),
        ('warning', 'Warning'),     # ids containing "warn"/"err" are drawn as errors
    )
    annotation_rows = (             # rows in the waveform view
        ('bits', 'Bits', (0,)),
        ('words', 'Words', (1, 2)),
    )

    def __init__(self):
        self.samplerate = None

    def metadata(self, key, value):              # the capture's sample rate
        if key == srd.SRD_CONF_SAMPLERATE:
            self.samplerate = value

    def start(self):
        self.out_ann = self.register(srd.OUTPUT_ANN)
        self.out_python = self.register(srd.OUTPUT_PYTHON)

    def decode(self):
        word, n, ss = 0, 0, None
        while True:
            clk, data = self.wait({0: 'r'})      # channel 0 (clk) rising edge
            if ss is None:
                ss = self.samplenum
            word = (word << 1) | data
            n += 1
            self.put(self.samplenum, self.samplenum + 1, self.out_ann, [0, [str(data)]])
            if n == self.options['bits']:
                es = self.samplenum
                self.put(ss, es, self.out_ann, [1, ['Word 0x%02X' % word, '%02X' % word]])
                self.put(ss, es, self.out_python, ['WORD', word])
                word, n, ss = 0, 0, None
```

**`wait()` conditions** (channel index in `channels` + `optional_channels` order):

| condition | meaning |
|---|---|
| `{0: 'r'}` / `'f'` / `'e'` | rising / falling / any edge on channel 0 |
| `{1: 'h'}` / `'l'` | channel 1 is high / low |
| `{1: 's'}` | channel 1 is stable (no edge here) |
| `{0: 'r', 1: 'h'}` | all of them at the same sample |
| `[{0: 'r'}, {1: 'f'}]` | any of them; `self.matched` tells which (a tuple of booleans) |
| `{'skip': 100}` | 100 samples later |
| `{}` or no argument | the next sample (slow: use edges where you can) |

`wait()` returns the levels of all channels at that sample; `self.samplenum` is the sample index.
`self.has_channel(i)` tells whether an optional channel is assigned. When the capture ends,
`wait()` doesn't return: `decode()` simply stops.

**Annotations:** `self.put(start_sample, end_sample, self.out_ann, [class, [long, short, …]])` —
the viewer uses the longest text that fits.

## 3. An upper-layer decoder: stacks on another

```python
class Decoder(srd.Decoder):
    api_version = 3
    id = 'my_upper'
    inputs = ['uart']              # takes what the UART decoder outputs
    outputs = []
    ...
    def decode(self, ss, es, data):     # called for every item the lower decoder puts
        ptype, rxtx, pdata = data       # UART: ['DATA', 0/1, (value, bits)], 'STARTBIT', …
        if ptype == 'DATA':
            self.put(ss, es, self.out_ann, [0, ['0x%02X' % pdata[0]]])
```

What a lower decoder sends is documented at the top of its `pd.py` (e.g.
`/usr/share/libsigrokdecode/decoders/i2c/pd.py`: `['START', None]`, `['ADDRESS WRITE', 0x50]`,
`['DATA WRITE', 0x12]`, …). You don't need to name the lower layers anywhere: the picker and
`sigrok_decode(["my_upper"], …)` find the shortest chain (here: `uart → my_upper`), and you can
stack further layers on top of yours through `outputs`.

## 4. Load and test it

- **Web app:** Decoders → + add → Protocol library → **Custom** tab → **Reload** (after every
  change to the code).
- **MCP:** `list_sigrok_decoders(kind="custom", reload=True)`, then
  `sigrok_decode(["my_proto"], {"clk": 3, "data": 4})`.
- **Python:**

  ```python
  from atk import sigrok, atkdl
  sigrok.reload()                                     # after editing
  f = atkdl.read_atkdl("data/vendor_samples/uart_tx_115200.atkdl")
  for a in sigrok.decode(f.signals, f.rate, ["text_lines"], {"rx": 0}, {"baudrate": 115200}):
      print(a["s"], a["row"], a["text"])
  ```

A decoder that raises an exception keeps the annotations it made so far, plus an error
annotation with the exception (`decoder stopped: …`), as in libsigrokdecode. `print()` output is
dropped.

## 5. Let an AI write it (MCP)

The MCP server has three tools for this, so you can ask an assistant e.g. *"write a decoder for
the 3-wire protocol on CH05–CH07 of the last capture"*:

- `read_decoder_source("uart")` — the code of any installed decoder, as a model;
- `create_custom_decoder(decoder_id, pd_py, …, test_channels={…})` — checks the code (syntax,
  `class Decoder`, matching `id`), writes `decoders/<id>/`, reloads the library and runs it on a
  capture; a load error comes back with file and line, so the assistant can fix and retry
  (`overwrite=True`);
- `delete_custom_decoder(decoder_id)`.

This guide is also available to the assistant as the MCP resource `atk://docs/custom-decoders`.
The web app must run on the same machine (it reads the same `decoders/` folder).

## Notes

- `atk.sigrok` is a pure-Python stand-in for libsigrokdecode's `sigrokdecode` module (API 3).
  Decoders run at roughly 650 k edges per second; wait for edges, not for every sample.
- `import common.srdhelper` etc. work: the helpers of the installed decoder folders are merged.
- More references: the ~200 decoders in `/usr/share/libsigrokdecode/decoders` and
  `/opt/apps/atk-logic/decoders`, and the
  [sigrok protocol decoder HOWTO](https://sigrok.org/wiki/Protocol_decoder_HOWTO).
