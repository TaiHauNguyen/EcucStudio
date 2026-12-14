"""Write the ETH database of one Ethernet ECU (a new system description for its DaVinci project).

Copied unchanged from the Vector converter output (same paths and contents as the DBC import): the I-SIGNAL-I-PDU of
every message, its I-SIGNALs / I-SIGNAL-GROUPs, SYSTEM-SIGNALs, COMPU-METHODs, DATA-CONSTRs, UNITs, SW-BASE-TYPEs and
whatever else they reference (data transformations, constants, ...). The I-SIGNAL-PORTs of the ECU (Com signals,
timeouts) are copied from the ports the converter gives the merged DBC nodes. An ECU that takes part in a message only
because the user chose it (no DBC node of it sends / receives the message) gets a port for every signal, copied from
the port of any other ECU (timeout ...) or new.

New: Ethernet cluster / channel (VLAN), the ECU's controller, connector and network endpoint, one UDP socket of the
ECU and a static socket connection to every peer ECU, PDU-TRIGGERINGs and I-SIGNAL-TRIGGERINGs on the channel,
SO-CON-I-PDU-IDENTIFIERs (header id) and the I-SIGNAL-I-PDU-GROUPs of the ECU (one per bus and direction, named as
the converter names them: <ECU>_o<bus>_Rx / _Tx). The ECU-INSTANCE and the groups take the name of the ECU instance in
the ECU's DaVinci project (EthDbNode.instance, default the ECU name); sockets keep the network names (SA_<ECU>).

PDU collection (as the gateway generator writes it, DaVinci derives SoAd nPdu): PDU-COLLECTION-MAX-BUFFER-SIZE /
-TIMEOUT on the ECU's socket, PDU-COLLECTION-SEMANTICS QUEUED + TRIGGER NEVER (collected, with PDU timeout) or ALWAYS
(sent at once) on the SO-CON-I-PDU-IDENTIFIER of every PDU the ECU sends.
"""
from __future__ import annotations

import collections
import copy
import csv
import os
from dataclasses import dataclass, field

from ...arxml import local, q
from .. import dvproject
from ..base import Base, new_document, use_project_system
from ..config import GatewayConfig
from ..planner import Plan, SidePlan, sanitize
from ..planner import _seconds
from ..writer import Writer, _strip_ws
from ..xmlorder import E, R, T, insert
from .planner import RX, TX, EthDbPlan, MessagePlan, Source

# packageable elements that are copied from the converter output when the copied PDUs reference them
COPY_TYPES = {
    "I-SIGNAL-I-PDU", "I-SIGNAL", "I-SIGNAL-GROUP", "SYSTEM-SIGNAL", "SYSTEM-SIGNAL-GROUP", "COMPU-METHOD",
    "DATA-CONSTR", "UNIT", "PHYSICAL-DIMENSION", "SW-BASE-TYPE", "CONSTANT-SPECIFICATION", "DATA-TRANSFORMATION-SET",
    "IMPLEMENTATION-DATA-TYPE", "APPLICATION-PRIMITIVE-DATA-TYPE", "APPLICATION-RECORD-DATA-TYPE",
    "APPLICATION-ARRAY-DATA-TYPE", "END-TO-END-PROTECTION-SET", "SW-RECORD-LAYOUT", "DATA-TYPE-MAPPING-SET",
    "SW-ADDR-METHOD",
}
CLUSTER_PKG = "/Cluster"
GROUP_PKG = "/IPDUGroup"


@dataclass
class EthDbResult:
    output: str
    rows: list[MessagePlan]
    created: collections.Counter = field(default_factory=collections.Counter)
    warnings: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)      # CSV files written next to the output
    infos: list[str] = field(default_factory=list)
    instance: str = ""                                   # ECU instance name in the file


class ComMixin:
    """Com PDUs on Ethernet copied from the Vector converter output: used by the ETH database writer (a file of its
    own) and by the gateway generator (Com PDUs of DBC nodes merged into a zonal ECU, in its gateway file, on the
    sockets of the gateway). The class it is mixed into is a :class:`~..writer.Writer` with a gateway Plan whose
    sides lead to the peers (side_of)."""

    # RX: every signal of the PDU gets a port (Com signal, port for the software), also the ones no node of the ECU
    # receives in the DBC; off: only the signals the ECU's nodes receive (as the DBC import does)
    rx_all_signals = False

    def _com_init(self, plan: EthDbPlan, src: Source, external=()):
        self.ep, self.src, self.conv = plan, src, src.conv
        self.copied: dict[str, str] = {}        # converter path -> path in the output (same path)
        self.new_elements: set[str] = set()     # converter paths copied into the output by this writer
        self.unresolved: dict[str, set] = collections.defaultdict(set)
        self.groups: dict[tuple[str, str], list[str]] = collections.defaultdict(list)   # (bus, Rx|Tx) -> PDUs
        # paths another input file of the DaVinci project has (the ECU's DBC import): referenced, not copied
        self.external: set[str] = set(external or ())
        # I-SIGNAL short name -> SYSTEM-SIGNAL of another input file that it references instead of the converter's
        # (the Ethernet copy of a LIN cluster of an ARXML file, gateway/lineth.py)
        self.system_signals: dict[str, str] = {}

    # ------------------------------------------------------------------ hooks
    def side_of(self, r: MessagePlan, peer: str):
        """SidePlan (socket connection) towards *peer* for message *r*."""
        return self.p.sides[("both", peer)]

    def header_id_for(self, r: MessagePlan, peer: str) -> int:
        return r.header_id

    def com_name(self, parent: str, name: str) -> str:
        """Short name of a new element under *parent* (the ETH database file is new: the converter's names)."""
        return name

    def group_path(self, bus: str, suffix: str) -> str:
        """I-SIGNAL-I-PDU-GROUP of the PDUs of *bus* in direction *suffix* (Rx | Tx): named as the converter names
        them (<ECU>_o<bus>_Rx / _Tx), unless the DBC import has that group."""
        path = f"{GROUP_PKG}/{self.p.ecu_name}_o{bus}_{suffix}"
        if self.b.el(path) is not None or path in self.external:
            path = f"{GROUP_PKG}/{self.p.ecu_name}_o{bus}_Eth_{suffix}"
        return path

    def packageable(self, path: str):
        """(element, package path) of the packageable element that contains converter path *path*."""
        el = self.conv.b.el(path)
        while el is not None and el.getparent() is not None and local(el.getparent()) != "ELEMENTS":
            el = el.getparent()
        if el is None or el.getparent() is None:
            return None, ""
        pkg = el.getparent().getparent()
        return el, self.conv.b.path_of.get(pkg, "")

    def copy_element(self, path: str) -> str | None:
        """Copy the packageable element of converter *path* (and everything it references) into the output."""
        el, pkg = self.packageable(path)
        if el is None or local(el) not in COPY_TYPES:
            return None
        top = self.conv.b.path_of[el]
        if top in self.copied or self.b.el(top) is not None or top in self.external:
            self.copied.setdefault(top, top)
            return top
        self.copied[top] = top
        self.new_elements.add(top)
        dup = copy.deepcopy(el)
        _strip_ws(dup)
        for e in dup.iter():
            if isinstance(e.tag, str):
                e.attrib.pop("UUID", None)
        if local(dup) == "I-SIGNAL" and self.system_signals:
            other = self.system_signals.get((dup.findtext(q("SHORT-NAME")) or "").strip())
            ref = dup.find(q("SYSTEM-SIGNAL-REF"))
            if other and ref is not None:
                ref.text = other
        self.element(pkg, dup)
        self.created["copied " + local(el)] += 1
        for ref in dup.iter():
            if not isinstance(ref.tag, str) or ref.get("DEST") is None or not (ref.text or "").strip():
                continue
            target = ref.text.strip()
            if self.b.el(target) is not None or target in self.external:
                continue
            if self.copy_element(target) is None:
                self.unresolved[target].add(top.rsplit("/", 1)[-1])
        return top

    # ------------------------------------------------------------------ one message
    def member_ports(self, r: MessagePlan, tag: str, signal: str | None = None) -> list:
        """Converter ports (elements) of the ECU's DBC nodes for message *r*: the I-PDU-PORTs (signal None) or the
        I-SIGNAL-PORTs of signal *signal*, over every copy of the message. For a message the ECU takes part in only
        by the user's choice (r.whole): the ports of any ECU."""
        ecus = None if r.whole else {self.conv.node_ecu(n, self.src.dbs) for n in r.members}
        want = "IN" if r.direction == RX else "OUT"
        out = []
        for _bus, pt in r.member_buses:
            if tag == "I-PDU-PORT":
                trigs = [pt]
            else:
                trigs = [st for st in self.conv.signal_triggerings(pt) if self.conv.signal_name(st) == signal]
            for t in trigs:
                for port in self.conv.ports(t, tag + "-REF"):
                    el = self.conv.b.el(port)
                    if el is None or (ecus is not None and self.conv.ecu_of_port(port) not in ecus):
                        continue
                    d = el.find(q("COMMUNICATION-DIRECTION"))
                    if d is not None and (d.text or "").strip() != want:
                        continue
                    out.append(el)
        return out

    def port_copy(self, src_el, name: str, tag: str, direction: str) -> str:
        """Port on the ECU's Ethernet connector, copied from a converter port (keeps TIMEOUT, DATA-FILTER ...)."""
        connector = self.p.eth_connector
        path = f"{connector}/{name}"
        if self.b.el(path) is not None:
            return path
        if src_el is None:
            return self.port(connector, tag, name, direction)
        dup = copy.deepcopy(src_el)
        _strip_ws(dup)
        dup.attrib.pop("UUID", None)
        dup.find(q("SHORT-NAME")).text = name
        d = dup.find(q("COMMUNICATION-DIRECTION"))
        if d is None:
            dup.insert(1, T("COMMUNICATION-DIRECTION", direction))
        else:
            d.text = direction
        self.attach(self.lst(connector, "ECU-COMM-PORT-INSTANCES"), dup, connector)
        return path

    def message(self, r: MessagePlan):
        ch = self.p.eth_channel
        direction = "IN" if r.direction == RX else "OUT"
        suffix = "Rx" if r.direction == RX else "Tx"
        pdu = self.copy_element(r.pdu)
        if pdu is None:
            raise ValueError(f"{r.name}: the converter PDU {r.pdu} cannot be copied.")
        st_paths = self.signal_triggerings(r, direction, suffix)
        # PDU triggering + I-PDU-PORT
        pports = self.member_ports(r, "I-PDU-PORT")
        pname = pports[0].find(q("SHORT-NAME")).text.strip() if pports else f"PP_{r.name}_{suffix}"
        pport = self.port_copy(pports[0] if pports else None, pname, "I-PDU-PORT", direction)
        pt_name = self.com_name(ch, r.pt.rsplit("/", 1)[-1])
        pt_path = f"{ch}/{pt_name}"
        pt = self.ident("PDU-TRIGGERING", pt_path, E("I-PDU-PORT-REFS", R("I-PDU-PORT-REF", "I-PDU-PORT", pport)),
                        R("I-PDU-REF", "I-SIGNAL-I-PDU", pdu),
                        E("I-SIGNAL-TRIGGERINGS", *[E("I-SIGNAL-TRIGGERING-REF-CONDITIONAL",
                                                      R("I-SIGNAL-TRIGGERING-REF", "I-SIGNAL-TRIGGERING", x))
                                                    for x in st_paths]) if st_paths else None)
        self.attach(self.lst(ch, "PDU-TRIGGERINGS"), pt, ch)
        self.identifiers(r, pt_path, pt_name, suffix)
        if pdu in self.new_elements:            # a PDU of the DBC import is in the import's groups already
            self.groups[(r.bus, suffix)].append(pdu)
        self.add_fibex("I-SIGNAL-I-PDU", pdu)
        for st in st_paths:
            sref = self.b.ref(self.b.el(st), "I-SIGNAL-REF")
            if sref:
                self.add_fibex("I-SIGNAL", sref)

    def dbc_timeouts(self, r: MessagePlan, st: str) -> list[int] | None:
        """None when no DBC node of the ECU sends (TX) / receives (RX, in any copy of the message) the signal of
        converter triggering *st* (or a signal of its group); else the timeouts (ms) of the receiving nodes
        (GenSigTimeoutTime of the node, 0 when not set; [] for TX)."""
        if r.direction == TX:
            return [] if r.members else None
        names = set(self.conv.signal_names(st))
        got = [x.timeouts.get(n, 0) for _db, m in self.src.messages.get(r.name, []) for x in m.signals or []
               if x.name in names for n in r.members if n in (x.receivers or [])]
        return got or None

    def made_port(self, name: str, direction: str, timeouts: list[int]) -> str:
        """I-SIGNAL-PORT on the ECU's Ethernet connector made as the converter makes it for a receiving node (TIMEOUT:
        the smallest timeout > 0, else 0), or for the sender (no TIMEOUT)."""
        connector = self.p.eth_connector
        path = f"{connector}/{name}"
        if self.b.el(path) is None:
            pos = [t for t in timeouts if t > 0]
            el = self.ident("I-SIGNAL-PORT", path, T("COMMUNICATION-DIRECTION", direction),
                            T("TIMEOUT", _seconds(min(pos) if pos else 0)) if direction == "IN" else None)
            self.attach(self.lst(connector, "ECU-COMM-PORT-INSTANCES"), el, connector)
        return path

    def signal_triggerings(self, r: MessagePlan, direction: str, suffix: str) -> list[str]:
        """I-SIGNAL-TRIGGERINGs on the Ethernet channel for the signals of the origin copy of *r*, with the ports of
        the ECU's nodes (any copy, matched by name). A signal no node of the ECU receives keeps its triggering without
        port: DaVinci makes no Com signal for it, as in the DBC import.

        A signal a node of the ECU receives in the DBC always gets a port, so that Com receives it and the software
        gets it: when the converter gives the node's ECU no port for it, the port is made as the converter makes it
        (name, TIMEOUT from the node's GenSigTimeoutTime). This happens when the node shares its DBC "ECU" attribute
        with the sender (body controller front left / front right ... all ECU "Body"): the converter makes one ECU of
        them, which sends the message ("ECU ... is both sending and receiving DBC message ...") and gets only the
        sender's ports.

        With rx_all_signals (Com of the zonal ECUs of the Zonal Migration), every signal of an RX PDU gets a port."""
        conv, ch = self.conv, self.p.eth_channel
        st_paths, made, extra = [], [], []
        for st in conv.signal_triggerings(r.pt):
            st_el = conv.b.el(st)
            sname = conv.signal_name(st)
            ports = self.member_ports(r, "I-SIGNAL-PORT", sname)
            port_el = _best_port(ports)
            if len({_timeout(p) for p in ports}) > 1 and not r.whole:
                self.warnings.append(f"{r.name}.{sname}: the ECU's nodes have different timeouts "
                                     f"({', '.join(sorted({_timeout(p) or '0' for p in ports}))}); "
                                     f"the smallest is used.")
            sig_ref = st_el.find(q("I-SIGNAL-REF"))
            grp_ref = st_el.find(q("I-SIGNAL-GROUP-REF"))
            for ref in (sig_ref, grp_ref):
                if ref is not None and ref.text and self.b.el(ref.text.strip()) is None:
                    self.copy_element(ref.text.strip())
            port_path = None
            if port_el is not None:
                pname = port_el.find(q("SHORT-NAME")).text.strip()
                port_path = self.port_copy(port_el, pname, "I-SIGNAL-PORT", direction)
            elif r.whole:       # the ECU sends / receives every signal (chosen by hand), as the converter names it
                port_path = self.port_copy(None, f"SP_{sname}_o{r.name}_{suffix}", "I-SIGNAL-PORT", direction)
            elif (timeouts := self.dbc_timeouts(r, st)) is not None:
                # a node of the ECU sends / receives it in the DBC, but the converter gave the node's ECU no port
                port_path = self.made_port(f"SP_{sname}_o{r.name}_{suffix}", direction, timeouts)
                made.append(sname)
                if len({t for t in timeouts if t > 0}) > 1:
                    self.warnings.append(f"{r.name}.{sname}: the ECU's nodes have different timeouts "
                                         f"({', '.join(str(t) for t in sorted(set(timeouts)))} ms); "
                                         f"the smallest is used.")
            elif r.direction == RX and self.rx_all_signals:
                # no node of the ECU receives it in the DBC: Com receives it all the same (software port)
                port_path = self.made_port(f"SP_{sname}_o{r.name}_{suffix}", direction, [])
                extra.append(sname)
            name = self.com_name(ch, st.rsplit("/", 1)[-1])
            el = self.ident("I-SIGNAL-TRIGGERING", f"{ch}/{name}",
                            R("I-SIGNAL-GROUP-REF", "I-SIGNAL-GROUP", grp_ref.text.strip())
                            if grp_ref is not None and grp_ref.text else None,
                            E("I-SIGNAL-PORT-REFS", R("I-SIGNAL-PORT-REF", "I-SIGNAL-PORT", port_path))
                            if port_path else None,
                            R("I-SIGNAL-REF", "I-SIGNAL", sig_ref.text.strip())
                            if sig_ref is not None and sig_ref.text else None)
            self.attach(self.lst(ch, "I-SIGNAL-TRIGGERINGS"), el, ch)
            st_paths.append(f"{ch}/{name}")
        if made:
            ecus = sorted({self.conv.node_ecu(n, self.src.dbs) for n in r.members})
            self.warnings.append(
                f"{r.name}: {', '.join(r.members)} {'sends' if r.direction == TX else 'receives'} "
                f"{', '.join(made)} in the DBC, but the converter gives ECU {', '.join(ecus)} no "
                f"{'TX' if r.direction == TX else 'RX'} port for them (DBC attribute \"ECU\" shared with the "
                f"{'receivers' if r.direction == TX else 'sender'}?): the ports are made from the DBC "
                f"(timeout: GenSigTimeoutTime of the node). Better: give the nodes their own \"ECU\" attribute.")
        if extra:
            self.created["Com RX signal no node of the ECU receives in the DBC"] += len(extra)
        return st_paths

    def identifiers(self, r: MessagePlan, pt_path: str, pt_name: str, suffix: str):
        """Header id(s) of PDU triggering *pt_path*, referenced by the socket connection of every peer: one
        SO-CON-I-PDU-IDENTIFIER per header id (the peers normally share one)."""
        col = self.ep.cfg.collection
        by_id: dict[int, list[str]] = {}
        for peer in r.peers:
            by_id.setdefault(self.header_id_for(r, peer), []).append(peer)
        for i, (hid, peers) in enumerate(by_id.items()):
            name = self.com_name(self.p.id_set, f"{pt_name}_{suffix}" + (f"_{i}" if i else ""))
            id_path = f"{self.p.id_set}/{name}"
            ident = self.ident("SO-CON-I-PDU-IDENTIFIER", id_path, T("HEADER-ID", hid),
                               T("PDU-COLLECTION-PDU-TIMEOUT", _seconds(col.timeout_ms)) if r.eth_send == "collect"
                               else None,
                               T("PDU-COLLECTION-SEMANTICS", "QUEUED") if r.eth_send else None,
                               T("PDU-COLLECTION-TRIGGER", "NEVER" if r.eth_send == "collect" else "ALWAYS")
                               if r.eth_send else None,
                               R("PDU-TRIGGERING-REF", "PDU-TRIGGERING", pt_path))
            self.attach(self.lst(self.p.id_set, "I-PDU-IDENTIFIERS"), ident, self.p.id_set)
            for peer in peers:
                sp = self.side_of(r, peer)
                self.attach_ref(self.lst(sp.connection, "I-PDU-IDENTIFIERS"), E(
                    "SO-CON-I-PDU-IDENTIFIER-REF-CONDITIONAL",
                    R("SO-CON-I-PDU-IDENTIFIER-REF", "SO-CON-I-PDU-IDENTIFIER", id_path)))

    # ------------------------------------------------------------------ PDU groups
    def pdu_groups(self):
        refs = []
        for (bus, suffix), pdus in sorted(self.groups.items()):
            path = self.group_path(bus, suffix)
            el = self.ident("I-SIGNAL-I-PDU-GROUP", path,
                            T("COMMUNICATION-DIRECTION", "IN" if suffix == "Rx" else "OUT"),
                            E("I-SIGNAL-I-PDUS", *[E("I-SIGNAL-I-PDU-REF-CONDITIONAL",
                                                     R("I-SIGNAL-I-PDU-REF", "I-SIGNAL-I-PDU", x)) for x in pdus]))
            self.element(GROUP_PKG, el)
            refs.append(path)
            self.add_fibex("I-SIGNAL-I-PDU-GROUP", path)
        if refs:
            lst = self.lst(self.p.ecu, "ASSOCIATED-COM-I-PDU-GROUP-REFS")
            for path in refs:
                self.attach_ref(lst, R("ASSOCIATED-COM-I-PDU-GROUP-REF", "I-SIGNAL-I-PDU-GROUP", path))


class EthDbWriter(ComMixin, Writer):
    def __init__(self, plan: EthDbPlan, src: Source, out: str, system: str = ""):
        cfg = plan.cfg
        me = cfg.node(plan.target)
        ecu = sanitize(me.ecu_instance if me else plan.target)       # ECU-INSTANCE: as in the DaVinci project
        net = sanitize(plan.target)                                     # network name: endpoint, socket
        base = new_document(out, ecu, cfg.schema)
        # SYSTEM of the ECU's DaVinci project (given, else of the .dpa that lists the file, else the converter's)
        use_project_system(base, system or dvproject.system_path_for(out))
        gcfg = GatewayConfig()
        gcfg.ethernet.mac = me.mac if me else ""
        gcfg.ethernet.protocol = "UDP"
        ch_name = sanitize(cfg.channel_name())
        cluster = f"{CLUSTER_PKG}/{sanitize(cfg.cluster)}"
        channel = f"{cluster}/{ch_name}"
        ecu_path = f"/Topology/HardwareComponents/{ecu}"
        p = Plan(cfg=gcfg, ecu=ecu_path, ecu_name=ecu, system="/VehicleProject/System",
                 eth_cluster=cluster, eth_cluster_new=True, eth_channel=channel, eth_channel_new=True,
                 eth_vlan=cfg.vlan, eth_controller=f"{ecu_path}/CT_{ch_name}", eth_controller_new=True,
                 eth_connector=f"{ecu_path}/CN_{ch_name}", eth_connector_new=True,
                 local_endpoint=f"{channel}/NEP_{net}", local_endpoint_new=True, ecu_ip=me.ip if me else "",
                 ecu_netmask=cfg.netmask, id_set=f"{CLUSTER_PKG}/{ch_name}_SoConIPduIds", id_set_new=True)
        local_sock = f"{channel}/SA_{net}"
        for peer in plan.peers:
            pn = cfg.node(peer)
            pname = sanitize(peer)
            p.sides[("both", peer)] = SidePlan(
                direction="both", local=local_sock, local_new=True, local_port=me.port, remote=f"{channel}/SA_{pname}",
                remote_new=True, remote_port=pn.port, remote_endpoint=f"{channel}/NEP_{pname}",
                remote_endpoint_new=True, remote_ip=pn.ip, remote_netmask=cfg.netmask,
                connection=f"{local_sock}/SC_{net}_{pname}", connection_new=True, peer=peer)
        Writer.__init__(self, p, base)
        self._com_init(plan, src)

    # ------------------------------------------------------------------ run
    def apply(self) -> None:
        rows = self.ep.enabled_rows
        self.ethernet()
        for sp in self.p.sides.values():
            self.side(sp)
        self.collection_socket()
        self.id_set()
        for r in rows:
            self.message(r)
        self.pdu_groups()
        self.system()
        for path, owners in sorted(self.unresolved.items()):
            self.warnings.append(f"Reference not copied (not in the converter output or not a data element): {path} "
                                 f"(from {', '.join(sorted(owners)[:3])})")

    def collection_socket(self):
        """PDU collection: buffer and timeout of the ECU's socket (SoAdSocketnPduUdpTxBufferMin /
        SoAdSocketUdpTriggerTimeout), when a PDU it sends is collected or sent at once through the nPdu buffer."""
        col = self.ep.cfg.collection
        if not any(r.eth_send for r in self.ep.enabled_rows):
            return
        sides = list(self.p.sides.values())
        sock = self.b.el(sides[0].local) if sides else None
        if sock is None:
            return
        for el in (T("PDU-COLLECTION-MAX-BUFFER-SIZE", col.buffer), T("PDU-COLLECTION-TIMEOUT",
                                                                         _seconds(col.timeout_ms))):
            insert(sock, el)
        self.created["PDU collection (socket)"] += 1

    # ------------------------------------------------------------------ SYSTEM
    def system(self):
        b = self.b
        sys_el = b.el(self.p.system)
        if not self.ep.cfg.system:
            pkg = sys_el.getparent().getparent()
            pkg.getparent().remove(pkg)
            b.reindex()
            return
        lst = sys_el.find(q("FIBEX-ELEMENTS"))
        have = set(b.refs(sys_el, "FIBEX-ELEMENT-REF"))
        for dest, path in self.fibex:
            if path not in have:
                self.attach_ref(lst, E("FIBEX-ELEMENT-REF-CONDITIONAL", R("FIBEX-ELEMENT-REF", dest, path)))
                have.add(path)


def _timeout(port_el) -> str:
    t = port_el.find(q("TIMEOUT"))
    return (t.text or "").strip() if t is not None else ""


def _best_port(ports: list):
    """The port with the smallest timeout > 0 (else the first)."""
    if not ports:
        return None

    def key(p):
        try:
            v = float(_timeout(p) or 0)
        except ValueError:
            v = 0.0
        return (v <= 0, v)
    return sorted(ports, key=key)[0]


def generate(plan: EthDbPlan, src: Source, output: str | None = None) -> EthDbResult:
    """Write the ETH database of plan.target (and its CSV lists next to it)."""
    if not plan.ok:
        raise ValueError("The plan has errors:\n" + "\n".join(plan.errors))
    out = os.path.abspath(output or plan.cfg.output_for(plan.target))
    os.makedirs(os.path.dirname(out), exist_ok=True)
    w = EthDbWriter(plan, src, out)
    w.apply()
    for e in w.b.root.iter():
        if isinstance(e.tag, str):
            e.attrib.pop("UUID", None)
    w.b.xf.path = out
    w.b.xf.save(backup=os.path.exists(out))
    files = write_lists(plan, out)
    return EthDbResult(out, plan.enabled_rows, w.created, plan.warnings + w.warnings, files, list(plan.infos),
                       w.p.ecu_name)


MESSAGE_COLUMNS = ["Direction", "Message", "Bus", "CAN id", "Length", "Cycle ms", "Signals", "From ECU", "To ECU",
                   "Header id", "ETH send", "Status", "Reason / note"]
INTERNAL_COLUMNS = ["Message", "Bus", "Sender node", "Receiver nodes", "Signals", "Also on Ethernet"]


def message_rows(plan: EthDbPlan) -> list[list]:
    out = []
    for r in plan.rows:
        m = r.message
        out.append([r.direction, r.name, r.bus, m.id_text, m.length, m.cycle_ms or "", len(m.signals),
                    r.from_text, r.to_text, r.header_text if not r.blocked else "", r.send_text, r.status,
                    "; ".join(x for x in [r.clash, r.reason if not r.enabled else ""] + r.notes if x)])
    return out


def internal_rows(plan: EthDbPlan) -> list[list]:
    return [[i.name, i.bus, i.sender, " ".join(i.receivers), " ".join(i.signals), "yes" if i.on_ethernet else "no"]
            for i in plan.internal]


def write_lists(plan: EthDbPlan, out: str) -> list[str]:
    stem = os.path.splitext(out)[0]
    files = []
    for suffix, cols, rows in (("_messages.csv", MESSAGE_COLUMNS, message_rows(plan)),
                               ("_internal.csv", INTERNAL_COLUMNS, internal_rows(plan))):
        path = stem + suffix
        with open(path, "w", encoding="utf-8-sig", newline="") as fh:
            wr = csv.writer(fh, delimiter=";")
            wr.writerow(cols)
            wr.writerows(rows)
        files.append(path)
    return files
