"""Settings of a DBC merge (JSON): DBC files, node groups, nodes moved to another channel, messages kept / removed /
moved by hand, output."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field

from . import core

KIND = "ecucstudio-dbcmerge"


@dataclass
class MergeConfig:
    dbcs: list[str] = field(default_factory=list)
    groups: dict = field(default_factory=dict)          # new node -> [DBC nodes]
    keep: list[str] = field(default_factory=list)       # internal messages written anyway (no receivers)
    remove: list[str] = field(default_factory=list)     # other messages not written
    output_dir: str = ""                                # "" = next to each DBC file
    suffix: str = "_merged"                             # <name><suffix>.dbc
    moves: dict = field(default_factory=dict)           # node or new node -> DBC file of its new channel
    gateway: str = ""                                   # moved messages on the new channel: '' = node in both files,
    #                                                     '*' = the original nodes, else this node
    move_msgs: dict = field(default_factory=dict)       # message -> moved (True) or not (False), by hand
    path: str = field(default="", repr=False, compare=False)

    def _base(self) -> str:
        return os.path.dirname(os.path.abspath(self.path)) if self.path else os.getcwd()

    def dbc_paths(self) -> list[str]:
        return [p if os.path.isabs(p) else os.path.normpath(os.path.join(self._base(), p)) for p in self.dbcs]

    def output_folder(self) -> str:
        d = self.output_dir
        return "" if not d else (d if os.path.isabs(d) else os.path.normpath(os.path.join(self._base(), d)))

    def group_of(self, node: str) -> str | None:
        return next((g for g, members in self.groups.items() if node in members), None)

    def _path(self, p: str) -> str:
        return p if os.path.isabs(p) else os.path.normpath(os.path.join(self._base(), p))

    def move_paths(self) -> dict:
        return {k: self._path(v) for k, v in self.moves.items() if v}

    def target_of(self, node: str) -> str:
        """DBC file of the new channel of *node* (a DBC node or a new node), '' = it stays."""
        key = node if node in self.groups else (self.group_of(node) or node)
        return self.move_paths().get(key, "")

    def move(self, node: str, dbc: str):
        """*node* (with its new node) moves to the channel of the DBC file *dbc* ('' = it stays)."""
        key = node if node in self.groups else (self.group_of(node) or node)
        if dbc:
            self.moves[key] = os.path.abspath(dbc)
        else:
            self.moves.pop(key, None)

    def set_move(self, message: str, moved: bool, default: bool):
        """A message of a moved node moved or not by hand (back to automatic when *moved* is the default)."""
        if moved == default:
            self.move_msgs.pop(message, None)
        else:
            self.move_msgs[message] = moved

    def merge(self, nodes: list[str], name: str):
        """*nodes* (DBC nodes or groups) become the group *name*."""
        members = []
        target = next((self.moves[n] for n in nodes if n in self.moves), "") or next(
            (self.moves[g] for g in (self.group_of(n) for n in nodes) if g in self.moves), "")
        for n in nodes:
            self.moves.pop(n, None)
            if n in self.groups:                # a group: its members
                members += self.groups.pop(n)
                continue
            g = self.group_of(n)
            if g is not None:                   # member of another group: moved
                self.groups[g].remove(n)
                if not self.groups[g]:
                    self.groups.pop(g)
            members.append(n)
        self.groups[name] = list(dict.fromkeys(members))
        if target:
            self.moves[name] = target

    def split(self, name: str):
        """The group becomes its nodes again; a move of the group applies to each of them."""
        members = self.groups.pop(name, [])
        target = self.moves.pop(name, "")
        for n in members if target else ():
            self.moves[n] = target

    def rename(self, old: str, new: str):
        self.groups = {(new if g == old else g): m for g, m in self.groups.items()}
        if old in self.moves:
            self.moves[new] = self.moves.pop(old)

    def set_kept(self, message: str, internal: bool, written: bool):
        """Message on / off by hand: internal messages are off unless kept, others on unless removed."""
        if internal:
            self.keep = sorted((set(self.keep) | {message}) if written else (set(self.keep) - {message}))
        else:
            self.remove = sorted((set(self.remove) - {message}) if written else (set(self.remove) | {message}))

    def plan(self) -> core.MergePlan:
        return core.make_plan(self.dbc_paths(), self.groups, self.keep, self.remove, self.output_folder(),
                              self.suffix, self.move_paths(), self.gateway, self.move_msgs)

    # ------------------------------------------------------------------ JSON
    def to_dict(self) -> dict:
        base = self._base() if self.path else None
        return {"kind": KIND,
                "dbcs": [_rel(p, base) for p in self.dbc_paths()] if base else list(self.dbcs),
                "groups": {g: list(m) for g, m in self.groups.items()},
                "keep": sorted(self.keep), "remove": sorted(self.remove),
                "moves": {k: (_rel(v, base) if base else v) for k, v in self.move_paths().items()},
                "gateway": self.gateway, "move_msgs": dict(sorted(self.move_msgs.items())),
                "output_dir": self.output_dir, "suffix": self.suffix}

    @classmethod
    def from_dict(cls, d: dict, path: str = "") -> "MergeConfig":
        groups = {}
        for g, members in (d.get("groups") or {}).items():
            members = [str(x).strip() for x in ([members] if isinstance(members, str) else members or [])]
            if str(g).strip() and members:
                groups[str(g).strip()] = [x for x in members if x]
        return cls(dbcs=[str(x) for x in d.get("dbcs") or []], groups=groups,
                   keep=sorted({str(x) for x in d.get("keep") or []}),
                   remove=sorted({str(x) for x in d.get("remove") or []}),
                   moves={str(k).strip(): str(v) for k, v in (d.get("moves") or {}).items() if str(v).strip()},
                   gateway=str(d.get("gateway") or "").strip(),
                   move_msgs={str(k): bool(v) for k, v in (d.get("move_msgs") or {}).items()},
                   output_dir=str(d.get("output_dir") or ""),
                   suffix=str(d["suffix"]) if d.get("suffix") is not None else "_merged", path=path)

    @classmethod
    def load(cls, path: str) -> "MergeConfig":
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
        if d.get("kind") not in (None, KIND):
            raise ValueError(f"{os.path.basename(path)} is not a DBC merge file.")
        return cls.from_dict(d, os.path.abspath(path))

    def save(self, path: str | None = None):
        if path:
            self.path = os.path.abspath(path)
        if not self.path:
            raise ValueError("No file name for the merge file.")
        with open(self.path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(self.to_dict(), indent=2, ensure_ascii=False) + "\n")


def _rel(p: str, base: str) -> str:
    try:
        r = os.path.relpath(p, base)
    except ValueError:          # another drive
        return p
    return p if r.startswith("..\\..") or r.startswith("../..") else r.replace("\\", "/")
