"""Settings of a zonal migration (JSON).

Step 1, the old network: its DBC files (one per bus), the routing table of the old gateway, the gateway node name(s)
(empty = guessed), the routing table column of a bus when its name differs from the bus name and the BSW IO list of
the HPC software (optional: the HPC then gets only the messages whose signals it uses, appio.py).

Step 2, the zonal network: the Ethernet nodes (one HPC, the zonal ECUs), the CAN buses of the new network (each owned
by one Ethernet node, by default made from one old bus with the same name) and where every node of the old network
goes (places): merged into an Ethernet node, on a CAN bus of the new network, or ignored for now. A node without a
place stays on the new bus made from its old bus; an old gateway node is merged into the HPC.

The Ethernet cables between the Ethernet nodes (physical links, one speed for all): by default a ring in the order of
the Ethernet nodes; only the network picture (tab 4) uses them.

The channel ids (header id <channel id><CAN id> of the CAN PDUs on Ethernet), one per bus of the whole network: one per
CAN bus of the new network and one per old bus no new bus is made from (old_channels), because a header id can have
the channel of the old bus its message was sent on in the old network (Com PDUs of merged nodes; CAN -> ETH from a bus
not made from an old bus). They are kept in this file; the user settings only suggest them (take_channels).
"""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field

from ..dbcmerge.config import _rel
from . import asis

KIND = "ecucstudio-migration"
HPC, ZONAL = "hpc", "zonal"
MERGE, BUS, IGNORE = "merge:", "bus:", "ignore"
SPEEDS = (100, 1000, 2500, 5000, 10000)                    # Ethernet cable speeds offered, Mbit/s


def speed_text(mbps: int) -> str:
    return f"{mbps / 1000:g} Gbit/s" if mbps >= 1000 else f"{mbps:g} Mbit/s"


def _channel(v) -> int | None:
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v if 1 <= v <= 255 else None
    from ..nodes import parse_channel
    return parse_channel(v)


@dataclass
class EthNode:
    name: str
    role: str = ZONAL               # HPC | ZONAL


@dataclass
class NewBus:
    name: str
    ecu: str = ""                   # Ethernet node that owns the bus ('' = not chosen yet)
    old: str = ""                   # old bus whose nodes are on this bus unless placed elsewhere
    fd: bool | None = None          # CAN FD bus; None = like its old bus
    channel_id: int | None = None   # CAN channel id 1..255 (header id <channel id><CAN id> of every CAN PDU of the bus
                                    # on Ethernet); None = the one remembered for the name


@dataclass
class MigrationConfig:
    dbcs: list[str] = field(default_factory=list)           # DBC files of the old network
    table: str = ""                                         # routing table of the old gateway (.xlsx / .csv)
    gateways: list[str] = field(default_factory=list)       # gateway node(s) in the DBC files, [] = guessed
    columns: dict = field(default_factory=dict)             # bus -> routing table column, when not found by name
    hpc_io: str = ""                                        # BSW IO list of the HPC software (.xlsx, sheet SWC_INF):
                                                            # the HPC gets only the messages whose signals it uses
                                                            # ('' = everything the old gateway received)
    ethernet: list[EthNode] = field(default_factory=list)   # step 2: HPC + zonal ECUs
    can_buses: list[NewBus] = field(default_factory=list)   # step 2: CAN buses of the new network
    dropped: list[str] = field(default_factory=list)        # old buses that get no new bus of the same name
    old_channels: dict = field(default_factory=dict)        # old bus no new bus is made from -> CAN channel id: the
                                                            # header ids of what was sent on it in the old network
                                                            # keep its channel (rule v3, network channel table)
    places: dict = field(default_factory=dict)              # old node -> "merge:ECU" | "bus:BUS" | "ignore"
    cables: list | None = None                              # Ethernet cables [[a, b], ...]; None = a ring in the
                                                            # order of the Ethernet nodes
    eth_speed: int = 1000                                   # Mbit/s, every Ethernet cable
    path: str = field(default="", repr=False, compare=False)

    def _base(self) -> str:
        return os.path.dirname(os.path.abspath(self.path)) if self.path else os.getcwd()

    def _abs(self, p: str) -> str:
        return p if not p or os.path.isabs(p) else os.path.normpath(os.path.join(self._base(), p))

    def dbc_paths(self) -> list[str]:
        return [self._abs(p) for p in self.dbcs]

    def table_path(self) -> str:
        return self._abs(self.table)

    def hpc_io_path(self) -> str:
        return self._abs(self.hpc_io)

    def analyze(self, cache: dict | None = None) -> asis.FlowReport:
        rep = asis.analyze(self.dbc_paths(), self.table_path(), self.gateways, self.columns, cache)
        if self.hpc_io:
            from . import appio
            try:
                rep.hpc_use = appio.match(rep, appio.read(self.hpc_io_path()))
                rep.infos.append(rep.hpc_use.summary())
            except Exception as exc:        # a file that cannot be read (openpyxl raises its own types): a problem
                rep.hpc_error = f"{type(exc).__name__}: {exc}" if not str(exc) else str(exc)
                rep.problems.append(f"BSW IO list of the HPC software: {rep.hpc_error}")
        return rep

    # ------------------------------------------------------------------ step 2 model
    def eth(self, name: str) -> EthNode | None:
        return next((e for e in self.ethernet if e.name == name), None)

    def hpc(self) -> str:
        return next((e.name for e in self.ethernet if e.role == HPC), "")

    def bus(self, name: str, old_buses=()) -> NewBus | None:
        return next((b for b in self.effective_buses(old_buses) if b.name == name), None)

    def effective_buses(self, old_buses) -> list[NewBus]:
        """The CAN buses of the new network: the ones set, plus one per old bus that no bus is made from yet (same
        name, no owner) unless it was removed."""
        out = list(self.can_buses)
        used = {b.old for b in out} | {b.name for b in out} | set(self.dropped)
        out += [NewBus(n, old=n) for n in old_buses if n not in used]
        return out

    def channel_of(self, b: NewBus, table: dict | None = None) -> int | None:
        """Channel id of new bus *b*: set in tab 2 (the migration file), else the one kept for its old bus
        (old_channels), else the one the user gave a bus of that name (or of its old bus) before (*table*:
        gateway/nodes.load_channels - a suggestion only: generating uses the file, REQ-MIG-ZN-12)."""
        from .. import nodes
        if b.channel_id is not None:
            return b.channel_id
        if b.old and self.old_channels.get(b.old) is not None:
            return self.old_channels[b.old]
        return nodes.channel_for(table or {}, b.name, b.old)

    def made_from(self, old: str, old_buses) -> NewBus | None:
        """The new bus made from old bus *old* (or named like it)."""
        return next((x for x in self.effective_buses(old_buses) if x.old == old or x.name == old), None)

    def old_only(self, old_buses) -> list[str]:
        """The old buses no new bus is made from (removed in step 2): only their channel id is used (header ids)."""
        return [o for o in old_buses if self.made_from(o, old_buses) is None]

    def old_channel(self, old: str, old_buses, table: dict | None = None) -> int | None:
        """Channel id of old bus *old* (header id of what was sent on it in the old network): the one of the new bus
        made from it, else the one set for the old bus (old_channels), else a suggestion of *table*."""
        from .. import nodes
        b = self.made_from(old, old_buses)
        if b is not None:
            return self.channel_of(b, table)
        if self.old_channels.get(old) is not None:
            return self.old_channels[old]
        return nodes.channel_for(table or {}, old)

    def channel_table(self, old_buses, table: dict | None = None) -> dict:
        """The channel ids of the network (bus -> id or None): every CAN bus of the new network and every old bus no
        new bus is made from. One id per bus (REQ-MIG-ZN-11)."""
        out = {b.name: self.channel_of(b, table) for b in self.effective_buses(old_buses)}
        for o in self.old_only(old_buses):
            out.setdefault(o, self.old_channel(o, old_buses, table))
        return out

    def set_old_channel(self, old: str, value: int | None):
        if value is None:
            self.old_channels.pop(old, None)
        else:
            self.old_channels[old] = value

    def take_channels(self, table: dict, old_buses) -> list[str]:
        """Write the channel ids that *table* (the user settings) suggests for the buses without one into this
        configuration (saved with the migration file, REQ-MIG-ZN-12): the CAN buses of the new network and the old
        buses no new bus is made from. Returns 'bus 0xNN' of every id taken."""
        from .. import nodes
        out = []
        if any(self.channel_of(b) is None and nodes.channel_for(table, b.name, b.old) is not None
               for b in self.effective_buses(old_buses)):
            self.materialize(old_buses)
            for b in self.can_buses:
                ch = nodes.channel_for(table, b.name, b.old) if self.channel_of(b) is None else None
                if ch is not None:
                    b.channel_id = ch
                    out.append(f"{b.name} 0x{ch:02X}")
        for o in self.old_only(old_buses):
            ch = nodes.channel_for(table, o) if self.old_channel(o, old_buses) is None else None
            if ch is not None:
                self.old_channels[o] = ch
                out.append(f"{o} 0x{ch:02X}")
        return out

    def effective_cables(self) -> list[tuple[str, str]]:
        """The Ethernet cables: the ones set (between existing nodes, each once), else a ring in the order of the
        Ethernet nodes (two nodes: one cable)."""
        names = [e.name for e in self.ethernet]
        if self.cables is None:
            pairs = list(zip(names, names[1:])) + ([(names[-1], names[0])] if len(names) > 2 else [])
        else:
            pairs = [(str(c[0]), str(c[1])) for c in self.cables if len(c) == 2]
        out, seen = [], set()
        for a, b in pairs:
            key = frozenset((a, b))
            if a != b and a in names and b in names and key not in seen:
                seen.add(key)
                out.append((a, b))
        return out

    def cabled_to(self, name: str) -> list[str]:
        """The Ethernet nodes that *name* has a cable to."""
        return [b if a == name else a for a, b in self.effective_cables() if name in (a, b)]

    def set_cable(self, a: str, b: str, on: bool):
        """Lay or remove the cable a - b (the default ring becomes the set cables first)."""
        now = [list(c) for c in self.effective_cables()]
        there = any(frozenset(c) == frozenset((a, b)) for c in now)
        if on and not there and a != b:
            now.append([a, b])
        elif not on:
            now = [c for c in now if frozenset(c) != frozenset((a, b))]
        self.cables = now

    def materialize(self, old_buses):
        """Keep the automatic buses as set ones (before the user changes one of them)."""
        self.can_buses = self.effective_buses(old_buses)

    def set_place(self, nodes, place: str | None):
        for n in nodes:
            if place:
                self.places[n] = place
            else:
                self.places.pop(n, None)

    def add_eth(self, name: str, role: str = ZONAL):
        if role == HPC:
            for e in self.ethernet:
                if e.role == HPC:
                    e.role = ZONAL
        self.ethernet.append(EthNode(name, role))

    def set_role(self, name: str, role: str):
        for e in self.ethernet:
            if e.name == name:
                e.role = role
            elif role == HPC and e.role == HPC:
                e.role = ZONAL

    def rename_eth(self, old: str, new: str):
        for e in self.ethernet:
            if e.name == old:
                e.name = new
        if self.cables is not None:
            self.cables = [[new if x == old else x for x in c] for c in self.cables]
        for b in self.can_buses:
            if b.ecu == old:
                b.ecu = new
        self.places = {k: (MERGE + new if v == MERGE + old else v) for k, v in self.places.items()}

    def remove_eth(self, name: str):
        self.ethernet = [e for e in self.ethernet if e.name != name]
        if self.cables is not None:
            self.cables = [c for c in self.cables if name not in c]
        for b in self.can_buses:
            if b.ecu == name:
                b.ecu = ""
        self.places = {k: v for k, v in self.places.items() if v != MERGE + name}

    def rename_bus(self, old: str, new: str, old_buses):
        self.materialize(old_buses)
        for b in self.can_buses:
            if b.name == old:
                b.name = new
        self.places = {k: (BUS + new if v == BUS + old else v) for k, v in self.places.items()}

    def remove_bus(self, name: str, old_buses):
        self.materialize(old_buses)
        gone = [b for b in self.can_buses if b.name == name]
        self.can_buses = [b for b in self.can_buses if b.name != name]
        for b in gone:
            for n in (b.old, b.name):
                if n in old_buses and n not in self.dropped:
                    self.dropped.append(n)
        for b in gone:          # its old bus keeps the channel id: header ids of what was sent on it
            for n in dict.fromkeys((b.old, b.name)):
                if b.channel_id is not None and n in old_buses and self.made_from(n, old_buses) is None:
                    self.old_channels.setdefault(n, b.channel_id)
        self.places = {k: v for k, v in self.places.items() if v != BUS + name}

    def add_bus(self, name: str, ecu: str = "", old: str = "", old_buses=()):
        self.materialize(old_buses)
        b = NewBus(name, ecu, old)
        for n in dict.fromkeys((old, name)):     # made from an old bus with a channel id: the bus takes it
            if n and n in self.old_channels:
                ch = self.old_channels.pop(n)
                b.channel_id = b.channel_id if b.channel_id is not None else ch
        self.can_buses.append(b)
        if old in self.dropped:
            self.dropped.remove(old)

    # ------------------------------------------------------------------ JSON
    def to_dict(self) -> dict:
        base = self._base() if self.path else None
        rel = (lambda p: _rel(p, base) if p else p) if base else (lambda p: p)
        d = {"kind": KIND, "dbcs": [rel(p) for p in self.dbc_paths()], "table": rel(self.table_path()),
             "hpc_io": rel(self.hpc_io_path()),
             "gateways": list(self.gateways), "columns": dict(sorted(self.columns.items())),
             "ethernet": [asdict(e) for e in self.ethernet], "can_buses": [asdict(b) for b in self.can_buses],
             "dropped": list(self.dropped), "places": dict(sorted(self.places.items()))}
        if self.old_channels:
            d["old_channels"] = dict(sorted(self.old_channels.items()))
        if self.cables is not None:
            d["cables"] = [list(c) for c in self.cables]
        d["eth_speed"] = self.eth_speed
        return d

    @classmethod
    def from_dict(cls, d: dict, path: str = "") -> "MigrationConfig":
        gws = d.get("gateways") or []
        gws = [gws] if isinstance(gws, str) else gws
        eth = [EthNode(str(e.get("name", "")).strip(), HPC if str(e.get("role", "")).lower() == HPC else ZONAL)
               for e in d.get("ethernet") or [] if str(e.get("name", "")).strip()]
        buses = []
        for b in d.get("can_buses") or []:
            name = str(b.get("name", "")).strip()
            if name:
                fd, ch = b.get("fd"), b.get("channel_id")
                buses.append(NewBus(name, str(b.get("ecu") or "").strip(), str(b.get("old") or "").strip(),
                                    None if fd is None else bool(fd),
                                    _channel(ch)))
        cables = d.get("cables")
        if isinstance(cables, list):
            cables = [[str(c[0]).strip(), str(c[1]).strip()] for c in cables
                      if isinstance(c, (list, tuple)) and len(c) == 2 and str(c[0]).strip() and str(c[1]).strip()]
        else:
            cables = None
        try:
            speed = int(d.get("eth_speed") or 1000)
        except (TypeError, ValueError):
            speed = 1000
        places = {}
        for k, v in (d.get("places") or {}).items():
            v = str(v).strip()
            if str(k).strip() and (v == IGNORE or v.startswith((MERGE, BUS)) and len(v.split(":", 1)[1]) > 0):
                places[str(k).strip()] = v
        old_ch = {str(k).strip(): _channel(v) for k, v in (d.get("old_channels") or {}).items()}
        return cls(dbcs=[str(x) for x in d.get("dbcs") or []], table=str(d.get("table") or ""),
                   hpc_io=str(d.get("hpc_io") or ""),
                   gateways=[str(g).strip() for g in gws if str(g).strip()],
                   columns={str(k).strip(): str(v).strip() for k, v in (d.get("columns") or {}).items()
                            if str(k).strip() and str(v).strip()},
                   ethernet=eth, can_buses=buses, dropped=[str(x) for x in d.get("dropped") or []],
                   old_channels={k: v for k, v in old_ch.items() if k and v is not None},
                   places=places, cables=cables, eth_speed=speed if speed > 0 else 1000, path=path)

    @classmethod
    def load(cls, path: str) -> "MigrationConfig":
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
        if d.get("kind") not in (None, KIND):
            raise ValueError(f"{os.path.basename(path)} is not a zonal migration file.")
        return cls.from_dict(d, os.path.abspath(path))

    def save(self, path: str | None = None):
        if path:
            dbcs, table, hpc_io = self.dbc_paths(), self.table_path(), self.hpc_io_path()
            self.path = os.path.abspath(path)
            self.dbcs, self.table, self.hpc_io = dbcs, table, hpc_io
        if not self.path:
            raise ValueError("No file name for the migration file.")
        with open(self.path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(self.to_dict(), indent=2, ensure_ascii=False) + "\n")
