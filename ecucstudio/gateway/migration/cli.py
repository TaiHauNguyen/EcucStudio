"""Command line of the zonal migration: ``python -m ecucstudio gateway migrate flow|generate|gui``.

flow: message flow of the old network (DBC files + routing table of the old gateway) -> Excel report.
generate: files of the new network (DBC per CAN bus of the zonal ECUs, routing table, network file of the CAN Gateway
window, report) from a migration file.
"""
from __future__ import annotations

import os

from . import generate, report, tobe
from .config import MigrationConfig


def _config(a) -> MigrationConfig:
    inputs = list(a.inputs or [])
    jsons = [x for x in inputs if x.lower().endswith(".json")]
    cfg = MigrationConfig.load(jsons[0]) if jsons else MigrationConfig()
    cfg.dbcs = cfg.dbc_paths() + [os.path.abspath(x) for x in inputs if not x.lower().endswith(".json")]
    if a.table:
        cfg.table = os.path.abspath(a.table)
    else:
        cfg.table = cfg.table_path()
    if a.gateway:
        cfg.gateways = [g.strip() for x in a.gateway for g in x.split(",") if g.strip()]
    for spec in a.column or []:
        bus, _, col = spec.partition("=")
        if not bus.strip() or not col.strip():
            raise SystemExit(f"--column {spec}: write BUS=COLUMN")
        cfg.columns[bus.strip()] = col.strip()
    return cfg


def cmd_flow(a):
    cfg = _config(a)
    rep = cfg.analyze()
    print(f"gateway node(s): {', '.join(rep.gateways) or '-'}{' (guessed)' if rep.gateways_guessed else ''}")
    for b in rep.buses:
        print(f"bus {b.name:<16} column {b.column or '-':<14} {len(b.db.messages):>4} messages  "
              f"{os.path.basename(b.path)}")
    if a.verbose:
        for f in rep.flows:
            print(f"{f.id_text:>11} {f.message:<32} {f.from_text}")
            for leg in f.legs():
                print(f"{'':12} -> {leg.node or '?'} @ {leg.bus}" + (f"   via {leg.via}" if leg.via else "") +
                      ("   (the gateway receives it)" if leg.uses else ""))
            for p in f.problems:
                print(f"{'':12} [PROBLEM] {p}")
    for i in rep.infos:
        print("[INFO]", i)
    for p in rep.problems:
        print("[PROBLEM]", p)
    n = sum(1 for f in rep.flows if f.problems)
    if n:
        print(f"[PROBLEM] {n} message(s) with a problem (Problems column / sheet of the report)")
    print(rep.summary())
    plan = tobe.plan(cfg, rep) if cfg.ethernet else None
    if plan is not None:
        _print_tobe(plan, a.verbose)
    out = a.output or (os.path.splitext(cfg.path)[0] + "_flow.xlsx" if cfg.path else "")
    if out:
        print("report:", report.write_xlsx(rep, out, {"DBC files": len(rep.buses)}, plan, cfg))
    if a.save:
        cfg.save(a.save)
        print("settings:", cfg.path)
    return 0 if rep.buses else 1


def _print_tobe(plan, verbose: bool):
    print()
    print("== new (zonal) network")
    if verbose:
        for x in plan.legs:
            print(f"{x.flow.id_text:>11} {x.flow.message:<28} {x.leg.node or '?'} @ {x.leg.bus:<14} {x.case:<14} "
                  f"{x.text}")
    for r in tobe.ecu_rows(plan):
        counts = ", ".join(f"{a} {n}" for a, n in zip(tobe.ACTIONS + ("internal",), r[4:]) if n)
        print(f"{r[0]} ({r[1]}): buses {r[2] or '-'}; merged {r[3] or '-'}; {counts or 'nothing'}")
    for w in plan.warnings:
        print("[WARNING]", w)
    for p in plan.problems:
        print("[PROBLEM]", p)
    print(plan.summary())


def cmd_generate(a):
    cfg = MigrationConfig.load(a.file)
    rep = cfg.analyze()
    plan = tobe.plan(cfg, rep)
    g = generate.generate(cfg, rep, plan, a.output or "", force=a.force)
    for w in g.warnings:
        print("[WARNING]", w)
    for p in g.problems:
        print("[PROBLEM]", p)
    if g.problems and not a.force and not g.dbc_files:
        for p in plan.problems:
            print("   ", p)
        print("nothing written (--force writes the files anyway)")
        return 1
    for i in g.infos:
        print("[INFO]", i)
    for b, path in g.dbc_files.items():
        print(f"DBC {b:<16} {path}")
    print("routing table:", g.table_path)
    print("network file: ", g.network_path, "(open it in the CAN Gateway window: run.bat gateway)")
    print("report:       ", g.report_path)
    if g.diagram_path:
        print("diagram:      ", g.diagram_path, "(picture of the new network, open it in a browser)")
    print(g.summary())
    return 1 if g.problems and not a.force else 0


def cmd_gui(a):
    from ...__main__ import run_window

    def start():
        from .gui import main as gui_main
        gui_main(a.file)
    return run_window(f"Zonal migration file={a.file or '-'}", start)


def add_parser(sub):
    p = sub.add_parser("migrate", help="zonal migration: message flow of the old network (DBC + routing table)")
    msub = p.add_subparsers(dest="mgcmd", required=True)
    q = msub.add_parser("flow", help="where every message starts, which gateway routes it, where it ends")
    q.add_argument("inputs", nargs="+", help="migration file (.json) and / or the DBC files of the old network")
    q.add_argument("-t", "--table", help="routing table of the old gateway (.xlsx / .csv)")
    q.add_argument("-g", "--gateway", action="append", metavar="NODE",
                   help="gateway node name in the DBC files (repeat or comma list; default: guessed)")
    q.add_argument("--column", action="append", metavar="BUS=COLUMN",
                   help="routing table network column of a bus whose name differs (repeat)")
    q.add_argument("-o", "--output", help="Excel report (.xlsx); default: <migration file>_flow.xlsx")
    q.add_argument("-v", "--verbose", action="store_true", help="print every message and its destinations")
    q.add_argument("--save", metavar="JSON", help="also save these settings")
    q.set_defaults(fn=cmd_flow)
    q = msub.add_parser("generate", help="files of the new network: DBC per CAN bus of the zonal ECUs, routing "
                                         "table, network file of the CAN Gateway window")
    q.add_argument("file", help="migration file (.json) with the zonal network (step 2)")
    q.add_argument("-o", "--output", help="folder (default: <migration file>_zonal)")
    q.add_argument("--force", action="store_true", help="write the files although the new paths have problems")
    q.set_defaults(fn=cmd_generate)
    q = msub.add_parser("gui", help="open the zonal migration window")
    q.add_argument("file", nargs="?")
    q.set_defaults(fn=cmd_gui)
    return p

