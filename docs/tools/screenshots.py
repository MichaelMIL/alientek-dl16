"""
screenshots.py — regenerate the web-app screenshots in docs/images/.

Needs a running server with captures in memory (live, or a loaded recording):

    python3 -m webapp --port 8090 --no-connect &        # or with the analyzer attached
    python3 docs/tools/screenshots.py --url http://127.0.0.1:8090 [--recording NAME]

Drives headless Google Chrome over the DevTools protocol (needs aiohttp, already a
dependency of the server). Each shot starts from a clean localStorage.
"""
import argparse, asyncio, base64, json, os, shutil, subprocess, tempfile, time, urllib.request

import aiohttp

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
OUT = os.path.join(ROOT, "docs", "images")

# JS helpers injected into the page
HELPERS = r"""
window.__sleep = (ms) => new Promise(r => setTimeout(r, ms));
window.__mouse = (type, x, y, opts={}) => {
  const c = document.querySelector('#wave'), b = c.getBoundingClientRect();
  const t = type === 'mouseup' ? window : c;
  t.dispatchEvent(new MouseEvent(type, {clientX: b.left + x, clientY: b.top + y, bubbles: true, button: 0, ...opts}));
};
window.__click = async (x, y, opts={}) => { __mouse('mousedown', x, y, opts); __mouse('mouseup', x, y, opts); await __sleep(80); };
window.__fill = async () => { document.querySelector('#conReplay').click(); await __sleep(1500); };
"""

SHOTS = [
    # name, url hash, js to run after load, extra wait (s)
    ("webapp_overview.png", "", "await __fill(); document.querySelector('#chActive').click();"
                                 "await __sleep(300); document.querySelector('#chAll').click();", 1.0),
    ("webapp_uart_zoom.png", "act", "await __fill();", 1.0),
    ("webapp_measure.png", "act", "await __fill(); await __sleep(400);"
                                  "await __click(330, 77); await __click(1065, 77, {shiftKey:true});"
                                  "await __sleep(200); __mouse('mousemove', 700, 77); await __sleep(700);"
                                  "__mouse('mousemove', 701, 77);", 0.8),
    ("webapp_light.png", "act&theme=light", "await __fill();", 1.0),
    ("webapp_annotations.png", "act", "document.querySelector('.tab[data-tab=ann]').click();", 0.8),
    ("webapp_decoder_dialog.png", "", "document.querySelector('#decList .dec').click();", 0.6),
    ("webapp_add_decoder.png", "", "document.querySelector('#decAdd').click(); await __sleep(100);"
                                   "const t=document.querySelector('#decType'); t.value='i2c'; t.dispatchEvent(new Event('change'));", 0.6),
    ("webapp_settings.png", "", "document.querySelector('#btnSettings').click();", 0.6),
    ("webapp_settings_run.png", "", "document.querySelector('#btnSettings').click(); await __sleep(200); setPane('run');", 0.6),
    ("webapp_export_menu.png", "", "document.querySelector('#btnExport').click();", 0.5),
    ("webapp_recordings.png", "", "document.querySelector('#btnRecordings').click();", 1.0),
    ("webapp_search.png", "act", "const s=document.querySelector('#search'); s.value='world';"
                                 "s.dispatchEvent(new Event('input'));", 1.0),
    ("webapp_find.png", "act", "await __fill(); const m=document.querySelector('#searchMode'); m.value='wave'; m.onchange();"
                               "const s=document.querySelector('#search'); s.value='CH02=F';"
                               "s.dispatchEvent(new Event('input')); await __sleep(700);"
                               "document.querySelector('#zoomAct').click();", 1.0),
    ("webapp_sigrok.png", "", "UI.decoders.forEach((d) => d.enabled = false);"
                              "UI.decoders.push({id: 'sg', type: 'sigrok', name: 'EEPROM', enabled: true,"
                              " ids: {0: 'i2c', 1: 'eeprom24xx'}, ch: {scl: 7, sda: 6}, options: {}});"
                              "decodersChanged(); $('#follow').checked = false; selectCapture(S.caps.at(-1).id, false);"
                              "await __sleep(1500); UI.hidden.fill(true); UI.hidden[6] = UI.hidden[7] = false;"
                              "renderChannels(); relayout(); setView(4995000, 5070000);", 1.5,
     "data/vendor_samples/eeprom_24c02_i2c.atkdl"),
    ("webapp_autodetect.png", "", "$('#follow').checked = false; selectCapture(S.caps.at(-1).id, false); await __sleep(800);"
                                  "document.querySelector('#chActive').click(); await __sleep(200);"
                                  "document.querySelector('#decDetect').click(); await __sleep(3000);"
                                  "for (const d of document.querySelectorAll('#detOut details')) { d.open = true; break; }", 1.0,
     "data/vendor_samples/eeprom_24c02_i2c.atkdl"),
    ("webapp_autodetect_decoder.png", "", "UI.decoders.forEach((d) => d.enabled = false);"
                                          "UI.decoders.push({id: 'au', type: 'auto', name: 'Auto', enabled: true, ch: {}, channels: [0]});"
                                          "decodersChanged(); $('#follow').checked = false; selectCapture(S.caps.at(-1).id, false);"
                                          "await __sleep(2000); document.querySelector('#chActive').click(); await __sleep(300);"
                                          "openDecoder(UI.decoders.find((d) => d.type === 'auto')); await __sleep(2500);", 1.0,
     "data/vendor_samples/uart_tx_115200.atkdl"),
    ("webapp_library.png", "", "document.querySelector('#decAdd').click(); await __sleep(150);"
                               "const t=document.querySelector('#decType'); t.value='sigrok'; t.dispatchEvent(new Event('change'));"
                               "await __sleep(1500); const s=document.querySelector('.libsearch'); s.value='eeprom';"
                               "s.dispatchEvent(new Event('input')); await __sleep(200); const l=document.querySelector('.liblist');"
                               "l.value='eeprom24xx'; l.dispatchEvent(new Event('change')); await __sleep(600);"
                               "document.querySelector(\"[data-path='ch.scl']\").value='7';"
                               "document.querySelector(\"[data-path='ch.sda']\").value='6';", 0.8,
     "data/vendor_samples/eeprom_24c02_i2c.atkdl"),
    ("webapp_trigger.png", "act", "await fetch('/api/settings', {method: 'POST', headers: {'Content-Type': 'application/json'},"
                                  " body: JSON.stringify({trigger: {'1': 'F'}})}); await __sleep(800);", 1.0),
    ("webapp_pwm.png", "", "const J = {'Content-Type': 'application/json'};"
                           "await fetch('/api/settings', {method: 'POST', headers: J, body: JSON.stringify({trigger: {}})});"
                           "await fetch('/api/pwm', {method: 'POST', headers: J, body: JSON.stringify({channel: 0, freq: 1000, duty: 25})});"
                           "await __sleep(1200); await fetch('/api/capture', {method: 'POST'}); await __sleep(3000);"
                           "setView(0, 100000); await __sleep(700); __mouse('mousemove', 760, 131); await __sleep(700);"
                           "__mouse('mousemove', 761, 131);", 1.0),
    ("webapp_gapless.png", "", "const H = {'Content-Type': 'application/json'};"
                               "const set = (b) => fetch('/api/settings', {method: 'POST', headers: H, body: JSON.stringify(b)});"
                               "await set({gapless: true, trigger: {}}); await __sleep(500);"
                               "await fetch('/api/start', {method: 'POST'}); await __sleep(4200);"
                               "await fetch('/api/stop', {method: 'POST'}); await __sleep(1500);"
                               "await set({gapless: false}); await __sleep(300);"
                               "document.querySelector('#chActive').click(); setView(0, S.n);", 1.0),
    ("webapp_rle.png", "", "const H = {'Content-Type': 'application/json'};"
                           "const set = (b) => fetch('/api/settings', {method: 'POST', headers: H, body: JSON.stringify(b)});"
                           "await set({rle: true, depth: 400000000, trigger: {}}); await __sleep(500);"
                           "await fetch('/api/capture', {method: 'POST'}); await __sleep(25000);"
                           "setView(0, S.n); await __fill();"
                           "setTimeout(() => set({rle: false, depth: 10000000}), 1500);", 1.0),   # restore after the shot
]


async def run(url, only):
    prof = tempfile.mkdtemp(prefix="atk-shots-")
    port = 9334
    chrome = subprocess.Popen(
        ["google-chrome", "--headless=new", "--disable-gpu", "--no-first-run", "--hide-scrollbars",
         f"--user-data-dir={prof}", "--window-size=1600,1000", f"--remote-debugging-port={port}", "about:blank"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(60):
            try:
                tabs = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json"))
                break
            except Exception:
                await asyncio.sleep(0.2)
        ws_url = [t for t in tabs if t["type"] == "page"][0]["webSocketDebuggerUrl"]
        async with aiohttp.ClientSession() as s, s.ws_connect(ws_url, max_msg_size=0) as ws:
            n = 0

            async def cmd(method, **params):
                nonlocal n
                n += 1
                my = n
                await ws.send_json({"id": my, "method": method, "params": params})
                while True:
                    m = await ws.receive_json()
                    if m.get("id") == my:
                        if "error" in m:
                            raise RuntimeError(m["error"])
                        return m.get("result", {})

            await cmd("Emulation.setDeviceMetricsOverride", width=1600, height=1000, deviceScaleFactor=1, mobile=False)
            for name, h, js, wait, *pre in SHOTS:
                if only and name not in only:
                    continue
                if pre:                                  # open a vendor .atkdl file first
                    with open(os.path.join(ROOT, pre[0]), "rb") as f:
                        urllib.request.urlopen(urllib.request.Request(
                            f"{url}/api/import?name={os.path.basename(pre[0])}", data=f.read(), method="POST"))
                await cmd("Page.navigate", url=url + "/")
                await asyncio.sleep(0.8)
                await cmd("Runtime.evaluate", expression="localStorage.clear()")
                await cmd("Page.navigate", url=f"{url}/?r={time.time()}#{h}")
                await asyncio.sleep(2.0)
                code = f"(async () => {{ {HELPERS} {js} return 'ok'; }})()"
                r = await cmd("Runtime.evaluate", expression=code, awaitPromise=True)
                if r.get("exceptionDetails"):
                    print("  JS error in", name, r["exceptionDetails"].get("text"))
                await asyncio.sleep(wait)
                shot = await cmd("Page.captureScreenshot", format="png")
                with open(os.path.join(OUT, name), "wb") as f:
                    f.write(base64.b64decode(shot["data"]))
                print("wrote", name)
    finally:
        chrome.kill()
        shutil.rmtree(prof, ignore_errors=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8090")
    ap.add_argument("--recording", help="load this recording first (name under data/recordings/)")
    ap.add_argument("only", nargs="*", help="only these shot file names")
    a = ap.parse_args()
    if a.recording:
        req = urllib.request.Request(a.url + "/api/recordings/load", json.dumps({"name": a.recording}).encode(),
                                     {"Content-Type": "application/json"})
        print(json.load(urllib.request.urlopen(req)))
    asyncio.run(run(a.url.rstrip("/"), set(a.only)))


if __name__ == "__main__":
    main()
