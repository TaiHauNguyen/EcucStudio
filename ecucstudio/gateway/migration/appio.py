"""Signals the software of the HPC uses (its BSW IO list, Excel): with that list the HPC gets only the messages of the
old network that carry one of them; without it every message the old gateway received goes to the HPC.

The list: sheet SWC_INF, one row per port, a header row with the column names. Read: Type (CAN / LIN / IoHwAb ...),
Description (the signal name in the DBC files), Status (ADD = the HPC software uses it), TxEcu (sending node) and
RxEcu (receiving nodes in the DBC files, among them the old gateway node of the bus). Other columns are not read.

A signal name leads to the message(s) of the old network that carry it (match): the message a node sends on its bus
and the copies the old gateway routed. A name in messages of several flows: the flows whose bus has an old gateway
node named in RxEcu, then the ones TxEcu sends, else all of them.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

from . import asis

SHEET = "SWC_INF"
USED = "ADD"
CAN, LIN = "CAN", "LIN"


def _key(text) -> str:
    return re.sub(r"[^a-z0-9]", "", str(text or "").lower())


def _cell(v) -> str:
    return "" if v is None else str(v).strip()


def _names(text: str) -> list[str]:
    return [x.strip() for x in re.split(r"[,;\s/]+", text or "") if x.strip()]


@dataclass
class AppSignal:
    signal: str                     # Description: the signal name in the DBC files
    kind: str                       # CAN | LIN | the Type text (IoHwAb ...)
    tx: str = ""                    # TxEcu
    rx: list[str] = field(default_factory=list)     # RxEcu
    row: int = 0                    # Excel row


@dataclass
class AppList:
    path: str
    sheet: str
    signals: list[AppSignal] = field(default_factory=list)     # rows with status ADD
    rows: int = 0                                              # rows read


def read(path: str) -> AppList:
    """The rows with status ADD of sheet SWC_INF of the BSW IO list *path* (.xlsx / .xlsm)."""
    try:
        from openpyxl import load_workbook
    except ImportError as exc:      # pragma: no cover - depends on the installation
        raise RuntimeError("Reading the BSW IO list needs the 'openpyxl' package: pip install openpyxl") from exc
    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        name = next((n for n in wb.sheetnames if _key(n) == _key(SHEET)), None)
        if name is None:
            raise ValueError(f"{os.path.basename(path)} has no sheet {SHEET} (sheets: {', '.join(wb.sheetnames)})")
        out = AppList(os.path.abspath(path), name)
        cols: dict = {}
        for i, row in enumerate(wb[name].iter_rows(values_only=True), start=1):
            cells = [_cell(v) for v in row]
            if not cols:
                keys = [_key(c) for c in cells]
                if "description" in keys and "status" in keys:
                    cols = {k: keys.index(k) for k in ("type", "description", "status", "txecu", "rxecu") if k in keys}
                elif i >= 30:
                    raise ValueError(f"{os.path.basename(path)}, sheet {name}: no header row with the columns "
                                     f"Description and Status")
                continue
            get = lambda k: cells[cols[k]] if k in cols and cols[k] < len(cells) else ""   # noqa: E731
            if not any(cells):
                continue
            out.rows += 1
            if get("status").upper() != USED or not get("description"):
                continue
            t = get("type")
            kind = CAN if "CAN" in t.upper() else LIN if "LIN" in t.upper() else t
            out.signals.append(AppSignal(get("description"), kind, get("txecu"), _names(get("rxecu")), i))
        if not cols:
            raise ValueError(f"{os.path.basename(path)}, sheet {name}: no header row with the columns Description and "
                             f"Status")
        return out
    finally:
        wb.close()


@dataclass
class AppUse:
    """The messages of the old network the HPC software uses (an AppList matched with the flows)."""
    source: AppList
    flows: dict = field(default_factory=dict)       # id(flow) -> [signal names the HPC software uses]
    rows: list[tuple] = field(default_factory=list)     # APP_COLUMNS
    missing: list[str] = field(default_factory=list)    # CAN signals in no DBC file
    own: list[str] = field(default_factory=list)        # signals of messages the old gateway sends (the HPC now)
    other: list[str] = field(default_factory=list)      # LIN signals (not applied)

    def summary(self) -> str:
        n = len({s.signal.lower() for s in self.source.signals if s.kind == CAN})
        return (f"HPC software ({os.path.basename(self.source.path)}): {n} CAN signal(s) with status {USED} -> "
                f"{len(self.flows)} message(s) of the old network go to the HPC"
                + (f"; {len(self.missing)} not in the DBC files" if self.missing else "")
                + (f"; {len(self.other)} LIN signal(s) not applied" if self.other else ""))


APP_COLUMNS = ("Signal", "Type", "TxEcu", "RxEcu", "Message", "From", "Note")


def _flow_messages(rep: asis.FlowReport, f: asis.Flow) -> list[tuple]:
    """(bus, message) of flow *f*: on its bus and the copies the old gateway routed (whole messages)."""
    out = [(f.origin_bus, f.message)]
    out += [(h.dst_bus, h.dst_msg) for h in f.hops if h.kind != asis.SIGNAL and not h.external]
    return list(dict.fromkeys(out))


def match(rep: asis.FlowReport, app: AppList) -> AppUse:
    """Which flows of *rep* carry the signals of *app* (CAN signals only)."""
    use = AppUse(app)
    index: dict = {}                    # signal name -> [(flow, bus, message)]
    for f in rep.flows:
        if f.origin_kind != asis.CAN or f.kind != asis.APP:
            continue
        for bus, name in _flow_messages(rep, f):
            b = rep.bus(bus)
            m = next((x for x in b.db.messages if x.name == name), None) if b is not None else None
            for s in (m.signals if m is not None else []):
                index.setdefault(s.name, []).append((f, bus, name))
    lower: dict = {}
    for k, v in index.items():
        lower.setdefault(k.lower(), []).extend(v)
    gws, seen = set(rep.gateways), set()
    for sig in app.signals:
        if sig.signal.lower() in seen:          # one port per signal is enough
            continue
        seen.add(sig.signal.lower())
        if sig.kind != CAN:
            if sig.kind == LIN:
                use.other.append(sig.signal)
            continue
        hits = index.get(sig.signal) or lower.get(sig.signal.lower()) or []
        note = ""
        if not hits:
            use.missing.append(sig.signal)
            use.rows.append((sig.signal, sig.kind, sig.tx, ", ".join(sig.rx), "", "", "not in the DBC files"))
            continue
        if len({id(f) for f, _b, _m in hits}) > 1:
            rx_gw = set(sig.rx) & gws
            by_rx = [h for h in hits if rx_gw & set((rep.bus(h[1]).gateways if rep.bus(h[1]) else []) or [])]
            hits = by_rx or hits
            by_tx = [h for h in hits if sig.tx and sig.tx in h[0].origin_nodes]
            hits = by_tx or hits
            if len({id(f) for f, _b, _m in hits}) > 1:
                note = "in messages of several senders / buses: all of them"
        flows = list({id(f): f for f, _b, _m in hits}.values())
        if all(f.own for f in flows):
            use.own.append(sig.signal)
            use.rows += [(sig.signal, sig.kind, sig.tx, ", ".join(sig.rx), f"{f.message} ({f.id_text})", f.from_text,
                          "sent by the old gateway: the HPC sends it") for f in flows]
            continue
        for f in flows:
            if f.own:
                continue
            got = use.flows.setdefault(id(f), [])
            if sig.signal not in got:
                got.append(sig.signal)
            use.rows.append((sig.signal, sig.kind, sig.tx, ", ".join(sig.rx), f"{f.message} ({f.id_text})",
                             f.from_text, note))
    return use
