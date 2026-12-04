"""Command line of the DBC merge: ``python -m ecucstudio gateway dbcmerge plan|write|gui``."""
from __future__ import annotations

from . import core
from .config import MergeConfig


def _config(a) -> MergeConfig:
    inputs = list(a.inputs or [])
    jsons = [x for x in inputs if x.lower().endswith(".json")]
    cfg = MergeConfig.load(jsons[0]) if jsons else MergeConfig()
    cfg.dbcs += [x for x in inputs if not x.lower().endswith(".json")]
    for spec in a.merge or []:
        name, _, members = spec.partition("=")
        if not members:
            raise SystemExit(f"--merge {spec}: write NEW=NODE1,NODE2")
        cfg.merge([m.strip() for m in members.split(",") if m.strip()], name.strip())
    cfg.keep = sorted(set(cfg.keep) | set(a.keep or []))
    cfg.remove = sorted(set(cfg.remove) | set(a.remove or []))
    if getattr(a, "output_dir", None):
        cfg.output_dir = a.output_dir
    if getattr(a, "suffix", None) is not None:
        cfg.suffix = a.suffix
    return cfg


def _print_plan(plan: core.MergePlan, all_rows: bool = False):
    for g, members in plan.groups.items():
        print(f"{g} = {', '.join(members)}")
    for d in plan.dbcs:
        rows = core.change_rows(d)
        print(f"\n== {d.name} -> {d.output}")
        print(f"   nodes: {' '.join(d.nodes)}  ->  {' '.join(d.new_nodes)}")
        widths = (26, 12, 8, 22, 22, 26, 26)
        print("   " + "".join(c.ljust(w) for c, w in zip(core.CHANGE_COLUMNS[1:], widths)) + core.CHANGE_COLUMNS[-1])
        for r in rows:
            print("   " + "".join(str(c).ljust(w) for c, w in zip(r[1:], widths)) + str(r[-1]))
        print(f"   {len(d.removed)} removed, {sum(1 for m in d.messages if m.action in (core.CHANGE, core.KEEP))} "
              f"changed, {sum(1 for m in d.messages if m.action == core.SAME)} unchanged")
        for i in d.infos:
            print("   [INFO]", i)
        for w in d.warnings:
            print("   [WARNING]", w)
        for e in d.errors:
            print("   [ERROR]", e)
    for w in plan.warnings:
        print("[WARNING]", w)
    for e in plan.errors:
        print("[ERROR]", e)


def cmd_plan(a):
    plan = _config(a).plan()
    _print_plan(plan)
    return 0 if plan.ok else 1


def cmd_write(a):
    cfg = _config(a)
    plan = cfg.plan()
    if not plan.ok:
        _print_plan(plan)
        return 1
    for r in core.write_all(plan):
        print(f"{r.output}  ({len(r.removed)} messages removed, {r.changed} changed; list: {r.changes})")
        for i in r.infos:
            print("  [INFO]", i)
        for w in r.warnings:
            print("  [WARNING]", w)
        if r.check:
            print("  [ERROR] the new file:", r.check)
    if a.save:
        cfg.save(a.save)
        print("settings:", cfg.path)
    return 0


def cmd_gui(a):
    from ...__main__ import run_window

    def start():
        from .gui import main as gui_main
        gui_main(a.file)
    return run_window(f"DBC merge file={a.file or '-'}", start)


def add_parser(sub):
    p = sub.add_parser("dbcmerge", help="merge DBC nodes into one node; messages that become internal are removed")
    esub = p.add_subparsers(dest="mcmd", required=True)
    for name, fn, hlp in (("plan", cmd_plan, "show what changes"), ("write", cmd_write, "write the new DBC files")):
        q = esub.add_parser(name, help=hlp)
        q.add_argument("inputs", nargs="+", help="merge file (.json) and / or DBC files")
        q.add_argument("--merge", action="append", metavar="NEW=A,B", help="nodes A, B become the node NEW (repeat)")
        q.add_argument("--keep", action="append", metavar="MSG", help="write this internal message anyway")
        q.add_argument("--remove", action="append", metavar="MSG", help="do not write this message")
        q.add_argument("-o", "--output-dir", help="folder of the new files (default: next to each DBC)")
        q.add_argument("--suffix", help="name of the new file = <name><suffix>.dbc (default _merged)")
        if name == "write":
            q.add_argument("--save", metavar="JSON", help="also save these settings")
        q.set_defaults(fn=fn)
    q = esub.add_parser("gui", help="open the DBC merge window")
    q.add_argument("file", nargs="?")
    q.set_defaults(fn=cmd_gui)
    return p
