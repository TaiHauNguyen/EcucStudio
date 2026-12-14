"""Read a CAN database (DBC) into the small model the gateway generator needs."""
from __future__ import annotations

import codecs
import os
import re
from dataclasses import dataclass, field

# placeholder node Vector tools write for "no receiver"
DUMMY_NODES = {"Vector__XXX", "VECTOR__XXX"}


@dataclass
class Signal:
    name: str
    start: int                  # DBC start bit (= AUTOSAR START-POSITION, as Vector's converter does)
    length: int                 # bits
    little_endian: bool
    signed: bool = False
    is_float: bool = False
    initial: float = 0          # raw initial value (GenSigStartValue)
    receivers: list[str] = field(default_factory=list)
    multiplexed: bool = False   # multiplexor or multiplexed signal
    mux_ids: tuple = ()         # multiplexed signal: the multiplexer values it is sent with (() for the others)
    send_type: str | None = None
    comment: str | None = None
    # receiving node -> GenSigTimeoutTime (ms) of the node (attribute of the node / signal relation, BA_REL_), as the
    # Vector converter writes it in the node's signal port (TIMEOUT, in s)
    timeouts: dict[str, int] = field(default_factory=dict)


@dataclass
class Message:
    name: str
    can_id: int
    extended: bool
    fd: bool
    length: int                 # bytes
    cycle_ms: int | None = None
    send_type: str | None = None
    senders: list[str] = field(default_factory=list)
    receivers: list[str] = field(default_factory=list)
    signals: list[Signal] = field(default_factory=list)
    nm: bool = False
    diag: bool = False
    comment: str | None = None
    il_support: bool = True     # GenMsgILSupport: No -> the Vector converter imports it without PDU triggering

    @property
    def multiplexed(self) -> bool:
        return any(s.multiplexed for s in self.signals)

    @property
    def id_text(self) -> str:
        return f"0x{self.can_id:08X}" if self.extended else f"0x{self.can_id:03X}"


@dataclass
class Database:
    path: str
    name: str
    baudrate: int | None = None
    fd_baudrate: int | None = None
    fd_bus: bool = False
    nodes: list[str] = field(default_factory=list)
    messages: list[Message] = field(default_factory=list)
    node_ecus: dict[str, str] = field(default_factory=dict)     # node -> its "ECU" attribute (one ECU, several buses)

    def ecu_of(self, node: str) -> str:
        """ECU of *node* as the Vector DBC converter names it: the node's "ECU" attribute, else the node."""
        return self.node_ecus.get(node) or node

    def node_messages(self, node: str) -> tuple[list[Message], list[Message]]:
        """(received, transmitted) messages of *node*."""
        rx, tx = [], []
        for m in self.messages:
            if node in m.senders:
                tx.append(m)
            elif node in m.receivers:
                rx.append(m)
        return rx, tx

    @property
    def has_fd(self) -> bool:
        return self.fd_bus or any(m.fd for m in self.messages)


def _attr(owner, defs, name, default=None):
    """Value of DBC attribute *name* of *owner* (cantools object), enum values as text."""
    attrs = getattr(getattr(owner, "dbc", None), "attributes", None) or {}
    a = attrs.get(name)
    if a is not None:
        value, definition = a.value, a.definition
    else:
        definition = defs.get(name)
        if definition is None:
            return default
        value = definition.default_value
    if value is None:
        return default
    choices = getattr(definition, "choices", None)
    if choices and isinstance(value, int) and 0 <= value < len(choices):
        return choices[value]
    return value


def _yes(v) -> bool:
    return str(v).strip().lower() in ("yes", "true", "1")


def _int(v):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return None


def read_text(path: str) -> str:
    """DBC text with the encoding detected: a BOM (UTF-8 / UTF-16, written by some editors and export tools),
    else UTF-8, else the Windows code page Vector tools use (cp1252)."""
    with open(path, "rb") as fh:
        raw = fh.read()
    if raw.startswith(codecs.BOM_UTF8):
        return raw[len(codecs.BOM_UTF8):].decode("utf-8", errors="replace")
    if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return raw.decode("utf-16", errors="replace")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")


INDEPENDENT_SIG_MSG = 3221225472      # 0xC0000000: CANdb++ pseudo message VECTOR__INDEPENDENT_SIG_MSG
_STATEMENT = re.compile(r'^(?:VAL_|CM_\s+(?:SG_|BO_)|BA_\s+"[^"]*"\s+(?:SG_|BO_)|SIG_VALTYPE_|BO_TX_BU_|SG_MUL_VAL_)'
                        r'\s+(\d+)\s+(\S+)?')


def _statement_end(text: str, i: int) -> int:
    """Index after the ';' that ends the statement starting at *i* (a ';' inside quotes does not count)."""
    quoted = False
    while i < len(text):
        c = text[i]
        if c == "\\" and quoted:
            i += 2
            continue
        if c == '"':
            quoted = not quoted
        elif c == ";" and not quoted:
            return i + 1
        i += 1
    return i


def sanitize(text: str) -> str:
    """DBC text without what some cantools versions refuse ("unused VAL_ entries"): the pseudo message
    VECTOR__INDEPENDENT_SIG_MSG (signals that belong to no frame) with every statement about it, and VAL_
    entries of a message or signal that does not exist. The frames themselves are not touched."""
    signals: dict[int, set[str]] = {}
    current = None
    for line in text.splitlines():
        m = re.match(r"\s*BO_\s+(\d+)\s", line)
        if m:
            current = int(m.group(1))
            signals.setdefault(current, set())
            continue
        m = re.match(r"\s+SG_\s+(\w+)", line)
        if m and current is not None:
            signals[current].add(m.group(1))
        elif line.strip() and not line[:1].isspace():
            current = None
    out, i, n = [], 0, len(text)
    while i < n:
        j = text.find("\n", i)
        j = n if j < 0 else j + 1
        line = text[i:j]
        m = re.match(r"BO_\s+(\d+)\s", line)
        if m and int(m.group(1)) == INDEPENDENT_SIG_MSG:
            i = j                       # the BO_ line and its SG_ lines
            while i < n:
                k = text.find("\n", i)
                k = n if k < 0 else k + 1
                if not re.match(r"\s+SG_\s", text[i:k]):
                    break
                i = k
            continue
        m = _STATEMENT.match(line)
        if m:
            msg = int(m.group(1))
            drop = msg == INDEPENDENT_SIG_MSG
            if not drop and line.startswith("VAL_"):
                drop = msg not in signals or (m.group(2) or "") not in signals[msg]
            if drop:
                end = _statement_end(text, i)
                k = text.find("\n", end)
                i = n if k < 0 else k + 1
                continue
        out.append(line)
        i = j
    return "".join(out)


_DBNAME = re.compile(r'^[ \t]*BA_[ \t]+"DBName"[ \t]+"([^"]*)"[ \t]*;', re.M)


def bus_name(path: str) -> str:
    """Bus name of a DBC file (attribute DBName, else the file name) without reading the whole database."""
    m = _DBNAME.search(read_text(path))
    return (m.group(1).strip() if m else "") or os.path.splitext(os.path.basename(path))[0]


def load(path: str) -> Database:
    try:
        import cantools
    except ImportError as exc:     # pragma: no cover - depends on the installation
        raise RuntimeError("Reading DBC files needs the 'cantools' package: pip install cantools") from exc
    text = sanitize(read_text(path))
    try:
        db = cantools.database.load_string(text, database_format="dbc", strict=False)
    except Exception as exc:       # cantools raises its own ParseError types
        raise RuntimeError(f"{os.path.basename(path)} is not a valid DBC file: {exc}") from None
    defs = dict(getattr(db.dbc, "attribute_definitions", {}) or {}) if db.dbc else {}
    name = _attr(db, defs, "DBName") or os.path.splitext(os.path.basename(path))[0]
    bus_type = str(_attr(db, defs, "BusType", "") or "")
    baud = None
    for key in ("Baudrate", "BaudRate", "Bitrate"):
        baud = _int(_attr(db, defs, key))
        if baud:
            break
    fd_baud = None
    for key in ("BaudrateCANFD", "BaudRateCANFD", "DataBaudrate", "FDBaudrate", "BitrateFD"):
        fd_baud = _int(_attr(db, defs, key))
        if fd_baud:
            break
    out = Database(path=os.path.abspath(path), name=str(name), baudrate=baud, fd_baudrate=fd_baud,
                   fd_bus="FD" in bus_type.upper().replace(" ", ""),
                   nodes=[n.name for n in db.nodes if n.name not in DUMMY_NODES])
    for n in db.nodes:
        ecu = str(_attr(n, defs, "ECU", "") or "").strip()
        if ecu and n.name not in DUMMY_NODES:
            out.node_ecus[n.name] = ecu
    rel = getattr(db.dbc, "relation_attributes", None) if db.dbc else None
    rel_signals = getattr(rel, "node_signal_relations", None) or {}
    rel_defs = (getattr(db.dbc, "relation_attribute_definitions", None) or {}) if db.dbc else {}
    tdef = rel_defs.get("GenSigTimeoutTime")
    tdefault = _int(getattr(tdef, "default_value", None)) if tdef is not None else None
    for m in db.messages:
        sigs = []
        # relation attributes are kept by the frame id of the DBC file (bit 31 set for an extended frame)
        rel_msg = rel_signals.get(m.frame_id | (0x80000000 if m.is_extended_frame else 0)) or \
            rel_signals.get(m.frame_id) or {}
        for s in m.signals:
            raw_init = getattr(s, "raw_initial", None)
            if raw_init is None:
                raw_init = 0
            sigs.append(Signal(
                name=s.name, start=int(s.start), length=int(s.length),
                little_endian=(s.byte_order == "little_endian"), signed=bool(s.is_signed),
                is_float=bool(getattr(s, "is_float", False)), initial=raw_init,
                receivers=[r for r in (s.receivers or []) if r not in DUMMY_NODES],
                multiplexed=bool(s.is_multiplexer or s.multiplexer_ids),
                mux_ids=tuple(s.multiplexer_ids or ()),
                send_type=_attr(s, defs, "GenSigSendType"), comment=_comment(s.comment),
                timeouts=_timeouts(rel_msg.get(s.name) or {}, s.receivers or [], tdefault)))
        receivers = sorted({r for s in sigs for r in s.receivers} |
                           {r for r in (m.receivers or []) if r not in DUMMY_NODES})
        cycle = m.cycle_time if m.cycle_time else _int(_attr(m, defs, "GenMsgCycleTime"))
        out.messages.append(Message(
            name=m.name, can_id=int(m.frame_id), extended=bool(m.is_extended_frame), fd=bool(m.is_fd),
            length=int(m.length), cycle_ms=cycle or None, send_type=m.send_type or _attr(m, defs, "GenMsgSendType"),
            senders=[x for x in (m.senders or []) if x not in DUMMY_NODES], receivers=receivers, signals=sigs,
            nm=_yes(_attr(m, defs, "NmAsrMessage", "No")) or _yes(_attr(m, defs, "NmMessage", "No")),
            diag=any(_yes(_attr(m, defs, a, "No")) for a in ("DiagRequest", "DiagResponse", "DiagState",
                                                              "DiagUudtResponse", "DiagUUDTResponse")),
            comment=_comment(m.comment),
            il_support=str(_attr(m, defs, "GenMsgILSupport", "Yes")).strip().lower() not in ("no", "0", "false")))
    out.messages.sort(key=lambda x: (x.extended, x.can_id))
    return out


def _timeouts(by_node, receivers, default) -> dict[str, int]:
    """Receiving node -> its GenSigTimeoutTime (ms): the value of the node / signal relation, else the default of the
    relation attribute (when it is defined)."""
    out = {}
    for r in receivers:
        if r in DUMMY_NODES:
            continue
        a = (by_node.get(r) or {}).get("GenSigTimeoutTime")
        v = _int(getattr(a, "value", None)) if a is not None else default
        if v is not None:
            out[r] = v
    return out


def _comment(c):
    if c is None:
        return None
    if isinstance(c, dict):        # multilingual comments
        return next(iter(c.values()), None)
    return str(c)
