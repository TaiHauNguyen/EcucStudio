"""Plan every ECU of a topology together.

1. Each ECU is planned alone (its CAN messages, CAN -> CAN pairs, everything to / from the default peer).
2. Messages one ECU receives are paired with messages another ECU sends. With a routing table: only its rows whose
   source bus belongs to one ECU and a destination bus to another (message rows; a signal row only sends the message
   to the other ECU). Without: same rules as CAN -> CAN (name, name without gateway prefix, CAN id + length; length /
   signal layout checked; N:1 needs a link).
3. Each ECU is planned again with the result: the sender sends the PDU to the other ECU (eth_peers), the receiver
   takes it from the sender (eth_peer) under the sender's Ethernet PDU name.
4. Header ids are assigned once for the whole network: header id = CAN id, unique per link (sending node ->
   receiving node, including the ids the bases already use), user / lock file values first. The CAN id twice on one
   link for PDUs of another layout (gateway routes and the Com PDUs on Ethernet of the network file together), or for
   the same message routed CAN -> ETH from two CAN buses of one ECU (a backup bus): each gets <channel id><CAN id>
   when every CAN bus of the group has a channel id (planner.channel_choice; ids of the lock / previous file follow
   this rule, only ids set by the user stay). Else twice on one link is an
   error, or with the collision flag option (header.collision_flag) the later PDU gets k << 29. Both ends get the
   same value.
5. Zone -> zone check: an ETH -> CAN route of a CAN id another ECU sends this ECU takes that PDU (before step 3, not
   the default peer's: two PDUs, two header ids); after step 4, on every link between two ECUs of the network file,
   the header ids of what one sends (CAN -> ETH, Com TX) and the other takes (ETH -> CAN, Com RX) must be the same: a
   receiver with another id of the same CAN id gets the sender's (fixed, a warning); two PDUs with one id in one
   direction is an error; a PDU nobody takes or nobody sends is a warning.
"""
from __future__ import annotations

import collections
import copy
import os
from dataclasses import dataclass, field

from ..base import ANY, link_key, link_owners
from ..config import EthPeer, GatewayConfig, HeaderSettings, SocketSide
from ..header_id import com_tx_channel, id_problems, pick
from ..planner import (CAN_TO_ETH, CLASH_HELP, ETH_TO_CAN, IdUser, Planner, Route, _norm_gateway_name, _valid_ip,
                       breaks_channel_rule, bus_channel, channel_choice, channel_form, channel_gaps, flag_warning,
                       flagged_ids, fmt,
                       header_base_id, layout_conflict, load_base, old_flag, pair_problem, parse_int,
                       rechannel_warning, ref_key, sanitize, signals_read, used_signals)
from .config import TopologyConfig, socket_side


@dataclass
class CrossRoute:
    """A message one ECU receives on CAN and another ECU sends on CAN, routed directly over Ethernet."""
    key: str                        # "<ecu>/<bus>/<msg> -> <ecu>/<bus>/<msg>"
    src_ecu: str
    src: Route                      # CAN -> ETH route of the sending ECU
    dst_ecu: str
    dst: Route                      # ETH -> CAN route of the receiving ECU
    match: str
    enabled: bool = True
    reason: str = ""
    notes: list[str] = field(default_factory=list)
    change: str = ""
    header_id: int = -1
    eth_pdu: str = ""
    table_message: bool = False     # a message row of the routing table


@dataclass
class EthLink:
    """One Ethernet PDU of the network and its receivers (rows of the contract)."""
    key: str
    sender: str
    bus: str
    message: str
    can_id: str
    length: int
    eth_pdu: str
    header_id: int
    header_note: str
    sender_addr: str
    receivers: list = field(default_factory=list)   # (node, "ip:port", "bus/message" of an ECU or "")


@dataclass
class _End:
    """One end of a PDU on a link between two ECUs of the network file (zone -> zone check)."""
    what: str                       # "<ecu>/<bus>/<message>" or "<ecu> Com <message>"
    pdu: str                        # Ethernet PDU of a route, "Com <message>" of a Com PDU
    can_id: int
    ref: object                     # the Route, or (sender, receiver, message) of a Com PDU


@dataclass
class TopologyPlan:
    cfg: TopologyConfig
    plans: dict = field(default_factory=dict)       # ECU name -> Plan
    cross: list = field(default_factory=list)       # CrossRoute
    links: list = field(default_factory=list)       # EthLink
    header_ids: dict = field(default_factory=dict)  # link key -> header id (lock file)
    com_ids: dict = field(default_factory=dict)     # (sender, receiver, message) -> (header id, note): Com PDUs on
                                                    # Ethernet with <channel id><CAN id> (gateway/ethcom.py)
    com_shared: dict = field(default_factory=dict)  # (ECU, message) -> its gateway's ETH -> CAN Route whose Ethernet
                                                    # PDU a Com RX of the ECU receives (one PDU, gateway/ethcom.py)
    com_notes: dict = field(default_factory=dict)   # (ECU, message) -> why a Com RX keeps a PDU of its own
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    infos: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors and all(p.ok for p in self.plans.values())

    @property
    def enabled_cross(self) -> list[CrossRoute]:
        return [c for c in self.cross if c.enabled]


class TopologyPlanner:
    def __init__(self, cfg: TopologyConfig, bases: dict | None = None, dbc_cache: dict | None = None):
        self.cfg = cfg
        self.bases = bases if bases is not None else {}     # cache: key -> Base (the GUI keeps it between runs)
        self.dbc_cache = dbc_cache if dbc_cache is not None else {}
        self.plan = TopologyPlan(cfg)
        self.lock = cfg.load_lock()
        self.dp = None                                      # default peer node
        self._marks = []            # routing table rows between ECUs: (ecu, row, network, status, text, route)
        self._signal_sends = []     # (ecu, CAN -> ETH route, other ECU): signal row between ECUs, message only
        self._ambiguous = []        # receivers that could take several PDUs of the sender (pick): texts

    def err(self, msg):
        self.plan.errors.append(msg)

    def warn(self, msg):
        self.plan.warnings.append(msg)

    def info(self, msg):
        self.plan.infos.append(msg)

    # ------------------------------------------------------------------ main
    def run(self) -> TopologyPlan:
        if not self._check_nodes():
            return self.plan
        first = {}
        for node in self.cfg.ecus:
            pl = self._planner(node, {}, first=True)
            if pl is None:
                continue
            if pl.prepare():                        # no header ids yet: assigned once for the network, after pairing
                pl.finish()
            first[node.name] = pl
            for e in pl.plan.errors:
                self.err(f"[{node.name}] {e}")
        if self.plan.errors:
            self.plan.plans = {n: pl.plan for n, pl in first.items()}
            return self.plan
        self._pair(first)
        self._auto_pair(first)
        overrides = self._overrides(first)
        second = {}
        for node in self.cfg.ecus:
            pl = self._planner(node, overrides.get(node.name, {}))
            pl.prepare()
            second[node.name] = pl
        self.plan.plans = {n: pl.plan for n, pl in second.items()}
        self._rebind(second)
        self._table_status(second)
        if not any(pl.plan.errors for pl in second.values()):
            self._check_addresses(second)
            self._assign_headers(second)
            for pl in second.values():
                pl.assign_header_ids()
                pl.finish()
            self._verify_zones(second)
            self._check_ids(second)
            self._build_links(second)
        for name, pl in second.items():
            for kind, items in (("err", pl.plan.errors), ("warn", pl.plan.warnings), ("info", pl.plan.infos)):
                for m in items:
                    getattr(self, kind)(f"[{name}] {m}")
        n_on = len(self.plan.enabled_cross)
        if self.plan.cross:
            how = "routing table message(s)" if self.cfg.routing_table else "paired message(s)"
            self.info(f"ECU -> ECU: {n_on} of {len(self.plan.cross)} {how} routed directly over Ethernet.")
        if self._signal_sends:
            self.warn(f"ECU -> ECU: {len(self._signal_sends)} routing table signal row(s) between ECUs: the source ECU "
                      f"sends the whole message to the other ECU; the signal gateway there (Ethernet PDU -> CAN "
                      f"signal) is not generated yet (Routing table section of the report).")
        return self.plan

    # ------------------------------------------------------------------ checks
    def _check_nodes(self) -> bool:
        cfg = self.cfg
        if not cfg.ecus:
            self.err("The topology has no ECU.")
        seen, ips = set(), {}
        for n in [*cfg.ecus, *cfg.peers]:
            kind = "ECU" if n in cfg.ecus else "Peer"
            if not n.name:
                self.err(f"{kind} without a name.")
                continue
            if sanitize(n.name) != n.name:
                self.err(f"{kind} name '{n.name}': use letters, digits and _ only (it is used in short names).")
            if n.name in seen:
                self.err(f"Node name {n.name} is used twice.")
            seen.add(n.name)
            if not _valid_ip((n.ip or "").strip()):
                self.err(f"{kind} {n.name}: enter its IPv4 address.")
            elif n.ip.strip() in ips:
                self.err(f"{kind} {n.name} has the IP address of {ips[n.ip.strip()]}.")
            else:
                ips[n.ip.strip()] = n.name
            for port in cfg.ports(n):
                if not isinstance(port, int) or not 0 < port < 65536:
                    self.err(f"{kind} {n.name}: port {port} is out of range.")
        for n in cfg.ecus:
            if n.generate and not n.gateway.output:
                self.err(f"ECU {n.name}: select the output file (or do not generate it).")
            if not n.gateway.buses:
                self.err(f"ECU {n.name}: add its CAN buses (DBC files or channels of its project).")
        if cfg.default_peer:
            self.dp = next((p for p in cfg.peers if p.name == cfg.default_peer), None)
            if self.dp is None:
                self.err(f"The default peer {cfg.default_peer} is not a peer of the topology.")
        return not self.plan.errors

    # ------------------------------------------------------------------ one ECU
    def _endpoint_name(self, node) -> str:
        if node in self.cfg.ecus:
            v = self.cfg.ethernet.vlan_id
            ecu = node.gateway.ecu.rsplit("/", 1)[-1] if node.gateway.ecu and not node.gateway.base else node.name
            return sanitize(fmt(node.gateway.naming.eth_endpoint, ecu=ecu,
                                vlan=f"VLAN{v}" if v is not None else "Untagged", vlan_id="" if v is None else v))
        return f"NEP_{node.name}"

    def _sides_to(self, node, partner) -> tuple[SocketSide, SocketSide]:
        """Socket settings of *node* towards *partner*: (CAN -> ETH, ETH -> CAN)."""
        p_tx, p_rx = self.cfg.ports(partner)
        over = node.sockets.get(partner.name) or {}
        nep = self._endpoint_name(partner)
        rx_name, tx_name = (f"SA_{partner.name}_CanGw",) * 2 if self.cfg.one_socket else \
            (f"SA_{partner.name}_CanGw_Rx", f"SA_{partner.name}_CanGw_Tx")
        to = (socket_side(over["can_to_eth"]) if over.get("can_to_eth") else
              SocketSide(remote_ip=partner.ip.strip(), remote_port=p_rx, remote_name=rx_name,
                         remote_endpoint_name=nep, remote_netmask=self.cfg.ethernet.netmask))
        frm = (socket_side(over["eth_to_can"]) if over.get("eth_to_can") else
               SocketSide(remote_ip=partner.ip.strip(), remote_port=p_tx, remote_name=tx_name,
                          remote_endpoint_name=nep, remote_netmask=self.cfg.ethernet.netmask))
        return to, frm

    def _ecu_config(self, node, overrides: dict, first: bool = False) -> GatewayConfig:
        cfg, te = self.cfg, self.cfg.ethernet
        gc = GatewayConfig.from_dict(copy.deepcopy(node.gateway.to_dict()))
        gc.topology = cfg.path
        if not gc.base and not gc.ecu:
            gc.ecu = node.name
        if not node.generate and not gc.output:
            # only referenced: nothing is written for it, the planner just needs a file name
            gc.output = os.path.join(os.path.dirname(cfg.path) if cfg.path else os.getcwd(),
                                     f"{node.name}_Gateway.arxml")
        elif node.generate and not gc.previous and gc.output and os.path.isfile(gc.output):
            gc.previous = gc.output                 # regeneration: DaVinci keeps what does not change
        gc.options.eth_routes = not first or self.dp is not None
        if cfg.routing_table and not gc.routing_table:        # one routing table for the whole network
            gc.routing_table, gc.options.table_hw = cfg.routing_table, cfg.table_hw
        e = gc.ethernet
        if te.channel and not e.channel and not e.new_channel:
            e.channel = te.channel
        if e.vlan_id is None and te.vlan_id is not None:
            e.vlan_id = te.vlan_id
        e.ecu_ip = e.ecu_ip or node.ip.strip()
        e.mac = e.mac or (node.mac or "").strip()
        e.one_socket = cfg.one_socket
        e.ecu_netmask = te.netmask or e.ecu_netmask
        e.protocol = te.protocol or e.protocol
        tx, rx = cfg.ports(node)
        if self.dp is not None:
            to, frm = self._sides_to(node, self.dp)
            e.default_peer = self.dp.name
        else:
            to, frm = SocketSide(), SocketSide()
            e.default_peer = "NoDefaultPeer"
        if not to.local_socket and to.local_port is None:
            to.local_port = tx
        if not frm.local_socket and frm.local_port is None:
            frm.local_port = rx
        # the partners know these sockets by the node name (SA_<node>_CanGw[_Rx]): same name in every file
        if not to.local_socket and not to.local_name:
            to.local_name = f"SA_{node.name}_CanGw" if cfg.one_socket else f"SA_{node.name}_CanGw_Tx"
        if not frm.local_socket and not frm.local_name:
            frm.local_name = f"SA_{node.name}_CanGw" if cfg.one_socket else f"SA_{node.name}_CanGw_Rx"
        e.can_to_eth, e.eth_to_can = to, frm
        e.peers = [EthPeer(o.name, *self._sides_to(node, o)) for o in [*cfg.ecus, *cfg.peers]
                   if o is not node and o is not self.dp]
        for i, b in enumerate(gc.buses):
            for msg, o in overrides.get(i, {}).items():
                cur = {k: v for k, v in b.messages.get(msg, {}).items() if k not in ("eth_peers", "eth_peer")}
                cur.update(o)
                b.messages[msg] = cur
        return gc

    def _planner(self, node, overrides: dict, first: bool = False) -> Planner | None:
        gc = self._ecu_config(node, overrides, first)
        key = (node.name, os.path.abspath(gc.base) if gc.base else "", gc.previous, gc.output, gc.schema, gc.ecu)
        base = self.bases.get(key)
        if base is None:
            try:
                base = self.bases[key] = load_base(gc)
            except (OSError, ValueError) as exc:
                self.err(f"[{node.name}] cannot read {gc.base or 'the base'}: {exc}")
                return None
        pl = Planner(gc, base, self.dbc_cache)
        pl.extra_sides = com_sides(self.cfg, node)      # Com PDUs on Ethernet use the gateway's sockets
        return pl

    # ------------------------------------------------------------------ pairing between ECUs
    @staticmethod
    def _candidate(r: Route, fed_locally: set) -> bool:
        if r.can_problem or id(r) in fed_locally:
            return False
        over = r.bus.cfg.messages.get(r.message.name, {}) if isinstance(r.bus.cfg.messages, dict) else {}
        if "enabled" in over and not over["enabled"]:
            return False
        m, bc = r.message, r.bus.cfg
        if (m.nm and not bc.include_nm) or (m.diag and not bc.include_diag):
            return False
        return not r.reason.startswith(("sent by Com", "already routed"))

    def _pair(self, first: dict):
        if self.cfg.routing_table:
            self._pair_table(first)
        else:
            self._pair_names(first)

    def _pair_table(self, first: dict):
        """ECU -> ECU routes of the routing table: rows whose source bus belongs to one ECU and a destination bus to
        another. A message row is a PDU routed over Ethernet (the destination ECU sends it on its bus); a signal row
        makes the source ECU send the message to the other ECU (its signal gateway is not generated)."""
        from .. import routing_table as rtab
        cfg, plan = self.cfg, self.plan
        try:
            table = rtab.read(cfg.routing_table)
        except Exception:  # noqa: BLE001 - every ECU reports the unreadable table
            return
        owner = {}                                          # network -> (ECU, bus)
        for ecu, pl in first.items():
            for net, bus in pl.plan.table_nets.items():
                if net in owner and owner[net][0] != ecu:
                    self.warn(f"Routing table network {net} is a bus of {owner[net][0]} and of {ecu}; using "
                              f"{owner[net][0]}.")
                owner.setdefault(net, (ecu, bus))
        index, fed = {}, {}
        for ecu, pl in first.items():
            fed[ecu] = {id(cr.dst) for cr in pl.plan.enabled_can_routes}
            for r in pl.plan.routes:
                index.setdefault((ecu, r.bus.name, r.direction), {})[r.message.name] = r

        def find(ecu, bus, direction, name, can_id):
            routes = index.get((ecu, bus, direction), {})
            r = routes.get(name)
            if r is None and can_id is not None:
                hits = [x for x in routes.values() if x.message.can_id == can_id]
                r = hits[0] if len(hits) == 1 else None
            return r
        taken, seen, sends = {}, set(), set()
        for row in table.rows:
            if row.problems or row.source not in owner:
                continue
            a, sbus = owner[row.source]
            for net in row.dests:
                if net not in owner or owner[net][0] == a:
                    continue                        # not a bus of an ECU, or inside one ECU (CAN -> CAN of it)
                b, dbus = owner[net]
                what = (f"{row.src_msg}.{row.signal} -> {row.target_msg}.{row.target_signal}"
                        if row.routing == rtab.SIGNAL else
                        row.src_msg if row.target_msg == row.src_msg else f"{row.src_msg} -> {row.target_msg}")
                text = f"{a}/{sbus} -> {b}/{dbus}: {what}"
                if row.hw and not cfg.table_hw:
                    self._mark(a, b, row, net, "HW accelerator", f"{text} (HW-Accelerator = 1, LLCE / PFE routes it)")
                    continue
                src = find(a, sbus, CAN_TO_ETH, row.src_msg, row.src_id)
                if src is None or src.can_problem:
                    why = src.can_problem if src is not None else f"{a} does not receive {row.src_msg} on {sbus} (DBC)"
                    self._mark(a, b, row, net, "problem", f"{text}: {why}")
                    continue
                if row.routing == rtab.SIGNAL:
                    if (a, id(src), b) not in sends:
                        sends.add((a, id(src), b))
                        self._signal_sends.append((a, src, b))
                    self._mark(a, b, row, net, "not supported",
                               f"{text}: {a} sends {src.message.name} to {b} over Ethernet; the signal gateway in {b} "
                               f"(Ethernet PDU -> CAN) is not generated yet")
                    continue
                dst = find(b, dbus, ETH_TO_CAN, row.target_msg, row.dst_id)
                if dst is None:
                    self._mark(a, b, row, net, "problem", f"{text}: {b} does not send {row.target_msg} on {dbus} (DBC)")
                    continue
                key = f"{a}/{src.key} -> {b}/{dst.key}"
                if key in seen:
                    self._mark(a, b, row, net, "duplicate", f"{text}: also an earlier row")
                    continue
                seen.add(key)
                cr = CrossRoute(key, a, src, b, dst, f"routing table {row.label}", table_message=True)
                reason, notes = pair_problem(src, dst, f"{a}/{src.bus.name}", f"{b}/{dst.bus.name}")
                cr.notes += notes
                first_cr = taken.get((b, id(dst)))
                if dst.can_problem:
                    reason = dst.can_problem
                elif id(dst) in fed[b]:
                    reason = f"{b}/{dst.key} is fed from another bus of {b} (CAN -> CAN)"
                elif first_cr is not None:
                    reason = f"{b}/{dst.key} is already fed from {first_cr.src_ecu}/{first_cr.src.key}: one source"
                if reason:
                    cr.enabled, cr.reason = False, reason
                over = cfg.routes.get(cr.key, {}) if isinstance(cfg.routes, dict) else {}
                if "enabled" in over:
                    cr.enabled = bool(over["enabled"])
                    cr.reason = "" if cr.enabled else (cr.reason or "deselected")
                if cr.enabled:
                    taken.setdefault((b, id(dst)), cr)
                plan.cross.append(cr)
                self._mark(a, b, row, net, "route", text, cr)
        order = {n.name: i for i, n in enumerate(cfg.ecus)}
        plan.cross.sort(key=lambda c: (order[c.src_ecu], c.src.bus.name, c.src.message.can_id, order[c.dst_ecu]))

    def _mark(self, a, b, row, net, status, text, route=None):
        """Status of a routing table row between ECUs, for the row in both ECUs' plans."""
        self._marks.append((a, row.row, net, status, text, route))
        self._marks.append((b, row.row, row.source, status, text, route))

    def _table_status(self, second: dict):
        """Rows between ECUs: their outcome in each ECU's table status (the ECUs alone only see one end)."""
        if not self._marks:
            return
        marks = collections.defaultdict(lambda: collections.defaultdict(list))
        for ecu, rownum, net, status, text, route in self._marks:
            marks[(ecu, rownum)][net].append((status, text, route))
        for ecu, pl in second.items():
            for st in pl.plan.table_rows:
                for net, items in marks.get((ecu, st.row.row), {}).items():
                    st.replace(net, items)

    def _pair_names(self, first: dict):
        cfg, plan = self.cfg, self.plan
        rx, tx = [], []
        for ecu, pl in first.items():
            fed = {id(cr.dst) for cr in pl.plan.enabled_can_routes}
            for r in pl.plan.routes:
                if self._candidate(r, fed):
                    (rx if r.direction == CAN_TO_ETH else tx).append((ecu, r))
        by_name, by_norm, by_id = (collections.defaultdict(list) for _ in range(3))
        for ecu, r in rx:
            m = r.message
            by_name[m.name].append((ecu, r))
            by_norm[_norm_gateway_name(m.name)].append((ecu, r))
            by_id[(m.can_id, m.extended, r.length)].append((ecu, r))
        pairs = {}
        for d, t in tx:
            m = t.message
            tiers = [(by_name.get(m.name), "same name"),
                     (by_norm.get(_norm_gateway_name(m.name)), "same name without gateway prefix")]
            if cfg.cross.match_id:
                tiers.append((by_id.get((m.can_id, m.extended, t.length)), "renamed: same CAN id and length"))
            for cands, how in tiers:
                cands = [c for c in (cands or []) if c[0] != d]
                if cands:
                    if len(cands) > 1:
                        same = [c for c in cands if c[1].message.can_id == m.can_id]
                        cands = same if len(same) == 1 else cands
                    pairs[(d, t.key)] = (d, t, cands, how)
                    break
        find = lambda items, text: next(((e, r) for e, r in items if f"{e}/{r.key}" == text), None)
        for link in cfg.links:
            s, t = find(rx, link.get("src", "")), find(tx, link.get("dst", ""))
            if s is None or t is None:
                self.warn(f"Link {link.get('src')} -> {link.get('dst')}: the message is not received / sent by "
                          f"that ECU on that bus.")
                continue
            if s[0] == t[0]:
                self.warn(f"Link {link.get('src')} -> {link.get('dst')}: both ends are on the same ECU (that is a "
                          f"CAN -> CAN route of the ECU).")
                continue
            pairs[(t[0], t[1].key)] = (t[0], t[1], [s], "link")
        for d, t, cands, how in pairs.values():
            s, src = cands[0]
            cr = CrossRoute(f"{s}/{src.key} -> {d}/{t.key}", s, src, d, t, how)
            if how != "same name":
                cr.notes.append(how)
            if len(cands) > 1:
                cr.enabled = False
                cr.reason = (f"received by {len(cands)} ECU buses (" + ", ".join(f"{e}/{r.bus.name}" for e, r in cands)
                             + "): add a link to choose the source")
            else:
                reason, notes = pair_problem(src, t, f"{s}/{src.bus.name}", f"{d}/{t.bus.name}")
                cr.notes += notes
                if reason:
                    cr.enabled, cr.reason = False, reason
            over = cfg.routes.get(cr.key, {}) if isinstance(cfg.routes, dict) else {}
            if "enabled" in over:
                cr.enabled = bool(over["enabled"])
                cr.reason = "" if cr.enabled else (cr.reason or "deselected")
            plan.cross.append(cr)
        order = {n.name: i for i, n in enumerate(cfg.ecus)}
        plan.cross.sort(key=lambda c: (order[c.src_ecu], c.src.bus.name, c.src.message.can_id, order[c.dst_ecu]))

    def _overrides(self, first: dict) -> dict:
        """Message overrides of every ECU for the second planning: {ecu: {bus index: {message: {...}}}}."""
        cfg, dp = self.cfg, self.dp
        ov = collections.defaultdict(lambda: collections.defaultdict(dict))

        def slot(ecu, r):
            buses = first[ecu].cfg.buses
            i = next(k for k, b in enumerate(buses) if b is r.bus.cfg)
            return ov[ecu][i].setdefault(r.message.name, {})
        dests, also = collections.defaultdict(list), {}
        sources, src_of = {}, {}

        def also_default(r, over=None) -> bool:
            """Also to the default peer: the route's choice, else the message's (network file of the zonal migration:
            the HPC does not need it), else the topology's."""
            mine = r.bus.cfg.messages.get(r.message.name, {}) if isinstance(r.bus.cfg.messages, dict) else {}
            return bool((over or {}).get("also_to_default_peer", mine.get("also_to_default_peer",
                                                                          cfg.cross.also_to_default_peer)))
        for ecu, r, other in self._signal_sends:       # signal row between ECUs: the message goes to the other ECU
            k = (ecu, id(r))
            src_of[k] = r
            if other not in dests[k]:
                dests[k].append(other)
            if also_default(r):
                also[k] = True
        for cr in self.plan.enabled_cross:
            k = (cr.src_ecu, id(cr.src))
            src_of[k] = cr.src
            if cr.dst_ecu not in dests[k]:
                dests[k].append(cr.dst_ecu)
            over = cfg.routes.get(cr.key, {}) if isinstance(cfg.routes, dict) else {}
            if also_default(cr.src, over):
                also[k] = True
            if over.get("header_id") not in (None, ""):
                slot(cr.src_ecu, cr.src)["header_id"] = over["header_id"]
            spl = first[cr.src_ecu]
            name = cr.src.eth_pdu or sanitize(fmt(spl.cfg.naming.eth_pdu, bus=cr.src.bus.name, msg=cr.src.message.name,
                                                  ecu=spl.plan.ecu_name, node=cr.src.bus.cfg.node or spl.plan.ecu_name,
                                                  canid=f"{cr.src.message.can_id:X}"))
            o = slot(cr.dst_ecu, cr.dst)
            o["eth_peer"], o["eth_pdu"] = cr.src_ecu, name
            sources[(cr.dst_ecu, id(cr.dst))] = cr.src_ecu
        for (s, _rid), ds in dests.items():
            r = src_of[(s, _rid)]       # the message's own Ethernet nodes stay (zonal migration: merged receivers)
            mine = r.bus.cfg.messages.get(r.message.name, {}) if isinstance(r.bus.cfg.messages, dict) else {}
            own = [p for p in mine.get("eth_peers") or [] if isinstance(p, str)]
            more = [p for p in own if p not in ds and (dp is None or p != dp.name)]
            to_dp = dp is not None and (also.get((s, _rid)) or dp.name in own)
            slot(s, r)["eth_peers"] = ds + more + ([dp.name] if to_dp else [])
        # messages without a partner ECU: default peer, or not routed
        n_to = {(c.dst_ecu, id(c.dst)): c for c in self.plan.cross}
        for ecu, pl in first.items():
            fed = {id(cr.dst) for cr in pl.plan.enabled_can_routes}
            for r in pl.plan.routes:
                if not self._candidate(r, fed):
                    continue
                if r.direction == CAN_TO_ETH and (ecu, id(r)) not in dests and dp is None:
                    slot(ecu, r).update(enabled=False, reason="no other ECU needs it (no default peer)")
                elif r.direction == ETH_TO_CAN and (ecu, id(r)) not in sources:
                    cr = n_to.get((ecu, id(r)))
                    if cr is not None and cr.reason.startswith("received by"):
                        slot(ecu, r).update(enabled=False, reason=cr.reason)
                    elif dp is None or not cfg.cross.from_default_peer:
                        slot(ecu, r).update(enabled=False, reason="no source in another ECU")
        return ov

    def _rebind(self, second: dict):
        """Cross routes point to the routes of the second planning."""
        for cr in self.plan.cross:
            for attr, ecu in (("src", cr.src_ecu), ("dst", cr.dst_ecu)):
                old = getattr(cr, attr)
                new = next((r for r in second[ecu].plan.routes if r.key == old.key and r.direction == old.direction),
                           None)
                if new is not None:
                    setattr(cr, attr, new)
            if cr.enabled:
                cr.change = cr.dst.change or cr.src.change
                cr.eth_pdu = cr.src.eth_pdu
                if cr.dst.eth_pdu and cr.dst.eth_pdu != cr.src.eth_pdu:
                    self.warn(f"{cr.key}: the Ethernet PDU is {cr.src.eth_pdu} at {cr.src_ecu} but {cr.dst.eth_pdu} "
                              f"at {cr.dst_ecu} (the name is taken in its base).")

    # ------------------------------------------------------------------ addresses
    def _check_addresses(self, second: dict):
        cfg = self.cfg
        for node in cfg.ecus:
            pl = second[node.name]
            eth = getattr(pl, "_eth", None)
            if eth is None or not pl.plan.local_endpoint:
                continue
            ip = next((e.ip for e in eth.endpoints if e.path == pl.plan.local_endpoint), None) or pl.plan.ecu_ip
            if ip and ip.strip() != node.ip.strip():
                self.err(f"[{node.name}] its IP address on {eth.name} is {ip} in the base, the topology says "
                         f"{node.ip}.")
        for cr in self.plan.enabled_cross:
            a = self.plan.plans[cr.src_ecu].sides.get((CAN_TO_ETH, cr.dst_ecu))
            b = self.plan.plans[cr.dst_ecu].sides.get((ETH_TO_CAN, cr.src_ecu))
            if a is None or b is None:
                continue
            if a.remote_port != b.local_port or a.local_port != b.remote_port:
                self.err(f"{cr.key}: the ports do not match ({cr.src_ecu} sends {a.local_port} -> {a.remote_port}, "
                         f"{cr.dst_ecu} expects {b.remote_port} -> {b.local_port}).")

    # ------------------------------------------------------------------ header ids for the whole network
    def _assign_headers(self, second: dict):
        """Header id = CAN id, unique per link (sending node -> receiving node, the ids the bases already use
        included): the same CAN id to another node or from another node is fine, twice on one link is an error, or
        with header.collision_flag (of the ECU) the later PDU gets a flag. Order: set by the user, lock file, previous
        file, then the others. A kept id that carries a collision flag becomes the CAN id again when the option is
        off."""
        cfg, plan = self.cfg, self.plan
        used = collections.defaultdict(dict)        # (sender node, receiver node) -> {header id: owner}
        for ecu, pl in second.items():
            if not pl.plan.sides:
                continue
            names = {}
            for (d, peer), sp in pl.plan.sides.items():
                if d == CAN_TO_ETH:
                    names[link_key(sp.local, sp.remote)] = link_key(ecu, peer)
                    names[link_key(sp.local, ANY)] = link_key(ecu, ANY)
                else:
                    names[link_key(sp.remote, sp.local)] = link_key(peer, ecu)
                    names[link_key(ANY, sp.local)] = link_key(ANY, ecu)
            for k, ids in pl._scopes().items():
                if k in names:
                    for hid, owner in ids.items():
                        used[names[k]].setdefault(hid, f"{owner} (base of {ecu})")
        items = []
        order = {"user": 0, "lock": 1, "previous": 2, "": 3}
        for ecu, pl in second.items():
            hcfg = pl.cfg.header
            for r in pl.plan.enabled_routes:
                if not any((r.direction, p) in pl.plan.sides for p in r.peers) or r.fanout_of is not None:
                    continue                        # 1:N: the other buses get the id of the PDU's route
                if r.direction == CAN_TO_ETH:
                    key, keys = f"{ecu}/{r.key}", [link_key(ecu, p) for p in r.peers]
                else:
                    src = r.peers[0]
                    if cfg.ecu(src) is not None:
                        continue                    # receiving end of an ECU -> ECU link: gets the sender's id
                    key, keys = f"{src}->{ecu}/{r.key}", [link_key(src, ecu)]
                base_id = header_base_id(r.message, hcfg)
                if r.header_note == "set by user" and r.header_id >= 0:
                    fixed, kind = r.header_id, "user"
                elif key in self.lock:
                    fixed, kind = self.lock[key], "lock"
                elif r.locked and r.header_id >= 0:
                    fixed, kind = r.header_id, "previous"
                else:
                    fixed, kind = -1, ""
                items.append((order[kind], key, keys, base_id, fixed, kind, r, hcfg))
        items.sort(key=lambda x: x[0])               # stable: ECU / route order within each group
        values, unflagged, flagged, rechanneled = {}, [], [], []
        chosen = self._channel_ids(second)

        def clash(keys, hid):
            for k in keys:
                owners = link_owners(used, k, hid)
                if owners:
                    return owners[0], f"{k[0]} to {k[1]}"
            return None
        for _o, key, keys, base_id, fixed, kind, r, hcfg in items:
            note = {"user": "set by user", "lock": "kept (lock file)", "previous": "kept from the previous file"}.get(
                kind, "")
            rule = chosen[ref_key(r)][0] if ref_key(r) in chosen else base_id
            if kind in ("lock", "previous") and breaks_channel_rule(fixed, rule, base_id):
                rechanneled.append(f"{key} 0x{fixed:08X} -> 0x{rule:08X}")
                fixed, kind, note = -1, "", ""
            if kind in ("lock", "previous") and not hcfg.collision_flag and old_flag(fixed, base_id, hcfg):
                unflagged.append(f"{key} 0x{fixed:08X} -> 0x{base_id:08X}")
                fixed, kind, note = -1, "", ""
            if fixed >= 0 and kind != "user" and clash(keys, fixed):
                owner, where = clash(keys, fixed)
                self.warn(f"{key}: header id 0x{fixed:08X} ({note}) is now used by {owner} from {where}; a new header "
                          f"id is assigned.")
                fixed, kind, note = -1, "", ""
            hid = fixed if fixed >= 0 else base_id
            if fixed < 0 and ref_key(r) in chosen:
                hid, note = chosen[ref_key(r)]
            hit = clash(keys, hid)
            if hit and kind != "user" and hcfg.collision_flag:
                k, cand = next(((k, c) for k, c in flagged_ids(base_id, hcfg) if not clash(keys, c)), (0, -1))
                if cand >= 0:
                    note = f"flag {k}: 0x{base_id:08X} is used by {hit[0]}"
                    flagged.append(f"{key} 0x{cand:08X}")
                    hid, hit = cand, None
            if hit:
                owner, where = hit
                why = f" ({r.fanout_reason})" if r.fanout_reason else ""
                r.header_clash = (f"{key}: header id 0x{hid:08X}"
                                  + ("" if kind == "user" else f" (CAN id {r.message.id_text})")
                                  + f" is already used by {owner} from {where}{why}: two PDUs with one header id on "
                                    f"one link. {CLASH_HELP}")
                r.header_note = f"conflict: 0x{hid:08X} used by {owner}"
                self.err(r.header_clash)
                continue
            for x in keys:
                used[x].setdefault(hid, key)
            values[key] = hid
            r.header_id, r.header_note, r.locked = hid, note, False
        plan.header_ids = values
        if flagged:
            self.warn(flag_warning(flagged, HeaderSettings()))
        if rechanneled:
            self.warn(rechannel_warning(rechanneled))
        if unflagged:
            self.warn(f"{len(unflagged)} header id(s) kept in the lock / previous file had a collision flag (bits "
                      f"29..31); they are the CAN id again: {', '.join(unflagged[:6])}"
                      f"{' ...' if len(unflagged) > 6 else ''}. Tell the other Ethernet nodes.")
        # the receiving end of every ECU -> ECU link uses the sender's header id
        for cr in plan.enabled_cross:
            if not cr.dst.enabled:
                continue
            hid = values.get(f"{cr.src_ecu}/{cr.src.key}")
            if hid is None:
                if cr.src.header_clash:             # reported at the sender: no second error at the receiver
                    cr.dst.header_clash, cr.dst.header_note = cr.src.header_clash, cr.src.header_note
                continue
            cr.header_id = hid
            cr.dst.header_id, cr.dst.header_note, cr.dst.locked = hid, f"same as {cr.src_ecu}", False
        # what follows the PDU of another ECU's CAN -> ETH route: the id that route got (also a user's / a flag)
        for key, src, sender in self._follow:
            if src.header_id >= 0 and not src.header_clash:
                if isinstance(key, tuple):
                    plan.com_ids[key] = (src.header_id, f"as {sender} sends it (CAN->ETH)")
                elif key.header_id != src.header_id:
                    key.header_id, key.header_note = src.header_id, f"as {sender} sends it (CAN->ETH)"

    def _channel_ids(self, second: dict) -> dict:
        """Header ids <channel id><CAN id> (planner.channel_choice, the user's rule: every CAN PDU on Ethernet whose CAN
        bus has a channel id) of the gateway routes of every ECU and the Com PDUs on Ethernet of the network file. The
        channel is the one of the CAN bus the frame is on where it meets Ethernet: CAN -> ETH the bus it comes from,
        ETH -> CAN from a node outside the network file (the HPC) the bus it goes to, a Com PDU its old bus. What
        another ECU of the network file sends (its CAN -> ETH route or its Com TX) is one PDU: the receivers (ETH ->
        CAN, also 1:N on several buses, Com RX) take its id. Sets the ids of the routes that are not assigned in
        _assign_headers (an ECU's ETH -> CAN fed by another ECU's Com) and of the Com PDUs (plan.com_ids); returns the
        others by ref_key."""
        cfg, plan = self.cfg, self.plan
        feed = {id(cr.dst): cr.src for cr in plan.enabled_cross}     # ETH -> CAN fed by another ECU: its route
        fed = set(feed)
        shares = self._com_shares(second)
        users, late, fed_by, v2 = [], [], [], []
        external = {p.name for p in cfg.peers}
        self._follow = []                   # (Com key or route, the sender's CAN -> ETH route, sender)
        for ecu, pl in second.items():
            hcfg = pl.cfg.header
            for r in pl.plan.enabled_routes:
                if r.fanout_of is not None or not any((r.direction, p) in pl.plan.sides for p in r.peers):
                    continue
                u = lambda link, ch=r.bus.cfg.channel_id: IdUser(
                                        link, header_base_id(r.message, hcfg), r.message.name, r.length,
                                        ch, r, f"{ecu}/{r.bus.name}",
                                        f"{ecu}/{r.bus.name}" if r.direction == CAN_TO_ETH else "",
                                        f"{ecu}/{r.bus.name}" if r.fanout_conflict else "")
                if r.direction == CAN_TO_ETH:
                    users += [u((ecu, p)) for p in r.peers]
                elif id(r) not in fed:              # the receiving end of a cross route has the sender's id
                    fch, pdu = self._feeder(second, r, ecu, feed)
                    if pdu is None:
                        users.append(u((r.peers[0], ecu)))
                    else:                           # what another ECU sends: a use of that PDU, its id
                        if not isinstance(pdu, tuple):      # (its Com TX is a use of its own, below)
                            users.append(u((r.peers[0], ecu), fch))
                        fed_by.append((r, pdu))
                    if cfg.ecu(r.peers[0]) is not None and (r.header_id < 0 or r.locked):
                        late.append((r, header_base_id(r.message, hcfg)))
                        if pdu is not None and not isinstance(pdu, tuple):
                            self._follow.append((r, pdu, r.peers[0]))
        for name, rows in self._all_com():
            for row in rows:
                cid, msg = parse_int(row.get("can_id")), row.get("message", "")
                peers = [p for p in row.get("peers") or [] if p and p != name]
                if row.get("enabled") is False or cid is None or not msg or not peers:
                    continue
                length, ch = parse_int(row.get("length")) or 0, bus_channel(row.get("channel"))
                where = f"{name} Com ({row.get('bus', '')})"
                if row.get("direction") == "TX":       # one PDU, one header id for every receiver (rule v3)
                    tch, old = com_tx_channel(row, external)
                    users += [IdUser((name, p), cid, msg, length, tch, (name, p, msg), where) for p in peers]
                    v2 += [f"{name} -> {p} {msg} (channel {old[p]} -> {tch})" for p in peers if p in old]
                elif (name, msg) in shares:         # on the gateway's Ethernet PDU: a use of that PDU
                    g = shares[(name, msg)]
                    fch, pdu = self._feeder(second, g, name, feed)   # another ECU feeds it: the PDU it sends
                    users.append(IdUser((peers[0], name), cid, g.message.name, g.length,
                                        fch if pdu is not None else g.bus.cfg.channel_id,
                                        (peers[0], name, msg), where, "",
                                        f"{name}/{g.bus.name}" if g.fanout_conflict else ""))
                else:                               # from another ECU: the PDU it sends (its route or its Com TX)
                    pdu = self._pick(self._sent(second, peers[0], name, cid), ch, msg,
                                     f"{name} Com {msg} from {peers[0]}")[1]
                    if pdu is None:                 # from a node outside the network file (the HPC): its old bus
                        users.append(IdUser((peers[0], name), cid, msg, length, ch, (peers[0], name, msg), where))
                    else:                           # one PDU: the id of the sender's (no use of its own)
                        fed_by.append(((peers[0], name, msg), pdu))
                        if not isinstance(pdu, tuple):
                            self._follow.append(((peers[0], name, msg), pdu, peers[0]))
        chosen, missing = channel_choice(users)
        if v2:
            self.warn(f"{len(v2)} Com TX PDU(s) of the network file had another channel for some receivers "
                      f"(\"peer_channels\", rule v2): one PDU has one header id for every receiver now, the channel "
                      f"of the old bus the message was sent on in the old network: {', '.join(v2[:6])}"
                      f"{' ...' if len(v2) > 6 else ''}. Generate the files of the sender and of these receivers "
                      f"again.")
        if self._ambiguous:
            amb = list(dict.fromkeys(self._ambiguous))
            self.warn(f"{len(amb)} receiver(s) could take several PDUs the sending ECU sends with that CAN id; the "
                      f"first one is taken: {', '.join(amb[:6])}{' ...' if len(amb) > 6 else ''}. Name the source "
                      f"of the message in the network file (eth_peer) or switch the other PDU off.")
        for r, pdu in fed_by:                # fed by another ECU's PDU: the id that ECU sends
            if ref_key(pdu) in chosen:
                chosen[ref_key(r)] = chosen[ref_key(pdu)]
        plan.com_ids = {k: v for k, v in chosen.items() if isinstance(k, tuple)}
        for r, base in late:                 # fed by another ECU's Com: a kept id follows the rule too
            if ref_key(r) in chosen:
                r.header_id, r.header_note = chosen[ref_key(r)]
                r.locked = False
            elif r.locked and channel_form(r.header_id, base):
                r.header_id, r.header_note, r.locked = base, "CAN id", False
        gaps = channel_gaps(users)
        if gaps:
            self.warn(f"{len(gaps)} CAN PDU(s) on Ethernet keep the CAN id as header id: the header id is "
                      f"<channel id><CAN id> for every CAN bus with a channel id, these have none (or a CAN id longer "
                      f"than 2 bytes): {', '.join(gaps[:8])}{' ...' if len(gaps) > 8 else ''}. Set the channel id of "
                      f"their CAN bus (Zonal Migration tab 2, then Generate files again; or \"channel_id\" of the bus "
                      f"in the network file).")
        if missing:
            self.warn(f"{len(missing)} PDU(s) without CAN channel id have a CAN id that is twice on one Ethernet "
                      f"link (another layout, or the same message from two CAN buses): the header id <channel id>"
                      f"<CAN id> tells them apart: {', '.join(missing[:8])}"
                      f"{' ...' if len(missing) > 8 else ''}. Set the channel id of their CAN bus (Zonal Migration "
                      f"tab 2, then Generate files again; or \"channel_id\" of the bus in the network file).")
        return chosen

    def _all_com(self) -> list:
        """[(ECU, its Com rows)]: the ECUs of the network file and the zonal ECUs without CAN bus (peer_com)."""
        cfg = self.cfg
        return ([(n.name, getattr(n, "com", None) or []) for n in cfg.ecus]
                + list((getattr(cfg, "peer_com", None) or {}).items()))

    def _sent(self, second: dict, sender: str, receiver: str, cid: int) -> list:
        """The Ethernet PDUs with CAN id *cid* that *sender*, an ECU of the network file, sends *receiver*: [(channel
        id or None, its CAN -> ETH route or (sender, receiver, message) of its Com TX)]; [] for another node."""
        out = []
        pl = second.get(sender)
        if pl is not None:
            out += [(bus_channel(x.bus.cfg.channel_id), x) for x in pl.plan.enabled_routes
                    if x.direction == CAN_TO_ETH and receiver in x.peers and x.message.can_id == cid]
        for name, rows in self._all_com():
            if name != sender:
                continue
            for row in rows:
                if (row.get("direction") == "TX" and row.get("enabled") is not False and row.get("message")
                        and parse_int(row.get("can_id")) == cid and receiver in (row.get("peers") or [])):
                    out.append((com_tx_channel(row, {p.name for p in self.cfg.peers})[0],
                                (sender, receiver, row["message"])))
        return out

    def _pick(self, sent: list, channel, name: str = "", who: str = "") -> tuple:
        """The PDU of *sent* [(channel id, PDU)] a receiver takes (header_id.pick): the one of message *name*, then
        the one with channel id *channel*, then the only one; several left: the first (warning, *who* tells the
        receiver). (None, None) when the sender sends none."""
        name_of = lambda pdu: pdu[2] if isinstance(pdu, tuple) else pdu.message.name
        i, ambiguous = pick([(c, name_of(pdu)) for c, pdu in sent], channel, name)
        if i is None:
            return None, None
        if ambiguous and who:
            self._ambiguous.append(f"{who} ({', '.join(_pdu_text(pdu) for _c, pdu in sent)})")
        return sent[i]

    def _feeder(self, second: dict, r: Route, ecu: str, feed: dict) -> tuple:
        """(channel id, PDU) that ETH -> CAN route *r* of *ecu* receives when an ECU of the network file sends it: the
        route of its cross route, else the PDU of that CAN id it sends (the one of r's bus channel id first);
        (None, None) for another node."""
        if id(r) in feed:
            src = feed[id(r)]
            return bus_channel(src.bus.cfg.channel_id), src
        return self._pick(self._sent(second, r.peers[0], ecu, r.message.can_id), bus_channel(r.bus.cfg.channel_id),
                          r.message.name, f"{ecu}/{r.key} from {r.peers[0]}")

    def _com_message(self, bus: str, name: str):
        """The message *name* of the old DBC file of bus *bus* (TopologyConfig.com_dbcs), or None."""
        from .. import dbcread
        for path in self.cfg.com_dbcs:
            try:
                if dbcread.bus_name(path) != bus:
                    continue
                key = os.path.abspath(path)
                if key not in self.dbc_cache:
                    self.dbc_cache[key] = dbcread.load(path)
                m = next((x for x in self.dbc_cache[key].messages if x.name == name), None)
            except (OSError, ValueError, RuntimeError):
                continue
            if m is not None:
                return m
        return None

    def _com_shares(self, second: dict) -> dict:
        """Com RX of the software of merged nodes (EcuNode.com) on the Ethernet PDU of the ECU's own gateway. An ECU of
        the network file sends it: the PDU it sends (a route another ECU feeds carries the PDU of the sender's CAN bus).
        A node outside the network file (the HPC) sends the ECU a PDU per CAN bus its gateway puts the CAN id on
        (<channel id of that bus><CAN id>) and the Com its own (<channel id of the old bus><CAN id>): one PDU only when
        both header ids are the same - the copy of the old DBC file is the one of the same CAN bus (one header id on
        the link: one PDU whatever the layouts, a warning when they clash), or neither has a channel id (the layout
        rule, planner.layout_conflict: whole frames, then only the signals the merged nodes / the bus receivers read;
        names and lengths do not count). The Ethernet PDU gets the longest length (Route.eth_length; the CAN buses get
        the first bytes). Returns {(ECU, message): Route}; plan.com_notes tells why a Com RX keeps a PDU of its own."""
        plan = self.plan
        out, notes, longer, odd = {}, {}, [], []
        feed = {id(cr.dst): cr.src for cr in plan.enabled_cross}     # fed by another ECU: its PDU
        for node in self.cfg.ecus:
            pl = second.get(node.name)
            if pl is None:
                continue
            for r in pl.plan.routes:
                r.eth_length = 0
            owners = [r for r in pl.plan.enabled_routes if r.direction == ETH_TO_CAN and r.fanout_of is None]
            members, mine = collections.defaultdict(list), {}
            for r in pl.plan.enabled_routes:
                if r.fanout_of is not None:
                    members[id(r.fanout_of)].append(r)
            for row in getattr(node, "com", None) or []:
                cid, msg = parse_int(row.get("can_id")), row.get("message", "")
                peers = [p for p in row.get("peers") or [] if p and p != node.name]
                if row.get("direction") != "RX" or row.get("enabled") is False or cid is None or not msg or not peers:
                    continue
                m = self._com_message(row.get("bus", ""), msg)
                cands = [r for r in owners if r.message.can_id == cid and r.peers[:1] == peers[:1]
                         and (m is None or r.message.extended == m.extended)]
                if not cands:
                    continue
                label = f"Com {row.get('bus', '')}"
                g, why = None, ""
                row_ch = bus_channel(row.get("channel"))
                sent = self._sent(second, peers[0], node.name, cid)
                if sent:                    # an ECU of the network sends it: one PDU per PDU it sends
                    pdu = self._pick(sent, row_ch, msg, f"{node.name} Com {msg} from {peers[0]}")[1]
                    g = next((r for r in cands if _same(self._feeder(second, r, node.name, feed)[1], pdu)), None)
                    why = f"{peers[0]} sends it on another Ethernet PDU ({_pdu_text(pdu)})"
                chan = lambda ch: ch if ch is not None and cid <= 0xFFFF else None     # the channel of the id
                text = lambda ch: f"channel 0x{ch:02X}" if ch is not None else "no channel id"
                nodes = row.get("nodes") or ()     # the merged nodes that receive it
                used = (signals_read(m.signals, only_by=nodes) if nodes else list(m.signals)) if m else []
                clash = lambda r: next((c for c, _n in (
                    layout_conflict(x.message.signals, used_signals(x), m.signals, used, x.bus.name, label)
                    for x in [r] + members.get(id(r), [])) if c), "")
                for r in [] if sent else cands:     # the HPC: one PDU when the header ids are the same
                    r_ch = chan(bus_channel(r.bus.cfg.channel_id))
                    if r_ch != chan(row_ch):        # another header id: the HPC sends the Com a PDU of its own
                        why = why or (f"another CAN bus ({text(r_ch)}; the copy of {row.get('bus', '')} has "
                                      f"{text(chan(row_ch))})")
                        continue
                    if r_ch is not None:            # the same CAN bus: one header id, one PDU
                        bad = clash(r) if m is not None else ""
                        if bad:
                            odd.append(f"{node.name} {msg} on {r.key}: {bad}")
                        g = r
                        break
                    if m is None:           # no channel ids, no old DBC file: the same message and length only
                        ok = r.message.name == msg and r.length == (parse_int(row.get("length")) or 0)
                        if not ok:
                            why = why or f"no DBC file of {row.get('bus', '')} to compare the layouts"
                            continue
                        g = r
                        break
                    bad = clash(r)          # no channel ids: the layout rule
                    if bad:
                        why = why or bad
                        continue
                    g = r
                    break
                if g is None:
                    notes[(node.name, msg)] = f"a PDU of its own, not the one of {cands[0].key}: {why}"
                    continue
                out[(node.name, msg)] = mine[id(g)] = g
                length = m.length if m is not None else (parse_int(row.get("length")) or 0)
                if length > (g.eth_length or g.length):
                    g.eth_length = length
            for g in mine.values():
                if g.eth_length and g.eth_length > g.length:
                    for r in [g] + members.get(id(g), []):
                        r.notes.append(f"Ethernet PDU of {g.eth_length} bytes (Com of {node.name} receives a longer "
                                       f"copy on it): {r.bus.name} gets the first {r.length} (CanIf truncates)")
                        longer.append(f"{node.name}/{r.key} {r.length} of {g.eth_length}")
        plan.com_shared, plan.com_notes = out, notes
        if odd:
            self.warn(f"{len(odd)} Com RX PDU(s) share the gateway's Ethernet PDU of the same CAN bus (one header id: "
                      f"one PDU) although the old DBC file has another signal layout: {', '.join(odd[:4])}"
                      f"{' ...' if len(odd) > 4 else ''}. The software of the merged node reads the bytes of the new "
                      f"bus: align the DBC files.")
        if longer:
            self.warn(f"ETH -> CAN with a longer Ethernet PDU (a Com RX of the ECU with a longer copy shares it): "
                      f"{', '.join(longer[:4])}{' ...' if len(longer) > 4 else ''} bytes. PduR hands it to CanIf, "
                      f"which sends only the first bytes: keep CanIfTxPduTruncation = true (default) and the PduR "
                      f"length handling of the path at UNUSED / IGNORE.")
        return out

    # ------------------------------------------------------------------ zone -> zone check
    def _auto_pair(self, first: dict):
        """An ETH -> CAN route no ECU -> ECU route feeds, of a frame another ECU of the network file sends this ECU
        (its CAN -> ETH route goes to it: network file, signal row, or this route names that ECU as its source), takes
        that PDU: otherwise it comes from the default peer, another PDU with another header id than the one the other
        ECU sends."""
        cfg, plan = self.cfg, self.plan
        paired = {id(c.dst) for c in plan.cross}
        to = collections.defaultdict(set)               # id(CAN -> ETH route) -> ECUs it goes to
        for c in plan.enabled_cross:
            to[id(c.src)].add(c.dst_ecu)
        for _a, s, b in self._signal_sends:
            to[id(s)].add(b)
        senders = []
        for a, pl in first.items():
            fed = {id(cr.dst) for cr in pl.plan.enabled_can_routes}
            senders += [(a, s, to[id(s)] | set(s.peers)) for s in pl.plan.routes
                        if s.direction == CAN_TO_ETH and self._candidate(s, fed)]
        com_tx = {(name, row.get("message")) for name, rows in self._all_com() for row in rows
                  if row.get("direction") == "TX" and row.get("enabled") is not False}
        for b, pl in first.items():
            fed = {id(cr.dst) for cr in pl.plan.enabled_can_routes}
            for r in pl.plan.routes:
                if r.direction != ETH_TO_CAN or id(r) in paired or not self._candidate(r, fed):
                    continue
                mine = r.bus.cfg.messages.get(r.message.name, {}) if isinstance(r.bus.cfg.messages, dict) else {}
                named = mine.get("eth_peer") or ""
                if named and (cfg.ecu(named) is None or (named, r.message.name) in com_tx):
                    continue                            # its source is named: a node outside, or that ECU's Com
                hits = [(a, s) for a, s, dst in senders
                        if a != b and (a == named or (not named and b in dst))
                        and (s.message.can_id, s.message.extended) == (r.message.can_id, r.message.extended)
                        and not pair_problem(s, r)[0]]
                if len(hits) != 1:
                    continue
                a, s = hits[0]
                cr = CrossRoute(f"{a}/{s.key} -> {b}/{r.key}", a, s, b, r, "zone -> zone check")
                over = cfg.routes.get(cr.key, {}) if isinstance(cfg.routes, dict) else {}
                if "enabled" in over and not over["enabled"]:
                    continue
                cr.notes += pair_problem(s, r)[1] + ["zone -> zone check: the PDU the other ECU sends"]
                plan.cross.append(cr)
                was = "nothing" if named else "the default peer"
                self.warn(f"Zone -> zone check: {b}/{r.key} takes the PDU {a} sends it ({a}/{s.key}), not one of "
                          f"{was}: one PDU, the same header id at both ends (fixed).")

    def _com_id(self, second: dict, key: tuple, tx: bool, can_id: int) -> int:
        """Header id of a Com PDU on Ethernet (as gateway/ethcom.py gives it): the topology's, else the one of the
        gateway route of the other end that carries the message, else the CAN id."""
        if key in self.plan.com_ids:
            return self.plan.com_ids[key][0]
        a, b, msg = key
        pl = second.get(b if tx else a)
        for g in pl.plan.enabled_routes if pl is not None else []:
            if g.message.name != msg or g.header_id < 0:
                continue
            if (tx and g.direction == ETH_TO_CAN and g.peers[:1] == [a]) or (
                    not tx and g.direction == CAN_TO_ETH and b in g.peers):
                return g.header_id
        return can_id

    def _verify_zones(self, second: dict):
        """On every link between two ECUs of the network file: the header ids of what one sends and the other takes
        are the same (a receiver with another id of the same CAN id gets the sender's: fixed), one id is one PDU in
        one direction, every PDU sent is taken and every PDU taken is sent."""
        cfg, plan = self.cfg, self.plan
        ecus = {n.name for n in cfg.ecus} | set(getattr(cfg, "peer_com", None) or {})
        signal_only = {(a, s.key, b) for a, s, b in self._signal_sends}     # reported: signal gateway not made
        signal_only -= {(c.src_ecu, c.src.key, c.dst_ecu) for c in plan.enabled_cross}
        tx, rx = collections.defaultdict(list), collections.defaultdict(list)
        for a, pl in second.items():
            for r in pl.plan.enabled_routes:
                if r.fanout_of is not None or r.header_clash or r.header_id < 0:
                    continue
                if r.direction == CAN_TO_ETH:
                    for b in r.peers:
                        if b in ecus and b != a and (a, r.key, b) not in signal_only:
                            tx[(a, b)].append(_End(f"{a}/{r.key}", r.eth_pdu, r.message.can_id, r))
                elif r.peers and r.peers[0] in ecus and r.peers[0] != a:
                    rx[(r.peers[0], a)].append(_End(f"{a}/{r.key}", r.eth_pdu, r.message.can_id, r))
        for name, rows in self._all_com():
            for row in rows:
                cid, msg = parse_int(row.get("can_id")), row.get("message", "")
                peers = [p for p in row.get("peers") or [] if p and p != name]
                if row.get("enabled") is False or cid is None or not msg or not peers:
                    continue
                if row.get("direction") == "TX":
                    for b in peers:
                        if b in ecus:
                            tx[(name, b)].append(_End(f"{name} Com {msg}", f"Com {msg}", cid, (name, b, msg)))
                elif peers[0] in ecus and (name, msg) not in plan.com_shared:
                    rx[(peers[0], name)].append(_End(f"{name} Com {msg}", f"Com {msg}", cid, (peers[0], name, msg)))

        def hid(e, sent):
            return e.ref.header_id if isinstance(e.ref, Route) else self._com_id(second, e.ref, sent, e.can_id)
        fixed, dup, untaken, unsent, n = [], [], [], [], 0
        for a, b in sorted(set(tx) | set(rx)):
            sent, took = tx[(a, b)], rx[(a, b)]
            n += len(sent)
            ids = collections.defaultdict(list)
            for e in sent:
                ids[hid(e, True)].append(e)
            for h, es in ids.items():
                if len({e.pdu for e in es}) > 1:
                    dup.append(f"{a} -> {b} 0x{h:08X}: {', '.join(e.what for e in es)}")
            taken = collections.defaultdict(list)
            for e in took:
                h = hid(e, False)
                if h not in ids:
                    same = [s for s in sent if s.can_id == e.can_id]
                    s = next((x for x in same if x.pdu == e.pdu), next((x for x in same if isinstance(x.ref, Route)
                             and isinstance(e.ref, Route) and x.ref.message.name == e.ref.message.name),
                             same[0] if len(same) == 1 else None))
                    if s is None:
                        unsent.append(f"{e.what} 0x{h:08X} from {a}")
                        continue
                    old, h = h, hid(s, True)
                    note = f"as {a} sends it (zone -> zone check)"
                    if isinstance(e.ref, Route):
                        for x in [e.ref] + [x for x in second[b].plan.routes if x.fanout_of is e.ref]:
                            x.header_id, x.header_note, x.locked = h, note, False
                    else:
                        plan.com_ids[e.ref] = (h, note)
                    fixed.append(f"{e.what} 0x{old:08X} -> 0x{h:08X} ({s.what})")
                taken[h].append(e)
            for h, es in taken.items():
                if len({e.pdu for e in es}) > 1:
                    dup.append(f"{a} -> {b} 0x{h:08X} at {b}: {', '.join(e.what for e in es)}")
            untaken += [f"{e.what} 0x{h:08X} to {b}" for h, es in ids.items() if h not in taken for e in es]
        show = lambda items: f"{', '.join(items[:6])}{' ...' if len(items) > 6 else ''}"
        if fixed:
            self.warn(f"Zone -> zone check: {len(fixed)} receiver(s) had another header id than the sender: they get "
                      f"the sender's (fixed): {show(fixed)}.")
        if dup:
            self.err(f"Zone -> zone check: {len(dup)} header id(s) used by two PDUs in one direction between two "
                     f"ECUs: {show(dup)}. {CLASH_HELP}")
        if unsent:
            self.warn(f"Zone -> zone check: {len(unsent)} PDU(s) an ECU takes but the other ECU does not send: "
                      f"{show(unsent)}. Check the routing table / the source of the message in the network file.")
        if untaken:
            self.warn(f"Zone -> zone check: {len(untaken)} PDU(s) an ECU sends that the other ECU does not take (no "
                      f"ETH -> CAN, no Com RX with that header id): {show(untaken)}.")
        if n and not (fixed or dup or unsent or untaken):
            self.info(f"Zone -> zone check: {n} PDU(s) between the ECUs of the network file: header ids match, no id "
                      f"twice in one direction, every PDU sent is taken.")

    def _check_ids(self, second: dict):
        """Invariant R-HID-10 (header_id.id_problems) on the ids the rule gives: what an ECU sends (CAN -> ETH, Com
        TX) and what a node outside the network file (the HPC) sends it (ETH -> CAN, Com RX) carries the CAN id of
        its message in the 2 low bytes. A receiver of another ECU takes the sender's id (zone -> zone check). Ids set
        by the user or kept from the lock / previous file are not checked."""
        cfg, entries = self.cfg, []
        pinned = ("set by user", "kept (lock file)", "kept from the previous file")
        for ecu, pl in second.items():
            for r in pl.plan.enabled_routes:
                if r.header_id < 0 or r.header_clash or r.fanout_of is not None:
                    continue
                if r.direction == ETH_TO_CAN and (not r.peers or cfg.ecu(r.peers[0]) is not None):
                    continue                        # from another ECU of the network file: the sender's id
                entries.append((f"{ecu}/{r.key}", r.header_id, r.message.can_id, r.header_note in pinned))
        for name, rows in self._all_com():
            for row in rows:
                cid, msg = parse_int(row.get("can_id")), row.get("message", "")
                peers = [p for p in row.get("peers") or [] if p and p != name]
                if row.get("enabled") is False or cid is None or not msg or not peers:
                    continue
                if row.get("direction") == "TX":
                    keys = [(name, p, msg) for p in peers]
                elif cfg.ecu(peers[0]) is None:
                    keys = [(peers[0], name, msg)]
                else:
                    continue
                for k in keys:
                    if k in self.plan.com_ids:
                        entries.append((f"{k[0]} -> {k[1]} Com {msg}", self.plan.com_ids[k][0], cid, False))
        bad = id_problems(entries)
        if bad:
            self.err(f"Header id check (R-HID-10): {len(bad)} header id(s) do not carry the CAN id of their message "
                     f"in the 2 low bytes: {', '.join(bad[:6])}{' ...' if len(bad) > 6 else ''}.")

    # ------------------------------------------------------------------ contract
    def _build_links(self, second: dict):
        cfg, plan = self.cfg, self.plan
        cross_dst = {(c.src_ecu, c.src.key, c.dst_ecu): c for c in plan.enabled_cross}
        com = collections.defaultdict(str)          # the Com RX on a gateway route's Ethernet PDU: one PDU for both
        for (ecu, msg), g in plan.com_shared.items():
            row = next((x for x in getattr(cfg.ecu(ecu), "com", None) or []
                        if x.get("direction") == "RX" and x.get("message") == msg), {})
            com[id(g)] += f" + Com RX ({row.get('bus', '')})/{msg}"
        for node in cfg.ecus:
            pl = second[node.name]
            for r in pl.plan.enabled_routes:
                sides = pl.plan.sides
                if r.direction == CAN_TO_ETH:
                    sps = [(p, sides.get((CAN_TO_ETH, p))) for p in r.peers]
                    sps = [(p, sp) for p, sp in sps if sp is not None]
                    if not sps:
                        continue
                    link = EthLink(f"{node.name}/{r.key}", node.name, r.bus.name, r.message.name, r.message.id_text,
                                   r.length, r.eth_pdu, r.header_id, r.header_note,
                                   f"{node.ip}:{sps[0][1].local_port}")
                    for p, sp in sps:
                        other = cfg.node(p)
                        c = cross_dst.get((node.name, r.key, p))
                        link.receivers.append((p, f"{sp.remote_ip or (other.ip if other else '?')}:{sp.remote_port}",
                                               f"{c.dst.bus.name}/{c.dst.message.name}{com[id(c.dst)]}" if c else ""))
                    plan.links.append(link)
                else:
                    src = r.peers[0] if r.peers else ""
                    sp = sides.get((ETH_TO_CAN, src))
                    if sp is None or cfg.ecu(src) is not None:
                        continue
                    other = cfg.node(src)
                    link = EthLink(f"{src}->{node.name}/{r.key}", src, "", r.message.name, r.message.id_text,
                                   r.eth_length or r.length, r.eth_pdu, r.header_id, r.header_note,
                                   f"{sp.remote_ip or (other.ip if other else '?')}:{sp.remote_port}")
                    link.receivers.append((node.name, f"{node.ip}:{sp.local_port}",
                                           f"{r.bus.name}/{r.message.name}{com[id(r)]}"))
                    plan.links.append(link)


def com_sides(cfg: TopologyConfig, node) -> set:
    """(direction, peer) of the Com PDUs on Ethernet of ECU *node* (EcuNode.com): what it sends goes out like a
    CAN -> ETH route, what it receives comes in like an ETH -> CAN route."""
    out = set()
    for row in getattr(node, "com", None) or []:
        if not row.get("enabled", True):
            continue
        d = CAN_TO_ETH if row.get("direction") == "TX" else ETH_TO_CAN
        for p in row.get("peers") or []:
            if p != node.name and cfg.node(p) is not None:
                out.add((d, sanitize(p)))
    hpc = getattr(cfg, "default_peer", "")
    if getattr(node, "lin", None) and hpc and cfg.node(hpc) is not None:     # LIN frames to / from the HPC
        from .. import lineth
        for d in lineth.directions(cfg, node.name):
            out.add((CAN_TO_ETH if d == lineth.TX else ETH_TO_CAN, sanitize(hpc)))
    return out


def make_topology_plan(cfg: TopologyConfig, bases: dict | None = None, dbc_cache: dict | None = None) -> TopologyPlan:
    return TopologyPlanner(cfg, bases, dbc_cache).run()


__all__ = ["CrossRoute", "EthLink", "TopologyPlan", "TopologyPlanner", "make_topology_plan"]


def _same(a, b) -> bool:
    """One PDU: the same route, or the same Com TX (sender, receiver, message)."""
    return a is not None and (a is b or (isinstance(a, tuple) and a == b))


def _pdu_text(pdu) -> str:
    if isinstance(pdu, tuple):
        return f"Com TX {pdu[2]}"
    return f"{pdu.bus.name}/{pdu.message.name}" if pdu is not None else "-"
