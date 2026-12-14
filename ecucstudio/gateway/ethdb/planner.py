"""Which messages an Ethernet ECU sends and receives, to and from whom, with which header id.

Rules (agreed with the user, 2026-12-03):

* Several DBC nodes may be merged into one Ethernet ECU (``members``); the ECU has no CAN bus.
* A message is identified by its name over all DBC files. Copies of one message on several buses (made by the old
  CAN gateways) are one message: its *origin* is the copy whose sender node belongs to an Ethernet ECU; its
  receivers are the receivers of every copy.
* The sender ECU sends the message directly to every receiving ECU (1:N, one socket connection per ECU pair, one
  header id); a receiving ECU gets it once, however many of its nodes receive it.
* Sender and every receiver in the same ECU: internal, not on Ethernet (listed: the SWCs must be connected in the
  ECU's composition). Sender in the ECU and receivers in and outside it: sent on Ethernet, also listed as internal.
* Header id = CAN id (or the user's value); it must be unique per link (sending ECU -> receiving ECU).
* Not put on Ethernet: NM and diagnostic messages, multiplexed messages, messages the converter does not make an
  I-SIGNAL-I-PDU of (GenMsgILSupport = No), messages whose sender or receivers have no Ethernet ECU.
* Ports as in the gateway generator: one UDP socket per ECU on its port base (A -> B = port of A -> port of B);
  IPv4 / MAC / port of an ECU named like a node of the user's Ethernet nodes table are taken from that table.
* PDU collection (SoAd nPdu) as in the gateway generator: the PDUs an ECU sends wait up to the collection timeout
  and go out together in one UDP datagram per receiving ECU (or at once: event / short cycle messages, or chosen).
* The user may choose the sending ECU and / or the receiving ECUs of a message by hand (``routes``), e.g. a message
  the DBC names no receiver of (Vector__XXX) or an ECU that has no DBC node (HPC). An ECU that takes part only by
  such a choice (none of its DBC nodes sends / receives the message) sends / receives every signal of it.
"""
from __future__ import annotations

import collections
import math
import os
import re
from dataclasses import dataclass, field

from ...arxml import local, q
from .. import dbcread
from ..base import Base
from ..planner import ETH_OVERHEAD, ETH_WIRE_EXTRA, MAX_UDP_PAYLOAD, PDU_HEADER_LEN
from .config import EthDbConfig
from . import vlc

TX, RX = "TX", "RX"


# ---------------------------------------------------------------------- converter output
def _norm(name: str) -> str:
    return re.sub(r"[^0-9a-z]", "", name.lower())


class ConverterView:
    """Index of the Vector DBC converter output (CAN clusters, frame triggerings, ports)."""

    def __init__(self, path: str):
        self.path = path
        self.b = Base(path)
        self.channels: dict[str, str] = {}          # cluster short name -> CAN-PHYSICAL-CHANNEL path
        for cp in self.b.of_type("CAN-CLUSTER"):
            ch = next((p for p in self.b.of_type("CAN-PHYSICAL-CHANNEL") if p.startswith(cp + "/")), None)
            if ch:
                self.channels[cp.rsplit("/", 1)[-1]] = ch
        self._ft: dict[tuple, str] = {}
        for ft in self.b.of_type("CAN-FRAME-TRIGGERING"):
            el = self.b.el(ft)
            ident = el.find(q("IDENTIFIER"))
            if ident is None or not (ident.text or "").strip():
                continue
            mode = el.find(q("CAN-ADDRESSING-MODE"))
            ext = mode is not None and (mode.text or "").strip() == "EXTENDED"
            self._ft[(ft.rsplit("/", 1)[0], int(ident.text.strip()), ext)] = ft

        self.ecu_names = [p.rsplit("/", 1)[-1] for p in self.b.of_type("ECU-INSTANCE")]
        self._node_ecu: dict[str, str] = {}

    def node_ecu(self, node: str, dbs) -> str:
        """ECU-INSTANCE the converter made for DBC *node*: the node's "ECU" attribute (in the DBC that has the node),
        else the node, as the converter writes it (it drops characters such as '_' from attribute values:
        "Door_Unit" -> DoorUnit)."""
        if node not in self._node_ecu:
            cands = [db.ecu_of(node) for db in dbs if node in db.nodes] + [node]
            found = next((c for c in cands if c in self.ecu_names), None)
            if found is None:
                norm = {_norm(e): e for e in self.ecu_names}
                found = next((norm[_norm(c)] for c in cands if _norm(c) in norm), cands[0])
            self._node_ecu[node] = found
        return self._node_ecu[node]

    def channel(self, bus: str) -> str | None:
        return self.channels.get(bus)

    def pdu_triggering(self, bus: str, msg: dbcread.Message) -> str | None:
        ch = self.channel(bus)
        ft = self._ft.get((ch, msg.can_id, msg.extended)) if ch else None
        if not ft:
            return None
        return self.b.ref(self.b.el(ft), "PDU-TRIGGERING-REF")

    def pdu_of(self, pt: str) -> tuple[str | None, str]:
        """(I-PDU path, its element type) of a PDU-TRIGGERING."""
        r = self.b.el(pt).find(q("I-PDU-REF")) if self.b.el(pt) is not None else None
        if r is None or not r.text:
            return None, ""
        return r.text.strip(), r.get("DEST") or ""

    def signal_triggerings(self, pt: str) -> list[str]:
        return self.b.refs(self.b.el(pt), "I-SIGNAL-TRIGGERING-REF")

    def ecu_of_port(self, port: str) -> str:
        el = self.b.el(port)
        while el is not None:
            if isinstance(el.tag, str) and local(el) == "ECU-INSTANCE":
                sn = el.find(q("SHORT-NAME"))
                return sn.text.strip() if sn is not None and sn.text else ""
            el = el.getparent()
        return ""

    def ports(self, triggering: str, tag: str) -> list[str]:
        """Port paths of a PDU-TRIGGERING (I-PDU-PORT-REF) or I-SIGNAL-TRIGGERING (I-SIGNAL-PORT-REF)."""
        return self.b.refs(self.b.el(triggering), tag)

    def signal_name(self, st: str) -> str:
        """Name of the signal (or signal group) of an I-SIGNAL-TRIGGERING: the short name of its mapping in the PDU,
        which is the DBC signal name."""
        el = self.b.el(st)
        ref = el.find(q("I-SIGNAL-REF"))
        if ref is None:
            ref = el.find(q("I-SIGNAL-GROUP-REF"))
        target = ref.text.strip() if ref is not None and ref.text else ""
        for m in self._mappings_to(target):
            return m
        return target.rsplit("/", 1)[-1]

    def signal_names(self, st: str) -> list[str]:
        """DBC names of the signal of an I-SIGNAL-TRIGGERING, or of the group and its signals."""
        el = self.b.el(st)
        out = [self.signal_name(st)]
        ref = el.find(q("I-SIGNAL-GROUP-REF")) if el is not None else None
        grp = self.b.el(ref.text.strip()) if ref is not None and ref.text else None
        for p in self.b.refs(grp, "I-SIGNAL-REF") if grp is not None else []:
            out.append(next(self._mappings_to(p), p.rsplit("/", 1)[-1]))
        return out

    def _mappings_to(self, signal_path: str):
        if not hasattr(self, "_map_names"):
            self._map_names = {}
            for mp in self.b.of_type("I-SIGNAL-TO-I-PDU-MAPPING"):
                el = self.b.el(mp)
                r = el.find(q("I-SIGNAL-REF"))
                if r is None:
                    r = el.find(q("I-SIGNAL-GROUP-REF"))
                if r is not None and r.text:
                    self._map_names.setdefault(r.text.strip(), mp.rsplit("/", 1)[-1])
        if signal_path in self._map_names:
            yield self._map_names[signal_path]


def same_bus(paths: list[str], names: list[str]):
    """One DBC file per bus: two files with the same bus name (DBName, e.g. a file and its new version) make the
    Vector converter fail ("CAN cluster ... already exists")."""
    files = collections.defaultdict(list)
    for p, n in zip(paths, names):
        files[n].append(os.path.basename(p))
    dup = {n: f for n, f in files.items() if len(f) > 1}
    if dup:
        raise ValueError("One DBC file per bus: " + "; ".join(f"{' and '.join(f)} are both the bus {n} (DBName)"
                                                               for n, f in dup.items()) + ". Remove one of them.")


class Source:
    """The DBC files of a network file and the Vector converter output for them (loaded once, planned often)."""

    def __init__(self, cfg: EthDbConfig, converter_output: str | None = None, log=None):
        self.paths = cfg.dbc_paths()
        if not self.paths:
            raise ValueError("No DBC files in the network file.")
        self.dbs = [dbcread.load(p) for p in self.paths]
        self.notes: list[str] = []
        same_bus(self.paths, [db.name for db in self.dbs])   # before the converter: it fails on them
        if converter_output is None:
            exe = vlc.find(cfg.converter)
            converter_output, self.notes = vlc.convert(self.paths, exe, log)
        self.conv = ConverterView(converter_output)
        errors = [x for x in self.notes if x.startswith("[error]")]
        if errors and len(self.conv.channels) < len(self.dbs):  # an error that cost a whole bus (unreadable file)
            raise RuntimeError(f"The Vector DBC converter failed: {len(self.conv.channels)} CAN cluster(s) in its "
                               f"output for {len(self.dbs)} DBC files:\n" + "\n".join(errors))
        self.nodes = sorted({n for db in self.dbs for n in db.nodes})
        self.messages = self._messages()

    def key(self) -> tuple:
        return tuple((p, os.path.getmtime(p)) for p in self.paths)

    def _messages(self) -> dict[str, list[tuple[dbcread.Database, dbcread.Message]]]:
        out: dict[str, list] = {}
        for db in self.dbs:
            for m in db.messages:
                out.setdefault(m.name, []).append((db, m))
        return out

    def node_info(self) -> dict[str, dict]:
        """Per DBC node: buses, number of messages it sends / receives."""
        info: dict[str, dict] = {}
        for db in self.dbs:
            for n in db.nodes:
                i = info.setdefault(n, {"buses": [], "tx": 0, "rx": 0})
                i["buses"].append(db.name)
                rx, tx = db.node_messages(n)
                i["tx"] += len(tx)
                i["rx"] += len(rx)
        return info


# ---------------------------------------------------------------------- plan
@dataclass
class MessagePlan:
    name: str
    direction: str                  # TX (the ECU sends it) | RX (it receives it)
    bus: str                        # bus of the origin copy (names of the converter: <msg>_o<bus>)
    message: dbcread.Message        # origin copy
    db: dbcread.Database
    members: list[str]              # DBC nodes of the ECU that send (TX) / receive (RX) it
    peers: list[str]                # TX: receiving ECUs; RX: the sending ECU
    key: str                        # entry of EthDbConfig.disabled that switches it off
    enabled: bool = True
    blocked: str = ""               # why it cannot be put on Ethernet ('' = it can)
    reason: str = ""                # why it is off
    header_id: int = 0
    header_note: str = ""
    clash: str = ""                 # header id used twice on one link (error)
    notes: list[str] = field(default_factory=list)
    internal: list[str] = field(default_factory=list)   # TX: DBC nodes of the ECU that also receive it
    pt: str = ""                    # converter PDU-TRIGGERING of the origin copy
    pdu: str = ""                   # converter PDU path
    copies: list[str] = field(default_factory=list)     # buses the message is on
    member_buses: list[tuple[str, str]] = field(default_factory=list)  # (bus, converter PDU-TRIGGERING) per copy
    dbc_peers: list[str] = field(default_factory=list)  # peers as the DBC gives them (TX: receivers, RX: sender)
    senders: list[str] = field(default_factory=list)    # Ethernet ECUs whose nodes send it (DBC)
    routed: bool = False            # sender / receivers chosen by hand (EthDbConfig.routes)
    fixed: str = ""                 # blocked by the message itself (NM, diag, ...): choosing peers does not help
    whole: bool = False             # no DBC node of the ECU sends / receives it: every signal is sent / received
    sender: str = ""                # sending Ethernet ECU ('' = none)
    receivers: list[str] = field(default_factory=list)  # receiving Ethernet ECUs (network, switched-off ones left out)
    sender_nodes: list[str] = field(default_factory=list)   # DBC sender nodes
    dbc_receivers: list[str] = field(default_factory=list)  # receiving Ethernet ECUs as the DBC gives them
    eth_send: str = ""              # TX with PDU collection: "collect" | "immediate" ('' = collection off)
    eth_send_why: str = ""

    @property
    def id_text(self) -> str:
        return self.message.id_text

    @property
    def header_text(self) -> str:
        return f"0x{self.header_id:08X}"

    @property
    def from_text(self) -> str:
        if self.sender:
            return self.sender
        return ", ".join(f"{n} (not on Ethernet)" for n in self.sender_nodes if n != "Vector__XXX")

    @property
    def to_text(self) -> str:
        return ", ".join(self.receivers)

    @property
    def send_text(self) -> str:
        if not self.eth_send:
            return ""
        return self.eth_send + (f" ({self.eth_send_why})" if self.eth_send_why else "")

    @property
    def status(self) -> str:
        if self.blocked:
            return "not possible"
        if self.clash:
            return "ERROR"
        return "on" if self.enabled else "off"


@dataclass
class InternalRow:
    name: str
    bus: str
    sender: str
    receivers: list[str]
    signals: list[str]
    on_ethernet: bool               # also sent to other ECUs


@dataclass
class EthDbPlan:
    cfg: EthDbConfig
    target: str
    rows: list[MessagePlan] = field(default_factory=list)
    internal: list[InternalRow] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    infos: list[str] = field(default_factory=list)
    load: list = field(default_factory=list)            # LoadRow per receiving ECU (PDU collection)

    @property
    def enabled_rows(self) -> list[MessagePlan]:
        return [r for r in self.rows if r.enabled and not r.blocked]

    @property
    def peers(self) -> list[str]:
        return sorted({p for r in self.enabled_rows for p in r.peers})

    @property
    def ok(self) -> bool:
        return not self.errors


def _receivers(copies) -> list[tuple[str, str]]:
    """(node, bus) of every receiver of every copy, in order."""
    out = []
    for db, m in copies:
        for r in m.receivers:
            if (r, db.name) not in out:
                out.append((r, db.name))
    return out


def make_plan(cfg: EthDbConfig, src: Source, target: str | None = None) -> EthDbPlan:
    target = target or cfg.target
    plan = EthDbPlan(cfg, target)
    if not target:
        plan.errors.append("Choose the Ethernet ECU to generate.")
        return plan
    me = cfg.node(target)
    if me is None:
        plan.errors.append(f"{target} is not an Ethernet node of the network.")
        return plan
    members = set(cfg.members_of(target))
    unknown = sorted({e for e in cfg.members.values() if e and cfg.node(e) is None})
    if unknown:
        plan.warnings.append("DBC nodes belong to unknown Ethernet ECU(s): " + ", ".join(unknown))
    ecu_of = cfg.ecu_of
    bad_routes = set()
    for msg, (r_from, r_to) in ((m, cfg.route(m)) for m in cfg.routes):
        bad_routes.update(e for e in [r_from] + r_to if e and cfg.node(e) is None)
    if bad_routes:
        plan.warnings.append("Chosen sender / receiver ECU(s) not in the network (ignored): "
                             + ", ".join(sorted(bad_routes)))

    for name, copies in src.messages.items():
        senders = [(s, db.name) for db, m in copies for s in m.senders]
        dbc_senders = list(dict.fromkeys(ecu_of(s) for s, _ in senders if ecu_of(s)))
        recv = _receivers(copies)
        dbc_receivers = list(dict.fromkeys(ecu_of(r) for r, _ in recv if ecu_of(r)))
        r_from, r_to = cfg.route(name)
        r_from = r_from if r_from and cfg.node(r_from) is not None else ""
        r_to = [e for e in r_to if cfg.node(e) is not None]
        sender_ecus = [r_from] if r_from else dbc_senders
        recv_ecus = r_to or dbc_receivers
        mine_tx = [s for s, _ in senders if s in members]
        mine_rx = [r for r, _ in recv if r in members]
        sending = sender_ecus[0] if sender_ecus else ""
        if not mine_tx and not mine_rx and sending != target and target not in recv_ecus:
            continue
        # origin copy: chosen (origins), else sent by a node of an Ethernet ECU (the first one), else the first copy
        origin = next(((db, m) for db, m in copies if db.name == cfg.origins.get(name)), None) or             next(((db, m) for db, m in copies if any(ecu_of(s) for s in m.senders)), copies[0])
        db, m = origin
        if sending == target or (mine_tx and not sending):
            direction = TX
        elif target in recv_ecus:
            direction = RX
        else:
            continue
        internal = sorted({r for r in mine_rx if r not in mine_tx}) if direction == TX else []
        if direction == TX:
            others = [e for e in recv_ecus if e != target]
            if not others and internal and not r_to:
                plan.internal.append(InternalRow(name, db.name, ", ".join(mine_tx), internal,
                                                 [s.name for s in m.signals], False))
                continue
            peers = [e for e in others if not cfg.is_disabled(name, e)]
            key = name
            dbc_peers = [e for e in dbc_receivers if e != target]
        else:
            others = [sending] if sending else []
            peers = others
            key = f"{name}@{target}"
            dbc_peers = dbc_senders[:1]
        hand = []           # what was chosen by hand, with what the DBC gives
        if r_from and dbc_senders != [r_from]:
            hand.append("sender chosen by hand (DBC: " + (", ".join(dbc_senders) or "none") + ")")
        if r_to and (set(r_to) - {sending}) != (set(dbc_receivers) - {sending}) and \
                (direction == TX or target not in dbc_receivers):
            dbc_to = [e for e in dbc_receivers if e != sending]
            hand.append("receivers chosen by hand (DBC: " + (", ".join(dbc_to) or "none") + ")")
        routed = bool(hand)
        mine = sorted(set(mine_tx if direction == TX else mine_rx))
        if direction == TX and r_from == target and not mine_tx:
            mine = []
        row = MessagePlan(name=name, direction=direction, bus=db.name, message=m, db=db,
                          members=mine, peers=peers, key=key, internal=internal, copies=[d.name for d, _ in copies],
                          dbc_peers=dbc_peers, senders=dbc_senders, routed=routed, whole=not mine)
        row.notes.extend(hand)
        row.sender, row.sender_nodes = sending, sorted({s for s, _ in senders})
        row.dbc_receivers = list(dbc_receivers)
        row.receivers = [e for e in recv_ecus if e != sending and not cfg.is_disabled(name, e)]
        if direction == TX and internal:
            plan.internal.append(InternalRow(name, db.name, ", ".join(mine_tx), internal,
                                             [s.name for s in m.signals], True))
            row.notes.append("also received inside the ECU by " + ", ".join(internal))
        # converter elements of every copy (ports of the member nodes may be on any copy)
        for cdb, cm in copies:
            pt = src.conv.pdu_triggering(cdb.name, cm)
            if pt:
                row.member_buses.append((cdb.name, pt))
                if cdb is db:
                    row.pt = pt
        row.fixed = _fixed_block(m)
        row.blocked = row.fixed or _blocked(row, senders, sender_ecus, sending, recv, others, ecu_of, direction)
        if row.pt and not row.blocked:
            pdu, kind = src.conv.pdu_of(row.pt)
            row.pdu = pdu or ""
            if kind != "I-SIGNAL-I-PDU":
                row.blocked = f"the converter makes a {kind or 'PDU'} of it (only I-SIGNAL-I-PDU)"
        if len(copies) > 1:
            row.notes.append("on " + ", ".join(row.copies) + f"; from {db.name}")
        # on / off
        if row.blocked:
            row.enabled, row.reason = False, row.blocked
        elif cfg.is_disabled(name) or (direction == RX and cfg.is_disabled(name, target)):
            row.enabled, row.reason = False, "switched off"
        elif direction == TX and not peers:
            row.enabled, row.reason = False, "switched off for every receiving ECU"
        hid = cfg.header_ids.get(name)
        row.header_id = m.can_id if hid is None else hid
        row.header_note = "CAN id" if hid is None else "set by the user"
        plan.rows.append(row)

    if not members and not plan.rows:
        plan.errors.append(f"No DBC node is in {target} yet: double-click its DBC nodes cell (or choose {target} as "
                           f"sender / receiver of a message: double-click its From or To ECU cell).")
    _check_headers(plan)
    _check_nodes(plan)
    _plan_collection(plan)
    plan.rows.sort(key=lambda r: (r.direction != RX, r.name.lower()))
    plan.internal.sort(key=lambda r: r.name.lower())
    return plan


def _fixed_block(m) -> str:
    """Why message *m* itself cannot be put on Ethernet as a signal PDU ('' = it can)."""
    if m.nm:
        return "NM message (on Ethernet: UdpNm)"
    if m.diag:
        return "diagnostic message (on Ethernet: DoIP)"
    if m.multiplexed:
        return "multiplexed message (needs IpduM)"
    if not m.il_support:
        return "GenMsgILSupport = No (no signal PDU)"
    return ""


CHOOSE_FROM = "double-click From ECU to choose the sender"
CHOOSE_TO = "double-click To ECU to choose the receivers"


def _blocked(row, senders, sender_ecus, sending, recv, others, ecu_of, direction) -> str:
    if len(sender_ecus) > 1:
        return f"sent by several Ethernet ECUs: {', '.join(sender_ecus)} ({CHOOSE_FROM})"
    if direction == RX and not sending:
        nodes = sorted({s for s, _bus in senders}) or ["(none)"]
        return (f"sender {', '.join(nodes)} " + ("is" if len(nodes) == 1 else "are") +
                f" in no Ethernet ECU (old gateway? add it to the ECU that replaces it, or {CHOOSE_FROM})")
    if direction == TX and not others:
        nodes = sorted({r for r, _ in recv if not ecu_of(r)})
        if not nodes:
            return f"no receiver: the DBC names no node that receives it (Vector__XXX; {CHOOSE_TO})"
        return (f"no receiver on Ethernet: {', '.join(nodes)} " + ("is" if len(nodes) == 1 else "are") +
                f" in no Ethernet ECU ({CHOOSE_TO})")
    if not row.pt:
        return f"not found in the converter output (bus {row.bus})"
    return ""


def _check_headers(plan: EthDbPlan):
    """A header id must be unique per link (sending ECU -> receiving ECU, one SoAd socket connection)."""
    links: dict[tuple, list[MessagePlan]] = collections.defaultdict(list)
    for r in plan.enabled_rows:
        for p in r.peers:
            link = (plan.target, p) if r.direction == TX else (p, plan.target)
            links[(link, r.header_id)].append(r)
    for ((src, dst), hid), rows in links.items():
        if len(rows) > 1:
            for r in rows:
                others = ", ".join(x.name for x in rows if x is not r)
                r.clash = f"header id 0x{hid:08X} also used by {others} on {src} -> {dst}"
            plan.errors.append(f"Header id 0x{hid:08X} is used twice on {src} -> {dst}: "
                               + ", ".join(x.name for x in rows)
                               + ". Switch one off or give it another header id.")


def _check_nodes(plan: EthDbPlan):
    cfg = plan.cfg
    ips = collections.defaultdict(list)
    for n in cfg.nodes:
        if n.ip:
            ips[n.ip].append(n.name)
    for ip, names in ips.items():
        if len(names) > 1 and plan.target in names:
            plan.errors.append(f"IP address {ip} is used by {', '.join(names)}.")
    me = cfg.node(plan.target)
    if me is not None and me.instance and not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", me.instance):
        plan.errors.append(f"ECU instance '{me.instance}' of {plan.target}: letters, digits and _ only.")
    need = [plan.target] + plan.peers
    for n in need:
        node = cfg.node(n)
        if node is None:
            plan.errors.append(f"{n} is not an Ethernet node of the network.")
            continue
        miss = [w for w, v in (("IP address", node.ip), ("port", node.port)) if not v]
        if miss:
            plan.errors.append(f"Ethernet node {n}: {' and '.join(miss)} missing.")
    if not plan.enabled_rows and not plan.errors:
        plan.warnings.append(f"{plan.target} sends and receives no message on Ethernet.")


# ---------------------------------------------------------------------- PDU collection (SoAd nPdu)
@dataclass
class LoadRow:
    """Estimated UDP datagrams to one receiving ECU without and with PDU collection (cyclic messages)."""
    peer: str
    pdus: int
    immediate: int
    pkts_1to1: float
    pkts_collected: float
    worst_bytes: int                # collected bytes that can come within one collection timeout
    per_window: int                 # datagrams per timeout window

    @property
    def text(self) -> str:
        return (f"{self.pdus} PDUs ({self.immediate} sent at once): 1:1 ~ {self.pkts_1to1:.0f} datagrams/s -> "
                f"collected ~ {self.pkts_collected:.0f} datagrams/s, up to {self.worst_bytes} bytes per window")


def _plan_collection(plan: EthDbPlan):
    """Which PDUs the ECU sends wait for the collection timeout and which go out at once (as the gateway generator
    does for CAN -> ETH), checks of the buffer and the estimated number of datagrams per receiving ECU."""
    cfg, col = plan.cfg, plan.cfg.collection
    tx = [r for r in plan.enabled_rows if r.direction == TX]
    if not col.enabled or not tx:
        return
    if not col.timeout_ms or col.timeout_ms <= 0:
        plan.errors.append("PDU collection: enter the collection timeout (ms), e.g. the SoAd main function period.")
        return
    for r in tx:
        choice, cycle = cfg.eth_send.get(r.name), r.message.cycle_ms
        if choice in ("immediate", "collect"):
            r.eth_send, r.eth_send_why = choice, "chosen"
        elif col.mode == "cycle" and not cycle:
            r.eth_send, r.eth_send_why = "immediate", "event message"
        elif col.mode == "cycle" and cycle <= col.immediate_cycle_ms:
            r.eth_send, r.eth_send_why = "immediate", f"cycle {cycle} ms <= {col.immediate_cycle_ms} ms"
        else:
            r.eth_send = "collect"
    biggest = max(r.message.length for r in tx) + PDU_HEADER_LEN
    if col.buffer < biggest:
        plan.errors.append(f"PDU collection: the buffer ({col.buffer} bytes) is smaller than the largest PDU with its "
                           f"header ({biggest} bytes).")
    elif col.buffer > MAX_UDP_PAYLOAD:
        plan.warnings.append(f"PDU collection: a buffer of {col.buffer} bytes gives UDP datagrams above "
                             f"{MAX_UDP_PAYLOAD} bytes, which are IP fragmented on a 1500 byte MTU.")
    t = float(col.timeout_ms)
    for peer in plan.peers:
        rs = [r for r in tx if peer in r.peers]
        if not rs:
            continue
        cyc = [r for r in rs if r.message.cycle_ms]
        coll = [r for r in cyc if r.eth_send == "collect"]
        imm = [r for r in cyc if r.eth_send == "immediate"]
        rate = {id(r): 1000.0 / r.message.cycle_ms for r in cyc}
        worst = sum(math.ceil(t / r.message.cycle_ms) * (PDU_HEADER_LEN + r.message.length) for r in coll)
        per_window = max(1, math.ceil(worst / col.buffer)) if coll else 0
        pkts2 = sum(rate[id(r)] for r in imm) + min(sum(rate[id(r)] for r in coll), per_window * 1000.0 / t)
        row = LoadRow(peer, len(rs), sum(r.eth_send == "immediate" for r in rs), sum(rate.values()), pkts2, worst,
                      per_window)
        plan.load.append(row)
        plan.infos.append(f"PDU collection to {peer}: {row.text}")
        if per_window > 1:
            plan.warnings.append(f"PDU collection to {peer}: up to {worst} bytes per {t:g} ms window do not fit into "
                                 f"one datagram of {col.buffer} bytes: {per_window} datagrams per window.")


def collection_text(plan: EthDbPlan) -> str:
    """One line for the window: how the SoAd of the ECU packs the PDUs it sends (PDU collection), per receiving ECU."""
    col = plan.cfg.collection
    if not col.enabled:
        return "SoAd PDU collection: off, one UDP datagram per PDU (Options… → PDU collection)."
    head = f"SoAd PDU collection of {plan.target} (timeout {col.timeout_ms:g} ms, buffer {col.buffer} bytes)"
    tx = [r for r in plan.enabled_rows if r.direction == TX]
    if not tx:
        return head + ": no TX message on Ethernet."
    parts = [f"to {x.peer} {x.pdus - x.immediate} collected + {x.immediate} at once, ~{x.pkts_1to1:.0f} -> "
             f"~{x.pkts_collected:.0f} datagrams/s" for x in plan.load]
    if not parts:           # e.g. no timeout: the plan has an error
        parts = [f"{sum(r.eth_send == 'collect' for r in tx)} TX collected"]
    rx = " RX: packed by the sending ECU, unpacked here by header id." if any(
        r.direction == RX for r in plan.enabled_rows) else ""
    return f"{head}: {'; '.join(parts)}.{rx}"


# ---------------------------------------------------------------------- search
@dataclass
class Hit:
    """A message (signal '') or signal of the DBC files whose name contains the searched text."""
    message: str
    signal: str
    bus: str
    senders: list[str]
    receivers: list[str]            # of the signal (of the message when signal is '')


def search(src: Source, text: str) -> list[Hit]:
    """Messages and signals of every DBC file whose name contains *text* (case ignored), one per bus copy."""
    t = text.strip().lower()
    hits: list[Hit] = []
    if not t:
        return hits
    for name, copies in src.messages.items():
        for db, m in copies:
            if t in name.lower():
                hits.append(Hit(name, "", db.name, list(m.senders), list(m.receivers)))
            for sig in m.signals:
                if t in sig.name.lower():
                    hits.append(Hit(name, sig.name, db.name, list(m.senders), list(sig.receivers)))
    return hits


# ---------------------------------------------------------------------- suggestions
def dbc_ecu(src: Source, node: str) -> str:
    """ECU of a DBC node as the DBC files name it (node attribute "ECU", else the node)."""
    for db in src.dbs:
        if node in db.nodes:
            return db.ecu_of(node)
    return node


def suggest_members(cfg: EthDbConfig, src: Source, overwrite: bool = False) -> int:
    """Assign every DBC node to the Ethernet ECU named like its "ECU" attribute (several nodes with ECU = Body ->
    ECU Body), else like the node. Returns the number of nodes assigned."""
    n = 0
    for node in src.nodes:
        if cfg.members.get(node) and not overwrite:
            continue
        for cand in (dbc_ecu(src, node), node):
            if cfg.node(cand) is not None:
                if cfg.members.get(node) != cand:
                    cfg.members[node] = cand
                    n += 1
                break
    return n


def prune(cfg: EthDbConfig, src: Source) -> tuple[list[str], int]:
    """Take out what is no longer in the DBC files: DBC nodes from their Ethernet ECUs, and the settings of
    messages (on / off, header ids, sender / receivers, ETH send). Returns (DBC nodes, number of message settings)."""
    gone = sorted(n for n in cfg.members if n not in src.nodes)
    for n in gone:
        del cfg.members[n]
    msgs = src.messages
    n = len(cfg.disabled) + len(cfg.header_ids) + len(cfg.routes) + len(cfg.eth_send)
    cfg.disabled = [k for k in cfg.disabled if k.split("@", 1)[0] in msgs]
    cfg.header_ids = {k: v for k, v in cfg.header_ids.items() if k in msgs}
    cfg.routes = {k: v for k, v in cfg.routes.items() if k in msgs}
    cfg.eth_send = {k: v for k, v in cfg.eth_send.items() if k in msgs}
    return gone, n - (len(cfg.disabled) + len(cfg.header_ids) + len(cfg.routes) + len(cfg.eth_send))


PORT_STEP = 100                     # port bases 50100, 50200, ... as in the gateway generator's node table


def from_table(node, table) -> bool:
    """Take IPv4, MAC and port base of *node* from the user's Ethernet nodes table (gateway generator, matched by
    name). Returns True when the table has the node."""
    from .. import nodes as eth_nodes
    t = eth_nodes.find(table or [], node.name) if table else None
    if t is None or t.name.lower() != node.name.lower():
        return False
    node.ip, node.mac, node.port = t.ip or node.ip, t.mac or node.mac, t.port or node.port
    return True


def next_address(cfg: EthDbConfig, table=None) -> tuple[str, str, int]:
    """(IPv4, MAC, port base) for a new Ethernet ECU: next free host in the subnet of the ECUs (or of the table) and
    the next free port base (step 100)."""
    used = [n.ip for n in cfg.nodes if n.ip.count(".") == 3] + [t.ip for t in table or [] if t.ip.count(".") == 3]
    prefix = used[0].rsplit(".", 1)[0] if used else f"192.168.{cfg.vlan if cfg.vlan is not None else 1}"
    hosts = {int(ip.rsplit(".", 1)[1]) for ip in used if ip.startswith(prefix + ".") and ip.rsplit(".", 1)[1].isdigit()}
    host = next(h for h in range(max(hosts | {9}) + 1, 1000) if h not in hosts) if hosts else 10
    host = host if host < 255 else next((h for h in range(2, 255) if h not in hosts), 254)
    ports = [n.port for n in cfg.nodes if n.port] + [t.port for t in table or [] if t.port]
    port = (max(ports) // PORT_STEP + 1) * PORT_STEP if ports else 50000 + PORT_STEP
    ip = f"{prefix}.{host}"
    mac = "02:00:" + ":".join(f"{int(x):02X}" for x in ip.split(".")) if all(x.isdigit() for x in ip.split(".")) \
        else ""
    return ip, mac, port


def nodes_from_dbc(cfg: EthDbConfig, src: Source, skip: set[str] | None = None, table=None) -> list[str]:
    """Add an Ethernet node for every DBC ECU (node attribute "ECU", else the node) that has none yet: IPv4 / MAC /
    port base from the user's Ethernet nodes table when it has the name, else the next free ones; nodes in *skip*
    (e.g. the old central gateway) are left out. Returns the new names."""
    from .config import EthDbNode
    skip = skip or set()
    added = []
    for ecu in sorted({dbc_ecu(src, n) for n in src.nodes}):
        if ecu in skip or cfg.node(ecu) is not None:
            continue
        node = EthDbNode(ecu)
        if not from_table(node, table):
            node.ip, node.mac, node.port = next_address(cfg, table)
        cfg.nodes.append(node)
        added.append(ecu)
    return added
