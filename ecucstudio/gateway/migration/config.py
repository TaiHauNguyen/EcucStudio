"""Settings of a zonal migration (JSON). Step 1, the old network: its DBC files (one per bus), the routing table of
the old gateway, the gateway node name(s) (empty = guessed) and the routing table column of a bus when its name
differs from the bus name."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field

from ..dbcmerge.config import _rel
from . import asis

KIND = "ecucstudio-migration"


@dataclass
class MigrationConfig:
    dbcs: list[str] = field(default_factory=list)           # DBC files of the old network
    table: str = ""                                         # routing table of the old gateway (.xlsx / .csv)
    gateways: list[str] = field(default_factory=list)       # gateway node(s) in the DBC files, [] = guessed
    columns: dict = field(default_factory=dict)             # bus -> routing table column, when not found by name
    path: str = field(default="", repr=False, compare=False)

    def _base(self) -> str:
        return os.path.dirname(os.path.abspath(self.path)) if self.path else os.getcwd()

    def _abs(self, p: str) -> str:
        return p if not p or os.path.isabs(p) else os.path.normpath(os.path.join(self._base(), p))

    def dbc_paths(self) -> list[str]:
        return [self._abs(p) for p in self.dbcs]

    def table_path(self) -> str:
        return self._abs(self.table)

    def analyze(self, cache: dict | None = None) -> asis.FlowReport:
        return asis.analyze(self.dbc_paths(), self.table_path(), self.gateways, self.columns, cache)

    # ------------------------------------------------------------------ JSON
    def to_dict(self) -> dict:
        base = self._base() if self.path else None
        rel = (lambda p: _rel(p, base) if p else p) if base else (lambda p: p)
        return {"kind": KIND, "dbcs": [rel(p) for p in self.dbc_paths()], "table": rel(self.table_path()),
                "gateways": list(self.gateways), "columns": dict(sorted(self.columns.items()))}

    @classmethod
    def from_dict(cls, d: dict, path: str = "") -> "MigrationConfig":
        gws = d.get("gateways") or []
        gws = [gws] if isinstance(gws, str) else gws
        return cls(dbcs=[str(x) for x in d.get("dbcs") or []], table=str(d.get("table") or ""),
                   gateways=[str(g).strip() for g in gws if str(g).strip()],
                   columns={str(k).strip(): str(v).strip() for k, v in (d.get("columns") or {}).items()
                            if str(k).strip() and str(v).strip()}, path=path)

    @classmethod
    def load(cls, path: str) -> "MigrationConfig":
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
        if d.get("kind") not in (None, KIND):
            raise ValueError(f"{os.path.basename(path)} is not a zonal migration file.")
        return cls.from_dict(d, os.path.abspath(path))

    def save(self, path: str | None = None):
        if path:
            dbcs, table = self.dbc_paths(), self.table_path()
            self.path = os.path.abspath(path)
            self.dbcs, self.table = dbcs, table
        if not self.path:
            raise ValueError("No file name for the migration file.")
        with open(self.path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(self.to_dict(), indent=2, ensure_ascii=False) + "\n")
