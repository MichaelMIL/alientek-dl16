"""
build_release.py — build the release bundle for the OS it runs on (used by
.github/workflows/release.yml on Linux, Windows and macOS; works locally too):

    pip install -e . pyinstaller
    python3 packaging/build_release.py [--smoke]

dist/atk-dl16-<version>-<os>-<arch>/ holds the `atk` executable (atk web | mcp | record), the
docs, the example decoders and README-<os>.txt; it is packed into a .zip (Windows) or .tar.gz.
--smoke starts the bundled web app (no analyzer), checks it answers, opens a vendor sample and runs
a protocol-library decode through the worker process.
"""
import argparse, json, os, platform, shutil, subprocess, sys, tarfile, time, urllib.request, zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from atk import __version__                          # noqa: E402

# standard-library modules the protocol decoders import (they are loaded from source at run time,
# so PyInstaller can't see them): collected from libsigrokdecode's and ATK-Logic's decoder folders
DECODER_STDLIB = ["binascii", "calendar", "codecs", "collections", "ctypes", "ctypes.util", "dataclasses",
                  "decimal", "enum", "functools", "itertools", "json", "math", "operator", "os",
                  "platform", "re", "string", "struct", "subprocess", "sys", "time", "traceback", "typing",
                  "warnings", "zlib", "copy", "bisect", "fractions", "array", "abc", "textwrap", "datetime",
                  "random", "hashlib", "io"]


def target() -> tuple[str, str]:
    osname = {"Linux": "linux", "Windows": "windows", "Darwin": "macos"}[platform.system()]
    arch = platform.machine().lower()
    arch = {"amd64": "x64", "x86_64": "x64", "arm64": "arm64", "aarch64": "arm64"}.get(arch, arch)
    return osname, arch


def macos_libusb() -> str | None:
    """Homebrew's libusb, bundled so the macOS release needs nothing installed."""
    for p in ("/opt/homebrew/opt/libusb/lib/libusb-1.0.dylib", "/usr/local/opt/libusb/lib/libusb-1.0.dylib"):
        if os.path.isfile(p):
            return os.path.realpath(p)
    return None


def build() -> str:
    osname, arch = target()
    name = f"atk-dl16-{__version__}-{osname}-{arch}"
    work = os.path.join(ROOT, "build", "pyinstaller")
    dist = os.path.join(ROOT, "dist")
    cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onedir", "--console",
           "--name", "atk", "--distpath", os.path.join(dist, "_pyi"), "--workpath", work,
           "--specpath", work, "--paths", ROOT,
           "--collect-data", "webapp", "--collect-submodules", "atk", "--collect-submodules", "webapp",
           "--collect-submodules", "mcp_server", "--collect-submodules", "mcp.server",
           "--collect-submodules", "mcp.shared", "--copy-metadata", "mcp", "--collect-all", "usb1"]
    for m in DECODER_STDLIB:
        cmd += ["--hidden-import", m]
    if osname == "macos":
        lib = macos_libusb()
        if not lib:
            sys.exit("macOS: brew install libusb first (it is bundled into the release)")
        cmd += ["--add-binary", f"{lib}{os.pathsep}usb1"]
    cmd.append(os.path.join(ROOT, "atk", "cli.py"))
    print(" ".join(cmd), flush=True)
    subprocess.run(cmd, check=True, cwd=ROOT)

    out = os.path.join(dist, name)
    shutil.rmtree(out, ignore_errors=True)
    shutil.move(os.path.join(dist, "_pyi", "atk"), out)
    # next to the executable (atk.paths.ROOT in a bundle): docs, example decoders, data folders
    shutil.copytree(os.path.join(ROOT, "docs"), os.path.join(out, "docs"),
                    ignore=shutil.ignore_patterns("tools", "__pycache__"))
    shutil.copytree(os.path.join(ROOT, "decoders"), os.path.join(out, "decoders"),
                    ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(os.path.join(ROOT, "data", "vendor_samples"), os.path.join(out, "data", "vendor_samples"))
    os.makedirs(os.path.join(out, "data", "recordings"), exist_ok=True)
    for f in ("README.md", "LICENSE"):
        shutil.copy(os.path.join(ROOT, f), out)
    shutil.copy(os.path.join(ROOT, "packaging", f"README-{osname}.txt"), os.path.join(out, f"README-{osname}.txt"))
    return out


def smoke(out: str, port: int = 8099):
    exe = os.path.join(out, "atk.exe" if os.name == "nt" else "atk")
    v = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=120)
    print(v.stdout.strip(), v.stderr.strip()[-300:])
    assert __version__ in v.stdout, v
    assert subprocess.run([exe, "record", "--help"], capture_output=True, timeout=120).returncode == 0
    p = subprocess.Popen([exe, "web", "--no-connect", "--port", str(port)], stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT)
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(120):
            try:
                st = json.load(urllib.request.urlopen(base + "/api/status", timeout=2))
                break
            except Exception:                         # noqa: BLE001 — still starting
                if p.poll() is not None:
                    raise AssertionError("web app exited:\n" + p.stdout.read().decode(errors="replace"))
                time.sleep(0.5)
        else:
            raise AssertionError("web app did not answer")
        print("status:", st["state"], st.get("led"))
        assert urllib.request.urlopen(base + "/").status == 200
        sample = os.path.join(out, "data", "vendor_samples", "uart_tx_115200.atkdl")
        req = urllib.request.Request(base + "/api/import?name=uart.atkdl", open(sample, "rb").read(), method="POST")
        cap = json.load(urllib.request.urlopen(req))["id"]
        dec = [{"type": "uart", "name": "U", "ch": {"rx": 0}, "baud": 115200}]
        body = json.dumps({"decoders": dec}).encode()
        ann = json.load(urllib.request.urlopen(urllib.request.Request(
            f"{base}/api/captures/{cap}/decode", body, {"Content-Type": "application/json"})))["ann"]
        text = "".join(a["text"] for a in ann if len(a["text"]) == 1)
        print("decoded:", text[:40])
        assert "ALIENTEK" in text, text[:80]
        lib = json.load(urllib.request.urlopen(base + "/api/sigrok/decoders"))
        print("protocol library:", len(lib["decoders"]), "decoders")
        # a protocol-library decode runs in the worker process: libsigrokdecode's uart where the
        # runner has it, else the pulse_width example decoder that ships in every bundle
        ids = {d["id"] for d in lib["decoders"]}
        lib_dec = ({"type": "sigrok", "name": "L", "ids": ["uart"], "ch": {"rx": 0}, "options": {"baudrate": 115200}}
                   if "uart" in ids else
                   {"type": "sigrok", "name": "L", "ids": ["pulse_width"], "ch": {"data": 0}, "options": {}})
        assert lib_dec["ids"][0] in ids, sorted(ids)[:10]
        body = json.dumps({"decoders": [lib_dec]}).encode()
        ann = json.load(urllib.request.urlopen(urllib.request.Request(
            f"{base}/api/captures/{cap}/decode", body, {"Content-Type": "application/json"}), timeout=180))["ann"]
        print(f"library decode {lib_dec['ids'][0]} (worker process):", len(ann), "annotations")
        assert ann and not any(a["text"].startswith("error") for a in ann), ann[:3]
        print("smoke test passed")
    finally:
        p.terminate()
        try:
            p.wait(10)
        except subprocess.TimeoutExpired:
            p.kill()


def pack(out: str) -> str:
    base = os.path.basename(out)
    if os.name == "nt":
        arc = out + ".zip"
        with zipfile.ZipFile(arc, "w", zipfile.ZIP_DEFLATED) as z:
            for root, _, files in os.walk(out):
                for f in files:
                    full = os.path.join(root, f)
                    z.write(full, os.path.join(base, os.path.relpath(full, out)))
    else:
        arc = out + ".tar.gz"
        with tarfile.open(arc, "w:gz") as t:
            t.add(out, arcname=base)
    print("wrote", arc, f"{os.path.getsize(arc) / 1e6:.1f} MB")
    return arc


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--smoke", action="store_true", help="test the bundle before packing it")
    a = ap.parse_args()
    out = build()
    if a.smoke:
        smoke(out)
    pack(out)


if __name__ == "__main__":
    main()
