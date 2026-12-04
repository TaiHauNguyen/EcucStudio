"""Merge CAN DBC nodes into one node and write new DBC files.

The DBC text is edited in place: every line that has nothing to do with the merged nodes stays byte for byte as it
is (attribute definitions, value tables, comments, order, encoding, line ends).

Rules (the same groups for every DBC file):

* ``BU_``: the members of a group become one node, the group name, at the place of the first member.
* ``BO_`` sender, ``BO_TX_BU_`` transmitters, ``SG_`` receivers, node attributes / comments, ``BA_REL_`` and
  ``EV_`` access nodes: member -> group name.
* **Internal message**: every transmitter is in one group and every receiver (it had at least one) is in the same
  group. It is not written: neither the ``BO_`` block nor any statement about it (``CM_``, ``BA_``, ``VAL_``,
  ``SIG_GROUP_``, ``SIG_VALTYPE_``, ``SG_MUL_VAL_``, ``BO_TX_BU_``, ``BA_REL_``). ``keep`` writes it anyway (without
  receivers), ``remove`` drops any other message.
* A node does not receive its own message: in a kept message of a group, the group is taken out of the signal
  receivers; a signal left without receivers gets ``Vector__XXX``.
* A node with CAN NM sends one NM message (the Vector DBC converter refuses more): of the NM messages of a new
  node only the one of the first member (group order) is written.
* Node attributes: the value of the first member (file order) is kept; other values are reported. ``ECU`` (the
  converter names the ECU instance after it): members of different ECUs -> the new node's name. Node comments
  are joined.
"""
from __future__ import annotations

import codecs
import csv
import os
import re
from dataclasses import dataclass, field

DUMMY = "Vector__XXX"
DUMMIES = {"Vector__XXX", "VECTOR__XXX"}
NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

REMOVE, KEEP, CHANGE, SAME = "remove", "keep", "change", ""
MOVE, STAY = "move", "stay"          # moved to the channel of the file / not moved (not in the file)

# statements that end with ';' (a ';' inside a string does not count)
_STMT = re.compile(r"(CM_|BA_DEF_DEF_REL_|BA_DEF_REL_|BA_DEF_DEF_|BA_DEF_SGTYPE_|BA_DEF_|BA_SGTYPE_|BA_REL_|BA_|"
                   r"VAL_TABLE_|VAL_|SIG_GROUP_|SG_MUL_VAL_|SIG_VALTYPE_|BO_TX_BU_|EV_DATA_|ENVVAR_DATA_|EV_|"
                   r"SGTYPE_VAL_|SGTYPE_|SIG_TYPE_REF_|CAT_DEF_|CAT_)(?=[\s:])")
_BO = re.compile(r"(BO_\s+)(\d+)(\s+)(\w+)(\s*:\s*)(\d+)(\s+)(\S+)(.*)", re.S)
_SG = re.compile(r'(\s+SG_\s+)(\w+)([^:]*:[^"\n]*"(?:[^"\\\n]|\\.)*")([ \t]*)([^\r\n]*?)([ \t]*)(\r?\n?)$', re.S)
_BU = re.compile(r"(BU_\s*:[ \t]*)([^\r\n]*?)([ \t]*)(\r?\n?)$", re.S)
# message id of a statement
_MSG_OF = (re.compile(r"CM_\s+(?:BO_|SG_)\s+(\d+)"), re.compile(r'BA_\s+"[^"]*"\s+(?:BO_|SG_)\s+(\d+)'),
           re.compile(r"(?:VAL_|SIG_GROUP_|SG_MUL_VAL_|SIG_VALTYPE_|BO_TX_BU_)\s+(\d+)"),
           re.compile(r'BA_REL_\s+"[^"]*"\s+BU_SG_REL_\s+\w+\s+SG_\s+(\d+)'),
           re.compile(r'BA_REL_\s+"[^"]*"\s+BU_BO_REL_\s+\w+\s+(\d+)'))
_CM_BU = re.compile(r'(CM_\s+BU_\s+)(\w+)(\s+")((?:[^"\\]|\\.)*)(".*)', re.S)
_BA_BU = re.compile(r'(BA_\s+"([^"]*)"\s+BU_\s+)(\w+)(\s+)(.*?)(\s*;.*)', re.S)
_BA_REL = re.compile(r'(BA_REL_\s+"([^"]*)"\s+BU_\w*_REL_\s+)(\w+)(\s+)(.*?)(\s*;.*)', re.S)
_TX_BU = re.compile(r"(BO_TX_BU_\s+\d+\s*:\s*)([^;]*?)(\s*;.*)", re.S)
_EV = re.compile(r"(EV_\s.*?DUMMY_NODE_VECTOR\w*\s+)([^;]*?)(\s*;.*)", re.S)


class MergeError(ValueError):
    pass


# ----------------------------------------------------------------------------------------------- reading
@dataclass
class DbcText:
    path: str
    text: str
    encoding: str = "utf-8"
    bom: bytes = b""


def read(path: str) -> DbcText:
    """DBC text with its encoding (BOM, else UTF-8, else the code page Vector tools use: cp1252)."""
    with open(path, "rb") as fh:
        raw = fh.read()
    boms = ((codecs.BOM_UTF8, "utf-8"), (codecs.BOM_UTF16_LE, "utf-16-le"), (codecs.BOM_UTF16_BE, "utf-16-be"))
    for bom, enc in boms:
        if raw.startswith(bom):
            return DbcText(os.path.abspath(path), raw[len(bom):].decode(enc, errors="replace"), enc, bom)
    try:
        return DbcText(os.path.abspath(path), raw.decode("utf-8"), "utf-8")
    except UnicodeDecodeError:
        return DbcText(os.path.abspath(path), raw.decode("cp1252", errors="replace"), "cp1252")


@dataclass
class Seg:
    kind: str               # BU | BO | SG | STMT | TEXT
    text: str
    word: str = ""          # statement keyword
    msg: int | None = None  # message id the segment belongs to


def _stmt_end(text: str, i: int) -> int:
    """Index after the ';' ending the statement at *i*, -1 if there is none."""
    quoted = False
    n = len(text)
    while i < n:
        c = text[i]
        if c == "\\" and quoted:
            i += 2
            continue
        if c == '"':
            quoted = not quoted
        elif c == ";" and not quoted:
            return i + 1
        i += 1
    return -1


def _line_end(text: str, i: int) -> int:
    j = text.find("\n", i)
    return len(text) if j < 0 else j + 1


def segments(text: str) -> list[Seg]:
    out, i, n = [], 0, len(text)
    current = None
    while i < n:
        j = _line_end(text, i)
        line = text[i:j]
        m = _BO.match(line)
        if m:
            current = int(m.group(2))
            out.append(Seg("BO", line, "BO_", current))
            i = j
            continue
        if current is not None and re.match(r"\s+SG_\s", line):
            out.append(Seg("SG", line, "SG_", current))
            i = j
            continue
        current = None
        if _BU.match(line):
            out.append(Seg("BU", line, "BU_"))
            i = j
            continue
        m = _STMT.match(line)
        if m:
            end = _stmt_end(text, i)
            if end > 0:
                end = _line_end(text, end) if text[end:_line_end(text, end)].strip() == "" else end
                stmt = text[i:end]
                msg = None
                for rx in _MSG_OF:
                    mm = rx.match(stmt)
                    if mm:
                        msg = int(mm.group(1))
                        break
                out.append(Seg("STMT", stmt, m.group(1), msg))
                i = end
                continue
        out.append(Seg("TEXT", line))
        i = j
    return out


def _split(names: str) -> list[str]:
    return [x for x in re.split(r"[\s,]+", names) if x]


def _uniq(seq):
    seen, out = set(), []
    for x in seq:
        if x not in seen:
            seen.add(x)
            out.append(x)
    return out


def id_text(raw: int) -> str:
    return f"0x{raw & 0x1FFFFFFF:X}" + ("x" if raw & 0x80000000 else "")


# ----------------------------------------------------------------------------------------------- planning
@dataclass
class Sig:
    name: str
    receivers: list[str]
    new_receivers: list[str] = field(default_factory=list)


@dataclass
class MsgPlan:
    name: str
    raw_id: int
    senders: list[str]                  # transmitters (BO_ sender + BO_TX_BU_), no Vector__XXX
    receivers: list[str]                # union of the signal receivers, no Vector__XXX
    signals: list[Sig] = field(default_factory=list)
    new_senders: list[str] = field(default_factory=list)
    new_receivers: list[str] = field(default_factory=list)
    internal: bool = False              # every transmitter and receiver in the same group
    nm: bool = False                    # NM message (NmAsrMessage / NmMessage = Yes)
    extra_nm: bool = False              # a second NM message of a new node (the node sends one)
    action: str = SAME                  # remove | keep (internal or extra NM, kept by hand) | change | move | stay | ''
    by_hand: bool = False
    note: str = ""
    moved_from: str = ""                # DBC file the message comes from (moved node)
    was_senders: list | None = None     # in that file
    was_receivers: list | None = None
    absent: bool = False                # not moved: a row of the table only, not in the file
    conflict: bool = False              # cannot be moved (name / CAN id used in the file)
    move_default: bool = True           # moved unless set by hand

    @property
    def id_text(self) -> str:
        return id_text(self.raw_id)

    @property
    def before(self) -> tuple[list[str], list[str]]:
        """(senders, receivers) before: in the file the message comes from when it is moved."""
        if self.was_senders is not None:
            return self.was_senders, self.was_receivers or []
        return self.senders, self.receivers

    @property
    def written(self) -> bool:
        return self.action not in (REMOVE, STAY)

    @property
    def lost(self) -> list[str]:
        """Signals that had receivers and have none after the merge."""
        return [s.name for s in self.signals if s.receivers and not s.new_receivers]


@dataclass
class DbcPlan:
    path: str
    output: str
    src: DbcText
    segs: list[Seg]
    nodes: list[str]
    new_nodes: list[str]
    messages: list[MsgPlan] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    infos: list[str] = field(default_factory=list)
    ecu_values: dict = field(default_factory=dict)     # new node -> its "ECU" attribute when the members differ
    groups: dict | None = None                          # groups merged in this file (None: those of the plan)
    added_nodes: list = field(default_factory=list)     # nodes that came with moved messages
    moved: list = field(default_factory=list)           # names of the messages moved into the file

    @property
    def name(self) -> str:
        return os.path.basename(self.path)

    def message(self, name: str) -> MsgPlan | None:
        return next((m for m in self.messages if m.name == name), None)

    @property
    def removed(self) -> list[MsgPlan]:
        return [m for m in self.messages if m.action == REMOVE]

    @property
    def changed(self) -> bool:
        """Something to write: merged nodes, moved or changed messages."""
        return bool(self.moved) or self.new_nodes != self.nodes or any(
            m.action not in (SAME, STAY) for m in self.messages)


def _bu_nodes(segs) -> list[str]:
    for s in segs:
        if s.kind == "BU":
            return _split(_BU.match(s.text).group(2))
    return []


def output_path(path: str, output_dir: str = "", suffix: str = "_merged") -> str:
    stem, ext = os.path.splitext(os.path.basename(path))
    folder = output_dir or os.path.dirname(os.path.abspath(path))
    return os.path.abspath(os.path.join(folder, stem + suffix + (ext or ".dbc")))


NM_ATTRIBUTES = ("NmAsrMessage", "NmMessage")
ECU_ATTRIBUTE = "ECU"


def _message_flags(segs, names=NM_ATTRIBUTES) -> set[int]:
    """Ids of the messages where one of the yes/no message attributes *names* is yes."""
    choices, default, value = {}, {}, {}
    for s in segs:
        if s.kind != "STMT":
            continue
        m = re.match(r'BA_DEF_\s+BO_\s+"(\w+)"\s+ENUM\s+(.*?);', s.text, re.S)
        if m and m.group(1) in names:
            choices[m.group(1)] = re.findall(r'"([^"]*)"', m.group(2))
        m = re.match(r'BA_DEF_DEF_\s+"(\w+)"\s+(.*?);', s.text, re.S)
        if m and m.group(1) in names:
            default[m.group(1)] = m.group(2).strip().strip('"')
        m = re.match(r'BA_\s+"(\w+)"\s+BO_\s+(\d+)\s+(.*?);', s.text, re.S)
        if m and m.group(1) in names:
            value[(m.group(1), int(m.group(2)))] = m.group(3).strip().strip('"')

    def yes(attr, raw):
        if raw is None:
            return False
        ch = choices.get(attr)
        if ch and raw.isdigit() and int(raw) < len(ch):
            raw = ch[int(raw)]
        return raw.strip().lower() in ("yes", "true", "1")
    ids = {s.msg for s in segs if s.kind == "BO"}
    return {i for i in ids if any(yes(a, value.get((a, i), default.get(a))) for a in names)}


def plan_dbc(path: str, groups: dict, keep=(), remove=(), output: str | None = None,
             src: DbcText | None = None) -> DbcPlan:
    """What merging *groups* ({new node: [members]}) changes in the DBC file *path* (its text *src*)."""
    src = src or read(path)
    segs = segments(src.text)
    mapping = {m: g for g, members in groups.items() for m in members}
    nodes = _bu_nodes(segs)
    p = DbcPlan(path=src.path, output=output or output_path(path), src=src, segs=segs, nodes=nodes,
                new_nodes=_uniq(mapping.get(x, x) for x in nodes), groups=groups)
    for g in groups:
        if g in nodes and g not in mapping:
            p.errors.append(f"{p.name}: the new node {g} is already a node of the file (not merged)")
    tx_bu = {}
    for s in segs:
        if s.kind == "STMT" and s.word == "BO_TX_BU_":
            m = _TX_BU.match(s.text)
            if m:
                tx_bu[s.msg] = [x for x in _split(m.group(2)) if x not in DUMMIES]
    by_id = {}
    for s in segs:
        if s.kind == "BO":
            m = _BO.match(s.text)
            mp = MsgPlan(name=m.group(4), raw_id=s.msg, senders=[], receivers=[])
            mp.senders = _uniq(([m.group(8)] if m.group(8) not in DUMMIES else []) + tx_bu.get(s.msg, []))
            by_id[s.msg] = mp
            p.messages.append(mp)
        elif s.kind == "SG":
            m = _SG.match(s.text)
            if m and s.msg in by_id:
                by_id[s.msg].signals.append(Sig(m.group(2), [x for x in _split(m.group(5)) if x not in DUMMIES]))
    keep, remove = set(keep), set(remove)
    for mp in p.messages:
        mp.receivers = _uniq(r for sg in mp.signals for r in sg.receivers)
        mp.new_senders = _uniq(mapping.get(x, x) for x in mp.senders)
        own = mp.new_senders[0] if len(mp.new_senders) == 1 else None
        for sg in mp.signals:
            sg.new_receivers = [r for r in _uniq(mapping.get(x, x) for x in sg.receivers) if r != own]
        mp.new_receivers = _uniq(r for sg in mp.signals for r in sg.new_receivers)
        mp.internal = bool(own in groups and mp.receivers and not mp.new_receivers)
        if mp.internal:
            mp.note = f"internal: {', '.join(mp.senders)} -> {', '.join(mp.receivers)} (all in {own})"
            if mp.name in keep:
                mp.action, mp.by_hand = KEEP, True
                mp.note += "; kept by hand, without receivers"
            else:
                mp.action = REMOVE
        elif mp.name in remove:
            mp.action, mp.by_hand, mp.note = REMOVE, True, "removed by hand"
        elif mp.new_senders != mp.senders or mp.new_receivers != mp.receivers:
            mp.action = CHANGE
            lost = mp.lost
            if lost:
                mp.note = (f"{len(lost)} signal(s) only for {own}, now without receiver: "
                           + ", ".join(lost[:4]) + (" …" if len(lost) > 4 else ""))
        if len(mp.new_senders) > 1 and any(x in mapping for x in mp.senders):
            mp.note = (mp.note + "; " if mp.note else "") + "several transmitters: receivers kept"
    # a node with CAN NM sends exactly one NM message (the Vector DBC converter refuses more): the NM message of
    # the first member that has one is kept
    nm_ids = _message_flags(segs)
    for mp in p.messages:
        mp.nm = mp.raw_id in nm_ids
    for g, members in groups.items():
        nms = [mp for mp in p.messages if mp.nm and mp.new_senders == [g] and mp.action != REMOVE]
        if len(nms) < 2:
            continue
        rank = {m: i for i, m in enumerate(members)}
        nms.sort(key=lambda x: min(rank.get(s, len(rank)) for s in x.senders))
        for mp in nms[1:]:
            mp.extra_nm = True
            why = f"NM message of {', '.join(mp.senders)}: {g} sends one NM message ({nms[0].name} is kept)"
            if mp.name in keep:
                mp.action, mp.by_hand = KEEP, True
                mp.note = why + "; kept by hand"
                p.warnings.append(f"{p.name}: {g} sends {len(nms)} NM messages; the Vector DBC converter (DaVinci "
                                  "import) refuses that")
            else:
                mp.action, mp.by_hand, mp.note = REMOVE, mp.name in remove, why
    first: dict[tuple, tuple[str, str]] = {}       # node attributes: (attribute, group) -> (member, value)
    ecu_of: dict[str, str] = {}                     # member -> its "ECU" attribute
    for s in segs:
        m = _BA_BU.match(s.text) if s.kind == "STMT" and s.word == "BA_" else None
        if m and m.group(3) in mapping:
            key, value = (m.group(2), mapping[m.group(3)]), m.group(5).strip()
            if key[0] == ECU_ATTRIBUTE:
                ecu_of[m.group(3)] = value.strip('"')
                continue
            if key not in first:
                first[key] = (m.group(3), value)
            elif first[key][1] != value:
                p.warnings.append(f"{p.name}: node attribute {key[0]} of {key[1]}: {first[key][0]} = "
                                  f"{first[key][1]} is kept, {m.group(3)} = {value} is dropped")
    # "ECU" (the Vector converter names the ECU instance after it, else after the node): members of different ECUs
    # -> the new node's name
    for g, members in groups.items():
        here = [x for x in members if x in nodes]
        ecus = _uniq(ecu_of.get(x) or x for x in here)
        if len(ecus) > 1 and any(x in ecu_of for x in here):
            p.ecu_values[g] = g
            p.infos.append(f"{p.name}: {g} joins the ECUs {', '.join(ecus)}: its {ECU_ATTRIBUTE} attribute is "
                           f"\"{g}\" (DaVinci ECU instance)")
    return p


@dataclass
class MergePlan:
    dbcs: list[DbcPlan]
    groups: dict
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors and not any(d.errors for d in self.dbcs)


def check_groups(groups: dict) -> list[str]:
    errs, owner = [], {}
    for g, members in groups.items():
        if not NAME_RE.fullmatch(g or ""):
            errs.append(f"'{g}' is not a node name (letters, digits, _; not starting with a digit)")
        if len(members) < 1:
            errs.append(f"{g} has no member")
        for m in members:
            if m in owner:
                errs.append(f"{m} is in {owner[m]} and in {g}")
            owner[m] = g
    for g in groups:
        if g in owner and owner[g] != g:
            errs.append(f"{g} is a new node and a member of {owner[g]}")
    return errs


def _same_file(a: str, b: str) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def make_plan(dbcs, groups: dict, keep=(), remove=(), output_dir: str = "", suffix: str = "_merged",
              moves: dict | None = None, gateway: str = "", move_msgs: dict | None = None) -> MergePlan:
    """*moves*: {node or new node: DBC file of its new channel}; *gateway*: node that sends / receives the moved
    messages for the other nodes there ('' = the node in both files, '*' = the original nodes); *move_msgs*:
    {message: moved or not} by hand."""
    from .move import move_into
    groups = {g: list(m) for g, m in groups.items() if m}
    moves = {k: v for k, v in (moves or {}).items() if v}
    mp = MergePlan(dbcs=[], groups=groups, errors=check_groups(groups))
    for key, target in moves.items():
        if not any(_same_file(target, p) for p in dbcs):
            mp.errors.append(f"{key} moves to {os.path.basename(target)}, which is not in the list of DBC files")
    texts = {}
    for path in dbcs:
        texts[os.path.normcase(os.path.abspath(path))] = read(path)
    outs = {}
    for path in dbcs:
        out = output_path(path, output_dir, suffix)
        if os.path.normcase(out) == os.path.normcase(os.path.abspath(path)):
            mp.errors.append(f"{os.path.basename(path)}: the new file would overwrite it (set a suffix or another "
                             "output folder)")
        if os.path.normcase(out) in outs:
            mp.errors.append(f"{os.path.basename(path)} and {outs[os.path.normcase(out)]} have the same output {out}")
        outs[os.path.normcase(out)] = os.path.basename(path)
        src = texts[os.path.normcase(os.path.abspath(path))]
        # a node moved to another file is not merged here; nodes moved here bring their messages along
        here = {g: m for g, m in groups.items() if g not in moves or _same_file(moves[g], path)}
        nodes = [n for key, t in moves.items() if _same_file(t, path) for n in groups.get(key, [key])]
        res = None
        if nodes:
            others = [t for k, t in texts.items() if k != os.path.normcase(os.path.abspath(path))]
            res = move_into(src, others, nodes, gateway, move_msgs)
            src = DbcText(src.path, res.text, src.encoding, src.bom)
        d = plan_dbc(path, here, keep, remove, out, src=src)
        if res is not None:
            _moved_rows(d, res)
        mp.dbcs.append(d)
    present = {n for d in mp.dbcs for n in d.nodes}
    for g, members in groups.items():
        missing = [m for m in members if m not in present]
        if missing:
            mp.warnings.append(f"{g}: {', '.join(missing)} not in any DBC file")
    names = {m.name for d in mp.dbcs for m in d.messages}
    for n in sorted(set(keep) | set(remove)):
        if n not in names:
            mp.warnings.append(f"message {n} (kept / removed by hand) is not in the DBC files")
    return mp


def _moved_rows(d: DbcPlan, res):
    """Messages moved into the file of *d*: where they come from; rows for those not moved."""
    d.added_nodes = list(res.added_nodes)
    d.warnings += res.warnings
    d.infos += res.notes
    for m in d.messages:
        info = res.infos.get(m.name)
        if info is None or not info.written or info.raw_id != m.raw_id:
            continue
        d.moved.append(m.name)
        m.moved_from, m.was_senders, m.was_receivers = info.source, info.senders, info.receivers
        m.move_default, m.by_hand = info.default, m.by_hand or info.by_hand
        if m.action in (SAME, CHANGE):
            m.action = MOVE
        m.note = info.note + ("; " + m.note if m.note else "")
    for info in res.infos.values():
        if not info.written:
            d.messages.append(MsgPlan(name=info.name, raw_id=info.raw_id, senders=info.senders,
                                      receivers=info.receivers, action=STAY, by_hand=info.by_hand, note=info.note,
                                      moved_from=info.source, absent=True, conflict=info.conflict,
                                      move_default=info.default))


# ----------------------------------------------------------------------------------------------- writing
def _node_stmt_key(s: Seg):
    """(attribute, node, rest) of a node statement, else None."""
    if s.word == "BA_":
        m = _BA_BU.match(s.text)
        if m:
            return "BA", m.group(2), m.group(3)
    if s.word == "CM_":
        m = _CM_BU.match(s.text)
        if m:
            return "CM", "", m.group(2)
    return None


def render(p: DbcPlan, groups: dict) -> str:
    """New text of the DBC file of *p*."""
    mapping = {m: g for g, members in groups.items() for m in members}
    gone = {m.raw_id for m in p.messages if m.action == REMOVE and not m.absent}
    plans = {m.raw_id: m for m in p.messages if not m.absent}
    out: list[str] = []
    seen_attr: set = set()                          # (attribute, group) already written
    comments: dict[str, list[tuple[str, str]]] = {}
    comment_at: dict[str, int] = {}
    seen_rel: set = set()
    dropped = False
    for s in p.segs:
        if s.msg is not None and s.msg in gone:
            dropped = True
            continue
        if dropped and s.kind == "TEXT" and not s.text.strip() and (not out or not (out[-1] or "x").strip()):
            continue                        # empty line after something removed, when one is already written
        dropped = False
        if s.kind == "BU":
            m = _BU.match(s.text)
            names = _split(m.group(2))
            new = _uniq(mapping.get(x, x) for x in names)
            out.append(s.text if new == names else m.group(1) + " ".join(new) + m.group(3) + m.group(4))
        elif s.kind == "BO":
            m = _BO.match(s.text)
            snd = m.group(8)
            new = mapping.get(snd, snd)
            out.append(s.text if new == snd else "".join(m.group(1, 2, 3, 4, 5, 6, 7)) + new + m.group(9))
        elif s.kind == "SG":
            m = _SG.match(s.text)
            mp = plans.get(s.msg)
            sig = next((x for x in mp.signals if x.name == m.group(2)), None) if (m and mp) else None
            if sig is None:
                out.append(s.text)
                continue
            old = _split(m.group(5))
            new = sig.new_receivers or [DUMMY]
            if new == old or (not sig.receivers and not sig.new_receivers):
                out.append(s.text)
            else:
                out.append(m.group(1) + m.group(2) + m.group(3) + (m.group(4) or " ") + ",".join(new)
                           + m.group(6) + m.group(7))
        elif s.kind == "STMT":
            out.append(_statement(s, mapping, p, seen_attr, comments, comment_at, seen_rel, len(out)))
        else:
            out.append(s.text)
    nl = "\r\n" if "\r\n" in p.src.text else "\n"
    for g, items in comments.items():              # node comments of the members, joined
        if len(items) > 1:
            i = comment_at[g]
            m = _CM_BU.match(out[i])
            out[i] = m.group(1) + g + m.group(3) + nl.join(f"{member}: {c}" for member, c in items) + m.group(5)
    return "".join(x for x in out if x is not None)


def _statement(s: Seg, mapping, p: DbcPlan, seen_attr, comments, comment_at, seen_rel, index):
    if s.word == "BA_":
        m = _BA_BU.match(s.text)
        if m and m.group(3) in mapping:
            g = mapping[m.group(3)]
            if (m.group(2), g) in seen_attr:            # the first member's value is kept (see plan_dbc)
                return None
            seen_attr.add((m.group(2), g))
            value = f'"{p.ecu_values[g]}"' if m.group(2) == ECU_ATTRIBUTE and g in p.ecu_values else m.group(5)
            return m.group(1) + g + m.group(4) + value + m.group(6)
        return s.text
    if s.word == "CM_":
        m = _CM_BU.match(s.text)
        if m and m.group(2) in mapping:
            node, g = m.group(2), mapping[m.group(2)]
            comments.setdefault(g, []).append((node, m.group(4)))
            if g in comment_at:
                return None
            comment_at[g] = index
            return m.group(1) + g + m.group(3) + m.group(4) + m.group(5)
        return s.text
    if s.word == "BA_REL_":
        m = _BA_REL.match(s.text)
        if m and m.group(3) in mapping:
            g = mapping[m.group(3)]
            rel = re.match(r"SG_\s+(\d+)\s+(\w+)", m.group(5))
            mp = next((x for x in p.messages if rel and x.raw_id == int(rel.group(1))), None)
            sig = next((x for x in mp.signals if x.name == rel.group(2)), None) if mp else None
            if sig is not None and g not in sig.new_receivers:
                return None                     # node-signal value of a node that no longer receives it
            key = (m.group(2), g, re.sub(r"\s+", " ", m.group(5)))
            if key in seen_rel:
                return None
            seen_rel.add(key)
            return m.group(1) + g + m.group(4) + m.group(5) + m.group(6)
        return s.text
    if s.word == "BO_TX_BU_":
        m = _TX_BU.match(s.text)
        if m:
            old = _split(m.group(2))
            new = _uniq(mapping.get(x, x) for x in old)
            return s.text if new == old else m.group(1) + ",".join(new) + m.group(3)
        return s.text
    if s.word == "EV_":
        m = _EV.match(s.text)
        if m:
            old = _split(m.group(2))
            new = _uniq(mapping.get(x, x) for x in old)
            return s.text if new == old else m.group(1) + ",".join(new) + m.group(3)
    return s.text


def write(p: DbcPlan, groups: dict | None = None, output: str | None = None) -> str:
    out = os.path.abspath(output or p.output)
    if os.path.normcase(out) == os.path.normcase(p.path):
        raise MergeError(f"{p.name}: the new file must not overwrite the DBC file")
    text = render(p, p.groups if groups is None else groups)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "wb") as fh:
        fh.write(p.src.bom + text.encode(p.src.encoding, errors="replace"))
    return out


CHANGE_COLUMNS = ("DBC", "Message", "CAN id", "Action", "From (before)", "From (after)", "To (before)", "To (after)",
                  "Note")


def change_rows(p: DbcPlan) -> list[tuple]:
    rows = []
    for m in p.messages:
        if m.action == SAME:
            continue
        senders, receivers = m.before
        rows.append((p.name, m.name, m.id_text, m.action, ", ".join(senders) or DUMMY,
                     "" if m.absent else ", ".join(m.new_senders) or DUMMY, ", ".join(receivers) or DUMMY,
                     "" if not m.written else (", ".join(m.new_receivers) or DUMMY), m.note))
    return rows


def write_changes(p: DbcPlan, out: str) -> str:
    path = os.path.splitext(out)[0] + "_changes.csv"
    with open(path, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh, delimiter=";")
        w.writerow(CHANGE_COLUMNS)
        w.writerows(change_rows(p))
    return path


@dataclass
class WriteResult:
    dbc: str
    output: str
    changes: str
    removed: list[str]
    changed: int
    warnings: list[str]
    infos: list[str] = field(default_factory=list)
    check: str = ""             # problem found when the new file is read back ('' = none)
    moved: list[str] = field(default_factory=list)
    skipped: bool = False       # nothing changes in the file: not written


def check_file(path: str, expect_removed=(), expect_nodes=()) -> str:
    """Read the new DBC back (cantools, when installed): '' or what is wrong."""
    try:
        from ..dbcread import load
    except ImportError:                     # pragma: no cover
        return ""
    try:
        db = load(path)
    except RuntimeError as exc:
        if "cantools" in str(exc):
            return ""
        return str(exc)
    names = {m.name for m in db.messages}
    bad = [n for n in expect_removed if n in names]
    if bad:
        return "still contains " + ", ".join(bad)
    missing = [n for n in expect_nodes if n not in db.nodes]
    if missing:
        return "has no node " + ", ".join(missing)
    return ""


def write_all(plan: MergePlan, check: bool = True) -> list[WriteResult]:
    if not plan.ok:
        raise MergeError("\n".join(plan.errors + [e for d in plan.dbcs for e in d.errors]))
    res = []
    for d in plan.dbcs:
        groups = plan.groups if d.groups is None else d.groups
        if not d.changed:
            res.append(WriteResult(dbc=d.path, output="", changes="", removed=[], changed=0,
                                   warnings=list(d.warnings), infos=list(d.infos), skipped=True))
            continue
        out = write(d, groups)
        r = WriteResult(dbc=d.path, output=out, changes=write_changes(d, out), removed=[m.name for m in d.removed],
                        changed=sum(1 for m in d.messages if m.action in (CHANGE, KEEP)), warnings=list(d.warnings),
                        infos=list(d.infos), moved=list(d.moved))
        if check:
            present = [g for g in groups if g in d.new_nodes]
            r.check = check_file(out, r.removed, present)
        res.append(r)
    return res
