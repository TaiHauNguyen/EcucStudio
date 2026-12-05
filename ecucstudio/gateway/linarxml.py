"""Read the LIN clusters of an AUTOSAR system description (ARXML) as LIN databases (gateway/ldfread.LinDatabase).

Same use as an LDF file (gateway/lineth.py): the ECU is the LIN master of the cluster, its frames go to / come from
the HPC on Ethernet with the same signal layout. Read from the file:

* cluster: LIN-CLUSTER, its LIN-PHYSICAL-CHANNEL (baud rate, protocol version);
* nodes: the ECU-INSTANCEs whose LIN-COMMUNICATION-CONNECTOR is on the channel (COMM-CONNECTORS, or owning a port the
  channel's triggerings reference); the one whose controller is a LIN-MASTER is the master, the others slaves. An ECU
  extract (one ECU) has only the master's connector: the publisher of a frame it receives is then unknown;
* frames: LIN-FRAME-TRIGGERING (IDENTIFIER, FRAME-PORT directions: OUT = publisher, IN = receivers) -> its
  LIN-UNCONDITIONAL-FRAME (FRAME-LENGTH, PDU-TO-FRAME-MAPPINGS) -> I-SIGNAL-I-PDU -> I-SIGNAL-TO-I-PDU-MAPPINGs
  (START-POSITION, PACKING-BYTE-ORDER) -> I-SIGNAL (LENGTH, INIT-VALUE, SYSTEM-SIGNAL-REF); receivers of a signal: the
  IN ports of its I-SIGNAL-TRIGGERING, else those of its frame. A frame with id 0x3C / 0x3D or whose PDU is no
  I-SIGNAL-I-PDU (N-PDU, DCM-I-PDU: LIN TP) is diagnostic. LIN-EVENT-TRIGGERED-FRAME / LIN-SPORADIC-FRAME carry
  unconditional frames;
* periods: LIN-SCHEDULE-TABLEs (DELAY of every entry in seconds), as for the LDF file.

Names: a frame named <frame>_o<cluster> (the Vector converter's LDF import) is <frame>, a signal named
<signal>_o<frame> or <signal>_o<frame>_o<cluster> is <signal>; else the short names. Every signal keeps the path of
its SYSTEM-SIGNAL: the Ethernet copy references it (the ARXML is an input file of the ECU's DaVinci project).
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass

from ..arxml import local, q
from .ldfread import LinDatabase, LinFrame, LinSignal, _periods

DIAG_IDS = (0x3C, 0x3D)
EXTENSIONS = (".arxml",)


def is_arxml(path: str) -> bool:
    return os.path.splitext(path or "")[1].lower() in EXTENSIONS


@dataclass
class Cluster:
    path: str                       # LIN-CLUSTER
    name: str                       # proposed bus name
    master: str                     # ECU-INSTANCE of the master ('' = none in the file)
    frames: int                     # unconditional frames (not diagnostic)


_CACHE: dict = {}                   # (file, mtime, size) -> (element paths, {cluster path: LinDatabase})


def _read(path: str):
    p = os.path.abspath(path)
    st = os.stat(p)
    key = (os.path.normcase(p), st.st_mtime, st.st_size)
    hit = _CACHE.get(key)
    if hit is None:
        from .base import Base
        try:
            b = Base(p)
        except OSError:
            raise
        except Exception as exc:  # noqa: BLE001 - lxml: a syntax error is no ValueError
            raise ValueError(f"not an ARXML file: {exc}") from exc
        dbs = {c: _cluster(b, c, p) for c in b.of_type("LIN-CLUSTER")}
        hit = _CACHE[key] = (frozenset(b.path_of.values()), dbs)
        while len(_CACHE) > 4:
            _CACHE.pop(next(iter(_CACHE)))
    return hit


def clusters(path: str) -> list[Cluster]:
    """The LIN clusters of ARXML file *path*, in file order."""
    return [Cluster(c, db.channel, db.master, len(db.frames)) for c, db in _read(path)[1].items()]


def load(path: str, cluster: str = "") -> LinDatabase:
    """LIN cluster *cluster* (path or short name; '' = the first) of ARXML file *path*."""
    dbs = _read(path)[1]
    if not dbs:
        raise ValueError(f"{os.path.basename(path)} has no LIN cluster")
    if not cluster:
        return next(iter(dbs.values()))
    for c, db in dbs.items():
        if cluster in (c, c.rsplit("/", 1)[-1]):
            return db
    raise ValueError(f"{os.path.basename(path)} has no LIN cluster {cluster}")


def paths(path: str) -> frozenset:
    """Paths of every identifiable element of ARXML file *path* (DaVinci has them when the file is imported)."""
    return _read(path)[0]


# ---------------------------------------------------------------------------- one cluster
def _text(el, tag: str) -> str:
    x = el.find(q(tag)) if el is not None else None
    return (x.text or "").strip() if x is not None else ""


def _name(el) -> str:
    return _text(el, "SHORT-NAME")


def _num(text: str):
    t = (text or "").strip()
    try:
        return int(t, 0)
    except ValueError:
        try:
            v = float(t)
        except ValueError:
            return 0
        return int(v) if v.is_integer() else v


def _ecu_of(el) -> str:
    while el is not None and local(el) != "ECU-INSTANCE":
        el = el.getparent()
    return _name(el) if el is not None else ""


def _strip(name: str, *tails: str) -> str:
    """*name* without the first suffix _o<tail> it ends with (never empty)."""
    for t in tails:
        if t and name.endswith("_o" + t) and len(name) > len(t) + 2:
            return name[:-(len(t) + 2)]
    return name


def _init(b, isig) -> int:
    """Raw init value of I-SIGNAL *isig*: a number, or an array of bytes (first byte lowest); constants followed."""
    spec = isig.find(q("INIT-VALUE"))
    for _ in range(4):                  # CONSTANT-REFERENCE -> CONSTANT-SPECIFICATION/VALUE-SPEC
        if spec is None:
            return 0
        ref = spec.find(".//" + q("CONSTANT-REF"))
        if ref is None or not (ref.text or "").strip():
            break
        const = b.el(ref.text.strip())
        spec = const.find(q("VALUE-SPEC")) if const is not None else None
    if spec is None:
        return 0
    values = [_num(v.text) for v in spec.iter(q("VALUE"))]
    values = [int(v) for v in values if isinstance(v, (int, float))]
    if len(values) == 1:
        return values[0]
    return sum((v & 0xFF) << (8 * k) for k, v in enumerate(values))


def _ports(b, el, tag: str) -> tuple[list[str], list[str]]:
    """(ECUs with an OUT port, ECUs with an IN port) among the *tag* refs of triggering *el*."""
    out, inn = [], []
    for ref in b.refs(el, tag):
        port = b.el(ref)
        ecu = _ecu_of(port)
        if not ecu:
            continue
        lst = out if _text(port, "COMMUNICATION-DIRECTION") == "OUT" else inn
        if ecu not in lst:
            lst.append(ecu)
    return out, inn


def _cluster(b, cpath: str, file: str) -> LinDatabase:
    el = b.el(cpath)
    short = cpath.rsplit("/", 1)[-1]
    db = LinDatabase(path=file)
    db.cluster = cpath
    db.channel = re.sub(r"_?cluster$", "", short, flags=re.I) or short
    baud = el.find(".//" + q("BAUDRATE"))
    if baud is not None and (baud.text or "").strip():
        v = _num(baud.text)
        db.speed_kbps = v / 1000 if v else None
    db.protocol = _text(el.find(".//" + q("LIN-CLUSTER-CONDITIONAL")), "PROTOCOL-VERSION")
    chans = list(el.iter(q("LIN-PHYSICAL-CHANNEL")))
    if not chans:
        return db
    ch = chans[0]
    chname = _name(ch)
    tails = (short, db.channel, chname)

    # nodes: connectors on the channel
    conns = list(dict.fromkeys(b.refs(ch, "COMMUNICATION-CONNECTOR-REF") +
                               [r.rsplit("/", 1)[0] for tag in ("FRAME-PORT-REF", "I-PDU-PORT-REF",
                                                                "I-SIGNAL-PORT-REF") for r in b.refs(ch, tag)]))
    for c in conns:
        cel = b.el(c)
        ecu = _ecu_of(cel)
        if cel is None or not ecu:
            continue
        ctrl = cel.find(q("COMM-CONTROLLER-REF"))
        kind = ctrl.get("DEST", "") if ctrl is not None else ""
        if ctrl is not None and not kind and b.el((ctrl.text or "").strip()) is not None:
            kind = local(b.el(ctrl.text.strip()))
        if kind == "LIN-MASTER" and not db.master:
            db.master = ecu
        elif ecu != db.master and ecu not in db.slaves:
            db.slaves.append(ecu)
    if db.master in db.slaves:
        db.slaves.remove(db.master)

    # signal receivers: I-SIGNAL-TRIGGERING ports
    sig_ports: dict[str, tuple[list, list]] = {}
    for st in ch.iter(q("I-SIGNAL-TRIGGERING")):
        isig = b.ref(st, "I-SIGNAL-REF")
        if isig:
            sig_ports[isig] = _ports(b, st, "I-SIGNAL-PORT-REF")

    frame_names: dict[str, str] = {}           # frame path -> name
    used: set[str] = set()

    def frame_name(fpath: str) -> str:
        if fpath not in frame_names:
            full = fpath.rsplit("/", 1)[-1]
            n = _strip(full, *tails)
            if n in used:
                n = full
            used.add(n)
            frame_names[fpath] = n
        return frame_names[fpath]

    ft_names: dict[str, str] = {}              # frame triggering path -> frame name (schedule entries)
    for ft in ch.iter(q("LIN-FRAME-TRIGGERING")):
        fref = ft.find(q("FRAME-REF"))
        fpath = (fref.text or "").strip() if fref is not None else ""
        fel = b.el(fpath)
        if fel is None:
            continue
        name = frame_name(fpath)
        ft_names[b.path_of.get(ft, "")] = name
        ident = _num(_text(ft, "IDENTIFIER"))
        ident = ident if isinstance(ident, int) else 0
        kind = local(fel)
        if kind in ("LIN-EVENT-TRIGGERED-FRAME", "LIN-SPORADIC-FRAME"):
            carried = [frame_name(r.text.strip()) for r in fel.iter()
                       if isinstance(r.tag, str) and r.get("DEST") == "LIN-UNCONDITIONAL-FRAME" and
                       (r.text or "").strip()]
            if kind == "LIN-EVENT-TRIGGERED-FRAME":
                db.event_frames[name] = (ident, carried)
            else:
                db.sporadic_frames[name] = carried
            continue
        if kind != "LIN-UNCONDITIONAL-FRAME":
            continue
        out, inn = _ports(b, ft, "FRAME-PORT-REF")
        length = _num(_text(fel, "FRAME-LENGTH"))
        f = LinFrame(name, ident, out[0] if out else "", length if isinstance(length, int) and length else 8)
        diag = ident in DIAG_IDS
        for m in fel.iter(q("PDU-TO-FRAME-MAPPING")):
            pref = m.find(q("PDU-REF"))
            pdu = b.el((pref.text or "").strip()) if pref is not None else None
            if pdu is None:
                continue
            if local(pdu) != "I-SIGNAL-I-PDU":
                diag = True
                continue
            base = _num(_text(m, "START-POSITION"))
            base = base if isinstance(base, int) else 0
            for sm in pdu.iter(q("I-SIGNAL-TO-I-PDU-MAPPING")):
                ipath = _text(sm, "I-SIGNAL-REF")
                isig = b.el(ipath)
                if isig is None:
                    continue                # a signal group: its signals have mappings of their own
                start = _num(_text(sm, "START-POSITION"))
                size = _num(_text(isig, "LENGTH"))
                sname = _strip(_strip(_name(isig), *tails), fpath.rsplit("/", 1)[-1], name)
                have = db.signals.get(sname)
                if have is not None and have.isignal != ipath:
                    sname = _name(isig)
                pubs, subs = sig_ports.get(ipath, ([], []))
                if not pubs and not subs:
                    subs = inn
                db.signals[sname] = LinSignal(
                    sname, size if isinstance(size, int) else 0, _init(b, isig), f.publisher, list(subs),
                    isignal=ipath, system_signal=b.ref(isig, "SYSTEM-SIGNAL-REF") or "",
                    big_endian=_text(sm, "PACKING-BYTE-ORDER") == "MOST-SIGNIFICANT-BYTE-FIRST")
                f.signals.append((sname, base + (start if isinstance(start, int) else 0)))
        (db.diag_frames if diag else db.frames).append(f)
    db.frames.sort(key=lambda x: x.frame_id)

    # schedule tables
    for tab in ch.iter(q("LIN-SCHEDULE-TABLE")):
        entries = []
        lst = tab.find(q("TABLE-ENTRYS"))
        for e in lst if lst is not None else []:
            if not isinstance(e.tag, str):
                continue
            delay = _num(_text(e, "DELAY"))
            ref = e.find(q("FRAME-TRIGGERING-REF"))
            entries.append((ft_names.get((ref.text or "").strip(), "") if ref is not None else "",
                            float(delay) * 1000 if isinstance(delay, (int, float)) else 0.0))
        db.schedules[_name(tab)] = entries
    _periods(db)
    return db
