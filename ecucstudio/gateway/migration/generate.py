"""Zonal migration, step 3: the files of the new network, made from the old network (asis.py) and the new paths
(tobe.py). They are the input of the CAN Gateway main window (run.bat gateway), which generates the gateway file of
each zonal ECU for DaVinci.

For every CAN bus of a zonal ECU (the HPC is not generated):

* **a DBC file**: the nodes on the bus and the zonal ECU (it takes the place of the old gateway and sends for the
  nodes merged into it). Messages:
  - what the nodes on the bus send, received by the nodes still on the bus; the zonal ECU receives what has to leave
    the bus (to another bus, another Ethernet node, a merged node, the old gateway that used it);
  - what the zonal ECU sends there: routed from another bus or Ethernet node, sent by the software of a merged node,
    the old gateway's own messages (now from the HPC), messages the old gateway built from signals.
  A message keeps CAN id, layout, attributes, comments and value tables of the old DBC file it comes from (for a
  message the zonal ECU sends: the file of the receiver's old bus). The header of the file (attribute definitions,
  network attributes) is the one of the old bus the new bus is made from; DBName is the new bus name.
* **one routing table** (the customer's format, one network column per new CAN bus): the routes between the CAN buses
  of the zonal ECUs, inside one zonal ECU (CAN -> CAN) or from one to another (over Ethernet): a message row, or
  signal rows where the old gateway built a message from routed signals.
* **one network file** of the CAN Gateway main window: the HPC and the zonal ECUs (addresses from the Ethernet node
  table), each zonal ECU with its DBC files, and the routing table. Its rules: what a zonal ECU receives also goes to
  the Ethernet nodes that need it (the HPC, another zonal ECU; a message for another zonal ECU also goes to the HPC,
  with the BSW IO list of the HPC software only when the HPC needs it: "also_to_default_peer": false);
  what only the software of its merged nodes (App, Com RX) or its other CAN buses (CAN->CAN) use is not sent on
  Ethernet ("ethernet": false). What it sends comes from the HPC unless the routing table names another source. Per
  message: sent by the software of a node merged into the ECU -> not routed (App, Com TX); from a node merged into
  another zonal ECU -> from that ECU; from a LIN network -> not routed yet.

The network file also lists, per zonal ECU, the **Com PDUs on Ethernet** of the nodes merged into it (what their
software sends to / receives from another Ethernet node), with the DBC files of the old network that define them: the
CAN Gateway window writes them into the ECU's file next to its gateway (gateway/ethcom.py; a zonal ECU without CAN bus
gets a file with only them). They match the gateway of the other zonal ECUs: a message a zonal ECU sends on CAN for a
node merged into another one comes from that ECU's Com (same frame, header id = CAN id), a message it routes to a node
merged into another one goes to that ECU's Com.

Not made here: LIN, the HPC.
"""
from __future__ import annotations

import collections
import os
import re
from dataclasses import dataclass, field

from .. import dbcread, routing_table
from ..dbcmerge import core
from ..dbcmerge import move as dbcmove
from . import asis, tobe
from .config import HPC, ZONAL, MigrationConfig

TABLE_NAME = "RoutingTable_zonal.xlsx"
NETWORK_NAME = "ZonalNetwork.json"
REPORT_NAME = "ZonalNetwork_report.xlsx"
DIAGRAM_NAME = "ZonalNetwork_diagram.svg"

MARK = "migration"          # in a message override the generator wrote (replaced when the files are made again)
_BUS_KEEP = ("channel", "bus", "new_channel", "baudrate", "fd_baudrate", "rx", "tx", "include_nm", "include_diag")
_EV_STMT = re.compile(r'(EV_|ENVVAR_DATA_|EV_DATA_)\b|BA_\s+"[^"]*"\s+EV_|BA_REL_\s+"[^"]*"\s+BU_EV_REL_|CM_\s+EV_')
_DBNAME = re.compile(r'(BA_\s+"DBName"\s+")([^"]*)(".*)', re.S)
_BUSTYPE = re.compile(r'(BA_\s+"BusType"\s+")([^"]*)(".*)', re.S)


@dataclass
class Frame:
    """A message on a CAN bus of the new network."""
    bus: str                        # new CAN bus
    name: str
    source_bus: str                 # old bus whose DBC file defines it
    can_id: int
    extended: bool
    length: int
    fd: bool
    kind: str                       # App | NM | Diag | XCP
    senders: list[str]
    receivers: dict                 # signal -> [node]
    signals: list[str] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)    # where it comes from (texts)
    com: list[str] = field(default_factory=list)        # merged nodes whose software sends it (no route)
    eth_from: str = ""              # Ethernet node it comes from when not the HPC (Com TX on Ethernet there)
    later: str = ""                 # comes from a network without DBC file (LIN): not routed yet
    eth_to: list[str] = field(default_factory=list)     # zonal ECUs whose merged nodes receive it (Com RX on ETH)
    notes: list[str] = field(default_factory=list)
    eth_from_nodes: list[str] = field(default_factory=list)   # merged nodes of eth_from that send it
    eth_from_notes: list[str] = field(default_factory=list)   # about the Com TX at eth_from (built message ...)
    eth_from_origin: str = ""       # old bus the message itself was sent on in the old network (header id of the Com
                                    # TX at eth_from): the bus of the original for a copy, its own for a built message
    eth_to_nodes: dict = field(default_factory=dict)           # zonal ECU of eth_to -> its merged receivers
    # where a message the zonal ECU receives goes (from the new paths): it is sent on Ethernet only when an Ethernet
    # node needs it; what only the ECU's own software or its other CAN buses use stays in the ECU
    app_rx: list[str] = field(default_factory=list)     # merged nodes of the zonal ECU that receive it (Com RX on CAN)
    eth_need: list[str] = field(default_factory=list)   # Ethernet nodes that need it (HPC, other zonal ECU)
    can_to: list[str] = field(default_factory=list)     # other CAN buses of the zonal ECU it goes to (CAN->CAN)
    later_to: list[str] = field(default_factory=list)   # LIN networks it goes to (later)

    @property
    def raw_id(self) -> int:
        return self.can_id | (0x80000000 if self.extended else 0)

    @property
    def id_text(self) -> str:
        return f"0x{self.can_id:08X}" if self.extended else f"0x{self.can_id:03X}"

    @property
    def sender_text(self) -> str:
        return ", ".join(self.senders)

    @property
    def receiver_list(self) -> list[str]:
        return core._uniq(r for rs in self.receivers.values() for r in rs)


@dataclass
class NewRow:
    """A row of the new routing table."""
    routing: str                    # routing_table.MESSAGE | SIGNAL
    src_bus: str
    src_msg: str
    src_id: int
    src_fd: bool
    dst_msg: str
    dst_id: int
    dst_fd: bool
    signal: str = ""
    dst_signal: str = ""
    dests: list[str] = field(default_factory=list)
    note: str = ""


@dataclass
class EthCom:
    """A Com PDU on Ethernet of nodes merged into a zonal ECU (its software sends / receives the message)."""
    ecu: str
    action: str                     # tobe.A_TX_ETH | tobe.A_RX_ETH
    message: str
    can_id: str
    old_bus: str                    # old bus whose DBC file defines it (converter names: <message>_o<old_bus>)
    length: int = 0                 # in that DBC file
    peers: list[str] = field(default_factory=list)       # TX: receiving Ethernet nodes; RX: the sending one
    nodes: list[str] = field(default_factory=list)       # merged nodes that send / receive it
    notes: list[str] = field(default_factory=list)
    origin_bus: str = ""            # TX: old bus the message itself was sent on in the old network (the channel of
                                    # the header id, one for every receiver)

    @property
    def direction(self) -> str:
        return "TX" if self.action == tobe.A_TX_ETH else "RX"

    def row(self) -> dict:
        """The entry in EcuNode.com of the network file."""
        return {"message": self.message, "direction": self.direction, "bus": self.old_bus, "can_id": self.can_id,
                "length": self.length, "peers": list(self.peers), "nodes": list(self.nodes),
                "note": "; ".join(self.notes)}


@dataclass
class Generation:
    folder: str = ""
    buses: list = field(default_factory=list)            # NewBus of the zonal ECUs
    frames: dict = field(default_factory=dict)           # bus -> {name: Frame}
    nodes: dict = field(default_factory=dict)            # bus -> [node] (the zonal ECU last)
    origin: dict = field(default_factory=dict)           # (bus, node) -> old bus of the node
    base: dict = field(default_factory=dict)             # bus -> old bus of the header
    fd: dict = field(default_factory=dict)               # bus -> CAN FD (tab 2; auto: like the old bus of its nodes)
    old_buses: list = field(default_factory=list)        # buses of the old network
    rows: list[NewRow] = field(default_factory=list)
    eth_com: list[EthCom] = field(default_factory=list)
    dbc_files: dict = field(default_factory=dict)        # bus -> path
    table_path: str = ""
    network_path: str = ""
    report_path: str = ""
    diagram_path: str = ""
    hpc_used_only: bool = False     # BSW IO list of the HPC software: the HPC gets only what it needs (eth_need)
    problems: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    infos: list[str] = field(default_factory=list)

    def summary(self) -> str:
        n = sum(len(f) for f in self.frames.values())
        return (f"{len(self.frames)} CAN bus(es) of the zonal ECUs, {n} messages, {len(self.rows)} routing table "
                f"row(s), {len(self.eth_com)} Com PDU(s) on Ethernet of merged nodes; "
                f"{len(self.problems)} problem(s), {len(self.warnings)} warning(s)")


# ---------------------------------------------------------------------------- the new network
def default_folder(cfg: MigrationConfig) -> str:
    if cfg.path:
        return os.path.splitext(os.path.abspath(cfg.path))[0] + "_zonal"
    return os.path.abspath("zonal")


def build(cfg: MigrationConfig, rep: asis.FlowReport, plan: tobe.ToBe) -> Generation:
    """What goes on every CAN bus of the zonal ECUs and into the new routing table (no file written)."""
    g = Generation()
    g.hpc_used_only = rep.hpc_use is not None
    olds = tobe.old_bus_names(rep)
    roles = {e.name: e.role for e in cfg.ethernet}
    g.buses = [b for b in cfg.effective_buses(olds) if b.ecu and roles.get(b.ecu) == ZONAL]
    zb = {b.name: b for b in g.buses}
    if not g.buses:
        g.problems.append("No CAN bus belongs to a zonal ECU (2 Zonal network)")
        return g
    if plan.problems:
        g.problems.append(f"The new network has {len(plan.problems)} problem(s) (3 New paths): solve them first")
    for b in g.buses:
        g.frames[b.name] = {}
        g.nodes[b.name] = []
    for (n, o), p in plan.places.items():
        if p.kind == tobe.ON_CAN and p.bus in zb and n not in g.nodes[p.bus]:
            g.nodes[p.bus].append(n)
            g.origin[(p.bus, n)] = o
    for b in g.buses:
        if b.ecu in g.nodes[b.name]:
            g.problems.append(f"CAN bus {b.name}: a node of the old network is called {b.ecu} like the zonal ECU")
        g.nodes[b.name].append(b.ecu)
    zecus = {b.ecu for b in g.buses}
    legs_of: dict[int, list] = collections.defaultdict(list)
    for x in plan.legs:
        legs_of[id(x.flow)].append(x)

    def msg(bus, name):
        b = rep.bus(bus)
        return next((m for m in b.db.messages if m.name == name), None) if b else None

    def frame(bus, old_bus, name, senders) -> Frame | None:
        fr = g.frames[bus].get(name)
        m = msg(old_bus, name)
        if m is None:
            g.warnings.append(f"CAN bus {bus}: {name} is not in the DBC file of {old_bus}: not written")
            return None
        if fr is not None:
            if (fr.can_id, fr.extended, fr.length) != (m.can_id, m.extended, m.length):
                g.warnings.append(f"CAN bus {bus}: {name} of {old_bus} ({m.id_text}, {m.length} bytes) differs from "
                                  f"{name} of {fr.source_bus} ({fr.id_text}, {fr.length} bytes): the first one is "
                                  f"written")
                return None
            if fr.senders != senders:
                if set(fr.senders) & set(senders):
                    return fr
                g.warnings.append(f"CAN bus {bus}: {name} is sent by {fr.sender_text} and should also be sent by "
                                  f"{', '.join(senders)}: {fr.sender_text} kept")
                return None
            return fr
        other = next((f for f in g.frames[bus].values() if (f.can_id, f.extended) == (m.can_id, m.extended)), None)
        if other is not None:
            g.problems.append(f"CAN bus {bus}: CAN id {m.id_text} twice: {other.name} (from {other.source_bus}) and "
                              f"{name} (from {old_bus}): {name} not written")
            return None
        fr = Frame(bus, name, old_bus, m.can_id, m.extended, m.length, m.fd, asis.message_kind(m), list(senders),
                   {s.name: [] for s in m.signals}, [s.name for s in m.signals])
        g.frames[bus][name] = fr
        return fr

    def receive(fr: Frame, node: str, old_bus: str, old_msg: str = ""):
        """*node* receives *fr*: the signals it received in *old_msg* (default: the frame) on its old bus; all of
        them when it is the zonal ECU or none of them is in the frame."""
        m = msg(old_bus, old_msg or fr.name) if node not in zecus else None
        want = [s.name for s in m.signals if node in s.receivers] if m is not None else []
        want = [s for s in want if s in fr.receivers] or list(fr.signals)
        for s in want:
            if node not in fr.receivers[s] and node not in fr.senders:
                fr.receivers[s].append(node)

    def note(fr: Frame, text: str):
        if text not in fr.sources:
            fr.sources.append(text)

    # (a) what the nodes on a bus send
    for f in rep.flows:
        if f.origin_kind != asis.CAN or not f.origin_nodes:
            continue
        src = plan.places.get((f.origin_nodes[0], f.origin_bus))
        if src is None or src.kind != tobe.ON_CAN or src.bus not in zb:
            continue
        bus, z = src.bus, zb[src.bus].ecu
        senders = [n for n in f.origin_nodes if (p := plan.places.get((n, f.origin_bus))) is not None
                   and p.kind == tobe.ON_CAN and p.bus == bus]
        fr = frame(bus, f.origin_bus, f.message, senders)
        if fr is None:
            continue
        note(fr, f"{', '.join(senders)} (from {f.origin_bus})")
        for x in legs_of[id(f)]:
            if x.dst.kind in (tobe.IGNORED, tobe.NO_PLACE) or x.case in (tobe.SKIPPED, tobe.PROBLEM, tobe.NOT_USED):
                continue
            if x.dst.kind == tobe.ON_CAN and x.dst.bus == bus and tobe._same_frame(rep, f, x.leg):
                receive(fr, x.leg.node, x.leg.bus, x.leg.message)
                continue
            receive(fr, z, f.origin_bus)
            _destination(fr, x)
            if x.dst.kind == tobe.MERGED and x.dst.ecu != z and roles.get(x.dst.ecu) == ZONAL and \
                    x.case != tobe.NOT_CONVERTED:         # NM / Diag / XCP do not go on Ethernet
                if x.dst.ecu not in fr.eth_to:
                    fr.eth_to.append(x.dst.ecu)
                got = fr.eth_to_nodes.setdefault(x.dst.ecu, [])
                if x.leg.node not in got:
                    got.append(x.leg.node)

    # (b) what the zonal ECU sends on its bus
    for x in plan.legs:
        if x.dst.kind != tobe.ON_CAN or x.dst.bus not in zb or x.case in (tobe.SKIPPED, tobe.PROBLEM):
            continue
        f = x.flow
        if x.src.kind == tobe.ON_CAN and x.src.bus == x.dst.bus and tobe._same_frame(rep, f, x.leg):
            continue
        bus, z = x.dst.bus, zb[x.dst.bus].ecu
        fr = frame(bus, x.leg.bus, x.leg.message, [z])
        if fr is None:
            continue
        receive(fr, x.leg.node, x.leg.bus)
        if x.case == tobe.NOT_CONVERTED:
            note(fr, f"{f.kind} from {f.from_text} (not routed)")
        elif x.src.kind == tobe.EXTERNAL and x.case == tobe.ETH:    # from LIN: the HPC sends it (LIN later)
            note(fr, f"{x.src.note} at {cfg.hpc()} (HPC, LIN later)")
        elif x.src.kind == tobe.EXTERNAL:
            fr.later = x.src.note
            note(fr, f"{x.src.note} (later)")
        elif x.src.kind == tobe.MERGED:
            who = ", ".join(f.origin_nodes) or f.message
            if x.src.ecu == z:
                if who not in fr.com:
                    fr.com.append(who)
                note(fr, f"Com of {who} in {z}")
            elif roles.get(x.src.ecu) == HPC:
                note(fr, f"{x.src.ecu} (HPC){' - ' + who if who else ''}")
            else:
                if fr.eth_from and fr.eth_from != x.src.ecu:
                    g.warnings.append(f"CAN bus {bus}: {fr.name} comes from {fr.eth_from} and from {x.src.ecu}: "
                                      f"{fr.eth_from} kept")
                fr.eth_from = fr.eth_from or x.src.ecu
                note(fr, f"Com of {who} in {x.src.ecu} (Ethernet)")
                if fr.eth_from == x.src.ecu:
                    for n in f.origin_nodes:
                        if n not in fr.eth_from_nodes:
                            fr.eth_from_nodes.append(n)
                    # a copy: the bus the merged node sent the original on; built by the old gateway: its own bus
                    fr.eth_from_origin = fr.eth_from_origin or (f.origin_bus if fr.name == f.message else
                                                                fr.source_bus)
                    if fr.name != f.message:
                        t = (f"built by the old gateway from signals of {f.message}: the software of "
                             f"{who} has to write its signals")
                        if t not in fr.eth_from_notes:
                            fr.eth_from_notes.append(t)
        elif x.src.kind == tobe.ON_CAN:
            if x.src.bus in zb:
                how = "CAN->CAN" if x.src.ecu == z else f"Ethernet from {x.src.ecu}"
                note(fr, f"{f.message} @ {x.src.bus} ({how})")
            else:
                note(fr, f"{f.message} @ {x.src.bus} of {x.src.ecu} (HPC)")
    _one_nm(g, zb)
    _gateway_nm(g, rep, plan, frame, note)
    for bus, frames in g.frames.items():
        for fr in frames.values():
            if fr.com and (fr.eth_from or any("CAN->CAN" in s or "Ethernet from" in s for s in fr.sources)):
                fr.notes.append("also sent by the software of a merged node: routed, not Com")
                fr.com = []
    _table_rows(g, rep, plan, zb)
    _eth_com(g, plan, roles, zb, msg)
    g.old_buses = olds
    checks = {c.bus.name: c for c in plan.buses}
    for b in g.buses:
        c = checks.get(b.name)
        g.base[b.name] = _base_bus(rep, b, g.frames[b.name], c.nodes if c is not None else [])
        g.fd[b.name] = c.fd if c is not None else _fd(g, rep, b)
        if not g.frames[b.name]:
            g.warnings.append(f"CAN bus {b.name}: no message")
    return g


def _one_nm(g: Generation, zb: dict):
    """The zonal ECU sends one NM message per bus (the Vector DBC converter wants one per NM node): the one of the old
    bus the new bus is made from, else the first; the receivers of the others receive it."""
    for bus, frames in g.frames.items():
        z = zb[bus].ecu
        nms = [f for f in frames.values() if f.kind == asis.NM and f.senders == [z]]
        if len(nms) < 2:
            continue
        keep = next((f for f in nms if f.source_bus == zb[bus].old), nms[0])
        for f in nms:
            if f is keep:
                continue
            for r in f.receiver_list:
                for s in keep.signals:
                    if r not in keep.receivers[s]:
                        keep.receivers[s].append(r)
            del frames[f.name]
            g.warnings.append(f"CAN bus {bus}: {z} sends one NM message: {keep.name} (from {keep.source_bus}) kept, "
                              f"{f.name} (from {f.source_bus}) not written")


def _gateway_nm(g: Generation, rep, plan, frame, note):
    """The zonal ECU sends an NM message on each of its buses, also on a new bus (made from no old bus): when no path
    brought one, it sends the NM message of the old gateway of the old bus of the header (else of an old bus of its
    nodes); its receivers are the NM nodes of the bus and the nodes that received it in the old DBC file."""
    checks = {c.bus.name: c for c in plan.buses}
    for b in g.buses:
        z, frames = b.ecu, g.frames[b.name]
        if any(f.kind == asis.NM and z in f.senders for f in frames.values()):
            continue
        c = checks.get(b.name)
        olds = [_base_bus(rep, b, frames, c.nodes if c is not None else [])]
        count = collections.Counter(g.origin[(b.name, n)] for n in g.nodes[b.name] if (b.name, n) in g.origin)
        olds += [o for o, _n in count.most_common() if o not in olds]
        ob = m = None
        for o in olds:
            ob = rep.bus(o)
            m = next((x for x in (ob.db.messages if ob is not None else []) if asis.message_kind(x) == asis.NM
                      and set(x.senders) & set(ob.gateways)), None)
            if m is not None:
                break
        if m is None:
            g.infos.append(f"CAN bus {b.name}: {z} sends no NM message: the old gateway sends none on "
                              f"{', '.join(o for o in olds if o)}")
            continue
        if any((f.can_id, f.extended) == (m.can_id, m.extended) for f in frames.values()):
            g.warnings.append(f"CAN bus {b.name}: NM message {m.name} of {ob.name} not added for {z}: CAN id "
                              f"{m.id_text} is taken")
            continue
        fr = frame(b.name, ob.name, m.name, [z])
        if fr is None:
            continue
        note(fr, f"NM of {', '.join(m.senders)} (from {ob.name}), sent by {z}")
        nm = {n for f in frames.values() if f.kind == asis.NM for n in f.senders}
        rx = [n for n in g.nodes[b.name] if n != z and (n in nm or any(n in s.receivers for s in m.signals))]
        for s in fr.signals:
            fr.receivers[s] = list(rx)
        g.infos.append(f"CAN bus {b.name}: {z} sends {m.name}, the NM message of the old gateway on {ob.name}")


def _base_bus(rep, b, frames: dict, nodes=()) -> str:
    """Old bus whose DBC file gives the header of the new file: the old bus it is made from, else the old bus most
    of its nodes come from (protocol, baud rates), else the one most of its messages come from."""
    if b.old and rep.bus(b.old) is not None:
        return b.old
    count = collections.Counter(o for _n, o in nodes if rep.bus(o) is not None)
    if count:
        return count.most_common(1)[0][0]
    count = collections.Counter(fr.source_bus for fr in frames.values())
    if count:
        return count.most_common(1)[0][0]
    return rep.buses[0].name if rep.buses else ""


def _table_rows(g: Generation, rep, plan, zb):
    by_label = {r.label: r for r in (rep.table.rows if rep.table is not None else [])}
    rows: dict[tuple, NewRow] = {}
    same_bus = set()
    for x in plan.legs:
        if x.case not in (tobe.CAN_CAN, tobe.ETH) or x.src.kind != tobe.ON_CAN or x.dst.kind != tobe.ON_CAN:
            continue
        if x.src.bus not in zb or x.dst.bus not in zb:
            continue
        f, leg = x.flow, x.leg
        dst_fr = g.frames.get(x.dst.bus, {}).get(leg.message)
        src_fr = g.frames.get(x.src.bus, {}).get(f.message)
        if dst_fr is None or src_fr is None:
            continue
        if x.src.bus == x.dst.bus:
            same_bus.add((x.src.bus, f.message, leg.message))
            continue
        sig_hop = next((h for h in reversed(leg.hops) if h.kind == asis.SIGNAL), None)
        if sig_hop is not None and tobe._same_frame(rep, f, leg) and src_fr.length == dst_fr.length:
            sig_hop = None          # signals copied into the same frame: the message is routed (one PDU, one sender)
        if sig_hop is None:
            key = (x.src.bus, f.message, "", leg.message, "")
            pairs = [("", "")]
        else:
            if sig_hop.src_msg != f.message:
                g.warnings.append(f"{f.message} -> {leg.message} @ {x.dst.bus}: signals routed after another "
                                  f"routing step of the old gateway: no routing table row written")
                continue
            pairs = []
            for label in sig_hop.rows:
                r = by_label.get(label)
                if r is not None and r.routing == routing_table.SIGNAL:
                    pairs.append((r.signal, r.target_signal or r.signal))
            key = None
        for sig, dsig in pairs:
            k = key or (x.src.bus, f.message, sig, leg.message, dsig)
            row = rows.get(k)
            if row is None:
                row = rows[k] = NewRow(routing_table.SIGNAL if sig else routing_table.MESSAGE, x.src.bus, f.message,
                                       src_fr.can_id, src_fr.fd, leg.message, dst_fr.can_id, dst_fr.fd, sig, dsig)
            if x.dst.bus not in row.dests:
                row.dests.append(x.dst.bus)
    for bus, a, b in sorted(same_bus):
        g.warnings.append(f"CAN bus {bus}: the old gateway made {b} from {a}, both are now on {bus}: a routing table "
                          f"row cannot have one network as source and destination (route it by hand)")
    order = {b.name: i for i, b in enumerate(g.buses)}
    g.rows = sorted(rows.values(), key=lambda r: (order.get(r.src_bus, 0), r.src_id, r.src_msg, r.routing != "message",
                                                  r.signal, r.dst_msg))


def _eth_com(g: Generation, plan, roles, zb, msg):
    """Com PDUs on Ethernet of the nodes merged into the zonal ECUs. Between a merged node and a node on a CAN bus of
    a zonal ECU they follow the frames of that bus (what the network file tells its gateway: eth_from / eth_to); the
    others (merged node <-> merged node of another Ethernet node, merged node <-> CAN bus of the HPC) follow the new
    paths, defined by the frame of the bus the message starts on."""
    found: dict[tuple, EthCom] = {}

    def add(ecu, action, name, id_text, old_bus, peer, nodes=(), notes=(), origin=""):
        if roles.get(ecu) != ZONAL or not peer or peer == ecu:
            return
        k = (ecu, action, name)
        e = found.get(k)
        if e is None:
            m = msg(old_bus, name)
            e = found[k] = EthCom(ecu, action, name, id_text, old_bus, m.length if m is not None else 0)
        if action == tobe.A_TX_ETH and origin:
            if e.origin_bus and e.origin_bus != origin:
                w = (f"{ecu}: the software sends {name} as the message of {e.origin_bus} and of {origin} in the old "
                     f"network: the header id has the channel of {e.origin_bus}")
                if w not in g.warnings:
                    g.warnings.append(w)
            e.origin_bus = e.origin_bus or origin
        elif e.can_id != id_text:
            w = (f"{ecu}: {name} is {e.can_id} on {e.old_bus} and {id_text} on {old_bus}: the Com PDU on Ethernet is "
                 f"the one of {e.old_bus}")
            if w not in g.warnings:
                g.warnings.append(w)
        if action == tobe.A_RX_ETH and e.peers and peer not in e.peers:
            w = f"{ecu}: the software receives {name} from {e.peers[0]} and from {peer}: {e.peers[0]} kept"
            if w not in g.warnings:
                g.warnings.append(w)
            return
        if peer not in e.peers:
            e.peers.append(peer)
        for n in nodes:
            if n and n not in e.nodes:
                e.nodes.append(n)
        for t in notes:
            if t not in e.notes:
                e.notes.append(t)

    for bus, frames in g.frames.items():
        z = zb[bus].ecu
        for fr in frames.values():
            if z in fr.senders:
                if fr.eth_from and not fr.com and not fr.later:
                    add(fr.eth_from, tobe.A_TX_ETH, fr.name, fr.id_text, fr.source_bus, z, fr.eth_from_nodes,
                        fr.eth_from_notes, fr.eth_from_origin or fr.source_bus)
            else:
                for y in fr.eth_to:
                    add(y, tobe.A_RX_ETH, fr.name, fr.id_text, fr.source_bus, z, fr.eth_to_nodes.get(y, ()))
    for x in plan.legs:
        if x.case != tobe.ETH:
            continue
        f, src, dst = x.flow, x.src, x.dst
        if src.kind == tobe.MERGED and (dst.kind == tobe.MERGED or dst.bus not in zb):
            add(src.ecu, tobe.A_TX_ETH, f.message, f.id_text, f.origin_bus, dst.ecu, f.origin_nodes,
                origin=f.origin_bus)
        if dst.kind == tobe.MERGED and (src.kind == tobe.MERGED or src.bus not in zb):
            add(dst.ecu, tobe.A_RX_ETH, f.message, f.id_text, f.origin_bus, src.ecu, [x.leg.node])
    g.eth_com = sorted(found.values(), key=lambda e: (e.ecu, e.action, e.message))


# ---------------------------------------------------------------------------- DBC files
class _Attrs:
    """Attribute statements of a source DBC file for the target file: definitions the target lacks are added, enum
    values translated to the target's list (as the DBC Merge does when it moves messages)."""

    def __init__(self, t_defs: dict, adds: dict, warnings: list, target: str):
        self.t_defs, self.adds, self.warnings, self.target = t_defs, adds, warnings, target

    def convert(self, stmt: str, word: str, s_defs: dict, src_name: str, nl: str) -> str | None:
        m = re.match(r'BA_(?:REL_)?\s+"(\w+)"', stmt)
        if not m:
            return stmt
        attr = m.group(1)
        sd, td = s_defs.get(attr), self.t_defs.get(attr)
        if sd is None:
            return stmt
        if td is None:
            self.adds[sd.word].append(_norm(sd.text, nl))
            if sd.default:
                self.adds["BA_DEF_DEF_REL_" if sd.default.startswith("BA_DEF_DEF_REL_") else "BA_DEF_DEF_"].append(
                    _norm(sd.default, nl))
            self.t_defs[attr] = sd
            return stmt
        if (td.word, td.obj) != (sd.word, sd.obj):
            self.warnings.append(f"{self.target}: attribute {attr} of {src_name} is for another object: not copied")
            return None
        if sd.kind != "ENUM" or td.kind != "ENUM" or sd.choices == td.choices:
            return stmt
        if word == "BA_":
            mm = dbcmove._BA_VAL.match(stmt)
            if not mm:
                return stmt
            head, value, tail = mm.group(1), mm.group(3), mm.group(4)
        else:
            mm = core._BA_REL.match(stmt)
            rest = mm.group(5).rsplit(None, 1) if mm else []
            if len(rest) != 2:
                return stmt
            head, value, tail = mm.group(1) + mm.group(3) + mm.group(4) + rest[0] + " ", rest[1], mm.group(6)
        if not value.isdigit():
            return stmt
        i = int(value)
        choice = sd.choices[i] if i < len(sd.choices) else None
        if choice is None or choice not in td.choices:
            self.warnings.append(f"{self.target}: value {choice or value} of {attr} ({src_name}) is not in the list "
                                 f"of the target file: not copied")
            return None
        return head + str(td.choices.index(choice)) + tail


_MAX_NAME = 32         # longest DBC name CANdb++ takes: a longer one goes into a long-name attribute
_MSG_LONG = "SystemMessageLongSymbol"
_LONG = re.compile(r'BA_\s+"System(?:Message|Signal)LongSymbol"\s+(?:BO_\s+(\d+)|SG_\s+(\d+)\s+(\w+))\s+"([^"]*)"')


def _long_names(segs) -> dict:
    """Long names of a DBC text: {raw id: message name, (raw id, signal): signal name}."""
    out = {}
    for s in segs:
        m = _LONG.match(s.text) if s.kind == "STMT" and s.word == "BA_" else None
        if m:
            out[int(m.group(1)) if m.group(1) else (int(m.group(2)), m.group(3))] = m.group(4)
    return out


def _short_name(name: str, used: set) -> str:
    """The name written in BO_ for a name longer than CANdb++ takes."""
    short, i = name[:_MAX_NAME], 0
    while short in used:
        short, i = f"{name[:_MAX_NAME - 5]}_{i:04d}", i + 1
    return short


def _norm(text: str, nl: str) -> str:
    text = text.replace("\r\n", "\n").replace("\n", nl)
    return text if text.endswith(nl) else text + nl


def dbc_text(g: Generation, rep: asis.FlowReport, bus) -> tuple[str, core.DbcText]:
    """Text of the DBC file of new CAN bus *bus* (a NewBus of a zonal ECU), and the old file of its header."""
    base_name = g.base[bus.name]
    base_bus = rep.bus(base_name)
    texts: dict[str, core.DbcText] = {}
    segs: dict[str, list] = {}

    def src(old_bus) -> core.DbcText:
        if old_bus not in texts:
            texts[old_bus] = core.read(rep.bus(old_bus).path)
            segs[old_bus] = core.segments(texts[old_bus].text)
        return texts[old_bus]

    base = src(base_name)
    nl = "\r\n" if "\r\n" in base.text else "\n"
    tsegs = core.segments(base.text)
    z = bus.ecu
    nodes = g.nodes[bus.name]
    keep = set(nodes)
    gws = [n for n in base_bus.gateways if n not in keep]
    gw = gws[0] if gws else ""
    edits: dict[int, str] = {}
    adds: dict[str, list[str]] = {k: [] for k in dbcmove.ORDER}
    t_defs = dbcmove._defs(tsegs)
    attrs = _Attrs(t_defs, adds, g.warnings, f"{bus.name}.dbc")
    fd = _fd(g, rep, bus)
    net: dict[str, bool] = {}
    for i, s in enumerate(tsegs):
        if s.kind in ("BO", "SG") or (s.kind == "STMT" and s.msg is not None):
            edits[i] = ""
        elif s.kind == "BU":
            m = core._BU.match(s.text)
            edits[i] = m.group(1) + " ".join(nodes) + m.group(3) + (m.group(4) or nl)
        elif s.kind == "STMT" and _EV_STMT.match(s.text):
            edits[i] = ""
        elif s.kind == "STMT" and s.word == "CM_" and core._CM_BU.match(s.text):
            m = core._CM_BU.match(s.text)
            if m.group(2) == gw:
                edits[i] = m.group(1) + z + m.group(3) + m.group(4) + m.group(5)
            elif m.group(2) not in keep:
                edits[i] = ""
        elif s.kind == "STMT" and s.word == "BA_" and core._BA_BU.match(s.text):
            m = core._BA_BU.match(s.text)
            if m.group(3) == gw:
                value = f'"{z}"' if m.group(2) == core.ECU_ATTRIBUTE else m.group(5)
                edits[i] = m.group(1) + z + m.group(4) + value + m.group(6)
            elif m.group(3) not in keep:
                edits[i] = ""
        elif s.kind == "STMT" and s.word == "BA_":
            m = _DBNAME.match(s.text)
            if m:
                edits[i] = m.group(1) + bus.name + m.group(3)
                net["DBName"] = True
                continue
            m = _BUSTYPE.match(s.text)
            if m:
                net["BusType"] = True
                if fd != ("FD" in m.group(2).upper()):
                    edits[i] = m.group(1) + ("CAN FD" if fd else "CAN") + m.group(3)
    for i, s in enumerate(tsegs):               # empty lines between two removed messages
        if s.kind == "TEXT" and not s.text.strip() and i > 0 and edits.get(i - 1) == "":
            j = next((k for k in range(i + 1, len(tsegs)) if tsegs[k].kind != "TEXT" or tsegs[k].text.strip()),
                     len(tsegs))
            if j < len(tsegs) and edits.get(j) == "":
                edits[i] = ""
    # network attributes the old file does not set: DBName, BusType of a CAN FD bus
    for attr, value, need in (("DBName", bus.name, True), ("BusType", "CAN FD", fd)):
        if net.get(attr) or not need:
            continue
        if attr not in t_defs:
            adds["BA_DEF_"].append(f'BA_DEF_  "{attr}" STRING ;{nl}')
            adds["BA_DEF_DEF_"].append(f'BA_DEF_DEF_  "{attr}" "{"CAN" if attr == "BusType" else ""}";{nl}')
        adds["BA_"].append(f'BA_ "{attr}" "{value}";{nl}')
    # nodes from other old buses: their comments and attributes
    base_nodes = set(core._bu_nodes(tsegs))
    done = set()
    for n in nodes:
        if n in base_nodes or n == z:
            continue
        old = g.origin.get((bus.name, n), "")
        if not old or rep.bus(old) is None or (n, old) in done:
            continue
        done.add((n, old))
        st = src(old)
        ssegs = segs[old]
        s_defs = dbcmove._defs(ssegs)
        for s in ssegs:
            if s.kind != "STMT":
                continue
            cm = core._CM_BU.match(s.text) if s.word == "CM_" else None
            ba = core._BA_BU.match(s.text) if s.word == "BA_" else None
            if cm and cm.group(2) == n:
                adds["CM_"].append(_norm(s.text, nl))
            elif ba and ba.group(3) == n:
                text = attrs.convert(s.text, "BA_", s_defs, os.path.basename(st.path), nl)
                if text:
                    adds["BA_"].append(_norm(text, nl))
    # the messages
    blocks: dict[str, dbcmove._Block] = {}
    keys: dict[str, str] = {}
    sources: list[core.DbcText] = []
    for fr in sorted(g.frames[bus.name].values(), key=lambda f: (f.extended, f.can_id)):
        st = src(fr.source_bus)
        key = keys.get(fr.source_bus)
        if key is None:
            key = keys[fr.source_bus] = f"{len(keys)}#{os.path.basename(st.path)}"
            sources.append(core.DbcText(key, st.text, st.encoding, st.bom))
        ssegs = segs[fr.source_bus]
        msgs, longs = dbcmove._messages(ssegs), _long_names(ssegs)
        m = msgs.get(fr.name) or next((x for x in msgs.values() if longs.get(x.raw_id) == fr.name), None)
        if m is None:
            continue
        rx = {sm.group(2): list(fr.receivers.get(longs.get((m.raw_id, sm.group(2)), sm.group(2)), []))
              for _i, sm, _r in m.signals}      # cantools names the signals by their long name
        b = dbcmove._Block(m, key, list(fr.senders), rx)
        if len(m.name) > _MAX_NAME and m.raw_id not in longs:
            b.name = _short_name(m.name, {x.name or x.msg.name for x in blocks.values()})
            b.stmts.append(("BA_", f'BA_ "{_MSG_LONG}" BO_ {m.raw_id} "{m.name}";{nl}'))
            if _MSG_LONG not in attrs.t_defs:
                d = f'BA_DEF_ BO_  "{_MSG_LONG}" STRING ;{nl}'
                attrs.t_defs[_MSG_LONG] = dbcmove._Def("BA_DEF_", "BO_", "STRING", [], d)
                adds["BA_DEF_"].append(d)
                adds["BA_DEF_DEF_"].append(f'BA_DEF_DEF_  "{_MSG_LONG}" "";{nl}')
        members = set(fr.senders) | set(fr.receiver_list)
        s_defs = dbcmove._defs(ssegs)
        for s in ssegs:
            if s.kind != "STMT" or s.msg != m.raw_id or s.word == "BO_TX_BU_":
                continue
            text = s.text
            if s.word == "BA_REL_":
                rm = core._BA_REL.match(text)
                if not rm or rm.group(3) not in members:
                    continue
            if s.word in ("BA_", "BA_REL_"):
                text = attrs.convert(text, s.word, s_defs, os.path.basename(st.path), nl)
                if not text:
                    continue
            b.stmts.append((s.word if s.word in dbcmove.ORDER else "SG_MUL_VAL_", _norm(text, nl)))
        blocks[fr.name] = b
    text = dbcmove._assemble(tsegs, edits, adds, blocks, sources, [], nl)
    return text, base


def _fd(g: Generation, rep, bus) -> bool:
    """CAN FD: set in tab 2, else like the old bus it is made from, else like the old buses of its nodes (a new bus
    with a node from a CAN FD bus is a CAN FD bus)."""
    if bus.name in g.fd:
        return g.fd[bus.name]
    if bus.fd is not None:
        return bus.fd
    old = rep.bus(bus.old) if bus.old else None
    return bool(old is not None and old.db.has_fd)


# ---------------------------------------------------------------------------- routing table
TABLE_HEAD = ("No.", "Signal name", "Src Message/PDU name", "Src Protocol (CAN/Ethernet/LIN)",
              "Receive CAN Container PduID(Hex)/ ETH Pdu ID (Hex)", "Routing Type (Signal = 1, Message = 0)",
              "HW-Accelerator (LLCE/PFE) (Yes = 1, No = 0)")
TABLE_TAIL = ("Dest Signal name", "Dest Message/PDU name", "Dest Protocol (CAN/Ethernet/LIN)",
              "Transmit CAN Container PduID(Hex)/ ETH Pdu ID (Hex)", "Note")


def _hex(can_id: int) -> str:
    return f"0x{can_id:X}"


def write_table(g: Generation, path: str) -> str:
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Font, PatternFill
    except ImportError as exc:      # pragma: no cover - depends on the installation
        raise RuntimeError("Writing the routing table needs the 'openpyxl' package: pip install openpyxl") from exc
    wb = Workbook()
    ws = wb.active
    ws.title = "Routing"
    nets = [b.name for b in g.buses]
    ws.append(list(TABLE_HEAD) + nets + list(TABLE_TAIL))
    for c in ws[1]:
        c.font, c.fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="1F5FA8")
    for i, r in enumerate(g.rows, start=1):
        marks = ["S" if n == r.src_bus else "D" if n in r.dests else "" for n in nets]
        ws.append([i, r.signal, r.src_msg, "CAN_FD" if r.src_fd else "CAN_HS", _hex(r.src_id),
                   1 if r.routing == routing_table.SIGNAL else 0, 0, *marks, r.dst_signal, r.dst_msg,
                   "CAN_FD" if r.dst_fd else "CAN_HS", _hex(r.dst_id), r.note])
    for col, width in (("B", 28), ("C", 32), ("D", 10), ("E", 12), ("F", 10), ("G", 10)):
        ws.column_dimensions[col].width = width
    ws.freeze_panes = "A2"
    wb.save(path)
    return path


# ---------------------------------------------------------------------------- network file of the main window
def _com_old_bus(e: EthCom) -> str:
    """The old bus whose channel id a Com PDU on Ethernet has (header id rule v3, gateway/header_id.py): Com RX its
    old bus; Com TX one PDU, one header id for every receiver (the HPC and other zonal ECUs): the old bus the message
    itself was sent on in the old network - the Com PDU may be the copy of another bus, which another zonal ECU
    needs."""
    return (e.origin_bus or e.old_bus) if e.direction == "TX" else e.old_bus


def source_channels(cfg: MigrationConfig, g: Generation, channels: dict | None = None) -> tuple[dict, dict]:
    """Header ids of what a zonal ECU sends on Ethernet from a CAN bus not made from an old bus (a bus of the zonal
    network only): the channel id of the old bus the message was sent on in the old network (rule v3), not the one
    of the new bus. Returns ({(bus, message): channel id}, {old bus without channel id: [what needs it]})."""
    out, missing = {}, collections.defaultdict(list)
    for b in g.buses:
        if b.old in g.old_buses:
            continue
        for fr in g.frames.get(b.name, {}).values():
            if b.ecu in fr.senders or not (fr.eth_to or fr.eth_need):
                continue
            ch = cfg.old_channel(fr.source_bus, g.old_buses, channels)
            if ch is None:
                missing[fr.source_bus].append(f"{fr.name} from {b.name}")
            else:
                out[(b.name, fr.name)] = ch
    return out, missing


def channel_problems(cfg: MigrationConfig, g: Generation, channels: dict | None = None) -> list[str]:
    """The channel ids the header ids need (rule R-HID-07, REQ-MIG-ZN-11 / ZN-12), from the migration file: every CAN
    bus of a zonal ECU and every old bus a header id has the channel of have one, one per bus of the network."""
    out = []
    no_ch = [b.name for b in g.buses if cfg.channel_of(b, channels) is None]
    if no_ch:
        out.append(f"CAN bus(es) of the zonal ECUs without channel id: {', '.join(no_ch)}: every CAN PDU on Ethernet "
                   f"has the header id <channel id><CAN id>; set it in 2 Zonal network (column Channel id, or Ctrl+V "
                   f"a table 'CAN bus <tab> id')")
    _ch, need = source_channels(cfg, g, channels)
    for e in g.eth_com:
        old = _com_old_bus(e)
        if old and cfg.old_channel(old, g.old_buses, channels) is None:
            need[old].append(f"Com {e.direction} {e.message} at {e.ecu}")
    for old in list(need):                      # the bus made from it is in the text above
        if getattr(cfg.made_from(old, g.old_buses), "name", None) in no_ch:
            del need[old]
    if need:
        texts = [f"{o} ({', '.join(ws[:3])}{' ...' if len(ws) > 3 else ''})" for o, ws in sorted(need.items())]
        out.append(f"Old CAN bus(es) without channel id: {'; '.join(texts)}: these header ids have the channel id of "
                   f"the old bus the message was sent on in the old network; set it in 2 Zonal network (the bus made "
                   f"from the old bus, or the gray row of an old bus without new bus)")
    by_ch = collections.defaultdict(list)
    for name, ch in cfg.channel_table(g.old_buses, channels).items():
        if ch is not None:
            by_ch[ch].append(name)
    for ch, names in sorted(by_ch.items()):
        if len(names) > 1:
            out.append(f"CAN channel id 0x{ch:02X} is used by {', '.join(names)}: one channel id per bus of the "
                       f"network (else header ids <channel id><CAN id> can clash); change one in 2 Zonal network")
    return out


def network(cfg: MigrationConfig, g: Generation, eth_nodes: list | None = None, channels: dict | None = None):
    """TopologyConfig of the CAN Gateway main window for the new network (not saved). The channel ids come from the
    migration file; *channels* (bus name -> id) gives the buses without one (default: none, REQ-MIG-ZN-12)."""
    from .. import nodes as node_table
    from .. import zonal as zmodel
    table = list(eth_nodes) if eth_nodes is not None else node_table.load()
    channels = channels or {}
    src_ch, _missing = source_channels(cfg, g, channels)
    rows = []
    for e in cfg.ethernet:
        known = node_table.find(table, e.name)
        rows.append(node_table.EthNode(e.name, known.mac if known else "", known.ip if known else "",
                                       known.port if known else None, "hpc" if e.role == HPC else "zonal"))
    t = zmodel.new_network(rows)
    for b in g.buses:
        path = g.dbc_files.get(b.name)
        if not path:
            continue
        bi = zmodel.add_dbc(t, path, None, b.ecu, b.ecu)
        bi.table_network = b.name
        bi.channel_id = cfg.channel_of(b, channels)
        over = {}
        for fr in g.frames[b.name].values():
            if b.ecu not in fr.senders:
                o = {"app": list(fr.app_rx)} if fr.app_rx else {}
                ch = src_ch.get((b.name, fr.name))  # a bus not made from an old bus: the channel of the old bus
                if ch is not None and ch != bi.channel_id:
                    o["channel"] = ch
                # the HPC also gets what goes to another zonal ECU, unless the BSW IO list of its software leaves it
                to_hpc = bool(cfg.hpc()) and (not g.hpc_used_only or cfg.hpc() in fr.eth_need)
                if fr.eth_to:
                    o["eth_peers"] = list(fr.eth_to) + ([cfg.hpc()] if to_hpc else [])
                if fr.eth_need and not to_hpc and fr.kind == asis.APP:
                    o["also_to_default_peer"] = False
                elif not fr.eth_to and not fr.eth_need and fr.kind == asis.APP and b.ecu in fr.receiver_list:
                    o.update({"ethernet": False, "reason": f"not needed on Ethernet: {_local_text(fr, b.ecu)}"})
                if o:
                    over[fr.name] = o
                continue
            if fr.com:
                over[fr.name] = {"enabled": False, "reason": f"Com of {', '.join(fr.com)} in {b.ecu} (merged node)",
                                 "app": list(fr.com)}
            elif fr.later:
                over[fr.name] = {"enabled": False, "reason": f"from {fr.later}: later"}
            elif fr.eth_from:
                over[fr.name] = {"eth_peer": fr.eth_from}
        bi.messages = {k: dict(v, **{MARK: True}) for k, v in over.items()}
    t.routing_table = g.table_path
    for e in g.eth_com:                         # Com PDUs on Ethernet of the merged nodes (gateway/ethcom.py)
        node = t.ecu(e.ecu)
        if node is not None:
            row = e.row()
            ch = cfg.old_channel(_com_old_bus(e), g.old_buses, channels)
            if ch is not None:
                row["channel"] = ch
            node.com.append(row)
    if g.eth_com:
        t.com_dbcs = list(cfg.dbc_paths())
    first = next((b.ecu for b in g.buses if g.dbc_files.get(b.name)), "")
    t.target = first
    return t


# ---------------------------------------------------------------------------- write everything
def generate(cfg: MigrationConfig, rep: asis.FlowReport, plan: tobe.ToBe, folder: str = "",
             eth_nodes: list | None = None, force: bool = False, channels: dict | None = None) -> Generation:
    """Build the new network and write its files into *folder* (default: <migration file>_zonal). With problems in
    the new paths or a channel id missing / twice nothing is written unless *force*. The channel ids are the ones of
    the migration file; *channels* (bus name -> id) gives the buses without one (default: none, REQ-MIG-ZN-12)."""
    g = build(cfg, rep, plan)
    g.folder = os.path.abspath(folder or default_folder(cfg))
    channels = channels or {}
    if g.buses:
        g.problems += channel_problems(cfg, g, channels)
    if g.problems and not force:
        return g
    inputs = {os.path.normcase(os.path.abspath(p)) for p in cfg.dbc_paths() + [cfg.table_path()] if p}
    os.makedirs(g.folder, exist_ok=True)
    for b in g.buses:
        if not g.frames[b.name] and not g.nodes[b.name]:
            continue
        path = os.path.join(g.folder, f"{_file_name(b.name)}.dbc")
        if os.path.normcase(path) in inputs:
            g.problems.append(f"{path} is a file of the old network: choose another folder")
            return g
        text, base = dbc_text(g, rep, b)
        with open(path, "wb") as fh:
            fh.write(base.bom + text.encode(base.encoding, errors="replace"))
        g.dbc_files[b.name] = path
        try:
            db = dbcread.load(path)
        except Exception as exc:                # noqa: BLE001 - shown to the user
            g.problems.append(f"{os.path.basename(path)}: the written file cannot be read back: {exc}")
            continue
        if db.name != b.name:
            g.warnings.append(f"{os.path.basename(path)}: bus name {db.name} (DBName), expected {b.name}")
    g.table_path = os.path.join(g.folder, TABLE_NAME)
    if os.path.normcase(g.table_path) in inputs:
        g.problems.append(f"{g.table_path} is the routing table of the old network: choose another folder")
        return g
    write_table(g, g.table_path)
    t = network(cfg, g, eth_nodes, channels)
    g.network_path = os.path.join(g.folder, NETWORK_NAME)
    if keep_user_settings(t, g.network_path):
        g.infos.append(f"{NETWORK_NAME} existed: the settings made in the CAN Gateway window are kept")
    t.save(g.network_path)
    missing = [r.name for r in cfg.ethernet if not _has_ip(t, r.name)]
    if missing:
        g.infos.append(f"IPv4 address / port not known yet for {', '.join(missing)}: enter them in the CAN Gateway "
                       f"window (1 Network) or in the Ethernet node table")
    n_com = sum(1 for fs in g.frames.values() for f in fs.values() if f.com)
    n_eth = sum(1 for fs in g.frames.values() for f in fs.values() if f.eth_from)
    if n_com:
        g.infos.append(f"{n_com} message(s) sent on CAN by the software of a merged node: Com of the zonal ECU, "
                       f"not routed")
    if n_eth:
        g.infos.append(f"{n_eth} message(s) the zonal ECU sends on CAN come from a node merged into another zonal "
                       f"ECU (Com TX on Ethernet there)")
    if g.eth_com:
        ecus = sorted({e.ecu for e in g.eth_com})
        g.infos.append(f"{len(g.eth_com)} Com PDU(s) on Ethernet of merged nodes ({', '.join(ecus)}): written into "
                       f"the file of each zonal ECU by the CAN Gateway window (4 Generate) next to its gateway; the "
                       f"Vector DBC converter is needed (sheet 'Ethernet Com' of the report)")
        alone = [x for x in ecus if not any(b.ecu == x for b in g.buses)]
        if alone:
            g.infos.append(f"{', '.join(alone)} ha{'s' if len(alone) == 1 else 've'} no CAN bus: the file has only "
                           f"its Com PDUs on Ethernet")
    from .report import write_generation
    g.report_path = write_generation(g, os.path.join(g.folder, REPORT_NAME))
    from . import diagram
    try:                                        # a picture of the new network (tab 4 of the window)
        pic = diagram.picture(cfg, rep, plan, t, channels)
        g.diagram_path = diagram.write_svg(pic, os.path.join(g.folder, DIAGRAM_NAME))
    except Exception as exc:                    # noqa: BLE001 - the other files are written
        g.warnings.append(f"{DIAGRAM_NAME} not written: {exc}")
    return g


def keep_user_settings(t, path: str) -> bool:
    """The network file *path* made before: keep what the user set in the CAN Gateway window (addresses, ports,
    sockets, per ECU its DaVinci project / output / names, per DBC file its channel and options, message settings the
    generator did not write, routes, links, target). Returns True when there was such a file."""
    from ..topology.config import TopologyConfig
    if not os.path.isfile(path):
        return False
    try:
        old = TopologyConfig.load(path)
    except Exception:                           # noqa: BLE001 - a broken file is replaced
        return False
    t.name, t.ethernet, t.tx_port, t.rx_port = old.name, old.ethernet, old.tx_port, old.rx_port
    t.routes, t.links, t.table_hw = old.routes, old.links, old.table_hw
    if t.ecu(old.target) is not None:
        t.target = old.target
    for n in [*t.ecus, *t.peers]:
        o = old.node(n.name)
        if o is None:
            continue
        for attr in ("ip", "tx_port", "rx_port", "mac"):
            if getattr(o, attr, None) not in ("", None):
                setattr(n, attr, getattr(o, attr))
        if hasattr(n, "lin") and getattr(o, "lin", None) and not n.lin:
            n.lin = o.lin                                   # LIN buses added in the CAN Gateway window (2 Buses)
        if hasattr(n, "com") and hasattr(o, "com"):         # Com PDUs on Ethernet the user switched off
            off = {(r.get("direction"), r.get("message")) for r in o.com if r.get("enabled") is False}
            for r in n.com:
                if (r.get("direction"), r.get("message")) in off:
                    r["enabled"] = False
        if hasattr(n, "gateway") and hasattr(o, "gateway"):
            n.sockets = o.sockets
            buses = n.gateway.buses
            n.gateway = o.gateway
            olds = {os.path.normcase(os.path.abspath(b.dbc)): b for b in o.gateway.buses}
            for b in buses:
                ob = olds.get(os.path.normcase(os.path.abspath(b.dbc)))
                if ob is None:
                    continue
                for attr in _BUS_KEEP:
                    setattr(b, attr, getattr(ob, attr))
                user = {k: v for k, v in ob.messages.items() if not (isinstance(v, dict) and v.get(MARK))}
                b.messages = {**user, **b.messages}
            n.gateway.buses = buses
    return True


def _file_name(name: str) -> str:
    return re.sub(r'[\\/:*?"<>|\s]+', "_", name).strip("._") or "bus"


def _has_ip(t, name) -> bool:
    n = t.node(name)
    return bool(n is not None and getattr(n, "ip", ""))


# ---------------------------------------------------------------------------- tables for the report
FRAME_COLUMNS = ("CAN bus", "Ethernet node", "CAN ID", "Message", "Type", "Sender", "Receivers", "Comes from",
                 "In the gateway", "Old DBC (bus)", "Note")
ROW_COLUMNS = ("Routing", "Source bus", "Message", "Signal", "Destination bus(es)", "Dest message", "Dest signal")
ETHCOM_COLUMNS = ("Ethernet node", "Com", "Message", "CAN ID", "Old bus", "Peer(s)", "Merged node(s)", "Note")


def gateway_text(fr: Frame, ecu: str) -> str:
    if ecu not in fr.senders:
        if ecu not in fr.receiver_list:
            return ""
        if fr.kind != asis.APP:
            return f"{fr.kind}: not routed"
        if not fr.eth_need:
            return f"App / CAN->CAN only: {_local_text(fr, ecu)}"
        return ("CAN->ETH (" + ", ".join(fr.eth_need) + ")" + (f" + {_local_text(fr, ecu)}" if fr.app_rx or fr.can_to
                                                               else ""))
    if fr.kind != asis.APP:
        return f"{fr.kind}: not routed"
    if fr.com:
        return "Com TX (merged node), not routed"
    if fr.later:
        return "from LIN: later"
    if fr.eth_from:
        return f"ETH->CAN from {fr.eth_from}"
    return "ETH->CAN (HPC) / CAN->CAN (table)"


def _destination(fr: Frame, x) -> None:
    """Note where the zonal ECU sends a message it receives on CAN (leg *x* of the new paths)."""
    def add(items, v):
        if v and v not in items:
            items.append(v)
    if x.case == tobe.COM_CAN:
        add(fr.app_rx, x.leg.node)
    elif x.case == tobe.ETH:
        add(fr.eth_need, x.dst.ecu)
    elif x.case == tobe.CAN_CAN:
        add(fr.can_to, x.dst.bus)
    elif x.case == tobe.LATER:
        add(fr.later_to, x.dst.note or "LIN")


def _local_text(fr: Frame, ecu: str) -> str:
    """'Com of N1, N2 in ECU; CAN->CAN to BusX; to LIN Y: later' (what the zonal ECU does with a received message
    besides Ethernet)."""
    parts = ([f"Com of {', '.join(fr.app_rx)} in {ecu} (App)"] if fr.app_rx else []) + \
        ([f"CAN->CAN to {', '.join(fr.can_to)}"] if fr.can_to else []) + \
        [f"to {x}: later" for x in fr.later_to]
    return "; ".join(parts) or "no receiver outside the bus"


def frame_rows(g: Generation) -> list[tuple]:
    out = []
    eco = {b.name: b.ecu for b in g.buses}
    for b in g.buses:
        for fr in sorted(g.frames[b.name].values(), key=lambda f: (f.extended, f.can_id)):
            out.append((b.name, eco[b.name], fr.id_text, fr.name, fr.kind, fr.sender_text,
                        ", ".join(fr.receiver_list), "; ".join(fr.sources), gateway_text(fr, eco[b.name]),
                        fr.source_bus, "; ".join(fr.notes)))
    return out


def row_rows(g: Generation) -> list[tuple]:
    return [(r.routing, r.src_bus, r.src_msg, r.signal, ", ".join(r.dests), r.dst_msg, r.dst_signal) for r in g.rows]


def ethcom_rows(g: Generation) -> list[tuple]:
    return [(e.ecu, e.action, e.message, e.can_id, e.old_bus, ", ".join(e.peers), ", ".join(e.nodes),
             "; ".join(e.notes)) for e in g.eth_com]
