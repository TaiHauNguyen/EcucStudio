"""The Vector DBC converter (LegacyDb2SystemDescrConverter.exe, "VLC"): DaVinci runs it to import a DBC file.

The ETH database takes its signals, PDUs and data types from the converter's output, so that they are the same as
when the DBC files are imported (names, compu methods, data constraints, units, init values, transfer properties,
PDU timing, signal timeouts, OEM rules of the converter).

Where it is: ``<SIP>/Core/Misc/LegacyDb2SystemDescrConverter/Application/LegacyDb2SystemDescrConverter.exe``. It is
found from (1) the path in the network file, (2) the environment variable ECUCSTUDIO_DBC_CONVERTER, (3) the setting
"dbc_converter", (4) the folders above DVCfgCmd.exe (setting "dvcfgcmd"). The output is cached per set of DBC files
(content hash) in %LOCALAPPDATA%/EcucStudio/vlc.
"""
from __future__ import annotations

import hashlib
import os
import subprocess

EXE = "LegacyDb2SystemDescrConverter.exe"
_REL = os.path.join("Misc", "LegacyDb2SystemDescrConverter", "Application", EXE)
RELEASE = "00049"           # newest AUTOSAR release the converter of DaVinci 5.24 writes; elements are copied


def _settings():
    try:
        from ...settings import Settings
        return Settings()
    except Exception:       # pragma: no cover - settings file unreadable
        return {}


def find(configured: str = "") -> str:
    """Path of the converter ('' = not found)."""
    cands = [configured, os.environ.get("ECUCSTUDIO_DBC_CONVERTER", "")]
    s = _settings()
    cands.append(s.get("dbc_converter") or "")
    dv = s.get("dvcfgcmd") or ""
    if dv:
        d = os.path.dirname(os.path.abspath(dv))
        for _ in range(5):
            cands.append(os.path.join(d, _REL))
            d = os.path.dirname(d)
    for c in cands:
        if c and os.path.isdir(c):
            c = os.path.join(c, EXE)
        if c and os.path.isfile(c):
            return os.path.abspath(c)
    return ""


def cache_dir() -> str:
    root = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return os.path.join(root, "EcucStudio", "vlc")


def ecu_output(out: str, ecu: str) -> str:
    """The ECU extract of ECU *ecu* next to output *out* of convert(..., extracts=True) (<output>_<ECU>.arxml: the part
    DaVinci loads for that ECU instance), else *out*."""
    p = os.path.splitext(out)[0] + f"_{ecu}.arxml"
    return p if ecu and os.path.isfile(p) else out


def _key(exe: str, dbcs: list[str], extracts: bool = False) -> str:
    h = hashlib.sha1()
    if extracts:
        h.update(b"-e")
    h.update(os.path.abspath(exe).lower().encode())
    h.update(str(os.path.getsize(exe)).encode())
    for p in dbcs:
        h.update(os.path.abspath(p).lower().encode())
        with open(p, "rb") as fh:
            h.update(hashlib.sha1(fh.read()).digest())
    h.update(RELEASE.encode())
    return h.hexdigest()[:16]


def convert(dbcs: list[str], exe: str, log=None, extracts: bool = False) -> tuple[str, list[str]]:
    """Run the converter on all *dbcs* together (as DaVinci does). Returns (output .arxml, warning / error lines).
    A cached result of the same DBC files is reused. *extracts*: also write the ECU extracts (option -e, as DaVinci
    runs it), see ecu_output(). *dbcs* may end with a .vsde file.

    The converter's checks of the DBC content ("[error] ECU X without CAN NM is receiving N NM messages", "ECU X is
    sending 2 NM messages", ...) are errors in its log, but it still writes the whole output (exit code 0), as in a
    DaVinci DBC import: they are returned with the warnings. Only no output at all is a failure."""
    if not exe or not os.path.isfile(exe):
        raise RuntimeError("The Vector DBC converter (LegacyDb2SystemDescrConverter.exe) was not found. Set its path "
                           "in the network file (Converter) or set DVCfgCmd.exe in EcucStudio's project settings: the "
                           "converter is in <SIP>/Core/Misc/LegacyDb2SystemDescrConverter/Application.")
    missing = [p for p in dbcs if not os.path.isfile(p)]
    if missing:
        raise RuntimeError("DBC file not found: " + ", ".join(missing))
    out_dir = os.path.join(cache_dir(), _key(exe, dbcs, extracts))
    done = os.path.join(out_dir, "done.txt")
    if os.path.isfile(done):
        with open(done, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
        if lines and os.path.isfile(lines[0]):
            return lines[0], lines[1:]
    os.makedirs(out_dir, exist_ok=True)
    for f in os.listdir(out_dir):
        if f.lower().endswith(".arxml"):
            os.remove(os.path.join(out_dir, f))
    cmd = [exe, "-r", RELEASE] + (["-e"] if extracts else []) + ["-o", out_dir] + [os.path.abspath(p) for p in dbcs]
    if log:
        log(f"Vector DBC converter: {len(dbcs)} DBC file(s) ...")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    r = subprocess.run(cmd, cwd=os.path.dirname(exe), capture_output=True, text=True, errors="replace",
                       timeout=600, creationflags=flags)
    text = (r.stdout or "") + (r.stderr or "")
    notes = _messages(text)
    outs = sorted(os.path.join(out_dir, f) for f in os.listdir(out_dir) if f.lower().endswith(".arxml"))
    errors = [n for n in notes if n.startswith("[error]")]
    if not outs:
        raise RuntimeError("The Vector DBC converter failed:\n" + "\n".join(errors or notes[-15:] or [text[-1500:]]))
    with open(done, "w", encoding="utf-8") as fh:
        fh.write("\n".join([outs[0]] + notes) + "\n")
    return outs[0], notes


def _messages(text: str) -> list[str]:
    """[warning] / [error] lines of the converter, each with its '==>' explanation."""
    out = []
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("[warning]") or s.startswith("[error]"):
            out.append(s)
        elif s.startswith("==>") and out:
            out[-1] += " " + s
    return out
