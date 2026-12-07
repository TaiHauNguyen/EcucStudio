"""Message flow of the old (domain) network: where every CAN message starts, which gateway routes it, where it ends.

Inputs: the DBC files of the old network (one file per bus, the bus name is the DBC's DBName), the routing table of
the old central gateway (routing_table.py: a row routes a message or a signal from the network marked S to every
network marked D) and the gateway node name(s) in the DBC files (guessed when not given).

A message *instance* is one message on one bus.

* An instance that a node other than the gateway transmits starts a flow (origin = that node on that bus).
* An instance that the gateway transmits is
  - a copy made by a message routing row (not a flow of its own: a hop of the source's flow),
  - built from signals of other messages by signal routing rows (hops too; signals no row covers are the gateway's
    own signals, a flow of the gateway),
  - routed without a table row when it is a copy (the same CAN id and the same name, or the same signals) of a
    message another node sends on another bus (a hop "same CAN id", and a
    problem: the row is missing; only a note for a diagnostic / XCP message, whose routing is usually configured
    apart from the table; an NM message is never taken as routed),
  - else the gateway's own message (a flow whose origin is the gateway).
* A table row whose source network has no DBC file (a LIN bus, an Ethernet network) starts a flow from that network.
* Receivers are the signal receivers (and message receivers) of the DBC. The gateway is a destination of every
  message it receives in the old network: a gateway node among the receivers, and the gateway of the origin bus for
  every application message it routes (it receives it to route it, also when the DBC does not list it). In the zonal
  network the HPC that replaces the old gateway gets all of them.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

from .. import dbcread, routing_table

CAN, LIN, ETH = "CAN", "LIN", "Ethernet"
MESSAGE, SIGNAL, SAME_ID = "message", "signal", "same CAN id"
APP, NM, DIAG, XCP = "App", "NM", "Diag", "XCP"
_NM_NAME = re.compile(r"(?i)(^|_)nm(_|\d|$)")
_DIAG_NAME = re.compile(r"(?i)(diag|(^|_)uds(_|$)|(^|_)obd(_|$))")
_XCP_NAME = re.compile(r"(?i)(^|_)(xcp|ccp)")


def network_kind(name: str) -> str:
    up = name.upper()
    return ETH if "ETH" in up else LIN if "LIN" in up else CAN


def message_kind(m: dbcread.Message) -> str:
    if m.nm or _NM_NAME.search(m.name):
        return NM
    if m.diag or _DIAG_NAME.search(m.name):
        return DIAG
    if _XCP_NAME.search(m.name):
        return XCP
    return APP


@dataclass
class Bus:
    name: str
    path: str
    db: dbcread.Database
    column: str = ""                # network column of the routing table, '' = none
    column_by_user: bool = False
    gateways: list[str] = field(default_factory=list)     # gateway nodes in this DBC file


@dataclass
class Hop:
    """One routing step of the gateway: a message (or some of its signals) from one bus to another."""
    gateway: str
    src_bus: str
    src_msg: str
    dst_bus: str                    # bus name, or the network column when it has no DBC file
    dst_msg: str
    dst_id: str = ""
    kind: str = MESSAGE             # MESSAGE | SIGNAL | SAME_ID
    signals: list[str] = field(default_factory=list)
    rows: list[str] = field(default_factory=list)
    receivers: list[str] = field(default_factory=list)
    external: bool = False          # the destination network has no DBC file: receivers unknown
    parent: int = -1                # hop this one continues (-1: from the origin)

    @property
    def text(self) -> str:
        t = f"{self.src_bus} -> {self.dst_bus}"
        if self.dst_msg != self.src_msg:
            t += f" as {self.dst_msg}"
        if self.kind == SIGNAL:
            t += f" (signal{'s' if len(self.signals) > 1 else ''} {', '.join(self.signals)})"
        elif self.kind == SAME_ID:
            t += " (same CAN id, no table row)"
        return (f"{self.gateway}: " if self.gateway else "") + t


@dataclass
class Leg:
    """One destination of a flow: a node on a bus, reached directly or through gateway hops."""
    node: str                       # '' = receivers unknown (network without DBC file)
    bus: str
    message: str                    # name of the message on that bus
    hops: list[Hop] = field(default_factory=list)
    uses: bool = False              # the gateway node itself uses the message

    @property
    def via(self) -> str:
        return " ; ".join(h.text for h in self.hops)

    @property
    def signals(self) -> list[str]:
        return list(self.hops[-1].signals) if self.hops and self.hops[-1].kind == SIGNAL else []


@dataclass
class Flow:
    origin_bus: str                 # bus, or the network column (LIN / Ethernet / CAN without DBC file)
    message: str
    can_id: int | None = None
    extended: bool = False
    origin_nodes: list[str] = field(default_factory=list)   # [] = unknown
    origin_kind: str = CAN
    kind: str = APP                 # APP | NM | DIAG | XCP
    own: bool = False               # the gateway's own message (or own signals of a gateway message)
    own_signals: list[str] = field(default_factory=list)    # own part of a gateway message built by signal routing
    length: int | None = None
    cycle_ms: int | None = None
    fd: bool = False
    local: list[str] = field(default_factory=list)          # receivers on the origin bus
    gateway_uses: list[str] = field(default_factory=list)   # gateway nodes that receive it (DBC, or routing it)
    hops: list[Hop] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def id_text(self) -> str:
        if self.can_id is None:
            return ""
        return f"0x{self.can_id:08X}" if self.extended else f"0x{self.can_id:03X}"

    @property
    def from_text(self) -> str:
        if self.origin_kind != CAN:
            return f"{self.origin_kind} {self.origin_bus}"
        return f"{', '.join(self.origin_nodes) or '?'} @ {self.origin_bus}"

    @property
    def routed(self) -> bool:
        return bool(self.hops)

    def chain(self, i: int) -> list[Hop]:
        out = []
        while i >= 0 and len(out) <= len(self.hops):
            out.append(self.hops[i])
            i = self.hops[i].parent
        return out[::-1]

    def legs(self) -> list[Leg]:
        out = [Leg(n, self.origin_bus, self.message) for n in self.local]
        for i, h in enumerate(self.hops):
            hops = self.chain(i)
            if h.external or not h.receivers:
                if h.external:
                    out.append(Leg("", h.dst_bus, h.dst_msg, hops))
                continue
            out += [Leg(n, h.dst_bus, h.dst_msg, hops) for n in h.receivers]
        out += [Leg(g, self.origin_bus, self.message, uses=True) for g in self.gateway_uses]   # the old gateway's own
        return out

    @property
    def to_text(self) -> str:
        seen = []
        for leg in self.legs():
            t = f"{leg.node or '?'} @ {leg.bus}" + (" (receives it)" if leg.uses else "")
            if t not in seen:
                seen.append(t)
        return ", ".join(seen)

    @property
    def via_text(self) -> str:
        return " ; ".join(h.text for h in self.hops)


@dataclass
class TableNetwork:
    column: str
    kind: str
    bus: str = ""                   # bus (DBC file) of the column, '' = none
    as_source: int = 0
    as_dest: int = 0


def flow_signals(rep: "FlowReport", f: Flow) -> list[str]:
    """Signal names of the message of flow *f* on every bus it is on (origin bus and each hop), for the search."""
    out = {}
    for bus, msg in [(f.origin_bus, f.message)] + [(h.dst_bus, h.dst_msg) for h in f.hops]:
        b = rep.bus(bus)
        m = next((x for x in b.db.messages if x.name == msg), None) if b is not None and b.db is not None else None
        if m is not None:
            out.update(dict.fromkeys(x.name for x in m.signals))
    return list(out)


@dataclass
class FlowReport:
    buses: list[Bus] = field(default_factory=list)
    gateways: list[str] = field(default_factory=list)
    gateways_guessed: bool = False
    table: routing_table.RoutingTable | None = None
    networks: list[TableNetwork] = field(default_factory=list)
    flows: list[Flow] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)       # not tied to one message (files, table rows, columns)
    infos: list[str] = field(default_factory=list)
    hpc_use: object = None          # appio.AppUse: the messages the HPC software uses (BSW IO list), None = no list
    hpc_error: str = ""             # the BSW IO list could not be read

    def bus(self, name: str) -> Bus | None:
        return next((b for b in self.buses if b.name == name), None)

    def counts(self) -> dict:
        f = self.flows
        return {"messages": len(f), "routed": sum(1 for x in f if x.routed),
                "local": sum(1 for x in f if not x.routed and not x.own and x.origin_kind == CAN),
                "gateway": sum(1 for x in f if x.own), "external": sum(1 for x in f if x.origin_kind != CAN),
                "problems": sum(1 for x in f if x.problems) + len(self.problems)}

    def summary(self) -> str:
        c = self.counts()
        return (f"{c['messages']} messages: {c['routed']} routed by the gateway, {c['local']} only on their bus, "
                f"{c['gateway']} from the gateway itself, {c['external']} from a network without DBC file "
                f"(LIN, Ethernet); {c['problems']} problem(s)")


# ---------------------------------------------------------------------------- reading
def load_dbc(path: str, cache: dict | None = None) -> dbcread.Database:
    st = os.stat(path)
    key = (os.path.normcase(os.path.abspath(path)), st.st_mtime_ns, st.st_size)
    if cache is not None and key in cache:
        return cache[key]
    db = dbcread.load(path)
    if cache is not None:
        cache[key] = db
    return db


def _key(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def match_column(networks: list[str], names) -> str:
    """The network column named like one of *names* (case and _ - ignored), else the one equal to a single word of
    them; '' when there is none or more than one."""
    cols = {_key(n): n for n in networks}
    for name in names:
        if name and _key(name) in cols:
            return cols[_key(name)]
    words = {_key(w) for name in names if name for w in re.split(r"[^A-Za-z0-9]+", name) if w}
    hits = [n for k, n in cols.items() if k in words]
    return hits[0] if len(hits) == 1 else ""


def _find(db: dbcread.Database, name: str, can_id: int | None) -> dbcread.Message | None:
    m = next((x for x in db.messages if x.name == name), None)
    if m is None and name:
        m = next((x for x in db.messages if x.name.lower() == name.lower()), None)
    if m is None and can_id is not None:
        hits = [x for x in db.messages if x.can_id == can_id]
        m = hits[0] if len(hits) == 1 else None
    return m


def guess_gateways(buses: list[Bus], table, columns: dict) -> list[str]:
    """Gateway node(s): per bus the node that transmits most of the messages the table routes to that bus. A bus the
    table routes nothing to (often the diagnostic bus): the node that sends there the most copies of messages another
    node sends on another bus (same CAN id). Without a table (or no hit) the node found in the most DBC files (at least
    two)."""
    found = []
    rest = []
    if table is not None:
        for b in buses:
            col = columns.get(b.name)
            count: dict[str, int] = {}
            for r in (table.rows if col else []):
                if col in r.dests and not r.problems:
                    m = _find(b.db, r.target_msg, r.dst_id)
                    for s in (m.senders if m else []):
                        count[s] = count.get(s, 0) + 1
            if count:
                best = max(count.values())
                found += [n for n, c in count.items() if c == best and n not in found]
            else:
                rest.append(b)
    if found:
        for b in rest:
            n = _copy_sender(b, buses, set(found))
            if n and n not in found:
                found.append(n)
        return found
    seen: dict[str, int] = {}
    for b in buses:
        for n in b.db.nodes:
            seen[n] = seen.get(n, 0) + 1
    if not seen:
        return []
    most = max(seen.values())
    return [n for n, c in seen.items() if c == most] if most >= 2 else []


def _copy_sender(bus: Bus, buses: list[Bus], gws: set) -> str:
    """The node of `bus` that sends the most messages (at least two) whose CAN id another node, not a known gateway,
    sends on another bus: the gateway of a bus the routing table does not route to. '' when there is none."""
    origin: dict[tuple, list] = {}
    for b in buses:
        if b is bus:
            continue
        for m in b.db.messages:
            origin.setdefault((m.can_id, m.extended), []).append(m)
    count: dict[str, int] = {}
    for m in bus.db.messages:
        if message_kind(m) == NM:
            continue
        src = {s for x in origin.get((m.can_id, m.extended), []) if _is_copy(m, x) for s in x.senders if s not in gws}
        for s in m.senders:
            if s not in gws and src - {s}:
                count[s] = count.get(s, 0) + 1
    if not count:
        return ""
    best = max(count.values())
    hits = [n for n, c in count.items() if c == best]
    return hits[0] if best >= 2 and len(hits) == 1 else ""


# ---------------------------------------------------------------------------- analysis
@dataclass
class _Route:
    row: routing_table.TableRow
    src: tuple                      # (bus or network, message name)
    dst: tuple
    kind: str
    signal: str = ""                # destination signal (signal routing)
    external: bool = False


def analyze(dbc_paths: list[str], table_path: str = "", gateways: list[str] | None = None,
            columns: dict | None = None, cache: dict | None = None) -> FlowReport:
    rep = FlowReport()
    # --- DBC files: one per bus
    for p in dbc_paths:
        try:
            db = load_dbc(p, cache)
        except (OSError, RuntimeError, ValueError) as exc:
            rep.problems.append(f"{os.path.basename(p)}: {exc}")
            continue
        other = rep.bus(db.name)
        if other is not None:
            rep.problems.append(f"{os.path.basename(p)} and {os.path.basename(other.path)} are both the bus "
                                f"{db.name} (DBName): only {os.path.basename(other.path)} is used")
            continue
        rep.buses.append(Bus(db.name, os.path.abspath(p), db))
    # --- routing table
    table = None
    if table_path:
        try:
            table = routing_table.read(table_path)
        except (OSError, ValueError, RuntimeError) as exc:
            rep.problems.append(f"routing table {os.path.basename(table_path)}: {exc}")
    rep.table = table
    if table is not None:
        rep.problems += [f"routing table: {w}" for w in table.warnings]
    _columns(rep, table, dict(columns or {}))
    col_bus = {b.column: b for b in rep.buses if b.column}
    # --- gateway nodes
    gw = [g.strip() for g in (gateways or []) if g and g.strip()]
    if not gw:
        gw = guess_gateways(rep.buses, table, {b.name: b.column for b in rep.buses})
        rep.gateways_guessed = bool(gw)
    rep.gateways = gw
    gwset = set(gw)
    for b in rep.buses:
        b.gateways = [n for n in b.db.nodes if n in gwset]
    if not gw:
        rep.problems.append("No gateway node: enter the gateway node name of the DBC files")
    elif not any(b.gateways for b in rep.buses):
        rep.problems.append(f"The gateway node {', '.join(gw)} is in none of the DBC files")
    routes = _routes(rep, table, col_bus) if table is not None else []
    _flows(rep, routes, gwset)
    return rep


def _columns(rep: FlowReport, table, columns: dict):
    nets = table.networks if table is not None else []
    used: dict[str, str] = {}
    for b in rep.buses:
        want = columns.get(b.name, "")
        if want:
            hit = next((n for n in nets if n.lower() == want.lower()), "")
            b.column, b.column_by_user = hit, True
            if not hit and table is not None:
                rep.problems.append(f"bus {b.name}: the routing table has no network column {want}")
        elif table is not None:
            b.column = match_column(nets, (b.name, os.path.splitext(os.path.basename(b.path))[0]))
        if b.column:
            if b.column in used:
                rep.problems.append(f"buses {used[b.column]} and {b.name} both use the network column {b.column}")
                b.column = ""
            else:
                used[b.column] = b.name
    if table is None:
        return
    for n in nets:
        rep.networks.append(TableNetwork(n, network_kind(n), used.get(n, ""),
                                         sum(1 for r in table.rows if r.source == n),
                                         sum(1 for r in table.rows if n in r.dests)))
    for b in rep.buses:
        if not b.column:
            rep.problems.append(f"bus {b.name}: no network column of the routing table found; choose it "
                                f"(Table column)")
    for tn in rep.networks:
        if tn.bus or not (tn.as_source or tn.as_dest):
            continue
        what = f"{tn.as_source + tn.as_dest} row(s) use it"
        if tn.kind == CAN:
            rep.problems.append(f"network {tn.column}: no DBC file ({what})")
        else:
            rep.infos.append(f"{tn.kind} network {tn.column}: no DBC file, not analyzed in detail ({what})")


def _routes(rep: FlowReport, table, col_bus: dict) -> list[_Route]:
    out = []
    for r in table.rows:
        if r.problems:
            rep.problems.append(f"routing table {r.label}: {'; '.join(r.problems)}")
            continue
        sb = col_bus.get(r.source)
        if sb is not None:
            m = _find(sb.db, r.src_msg, r.src_id)
            if m is None:
                rep.problems.append(f"routing table {r.label}: message {r.src_msg} is not in the DBC file of bus "
                                    f"{sb.name}")
                src = (sb.name, r.src_msg)
            else:
                src = (sb.name, m.name)
                if r.routing == routing_table.SIGNAL and not any(s.name == r.signal for s in m.signals):
                    rep.problems.append(f"routing table {r.label}: signal {r.signal} is not in message {m.name} "
                                        f"of bus {sb.name}")
        else:
            src = (r.source, r.src_msg)
        for d in r.dests:
            db_ = col_bus.get(d)
            if db_ is None:
                out.append(_Route(r, src, (d, r.target_msg), r.routing, r.target_signal, external=True))
                continue
            m = _find(db_.db, r.target_msg, r.dst_id)
            if m is None:
                rep.problems.append(f"routing table {r.label}: message {r.target_msg} is not in the DBC file of bus "
                                    f"{db_.name}")
                out.append(_Route(r, src, (db_.name, r.target_msg), r.routing, r.target_signal, external=True))
                continue
            out.append(_Route(r, src, (db_.name, m.name), r.routing, r.target_signal))
    return out


def _flows(rep: FlowReport, routes: list[_Route], gwset: set):
    inst = {(b.name, m.name): m for b in rep.buses for m in b.db.messages}
    copies = {rt.dst: rt for rt in routes if rt.kind == routing_table.MESSAGE and not rt.external}
    covered: dict[tuple, set] = {}
    for rt in routes:
        if rt.kind == routing_table.SIGNAL and not rt.external:
            covered.setdefault(rt.dst, set()).add(rt.signal)
    flows: dict[tuple, Flow] = {}
    inferred: list[tuple] = []                  # (source key, destination key)

    def new_flow(key, m: dbcread.Message | None, origin_nodes, kind=CAN, own=False) -> Flow:
        f = Flow(key[0], key[1], origin_nodes=list(origin_nodes), origin_kind=kind, own=own)
        if m is not None:
            f.can_id, f.extended, f.length, f.cycle_ms, f.fd = m.can_id, m.extended, m.length, m.cycle_ms, m.fd
            f.kind = message_kind(m)
        flows[key] = f
        return f

    for b in rep.buses:
        for m in b.db.messages:
            key = (b.name, m.name)
            gw_tx = [s for s in m.senders if s in gwset]
            others = [s for s in m.senders if s not in gwset]
            if others or not gw_tx:
                f = new_flow(key, m, others)
                if not others:
                    f.problems.append("no transmitter in the DBC file")
                continue
            if key in copies:
                continue
            cov = covered.get(key, set())
            own = [s.name for s in m.signals if s.name not in cov]
            if cov and not own:
                continue
            if not cov and message_kind(m) != NM:      # network management is never routed
                src = _same_id(rep, b, m, gwset)
                if src is not None:
                    inferred.append((src, key))
                    continue
            f = new_flow(key, m, gw_tx, own=True)
            if cov:
                f.own_signals = own
                f.notes.append(f"the gateway builds it: signal(s) {', '.join(sorted(cov))} by signal routing, "
                               f"{', '.join(own)} its own")

    hop_of: dict[tuple, tuple] = {}             # destination key of a message copy -> (flow, hop index)
    signal_hop: dict[tuple, tuple] = {}         # (source key, destination key) -> (flow, hop index)

    def origin(key, depth=0) -> tuple[Flow, int]:
        if key in flows:
            return flows[key], -1
        if key in hop_of:
            return hop_of[key]
        rt = copies.get(key)
        if rt is not None and depth < 20:
            return add_hop(rt, depth + 1)
        m = inst.get(key)
        if m is not None:                        # a gateway message built by signal routing, routed again
            f = new_flow(key, m, [s for s in m.senders if s in gwset], own=True)
            f.notes.append("built by the gateway from routed signals, then routed again")
            return f, -1
        kind = network_kind(key[0]) if rep.bus(key[0]) is None else CAN
        f = new_flow(key, None, [], kind=kind)
        if kind == CAN:
            f.problems.append("source not found in the DBC files")
        return f, -1

    def gateway_of(dst_key, src_bus: str = "") -> str:
        """The gateway node that sends on the destination bus; for a network without DBC file (LIN …) the one of the
        source bus."""
        m = inst.get(dst_key)
        tx = [s for s in (m.senders if m else []) if s in gwset]
        b = rep.bus(dst_key[0]) or rep.bus(src_bus)
        return ", ".join(tx or (b.gateways if b else []) or sorted(gwset))

    def add_hop(rt: _Route, depth=0) -> tuple[Flow, int]:
        if rt.kind == routing_table.MESSAGE and rt.dst in hop_of:
            f, i = hop_of[rt.dst]
            if rt.row.label not in f.hops[i].rows:
                f.hops[i].rows.append(rt.row.label)
            return f, i
        f, parent = origin(rt.src, depth)
        if f.can_id is None and rt.row.src_id is not None:     # source without DBC message: the table's id
            f.can_id = rt.row.src_id
        if rt.kind == routing_table.SIGNAL and (rt.src, rt.dst) in signal_hop:
            f, i = signal_hop[(rt.src, rt.dst)]
            h = f.hops[i]
            if rt.signal not in h.signals:
                h.signals.append(rt.signal)
            if rt.row.label not in h.rows:
                h.rows.append(rt.row.label)
            return f, i
        m = inst.get(rt.dst)
        h = Hop(gateway_of(rt.dst, rt.src[0]), rt.src[0], rt.src[1], rt.dst[0], rt.dst[1],
                dst_id=(m.id_text if m else (f"0x{rt.row.dst_id:X}" if rt.row.dst_id is not None else "")),
                kind=rt.kind, rows=[rt.row.label], external=rt.external, parent=parent,
                signals=[rt.signal] if rt.kind == routing_table.SIGNAL else [])
        f.hops.append(h)
        i = len(f.hops) - 1
        if rt.kind == routing_table.MESSAGE:
            hop_of[rt.dst] = (f, i)
        else:
            signal_hop[(rt.src, rt.dst)] = (f, i)
        return f, i

    for rt in routes:
        add_hop(rt)
    for src, dst in inferred:
        f, parent = origin(src)
        m = inst[dst]
        h = Hop(gateway_of(dst), src[0], src[1], dst[0], dst[1], dst_id=m.id_text, kind=SAME_ID, parent=parent)
        f.hops.append(h)
        hop_of[dst] = (f, len(f.hops) - 1)
        if f.kind == APP:
            f.problems.append(f"the gateway sends {m.name} ({m.id_text}) on {dst[0]} but the routing table has no "
                              f"row for it (taken as routed from {src[0]})")
        else:       # diagnostic / XCP routing is usually configured apart from the routing table
            f.notes.append(f"{f.kind}: routed to {dst[0]} without a routing table row (same CAN id)")

    # receivers
    for f in flows.values():
        m = inst.get((f.origin_bus, f.message))
        if m is not None:
            rx = _receivers(m, (f.own_signals or None) if f.own else None)
            f.local = [n for n in rx if n not in gwset and n not in f.origin_nodes]
            if not f.own and (not f.hops or f.kind == APP):    # NM / diagnostic / XCP: only when not routed
                f.gateway_uses = [n for n in rx if n in gwset and n not in f.origin_nodes]
                if f.hops and not f.gateway_uses:   # the gateway receives what it routes, listed in the DBC or not
                    b = rep.bus(f.origin_bus)
                    name = (next(iter(b.gateways if b is not None else []), "") or
                            next(iter(f.hops[0].gateway.split(", ")), "") or next(iter(gw), ""))
                    f.gateway_uses = [name] if name else []
        for h in f.hops:
            if h.external:
                continue
            dm = inst.get((h.dst_bus, h.dst_msg))
            if dm is None:
                continue
            if h.kind == SIGNAL:
                missing = [s for s in h.signals if not any(x.name == s for x in dm.signals)]
                for s in missing:
                    f.problems.append(f"signal {s} is not in message {dm.name} of bus {h.dst_bus}")
                rx = _receivers(dm, [s for s in h.signals if s not in missing] or None)
            else:
                rx = _receivers(dm)
            h.receivers = [n for n in rx if n not in gwset]
            if not h.receivers:
                f.notes.append(f"routed to {h.dst_bus} but no node receives {dm.name} there")
        if f.origin_kind == CAN and not f.legs():
            f.notes.append("no receiver")
    rep.flows = sorted(flows.values(), key=lambda x: (x.origin_kind != CAN, x.origin_bus.lower(), x.extended,
                                                      x.can_id if x.can_id is not None else 1 << 30, x.message))


def _receivers(m: dbcread.Message, signals: list[str] | None = None) -> list[str]:
    if signals is None:
        return list(m.receivers)
    want = set(signals)
    return sorted({r for s in m.signals if s.name in want for r in s.receivers})


def _is_copy(m: dbcread.Message, x: dbcread.Message) -> bool:
    """*m* on one bus looks like a copy of *x* on another: the same CAN id and the same name, or renamed with the same
    signals. A CAN id is unique per bus only: another message with that id on another bus is no copy."""
    if m.can_id != x.can_id or m.extended != x.extended:
        return False
    if m.name.lower() == x.name.lower():
        return True
    sigs = {s.name for s in m.signals}
    return bool(sigs) and sigs == {s.name for s in x.signals}


def _same_id(rep: FlowReport, bus: Bus, m: dbcread.Message, gwset: set) -> tuple | None:
    """Source of a gateway message without a table row: the message a node other than the gateway sends on another
    bus that this one is a copy of (the same name first); None when there is none."""
    hits = []
    for b in rep.buses:
        if b is bus:
            continue
        for x in b.db.messages:
            if _is_copy(m, x) and any(s not in gwset for s in x.senders):
                hits.append((x.name != m.name, b.name, x.name))
    if not hits:
        return None
    hits.sort()
    return hits[0][1], hits[0][2]


# ---------------------------------------------------------------------------- tables for the views and the report
FLOW_COLUMNS = ("CAN ID", "Message", "Type", "From node", "From bus", "Routed by the gateway", "To (node @ bus)",
                "Cycle ms", "Length", "Table rows", "Problems", "Note")
PATH_COLUMNS = ("CAN ID", "Message", "Type", "From node", "From bus", "Via", "To node", "To bus",
                "Message on that bus", "Signals", "Routing")
BUS_COLUMNS = ("Bus", "DBC file", "Routing table column", "Gateway node", "Nodes", "Messages", "CAN FD", "Baudrate")
NETWORK_COLUMNS = ("Network column", "Kind", "Bus (DBC file)", "Rows as source", "Rows as destination")


def _origin_cells(f: Flow) -> tuple[str, str]:
    if f.origin_kind != CAN:
        return f"({f.origin_kind})", f.origin_bus
    return ", ".join(f.origin_nodes) or "?", f.origin_bus


def flow_rows(rep: FlowReport) -> list[tuple]:
    out = []
    for f in rep.flows:
        node, bus = _origin_cells(f)
        rows = []
        for h in f.hops:
            rows += [r for r in h.rows if r not in rows]
        out.append((f.id_text, f.message, f.kind + (" (gateway)" if f.own else ""), node, bus, f.via_text,
                    f.to_text, f.cycle_ms or "", f.length or "", ", ".join(rows), "; ".join(f.problems),
                    "; ".join(f.notes)))
    return out


def path_rows(rep: FlowReport) -> list[tuple]:
    out = []
    for f in rep.flows:
        node, bus = _origin_cells(f)
        for leg in f.legs():
            routing = "the gateway receives it" if leg.uses else leg.hops[-1].kind if leg.hops else "direct"
            out.append((f.id_text, f.message, f.kind, node, bus, leg.via, leg.node or "?", leg.bus, leg.message,
                        ", ".join(leg.signals), routing))
    return out


def bus_rows(rep: FlowReport) -> list[tuple]:
    return [(b.name, b.path, b.column + (" (chosen)" if b.column_by_user and b.column else ""),
             ", ".join(b.gateways), len(b.db.nodes), len(b.db.messages), "yes" if b.db.has_fd else "",
             b.db.baudrate or "") for b in rep.buses]


def network_rows(rep: FlowReport) -> list[tuple]:
    return [(n.column, n.kind, n.bus, n.as_source, n.as_dest) for n in rep.networks]


def problem_rows(rep: FlowReport) -> list[tuple]:
    out = [("", p) for p in rep.problems]
    for f in rep.flows:
        out += [(f"{f.message} @ {f.origin_bus}", p) for p in f.problems]
    return out
