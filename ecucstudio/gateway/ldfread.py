"""Read a LIN description file (LDF, LIN 2.x): nodes, signals, frames, encodings, schedule tables.

Only what the Ethernet copy of the LIN frames needs (gateway/lineth.py): the unconditional frames with their signals
(offset, size, init value, encoding), who publishes them, their period in the schedule tables. Event triggered and
sporadic frames carry unconditional frames; diagnostic frames (MasterReq / SlaveResp) are kept apart.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

_TOKEN = re.compile(r'"(?:[^"\\]|\\.)*"|0[xX][0-9A-Fa-f]+|-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?|[A-Za-z_][A-Za-z0-9_.]*|'
                    r'[{}:;,=]')
_COMMENT = re.compile(r"/\*.*?\*/|//[^\n]*", re.S)


class Text(str):
    """A quoted string of the file (without the quotes)."""


@dataclass
class LinSignal:
    name: str
    size: int                       # bits
    init: int = 0                   # raw init value (a byte array: first byte highest, as the Vector converter)
    publisher: str = ""
    subscribers: list[str] = field(default_factory=list)
    encoding: str = ""              # Signal_encoding_types entry ('' = none)
    isignal: str = ""               # ARXML (gateway/linarxml.py): the I-SIGNAL
    system_signal: str = ""         # ARXML: its SYSTEM-SIGNAL (the Ethernet copy references it)
    big_endian: bool = False        # ARXML: MOST-SIGNIFICANT-BYTE-FIRST (LIN is little endian)


@dataclass
class LinFrame:
    name: str
    frame_id: int
    publisher: str
    length: int                     # bytes
    signals: list[tuple[str, int]] = field(default_factory=list)     # (signal, bit offset)
    period_ms: float | None = None  # in the first schedule table that has the frame (None = in no table)
    table: str = ""                 # that schedule table


@dataclass
class Encoding:
    logical: list[tuple[int, str]] = field(default_factory=list)      # (raw value, text)
    physical: list[tuple[int, int, float, float, str]] = field(default_factory=list)  # (min, max, scale, offset, unit)


@dataclass
class LinDatabase:
    path: str = ""
    channel: str = ""               # Channel_name ('' = none); ARXML: the cluster's name
    cluster: str = ""               # ARXML: the LIN-CLUSTER ('' = an LDF file)
    protocol: str = ""
    speed_kbps: float | None = None
    master: str = ""
    slaves: list[str] = field(default_factory=list)
    signals: dict[str, LinSignal] = field(default_factory=dict)
    frames: list[LinFrame] = field(default_factory=list)              # unconditional frames, in file order
    diag_frames: list[LinFrame] = field(default_factory=list)
    event_frames: dict[str, tuple[int, list[str]]] = field(default_factory=dict)   # name -> (id, frames)
    sporadic_frames: dict[str, list[str]] = field(default_factory=dict)
    schedules: dict[str, list[tuple[str, float]]] = field(default_factory=dict)    # table -> [(entry, delay ms)]
    encodings: dict[str, Encoding] = field(default_factory=dict)

    @property
    def name(self) -> str:
        """Bus name: the channel name, else the file name."""
        return self.channel or os.path.splitext(os.path.basename(self.path))[0]

    def frame(self, name: str) -> LinFrame | None:
        return next((f for f in self.frames if f.name == name), None)

    def node_frames(self, node: str) -> tuple[list[LinFrame], list[LinFrame]]:
        """(frames *node* receives a signal of, frames it publishes)."""
        rx = [f for f in self.frames if f.publisher != node and
              any(node in self.signals[s].subscribers for s, _o in f.signals if s in self.signals)]
        return rx, [f for f in self.frames if f.publisher == node]


# ---------------------------------------------------------------------------- tokens
def _tree(tokens: list[str], i: int = 0) -> tuple[list, int]:
    """Nested lists: every { ... } becomes a sub list."""
    out = []
    while i < len(tokens):
        t = tokens[i]
        if t == "{":
            sub, i = _tree(tokens, i + 1)
            out.append(sub)
            continue
        if t == "}":
            return out, i + 1
        out.append(t)
        i += 1
    return out, i


def _tokens(text: str) -> list:
    out = []
    for m in _TOKEN.finditer(_COMMENT.sub(" ", text)):
        t = m.group(0)
        out.append(Text(t[1:-1]) if t.startswith('"') else t)
    return out


def _statements(seq: list) -> list[list]:
    """Split a level at ';' (a sub list ends a statement too when no ';' follows it before the next name)."""
    out, cur = [], []
    for x in seq:
        if x == ";":
            if cur:
                out.append(cur)
            cur = []
        else:
            cur.append(x)
    if cur:
        out.append(cur)
    return out


def _blocks(seq: list) -> list[tuple[list, list]]:
    """(head tokens, sub list) of 'Name ... { ... }' entries (frames, tables, node attributes, encodings)."""
    out, head = [], []
    for x in seq:
        if isinstance(x, list):
            out.append((head, x))
            head = []
        elif x != ";":
            head.append(x)
    return out


def _num(t) -> float:
    t = str(t)
    if t.lower().startswith("0x"):
        return int(t, 16)
    v = float(t)
    return int(v) if v.is_integer() and "." not in t and "e" not in t.lower() else v


def _int(t) -> int:
    return int(_num(t))


def _items(stmt: list) -> list:
    """Values of 'a, b, c' (commas dropped, sub lists kept)."""
    return [x for x in stmt if x != ","]


# ---------------------------------------------------------------------------- sections
def parse(text: str, path: str = "") -> LinDatabase:
    db = LinDatabase(path=path)
    tree, _ = _tree(_tokens(text))
    i = 0
    sections: dict[str, list] = {}
    while i < len(tree):
        t = tree[i]
        if isinstance(t, str) and i + 1 < len(tree) and isinstance(tree[i + 1], list):
            sections[t] = tree[i + 1]
            i += 2
            continue
        if t == "=" and i > 0 and i + 1 < len(tree):
            key, val = str(tree[i - 1]), tree[i + 1]
            if key == "Channel_name":
                db.channel = str(val)
            elif key == "LIN_protocol_version":
                db.protocol = str(val)
            elif key == "LIN_speed":
                try:
                    db.speed_kbps = float(_num(val))
                except ValueError:
                    pass
        i += 1
    for st in _statements(sections.get("Nodes", [])):
        if len(st) >= 3 and st[0] == "Master":
            db.master = str(st[2])
        elif len(st) >= 2 and st[0] == "Slaves":
            db.slaves = [str(x) for x in _items(st[2:]) if isinstance(x, str)]
    for st in _statements(sections.get("Signals", [])):
        if len(st) < 3 or st[1] != ":":
            continue
        v = _items(st[2:])
        init = v[1] if len(v) > 1 else "0"
        if isinstance(init, list):          # as DaVinci's LDF import (the converter): {1, 2} -> 0x0102
            init = 0
            for b in (x for x in v[1] if x != ","):
                init = (init << 8) | (_int(b) & 0xFF)
        else:
            init = _int(init)
        db.signals[str(st[0])] = LinSignal(str(st[0]), _int(v[0]), init, str(v[2]) if len(v) > 2 else "",
                                           [str(x) for x in v[3:] if isinstance(x, str)])
    for head, body in _blocks(sections.get("Frames", [])):
        v = _items(head)
        if len(v) < 5 or v[1] != ":":
            continue
        f = LinFrame(str(v[0]), _int(v[2]), str(v[3]), _int(v[4]) if len(v) > 4 else 8)
        f.signals = [(str(s[0]), _int(s[1])) for s in (_items(x) for x in _statements(body)) if len(s) >= 2]
        db.frames.append(f)
    for head, body in _blocks(sections.get("Diagnostic_frames", [])):
        v = _items(head)
        if len(v) >= 3 and v[1] == ":":
            f = LinFrame(str(v[0]), _int(v[2]), "", 8)
            f.signals = [(str(s[0]), _int(s[1])) for s in (_items(x) for x in _statements(body)) if len(s) >= 2]
            db.diag_frames.append(f)
    for st in _statements(sections.get("Sporadic_frames", [])):
        v = _items(st)
        if len(v) >= 3 and v[1] == ":":
            db.sporadic_frames[str(v[0])] = [str(x) for x in v[2:]]
    for st in _statements(sections.get("Event_triggered_frames", [])):
        v = _items(st)
        if len(v) < 3 or v[1] != ":":
            continue
        rest = v[2:]
        if rest and not re.match(r"^(0[xX][0-9A-Fa-f]+|\d+)$", str(rest[0])):    # LIN 2.1: collision table first
            rest = rest[1:]
        if rest:
            db.event_frames[str(v[0])] = (_int(rest[0]), [str(x) for x in rest[1:]])
    for head, body in _blocks(sections.get("Schedule_tables", [])):
        if not head:
            continue
        entries = []
        for st in _statements(body):
            words = [x for x in st if not isinstance(x, list)]
            if "delay" in words:
                k = words.index("delay")
                try:
                    entries.append((str(words[0]), float(_num(words[k + 1]))))
                except (IndexError, ValueError):
                    pass
        db.schedules[str(head[0])] = entries
    for head, body in _blocks(sections.get("Signal_encoding_types", [])):
        if not head:
            continue
        enc = Encoding()
        for st in _statements(body):
            v = _items(st)
            if not v:
                continue
            try:
                if v[0] == "logical_value" and len(v) >= 2:
                    enc.logical.append((_int(v[1]), str(v[2]) if len(v) > 2 else ""))
                elif v[0] == "physical_value" and len(v) >= 5:
                    enc.physical.append((_int(v[1]), _int(v[2]), float(_num(v[3])), float(_num(v[4])),
                                         str(v[5]) if len(v) > 5 else ""))
            except ValueError:
                continue
        db.encodings[str(head[0])] = enc
    for st in _statements(sections.get("Signal_representation", [])):
        v = _items(st)
        if len(v) >= 3 and v[1] == ":":
            for s in v[2:]:
                if str(s) in db.signals:
                    db.signals[str(s)].encoding = str(v[0])
    _periods(db)
    return db


def _periods(db: LinDatabase):
    """Period of every unconditional frame: length of the first schedule table that has it (directly, or through an
    event triggered / sporadic frame) divided by the number of its slots there."""
    carried = {name: frames for name, (_id, frames) in db.event_frames.items()}
    carried.update(db.sporadic_frames)
    for table, entries in db.schedules.items():
        total = sum(d for _e, d in entries)
        if total <= 0:
            continue
        count: dict[str, int] = {}
        for e, _d in entries:
            for f in carried.get(e, [e]):
                count[f] = count.get(f, 0) + 1
        for f in db.frames:
            if f.period_ms is None and count.get(f.name):
                f.period_ms, f.table = total / count[f.name], table


def load(path: str) -> LinDatabase:
    with open(path, encoding="utf-8", errors="replace") as fh:
        return parse(fh.read(), os.path.abspath(path))
