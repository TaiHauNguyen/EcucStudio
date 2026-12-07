"""Zonal migration: a picture of the new network, to see the whole vehicle network at a glance.

    model()      what is in the picture: the Ethernet nodes (HPC, zonal ECUs) with the old nodes merged into them,
                 the CAN buses of each (CAN / CAN FD, baud rate, channel id) with their nodes, the LIN buses of the
                 network file of the CAN Gateway window (master, slaves), the Ethernet cables between the Ethernet
                 nodes (config: by default a ring), the messages between the Ethernet nodes (new paths of tobe.plan,
                 one per message and direction, end to end) and the nodes that are ignored or have no place yet
    highlight()  the path of one message (every copy of it: same name from several buses) or of one signal (every
                 message that sends it, only the receivers that get it: DBC receivers, signal routing) through the
                 new network: the sender, the buses, what each Ethernet node does with it, the Ethernet hops (end to
                 end: which switches forward it on the cables is not modelled) and the receivers
    layout()     where everything goes: one column per Ethernet node (the HPC in the middle), its box on top and its
                 buses below as combs (a line per bus, the nodes hanging from it); the Ethernet cables as brackets
                 above the boxes; with a highlight the path in colour, the rest faded
    to_svg()     the picture as an SVG file (Generate files... writes one next to the other files); the window draws
                 the same shapes on a canvas (gui.py)
"""
from __future__ import annotations

import html
import os
from dataclasses import dataclass, field

from . import asis, tobe
from .config import HPC, MigrationConfig, speed_text

# colours
C_ETH, C_ETH_ZONE, C_CAN, C_FD, C_LIN = "#1f5fa8", "#00897b", "#b26a00", "#7b3fa0", "#2e7d32"
C_HPC_FILL, C_ZONAL_FILL, C_NODE_FILL, C_TEXT, C_GRAY, C_RED, C_ORANGE = ("#dbe8f8", "#e3f2e9", "#ffffff", "#222222",
                                                                         "#777777", "#c62828", "#a15c00")
C_MOVED = "#1f5fa8"
C_PATH = ("#e6007e", "#ff6d00", "#0097a7", "#6a1b9a")     # path colours of the copies of a message
C_TX_FILL, C_RX_FILL = "#c8f2c2", "#ffd2d2"
LEGEND, PATH = "legend", "path"                            # shape keys that a highlight never fades

# sizes (pixels at zoom 1, font 9 pt)
MARGIN, COL_W, COL_GAP = 20, 340, 36
CHAR_W, LINE_H = 6.3, 15
NODE_H, NODE_GAP, ROW_H = 20, 6, 38
LEVEL_H = 30


# ---------------------------------------------------------------------------- what is in the picture
@dataclass
class DNode:
    name: str
    tip: str = ""                   # shown when pointing at it
    moved: bool = False             # comes from another old bus than the one the bus is made from


@dataclass
class DBus:
    name: str
    kind: str                       # "CAN" | "CAN FD" | "LIN"
    detail: str = ""
    nodes: list[DNode] = field(default_factory=list)
    problems: int = 0
    warnings: int = 0


@dataclass
class DEcu:
    name: str
    role: str
    gateways: list[str] = field(default_factory=list)       # old gateway nodes merged into it
    merged: list[str] = field(default_factory=list)         # other old nodes merged into it
    buses: list[DBus] = field(default_factory=list)
    counts: dict = field(default_factory=dict)              # tobe action -> number of messages


@dataclass
class DLink:
    a: str
    b: str
    ab: int = 0                     # messages a -> b
    ba: int = 0


@dataclass
class DCable:
    a: str
    b: str


@dataclass
class Model:
    ecus: list[DEcu] = field(default_factory=list)
    links: list[DLink] = field(default_factory=list)        # messages between Ethernet nodes, end to end
    cables: list[DCable] = field(default_factory=list)      # physical Ethernet links
    speed: int = 1000                                       # Mbit/s of the cables
    cables_assumed: bool = False                            # not set: a ring in the order of the Ethernet nodes
    eth_problems: list[str] = field(default_factory=list)   # nodes without cable, messages without a cable path
    ignored: list[str] = field(default_factory=list)
    no_place: list[str] = field(default_factory=list)
    old_lin: list[str] = field(default_factory=list)        # LIN networks of the old table when no LIN bus is known
    title: str = ""


def _baud(v) -> str:
    if not v:
        return ""
    return f"{v / 1e6:g}M" if v >= 1e6 else f"{v / 1e3:g}k"


def model(cfg: MigrationConfig, rep: asis.FlowReport, plan: tobe.ToBe, network=None,
          channels: dict | None = None) -> Model:
    """The picture's content. *network*: TopologyConfig of the CAN Gateway window (its LIN buses), or None."""
    from .. import lineth
    m = Model(title=os.path.splitext(os.path.basename(cfg.path))[0] if cfg.path else "")
    channels = channels or {}
    hpc = cfg.hpc()
    summaries = {s.name: s for s in plan.ecus}
    gw = set(rep.gateways)
    for e in cfg.ethernet:
        s = summaries.get(e.name)
        merged = list(s.merged) if s is not None else []
        d = DEcu(e.name, e.role, [n for n in merged if n in gw], [n for n in merged if n not in gw],
                 counts=dict(s.counts) if s is not None else {})
        for c in plan.buses:
            if c.bus.ecu != e.name:
                continue
            old = rep.bus(c.bus.old) if c.bus.old else None
            parts = []
            if old is not None and old.db.baudrate:
                parts.append(_baud(old.db.baudrate) + (f" / {_baud(old.db.fd_baudrate)}" if c.fd and
                                                       old.db.fd_baudrate else ""))
            ch = cfg.channel_of(c.bus, channels)
            if ch is not None:
                parts.append(f"ch 0x{ch:02X}")
            if c.bus.old and c.bus.old != c.bus.name:
                parts.append(f"from {c.bus.old}")
            nodes, seen = [], set()
            for n, o in c.nodes:
                if n in seen:
                    continue
                seen.add(n)
                moved = o != c.bus.old            # also every node of a bus made from no old bus
                nodes.append(DNode(n, f"{n}: old bus {o}", moved))
            d.buses.append(DBus(c.bus.name, "CAN FD" if c.fd else "CAN", " · ".join(parts), nodes,
                                len(c.problems), len(c.warnings)))
        for inp in lineth.inputs(network, e.name) if network is not None else []:
            try:
                db = lineth.load(inp)
            except Exception as exc:        # noqa: BLE001 - the picture shows it
                d.buses.append(DBus(inp.name or lineth.file_label(inp), "LIN", f"not readable: {exc}"))
                continue
            master = inp.master or db.master
            frames = [f for f in lineth.eth_frames(db, master)[0] if f.frame.name not in inp.disabled]
            tx = sum(1 for f in frames if f.direction == lineth.TX)
            parts = [f"master {master}" + (f" ({e.name})" if master != e.name else "")]
            if db.speed_kbps:
                parts.append(f"{db.speed_kbps:g} kbit/s")
            parts.append(f"ch 0x{inp.channel:02X}")
            if frames:
                parts.append(f"ETH: {tx} to / {len(frames) - tx} from the HPC")
            nodes = [DNode(n, f"{n}: LIN slave") for n in db.slaves if n != master]
            d.buses.append(DBus(lineth.bus_name(inp, db), "LIN", " · ".join(parts), nodes))
        m.ecus.append(d)
    # messages between the Ethernet nodes (one per message and direction)
    pairs: dict[tuple, set] = {}
    for x in plan.legs:
        if x.case != tobe.ETH:
            continue
        src = x.src.ecu if x.src.kind in (tobe.MERGED, tobe.ON_CAN) else hpc
        dst = x.dst.ecu
        if src and dst and src != dst:
            pairs.setdefault((src, dst), set()).add((x.flow.origin_bus, x.flow.message))
    order = [e.name for e in cfg.ethernet]
    links: dict[tuple, DLink] = {}
    for (s, t), msgs in pairs.items():
        if s not in order or t not in order:
            continue
        a, b = sorted((s, t), key=order.index)
        lk = links.setdefault((a, b), DLink(a, b))
        if s == a:
            lk.ab += len(msgs)
        else:
            lk.ba += len(msgs)
    m.links = sorted(links.values(), key=lambda lk: (order.index(lk.a), order.index(lk.b)))
    m.cables = [DCable(a, b) for a, b in cfg.effective_cables()]
    m.speed, m.cables_assumed = cfg.eth_speed, cfg.cables is None
    m.eth_problems = _cable_problems(order, m.cables, pairs)
    for (n, _o), p in sorted(plan.places.items()):
        if p.kind == tobe.IGNORED and n not in m.ignored:
            m.ignored.append(n)
        elif p.kind == tobe.NO_PLACE and n not in m.no_place and n not in gw:
            m.no_place.append(n)
    if not any(b.kind == "LIN" for d in m.ecus for b in d.buses):
        m.old_lin = [x.column for x in rep.networks if x.kind == asis.LIN]
    return m


def _cable_problems(order: list[str], cables: list[DCable], pairs: dict) -> list[str]:
    """Ethernet nodes without a cable, and messages between two Ethernet nodes that no chain of cables connects."""
    adj: dict[str, set] = {}
    for c in cables:
        adj.setdefault(c.a, set()).add(c.b)
        adj.setdefault(c.b, set()).add(c.a)
    out = []
    if len(order) > 1:
        out += [f"{n}: no Ethernet cable (2 Zonal network: double-click its Ethernet cables)" for n in order
                if n not in adj]

    def reach(start):
        seen, todo = {start}, [start]
        while todo:
            for nb in adj.get(todo.pop(), ()):
                if nb not in seen:
                    seen.add(nb)
                    todo.append(nb)
        return seen
    for (s, t), msgs in sorted(pairs.items()):
        if s in adj and t in adj and t not in reach(s):
            out.append(f"{s} → {t}: {len(msgs)} message(s), but no chain of Ethernet cables connects them")
    return out


# ---------------------------------------------------------------------------- the path of a message
@dataclass
class HCopy:
    """One copy of the message (one sender message: the same name can come from several buses)."""
    flow: asis.Flow
    color: str
    label: str
    tx: list = field(default_factory=list)                  # (ecu, new bus, node) of the sender on a CAN bus
    rx: list = field(default_factory=list)                  # (ecu, new bus, node) of the receivers on a CAN bus
    buses: list = field(default_factory=list)               # (ecu, new bus) the message is on
    trunks: list = field(default_factory=list)              # (ecu, new bus) the Ethernet node sends / receives it on
    ecus: dict = field(default_factory=dict)                # ecu -> {"tx": [...], "steps": [...], "rx": [...]}
    arrows: list = field(default_factory=list)              # (from ecu, to ecu) over Ethernet, end to end
    lines: list = field(default_factory=list)               # one sentence per receiver


MESSAGE, SIGNAL = "message", "signal"


@dataclass
class Highlight:
    name: str
    copies: list[HCopy] = field(default_factory=list)
    kind: str = MESSAGE             # MESSAGE | SIGNAL

    @property
    def title(self) -> str:
        return f"signal {self.name}" if self.kind == SIGNAL else self.name

    def lines(self) -> list[tuple[str, str]]:
        """(text, colour) of the path, for a text view: per copy its label and one line per receiver."""
        out = []
        for c in self.copies:
            out.append((c.label, c.color))
            out += [("    " + t, C_TEXT) for t in c.lines] or [("    (no receiver)", C_GRAY)]
        return out


def _where(p: tobe.Place) -> str:
    if p.kind == tobe.ON_CAN:
        return f"@ {p.bus} ({p.ecu or 'no ECU'})"
    if p.kind == tobe.MERGED:
        return f"in {p.ecu}"
    return p.text


def _step_text(x: tobe.NewLeg, s: tobe.Step) -> str:
    renamed = f" as {s.message}" if s.message != x.flow.message else ""
    return {tobe.A_CAN_ETH: f"CAN→ETH from {x.src.bus}",
            tobe.A_ETH_CAN: f"ETH→CAN on {s.detail}{renamed}",
            tobe.A_CAN_CAN: f"CAN→CAN {s.detail.replace('->', '→')}{renamed}",
            tobe.A_TX_ETH: "Com TX on ETH",
            tobe.A_RX_ETH: f"Com RX from ETH ({s.detail})",
            tobe.A_TX_CAN: f"Com TX on {s.detail}{renamed}",
            tobe.A_RX_CAN: f"Com RX from {s.detail}",
            tobe.A_SIG: f"signal gateway into {s.message}"}.get(s.action, s.action)


def _add(lst: list, item):
    if item not in lst:
        lst.append(item)


def _signal_of(rep: asis.FlowReport, bus: str, message: str, name: str):
    m = tobe._msg(rep, bus, message)
    return next((x for x in m.signals if x.name == name), None) if m is not None else None


def _sends_signal(rep: asis.FlowReport, f: asis.Flow, name: str) -> bool:
    """The sender of flow *f* sends signal *name* (a gateway message built by signal routing: only its own signals)."""
    if _signal_of(rep, f.origin_bus, f.message, name) is None:
        return False
    return not (f.own and f.own_signals) or name in f.own_signals


def _gets_signal(rep: asis.FlowReport, leg: asis.Leg, name: str) -> bool:
    """Receiver *leg* gets signal *name*: every signal routing hop on the way carries it, and the receiver receives
    it in its message (DBC). A network without DBC file (LIN ...): the hops decide."""
    if any(h.kind == asis.SIGNAL and name not in h.signals for h in leg.hops):
        return False
    if rep.bus(leg.bus) is None:
        return True
    sg = _signal_of(rep, leg.bus, leg.message, name)
    if sg is None:
        return False
    return not leg.node or leg.node in sg.receivers


def highlight(cfg: MigrationConfig, rep: asis.FlowReport, plan: tobe.ToBe, name: str,
              kind: str = MESSAGE) -> Highlight | None:
    """The path of message *name* (every copy) in the new network, or of signal *name* (kind SIGNAL: every message
    that sends it, only the receivers that get the signal); None: no such message / signal."""
    if not name:
        return None
    hpc = cfg.hpc()
    if kind == SIGNAL:
        flows = [f for f in rep.flows if _sends_signal(rep, f, name)]
    else:
        flows = [f for f in rep.flows if f.message == name]
        flows += [f for f in rep.flows if f.message != name and any(h.dst_msg == name for h in f.hops)]
    if not flows:
        return None
    by_flow: dict[int, list] = {}
    for x in plan.legs:
        by_flow.setdefault(id(x.flow), []).append(x)
    hl = Highlight(name, kind=kind)
    for i, f in enumerate(flows):
        label = f"{f.id_text} {f.message} from {f.from_text}".strip()
        if kind == SIGNAL:
            label = f"signal {name} in {label}"
        elif f.message != name:
            label = f"{name}: built by the old gateway from {label}"
        c = HCopy(f, C_PATH[i % len(C_PATH)], label)
        hl.copies.append(c)

        def box(ecu, part, text):
            if ecu:
                _add(c.ecus.setdefault(ecu, {"tx": [], "steps": [], "rx": []})[part], text)
        for x in by_flow.get(id(f), []):
            if kind == SIGNAL:
                if not _gets_signal(rep, x.leg, name):
                    continue
            elif f.message != name and x.leg.message != name:
                continue
            s, d = x.src, x.dst
            sn = f.origin_nodes[0] if f.origin_kind == asis.CAN and f.origin_nodes else ""
            dn = x.leg.node or "?"
            c.lines.append(f"{(sn + ' ' if sn else '')}{_where(s)} → {dn} {_where(d)}: {x.text}")
            if x.case in (tobe.NOT_CONVERTED, tobe.LATER, tobe.SKIPPED, tobe.PROBLEM, tobe.NOT_USED):
                continue
            if s.kind == tobe.ON_CAN:
                _add(c.tx, (s.ecu, s.bus, sn))
                _add(c.buses, (s.ecu, s.bus))
            elif s.kind == tobe.MERGED:
                box(s.ecu, "tx", sn)
            elif s.kind == tobe.EXTERNAL:
                box(hpc, "steps", f"from {s.note} (LIN: later)")
            if d.kind == tobe.ON_CAN:
                _add(c.rx, (d.ecu, d.bus, dn))
                _add(c.buses, (d.ecu, d.bus))
            elif d.kind == tobe.MERGED:
                box(d.ecu, "rx", dn)
            if x.case == tobe.INTERNAL:
                box(s.ecu, "steps", f"internal: {sn} → {dn}")
            for st in x.steps:
                box(st.ecu, "steps", _step_text(x, st))
                if st.action in (tobe.A_CAN_ETH, tobe.A_CAN_CAN, tobe.A_RX_CAN) and s.kind == tobe.ON_CAN:
                    _add(c.trunks, (s.ecu, s.bus))
                if st.action in (tobe.A_ETH_CAN, tobe.A_CAN_CAN, tobe.A_TX_CAN) and d.kind == tobe.ON_CAN:
                    _add(c.trunks, (d.ecu, d.bus))
            if x.case == tobe.ETH:
                a = s.ecu if s.kind in (tobe.MERGED, tobe.ON_CAN) else hpc
                if a and d.ecu and a != d.ecu:
                    _add(c.arrows, (a, d.ecu))
    return hl


@dataclass
class PathEntry:
    """A message or a signal whose path can be highlighted."""
    label: str                      # shown in the list
    kind: str                       # MESSAGE | SIGNAL
    name: str
    hay: str = ""                   # lower-case text to search in


def path_index(rep: asis.FlowReport) -> list[PathEntry]:
    """The messages (name, CAN id, sender, bus, signals; a message the old gateway built from another one: its name,
    bus and signals and the other's name) and the signals (name, the messages and buses they are in), messages
    first."""
    hay: dict[str, list] = {}
    for f in rep.flows:
        hay.setdefault(f.message, []).append(
            " ".join([f.message, f.id_text, f.from_text] + asis.flow_signals(rep, f)).lower())
        for h in f.hops:
            if h.dst_msg and h.dst_msg != f.message:
                m = tobe._msg(rep, h.dst_bus, h.dst_msg)
                hay.setdefault(h.dst_msg, []).append(" ".join([h.dst_msg, f.message, h.dst_bus] + (
                    [x.name for x in m.signals] if m is not None else [])).lower())
    out = [PathEntry(n, MESSAGE, n, " ".join(v)) for n, v in sorted(hay.items(), key=lambda kv: kv[0].lower())]
    sigs: dict[str, dict] = {}
    for b in rep.buses:
        for m in b.db.messages if b.db is not None else []:
            for sg in m.signals:
                sigs.setdefault(sg.name, {}).setdefault(m.name, []).append(b.name)
    for n, msgs in sorted(sigs.items(), key=lambda kv: kv[0].lower()):
        names = list(msgs)
        label = f"{n}  (signal of {', '.join(names[:3])}{' …' if len(names) > 3 else ''})"
        text = " ".join([n] + [f"{m} {' '.join(bs)}" for m, bs in msgs.items()]).lower()
        out.append(PathEntry(label, SIGNAL, n, text))
    return out


def find_paths(index: list[PathEntry], text: str) -> list[PathEntry]:
    """The messages and signals whose search text contains every word of *text*: the exact name first, then the
    names that start with it, messages before signals."""
    words = text.lower().split()
    hits = [e for e in index if all(w in e.hay for w in words)] if words else list(index)
    t = text.strip().lower()
    return sorted(hits, key=lambda e: (e.label.lower() != t and e.name.lower() != t,
                                       not e.name.lower().startswith(t), e.kind != MESSAGE))


def choose_path(index: list[PathEntry], text: str) -> PathEntry | None:
    """What *text* means: an entry of the list, a message name, a signal name, else the only one found."""
    t = text.strip().lower()
    if not t:
        return None
    for test in (lambda e: e.label.lower() == t, lambda e: e.kind == MESSAGE and e.name.lower() == t,
                 lambda e: e.kind == SIGNAL and e.name.lower() == t):
        hit = next((e for e in index if test(e)), None)
        if hit is not None:
            return hit
    hits = find_paths(index, text)
    return hits[0] if len(hits) == 1 else None


# ---------------------------------------------------------------------------- shapes
@dataclass
class Shape:
    kind: str                       # "rect" | "line" | "text"
    xy: tuple                       # rect: x0, y0, x1, y1; line: x0, y0, x1, y1, ...; text: x, y
    text: str = ""
    fill: str = ""
    color: str = C_TEXT             # outline / line / text colour
    width: float = 1.0
    dash: bool = False
    size: int = 9
    bold: bool = False
    anchor: str = "w"               # text: w | center | e
    tip: str = ""
    key: str = ""                   # what it belongs to (E:ecu, B:ecu/bus, N:ecu/bus/node, ...): for a highlight
    arrow: bool = False             # line: arrow head at the end


@dataclass
class Picture:
    width: float
    height: float
    shapes: list[Shape] = field(default_factory=list)


def text_w(text: str, size: int = 9, bold: bool = False) -> float:
    """Estimated width of *text* in pixels (capitals and digits are wider, i, l, punctuation narrower)."""
    units = sum(1.3 if c.isupper() or c in "MW_" else 0.55 if c in "ilj.,:;'|!" else 1.05 if c.isdigit() else 1.0
                for c in text)
    return units * CHAR_W * size / 9 * (1.1 if bold else 1.0)


def _wrap(items: list[str], width: float, first: str = "") -> list[str]:
    """*first* + items joined by ', ' in lines of at most *width* pixels."""
    lines, cur = [], first
    for i, it in enumerate(items):
        piece = it + ("," if i < len(items) - 1 else "")
        cand = f"{cur} {piece}".strip() if cur else piece
        if cur and text_w(cand) > width:
            lines.append(cur)
            cur = "    " + piece
        else:
            cur = cand
    if cur:
        lines.append(cur)
    return lines


def _ecu_lines(d: DEcu, width: float) -> list[tuple[str, str]]:
    """(text, colour) lines of an Ethernet node's box under its title."""
    out = []
    if d.gateways:
        out += [(t, C_TEXT) for t in _wrap(d.gateways, width, "old gateway:")]
    if d.merged:
        lines = _wrap(d.merged, width, "merged:")
        if len(lines) > 6:
            rest = len(d.merged) - sum(t.count(",") for t in lines[:5]) - 1
            lines = lines[:5] + [f"    … +{max(rest, 1)} more"]
        out += [(t, C_TEXT) for t in lines]
    c = d.counts
    act = [(tobe.A_CAN_ETH, "CAN→ETH"), (tobe.A_ETH_CAN, "ETH→CAN"), (tobe.A_CAN_CAN, "CAN→CAN")]
    g = [f"{label} {c[a]}" for a, label in act if c.get(a)]
    if g:
        out.append(("gateway: " + " · ".join(g), C_GRAY))
    com = [f"{label} {c[a]}" for a, label in ((tobe.A_TX_ETH, "TX ETH"), (tobe.A_RX_ETH, "RX ETH"),
                                              (tobe.A_TX_CAN, "TX CAN"), (tobe.A_RX_CAN, "RX CAN")) if c.get(a)]
    if com:
        out.append(("Com: " + " · ".join(com), C_GRAY))
    return out


def _columns(m: Model) -> list[DEcu]:
    """The HPC in the middle of the zonal ECUs."""
    hpc = [d for d in m.ecus if d.role == HPC]
    zon = [d for d in m.ecus if d.role != HPC]
    half = len(zon) // 2
    return zon[:half] + hpc + zon[half:]


def _fade(color: str, k: float = 0.72) -> str:
    """*color* mixed with white (k = share of white)."""
    if not color or not color.startswith("#") or len(color) != 7:
        return color
    v = [int(color[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(c + (255 - c) * k):02x}" for c in v)


def _levels(spans: list[tuple]) -> list[int]:
    """A level per span (i, j) of columns, shortest first on the lowest level where it overlaps no other."""
    levels: list[list[tuple]] = []
    out = [0] * len(spans)
    for k in sorted(range(len(spans)), key=lambda k: (spans[k][1] - spans[k][0], spans[k][0])):
        i, j = spans[k]
        lev = next((n for n, used in enumerate(levels) if all(j < a or i > b for a, b in used)), None)
        if lev is None:
            levels.append([])
            lev = len(levels) - 1
        levels[lev].append((i, j))
        out[k] = lev
    return out


def _ports(items: list[tuple], idx: dict, col_x: dict, lo: float, hi: float, half: bool = False) -> dict:
    """x of each end (name, key) of brackets on the top of the boxes, spread by the direction of the other end so
    that brackets do not cross. *items*: (name, other column, level, key)."""
    by: dict[str, list] = {}
    for name, other, lev, key in items:
        by.setdefault(name, []).append((other, lev, key))
    out = {}
    for name, ps in by.items():
        me = idx[name]
        # to the left: the inner bracket (lower level) leftmost, to the right: rightmost (no crossing)
        ps.sort(key=lambda p: (p[0] > me, p[1] if p[0] < me else -p[1], p[0]))
        x0, x1 = col_x[name] + lo, col_x[name] + COL_W - hi
        for k, (_o, _lev, key) in enumerate(ps):
            f = (k + 0.5) / len(ps) if half else (k + 1) / (len(ps) + 1)
            out[(name, key)] = x0 + (x1 - x0) * f
    return out


def _path_box_lines(hl: Highlight | None, name: str, width: float) -> list[tuple[str, str]]:
    """(text, colour) lines of what Ethernet node *name* does with the highlighted message."""
    out = []
    for c in hl.copies if hl is not None else []:
        parts = c.ecus.get(name)
        if not parts:
            continue
        if parts["tx"]:
            out += [(t, c.color) for t in _wrap(parts["tx"], width, "▶ TX (merged):")]
        out += [("▶ " + t, c.color) for t in parts["steps"]]
        if parts["rx"]:
            out += [(t, c.color) for t in _wrap(parts["rx"], width, "▶ RX (merged):")]
    return out


def layout(m: Model, hl: Highlight | None = None) -> Picture:
    cols = _columns(m)
    n = max(1, len(cols))
    width = max(MARGIN * 2 + n * COL_W + (n - 1) * COL_GAP, 900)
    shapes: list[Shape] = []
    add = shapes.append
    # title and legend
    n_can = sum(1 for d in cols for b in d.buses if b.kind != "LIN")
    n_lin = sum(1 for d in cols for b in d.buses if b.kind == "LIN")
    title = (f"{m.title}: " if m.title else "") + (f"{len(cols)} Ethernet node(s), {n_can} CAN bus(es)" +
                                                   (f", {n_lin} LIN bus(es)" if n_lin else ""))
    add(Shape("text", (MARGIN, MARGIN + 6), title, size=12, bold=True, key=LEGEND))
    x, y = MARGIN, MARGIN + 30
    for label, color, dash, w in ((f"Ethernet cable ({speed_text(m.speed)})", C_ETH, False, 3),
                                  ("CAN", C_CAN, False, 2), ("CAN FD", C_FD, False, 2), ("LIN", C_LIN, True, 2)):
        add(Shape("line", (x, y, x + 26, y), color=color, width=w, dash=dash, key=LEGEND))
        add(Shape("text", (x + 32, y), label, color=C_GRAY, key=LEGEND))
        x += 32 + text_w(label) + 22
    add(Shape("rect", (x, y - 7, x + 14, y + 7), fill=C_NODE_FILL, color=C_MOVED, width=2, key=LEGEND))
    add(Shape("text", (x + 20, y), "node from another old bus", color=C_GRAY, key=LEGEND))
    x += 20 + text_w("node from another old bus") + 22
    if hl is not None:
        for label, fill in (("sender", C_TX_FILL), ("receiver", C_RX_FILL)):
            add(Shape("rect", (x, y - 7, x + 14, y + 7), fill=fill, color=C_PATH[0], width=2, key=LEGEND))
            add(Shape("text", (x + 20, y), label, color=C_GRAY, key=LEGEND))
            x += 20 + text_w(label) + 22
    y += 22
    # messages between the Ethernet nodes, end to end
    parts = [f"{s} → {t}: {k}" for lk in m.links for s, t, k in ((lk.a, lk.b, lk.ab), (lk.b, lk.a, lk.ba)) if k]
    if parts:
        for t in _wrap_dots(parts, width - 2 * MARGIN, "Messages over Ethernet (end to end, each way):"):
            add(Shape("text", (MARGIN, y), t, color=C_GRAY, size=8))
            y += LINE_H - 2
    if m.cables_assumed and m.cables:
        add(Shape("text", (MARGIN, y), "Ethernet cables not set: a ring in the order of the Ethernet nodes is "
                                       "drawn (2 Zonal network: double-click Ethernet cables to change).",
                  color=C_ORANGE, size=8))
        y += LINE_H - 2
    if hl is not None:
        y += 4
        add(Shape("text", (MARGIN, y), f"Path of {hl.title}:", bold=True, key=LEGEND))
        x = MARGIN + text_w(f"Path of {hl.title}:", 9, True) + 12
        for c in hl.copies:
            t = c.label + ("" if c.arrows or c.buses or c.ecus else "  (not in the new network: see the lines below)")
            if x + 34 + text_w(t) > width - MARGIN:
                x, y = MARGIN + 20, y + LINE_H
            add(Shape("line", (x, y, x + 26, y), color=c.color, width=4, arrow=True, key=LEGEND))
            add(Shape("text", (x + 32, y), t, color=c.color, bold=True, key=LEGEND))
            x += 32 + text_w(t, 9, True) + 22
        y += LINE_H
    top = y + 8
    col_x = {d.name: MARGIN + i * (COL_W + COL_GAP) for i, d in enumerate(cols)}
    idx = {d.name: i for i, d in enumerate(cols)}
    # Ethernet cables (lower levels) and the path over Ethernet (above them), as brackets above the boxes
    cables = [c for c in m.cables if c.a in idx and c.b in idx]
    c_lev = _levels([tuple(sorted((idx[c.a], idx[c.b]))) for c in cables])
    n_c = max(c_lev) + 1 if c_lev else 0
    arrows = [(a, b, cp) for cp in (hl.copies if hl is not None else []) for a, b in cp.arrows
              if a in idx and b in idx]
    a_lev = _levels([tuple(sorted((idx[a], idx[b]))) for a, b, _cp in arrows])
    n_a = max(a_lev) + 1 if a_lev else 0
    box_top = top + (n_c + n_a) * LEVEL_H + (20 if n_c + n_a else 0)
    port_x = _ports([p for k, c in enumerate(cables) for p in ((c.a, idx[c.b], c_lev[k], ("c", k)),
                                                               (c.b, idx[c.a], c_lev[k], ("c", k)))],
                    idx, col_x, 30, 40)
    for k, c in enumerate(cables):
        ly = box_top - 20 - c_lev[k] * LEVEL_H
        xa, xb = port_x[(c.a, ("c", k))], port_x[(c.b, ("c", k))]
        add(Shape("line", (xa, box_top, xa, ly, xb, ly, xb, box_top), color=C_ETH, width=3, key=f"C:{c.a}|{c.b}",
                  tip=f"Ethernet cable {c.a} – {c.b}, {speed_text(m.speed)}" +
                      (" (not set: ring in the order of the Ethernet nodes)" if m.cables_assumed else "")))
    arrow_x = _ports([p for k, (a, b, _cp) in enumerate(arrows) for p in ((a, idx[b], a_lev[k], ("a", k)),
                                                                          (b, idx[a], a_lev[k], ("a", k)))],
                     idx, col_x, 60, 70, half=True)
    labels = []
    for k, (a, b, cp) in enumerate(arrows):
        ly = box_top - 20 - (n_c + a_lev[k]) * LEVEL_H
        xa, xb = arrow_x[(a, ("a", k))], arrow_x[(b, ("a", k))]
        tip = f"{hl.title}: {a} → {b} over Ethernet (end to end; the switches on the way forward it)"
        add(Shape("line", (xa, box_top, xa, ly, xb, ly, xb, box_top), color=cp.color, width=3.5, arrow=True,
                  key=PATH, tip=tip))
        labels.append(((xa + xb) / 2, ly, f"{a} → {b}", cp.color, tip))
    for lx, ly, text, color, tip in labels:      # on top of the lines
        w = text_w(text, 8, True) + 10
        add(Shape("rect", (lx - w / 2, ly - 8, lx + w / 2, ly + 8), fill="#ffffff", color=color, key=PATH, tip=tip))
        add(Shape("text", (lx, ly), text, color=color, size=8, bold=True, anchor="center", key=PATH, tip=tip))
    # boxes and buses
    bottom = box_top
    pos: dict = {}
    box_y: dict[str, float] = {}
    for d in cols:
        x0 = col_x[d.name]
        lines = _ecu_lines(d, COL_W - 24)
        extra = _path_box_lines(hl, d.name, COL_W - 24)
        h = 30 + LINE_H * (len(lines) + len(extra)) + 6
        hpc = d.role == HPC
        key = f"E:{d.name}"
        add(Shape("rect", (x0, box_top, x0 + COL_W, box_top + h), fill=C_HPC_FILL if hpc else C_ZONAL_FILL,
                  color=C_ETH if hpc else C_ETH_ZONE, width=2, tip=f"{d.name}: {'HPC' if hpc else 'zonal ECU'}",
                  key=key))
        add(Shape("text", (x0 + 10, box_top + 15), d.name, size=11, bold=True, key=key))
        add(Shape("text", (x0 + COL_W - 10, box_top + 15), "HPC" if hpc else "zonal ECU", color=C_GRAY,
                  anchor="e", key=key))
        for k, (t, color) in enumerate(lines):
            add(Shape("text", (x0 + 10, box_top + 34 + k * LINE_H), t, color=color, key=key))
        for k, (t, color) in enumerate(extra):
            add(Shape("text", (x0 + 10, box_top + 34 + (len(lines) + k) * LINE_H), t, color=color, bold=True,
                      key=PATH))
        box_y[d.name] = box_top + h
        y = _buses(add, d, x0, box_top + h, pos)
        bottom = max(bottom, y)
    if hl is not None:
        _apply_highlight(shapes, hl)
        for c in hl.copies:                       # the Ethernet node sends / receives it on these buses
            for e, b in c.trunks:
                if (e, b) in pos and e in box_y:
                    tx, ly0 = pos[(e, b)]
                    add(Shape("line", (tx, box_y[e], tx, ly0), color=c.color, width=4, key=PATH))
    # what is not in the picture
    y = bottom + 16
    for head, names, color in (("Ignored (not in the new network):", m.ignored, C_GRAY),
                               ("No place yet (2 Zonal network):", m.no_place, C_RED)):
        if names:
            for k, t in enumerate(_wrap(names, width - 2 * MARGIN, head)):
                add(Shape("text", (MARGIN, y + k * LINE_H), t, color=color))
            y += LINE_H * len(_wrap(names, width - 2 * MARGIN, head)) + 6
    for t in m.eth_problems:
        add(Shape("text", (MARGIN, y), "Ethernet: " + t, color=C_RED))
        y += LINE_H
    if m.old_lin:
        t = (f"LIN networks of the old gateway (routing table): {', '.join(m.old_lin)}. Add their LDF / ARXML in "
             f"the CAN Gateway window (2 Buses) to see them here.")
        add(Shape("text", (MARGIN, y), t, color=C_GRAY))
        y += LINE_H + 6
    if hl is not None:                            # the path in words (also in the SVG file)
        y += 6
        add(Shape("text", (MARGIN, y), f"Path of {hl.title}, per receiver:", bold=True, key=LEGEND))
        y += LINE_H + 2
        for t, color in hl.lines():
            add(Shape("text", (MARGIN, y), t, color=color, bold=not t.startswith(" "), key=LEGEND))
            y += LINE_H
        if hl.copies and any(c.arrows for c in hl.copies):
            add(Shape("text", (MARGIN, y + 4), "Over Ethernet the arrows go end to end: on the cables the switches "
                                               "of the nodes on the way forward the frames.", color=C_GRAY, size=8,
                      key=LEGEND))
            y += LINE_H + 4
    right = max((_right(s) for s in shapes), default=0)
    return Picture(max(width, right + MARGIN), y + MARGIN, shapes)


def _right(s: Shape) -> float:
    """Right end of shape *s* (texts: estimated)."""
    if s.kind != "text":
        return max(s.xy[0::2])
    w = text_w(s.text, s.size, s.bold)
    return s.xy[0] + (w if s.anchor == "w" else w / 2 if s.anchor == "center" else 0)


def _apply_highlight(shapes: list[Shape], hl: Highlight):
    """The path of the message in its colours, the rest faded."""
    keys: dict[str, tuple] = {}
    for c in hl.copies:
        for e in list(c.ecus) + [x for a in c.arrows for x in a]:
            keys.setdefault(f"E:{e}", (c.color, "ecu"))
        for e, b, nd in c.tx:
            keys.setdefault(f"N:{e}/{b}/{nd}", (c.color, "tx"))
        for e, b, nd in c.rx:
            keys.setdefault(f"N:{e}/{b}/{nd}", (c.color, "rx"))
        for e, b in c.buses:
            keys.setdefault(f"B:{e}/{b}", (c.color, "bus"))
    for s in shapes:
        if s.key in (LEGEND, PATH):
            continue
        hit = keys.get(s.key)
        if hit is None:
            s.color, s.fill = _fade(s.color), _fade(s.fill, 0.6) if s.fill not in ("", "#ffffff") else s.fill
            continue
        color, what = hit
        if what == "ecu":
            if s.kind == "rect":
                s.color, s.width = color, 3.5
        elif what == "bus":
            if s.kind == "line":
                s.color, s.width = color, s.width + 1.5
            else:
                s.color = color
        elif s.kind == "rect":                    # sender / receiver node
            s.fill, s.color, s.width = C_TX_FILL if what == "tx" else C_RX_FILL, color, 3
        elif s.kind == "line":
            s.color, s.width = color, 2.5
        else:
            s.bold = True


def _wrap_dots(items: list[str], width: float, first: str = "") -> list[str]:
    """*first* + items joined by '  ·  ' in lines of at most *width* pixels (8 pt)."""
    lines, cur = [], first
    for it in items:
        cand = it if not cur else f"{cur} {it}" if cur == first else f"{cur}  ·  {it}"
        if cur and cur != first and text_w(cand, 8) > width:
            lines.append(cur)
            cur = "    " + it
        else:
            cur = cand
    if cur:
        lines.append(cur)
    return lines


def _buses(add, d: DEcu, x0: float, y_box: float, pos: dict | None = None) -> float:
    """The buses of Ethernet node *d* below its box (x0, y_box = bottom of the box): a trunk down from the box and
    one comb per bus (a line per row of nodes, each node hanging from it). Returns the bottom; *pos*: (ecu, bus) ->
    (x of the trunk, y of the bus line)."""
    trunk, bx, right = x0 + 12, x0 + 28, x0 + COL_W
    y = y_box + 14
    last_line = None
    for b in d.buses:
        color = C_LIN if b.kind == "LIN" else C_FD if b.kind == "CAN FD" else C_CAN
        dash = b.kind == "LIN"
        key = f"B:{d.name}/{b.name}"
        add(Shape("text", (bx, y), b.name, color=C_RED if b.problems else color, size=10, bold=True, key=key,
                  tip=f"{b.name}: {b.kind}" + (f", {b.problems} problem(s)" if b.problems else "") +
                      (f", {b.warnings} warning(s)" if b.warnings else "") + " (3 New paths: bus checks)"))
        info = b.kind + (f" · {b.detail}" if b.detail else "")
        if b.problems:
            info += f" · {b.problems} problem(s)"
        elif b.warnings:
            info += f" · {b.warnings} warning(s)"
        add(Shape("text", (bx + text_w(b.name, 10, True) + 12, y), info, size=8, key=key,
                  color=C_RED if b.problems else C_ORANGE if b.warnings else C_GRAY))
        rows, cur, cx = [], [], x0 + 40
        for nd in b.nodes:
            w = text_w(nd.name) + 14
            if cur and cx + w > right - 4:
                rows.append(cur)
                cur, cx = [], x0 + 40
            cur.append((nd, cx, w))
            cx += w + NODE_GAP
        if cur:
            rows.append(cur)
        ly0 = last_line = y + 14
        if pos is not None:
            pos[(d.name, b.name)] = (trunk, ly0)
        if not rows:
            add(Shape("line", (trunk, ly0, x0 + 160, ly0), color=color, width=2, dash=dash, key=key))
            add(Shape("text", (x0 + 168, ly0), "(no node)", color=C_GRAY, size=8, key=key))
            y = ly0 + 26
            continue
        for k, row in enumerate(rows):
            ly = ly0 + k * ROW_H
            end = row[-1][1] + row[-1][2] + 6
            add(Shape("line", (trunk if k == 0 else bx, ly, end, ly), color=color, width=2, dash=dash, key=key))
            for nd, nx, w in row:
                mid = nx + w / 2
                nkey = f"N:{d.name}/{b.name}/{nd.name}"
                add(Shape("line", (mid, ly, mid, ly + 10), color=color, key=nkey))
                add(Shape("rect", (nx, ly + 10, nx + w, ly + 10 + NODE_H), fill=C_NODE_FILL,
                          color=C_MOVED if nd.moved else "#9e9e9e", width=2 if nd.moved else 1, tip=nd.tip, key=nkey))
                add(Shape("text", (mid, ly + 10 + NODE_H / 2), nd.name, anchor="center", tip=nd.tip, key=nkey))
        if len(rows) > 1:
            add(Shape("line", (bx, ly0, bx, ly0 + (len(rows) - 1) * ROW_H), color=color, width=2, dash=dash,
                      key=key))
        y = ly0 + len(rows) * ROW_H + 12
    if last_line is not None:
        add(Shape("line", (trunk, y_box, trunk, last_line), color="#555555", width=2, key=f"T:{d.name}"))
    return y


# ---------------------------------------------------------------------------- SVG
def to_svg(pic: Picture) -> str:
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{pic.width:.0f}" height="{pic.height:.0f}" '
           f'viewBox="0 0 {pic.width:.0f} {pic.height:.0f}" font-family="Segoe UI, Arial, sans-serif">']
    heads = sorted({s.color for s in pic.shapes if s.kind == "line" and s.arrow})
    if heads:
        out.append("<defs>" + "".join(
            f'<marker id="head{c.lstrip("#")}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="4" '
            f'markerHeight="4" orient="auto"><path d="M0,0 L10,5 L0,10 z" fill="{c}"/></marker>' for c in heads)
            + "</defs>")
    out.append('<rect width="100%" height="100%" fill="#ffffff"/>')
    for s in pic.shapes:
        tip = f"<title>{html.escape(s.tip)}</title>" if s.tip else ""
        if s.kind == "rect":
            x0, y0, x1, y1 = s.xy
            out.append(f'<rect x="{x0:.1f}" y="{y0:.1f}" width="{x1 - x0:.1f}" height="{y1 - y0:.1f}" rx="4" '
                       f'fill="{s.fill or "none"}" stroke="{s.color}" stroke-width="{s.width:g}">{tip}</rect>')
        elif s.kind == "line":
            pts = " ".join(f"{s.xy[i]:.1f},{s.xy[i + 1]:.1f}" for i in range(0, len(s.xy), 2))
            dash = ' stroke-dasharray="6 4"' if s.dash else ""
            head = f' marker-end="url(#head{s.color.lstrip("#")})"' if s.arrow else ""
            out.append(f'<polyline points="{pts}" fill="none" stroke="{s.color}" stroke-width="{s.width:g}"'
                       f'{dash}{head}>{tip}</polyline>')
        else:
            anchor = {"w": "start", "center": "middle", "e": "end"}[s.anchor]
            weight = ' font-weight="bold"' if s.bold else ""
            out.append(f'<text x="{s.xy[0]:.1f}" y="{s.xy[1]:.1f}" font-size="{s.size * 4 / 3:.1f}" '
                       f'fill="{s.color}" text-anchor="{anchor}" dominant-baseline="central"{weight} '
                       f'xml:space="preserve">{tip}{html.escape(s.text)}</text>')
    out.append("</svg>")
    return "\n".join(out) + "\n"


def write_svg(pic: Picture, path: str) -> str:
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(to_svg(pic))
    return path


def picture(cfg: MigrationConfig, rep: asis.FlowReport, plan: tobe.ToBe, network=None,
            channels: dict | None = None, message: str = "", signal: str = "") -> Picture:
    """The picture of the new network; *message* / *signal*: the one whose path is highlighted ('' = none)."""
    hl = highlight(cfg, rep, plan, signal, SIGNAL) if signal else highlight(cfg, rep, plan, message)
    return layout(model(cfg, rep, plan, network, channels), hl)


def network_of(cfg: MigrationConfig):
    """The network file of the CAN Gateway window that Generate files... wrote for *cfg* (its LIN buses), or None."""
    from ..topology.config import TopologyConfig
    from .generate import NETWORK_NAME, default_folder
    if not cfg.path:
        return None
    p = os.path.join(default_folder(cfg), NETWORK_NAME)
    if not os.path.isfile(p):
        return None
    try:
        return TopologyConfig.load(p)
    except Exception:                   # noqa: BLE001 - no LIN buses then
        return None
