"""Com PDUs on Ethernet of DBC nodes merged into an ECU of the main window's network (zonal migration).

The network file lists them per ECU (EcuNode.com, written by the Zonal Migration, gateway/migration/generate.py):
the message, TX (the software of the merged nodes sends it) or RX (it receives it), the peers (receiving Ethernet nodes
/ the sending one), the bus of the old network whose DBC file defines it (TopologyConfig.com_dbcs) and the merged
nodes. They are written like the ETH Database writes them (gateway/ethdb): PDU, I-SIGNALs, SYSTEM-SIGNALs, data types
copied from the Vector DBC converter output of the old DBC files, so that the names are the ones of the old DBC
import and the software of the merged nodes keeps its data mapping.

* ECU with CAN buses: into its gateway file, on the gateway's sockets (one socket per node: one socket connection
  per peer carries the gateway routes and the Com PDUs). Elements the ECU's DBC import already has (the converter
  run as DaVinci runs it: its own DBC files + the gateway's .vsde, ECU extract: PDUs of the same message on a bus of
  the same name, SYSTEM-SIGNALs, data types, I-PDU groups) are referenced, not copied. A message the ECU receives from a peer whose CAN id its gateway also routes to CAN from
  the same peer is one PDU on the link when both have the same header id (decided with the header ids:
  TopologyPlan.com_shared; without channel ids the user's layout rule): the Com signals are added to the
  gateway's Ethernet PDU, which gets the longest length (DaVinci: PduR from SoAd to Com and CanIf).
* ECU without CAN bus: a file of its own with only the Com PDUs (as the ETH Database writes it).

PDU collection (SoAd nPdu): the Com TX PDUs follow the ECU's collection settings, as its gateway's CAN -> ETH PDUs
(GatewayConfig.ethernet.collection: collect / immediate by the mode, or "eth_send" of the Com row); they share the
socket and its nPdu buffer with the gateway's PDUs.

Header ids: the one the topology plan chose (TopologyPlan.com_ids: <channel id><CAN id> of the old bus, or the id of
the PDU another ECU sends), else the one of the peer's gateway route of that message (ETH -> CAN from this ECU, CAN ->
ETH to it), else the CAN id; checked unique per link with the ECU's own gateway routes. A Com RX from the HPC shares the
gateway's Ethernet PDU only when both have the same header id (the copy of the old DBC file is the one of the same CAN
bus); else it is a PDU of its own (<channel id of the old bus><CAN id>) that the HPC sends too.
"""
from __future__ import annotations

import collections
import copy
import hashlib
import os
from dataclasses import dataclass, field

from ..arxml import q
from . import linarxml, lineth, vsde, xmlorder
from .ethdb import planner as eplanner
from .ethdb import vlc
from .ethdb.config import EthDbConfig, EthDbNode
from .ethdb.planner import RX, TX, MessagePlan, Source
from .ethdb.writer import GROUP_PKG, ComMixin, EthDbWriter, _strip_ws
from .planner import APP, CAN_TO_ETH, ETH_TO_CAN, NOT_ROUTED, OFF, sanitize
from .writer import Writer, extension_data
from .xmlorder import E, R

DIRECTION_TEXT = {TX: "Com TX (ETH)", RX: "Com RX (ETH)"}


def rows_of(t, ecu: str) -> list[dict]:
    """Com PDUs on Ethernet of ECU *ecu* in network *t* (EcuNode.com)."""
    node = t.ecu(ecu)
    return list(getattr(node, "com", None) or []) if node is not None else []


def com_ecus(t) -> list[str]:
    return [e.name for e in t.ecus if getattr(e, "com", None) or getattr(e, "lin", None)]


def has_com(t, ecu: str) -> bool:
    """ECU *ecu* has Com PDUs on Ethernet: of merged nodes (EcuNode.com) or LIN frames (EcuNode.lin)."""
    node = t.ecu(ecu)
    return node is not None and bool(getattr(node, "com", None) or getattr(node, "lin", None))


def eth_config(t, target: str, rows: list[dict]) -> EthDbConfig:
    """ETH database view of the Com PDUs of *target*: the network's nodes and ports, the merged nodes as members,
    sender / receivers and origin copy of every message as listed, the PDU collection of the ECU (its gateway's)."""
    cfg = EthDbConfig(dbcs=list(t.com_dbcs), target=target, vlan=t.ethernet.vlan_id,
                      netmask=t.ethernet.netmask or "255.255.255.0")
    me = t.ecu(target)
    if me is not None and me.gateway.schema:       # as the gateway files (AUTOSAR release of the DaVinci version)
        cfg.schema = me.gateway.schema
    for n in [*t.ecus, *t.peers]:
        port, _rx = t.ports(n)
        inst = ""
        if n.name == target and getattr(n, "gateway", None) is not None and n.gateway.ecu:
            inst = n.gateway.ecu.rsplit("/", 1)[-1]
        cfg.nodes.append(EthDbNode(n.name, (n.ip or "").strip(), (n.mac or "").strip(), port, inst))
    for r in rows:
        msg, peers = r.get("message", ""), [p for p in r.get("peers") or [] if p and p != target]
        if not msg or not peers:
            continue
        for n in r.get("nodes") or []:
            cfg.members.setdefault(n, target)
        if r.get("direction") == TX:
            cfg.set_route(msg, target, peers)
        else:
            cfg.set_route(msg, peers[0], [target])
        if r.get("bus"):
            cfg.origins[msg] = r["bus"]
        if r.get("direction") == TX and r.get("eth_send") in ("collect", "immediate"):
            cfg.eth_send[msg] = r["eth_send"]
    gw = getattr(me, "gateway", None) if me is not None else None
    if gw is not None:                      # PDU collection as the ECU's gateway (one socket, one nPdu buffer)
        cfg.collection = copy.deepcopy(gw.ethernet.collection)
    else:
        cfg.collection.enabled = False
    return cfg


@dataclass
class ComPlan:
    target: str
    cfg: EthDbConfig | None = None
    ep: eplanner.EthDbPlan | None = None
    src: Source | None = None
    rows: list[MessagePlan] = field(default_factory=list)
    ids: dict = field(default_factory=dict)          # (direction, message) -> {peer: header id}
    shared: dict = field(default_factory=dict)       # message -> gateway Route (Com RX on the gateway's ETH PDU)
    lin_bus: dict = field(default_factory=dict)      # (direction, message) -> LIN bus (frames of a LIN bus)
    external: set = field(default_factory=set)       # paths of the ECU's DBC import (referenced, not copied)
    system_signals: dict = field(default_factory=dict)  # I-SIGNAL short name -> SYSTEM-SIGNAL of a LIN ARXML file
    system: str = ""                                  # SYSTEM of the ECU's DaVinci project (empty = auto)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    infos: list[str] = field(default_factory=list)

    @property
    def enabled_rows(self) -> list[MessagePlan]:
        return [r for r in self.rows if r.enabled and not r.blocked]

    @property
    def ok(self) -> bool:
        return not self.errors


def _source(cfg: EthDbConfig, cache: dict, log=None) -> Source:
    paths = cfg.dbc_paths()
    key = ("src",) + tuple((os.path.normcase(p), os.path.getmtime(p) if os.path.isfile(p) else 0) for p in paths)
    if key not in cache:
        cache[key] = Source(cfg, log=log)
    return cache[key]


def imported_paths(dbcs: list[str], cache: dict, log=None, ecu: str = "", extension: bytes = b"",
                   more_ecus=()) -> set[str]:
    """Element paths DaVinci has for ECU *ecu* when *dbcs* (DBC and LDF files) are imported with the .vsde file
    content *extension*: the converter is run as DaVinci runs it and only the ECU's part is read (signals of a CAN PDU
    Com does not send, e.g. one fed from Ethernet, are not in it). *more_ecus*: other nodes that are the ECU (the LIN
    master of its LDF files), their parts are added."""
    if not dbcs:
        return set()
    digest = hashlib.sha1(extension).hexdigest()[:16]
    more = tuple(e for e in more_ecus if e and e != ecu)
    key = ("imported", ecu, more, digest) + tuple((os.path.normcase(p), os.path.getmtime(p) if os.path.isfile(p)
                                                   else 0) for p in dbcs)
    if key not in cache:
        from .base import Base
        files = list(dbcs)
        if extension:
            d = os.path.join(vlc.cache_dir(), "vsde")
            os.makedirs(d, exist_ok=True)
            path = os.path.join(d, f"{digest}.vsde")
            with open(path, "wb") as fh:
                fh.write(extension)
            files.append(path)
        out, notes = vlc.convert(files, vlc.find(), log, extracts=True)
        bad = [n for n in notes if n.startswith("[error] Cannot open")]
        if bad:                         # DaVinci cannot import that file either
            raise RuntimeError("; ".join(bad))
        paths = set(Base(vlc.ecu_output(out, ecu)).path_of.values()) if ecu or not more else set()
        for e in more:
            extract = vlc.ecu_output(out, e)
            if extract != out:          # only the ECU's own part, never the whole output
                paths |= set(Base(extract).path_of.values())
        cache[key] = paths
    return cache[key]


def _message_names(dbcs: list[str], cache: dict) -> set[str]:
    from . import dbcread
    out = set()
    for p in dbcs:
        key = ("names", os.path.normcase(p), os.path.getmtime(p) if os.path.isfile(p) else 0)
        if key not in cache:
            try:
                cache[key] = {m.name for m in dbcread.load(p).messages}
            except (OSError, ValueError):
                cache[key] = set()
        out |= cache[key]
    return out


def _gateway_id(tp, target: str, r: MessagePlan, peer: str):
    """(header id, note) of message *r* on the link with *peer* when a gateway route of the network carries it."""
    pl = tp.plans.get(peer) if tp is not None else None
    if pl is not None:
        for g in pl.enabled_routes:
            if g.message.name != r.name or g.header_id < 0:
                continue
            if r.direction == TX and g.direction == ETH_TO_CAN and g.peers[:1] == [target]:
                return g.header_id, f"as {peer} takes it (ETH->CAN)"
            if r.direction == RX and g.direction == CAN_TO_ETH and target in g.peers:
                return g.header_id, f"as {peer} sends it (CAN->ETH)"
    return None, ""


def make_com_plan(t, tp, target: str, cache: dict | None = None, log=None, converter_output: str | None = None,
                  external: set | None = None) -> ComPlan:
    """Com PDUs on Ethernet of ECU *target* of network *t*; *tp* is the topology plan of the network (header ids of
    the gateway routes, the target's own gateway). *external*: paths of the target's DBC import (default: from the
    converter output of its DBC files)."""
    cache = cache if cache is not None else {}
    cp = ComPlan(target)
    me = t.ecu(target)
    cp.system = me.gateway.system.strip() if me is not None and (me.gateway.system or "").startswith("/") else ""
    every = rows_of(t, target)
    if every and not t.com_dbcs:
        cp.errors.append(f"{target}: the network file lists Com PDUs on Ethernet but not the DBC files that define "
                         f"them: make the files again with the Zonal Migration (Generate files...).")
        every = []
    lin = lineth.com_part(t, target, _message_names(t.com_dbcs, cache) if every and lineth.inputs(t, target)
                          else ())
    cp.errors += lin.errors
    cp.warnings += lin.warnings
    cp.lin_bus = dict(lin.buses)
    cp.system_signals = dict(lin.system_signals)
    lin_rows = {(w["direction"], w["message"]): w for w in lin.rows}
    merged = every
    every = every + lin.rows
    wanted = [r for r in every if r.get("enabled", True)]
    if not every:
        cp.infos += lin.infos
        return cp
    if converter_output is None and not vlc.find():
        cp.errors.append(f"{target}: the Com PDUs on Ethernet are copied from the Vector DBC converter output of the "
                         f"DBC files (old network, Ethernet copy of the LIN frames), but the converter "
                         f"(LegacyDb2SystemDescrConverter.exe) was not found: set DVCfgCmd.exe in EcucStudio's project "
                         f"settings (the converter is in <SIP>/Core/Misc/LegacyDb2SystemDescrConverter/Application), "
                         f"then analyze again.")
        return cp
    cfg = cp.cfg = eth_config(t, target, every)
    cfg.dbcs = (list(t.com_dbcs) if merged else []) + lin.dbcs
    try:
        if converter_output is not None:
            cp.src = Source(cfg, converter_output)
        else:
            cp.src = _source(cfg, cache, log)
    except (OSError, RuntimeError, ValueError) as exc:
        cp.errors.append(f"{target}: Com PDUs on Ethernet: {exc}")
        return cp
    node = t.ecu(target)
    own = tp.plans.get(target) if tp is not None else None
    if external is not None:
        cp.external = set(external)
    elif node is not None and ((node.gateway.buses and own is not None) or lin.ldfs):
        try:
            if node.gateway.buses and own is not None:
                ecu = next((n for n in (vsde.converter_ecu(b) for b in own.buses) if n), target)
                cp.external = imported_paths([b.dbc for b in node.gateway.buses if b.dbc] + lin.ldfs, cache, log,
                                             ecu, extension_data(own), lin.masters)
            else:                           # no CAN bus: its LDF import only
                cp.external = imported_paths(lin.ldfs, cache, log, "", b"", lin.masters)
        except (OSError, RuntimeError, ValueError) as exc:
            cp.errors.append(f"{target}: the DBC / LDF files of {target} cannot be converted (to find what its "
                             f"import already has): {exc}")
            return cp
    if external is None:                    # LIN clusters of ARXML files: the project imports the whole file
        for path in lin.arxmls:
            try:
                cp.external |= linarxml.paths(path)
            except (OSError, ValueError) as exc:
                cp.errors.append(f"{target}: {os.path.basename(path)} cannot be read: {exc}")
                return cp
    ep = cp.ep = eplanner.make_plan(cfg, cp.src, target)
    by_key = {(r.direction, r.name): r for r in ep.rows}
    for w in every:
        d, msg = w.get("direction"), w.get("message", "")
        r = by_key.get((d, msg))
        if r is None:
            cp.warnings.append(f"Com {d} {msg}: not in the DBC files of the old network (or no peer): not generated")
            continue
        # sender / receivers come from the network file, not from the DBC: no "chosen by hand" note
        r.notes = [x for x in r.notes if not x.startswith(("sender chosen by hand", "receivers chosen by hand"))]
        if w.get("note"):
            r.notes.append(w["note"])
        if w.get("nodes") and "lin" not in w:
            r.notes.append("merged node(s): " + ", ".join(w["nodes"]))
        if w not in wanted:
            r.enabled, r.reason = False, "switched off"
        elif r.blocked:
            cp.warnings.append(f"Com {d} {msg}: cannot be put on Ethernet ({r.blocked})")
        cp.rows.append(r)
    ep.rows = list(cp.rows)
    ep.warnings[:] = [x for x in ep.warnings if "unknown Ethernet ECU" not in x]
    _collection_messages(cp, own)
    # header ids: as the peer's gateway carries the message, else the CAN id; one PDU with the own gateway
    com_ids = getattr(tp, "com_ids", None) or {}
    for r in cp.enabled_rows:
        ids, notes = {}, set()
        w = lin_rows.get((r.direction, r.name))
        if w is not None:                   # a LIN frame: <type LIN> <channel id> <frame id>
            r.header_id = w["header_id"]
            r.header_note = f"LIN: type 0x01, channel 0x{w['channel']:02X}, frame id 0x{w['frame_id']:02X}"
            cp.ids[(r.direction, r.name)] = {p: r.header_id for p in r.peers}
            continue
        if r.direction == RX and own is not None:
            shares = getattr(tp, "com_shared", None)
            if shares is not None:          # decided with the header ids (topology: the layout rule)
                g = shares.get((target, r.name))
                if g is not None and any(g is x for x in own.routes):
                    cp.shared[r.name] = g
                elif (target, r.name) in getattr(tp, "com_notes", {}):
                    r.notes.append(tp.com_notes[(target, r.name)])
            else:                           # no topology plan: the same message and length
                cands = [x for x in own.enabled_routes if x.direction == ETH_TO_CAN and x.fanout_of is None and
                         x.message.name == r.name and x.peers[:1] == r.peers[:1]]
                g = next((x for x in cands if x.length == r.message.length and not x.fanout_conflict), None)
                if g is not None:
                    cp.shared[r.name] = g
                elif cands:
                    r.notes.append(f"a PDU of its own: {target} also routes it to CAN from {r.peers[0]} with "
                                   f"{cands[0].length} bytes ({cands[0].bus.name}), the old DBC file has "
                                   f"{r.message.length}")
        g = cp.shared.get(r.name) if r.direction == RX else None
        for p in r.peers:
            if g is not None:               # one PDU: the header id of the gateway's Ethernet PDU
                ids[p] = g.header_id
                notes.add("the PDU of the gateway (ETH->CAN)")
                continue
            hid, note = com_ids.get((target, p, r.name) if r.direction == TX else (p, target, r.name), (None, ""))
            if hid is None:
                hid, note = _gateway_id(tp, target, r, p)
            if hid is None:
                hid, note = r.message.can_id, "CAN id"
            ids[p] = hid
            notes.add(note)
        cp.ids[(r.direction, r.name)] = ids
        if ids:
            r.header_id = next(iter(ids.values()))
            r.header_note = "; ".join(sorted(notes))
        if g is not None:
            r.shared_route = g
            r.notes.append(f"one PDU with the gateway route {g.key} (ETH->CAN from {r.peers[0]}): Com receives the "
                           f"gateway's Ethernet PDU" + (f" ({g.eth_length} bytes)" if g.eth_length else ""))
    _check_links(cp, own)
    mine = [r for r in cp.enabled_rows if (r.direction, r.name) not in lin_rows]
    if mine:
        n_tx = sum(1 for r in mine if r.direction == TX)
        cp.infos.append(f"{target}: {len(mine)} Com PDU(s) on Ethernet of merged nodes ({n_tx} sent, "
                        f"{len(mine) - n_tx} received)")
    cp.infos += lin.infos
    return cp


def _collection_messages(cp: ComPlan, own):
    """PDU collection of the Com TX PDUs that stay on (planned again by the ETH database planner after the rows the
    network file switches off) and its texts; the ones the gateway of the ECU reports too (no timeout, buffer above
    one UDP datagram) only for an ECU without gateway plan."""
    ep = cp.ep
    for kind in ("errors", "warnings", "infos"):
        getattr(ep, kind)[:] = [x for x in getattr(ep, kind) if not x.startswith("PDU collection")]
    ep.load = []
    for r in ep.rows:
        r.eth_send, r.eth_send_why = "", ""
    eplanner._plan_collection(ep)
    for kind in ("errors", "warnings", "infos"):
        for x in getattr(ep, kind):
            if not x.startswith("PDU collection"):
                continue
            if own is not None and ("collection timeout" in x or "IP fragmented" in x):
                continue
            text = x.replace("PDU collection", "PDU collection of the Com PDUs", 1)
            getattr(cp, kind).append(f"{cp.target}: {text}" if kind == "errors" else text)
    if own is None or not any(r.eth_send for r in cp.enabled_rows if r.direction == TX):
        return
    if any(r.eth_send for r in own.enabled_routes):
        return                              # the gateway already reports sockets it does not create
    for (d, peer), sp in own.sides.items():
        if d == CAN_TO_ETH and not sp.local_new and any(peer in r.peers for r in cp.enabled_rows
                                                        if r.direction == TX and r.eth_send):
            cp.warnings.append(f"PDU collection of the Com PDUs: socket {sp.local.rsplit('/', 1)[-1]} is not created "
                               f"by this file: set SoAdSocketnPduUdpTxBufferMin and SoAdSocketUdpTriggerTimeout of its "
                               f"socket connection group in DaVinci (the trigger mode of every PDU is in the file).")
            break


def eth_send_label(r: MessagePlan, cp: ComPlan) -> str:
    """ETH send column of a Com TX PDU, as planner.eth_send_label for a gateway route."""
    if r.direction != TX or not r.eth_send:
        return ""
    if r.eth_send == "collect":
        t = cp.cfg.collection.timeout_ms if cp.cfg is not None else 0
        return f"collect <= {t:g} ms" + (" (chosen)" if r.eth_send_why == "chosen" else "")
    return "immediate" + (f" ({r.eth_send_why})" if r.eth_send_why else "")


def _check_links(cp: ComPlan, own):
    """A header id must be unique per link: the target's gateway routes and its Com PDUs together (a Com RX on the
    gateway's Ethernet PDU is that PDU)."""
    target = cp.target
    links: dict[tuple, dict] = collections.defaultdict(lambda: collections.defaultdict(set))
    if own is not None:
        for g in own.enabled_routes:
            if g.header_id < 0 or g.fanout_of is not None:
                continue
            what = f"{g.message.name} (gateway {g.bus.name})"
            if g.direction == CAN_TO_ETH:
                for p in g.peers:
                    links[(target, p)][g.header_id].add(what)
            elif g.peers:
                links[(g.peers[0], target)][g.header_id].add(what)
    for r in cp.enabled_rows:
        if r.direction == RX and r.name in cp.shared:
            continue
        for p, hid in cp.ids.get((r.direction, r.name), {}).items():
            links[(target, p) if r.direction == TX else (p, target)][hid].add(f"{r.name} (Com {r.direction})")
    for (a, b), ids in links.items():
        for hid, names in ids.items():
            if len(names) > 1 and hid >> 24 == lineth.TYPE_LIN:
                cp.errors.append(f"Header id 0x{hid:08X} twice on the link {a} -> {b}: {', '.join(sorted(names))} "
                                 f"(LIN frames of the same id on two LIN buses: give the LIN buses different channel "
                                 f"ids, 2 Buses, double-click the row)")
            elif len(names) > 1:
                cp.errors.append(f"Header id 0x{hid:08X} twice on the link {a} -> {b}: {', '.join(sorted(names))} "
                                 f"(give each CAN bus its own channel id: header id <channel id><CAN id>; or switch "
                                 f"one Com PDU off in the network file, or disable the gateway route)")


# ---------------------------------------------------------------------------- rows for the window / report
def row_values(cp: ComPlan) -> list[tuple]:
    """Rows like gateway/report.COLUMNS for the route table of the main window."""
    out = []
    for r in cp.rows:
        m = r.message
        on = r.enabled and not r.blocked
        ids = cp.ids.get((r.direction, r.name), {})
        hid = ", ".join(sorted({f"0x{v:08X}" for v in ids.values()}))
        lin = cp.lin_bus.get((r.direction, r.name))
        out.append((APP if on else (OFF if not r.enabled else NOT_ROUTED), "", DIRECTION_TEXT[r.direction],
                    f"{lin} (LIN)" if lin else r.bus, r.name, f"0x{m.can_id:02X}" if lin else m.id_text,
                    ("EXT" if m.extended else "STD") + (" FD" if m.fd else ""), m.length, m.cycle_ms or "",
                    "", (r.pdu or "").rsplit("/", 1)[-1], ", ".join(r.peers) if on else "",
                    eth_send_label(r, cp) if on else "",
                    hid if on else "", r.header_note if on else "",
                    "; ".join(([r.reason] if not on and r.reason else []) + ([r.blocked] if r.blocked else [])
                              + r.notes)))
    return out


# ---------------------------------------------------------------------------- writers
class GatewayComWriter(ComMixin, Writer):
    """The gateway file of an ECU with its Com PDUs on Ethernet, on the gateway's sockets."""

    rx_all_signals = True           # every signal of an RX PDU reaches Com (ports for the software)

    def __init__(self, plan, base, cp: ComPlan):
        Writer.__init__(self, plan, base)
        self._com_init(cp.ep, cp.src, cp.external)
        self.system_signals = dict(cp.system_signals)
        self.cp = cp

    def side_of(self, r: MessagePlan, peer: str):
        return self.p.sides[(CAN_TO_ETH if r.direction == TX else ETH_TO_CAN, sanitize(peer))]

    def collects(self, sp) -> bool:
        """The gateway's CAN -> ETH PDUs or the Com TX PDUs on socket *sp* are collected / sent through the nPdu
        buffer: the socket gets the buffer size and timeout."""
        mine = lambda peer: getattr(self.p.sides.get((CAN_TO_ETH, sanitize(peer))), "local", None) == sp.local
        return Writer.collects(self, sp) or any(r.eth_send and r.direction == TX and any(mine(x) for x in r.peers)
                                                for r in self.cp.enabled_rows)

    def header_id_for(self, r: MessagePlan, peer: str) -> int:
        return self.cp.ids.get((r.direction, r.name), {}).get(peer, r.header_id)

    def com_name(self, parent: str, name: str) -> str:
        return self.b.free_name(parent, name)

    def group_path(self, bus: str, suffix: str) -> str:
        # never the name of a group of the ECU's DBC import (<ECU>_o<bus>_Rx / _Tx), also not of a later one; the
        # Ethernet copy of a LIN bus is named <bus>_Eth already
        tail = "" if bus.endswith(lineth.SUFFIX) else "_Eth"
        return f"{GROUP_PKG}/{self.p.ecu_name}_o{bus}{tail}_{suffix}"

    def apply(self) -> None:
        Writer.apply(self)
        for r in self.cp.enabled_rows:
            g = self.cp.shared.get(r.name) if r.direction == RX else None
            if g is not None:
                self.receive_on(r, g)
            else:
                self.message(r)
        self.pdu_groups()
        self.fibex_refs()
        for path, owners in sorted(self.unresolved.items()):
            self.warnings.append(f"Com on Ethernet: reference not copied (not in the converter output or not a data "
                                 f"element): {path} (from {', '.join(sorted(owners)[:3])})")

    def receive_on(self, r: MessagePlan, g):
        """Com RX of *r* on the Ethernet PDU of gateway route *g* (ETH -> CAN of the same message from the same peer):
        the signal mappings of the old DBC's PDU are added to it, its triggering gets the signal triggerings with the
        ECU's ports."""
        b = self.b
        eth_pt = self._eth_pts.get(id(g))
        pdu = b.ref(b.el(eth_pt), "I-PDU-REF") if eth_pt else None
        pdu_el = b.el(pdu) if pdu else None
        conv_pdu = self.conv.b.el(r.pdu) if r.pdu else None
        if pdu_el is None or conv_pdu is None:
            self.warnings.append(f"Com RX {r.name}: the Ethernet PDU of the gateway route was not found; Com does not "
                                 f"receive it")
            return
        maps = xmlorder.ensure(pdu_el, "I-SIGNAL-TO-PDU-MAPPINGS")
        have = {(m.findtext(q("SHORT-NAME")) or "").strip() for m in maps}
        for m in conv_pdu.iter(q("I-SIGNAL-TO-I-PDU-MAPPING")):
            name = (m.findtext(q("SHORT-NAME")) or "").strip()
            if name in have:
                continue
            for tag in ("I-SIGNAL-REF", "I-SIGNAL-GROUP-REF"):
                ref = m.find(q(tag))
                if ref is not None and ref.text and b.el(ref.text.strip()) is None:
                    self.copy_element(ref.text.strip())
                if tag == "I-SIGNAL-REF" and ref is not None and ref.text:
                    self.add_fibex("I-SIGNAL", ref.text.strip())
            dup = copy.deepcopy(m)
            _strip_ws(dup)
            for e in dup.iter():
                if isinstance(e.tag, str):
                    e.attrib.pop("UUID", None)
            self.attach(maps, dup, pdu)
        st_paths = self.signal_triggerings(r, "IN", "Rx")
        pt_el = b.el(eth_pt)
        lst = xmlorder.ensure(pt_el, "I-SIGNAL-TRIGGERINGS")
        for x in st_paths:
            xmlorder.insert(lst, E("I-SIGNAL-TRIGGERING-REF-CONDITIONAL",
                                   R("I-SIGNAL-TRIGGERING-REF", "I-SIGNAL-TRIGGERING", x)))
        self.groups[(r.bus, "Rx")].append(pdu)
        self.created["Com RX on a gateway PDU"] += 1


class EthComWriter(EthDbWriter):
    """File of an ECU without CAN bus: only its Com PDUs on Ethernet (as the ETH Database writes it)."""

    rx_all_signals = True           # every signal of an RX PDU reaches Com (ports for the software)

    def __init__(self, cp: ComPlan, out: str):
        self.cp = cp
        super().__init__(cp.ep, cp.src, out, cp.system)
        self.external = set(cp.external)        # the ECU's LDF / ARXML import
        self.system_signals = dict(cp.system_signals)

    def header_id_for(self, r: MessagePlan, peer: str) -> int:
        return self.cp.ids.get((r.direction, r.name), {}).get(peer, r.header_id)


@dataclass
class ComResult:
    output: str
    rows: list
    created: collections.Counter = field(default_factory=collections.Counter)
    warnings: list[str] = field(default_factory=list)
    extension: str = ""


def generate_alone(cp: ComPlan, output: str) -> ComResult:
    """Write the file of an ECU without CAN bus (only its Com PDUs on Ethernet)."""
    if not cp.ok:
        raise ValueError("The Com PDUs on Ethernet have errors:\n" + "\n".join(cp.errors))
    if not cp.enabled_rows:
        raise ValueError(f"{cp.target} has no Com PDU on Ethernet to write.")
    out = os.path.abspath(output)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    w = EthComWriter(cp, out)
    w.apply()
    for e in w.b.root.iter():
        if isinstance(e.tag, str):
            e.attrib.pop("UUID", None)
    w.b.xf.path = out
    w.b.xf.save(backup=os.path.exists(out))
    return ComResult(out, cp.enabled_rows, w.created, cp.warnings + w.warnings)


def gateway_writer(cp: ComPlan):
    """make_writer for gateway/writer.generate: the gateway file with the Com PDUs of *cp*."""
    return lambda plan, base: GatewayComWriter(plan, base, cp)


__all__ = ["ComPlan", "ComResult", "DIRECTION_TEXT", "EthComWriter", "GatewayComWriter", "com_ecus", "eth_config",
           "eth_send_label", "gateway_writer", "generate_alone", "imported_paths", "make_com_plan", "row_values",
           "rows_of"]
