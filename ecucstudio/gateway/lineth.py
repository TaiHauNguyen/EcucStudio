"""LIN frames of an ECU on Ethernet: Com PDUs with the layout of the LIN frames, between the ECU and the HPC.

The ECU is the LIN master of its LIN databases (EcuNode.lin): LDF files (gateway/ldfread.py) or LIN clusters of ARXML
files (gateway/linarxml.py). The LIN data is not routed by PduR: a software component of the ECU copies the signals
(Com_ReceiveSignal / Com_SendSignal) between the LIN frames (the LDF / ARXML import of the ECU's DaVinci project) and
Com PDUs on Ethernet (SoAd, the sockets of the ECU's gateway file) to and from the HPC:

* a frame a slave publishes and the master receives (a signal of it): ETH TX, the ECU sends it to the HPC;
* a frame the master publishes: ETH RX, the ECU receives it from the HPC;
* frames between slaves only (the master receives none of their signals) and the diagnostic frames (MasterReq /
  SlaveResp): not on Ethernet. Event triggered and sporadic frames: their unconditional frames are.

Each Ethernet PDU has the layout of its LIN frame (same signals, offsets, sizes, init values, encodings; LIN is little
endian): PDU <frame>_o<bus>_Eth, I-SIGNALs <signal>_o<frame>_o<bus>_Eth (the Com signals DaVinci makes of them); the
SYSTEM-SIGNALs are the ones of the LDF import (shared, as the converter shares them between buses), of an ARXML file
its own (the I-SIGNALs reference them). TX: cyclic with the frame's period in the schedule table (the first table that
has it).

How: one DBC file per LIN bus describes the Ethernet copy (DBName <bus>_Eth, one message per frame, sender the ECU or
the HPC); it is converted with the other DBC files of the Com PDUs on Ethernet (gateway/ethcom.py) by the Vector
converter, whose elements are copied into the ECU's file as for the Com PDUs of merged nodes.

Header id (one byte each, agreed with the user 2026-12-05): <type: 0x00 CAN, 0x01 LIN> <LIN channel id (default 0x00)>
<LIN frame id (2 bytes)>, e.g. channel 0x02, frame 0x2B -> 0x0102002B.
"""
from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass, field

from . import ldfread, linarxml
from .header_id import TYPE_LIN, lin_header_id  # noqa: F401 (TYPE_LIN: lineth.TYPE_LIN)
TX, RX = "TX", "RX"
SUFFIX = "_Eth"


def header_id(channel: int | None, frame_id: int) -> int:
    """<type LIN> <channel id> <frame id (2 bytes)> (header_id.lin_header_id)."""
    return lin_header_id(channel, frame_id)


@dataclass
class LinInput:
    """A LIN bus of an ECU (EcuNode.lin entry)."""
    ldf: str = ""                   # the LIN database: LDF or ARXML file
    name: str = ""                  # bus name ('' = from the LDF: channel name, else file name; ARXML: the cluster's)
    channel: int = 0                # LIN channel id of the header id (0 = automatic: inputs() numbers them 01, 02 ...)
    master: str = ""                # node of the LDF that is the ECU ('' = the LDF's master)
    disabled: list[str] = field(default_factory=list)       # frames not put on Ethernet
    cluster: str = ""               # ARXML: the LIN-CLUSTER ('' = the first of the file)
    auto_channel: bool = False      # the channel id was numbered by inputs() (not in the file)

    @classmethod
    def from_dict(cls, d: dict) -> "LinInput":
        try:
            ch = int(str(d.get("channel") or 0), 0)
        except ValueError:
            ch = 0
        return cls(str(d.get("ldf") or ""), str(d.get("name") or ""), ch if 0 <= ch <= 255 else 0,
                   str(d.get("master") or ""), [str(x) for x in d.get("disabled") or []], str(d.get("cluster") or ""))

    def to_dict(self) -> dict:
        d = {"ldf": self.ldf}
        if self.cluster:
            d["cluster"] = self.cluster
        if self.name:
            d["name"] = self.name
        if self.channel and not self.auto_channel:
            d["channel"] = self.channel
        if self.master:
            d["master"] = self.master
        if self.disabled:
            d["disabled"] = list(self.disabled)
        return d


def inputs(t, ecu: str) -> list[LinInput]:
    """The LIN buses of ECU *ecu*; a bus without channel id gets the next free one (channel_numbers)."""
    node = t.ecu(ecu) if t is not None else None
    out = [LinInput.from_dict(x) for x in (getattr(node, "lin", None) or []) if isinstance(x, dict)]
    for inp, (ch, auto) in zip(out, channel_numbers([x.channel for x in out])):
        inp.channel, inp.auto_channel = ch, auto
    return out


def channel_numbers(channels: list[int]) -> list[tuple[int, bool]]:
    """(channel id, numbered) of the LIN buses of one ECU in their order: a channel id set by the user (1..255) stays,
    a bus without one (0) gets the next free id from 0x01 on (01, 02, 03 ...): every LIN bus of the ECU has its own
    header ids <0x01><channel><frame id>."""
    used = {c for c in channels if c}
    out, nxt = [], 1
    for c in channels:
        if c:
            out.append((c, False))
            continue
        while nxt in used:
            nxt += 1
        if nxt > 0xFF:
            out.append((0, True))
            continue
        used.add(nxt)
        out.append((nxt, True))
    return out


def load(inp: LinInput) -> ldfread.LinDatabase:
    """The LIN database of *inp*: its LDF file, or its cluster of an ARXML file."""
    if linarxml.is_arxml(inp.ldf):
        return linarxml.load(inp.ldf, inp.cluster)
    return ldfread.load(inp.ldf)


def file_label(inp: LinInput) -> str:
    """File name, with the cluster of an ARXML file."""
    name = os.path.basename(inp.ldf)
    return f"{name} : {inp.cluster.rsplit('/', 1)[-1]}" if inp.cluster else name


def bus_name(inp: LinInput, db: ldfread.LinDatabase | None) -> str:
    """Name of the LIN bus: the user's, else a channel name of 3+ characters (ARXML: the cluster's name), else the file
    name; made a valid AUTOSAR name."""
    name = inp.name or (db.channel if db is not None and len(db.channel) >= 3 else "") or \
        os.path.splitext(os.path.basename(inp.ldf))[0]
    name = re.sub(r"[^A-Za-z0-9_]", "_", name).strip("_") or "LIN"
    return name if name[0].isalpha() else "LIN_" + name


@dataclass
class EthFrame:
    frame: ldfread.LinFrame
    direction: str                  # TX: the ECU sends it to the HPC; RX: it receives it from the HPC
    note: str = ""


def eth_frames(db: ldfread.LinDatabase, master: str = "") -> tuple[list[EthFrame], list[str]]:
    """(frames on Ethernet, notes about the frames left out)."""
    master = master or db.master
    out, notes = [], []
    for f in db.frames:
        subs = {n for s, _o in f.signals if s in db.signals for n in db.signals[s].subscribers}
        if f.publisher == master:
            out.append(EthFrame(f, RX, f"LIN frame 0x{f.frame_id:02X}, {master} publishes it"))
        elif master in subs:
            out.append(EthFrame(f, TX, f"LIN frame 0x{f.frame_id:02X}, {f.publisher or 'a slave'} publishes it"))
        else:
            notes.append(f"{f.name}: between slaves ({f.publisher or '?'} -> {', '.join(sorted(subs)) or 'nobody'}), "
                         f"{master} receives none of its signals: not on Ethernet")
    return out, notes


def directions(t, ecu: str) -> set[str]:
    """TX / RX: the directions of the LIN frames of ECU *ecu* on Ethernet (its sockets to the HPC)."""
    out = set()
    for inp in inputs(t, ecu):
        try:
            db = load(inp)
        except (OSError, ValueError, IndexError):
            continue
        frames, _notes = eth_frames(db, inp.master or db.master)
        out |= {ef.direction for ef in frames if ef.frame.name not in inp.disabled}
    return out


# ---------------------------------------------------------------------------- the DBC of the Ethernet copy
def _dbc_name(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9_]", "_", s)


def _quote(s: str) -> str:
    return s.replace("\\", "/").replace('"', "'")


def _num(v: float) -> str:
    return str(int(v)) if float(v).is_integer() else repr(float(v))


def dbc_text(db: ldfread.LinDatabase, bus: str, ecu: str, peer: str, frames: list[EthFrame]) -> str:
    """DBC file of the Ethernet copy of the LIN frames *frames* (DBName <bus>_Eth): one message per frame (CAN id =
    frame id), sender the ECU (TX) or the HPC (RX), the frame's signals unchanged (little endian)."""
    ecu, peer = _dbc_name(ecu), _dbc_name(peer)
    lines = ['VERSION ""', "", "NS_ :", "", "BS_:", "", f"BU_: {ecu} {peer}", ""]
    attrs, vals, comments = [], [], []
    for ef in frames:
        f = ef.frame
        tx, rx = (ecu, peer) if ef.direction == TX else (peer, ecu)
        lines.append(f"BO_ {f.frame_id} {f.name}: {f.length} {tx}")
        for sname, offset in f.signals:
            s = db.signals.get(sname)
            if s is None:
                continue
            enc = db.encodings.get(s.encoding) if s.encoding else None
            scale, off, unit = 1.0, 0.0, ""
            lo, hi = 0, (1 << s.size) - 1
            if enc is not None and enc.physical:
                pmin, pmax, scale, off, unit = enc.physical[0]
                if len(enc.physical) == 1:
                    lo, hi = pmin, pmax
            if scale == 0:
                scale = 1.0
            lines.append(f' SG_ {sname} : {offset}|{s.size}@{0 if s.big_endian else 1}+ ({_num(scale)},{_num(off)}) '
                         f'[{_num(lo * scale + off)}|{_num(hi * scale + off)}] "{_quote(unit)}" {rx}')
            if s.init:
                attrs.append(f'BA_ "GenSigStartValue" SG_ {f.frame_id} {sname} {s.init};')
            if enc is not None and enc.logical:
                vals.append(f"VAL_ {f.frame_id} {sname} " +
                            " ".join(f'{v} "{_quote(t)}"' for v, t in enc.logical) + " ;")
        lines.append("")
        period = round(f.period_ms) if f.period_ms else 0
        if period:
            attrs.append(f'BA_ "GenMsgCycleTime" BO_ {f.frame_id} {period};')
            attrs.append(f'BA_ "GenMsgSendType" BO_ {f.frame_id} 0;')
        else:
            attrs.append(f'BA_ "GenMsgSendType" BO_ {f.frame_id} 1;')
        comments.append(f'CM_ BO_ {f.frame_id} "{_quote(ef.note)} on LIN bus {bus}";')
    lines += comments
    lines += ['BA_DEF_ "DBName" STRING ;', 'BA_DEF_ "BusType" STRING ;',
              'BA_DEF_ BO_ "GenMsgCycleTime" INT 0 65535;',
              'BA_DEF_ BO_ "GenMsgSendType" ENUM "Cyclic","NoMsgSendType";',
              'BA_DEF_ BO_ "GenMsgILSupport" ENUM "No","Yes";',
              'BA_DEF_ BO_ "VFrameFormat" ENUM "StandardCAN","ExtendedCAN";',
              'BA_DEF_ SG_ "GenSigStartValue" INT 0 2147483647;',
              'BA_DEF_DEF_ "DBName" "";', 'BA_DEF_DEF_ "BusType" "CAN";',
              'BA_DEF_DEF_ "GenMsgCycleTime" 0;', 'BA_DEF_DEF_ "GenMsgSendType" "NoMsgSendType";',
              'BA_DEF_DEF_ "GenMsgILSupport" "Yes";', 'BA_DEF_DEF_ "VFrameFormat" "StandardCAN";',
              'BA_DEF_DEF_ "GenSigStartValue" 0;',
              f'BA_ "DBName" "{bus}{SUFFIX}";', 'BA_ "BusType" "CAN";']
    lines += attrs + vals
    return "\n".join(lines) + "\n"


def cache_dir() -> str:
    root = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return os.path.join(root, "EcucStudio", "lin_eth")


def dbc_file(text: str, bus: str) -> str:
    """Write the DBC text into the cache (one folder per content: the converter cache keys on the file path)."""
    d = os.path.join(cache_dir(), hashlib.sha1(text.encode("utf-8")).hexdigest()[:16])
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, f"{bus}{SUFFIX}.dbc")
    if not os.path.isfile(path):
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
    return path


# ---------------------------------------------------------------------------- the Com rows of an ECU
@dataclass
class LinPart:
    """The LIN frames of an ECU on Ethernet as rows like EcuNode.com (+ "header_id", "lin", "channel")."""
    rows: list[dict] = field(default_factory=list)
    dbcs: list[str] = field(default_factory=list)       # DBC files of the Ethernet copies (cache)
    ldfs: list[str] = field(default_factory=list)       # the LDF files (the ECU's DaVinci project imports them)
    masters: list[str] = field(default_factory=list)    # LDF nodes that are the ECU
    arxmls: list[str] = field(default_factory=list)     # ARXML files of LIN clusters (the project imports them)
    system_signals: dict = field(default_factory=dict)  # I-SIGNAL of the Ethernet copy -> SYSTEM-SIGNAL of the ARXML
    buses: dict = field(default_factory=dict)           # (direction, frame) -> LIN bus
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    infos: list[str] = field(default_factory=list)


def com_part(t, ecu: str, taken=()) -> LinPart:
    """LIN frames of ECU *ecu* of network *t* on Ethernet, to / from the HPC (the network's default peer). *taken*:
    message names of the other DBC files converted with them (a frame of the same name is left out: the converter
    output names its PDU by message name)."""
    part = LinPart()
    ins = inputs(t, ecu)
    if not ins:
        return part
    peer = getattr(t, "default_peer", "")
    if not peer:
        part.errors.append(f"{ecu}: the LIN frames go to / come from the HPC, but the network has none (1 Network: "
                           f"select the central computer and press 'Set as HPC')")
        return part
    seen: dict[str, str] = {}
    names: set[str] = set()
    taken = set(taken)
    for inp in ins:
        if not inp.ldf or not os.path.isfile(inp.ldf):
            part.errors.append(f"{ecu}: LIN database file not found: {inp.ldf}")
            continue
        try:
            db = load(inp)
        except (OSError, ValueError, IndexError) as exc:
            part.errors.append(f"{ecu}: {file_label(inp)} cannot be read: {exc}")
            continue
        bus = bus_name(inp, db)
        if bus in names:
            part.errors.append(f"{ecu}: two LIN buses are named {bus}: rename one (2 Buses, double-click its row)")
            continue
        names.add(bus)
        master = inp.master or db.master
        if not master:
            part.errors.append(f"{ecu}: LIN {bus}: {file_label(inp)} has no LIN master: choose the node that is {ecu} "
                               f"(2 Buses, double-click the row)")
            continue
        if master != db.master and master not in db.slaves:
            part.errors.append(f"{ecu}: LIN {bus}: {master} is no node of {file_label(inp)}")
            continue
        frames, notes = eth_frames(db, master)
        part.infos += [f"{ecu}: LIN {bus}: {n}" for n in notes]
        keep = []
        for ef in frames:
            n = ef.frame.name
            if n in taken:
                part.warnings.append(f"{ecu}: LIN {bus}: frame {n} has the name of a CAN message of the Com PDUs on "
                                     f"Ethernet: not on Ethernet (rename it in the LIN database)")
            elif n in seen:
                part.warnings.append(f"{ecu}: frame {n} is on LIN {seen[n]} and LIN {bus}: only the one of "
                                     f"{seen[n]} is on Ethernet (rename one in its LIN database)")
            else:
                seen[n] = bus
                keep.append(ef)
        if not keep:
            continue
        part.dbcs.append(dbc_file(dbc_text(db, bus, ecu, peer, keep), bus))
        if db.cluster:                      # ARXML: the Ethernet I-SIGNALs reference its SYSTEM-SIGNALs
            if inp.ldf not in part.arxmls:
                part.arxmls.append(inp.ldf)
            for ef in keep:
                for sname, _o in ef.frame.signals:
                    s = db.signals.get(sname)
                    if s is not None and s.system_signal:     # the converter's name of the I-SIGNAL
                        part.system_signals[f"{sname}_o{ef.frame.name}_o{bus}{SUFFIX}"] = s.system_signal
        else:
            part.ldfs.append(inp.ldf)
            if master not in part.masters:
                part.masters.append(master)
        n_tx = 0
        for ef in keep:
            f = ef.frame
            n_tx += ef.direction == TX
            timing = (f"cyclic {round(f.period_ms)} ms (schedule table {f.table})" if f.period_ms else
                      "in no schedule table: sent on event")
            part.rows.append({"message": f.name, "direction": ef.direction, "bus": bus + SUFFIX, "peers": [peer],
                              "nodes": [_dbc_name(ecu)], "header_id": header_id(inp.channel, f.frame_id),
                              "lin": bus, "channel": inp.channel, "frame_id": f.frame_id,
                              "note": f"{ef.note} on LIN {bus}" + (f"; {timing}" if ef.direction == TX else ""),
                              "enabled": f.name not in inp.disabled})
            part.buses[(ef.direction, f.name)] = bus
        part.infos.append(f"{ecu}: LIN {bus} ({file_label(inp)}): {len(keep)} frame(s) on Ethernet with "
                          f"{peer} ({n_tx} sent, {len(keep) - n_tx} received), channel id 0x{inp.channel:02X}")
    return part
