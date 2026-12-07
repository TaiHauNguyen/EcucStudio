"""Zonal migration, step 2: the message paths of the new (zonal) network, derived from the old ones (asis.py).

Every destination of every message of the old network (asis.Leg) is a pair sender -> receiver. With the places of
the nodes in the new network (config.py: merged into an Ethernet node, on a CAN bus of the new network, ignored)
each pair becomes one case:

    sender                       receiver                         what the Ethernet nodes do
    on CAN bus B                 on the same bus B                nothing (direct), unless the old gateway changed
                                                                  the message: then the owner of B still routes it
    on CAN of Z                  on another CAN bus of Z          Z: CAN -> CAN
    on CAN of Z                  merged into Z                    Z: Com RX from CAN
    merged into Z                on CAN of Z                      Z: Com TX on CAN (same CAN id and layout)
    on CAN of Z1 / merged in Z1  on CAN of Z2 / merged into Z2    Z1: CAN -> ETH or Com TX on ETH,
                                                                  Z2: ETH -> CAN or Com RX from ETH
    merged into E                merged into E                    internal (no network, RTE)

A receiver that got a message the old gateway built from routed signals (signal routing) needs that message on its
CAN bus: the Ethernet node that sends it there gets a signal gateway step (unless its own software sends it).
NM, diagnostic and XCP messages are not converted (listed). Pairs with an ignored node, a node without place, a
CAN bus without owner, or a LIN / Ethernet network of the old table are listed, not converted, except a message from
such a network to a CAN bus of a zonal ECU: the HPC will have the old gateway's LIN networks, so the zonal ECU gets it
from the HPC (ETH -> CAN) already now.

The old gateway (merged into the HPC) received every message it routed or that its DBC files give it. With the BSW
IO list of the HPC software (appio.py) such a pair goes to the HPC only when the message carries a signal the HPC
software uses (else case NOT_USED: nothing is sent to the HPC for it), and a message the HPC software uses that the
old gateway did not receive gets a pair to the HPC. The other receivers in the HPC (nodes merged into it, its CAN
buses) are not changed.

The CAN buses of the new network are checked: two messages with one CAN id, CAN FD frames on a classic bus, nodes
from a classic bus on a CAN FD bus, nodes from a bus with another baud rate.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from . import asis
from .config import BUS, HPC, IGNORE, MERGE, MigrationConfig, NewBus

MERGED, ON_CAN, IGNORED, NO_PLACE, EXTERNAL = "merged", "CAN", "ignored", "no place", "external"

# cases
DIRECT, CAN_CAN, COM_CAN, ETH, INTERNAL = "direct", "CAN->CAN", "Com (same ECU)", "Ethernet", "internal"
NOT_CONVERTED, LATER, SKIPPED, PROBLEM = "not converted", "later (LIN / no DBC)", "ignored", "no place"
NOT_USED = "not for the HPC"        # the old gateway received it, the HPC software does not use it (BSW IO list)
CASES = (ETH, CAN_CAN, COM_CAN, DIRECT, INTERNAL, NOT_CONVERTED, LATER, SKIPPED, NOT_USED, PROBLEM)

# steps of an Ethernet node
A_CAN_CAN, A_CAN_ETH, A_ETH_CAN = "CAN->CAN", "CAN->ETH", "ETH->CAN"
A_RX_CAN, A_RX_ETH, A_TX_CAN, A_TX_ETH, A_SIG = ("Com RX (CAN)", "Com RX (ETH)", "Com TX (CAN)", "Com TX (ETH)",
                                                 "signal gateway")
ACTIONS = (A_CAN_CAN, A_CAN_ETH, A_ETH_CAN, A_RX_CAN, A_RX_ETH, A_TX_CAN, A_TX_ETH, A_SIG)


@dataclass
class Place:
    kind: str                       # MERGED | ON_CAN | IGNORED | NO_PLACE | EXTERNAL
    ecu: str = ""                   # merged into / owner of the CAN bus
    bus: str = ""                   # CAN bus of the new network
    by_user: bool = False
    note: str = ""

    @property
    def text(self) -> str:
        if self.kind == MERGED:
            return f"in {self.ecu}"
        if self.kind == ON_CAN:
            return f"{self.bus} ({self.ecu or 'no ECU'})"
        if self.kind == IGNORED:
            return "ignored"
        if self.kind == EXTERNAL:
            return self.note
        return "? " + (self.note or "no place")


@dataclass
class Step:
    ecu: str
    action: str                     # one of ACTIONS
    message: str                    # message (PDU) the step handles
    detail: str = ""                # bus / peer


@dataclass
class NewLeg:
    flow: asis.Flow
    leg: asis.Leg
    src: Place
    dst: Place
    case: str
    text: str
    steps: list[Step] = field(default_factory=list)
    problem: str = ""


@dataclass
class BusCheck:
    bus: NewBus
    fd: bool
    nodes: list[tuple] = field(default_factory=list)        # (node, old bus)
    messages: dict = field(default_factory=dict)            # (id, extended) -> {name: [sender text]}
    problems: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


@dataclass
class EcuSummary:
    name: str
    role: str
    buses: list[str] = field(default_factory=list)
    merged: list[str] = field(default_factory=list)
    counts: dict = field(default_factory=dict)              # action -> number of messages
    internal: int = 0


@dataclass
class ToBe:
    legs: list[NewLeg] = field(default_factory=list)
    buses: list[BusCheck] = field(default_factory=list)
    ecus: list[EcuSummary] = field(default_factory=list)
    places: dict = field(default_factory=dict)              # (node, old bus) -> Place
    problems: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def legs_of(self, flow: asis.Flow) -> list[NewLeg]:
        return [x for x in self.legs if x.flow is flow]

    def counts(self) -> dict:
        out = {c: 0 for c in CASES}
        for x in self.legs:
            out[x.case] += 1
        return out

    def summary(self) -> str:
        c = self.counts()
        parts = [f"{c[k]} {k}" for k in CASES if c[k]]
        return (f"{len(self.legs)} sender -> receiver pairs: " + ", ".join(parts) +
                f"; {len(self.problems)} problem(s), {len(self.warnings)} warning(s)")


# ---------------------------------------------------------------------------- places
def old_bus_names(rep: asis.FlowReport) -> list[str]:
    return [b.name for b in rep.buses]


def node_buses(rep: asis.FlowReport) -> dict:
    """Old node -> its old buses (in DBC order)."""
    out: dict[str, list[str]] = {}
    for b in rep.buses:
        for n in b.db.nodes:
            out.setdefault(n, []).append(b.name)
    return out


def place_of(cfg: MigrationConfig, rep: asis.FlowReport, node: str, old_bus: str, buses=None) -> Place:
    buses = buses if buses is not None else cfg.effective_buses(old_bus_names(rep))
    by_name = {b.name: b for b in buses}
    p = cfg.places.get(node, "")
    if p == IGNORE:
        return Place(IGNORED, by_user=True)
    if p.startswith(MERGE):
        e = p[len(MERGE):]
        if cfg.eth(e) is None:
            return Place(NO_PLACE, by_user=True, note=f"(Ethernet node {e} does not exist)")
        return Place(MERGED, ecu=e, by_user=True)
    if p.startswith(BUS):
        b = by_name.get(p[len(BUS):])
        if b is None:
            return Place(NO_PLACE, by_user=True, note=f"(CAN bus {p[len(BUS):]} does not exist)")
        return Place(ON_CAN, ecu=b.ecu, bus=b.name, by_user=True)
    if node in rep.gateways:
        h = cfg.hpc()
        if h:
            return Place(MERGED, ecu=h, note="old gateway")
        return Place(NO_PLACE, note="(old gateway: no HPC)")
    b = next((x for x in buses if x.old == old_bus), None)
    if b is None:
        return Place(NO_PLACE, note=f"(no new bus is made from {old_bus})")
    return Place(ON_CAN, ecu=b.ecu, bus=b.name)


def node_rows(cfg: MigrationConfig, rep: asis.FlowReport) -> list[tuple]:
    """(node, old buses, TX, RX, place text, Ethernet node, set by the user) of every node of the old network."""
    buses = cfg.effective_buses(old_bus_names(rep))
    tx: dict[str, int] = {}
    rx: dict[str, int] = {}
    for b in rep.buses:
        for m in b.db.messages:
            for s in m.senders:
                tx[s] = tx.get(s, 0) + 1
            for r in m.receivers:
                rx[r] = rx.get(r, 0) + 1
    out = []
    for n, olds in node_buses(rep).items():
        places = [place_of(cfg, rep, n, o, buses) for o in olds]
        # a node on several old buses with no place on one of them: that comes first (the row is red)
        texts = list(dict.fromkeys(p.text for p in sorted(places, key=lambda p: p.kind != NO_PLACE)))
        ecus = list(dict.fromkeys(p.ecu for p in places if p.ecu))
        note = next((p.note for p in places if p.note == "old gateway"), "")
        out.append((n, ", ".join(olds), tx.get(n, 0), rx.get(n, 0),
                    " / ".join(texts) + (f"  ({note})" if note else ""), ", ".join(ecus), n in cfg.places))
    return out


# ---------------------------------------------------------------------------- paths
def _msg(rep: asis.FlowReport, bus: str, name: str):
    b = rep.bus(bus)
    return next((m for m in b.db.messages if m.name == name), None) if b else None


def _same_frame(rep, f: asis.Flow, leg: asis.Leg) -> bool:
    """The receiver gets the sender's own frame (same name, or same CAN id and length)."""
    if leg.message == f.message:
        return True
    m = _msg(rep, leg.bus, leg.message)
    return m is not None and m.can_id == f.can_id and m.extended == f.extended and m.length == f.length


def _classify(rep, f: asis.Flow, leg: asis.Leg, src: Place, dst: Place, hpc: str = "") -> NewLeg:
    x = NewLeg(f, leg, src, dst, PROBLEM, "")
    if f.kind != asis.APP:
        x.case, x.text = NOT_CONVERTED, f"{f.kind}: not converted"
        return x
    if src.kind == EXTERNAL and hpc and dst.kind == ON_CAN and dst.ecu and dst.ecu != hpc:
        # from a LIN network of the old gateway to a CAN bus of a zonal ECU: the HPC takes the old gateway's LIN
        # networks over (later); the zonal ECU already gets the message from the HPC on Ethernet (ETH->CAN), so
        # nothing changes on the zonal ECU when the HPC gets the LIN network
        x.case = ETH
        x.steps = [Step(dst.ecu, A_ETH_CAN, leg.message, dst.bus)]
        x.text = f"{src.note} at {hpc} (LIN later) -> {dst.ecu}: ETH->CAN on {dst.bus}"
        return x
    if src.kind == EXTERNAL or dst.kind == EXTERNAL:
        x.case, x.text = LATER, f"{(src if src.kind == EXTERNAL else dst).note}: later (no DBC file)"
        return x
    if IGNORED in (src.kind, dst.kind):
        who = "sender" if src.kind == IGNORED else "receiver"
        x.case, x.text = SKIPPED, f"{who} ignored"
        return x
    for p, who in ((src, "sender"), (dst, "receiver")):
        if p.kind == NO_PLACE:
            x.text = x.problem = f"{who} has no place {p.note}".strip()
            return x
        if p.kind == ON_CAN and not p.ecu:
            x.text = x.problem = f"CAN bus {p.bus} of the {who} has no Ethernet node"
            return x
    msg, sig = f.message, leg.signals
    built = not _same_frame(rep, f, leg)        # the old gateway made another message for this receiver
    dmsg = leg.message
    if src.kind == MERGED and dst.kind == MERGED:
        if src.ecu == dst.ecu:
            x.case, x.text = INTERNAL, f"inside {src.ecu} (no network)"
        else:
            x.case = ETH
            x.steps = [Step(src.ecu, A_TX_ETH, msg, dst.ecu), Step(dst.ecu, A_RX_ETH, msg, src.ecu)]
            x.text = f"{src.ecu}: Com TX on ETH -> {dst.ecu}: Com RX"
        return x
    if src.kind == MERGED:                      # -> on CAN
        if dst.ecu == src.ecu:
            x.case = COM_CAN
            x.steps = [Step(src.ecu, A_TX_CAN, dmsg, dst.bus)]
            x.text = f"{src.ecu}: Com TX on {dst.bus}" + (f" as {dmsg}" if dmsg != msg else "")
        else:
            x.case = ETH
            x.steps = [Step(src.ecu, A_TX_ETH, msg, dst.ecu), Step(dst.ecu, A_ETH_CAN, dmsg, dst.bus)]
            x.text = f"{src.ecu}: Com TX on ETH -> {dst.ecu}: ETH->CAN on {dst.bus}"
            if built:
                x.steps.append(Step(dst.ecu, A_SIG, dmsg, f"from {msg}" + (f" ({', '.join(sig)})" if sig else "")))
                x.text += f" (signal gateway into {dmsg})"
        return x
    if dst.kind == MERGED:                      # on CAN ->
        if dst.ecu == src.ecu:
            x.case = COM_CAN
            x.steps = [Step(src.ecu, A_RX_CAN, msg, src.bus)]
            x.text = f"{src.ecu}: Com RX from {src.bus}"
        else:
            x.case = ETH
            x.steps = [Step(src.ecu, A_CAN_ETH, msg, dst.ecu), Step(dst.ecu, A_RX_ETH, msg, src.ecu)]
            x.text = f"{src.ecu}: CAN->ETH from {src.bus} -> {dst.ecu}: Com RX"
        return x
    # on CAN -> on CAN
    if src.bus == dst.bus and not built:
        x.case, x.text = DIRECT, f"direct on {src.bus}"
        return x
    sig_text = f"from {msg}" + (f" ({', '.join(sig)})" if sig else "")
    if src.ecu == dst.ecu:
        x.case = CAN_CAN
        x.steps = [Step(src.ecu, A_CAN_CAN, dmsg, f"{src.bus} -> {dst.bus}")]
        x.text = f"{src.ecu}: CAN->CAN {src.bus} -> {dst.bus}"
    else:
        x.case = ETH
        x.steps = [Step(src.ecu, A_CAN_ETH, msg, dst.ecu), Step(dst.ecu, A_ETH_CAN, dmsg, dst.bus)]
        x.text = f"{src.ecu}: CAN->ETH from {src.bus} -> {dst.ecu}: ETH->CAN on {dst.bus}"
    if built:
        x.steps.append(Step(dst.ecu, A_SIG, dmsg, sig_text))
        x.text += f" (signal gateway into {dmsg})"
    return x


def _external(f: asis.Flow) -> Place:
    return Place(EXTERNAL, note=f"{f.origin_kind} {f.origin_bus}")


def plan(cfg: MigrationConfig, rep: asis.FlowReport) -> ToBe:
    out = ToBe()
    olds = old_bus_names(rep)
    buses = cfg.effective_buses(olds)
    _check_config(cfg, rep, buses, out)

    def place(node, bus):
        key = (node, bus)
        if key not in out.places:
            out.places[key] = place_of(cfg, rep, node, bus, buses)
        return out.places[key]

    for n, nb in node_buses(rep).items():
        for b in nb:
            place(n, b)
    hpc, use = cfg.hpc(), rep.hpc_use
    if getattr(cfg, "hpc_io", "") and use is None:
        out.problems.append(f"The BSW IO list of the HPC software cannot be read ({rep.hpc_error or 'not read'}): "
                            f"1 Old network")
    for f in rep.flows:
        if f.origin_kind != asis.CAN:
            src = _external(f)
        elif not f.origin_nodes:
            src = Place(NO_PLACE, note="(the source message is not in the DBC files)" if f.can_id is None or any(
                p.startswith("source not found") for p in f.problems) else "(no transmitter)")
        else:
            src = place(f.origin_nodes[0], f.origin_bus)
        legs = f.legs()
        app = use.flows.get(id(f)) if use is not None and hpc else None
        added = None
        for leg in legs + [None]:
            if leg is None:                     # the HPC software uses it, nothing of the old network brings it there
                if not app or f.kind != asis.APP or f.own or any(
                        y.dst.kind == MERGED and y.dst.ecu == hpc and y.case not in (NOT_CONVERTED, SKIPPED, PROBLEM,
                                                                                    NOT_USED)
                        for y in out.legs if y.flow is f):
                    break
                b = rep.bus(f.origin_bus)
                leg = added = asis.Leg(next(iter(b.gateways if b is not None else []), "") or hpc, f.origin_bus,
                                       f.message, uses=True)
            if leg is added:
                dst = Place(MERGED, ecu=hpc, note="HPC software")
            elif not leg.node:                  # the hop goes to a network without DBC file / message
                kind = asis.network_kind(leg.bus)
                if rep.bus(leg.bus) is not None:
                    dst = Place(NO_PLACE, note=f"(receivers unknown: {leg.message} is not in the DBC file)")
                elif kind == asis.CAN:
                    dst = Place(NO_PLACE, note=f"(no DBC file for {leg.bus})")
                else:
                    dst = Place(EXTERNAL, note=f"{kind} {leg.bus}")
            else:
                dst = place(leg.node, leg.bus)
            x = _classify(rep, f, leg, src, dst, hpc)
            if use is not None and hpc and leg.uses and dst.kind == MERGED and dst.ecu == hpc and \
                    x.case not in (NOT_CONVERTED, SKIPPED, INTERNAL):
                if not app:                     # the old gateway received it, the HPC software does not use it
                    x.case, x.steps, x.problem = NOT_USED, [], ""
                    x.text = "not sent to the HPC: its software does not use the message (BSW IO list)"
                else:
                    x.text += (f" (HPC software: {', '.join(app[:3])}{' …' if len(app) > 3 else ''}"
                               f"{'; the old gateway did not receive it' if leg is added else ''})")
            out.legs.append(x)
    if use is not None and hpc:
        if use.missing:
            out.warnings.append(f"{len(use.missing)} CAN signal(s) of the HPC software (BSW IO list, status ADD) are in "
                                f"no DBC file of the old network: {', '.join(use.missing[:8])}"
                                f"{' ...' if len(use.missing) > 8 else ''}")
        if use.other:
            out.warnings.append(f"{len(use.other)} LIN signal(s) of the HPC software (BSW IO list, status ADD): not "
                                f"applied, the LIN frames go to the HPC as before")
    _check_buses(cfg, rep, buses, out)
    _summaries(cfg, buses, out)
    return out


def _check_config(cfg, rep, buses, out: ToBe):
    if not cfg.ethernet:
        out.problems.append("No Ethernet node yet: add the HPC and the zonal ECUs (2 Zonal network)")
    elif not cfg.hpc():
        out.warnings.append("No Ethernet node is the HPC: the old gateway node has no place")
    names = [b.name for b in buses]
    for n in sorted({x for x in names if names.count(x) > 1}):
        out.problems.append(f"Two CAN buses are called {n}")
    for b in buses:
        if not b.ecu:
            out.problems.append(f"CAN bus {b.name}: choose the Ethernet node it belongs to")
        elif cfg.eth(b.ecu) is None:
            out.problems.append(f"CAN bus {b.name}: Ethernet node {b.ecu} does not exist")
        if b.old and rep.bus(b.old) is None:
            out.warnings.append(f"CAN bus {b.name} is made from the old bus {b.old}, which no DBC file has")
    known = set(node_buses(rep))
    for n, p in cfg.places.items():
        if n not in known:
            continue
        if p.startswith(MERGE) and cfg.eth(p[len(MERGE):]) is None:
            out.problems.append(f"node {n}: Ethernet node {p[len(MERGE):]} does not exist")
        if p.startswith(BUS) and p[len(BUS):] not in names:
            out.problems.append(f"node {n}: CAN bus {p[len(BUS):]} does not exist")


def _bus_fd(rep, b: NewBus, nodes) -> bool:
    if b.fd is not None:
        return b.fd
    old = rep.bus(b.old) if b.old else None
    if old is not None:
        return old.db.has_fd
    return any(rep.bus(o).db.has_fd for _, o in nodes if rep.bus(o) is not None)


def _check_buses(cfg, rep, buses, out: ToBe):
    by_bus: dict[str, list] = {b.name: [] for b in buses}
    for (n, o), p in out.places.items():
        if p.kind == ON_CAN and p.bus in by_bus:
            by_bus[p.bus].append((n, o))
    checks = {}
    for b in buses:
        nodes = by_bus[b.name]
        c = BusCheck(b, _bus_fd(rep, b, nodes), nodes)
        checks[b.name] = c
        ref = rep.bus(b.old) if b.old else None
        for n, o in nodes:
            ob = rep.bus(o)
            if ob is None or o == b.old:
                continue
            if c.fd and not ob.db.has_fd:
                c.warnings.append(f"{n} comes from the classic CAN bus {o}: on the CAN FD bus {b.name} it must "
                                  f"tolerate CAN FD frames")
            if ref is not None and ob.db.baudrate and ref.db.baudrate and ob.db.baudrate != ref.db.baudrate:
                c.warnings.append(f"{n} comes from {o} ({ob.db.baudrate} bit/s), {b.name} runs at "
                                  f"{ref.db.baudrate} bit/s")

    def add(bus, m, name, who):
        c = checks.get(bus)
        if c is None or m is None:
            return
        c.messages.setdefault((m.can_id, m.extended), {}).setdefault(name, [])
        if who not in c.messages[(m.can_id, m.extended)][name]:
            c.messages[(m.can_id, m.extended)][name].append(who)
        if not c.fd and (m.fd or m.length > 8):
            c.problems.append(f"{name} ({m.id_text}) is a CAN FD frame ({m.length} bytes), {bus} is a classic "
                              f"CAN bus")

    for f in rep.flows:                          # what the nodes on the bus send
        if f.origin_kind != asis.CAN or not f.origin_nodes:
            continue
        p = out.places.get((f.origin_nodes[0], f.origin_bus))
        if p is not None and p.kind == ON_CAN:
            add(p.bus, _msg(rep, f.origin_bus, f.message), f.message, f.origin_nodes[0])
    for x in out.legs:                           # what the Ethernet node sends on the bus
        for s in x.steps:
            if s.action in (A_TX_CAN, A_ETH_CAN, A_CAN_CAN):
                add(x.dst.bus, _msg(rep, x.leg.bus, x.leg.message), x.leg.message, s.ecu)
    for c in checks.values():
        for (cid, ext), names in sorted(c.messages.items(), key=lambda kv: (kv[0][1], kv[0][0])):
            if len(names) > 1:
                idt = f"0x{cid:08X}" if ext else f"0x{cid:03X}"
                c.problems.append(f"CAN id {idt} twice on {c.bus.name}: " +
                                  ", ".join(f"{n} (from {', '.join(w)})" for n, w in sorted(names.items())))
        c.problems = list(dict.fromkeys(c.problems))
        out.problems += [f"CAN bus {c.bus.name}: {p}" for p in c.problems]
        out.warnings += [f"CAN bus {c.bus.name}: {w}" for w in c.warnings]
        if not c.nodes and not c.messages:
            out.warnings.append(f"CAN bus {c.bus.name}: no node and no message (empty)")
    out.buses = list(checks.values())
    for x in out.legs:
        if x.problem:
            out.problems.append(f"{x.flow.message} -> {x.leg.node or '?'} @ {x.leg.bus}: {x.problem}")
    out.problems = list(dict.fromkeys(out.problems))


def _summaries(cfg, buses, out: ToBe):
    """Per Ethernet node: what it does, counted in messages (one Ethernet PDU per message for CAN->ETH and Com TX on
    ETH, whatever the number of receivers; else one per message and bus / peer)."""
    for e in cfg.ethernet:
        s = EcuSummary(e.name, e.role, buses=[b.name for b in buses if b.ecu == e.name])
        s.merged = sorted({n for (n, _), p in out.places.items() if p.kind == MERGED and p.ecu == e.name})
        keys: dict[str, set] = {}
        internal = set()
        for x in out.legs:
            if x.case == INTERNAL and x.src.ecu == e.name:
                internal.add((x.flow.origin_bus, x.flow.message))
            for st in x.steps:
                if st.ecu == e.name:
                    key = st.message if st.action in (A_CAN_ETH, A_TX_ETH) else (st.message, st.detail)
                    keys.setdefault(st.action, set()).add(key)
        s.counts = {a: len(v) for a, v in keys.items()}
        s.internal = len(internal)
        out.ecus.append(s)


# ---------------------------------------------------------------------------- tables for the views and the report
LEG_COLUMNS = ("CAN ID", "Message", "Type", "From node", "Old bus", "From (new)", "To node", "Old to bus", "To (new)",
               "Case", "New path", "Old path", "Message on that bus", "Signals", "Problem")
ECU_COLUMNS = ("Ethernet node", "Role", "CAN buses", "Merged nodes") + ACTIONS + ("Internal",)
BUS_COLUMNS = ("CAN bus", "Ethernet node", "Made from old bus", "CAN FD", "Nodes", "Messages", "Problems",
               "Warnings")
NODE_COLUMNS = ("Node", "Old bus(es)", "TX", "RX", "New place", "Ethernet node", "Set by")


def leg_rows(tobe: ToBe) -> list[tuple]:
    out = []
    for x in tobe.legs:
        f, leg = x.flow, x.leg
        node = ", ".join(f.origin_nodes) if f.origin_kind == asis.CAN else f"({f.origin_kind})"
        out.append((f.id_text, f.message, f.kind, node or "?", f.origin_bus, x.src.text, leg.node or "?", leg.bus,
                    x.dst.text, x.case, x.text, leg.via or "direct", leg.message, ", ".join(leg.signals),
                    x.problem))
    return out


def ecu_rows(tobe: ToBe) -> list[tuple]:
    return [(s.name, "HPC (not generated)" if s.role == HPC else "zonal", ", ".join(s.buses), ", ".join(s.merged),
             *[s.counts.get(a, "") for a in ACTIONS], s.internal or "") for s in tobe.ecus]


def bus_rows(tobe: ToBe) -> list[tuple]:
    return [(c.bus.name, c.bus.ecu, c.bus.old, "yes" if c.fd else "",
             ", ".join(f"{n}" + (f" (from {o})" if o != c.bus.old else "") for n, o in c.nodes),
             len(c.messages), "; ".join(c.problems), "; ".join(c.warnings)) for c in tobe.buses]


def place_rows(cfg: MigrationConfig, rep: asis.FlowReport) -> list[tuple]:
    return [r[:6] + ("user" if r[6] else "default",) for r in node_rows(cfg, rep)]
