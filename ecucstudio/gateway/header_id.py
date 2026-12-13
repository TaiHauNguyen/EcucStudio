"""SoAd header ids of the PDUs on Ethernet: one place for the rule (R-HID, network migration rules v3).

Format (R-HID-01): 32 bit ``TT CC IIII`` = ``(type << 24) | (channel << 16) | id``: type 0x00 CAN, 0x01 LIN; channel the
CAN channel id of the bus B (1..255) or the LIN channel of the ECU; id the CAN id (11 bit, or a 29-bit id up to
0xFFFF) or the LIN frame id. A CAN PDU whose bus has no channel id, or whose CAN id needs more than 2 bytes, keeps the
CAN id (zero padded to 32 bit).

Bus B (R-HID-02) is always on the side of the zonal ECU:

* CAN -> ETH of an ECU: the CAN bus the frame comes from; from a bus not made from an old bus (a bus of the zonal
  network only): the old bus the message was sent on in the old network (the "channel" of the message's override on
  the bus, route_channel);
* Com TX of the software of a merged node (gateway/ethcom.py): the old bus the message itself was sent on in the old
  network, for every receiver (a copy of the node's own message: the bus the node sent the original on; a message the
  old gateway built from signals: the bus the gateway sent it on) - one PDU, one header id (com_tx_channel);
* ETH -> CAN / Com RX from a node outside the network file (the HPC): the bus it goes to / the old bus of the Com row
  (rule v2 until the ETH RX groups of the migration rules, R-ERX, are made);
* what another ECU of the network file sends: the receiver takes the sender's PDU and its header id (R-HID-05, pick).

The planners give every PDU its bus B; this module turns it into the header id, tells how ids kept from the lock /
previous file change, and checks the result (R-HID-10). Only header ids set by the user are kept as they are.
"""
from __future__ import annotations

import collections
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:                   # pragma: no cover
    from . import dbcread

TYPE_CAN = 0x00
TYPE_LIN = 0x01
_CAN_TO_ETH = "CAN->ETH"            # planner.CAN_TO_ETH (planner imports this module)


def encode(kind: int, channel: int, frame_id: int) -> int:
    """``(kind << 24) | (channel << 16) | frame_id`` (R-HID-01); the values are cut to 1, 1 and 2 bytes."""
    return ((int(kind) & 0xFF) << 24) | ((int(channel) & 0xFF) << 16) | (int(frame_id) & 0xFFFF)


def decode(hid: int) -> tuple[int, int, int]:
    """(type, channel, id) of a header id of the form ``TT CC IIII``."""
    return (hid >> 24) & 0xFF, (hid >> 16) & 0xFF, hid & 0xFFFF


def lin_header_id(channel: int | None, frame_id: int) -> int:
    """Header id of a LIN frame on Ethernet: <type LIN> <LIN channel of the ECU> <frame id (2 bytes)>."""
    return encode(TYPE_LIN, int(channel or 0), frame_id)


def header_base_id(m: dbcread.Message, hcfg) -> int:
    """Header id of a CAN message: the CAN id zero padded to 32 bit (+ bit 31 for extended ids with extended_flag)."""
    return m.can_id | (0x80000000 if hcfg.extended_flag and m.extended else 0)


COLLISION_FLAG_HELP = ("Off: the second PDU with the same header id on one link is an error (red row). On: it gets "
                       "the CAN id with a flag in bits 29..31 (0x20000000, 0x40000000, ...; bits a 29-bit CAN id "
                       "never uses). The PDU that comes first, or kept from the previous file, keeps the CAN id. "
                       "The other Ethernet node must use the same header id: see the Header ID column / Message "
                       "report.")
CLASH_HELP = ("Disable one of them, enter another header id, give their CAN buses a channel id (header id = channel "
              "id + CAN id for every CAN bus with a channel id; Zonal Migration tab 2, or \"channel_id\" of the bus), "
              "or switch on the collision flag (header id + a flag bit when the CAN id is twice on one link).")


# ---------------------------------------------------------------------------- header id with the CAN channel id
def bus_channel(value) -> int | None:
    """Channel id of a CAN bus (BusInput.channel_id, network file / migration file): 1..255, else None."""
    if value is None or isinstance(value, bool):
        return None
    try:
        v = int(str(value).strip(), 0)
    except ValueError:
        return None
    return v if 1 <= v <= 0xFF else None


def channel_header_id(channel, base_id: int) -> int | None:
    """Header id <reserved (1 byte) = 0> <CAN channel id (1 byte)> <CAN id (2 bytes)> of a CAN PDU on Ethernet
    (channel 3, CAN id 0x49A -> 0x0003049A); None without channel id or when the CAN id needs more than 2 bytes."""
    ch, can = bus_channel(channel), base_id & 0x7FFFFFFF
    if ch is None or can > 0xFFFF:
        return None
    return (ch << 16) | can


def route_channel(r) -> int | None:
    """Channel id of the header id of gateway route *r* (planner.Route): the one of its CAN bus; CAN -> ETH: the
    "channel" of the message's override on the bus when set. Zonal Migration sets it on a bus not made from an old bus
    (rule v3): the channel of the old bus the message was sent on in the old network."""
    cfg = r.bus.cfg
    if r.direction == _CAN_TO_ETH and isinstance(cfg.messages, dict):
        ch = bus_channel((cfg.messages.get(r.message.name) or {}).get("channel"))
        if ch is not None:
            return ch
    return bus_channel(cfg.channel_id)


@dataclass
class IdUser:
    """A PDU on Ethernet that would get header id *base_id* (the CAN id) on *link* (sender, receiver)."""
    link: tuple
    base_id: int
    name: str                   # message
    length: int
    channel: int | None         # channel id of the CAN bus the frame is on at the Ethernet boundary (CAN -> ETH: the
                                # bus it comes from, ETH -> CAN: the bus it goes to, Com PDU: the old bus whose DBC
                                # file defines it)
    ref: object                 # what gets the id: a Route, or a hashable key (Com PDU)
    where: str = ""             # its CAN bus, for the texts
    source: str = ""            # CAN -> ETH route: the CAN bus it comes from (the same message from two buses = two
                                # PDUs); "" = a use of the PDU of that layout (receiving end, Com PDU)
    split: str = ""             # ETH -> CAN route with an Ethernet PDU of its own because its signal layout clashes
                                # with the other copies (Route.fanout_conflict): its bus; "" = the first copy


def ref_key(ref):
    return ref if isinstance(ref, (tuple, str)) else id(ref)


def channel_choice(users: list[IdUser]) -> tuple[dict, list[str]]:
    """Header ids <channel id><CAN id> (channel_header_id).

    The user's rule: every CAN PDU on Ethernet whose CAN bus has a channel id gets <channel id><CAN id>, always (also a
    CAN id that is once in the network, also a message row of the routing table). The channel is the one of the CAN
    bus the frame is on where it meets Ethernet (IdUser.channel); uses on one bus share the id (1:N on one bus, a Com
    RX on that bus's PDU).

    A PDU without channel id (or with a CAN id longer than 2 bytes) keeps the CAN id (channel_gaps tells) unless it is
    twice on one link for different PDUs without channel id: another layout (another message, or the same message
    with another length), a copy routed ETH -> CAN with an Ethernet PDU of its own (IdUser.split), or the same message
    routed CAN -> ETH from two CAN buses (a backup bus). Then it is a clash (error, or the collision flag): reported
    as missing. Uses of one PDU count once.
    Returns ({ref_key: (header id, note)}, texts of the PDUs that need a channel id and have none)."""
    out, missing = {}, []
    groups = collections.defaultdict(list)
    for u in users:
        ch = bus_channel(u.channel)
        hid = channel_header_id(ch, u.base_id) if ch is not None else None
        if hid is not None:
            out.setdefault(ref_key(u.ref), (hid, f"channel {ch} + CAN id"))
        else:
            groups[(u.link, u.base_id)].append(u)
    for (link, base), us in groups.items():  # without channel id: the CAN id, a clash when twice on the link
        layouts: dict = {}
        for u in us:
            layouts.setdefault((u.name, u.length, u.split), []).append(u)
        pdus: dict = {}                     # (name, length, source or split) -> uses of that PDU
        for (name, length, split), same in layouts.items():
            sources = list(dict.fromkeys(u.source for u in same if u.source))
            if len(sources) < 2:
                pdus[(name, length, split)] = same
            else:                           # the same message from two CAN buses: one PDU each
                for src in sources:
                    pdus[(name, length, src)] = [u for u in same if u.source == src]
        if len(pdus) < 2:
            continue
        why = "no channel id" if (base & 0x7FFFFFFF) <= 0xFFFF else "CAN id longer than 2 bytes"
        for key, same in pdus.items():
            t = f"{key[0]} ({', '.join(dict.fromkeys(u.where for u in same if u.where)) or '?'}: {why})"
            if t not in missing:
                missing.append(t)
    return out, missing


def channel_gaps(users: list[IdUser]) -> list[str]:
    """The CAN PDUs that keep the CAN id as header id although other buses have channel ids (the user's rule: always
    <channel id><CAN id>): their bus has no channel id, or the CAN id is longer than 2 bytes."""
    if not any(bus_channel(u.channel) is not None for u in users):
        return []
    out = []
    for u in users:
        ch = bus_channel(u.channel)
        if ch is None or channel_header_id(ch, u.base_id) is None:
            t = f"{u.where or u.name} ({'no channel id' if ch is None else 'CAN id longer than 2 bytes'})"
            if t not in out:
                out.append(t)
    return out


def channel_form(hid: int, base_id: int) -> bool:
    """*hid* is <channel id><CAN id> of *base_id* (channel_header_id with some channel)."""
    return (hid != base_id and hid >> 24 == 0 and (hid >> 16) & 0xFF != 0 and (base_id & 0x7FFFFFFF) <= 0xFFFF
            and hid & 0xFFFF == base_id & 0xFFFF)


def breaks_channel_rule(kept: int, rule: int, base_id: int) -> bool:
    """A header id kept from the lock / previous file that the CAN channel id rule changes: the rule gives
    <channel id><CAN id> (*rule*) and *kept* is another value (the CAN id, a collision flag, another channel), or the
    rule gives the CAN id again and *kept* is a channel id form. Header ids set by the user are never changed."""
    if rule != base_id:
        return kept != rule
    return channel_form(kept, base_id)


def rechannel_warning(changed: list[str]) -> str:
    return (f"{len(changed)} header id(s) kept from the previous file / lock file follow the CAN channel id rule now "
            f"(<channel id><CAN id> for every CAN bus with a channel id, else the CAN id): "
            f"{', '.join(changed[:6])}{' ...' if len(changed) > 6 else ''}. Tell the other Ethernet nodes (Message "
            f"report).")


def flagged_ids(base_id: int, hcfg):
    """(k, header id) with a collision flag k << flag_shift, k = 1, 2, ...: bits a 29-bit CAN id never uses (bit 31
    stays for extended ids when extended_flag is on: k = 1..3, else 1..7)."""
    top = (0x7FFFFFFF if hcfg.extended_flag else 0xFFFFFFFF) >> hcfg.flag_shift
    for k in range(1, top + 1):
        yield k, base_id | (k << hcfg.flag_shift)


def flag_warning(flagged: list[str], hcfg) -> str:
    return (f"{len(flagged)} header id(s) got a collision flag (bits {hcfg.flag_shift}..31: the CAN id is twice on "
            f"the link): {', '.join(flagged[:6])}{' ...' if len(flagged) > 6 else ''}. The other Ethernet node must "
            f"use the same header id (Message report).")


def old_flag(hid: int, base_id: int, hcfg) -> bool:
    """*hid* is *base_id* with collision flag bits (flag_shift..31) that older versions added on a collision."""
    low = (1 << hcfg.flag_shift) - 1
    return hid != base_id and (hid & low) == (base_id & low)


# ---------------------------------------------------------------------------- rule v3
def com_tx_channel(row: dict, external=()) -> tuple[int | None, dict]:
    """Channel of the header id of a Com TX row of the network file (EcuNode.com) and the channels a file of rule v2
    gave some receivers instead: (channel, {receiver: channel of rule v2}).

    Rule v3 (R-HID-02): one PDU, one header id for every receiver, with the channel of the old
    bus the message itself was sent on in the old network ("channel" of the row). A file of rule v2 has
    "peer_channels" ({receiver: channel}): the HPC got that channel, the other receivers the one of the copy they need
    ("channel"); the HPC's value is the one of rule v3. Several different values (edited by hand): the one of a
    receiver in *external* (the nodes outside the network file), else of the first receiver by name."""
    ch = bus_channel(row.get("channel"))
    pch = {p: bus_channel(v) for p, v in (row.get("peer_channels") or {}).items() if bus_channel(v) is not None}
    if not pch:
        return ch, {}
    first = sorted(pch, key=lambda p: (p not in external, p))[0]
    new = pch[first]
    old = {p: pch.get(p, ch) for p in row.get("peers") or [] if p}
    return new, {p: c for p, c in old.items() if c != new}


def pick(cands: list, channel, name: str = "") -> tuple[int | None, bool]:
    """Which of the PDUs another ECU sends a receiver takes (R-HID-05): *cands* [(channel id or None, message name)]
    of the sender's PDUs with the receiver's CAN id. The one of the receiver's message *name* first, then among those
    (or all, when no PDU has that name) the one with the receiver's *channel*, then the only one. Returns (index or
    None, ambiguous): ambiguous = several PDUs left, the first of them is taken (the caller warns)."""
    if not cands:
        return None, False
    named = [i for i, c in enumerate(cands) if name and c[1] == name]
    pool = named or list(range(len(cands)))
    if len(pool) == 1:
        return pool[0], False
    same = [i for i in pool if channel is not None and cands[i][0] == channel]
    if len(same) == 1:
        return same[0], False
    return (same or pool)[0], True


def id_problems(entries) -> list[str]:
    """Invariant R-HID-10 (the part that holds for every header id the rule gives): the 2 low bytes are the CAN id of
    the message (channel form, plain CAN id, collision flag and bit 31 keep them). *entries* (text, header id, CAN id,
    set by the user); a header id the user set is not checked. Returns the texts of the ids that break it (an error:
    a receiver took the PDU of another message)."""
    out = []
    for what, hid, can_id, user in entries:
        if user or hid is None or hid < 0 or can_id is None:
            continue
        if (hid & 0xFFFF) != (can_id & 0xFFFF):
            out.append(f"{what} 0x{hid:08X} (CAN id 0x{can_id:X})")
    return out
