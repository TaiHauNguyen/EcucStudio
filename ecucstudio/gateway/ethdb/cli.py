"""Command line of the ETH database generator.

``python -m ecucstudio gateway ethdb plan|generate|use-project-eth|gui``
"""
from __future__ import annotations

import argparse

from .config import EthDbConfig
from .planner import Source, make_plan
from .writer import MESSAGE_COLUMNS, generate, message_rows


def _targets(cfg: EthDbConfig, wanted) -> list[str]:
    if wanted:
        return list(wanted)
    if cfg.target:
        return [cfg.target]
    return [n.name for n in cfg.nodes if cfg.members_of(n.name)]


def cmd_plan(a):
    cfg = EthDbConfig.load(a.network)
    src = Source(cfg, a.converter_output, log=print)
    for note in src.notes:
        print("  converter:", note)
    rc = 0
    for t in _targets(cfg, a.ecu):
        plan = make_plan(cfg, src, t)
        print(f"\n== {t}  (DBC nodes: {', '.join(cfg.members_of(t)) or '-'};  peers: {', '.join(plan.peers) or '-'})")
        widths = [9, 26, 9, 11, 6, 8, 7, 14, 22, 10, 12, 12]
        print("  " + "".join(c.ljust(w - 1) + " " for c, w in zip(MESSAGE_COLUMNS, widths)) + MESSAGE_COLUMNS[-1])
        for row in message_rows(plan):
            print("  " + "".join(str(c).ljust(w - 1) + " " for c, w in zip(row, widths)) + str(row[-1]))
        if plan.internal:
            print(f"  internal (connect the SWCs in the composition of {t}):")
            for i in plan.internal:
                print(f"    {i.name} ({i.bus}): {i.sender} -> {', '.join(i.receivers)}"
                      + ("  [also on Ethernet]" if i.on_ethernet else ""))
        for i in plan.infos:
            print("  [INFO]", i)
        for w in plan.warnings:
            print("  [WARNING]", w)
        for e in plan.errors:
            print("  [ERROR]", e)
        if plan.errors:
            rc = 1
    return rc


def cmd_generate(a):
    cfg = EthDbConfig.load(a.network)
    src = Source(cfg, a.converter_output, log=print)
    rc = 0
    for t in _targets(cfg, a.ecu):
        plan = make_plan(cfg, src, t)
        if not plan.ok:
            print(f"[ERROR] {t}: " + " | ".join(plan.errors))
            rc = 1
            continue
        res = generate(plan, src, a.output if a.output and len(_targets(cfg, a.ecu)) == 1 else None)
        print(f"{t}: {res.output}  ({len(res.rows)} PDUs on Ethernet)")
        if a.verbose:
            for k, v in sorted(res.created.items()):
                print(f"    {v:4d} {k}")
        for w in res.warnings:
            print("  [WARNING]", w)
    return rc


def cmd_use_project_eth(a):
    from . import adopt
    cfg = EthDbConfig.load(a.network)
    ecu = (a.ecu or [cfg.target])[0]
    model = adopt.load_model(a.project)
    p = adopt.plan(model, cfg, ecu, a.local_addr or "")
    print(f"{ecu}: project {a.project}")
    for el in p.remove:
        print(f"  remove derived {model.path_of(el)}")
    for g in p.groups:
        print(f"  socket group {model.path_of(g)} -> {p.local.path if p.local else '?'}")
    if p.done and not p.remove:
        print(f"  already removed earlier: {', '.join(p.done)}")
    print("  project addresses: " + ", ".join(x.label for x in p.addrs))
    for w in p.warnings:
        print("  [WARNING]", w)
    if a.dry_run:
        return 0
    saved = adopt.apply(model, p)
    for f in saved:
        print("  saved", f)
    if not saved:
        print("  nothing to change")
    return 0


def cmd_gui(a):
    from ...__main__ import run_window

    def start():
        from .gui import main as gui_main
        gui_main(a.network)
    return run_window(f"ETH database network={a.network or '-'}", start)


def add_parser(sub):
    p = sub.add_parser("ethdb", help="ETH database: DBC messages of merged nodes as Com PDUs on Ethernet")
    esub = p.add_subparsers(dest="ecmd", required=True)
    q = esub.add_parser("plan", help="show what every Ethernet ECU sends and receives")
    q.add_argument("network", help="network file (.json)")
    q.add_argument("--ecu", action="append", help="only this ECU (repeat)")
    q.add_argument("--converter-output", help=argparse.SUPPRESS)
    q.set_defaults(fn=cmd_plan)
    q = esub.add_parser("generate", help="write the ETH database of the ECU(s)")
    q.add_argument("network")
    q.add_argument("--ecu", action="append", help="only this ECU (repeat; default: the target, else every ECU)")
    q.add_argument("-o", "--output", help="output file (one ECU)")
    q.add_argument("-v", "--verbose", action="store_true")
    q.add_argument("--converter-output", help=argparse.SUPPRESS)
    q.set_defaults(fn=cmd_generate)
    q = esub.add_parser("use-project-eth", help="after the DaVinci import: drop the derived Eth controller / EthIf / "
                        "EthSM / ComM / TcpIp of the ETH database, the sockets use the project's own Ethernet stack")
    q.add_argument("network")
    q.add_argument("--project", required=True, help="DaVinci project (.dpa), closed in DaVinci")
    q.add_argument("--ecu", action="append", help="ECU of the ETH database (default: the target)")
    q.add_argument("--local-addr", help="TcpIpLocalAddr of the project for the sockets (default: IPv4 unicast, "
                   "same IP as the ECU if there is one)")
    q.add_argument("-n", "--dry-run", action="store_true", help="only show what would change")
    q.set_defaults(fn=cmd_use_project_eth)
    q = esub.add_parser("gui", help="open the ETH database window")
    q.add_argument("network", nargs="?")
    q.set_defaults(fn=cmd_gui)
    return p
