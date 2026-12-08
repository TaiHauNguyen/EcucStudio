"""Move nodes to the CAN channel of another DBC file.

A node (or a new node made of several nodes) that is connected to another CAN channel takes its messages along: every
message of the other DBC files that it sends or receives is written into the DBC file of the new channel (the
target). Messages of the other nodes that it neither sends nor receives stay where they are; the other files are
not changed.

On the new channel the other nodes are not there: the gateway (a node of both files, found by itself or set in the
options) sends what the moved node receives and receives what it sends for the old channel. Without a gateway the
original node names are kept (and added to the target's node list).

* Message already in the target (same name and CAN id, e.g. routed there by the gateway): not copied; the moved node
  is added as a receiver, or becomes its sender when the gateway or nobody sent it there.
* Same name with another CAN id or length, or a CAN id used by another message of the target: not moved (conflict).
* NM messages of other nodes stay on their bus (NM is per channel); the moved node's own NM message moves.
* Copied along: comments, attributes (definitions the target lacks, enum values translated to the target's list),
  value tables of the signals, signal groups, value types, multiplexing, node comments and node attributes.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

from . import core

ORIGINAL = "*"                      # gateway setting: keep the original node names on the new channel
GW_NAME = re.compile(r"(^|_)(gw|gtw|gwy|gateway)($|_)|^x?gw", re.I)
DUMMY_NAME = re.compile(r"dummy|vector__xxx", re.I)
ORDER = ("BO_", "BO_TX_BU_", "EV_", "CM_", "BA_DEF_", "BA_DEF_REL_", "BA_DEF_DEF_", "BA_DEF_DEF_REL_", "BA_",
         "BA_REL_", "VAL_", "SIG_GROUP_", "SIG_VALTYPE_", "SG_MUL_VAL_")
_DEF = re.compile(r'BA_DEF_\s+(BU_|BO_|SG_|EV_)?\s*"(\w+)"\s+(\w+)\s*(.*?)\s*;', re.S)
_DEF_REL = re.compile(r'BA_DEF_REL_\s+(BU_SG_REL_|BU_BO_REL_|BU_EV_REL_)\s+"(\w+)"\s+(\w+)\s*(.*?)\s*;', re.S)
_DEF_DEF = re.compile(r'(BA_DEF_DEF_REL_|BA_DEF_DEF_)\s+"(\w+)"')
_BA_VAL = re.compile(r'(BA_\s+"(\w+)"\s+(?:BO_\s+\d+\s+|SG_\s+\d+\s+\w+\s+|BU_\s+\w+\s+|EV_\s+\w+\s+)?)(.*?)(\s*;.*)',
                     re.S)


@dataclass
class MoveInfo:
    """A message of another DBC file the moved nodes send or receive."""
    name: str
    raw_id: int
    source: str                     # DBC file name it comes from
    senders: list[str]              # in the source
    receivers: list[str]
    note: str = ""
    written: bool = False           # in the target
    default: bool = True            # moved unless set by hand
    by_hand: bool = False
    conflict: bool = False
    merged: bool = False            # the target had it already


@dataclass
class MoveResult:
    text: str
    infos: dict = field(default_factory=dict)          # message name -> MoveInfo
    added_nodes: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


@dataclass
class _Def:
    word: str                       # BA_DEF_ | BA_DEF_REL_
    obj: str                        # BU_ BO_ SG_ EV_ '' or the relation
    kind: str                       # INT HEX FLOAT STRING ENUM
    choices: list[str]
    text: str
    default: str = ""               # BA_DEF_DEF_ statement


@dataclass
class _Msg:
    name: str
    raw_id: int
    dlc: str
    bo: int                         # index of the BO_ segment
    sender: str
    transmitters: list[str]
    signals: list[tuple[int, re.Match, list[str]]]      # (segment index, SG_ match, receivers)

    @property
    def receivers(self) -> list[str]:
        return core._uniq(r for _i, _m, rs in self.signals for r in rs)


@dataclass
class _Block:
    """A message written into the target."""
    msg: _Msg
    source: str
    transmitters: list[str]
    receivers: dict                 # signal -> receivers on the target
    stmts: list[tuple[str, str]] = field(default_factory=list)     # (keyword, text)
    name: str = ""                  # written in BO_ in place of the name of the source


def _defs(segs) -> dict:
    out = {}
    for s in segs:
        if s.kind != "STMT":
            continue
        m = _DEF.match(s.text) if s.word == "BA_DEF_" else _DEF_REL.match(s.text) if s.word == "BA_DEF_REL_" else None
        if m:
            out[m.group(2)] = _Def(s.word, m.group(1) or "", m.group(3), re.findall(r'"([^"]*)"', m.group(4)), s.text)
    for s in segs:
        m = _DEF_DEF.match(s.text) if s.kind == "STMT" else None
        if m and m.group(2) in out:
            out[m.group(2)].default = s.text
    return out


def _messages(segs) -> dict:
    tx_bu = {}
    for s in segs:
        if s.kind == "STMT" and s.word == "BO_TX_BU_":
            m = core._TX_BU.match(s.text)
            if m:
                tx_bu[s.msg] = [x for x in core._split(m.group(2)) if x not in core.DUMMIES]
    out, cur = {}, None
    for i, s in enumerate(segs):
        if s.kind == "BO":
            m = core._BO.match(s.text)
            sender = m.group(8)
            cur = _Msg(m.group(4), s.msg, m.group(6), i, sender,
                       core._uniq(([sender] if sender not in core.DUMMIES else []) + tx_bu.get(s.msg, [])), [])
            out[cur.name] = cur
        elif s.kind == "SG" and cur is not None and s.msg == cur.raw_id:
            m = core._SG.match(s.text)
            if m:
                cur.signals.append((i, m, [x for x in core._split(m.group(5)) if x not in core.DUMMIES]))
    return out


def _ecu_attributes(segs) -> dict:
    """node -> its "ECU" attribute."""
    out = {}
    for s in segs:
        m = core._BA_BU.match(s.text) if s.kind == "STMT" and s.word == "BA_" else None
        if m and m.group(2) == core.ECU_ATTRIBUTE and m.group(5).strip().strip('"'):
            out[m.group(3)] = m.group(5).strip().strip('"')
    return out


def _stem(node: str) -> str:
    """Name of a node without its last '_' part: an ECU named per bus (Hub_L, Hub_B -> Hub)."""
    return node.rsplit("_", 1)[0] if "_" in node else node


def gateway_pairs(s_nodes, t_nodes, s_ecu: dict, t_ecu: dict, moved=()) -> tuple[list[tuple[str, str]], str]:
    """(node of the source, node of the target) that are one ECU on both channels, and how they were found: the
    same node name, else the same "ECU" attribute, else the same name before the last '_'. Dummy nodes do not
    count."""
    def ok(n):
        return n not in moved and n not in core.DUMMIES and not DUMMY_NAME.search(n)
    s_ok, t_ok = [n for n in s_nodes if ok(n)], [n for n in t_nodes if ok(n)]
    same = [(n, n) for n in s_ok if n in t_ok]
    if same:
        return same, "the node in both files"
    by_ecu = [(a, b) for a in s_ok for b in t_ok if s_ecu.get(a) and s_ecu.get(a) == t_ecu.get(b)]
    if by_ecu:
        return by_ecu, f"same {core.ECU_ATTRIBUTE} attribute"
    by_stem = [(a, b) for a in s_ok for b in t_ok if ("_" in a or "_" in b) and _stem(a) == _stem(b)]
    return by_stem, "same name before the last _"


def _gateway(setting: str, s_nodes, t_nodes, s_ecu, t_ecu, moved) -> tuple[str, str, str]:
    """(gateway node in the source or '', gateway node in the target or '', why) between a source and the
    target."""
    if setting == ORIGINAL:
        return "", "", "the other nodes keep their names (Options)"
    pairs, how = gateway_pairs(s_nodes, t_nodes, s_ecu, t_ecu, moved)
    if setting:
        def mate(nodes, ecu, other_ecu):          # the same ECU on the other channel
            return next((n for n in nodes if n not in moved and n != setting and (
                (ecu.get(n) and ecu.get(n) == other_ecu.get(setting)) or _stem(n) == _stem(setting))), "")
        if setting in s_nodes and setting in t_nodes:
            s_gw = t_gw = setting
        elif setting in t_nodes:
            s_gw, t_gw = mate(s_nodes, s_ecu, t_ecu), setting
        elif setting in s_nodes:
            s_gw, t_gw = setting, mate(t_nodes, t_ecu, s_ecu) or setting
        else:
            s_gw, t_gw = "", setting
        return s_gw, t_gw, (f"the other nodes are replaced by the gateway {t_gw}"
                            + (f" ({s_gw} on the old channel)" if s_gw and s_gw != t_gw else "") + " (Options)")
    if len(pairs) > 1:
        named = [p for p in pairs if GW_NAME.search(p[1]) or GW_NAME.search(p[0])]
        pairs = named if len(named) == 1 else pairs
    if len(pairs) == 1:
        s_gw, t_gw = pairs[0]
        return s_gw, t_gw, (f"the other nodes are replaced by the gateway {t_gw}"
                            + (f" ({s_gw} on the old channel)" if s_gw != t_gw else "") + f" ({how})")
    if pairs:
        text = ", ".join(a if a == b else f"{a} / {b}" for a, b in pairs)
        return "", "", f"the other nodes keep their names ({text}: several gateways, choose one in Options)"
    return "", "", "the other nodes keep their names (no gateway found: choose one in Options)"


def move_into(target: core.DbcText, sources: list[core.DbcText], nodes: list[str], gateway: str = "",
              by_hand: dict | None = None) -> MoveResult:
    """Text of *target* with the messages of *sources* that the DBC nodes *nodes* send or receive."""
    by_hand = by_hand or {}
    tname = os.path.basename(target.path)
    nl = "\r\n" if "\r\n" in target.text else "\n"
    tsegs = core.segments(target.text)
    t_nodes = core._bu_nodes(tsegs)
    t_msgs = _messages(tsegs)
    t_ids = {m.raw_id: m.name for m in t_msgs.values()}
    t_defs = _defs(tsegs)
    t_ecu = _ecu_attributes(tsegs)
    # NM nodes of the target (senders and receivers of its NM messages): a moved NM message is received by them
    # (the Vector DBC converter refuses a node without CAN NM that receives an NM message)
    t_nm = [m for m in t_msgs.values() if m.raw_id in core._message_flags(tsegs)]
    t_nm_nodes = core._uniq(x for m in t_nm for x in m.transmitters + m.receivers)
    t_nm_rx = any(m.receivers for m in t_nm)
    res = MoveResult(text=target.text)
    moved = set(nodes)
    edits: dict[int, str] = {}
    adds: dict[str, list[str]] = {k: [] for k in ORDER}
    blocks: dict[str, _Block] = {}
    block_ids: dict[int, str] = {}
    added: list[str] = []
    node_done: set[str] = set()                 # moved nodes whose comments / attributes are copied

    def norm(text: str) -> str:
        text = text.replace("\r\n", "\n").replace("\n", nl)
        return text if text.endswith(nl) else text + nl

    def add_node(n):
        if n and n not in t_nodes and n not in added and n not in core.DUMMIES:
            added.append(n)

    def attribute(stmt: str, word: str, s_defs: dict, src_name: str) -> str | None:
        """*stmt* (BA_ / BA_REL_) for the target: the definition copied when missing, enum values translated."""
        m = re.match(r'BA_(?:REL_)?\s+"(\w+)"', stmt)
        if not m:
            return stmt
        attr = m.group(1)
        sd, td = s_defs.get(attr), t_defs.get(attr)
        if sd is None:
            return stmt
        if td is None:
            adds[sd.word].append(norm(sd.text))
            if sd.default:
                adds["BA_DEF_DEF_REL_" if sd.default.startswith("BA_DEF_DEF_REL_") else "BA_DEF_DEF_"].append(
                    norm(sd.default))
            t_defs[attr] = sd
            return stmt
        if (td.word, td.obj) != (sd.word, sd.obj):
            res.warnings.append(f"{src_name}: attribute {attr} is for {sd.obj or 'the network'} there and for "
                                f"{td.obj or 'the network'} in {tname}: not copied")
            return None
        if sd.kind != "ENUM" or td.kind != "ENUM" or sd.choices == td.choices:
            return stmt
        if word == "BA_":
            mm = _BA_VAL.match(stmt)
            head, value, tail = (mm.group(1), mm.group(3), mm.group(4)) if mm else ("", "", "")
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
            res.warnings.append(f"{src_name}: value {choice or value} of {attr} is not in the list of {tname}: "
                                f"not copied ({stmt.strip()})")
            return None
        return head + str(td.choices.index(choice)) + tail

    for src in sources:
        sname = os.path.basename(src.path)
        ssegs = core.segments(src.text)
        s_nodes = core._bu_nodes(ssegs)
        here = [n for n in nodes if n in s_nodes]
        if not here:
            continue
        sgw, gw, why = _gateway(gateway, s_nodes, t_nodes, _ecu_attributes(ssegs), t_ecu, moved)
        if gateway and gateway != ORIGINAL and gateway not in s_nodes and gateway not in t_nodes:
            res.warnings.append(f"the gateway {gateway} is a node of neither {sname} nor {tname}")
        s_defs = _defs(ssegs)
        nm_ids = core._message_flags(ssegs)
        n_moved = n_kept = 0

        def new_tx(ts):
            out = [t for t in ts if t in moved]
            outside = [t for t in ts if t not in moved]
            if outside:
                out += [gw] if gw else outside
            return core._uniq(out)

        def new_rx(rs, sending, routed_by_gw=False):
            out = [r for r in rs if r in moved]
            if sending:
                others = [r for r in rs if r not in moved]
                if not gw:
                    out += others
                elif any(r != sgw for r in others) or (sgw and sgw in others and not routed_by_gw):
                    out.append(gw)
            return core._uniq(out)

        for msg in _messages(ssegs).values():
            ts, rs = msg.transmitters, msg.receivers
            if not moved & (set(ts) | set(rs)):
                continue
            sending = bool(moved & set(ts))
            info = MoveInfo(msg.name, msg.raw_id, sname, list(ts), list(rs))
            if msg.raw_id in nm_ids and not sending:
                info.default = False
                info.note = f"NM message of {', '.join(ts) or core.DUMMY}: NM stays on its channel"
            hand = by_hand.get(msg.name)
            info.by_hand = hand is not None and hand != info.default
            want = info.default if hand is None else hand
            old = res.infos.get(msg.name)
            if old is not None and old.source != sname and (old.written or old.conflict):
                info.note = f"also in {old.source}; " + info.note if info.note else f"also in {old.source}"
            t = t_msgs.get(msg.name)
            other = block_ids.get(msg.raw_id)
            if t is not None and (t.raw_id != msg.raw_id or t.dlc != msg.dlc):
                info.conflict = True
                info.note = (f"{tname} has {msg.name} with CAN id {core.id_text(t.raw_id)}, length {t.dlc}: "
                             "not moved")
            elif t is None and msg.raw_id in t_ids:
                info.conflict = True
                info.note = f"CAN id {core.id_text(msg.raw_id)} is {t_ids[msg.raw_id]} in {tname}: not moved"
            elif t is None and other is not None and other != msg.name:
                info.conflict = True
                info.note = f"CAN id {core.id_text(msg.raw_id)} is {other} (moved from another file): not moved"
            elif msg.name in blocks and blocks[msg.name].msg.dlc != msg.dlc:
                info.conflict = True
                info.note = f"{msg.name} of {blocks[msg.name].source} has another length: not moved"
            if info.conflict:
                res.warnings.append(f"{sname}: {msg.name}: {info.note}")
                res.infos.setdefault(msg.name, info)
                n_kept += 1
                continue
            if not want:
                if info.by_hand:
                    info.note = "not moved (by hand)"
                res.infos.setdefault(msg.name, info)
                n_kept += 1
                continue
            if info.by_hand:
                info.note = "moved by hand"
            if t is not None:                           # already in the target: senders / receivers there
                ty = t.sender
                routed = ty == gw and bool(gw)
                if sending and not (ty in core.DUMMIES or routed or ty in moved):
                    info.conflict = True
                    info.note = f"{tname} has {msg.name} sent by {ty}: not moved"
                    res.warnings.append(f"{sname}: {msg.name}: {info.note}")
                    res.infos.setdefault(msg.name, info)
                    n_kept += 1
                    continue
                tx = new_tx(ts) if sending else []
                if sending and tx and tx[0] != ty:
                    bo = core._BO.match(tsegs[t.bo].text)
                    edits[t.bo] = "".join(bo.group(1, 2, 3, 4, 5, 6, 7)) + tx[0] + bo.group(9)
                    add_node(tx[0])
                by_sig = {m.group(2): (i, m, r) for i, m, r in t.signals}
                missing = []
                for _i, m, srs in msg.signals:
                    want_rx = new_rx(srs, sending, routed)
                    if not want_rx:
                        continue
                    if m.group(2) not in by_sig:
                        missing.append(m.group(2))
                        continue
                    i = by_sig[m.group(2)][0]
                    tm = core._SG.match(edits.get(i, tsegs[i].text))
                    current = [x for x in core._split(tm.group(5)) if x not in core.DUMMIES]
                    new = [x for x in core._uniq(current + want_rx) if x not in tx]     # not its own message
                    if new != current:
                        edits[i] = (tm.group(1) + tm.group(2) + tm.group(3) + (tm.group(4) or " ")
                                    + ",".join(new or [core.DUMMY]) + tm.group(6) + tm.group(7))
                    for x in want_rx:
                        add_node(x)
                if missing:
                    res.warnings.append(f"{sname}: {msg.name}: signals {', '.join(missing)} are not in the message "
                                        f"of {tname}")
                for s in ssegs:                         # relations of the moved nodes to this message
                    if s.kind == "STMT" and s.word == "BA_REL_" and s.msg == msg.raw_id:
                        rm = core._BA_REL.match(s.text)
                        if rm and rm.group(3) in moved:
                            text = attribute(s.text, "BA_REL_", s_defs, sname)
                            if text:
                                adds["BA_REL_"].append(norm(text))
                info.merged = True
                info.written = True
                what = f"{', '.join(n for n in rs if n in moved)} added as receiver" if not sending else \
                    f"now sent by {tx[0] if tx else ty}"
                info.note = (f"already in {tname} (sent by {ty}): {what}" + ("; " + info.note if info.note else ""))
                res.infos[msg.name] = info
                n_moved += 1
                continue
            if msg.name in blocks:                      # moved from another file as well: receivers joined
                b = blocks[msg.name]
                b.transmitters = core._uniq(b.transmitters + new_tx(ts))
                for _i, m, srs in msg.signals:
                    b.receivers[m.group(2)] = core._uniq(b.receivers.get(m.group(2), []) + new_rx(srs, sending))
                info.written = True
                info.note = f"also moved from {b.source}" + ("; " + info.note if info.note else "")
                res.infos[msg.name] = info
                n_moved += 1
                continue
            if msg.raw_id in nm_ids:
                tx = new_tx(ts)
                rx = {m.group(2): [x for x in core._uniq(t_nm_nodes + [r for r in srs if r in moved]) if x not in tx]
                      if srs and t_nm_rx else [x for x in srs if x in moved] for _i, m, srs in msg.signals}
                info.note = (info.note + "; " if info.note else "") + (
                    f"NM: received by the NM nodes of {tname}" if t_nm_rx else f"NM: no receiver, as in {tname}")
            else:
                rx = {m.group(2): new_rx(srs, sending) for _i, m, srs in msg.signals}
            b = _Block(msg, sname, new_tx(ts), rx)
            for s in ssegs:
                if s.kind != "STMT" or s.msg != msg.raw_id:
                    continue
                text = s.text
                if s.word == "BO_TX_BU_":
                    continue                            # written from the transmitters below
                if s.word == "BA_REL_":
                    rm = core._BA_REL.match(text)
                    rel = re.match(r"SG_\s+\d+\s+(\w+)", rm.group(5)) if rm else None
                    node = rm.group(3) if rm else ""
                    if rel and node not in b.receivers.get(rel.group(1), []):
                        continue
                    if not rel and node not in b.transmitters + [r for x in b.receivers.values() for r in x]:
                        continue
                if s.word in ("BA_", "BA_REL_"):
                    text = attribute(text, s.word, s_defs, sname)
                    if not text:
                        continue
                b.stmts.append((s.word if s.word in ORDER else "SG_MUL_VAL_", norm(text)))
            blocks[msg.name] = b
            block_ids[msg.raw_id] = msg.name
            info.written = True
            info.note = (f"moved from {sname}" + (f", sent there by {', '.join(ts)}" if not sending else "")
                         + ("; " + info.note if info.note else ""))
            res.infos[msg.name] = info
            n_moved += 1
        # the moved nodes: in the target's node list, with their comments and attributes
        for n in here:
            add_node(n)
            if n in t_nodes or n in node_done:
                continue
            node_done.add(n)
            for s in ssegs:
                if s.kind != "STMT":
                    continue
                cm = core._CM_BU.match(s.text) if s.word == "CM_" else None
                ba = core._BA_BU.match(s.text) if s.word == "BA_" else None
                if cm and cm.group(2) == n:
                    adds["CM_"].append(norm(s.text))
                elif ba and ba.group(3) == n:
                    text = attribute(s.text, "BA_", s_defs, sname)
                    if text:
                        adds["BA_"].append(norm(text))
        res.notes.append(f"{sname} -> {tname}: {', '.join(here)}: {n_moved} messages moved"
                         + (f", {n_kept} not moved" if n_kept else "")
                         + f"; {why}")
    for b in blocks.values():                   # nodes the moved messages name: in the target's node list
        for x in b.transmitters + [r for rs in b.receivers.values() for r in rs]:
            add_node(x)
    res.added_nodes = added
    res.text = _assemble(tsegs, edits, adds, blocks, sources, added, nl)
    return res


def _block_text(b: _Block, src_segs, nl) -> str:
    bo = core._BO.match(src_segs[b.msg.bo].text)
    sender = b.transmitters[0] if b.transmitters else core.DUMMY
    lines = ["".join(bo.group(1, 2, 3)) + (b.name or bo.group(4)) + "".join(bo.group(5, 6, 7)) + sender +
             bo.group(9).rstrip("\r\n") + nl]
    for _i, m, _rs in b.msg.signals:
        rx = b.receivers.get(m.group(2)) or [core.DUMMY]
        lines.append(m.group(1) + m.group(2) + m.group(3) + (m.group(4) or " ") + ",".join(rx) + m.group(6) + nl)
    return "".join(lines)


def _assemble(tsegs, edits, adds, blocks, sources, added, nl) -> str:
    segs_of = {os.path.basename(s.path): core.segments(s.text) for s in sources}
    bo_texts, stmts = [], {k: list(v) for k, v in adds.items()}
    for b in blocks.values():
        bo_texts.append(nl + _block_text(b, segs_of[b.source], nl))
        if len(b.transmitters) > 1:
            stmts["BO_TX_BU_"].append(f"BO_TX_BU_ {b.msg.raw_id} : {','.join(b.transmitters)};{nl}")
        for word, text in b.stmts:
            stmts[word].append(text)
    stmts["BO_"] = bo_texts
    last: dict[str, int] = {}
    bu = None
    for i, s in enumerate(tsegs):
        if s.kind in ("BO", "SG"):
            last["BO_"] = i
        elif s.kind == "STMT" and s.word in ORDER:
            last[s.word] = i
        elif s.kind == "BU":
            bu = i
    if added and bu is not None:
        m = core._BU.match(edits.get(bu, tsegs[bu].text))
        names = core._split(m.group(2))
        edits[bu] = m.group(1) + " ".join(names + added) + m.group(3) + (m.group(4) or nl)
    inserts: dict[int, list[str]] = {}
    for k in ORDER:
        if not stmts.get(k):
            continue
        at, after_block = None, False
        for j in range(ORDER.index(k), -1, -1):
            if ORDER[j] in last:
                at, after_block = last[ORDER[j]], ORDER[j] == "BO_"
                break
        if at is None:
            at = bu if bu is not None else len(tsegs) - 1
            after_block = True
        texts = stmts[k]
        if k != "BO_" and after_block:
            texts = [nl] + texts                # a statement after the message blocks: one empty line first
        inserts.setdefault(at, []).extend(texts)
    out = []
    for i, s in enumerate(tsegs):
        text = edits.get(i, s.text)
        out.append(text)
        if i in inserts:
            if not text.endswith("\n"):
                out.append(nl)
            out.extend(inserts[i])
    if not tsegs:
        out.extend(x for k in ORDER for x in stmts.get(k, []))
    return "".join(out)
