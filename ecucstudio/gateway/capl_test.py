"""CANoe test module (CAPL) that checks every route of one gateway ECU on the bench.

CANoe plays the rest of the network: the Ethernet nodes (central computer, other zonal ECUs) and the senders on the
ECU's CAN buses. One test case per route, each with its own data pattern so a frame taken from the wrong route fails:

    CAN -> ETH   a CAN frame on the source bus      -> the Ethernet PDU (header id, length, data) at every receiver
    ETH -> CAN   a UDP datagram from the source node -> the CAN frame on every destination bus (1:N)
    CAN -> CAN   a CAN frame on the source bus      -> the same bytes on every destination bus
    signal       two values of the source signal    -> the same values in the destination signal (Com, cyclic)
    negative     unknown header id / unknown sender IP / CAN message without route -> nothing comes out

Ethernet is sent and received as raw frames (CAPL ethernetPacket): VLAN tag and IEEE 802.1CB R-TAG (a sequence number
per node CANoe plays) are written and read by the test itself, CANoe's TCP/IP stack is not used. The ECU uses static
ARP: CANoe sends with the MAC address of the node it plays and takes every UDP frame of the ECU's IP address.
Each answer is timed: above the latency limit of its route kind the test case fails. A route on a CAN bus without a
CANoe network of that name is not run; it is listed in the test case "not tested" (connect the bus, run again).
"""
from __future__ import annotations

import datetime
import ipaddress
import os
import re
from dataclasses import dataclass, field

from .planner import CAN_TO_ETH, ETH_TO_CAN, Plan

HEADER_LEN = 8
TIMEOUT_MS = 300                # longest wait for the answer of the gateway (CAN -> ETH, ETH -> CAN, CAN -> CAN)
GAP_MS = 20                     # pause between two test cases
# latency limits (ms) from the stimulus CANoe sends to the last answer: one gateway hop with main functions of a few
# ms; Ethernet reception is polled (EthIf main function) and the CAN frame may wait for the bus
LAT_CAN_ETH = 5                 # + the PDU collection timeout when the PDU is collected
LAT_ETH_CAN = 10
LAT_CAN_CAN = 5
LAT_SIGNAL = 10                 # + the cycle time of the destination message (Com sends it in its cycle)
MAX_SKIP = 200                  # routes listed as not tested
UNROUTED_PER_BUS = 2            # CAN messages without route sent per bus (negative test)


@dataclass
class _Node:
    name: str
    ip: str
    mac: str


@dataclass
class _Sock:
    ip: str
    port: int
    label: str                  # "<node>" / "<node> (receive)" / "<node> (send)"
    node: int = 0               # index in TestModule.nodes


@dataclass
class _Case:
    name: str                   # testcase function
    code: str
    mask: int                   # CAN buses it needs (bit = bus index)
    what: str


@dataclass
class TestModule:
    ecu: str
    ecu_ip: str
    ecu_mac: str = ""
    vlan: int | None = None
    fake_ip: str = ""           # sender address no socket connection of the ECU accepts (negative test)
    buses: list[str] = field(default_factory=list)
    nodes: list[_Node] = field(default_factory=list)
    socks: list[_Sock] = field(default_factory=list)
    groups: list[tuple[str, str, list[_Case]]] = field(default_factory=list)   # (title, description, cases)
    problems: list[str] = field(default_factory=list)
    counts: dict = field(default_factory=dict)

    def node(self, name: str, ip: str, mac: str) -> int:
        for i, n in enumerate(self.nodes):
            if n.ip == ip:
                return i
        self.nodes.append(_Node(name, ip, mac))
        if not mac:
            self.problems.append(f"MAC address of {name} unknown (Ethernet node table): set gNodeMac")
        return len(self.nodes) - 1

    def sock(self, ip: str, port: int, label: str, node: int = 0) -> int:
        for i, s in enumerate(self.socks):
            if (s.ip, s.port) == (ip, port):
                return i
        self.socks.append(_Sock(ip, port, label, node))
        return len(self.socks) - 1


def _q(text: str) -> str:
    return '"' + str(text).replace("\\", "/").replace('"', "'") + '"'


def _ident(text: str) -> str:
    return re.sub(r"\W", "_", text)


def _ip_num(ip: str) -> int:
    try:
        return int(ipaddress.IPv4Address((ip or "").strip()))
    except ValueError:
        return 0


def _mac_text(mac: str) -> str:
    """'00-11-22-33-44-55' / '001122334455' -> '00:11:22:33:44:55' ('' when not a MAC address)."""
    digits = re.sub(r"[^0-9A-Fa-f]", "", mac or "")
    if len(digits) != 12:
        return ""
    return ":".join(digits[i:i + 2] for i in range(0, 12, 2)).upper()


def _fake_ip(ecu_ip: str, taken: set) -> str:
    n = _ip_num(ecu_ip)
    if not n:
        return ""
    for last in (250, 251, 252, 253, 249, 248):
        ip = str(ipaddress.IPv4Address((n & ~0xFF) | last))
        if ip not in taken:
            return ip
    return ""


def _sig_values(n: int) -> tuple[int, int]:
    """Two different raw values of an n-bit signal (n <= 32)."""
    if n == 1:
        return 1, 0
    mask = (1 << n) - 1
    return (0x55555555 & mask) or 1, (0x2AAAAAAA & mask) or 2


def macs_of(tcfg, table=None) -> dict:
    """{node name: MAC address} of the Ethernet nodes of a topology: the network file, else the Ethernet node table."""
    from . import nodes as node_table
    table = node_table.load() if table is None else table
    out = {}
    for n in list(getattr(tcfg, "ecus", [])) + list(getattr(tcfg, "peers", [])):
        known = node_table.find(table, n.name)
        out[n.name] = (n.mac or (known.mac if known else "")).strip()
    return out


def build(plan: Plan, macs: dict | None = None) -> TestModule:
    """Test cases of the enabled routes of *plan*; *macs*: {Ethernet node: MAC address}."""
    macs = {k: _mac_text(v) for k, v in (macs or {}).items()}
    tm = TestModule(plan.ecu_name, plan.ecu_ip or "", macs.get(plan.ecu_name, ""), plan.eth_vlan)
    one = plan.cfg is None or plan.cfg.ethernet.one_socket
    col = plan.cfg.ethernet.collection if plan.cfg is not None else None
    collect_ms = int(col.timeout_ms) if col is not None and col.enabled else 0
    rx_label = lambda p: p if one else f"{p} (receive)"
    tx_label = lambda p: p if one else f"{p} (send)"
    if not _ip_num(tm.ecu_ip):
        tm.problems.append(f"IP address of {plan.ecu_name} unknown: set kEcuIp")
    if not tm.ecu_mac:
        tm.problems.append(f"MAC address of {plan.ecu_name} unknown (Ethernet node table): set kEcuMac")
    bus_ix = {}

    def bus(bp) -> int:
        if bp.name not in bus_ix:
            bus_ix[bp.name] = len(tm.buses)
            tm.buses.append(bp.name)
        return bus_ix[bp.name]

    def side(direction, peer):
        sp = plan.sides.get((direction, peer))
        if sp is None or not _ip_num(sp.remote_ip) or sp.remote_port is None:
            tm.problems.append(f"{direction} {peer}: address unknown, its routes are not tested")
            return None
        return sp

    def node(peer, sp) -> int:
        return tm.node(peer, sp.remote_ip, macs.get(peer, ""))

    def frame(r) -> str:
        m = r.message
        return f"{bus(r.bus)}, 0x{m.can_id:X}, {int(m.extended)}, {int(m.fd or r.length > 8)}, {r.length}"

    def case(name, title, call, mask, what) -> _Case:
        return _Case(name, f"""testcase {name}()
{{
  TestCaseTitle("{title}", {_q(what)});
  {call}
}}""", mask, what)
    n = 0
    # ---------------------------------------------------------------- CAN -> ETH
    cases = []
    for r in plan.enabled_routes:
        if r.direction != CAN_TO_ETH or r.header_id < 0:
            continue
        mask, names = 0, []
        for p in r.peers:
            sp = side(CAN_TO_ETH, p)
            if sp is not None:
                mask |= 1 << tm.sock(sp.remote_ip, sp.remote_port, rx_label(p), node(p, sp))
                names.append(p)
        if not mask:
            continue
        n += 1
        lat = LAT_CAN_ETH + (collect_ms if r.eth_send == "collect" else 0)
        what = f"{r.bus.name}/{r.message.name} {r.message.id_text} -> {', '.join(names)} (0x{r.header_id:08X})"
        cases.append(case(f"TC{n:03d}_CanToEth_{_ident(r.bus.name)}_{_ident(r.message.name)}", f"{n:03d}",
                          f"CheckCanToEth({n}, {frame(r)}, 0x{r.header_id:08X}, 0x{mask:X}, {lat}, {_q(what)});",
                          1 << bus(r.bus), what))
    if cases:
        tm.groups.append(("CAN -> Ethernet", "a frame on the CAN bus reaches every Ethernet receiver", cases))
    tm.counts["CAN -> ETH"] = len(cases)
    # ---------------------------------------------------------------- ETH -> CAN (1:N: every bus of the PDU)
    members = {}
    for r in plan.enabled_routes:
        if r.direction == ETH_TO_CAN and r.fanout_of is not None:
            members.setdefault(id(r.fanout_of), []).append(r)
    cases, first = [], None
    for r in plan.enabled_routes:
        if r.direction != ETH_TO_CAN or r.fanout_of is not None or r.header_id < 0 or not r.peers:
            continue
        sp = side(ETH_TO_CAN, r.peers[0])
        if sp is None or sp.local_port is None:
            continue
        k = tm.sock(sp.remote_ip, sp.remote_port, tx_label(r.peers[0]), node(r.peers[0], sp))
        targets = [r] + members.get(id(r), [])
        n += 1
        what = (f"{r.peers[0]} 0x{r.header_id:08X} -> " +
                ", ".join(f"{t.bus.name}/{t.message.name} {t.message.id_text}" for t in targets))
        exp = "".join(f"\n  ExpCan({bus(t.bus)}, 0x{t.message.can_id:X}, {int(t.message.extended)}, {t.length});"
                      for t in targets)
        mask = sum({1 << bus(t.bus) for t in targets})
        length = r.eth_length or r.length
        if first is None:
            first = (k, sp.local_port, r.header_id, length, mask, r.peers[0])
        cases.append(case(f"TC{n:03d}_EthToCan_{_ident(r.bus.name)}_{_ident(r.message.name)}", f"{n:03d}",
                          f"ExpClear();{exp}\n  CheckEthToCan({n}, {k}, {sp.local_port}, 0x{r.header_id:08X}, "
                          f"{length}, {LAT_ETH_CAN}, {_q(what)});", mask, what))
    if cases:
        tm.groups.append(("Ethernet -> CAN", "a PDU from the Ethernet node comes out on every CAN bus of it", cases))
    tm.counts["ETH -> CAN"] = len(cases)
    # ---------------------------------------------------------------- CAN -> CAN (message)
    by_src = {}
    for cr in plan.enabled_can_routes:
        by_src.setdefault(id(cr.src), []).append(cr)
    cases = []
    for crs in by_src.values():
        src = crs[0].src
        n += 1
        what = (f"{src.bus.name}/{src.message.name} {src.message.id_text} -> " +
                ", ".join(f"{c.dst.bus.name}/{c.dst.message.name} {c.dst.message.id_text}" for c in crs))
        exp = "".join(f"\n  ExpCan({bus(c.dst.bus)}, 0x{c.dst.message.can_id:X}, {int(c.dst.message.extended)}, "
                      f"{c.dst.length});" for c in crs)
        mask = sum({1 << bus(c.dst.bus) for c in crs} | {1 << bus(src.bus)})
        cases.append(case(f"TC{n:03d}_CanToCan_{_ident(src.bus.name)}_{_ident(src.message.name)}", f"{n:03d}",
                          f"ExpClear();{exp}\n  CheckCanToCan({n}, {frame(src)}, {LAT_CAN_CAN}, {_q(what)});",
                          mask, what))
    if cases:
        tm.groups.append(("CAN -> CAN (message)", "the bytes of the frame are sent unchanged on the other bus",
                          cases))
    tm.counts["CAN -> CAN"] = len(cases)
    # ---------------------------------------------------------------- signal routes (Com signal gateway)
    cases = []
    for sr in plan.enabled_signal_routes:
        s, d = sr.src_signal, sr.dst_signal
        if s.length > 32 or d.length > 32:
            tm.problems.append(f"{sr.key}: signal longer than 32 bit, not tested")
            continue
        n += 1
        v1, v2 = _sig_values(min(s.length, d.length))
        cycle = sr.dst.message.cycle_ms or 100
        wait = max(3 * cycle, TIMEOUT_MS) + 200
        what = (f"{sr.src.bus.name}/{sr.src.message.name}.{s.name} -> {sr.dst.bus.name}/{sr.dst.message.name}."
                f"{d.name}")
        mask = (1 << bus(sr.src.bus)) | (1 << bus(sr.dst.bus))
        cases.append(case(f"TC{n:03d}_Signal_{_ident(sr.src.message.name)}_{_ident(s.name)}", f"{n:03d}",
                          f"""CheckSignal({frame(sr.src)}, {s.start}, {s.length}, {int(s.little_endian)},
              {bus(sr.dst.bus)}, 0x{sr.dst.message.can_id:X}, {int(sr.dst.message.extended)}, {d.start}, {d.length},
              {int(d.little_endian)}, 0x{v1:X}, 0x{v2:X}, {wait}, {cycle + LAT_SIGNAL}, {_q(what)});""", mask, what))
    if cases:
        tm.groups.append(("CAN -> CAN (signal)", "the value of the source signal appears in the destination signal",
                          cases))
    tm.counts["signal"] = len(cases)
    # ---------------------------------------------------------------- negative tests: nothing must come out
    cases = []
    tm.fake_ip = _fake_ip(tm.ecu_ip, {x.ip for x in tm.nodes} | {tm.ecu_ip})
    if first is not None:
        k, port, hid, length, mask, peer = first
        used = {r.header_id for r in plan.enabled_routes if r.direction == ETH_TO_CAN}
        bad = next(h for h in range(0x00FFFFFE, 0, -1) if h not in used)
        n += 1
        what = f"{peer} 0x{bad:08X} (no route has this header id) -> no CAN frame"
        cases.append(case(f"TC{n:03d}_Neg_UnknownHeaderId", f"{n:03d}",
                          f"CheckNoCan({n}, {k}, 0, {port}, 0x{bad:08X}, 8, {_q(what)});", mask, what))
        if tm.fake_ip:
            n += 1
            what = f"0x{hid:08X} from {tm.fake_ip} (not a node of the network) -> no CAN frame"
            cases.append(case(f"TC{n:03d}_Neg_UnknownSender", f"{n:03d}",
                              f"CheckNoCan({n}, {k}, 1, {port}, 0x{hid:08X}, {length}, {_q(what)});", mask, what))
    if tm.socks:
        per_bus = {}
        for r in plan.routes:
            if r.direction != CAN_TO_ETH or r.enabled or r.can_problem or per_bus.get(r.bus.name, 0) >= \
                    UNROUTED_PER_BUS:
                continue
            per_bus[r.bus.name] = per_bus.get(r.bus.name, 0) + 1
            n += 1
            what = f"{r.bus.name}/{r.message.name} {r.message.id_text} (no route to Ethernet) -> not on Ethernet"
            cases.append(case(f"TC{n:03d}_Neg_NotRouted_{_ident(r.bus.name)}_{_ident(r.message.name)}", f"{n:03d}",
                              f"CheckNoEth({n}, {frame(r)}, {_q(what)});", 1 << bus(r.bus), what))
    if cases:
        tm.groups.append(("Negative", "what the gateway must not route does not come out", cases))
    tm.counts["negative"] = len(cases)
    if len(tm.buses) > 31:
        tm.problems.append("more than 31 CAN buses: the test module handles 31")
    return tm


# ---------------------------------------------------------------------------- CAPL text
_SEP = "// " + "=" * 108
_HELPERS = r"""
// ---------------------------------------------------------------------------- bytes
void Put16(byte d[], int off, dword v)
{
  d[off] = (v >> 8) & 0xFF;
  d[off + 1] = v & 0xFF;
}

void Put32(byte d[], int off, dword v)
{
  Put16(d, off, (v >> 16) & 0xFFFF);
  Put16(d, off + 2, v & 0xFFFF);
}

dword Get16(byte d[], int off)
{
  return ((dword)d[off] << 8) | d[off + 1];
}

dword Get32(byte d[], int off)
{
  return (Get16(d, off) << 16) | Get16(d, off + 2);
}

dword SumBytes(byte d[], int off, int len, dword sum)
{
  int i;
  for (i = 0; i + 1 < len; i = i + 2)
    sum = sum + Get16(d, off + i);
  if (len % 2 == 1)
    sum = sum + ((dword)d[off + len - 1] << 8);
  return sum;
}

dword Fold(dword sum)
{
  while ((sum >> 16) != 0)
    sum = (sum & 0xFFFF) + (sum >> 16);
  return (~sum) & 0xFFFF;
}

// ---------------------------------------------------------------------------- data pattern / signals
void Fill(int tc, int len)
{
  int j;
  for (j = 0; j < 64; j++)
    gData[j] = 0;
  for (j = 0; j < len; j++)
    gData[j] = (tc * 37 + j * 11 + 0x5A) & 0xFF;
}

void BitPos(int start, int len, int intel, int pos[])
{
  int i, p;
  int tmp[64];
  if (intel)
  {
    for (i = 0; i < len; i++)
      pos[i] = start + i;
    return;
  }
  p = start;                                   // Motorola: start = MSB, sawtooth bit numbering
  for (i = 0; i < len; i++)
  {
    tmp[i] = p;
    if (p % 8 == 0)
      p = p + 15;
    else
      p = p - 1;
  }
  for (i = 0; i < len; i++)
    pos[i] = tmp[len - 1 - i];
}

void SetBits(byte d[], int start, int len, int intel, dword v)
{
  int i, p;
  int pos[64];
  BitPos(start, len, intel, pos);
  for (i = 0; i < len; i++)
  {
    p = pos[i];
    if (p < 0 || p >= 512)
      continue;
    if ((v >> i) & 1)
      d[p / 8] = d[p / 8] | (1 << (p % 8));
    else
      d[p / 8] = d[p / 8] & ~(1 << (p % 8));
  }
}

dword GetBits(byte d[], int start, int len, int intel)
{
  int i, p;
  int pos[64];
  dword v;
  v = 0;
  BitPos(start, len, intel, pos);
  for (i = 0; i < len; i++)
  {
    p = pos[i];
    if (p >= 0 && p < 512 && ((d[p / 8] >> (p % 8)) & 1))
      v = v | ((dword)1 << i);
  }
  return v;
}

byte LenToDlc(int len)
{
  if (len <= 8) return len;
  if (len <= 12) return 9;
  if (len <= 16) return 10;
  if (len <= 20) return 11;
  if (len <= 24) return 12;
  if (len <= 32) return 13;
  if (len <= 48) return 14;
  return 15;
}

// ---------------------------------------------------------------------------- expectations
void ExpClear()
{
  gExpN = 0;
  gExpSig = 0;
  gEthWait = 0;
  gEthGot = 0;
  gEthMask = 0;
  gNegCan = 0;
  gNegEth = 0;
  gSeen[0] = 0;
  gLeak[0] = 0;
  gTLast = 0;
}

void ExpCan(int bus, dword id, int ext, int len)
{
  if (gExpN >= kMaxExp)
    return;
  gExpBus[gExpN] = bus;
  gExpId[gExpN] = id;
  gExpExt[gExpN] = ext;
  gExpLen[gExpN] = len;
  gExpGot[gExpN] = 0;
  gExpN++;
}

void ExpReset()
{
  int i;
  for (i = 0; i < gExpN; i++)
    gExpGot[i] = 0;
  gEthGot = 0;
  gSeen[0] = 0;
  gTLast = 0;
}

void AddLeak(char text[])
{
  if (strlen(gLeak) + strlen(text) + 2 < elcount(gLeak))
  {
    strncat(gLeak, text, elcount(gLeak));
    strncat(gLeak, "; ", elcount(gLeak));
  }
}

int BusesOk(dword mask)
{
  int i;
  for (i = 0; i < kBuses; i++)
    if (((mask >> i) & 1) && gBusCtx[i] == 0)
      return 0;
  return 1;
}

void Skip(char what[])
{
  if (gSkipN < kMaxSkip)
    strncpy(gSkip[gSkipN], what, 160);
  gSkipN++;
}

// ---------------------------------------------------------------------------- stimulus
void SendCan(int bus, dword id, int ext, int fd, int len)
{
  message * m;
  int j;
  if (ext)
    m.id = mkExtId(id);
  else
    m.id = id;
  if (fd)
  {
    m.FDF = 1;
    m.BRS = 1;
  }
  m.dlc = LenToDlc(len);
  for (j = 0; j < len; j++)
    m.byte(j) = gData[j];
  SetBusContext(gBusCtx[bus]);
  gT0 = timeNow();
  output(m);
}

// One UDP datagram (SoAd PDU header + the data pattern) from node socket k to the ECU, as a raw Ethernet frame:
// [VLAN tag][R-TAG: 0xF1C1, reserved, sequence number of the node][IPv4][UDP][header id][length][data]
void SendEth(int k, int fake, dword ecuPort, dword hid, int len)
{
  ethernetPacket pkt;
  int n, i, ip, udp, nd;
  dword etype, src, sum, ulen;
  nd = gSockNode[k];
  src = gNodeIp[nd];
  if (fake)
    src = kFakeIp;
  n = 0;
  if (kVlanId >= 0)
  {
    etype = 0x8100;
    Put16(gTx, 0, ((kVlanPcp & 7) << 13) | (kVlanId & 0xFFF));
    if (kRTag)
      Put16(gTx, 2, 0xF1C1);
    else
      Put16(gTx, 2, 0x0800);
    n = 4;
  }
  else if (kRTag)
    etype = 0xF1C1;
  else
    etype = 0x0800;
  if (kRTag)
  {
    Put16(gTx, n, 0);
    Put16(gTx, n + 2, gSeq[nd]);
    Put16(gTx, n + 4, 0x0800);
    gSeq[nd] = (gSeq[nd] + 1) & 0xFFFF;
    n = n + 6;
  }
  ip = n;
  ulen = 8 + 8 + len;
  gTx[ip] = 0x45;
  gTx[ip + 1] = 0;
  Put16(gTx, ip + 2, 20 + ulen);
  Put16(gTx, ip + 4, gIpId);
  gIpId = (gIpId + 1) & 0xFFFF;
  Put16(gTx, ip + 6, 0);
  gTx[ip + 8] = 64;
  gTx[ip + 9] = 17;
  Put16(gTx, ip + 10, 0);
  Put32(gTx, ip + 12, src);
  Put32(gTx, ip + 16, kEcuIp);
  Put16(gTx, ip + 10, Fold(SumBytes(gTx, ip, 20, 0)));
  udp = ip + 20;
  Put16(gTx, udp, gSockPort[k]);
  Put16(gTx, udp + 2, ecuPort);
  Put16(gTx, udp + 4, ulen);
  Put16(gTx, udp + 6, 0);
  Put32(gTx, udp + 8, hid);
  Put32(gTx, udp + 12, len);
  for (i = 0; i < len; i++)
    gTx[udp + 16 + i] = gData[i];
  sum = SumBytes(gTx, ip + 12, 8, 17 + ulen);           // pseudo header: addresses, protocol, UDP length
  sum = Fold(SumBytes(gTx, udp, ulen, sum));
  if (sum == 0)
    sum = 0xFFFF;
  Put16(gTx, udp + 6, sum);
  n = udp + ulen;
  while (n < 46)                                        // shortest Ethernet payload
  {
    gTx[n] = 0;
    n = n + 1;
  }
  pkt.msgChannel = kEthChannel;
  pkt.source = EthGetMacAddressAsNumber(gNodeMac[nd]);
  pkt.destination = EthGetMacAddressAsNumber(kEcuMac);
  pkt.type = etype;
  pkt.Length = n;
  for (i = 0; i < n; i++)
    pkt.Byte(i) = gTx[i];
  if (gEthCtx != 0)
    SetBusContext(gEthCtx);
  gEthUsed = 1;
  gT0 = timeNow();
  output(pkt);
}

// ---------------------------------------------------------------------------- answers on CAN
on message *
{
  int i, j, bus, len, bad, pick;
  byte d[64];
  dword v;
  char one[80];
  if (this.dir != RX || (gExpN == 0 && !gNegCan))
    return;
  bus = -1;
  for (i = 0; i < kBuses; i++)
    if (gBusCtx[i] != 0 && gBusCtx[i] == GetBusContext())
      bus = i;
  len = this.DataLength;
  for (j = 0; j < 64; j++)
    d[j] = 0;
  for (j = 0; j < len && j < 64; j++)
    d[j] = this.byte(j);
  if (gNegCan)                                  // negative test: the data pattern must not come out
  {
    bad = (len < gNegLen);
    for (j = 0; j < gNegLen && !bad; j++)
      if (d[j] != gData[j])
        bad = 1;
    if (!bad)
    {
      if (bus >= 0)
        snprintf(one, elcount(one), "%s 0x%X", gBusName[bus], valOfId(this.id));
      else
        snprintf(one, elcount(one), "channel %d 0x%X", this.can, valOfId(this.id));
      AddLeak(one);
    }
    return;
  }
  if (bus < 0)
    return;
  for (i = 0; i < gExpN; i++)                   // this bus already answered an expectation of this id
    if (gExpGot[i] && gExpBus[i] == bus && gExpId[i] == valOfId(this.id))
      return;
  pick = -1;
  for (i = 0; i < gExpN && pick < 0; i++)
    if (!gExpGot[i] && gExpId[i] == valOfId(this.id) && gExpExt[i] == (isExtId(this.id) != 0) && gExpBus[i] == bus)
      pick = i;
  if (pick < 0)
    return;
  if (gExpSig)
  {
    v = GetBits(d, gSigStart, gSigLen, gSigIntel);
    if (v != gSigVal)
    {
      snprintf(gSeen, elcount(gSeen), "%s 0x%X: signal value 0x%X (wanted 0x%X)", gBusName[bus], gExpId[pick], v,
               gSigVal);
      return;
    }
  }
  else
  {
    if (len < gExpLen[pick])                    // CAN FD: longer frames are padded, only the PDU bytes count
    {
      snprintf(gSeen, elcount(gSeen), "%s 0x%X: length %d (wanted %d)", gBusName[bus], gExpId[pick], len,
               gExpLen[pick]);
      return;
    }
    for (j = 0; j < gExpLen[pick]; j++)
      if (d[j] != gData[j])
      {
        snprintf(gSeen, elcount(gSeen), "%s 0x%X: byte %d is 0x%02X (wanted 0x%02X)", gBusName[bus], gExpId[pick],
                 j, d[j], gData[j]);
        return;
      }
  }
  gExpGot[pick] = 1;
  gTLast = timeNow();
  for (i = 0; i < gExpN; i++)
    if (!gExpGot[i])
      return;
  TestSupplyTextEvent("CAN_DONE");
}

// ---------------------------------------------------------------------------- answers on Ethernet (raw frames)
int SockOf(dword ip, dword port)
{
  int k;
  for (k = 0; k < kSocks; k++)
    if (gNodeIp[gSockNode[k]] == ip && gSockPort[k] == port)
      return k;
  return -1;
}

on ethernetPacket *
{
  int n, i, off, step, vlan, rtag, k;
  dword et, vid, src, dst, port, ulen;
  n = this.Length;
  if (n > 1600)
    n = 1600;
  for (i = 0; i < n; i++)
    gFrm[i] = this.Byte(i);
  et = this.type;
  off = 0;
  vlan = 0;
  rtag = 0;
  vid = 0;
  for (step = 0; step < 4; step++)              // VLAN tag(s) and R-TAG, when CANoe left them in the data
  {
    if ((et == 0x8100 || et == 0x88A8) && off + 4 <= n)
    {
      vid = Get16(gFrm, off) & 0xFFF;
      vlan = 1;
      et = Get16(gFrm, off + 2);
      off = off + 4;
    }
    else if (et == 0xF1C1 && off + 6 <= n)
    {
      rtag = 1;
      et = Get16(gFrm, off + 4);
      off = off + 6;
    }
  }
  if (et != 0x0800 || off + 28 > n || gFrm[off + 9] != 17)
    return;                                     // not IPv4 / UDP
  src = Get32(gFrm, off + 12);
  if (src != kEcuIp)
    return;
  dst = Get32(gFrm, off + 16);
  off = off + (gFrm[off] & 0x0F) * 4;
  if (off + 8 > n)
    return;
  port = Get16(gFrm, off + 2);
  ulen = Get16(gFrm, off + 4);
  if (ulen < 8 || off + ulen > n)
    return;
  gEthN++;
  if (!rtag)
    gEthNoRtag++;
  if (kVlanId >= 0 && !vlan)
    gEthNoVlan++;
  if (kVlanId >= 0 && vlan && vid != kVlanId)
    gEthBadVlan++;
  k = SockOf(dst, port);
  ParseDatagram(k, gFrm, off + 8, ulen - 8);
}

void ParseDatagram(int k, byte buf[], dword start, dword size)
{
  dword off, end, hid, len, j, bad;
  char one[120];
  off = start;
  end = start + size;
  while (off + 8 <= end)
  {
    hid = Get32(buf, off);
    len = Get32(buf, off + 4);
    if (off + 8 + len > end)
      return;
    if (gNegEth && len >= gNegLen)            // negative test: the data pattern must not come out
    {
      bad = 0;
      for (j = 0; j < gNegLen && !bad; j++)
        if (buf[off + 8 + j] != gData[j])
          bad = 1;
      if (!bad)
      {
        if (k >= 0)
          snprintf(one, elcount(one), "header 0x%08X to %s", hid, gSockLabel[k]);
        else
          snprintf(one, elcount(one), "header 0x%08X", hid);
        AddLeak(one);
      }
    }
    if (gEthWait && k >= 0 && hid == gEthHid)
    {
      bad = 0xFFFF;
      if (len != gEthLen)
        bad = 0xFFFE;
      for (j = 0; j < len && bad == 0xFFFF; j++)
        if (buf[off + 8 + j] != gData[j])
          bad = j;
      if (bad == 0xFFFF)
      {
        if (((gEthGot >> k) & 1) == 0)
          gTLast = timeNow();
        gEthGot = gEthGot | ((dword)1 << k);
      }
      else if (bad == 0xFFFE)
        snprintf(gSeen, elcount(gSeen), "%s: header 0x%08X length %d (wanted %d)", gSockLabel[k], hid, len,
                 gEthLen);
      else
        snprintf(gSeen, elcount(gSeen), "%s: header 0x%08X byte %d differs", gSockLabel[k], hid, bad);
      if ((gEthGot & gEthMask) == gEthMask)
      {
        gEthWait = 0;
        TestSupplyTextEvent("ETH_DONE");
      }
    }
    off = off + 8 + len;
  }
}

// ---------------------------------------------------------------------------- checks (one per route kind)
void Verdict(long res, char what[], char missing[], dword latMs)
{
  char text[600];
  float lat;
  if (res == 1)
  {
    lat = (gTLast - gT0) / 100.0;               // timeNow(): 10 us
    if (lat > latMs)
    {
      snprintf(text, elcount(text), "%s - latency %.2f ms (limit %d ms)", what, lat, latMs);
      TestStepFail("latency", text);
    }
    else
    {
      snprintf(text, elcount(text), "%s - latency %.2f ms", what, lat);
      TestStepPass("check", text);
    }
    return;
  }
  if (gSeen[0] != 0)
    snprintf(text, elcount(text), "%s - missing: %s - seen: %s", what, missing, gSeen);
  else
    snprintf(text, elcount(text), "%s - missing: %s", what, missing);
  TestStepFail("check", text);
}

void NothingOut(char what[], char where[])
{
  char text[600];
  if (gLeak[0] == 0)
    TestStepPass("check", what);
  else
  {
    snprintf(text, elcount(text), "%s - came out %s: %s", what, where, gLeak);
    TestStepFail("check", text);
  }
}

void MissingCan(char out[])
{
  int i;
  char one[80];
  out[0] = 0;
  for (i = 0; i < gExpN; i++)
  {
    if (gExpGot[i])
      continue;
    snprintf(one, elcount(one), "%s 0x%X ", gBusName[gExpBus[i]], gExpId[i]);
    strncat(out, one, 300);
  }
}

void MissingEth(char out[])
{
  int k;
  out[0] = 0;
  for (k = 0; k < kSocks; k++)
    if (((gEthMask >> k) & 1) && !((gEthGot >> k) & 1))
    {
      strncat(out, gSockLabel[k], 300);
      strncat(out, " ", 300);
    }
}

testfunction CheckCanToEth(int tc, int bus, dword id, int ext, int fd, int len, dword hid, dword mask, dword latMs,
                           char what[])
{
  long res;
  char missing[300];
  ExpClear();
  gEthHid = hid;
  gEthLen = len;
  gEthMask = mask;
  gEthWait = 1;
  gEthUsed = 1;
  Fill(tc, len);
  SendCan(bus, id, ext, fd, len);
  res = TestWaitForTextEvent("ETH_DONE", kTimeoutEth);
  gEthWait = 0;
  MissingEth(missing);
  Verdict(res, what, missing, latMs);
  TestWaitForTimeout(kGapMs);
}

testfunction CheckEthToCan(int tc, int sock, dword ecuPort, dword hid, int len, dword latMs, char what[])
{
  long res;
  char missing[300];
  ExpReset();
  Fill(tc, len);
  SendEth(sock, 0, ecuPort, hid, len);
  res = TestWaitForTextEvent("CAN_DONE", kTimeoutCan);
  MissingCan(missing);
  Verdict(res, what, missing, latMs);
  gExpN = 0;
  TestWaitForTimeout(kGapMs);
}

testfunction CheckCanToCan(int tc, int bus, dword id, int ext, int fd, int len, dword latMs, char what[])
{
  long res;
  char missing[300];
  ExpReset();
  Fill(tc, len);
  SendCan(bus, id, ext, fd, len);
  res = TestWaitForTextEvent("CAN_DONE", kTimeoutCan);
  MissingCan(missing);
  Verdict(res, what, missing, latMs);
  gExpN = 0;
  TestWaitForTimeout(kGapMs);
}

testfunction CheckSignal(int bus, dword id, int ext, int fd, int len, int sStart, int sLen, int sIntel,
                         int dBus, dword dId, int dExt, int dStart, int dLen, int dIntel, dword v1, dword v2,
                         dword waitMs, dword latMs, char what[])
{
  long res;
  int step, j;
  dword v;
  char missing[300];
  char text[400];
  for (step = 0; step < 2; step++)
  {
    if (step == 0)
      v = v1;
    else
      v = v2;
    ExpClear();
    ExpCan(dBus, dId, dExt, 0);
    gExpSig = 1;
    gSigStart = dStart;
    gSigLen = dLen;
    gSigIntel = dIntel;
    gSigVal = v;
    for (j = 0; j < 64; j++)
      gData[j] = 0;
    SetBits(gData, sStart, sLen, sIntel, v);
    SendCan(bus, id, ext, fd, len);
    res = TestWaitForTextEvent("CAN_DONE", waitMs);
    snprintf(text, elcount(text), "%s = 0x%X", what, v);
    MissingCan(missing);
    Verdict(res, text, missing, latMs);
    gExpN = 0;
  }
  TestWaitForTimeout(kGapMs);
}

// negative: a datagram (unknown header id, or a sender address the ECU does not know) gives no CAN frame
testfunction CheckNoCan(int tc, int sock, int fake, dword ecuPort, dword hid, int len, char what[])
{
  ExpClear();
  Fill(tc, len);
  gNegLen = len;
  gNegCan = 1;
  SendEth(sock, fake, ecuPort, hid, len);
  TestWaitForTimeout(kTimeoutCan);
  gNegCan = 0;
  NothingOut(what, "on CAN");
  TestWaitForTimeout(kGapMs);
}

// negative: a CAN message the gateway does not route to Ethernet is not sent on Ethernet
testfunction CheckNoEth(int tc, int bus, dword id, int ext, int fd, int len, char what[])
{
  ExpClear();
  Fill(tc, len);
  gNegLen = len;
  gNegEth = 1;
  SendCan(bus, id, ext, fd, len);
  TestWaitForTimeout(kTimeoutEth);
  gNegEth = 0;
  NothingOut(what, "on Ethernet");
  TestWaitForTimeout(kGapMs);
}

// ---------------------------------------------------------------------------- summary test cases
testcase TC_EthFrames()
{
  char text[300];
  TestCaseTitle("eth", "UDP frames of the ECU: VLAN tag and R-TAG");
  if (gEthN == 0)
  {
    TestStepFail("frames", "no UDP frame of the ECU seen (IP address, MAC addresses, Ethernet network of the test)");
    return;
  }
  snprintf(text, elcount(text), "%d frame(s): %d without R-TAG, %d with another VLAN id, %d without VLAN tag "
           "(CANoe may take the tag off the data)", gEthN, gEthNoRtag, gEthBadVlan, gEthNoVlan);
  if (gEthNoRtag != 0 || gEthBadVlan != 0)
    TestStepWarning("frames", text);
  else
    TestStepPass("frames", text);
}

testcase TC_NotTested()
{
  int i;
  char text[80];
  TestCaseTitle("not tested", "Routes on a CAN bus without CANoe network of its name: connect it and run again");
  for (i = 0; i < gSkipN && i < kMaxSkip; i++)
    TestStepWarning("not tested", gSkip[i]);
  if (gSkipN > kMaxSkip)
  {
    snprintf(text, elcount(text), "%d more", gSkipN - kMaxSkip);
    TestStepWarning("not tested", text);
  }
}
"""


def capl_text(tm: TestModule, source: str = "", collect_ms: float = 0) -> str:
    when = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    nb, nn, ns = max(len(tm.buses), 1), max(len(tm.nodes), 1), max(len(tm.socks), 1)
    bus_rows = "\n".join(f"//   {i:>2}  network {_q(b)}" for i, b in enumerate(tm.buses))
    node_rows = "\n".join(f"//        {x.name:<12} {x.ip:<16} {x.mac or '?'}" for x in tm.nodes)
    sock_rows = "\n".join(f"//        {s.ip}:{s.port}  ({s.label})" for s in tm.socks)
    vlan = -1 if tm.vlan is None else int(tm.vlan)
    problems = "".join(f"// !! {x}\n" for x in tm.problems)
    collect = (f"// PDU collection of {tm.ecu} is on: a CAN -> ETH PDU may come up to {collect_ms:g} ms later, together "
               f"with others in one\n// UDP datagram (the test splits the datagram by PDU header and waits {collect_ms:g} "
               f"ms longer).\n" if collect_ms else "")
    groups, calls = [], []
    for title, desc, cases in tm.groups:
        groups.append("\n\n".join(c.code for c in cases) + "\n")
        calls.append(f'  TestGroupBegin({_q(title)}, {_q(desc)});\n' + "".join(
            f"  if (BusesOk(0x{c.mask:X})) {c.name}(); else Skip({_q(c.what)});\n" for c in cases) +
            "  TestGroupEnd();")
    counts = ", ".join(f"{k}: {v}" for k, v in tm.counts.items())
    ip_hex = lambda ip: f"0x{_ip_num(ip):08X}"
    return f"""/*@!Encoding:1252*/
// ============================================================================================================
// Gateway test of {tm.ecu} (CANoe test module, generated by EcucStudio {when}{', from ' + source if source else ''})
// Test cases: {counts}.
//
// CANoe setup (CANoe 12+, VN56xx on the Ethernet port of {tm.ecu}, CAN interfaces on its buses)
//   1. Test Setup: add this file as a test module. Assign it to the CAN networks below and to the Ethernet network
//      of {tm.ecu}.
//   2. CAN: a CANoe network per bus, named like the bus. A bus without network is not tested: its routes are listed
//      in the test case "not tested" (connect it and run again).
{bus_rows}
//   3. Ethernet: raw frames, CANoe's TCP/IP stack is not used (no IP address on the test node). Every frame CANoe
//      sends has the VLAN tag (kVlanId, kVlanPcp; -1 = untagged) and an 802.1CB R-TAG (kRTag, sequence number per
//      node). {tm.ecu} ({tm.ecu_ip or '?'}, {tm.ecu_mac or '?'}) uses static ARP: CANoe sends with the MAC address of
//      the node it plays and takes every UDP frame of {tm.ecu}'s IP address. Nodes CANoe plays:
{node_rows}
//      UDP ports of the test:
{sock_rows}
//      gEthNet: name of the Ethernet network in CANoe (empty: the network the test module is assigned to);
//      kEthChannel: Ethernet channel of the frames.
//   4. {tm.ecu} awake and communicating (KL15, network management) before the test starts.
// Each test case sends its own data pattern (bytes depend on the test number), so a frame of another route fails.
// Latency limits (stimulus -> last answer): CAN -> ETH {LAT_CAN_ETH} ms (+ PDU collection timeout), ETH -> CAN
// {LAT_ETH_CAN} ms, CAN -> CAN {LAT_CAN_CAN} ms, signal: cycle of the destination message + {LAT_SIGNAL} ms.
// Negative tests: an unknown header id and a sender address the ECU does not know give no CAN frame, CAN messages
// without route to Ethernet are not sent on Ethernet.
{collect}{problems}{_SEP}

includes
{{
}}

variables
{{
  const dword kEcuIp = {ip_hex(tm.ecu_ip)};       // {tm.ecu_ip or '?'}
  char  kEcuMac[18] = {_q(tm.ecu_mac or "00:00:00:00:00:00")};
  const int   kVlanId = {vlan};
  const int   kVlanPcp = 0;
  const int   kRTag = 1;
  const dword kFakeIp = {ip_hex(tm.fake_ip)};       // {tm.fake_ip or '-'} (negative test: not a node of the network)
  const int   kEthChannel = 1;
  char  gEthNet[40] = "";
  const dword kTimeoutCan = {TIMEOUT_MS};
  const dword kTimeoutEth = {TIMEOUT_MS + int(collect_ms)};
  const dword kGapMs = {GAP_MS};

  // ---- CAN buses of {tm.ecu}: CANoe network of the same name
  const int kBuses = {nb};
  char  gBusName[{nb}][40] = {{ {', '.join(_q(b) for b in tm.buses) or '""'} }};
  dword gBusCtx[{nb}];

  // ---- Ethernet nodes CANoe plays and their UDP ports
  const int kNodes = {nn};
  char  gNodeName[{nn}][40] = {{ {', '.join(_q(x.name) for x in tm.nodes) or '""'} }};
  char  gNodeMac[{nn}][18] = {{ {', '.join(_q(x.mac or "00:00:00:00:00:00") for x in tm.nodes) or '""'} }};
  dword gNodeIp[{nn}] = {{ {', '.join(ip_hex(x.ip) for x in tm.nodes) or '0'} }};
  dword gSeq[{nn}];
  const int kSocks = {ns};
  dword gSockPort[{ns}] = {{ {', '.join(str(s.port) for s in tm.socks) or '0'} }};
  int   gSockNode[{ns}] = {{ {', '.join(str(s.node) for s in tm.socks) or '0'} }};
  char  gSockLabel[{ns}][40] = {{ {', '.join(_q(s.label) for s in tm.socks) or '""'} }};
  dword gEthCtx;
  byte  gTx[1600];
  byte  gFrm[1600];
  dword gIpId = 1;
  int   gEthUsed = 0;
  dword gEthN = 0;
  dword gEthNoRtag = 0;
  dword gEthNoVlan = 0;
  dword gEthBadVlan = 0;

  // ---- expected answers
  const int kMaxExp = 16;
  int   gExpN = 0;
  int   gExpBus[16];
  dword gExpId[16];
  int   gExpExt[16];
  int   gExpLen[16];
  int   gExpGot[16];
  int   gExpSig = 0;
  int   gSigStart;
  int   gSigLen;
  int   gSigIntel;
  dword gSigVal;
  int   gEthWait = 0;
  dword gEthHid;
  dword gEthLen;
  dword gEthMask;
  dword gEthGot;
  int   gNegCan = 0;
  int   gNegEth = 0;
  int   gNegLen = 0;
  dword gT0;
  dword gTLast;
  byte  gData[64];
  char  gSeen[300];
  char  gLeak[300];

  // ---- routes not tested (bus without CANoe network)
  const int kMaxSkip = {MAX_SKIP};
  char  gSkip[{MAX_SKIP}][160];
  int   gSkipN = 0;
}}

// ---------------------------------------------------------------------------- set-up
void OpenAll()
{{
  int i;
  for (i = 0; i < kBuses; i++)
  {{
    gBusCtx[i] = GetBusNameContext(gBusName[i]);
    if (gBusCtx[i] != 0)
      write("Gateway test: bus %s = CANoe network %s", gBusName[i], gBusName[i]);
    else
      write("Gateway test: bus %s: no CANoe network of this name, its routes are not tested", gBusName[i]);
  }}
  gEthCtx = 0;
  if (gEthNet[0] != 0)
    gEthCtx = GetBusNameContext(gEthNet);
  for (i = 0; i < kNodes; i++)
    gSeq[i] = 0;
}}
{_HELPERS}
// ---------------------------------------------------------------------------- test cases
{chr(10).join(groups)}

void MainTest()
{{
  TestModuleTitle({_q("Gateway " + tm.ecu)});
  TestModuleDescription({_q(f"Routes of the gateway file of {tm.ecu}: {counts}")});
  OpenAll();
  TestWaitForTimeout(500);
{chr(10).join(calls)}
  if (gEthUsed)
    TC_EthFrames();
  if (gSkipN > 0)
    TC_NotTested();
}}
"""


def write_test_module(plan: Plan, path: str, macs: dict | None = None) -> TestModule:
    """Write the CANoe test module of the routes of *plan* to *path* (cp1252, CRLF)."""
    tm = build(plan, macs)
    col = plan.cfg.ethernet.collection if plan.cfg is not None else None
    source = os.path.basename(plan.cfg.output) if plan.cfg is not None and plan.cfg.output else ""
    text = capl_text(tm, source, col.timeout_ms if col is not None and col.enabled else 0)
    with open(path, "w", encoding="cp1252", errors="replace", newline="\r\n") as fh:
        fh.write(text)
    return tm
