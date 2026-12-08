"""Generate the gateway files of a topology, the contract (every Ethernet PDU of the network) and the lock file."""
from __future__ import annotations

import csv
import os

from ..planner import load_base
from ..writer import Result, generate
from .planner import TopologyPlan

CONTRACT_COLUMNS = ("Sender", "Bus", "Message", "CAN ID", "Length", "Ethernet PDU", "Header ID", "From", "Receiver",
                    "To", "Receiver bus / message", "Header note")


COM_TX, COM_RX = "Com TX", "Com RX"     # Bus / Receiver bus column of the rows of Com PDUs on Ethernet


def contract_rows(tplan: TopologyPlan, com_plans: dict | None = None) -> list[tuple]:
    """One row per Ethernet PDU and receiver: the gateway routes, then the Com PDUs on Ethernet of *com_plans*
    ({ECU: ethcom.ComPlan}, com_rows)."""
    rows = []
    for link in tplan.links:
        for node, addr, target in link.receivers:
            rows.append((link.sender, link.bus, link.message, link.can_id, link.length, link.eth_pdu,
                         f"0x{link.header_id:08X}", link.sender_addr, node, addr, target, link.header_note))
    return rows + (com_rows(com_plans, rows) if com_plans else [])


def com_rows(com_plans: dict, rows: list[tuple]) -> list[tuple]:
    """Contract rows of the Com PDUs on Ethernet (merged nodes, LIN frames) that are PDUs of their own: what the
    ECU's Com sends (Bus "Com TX (<old bus>)"), what its Com receives on a PDU the sender sends only for it (Receiver
    bus "Com RX (<old bus>)"). A Com RX on the PDU of a gateway route (its own ETH -> CAN, or what another ECU's
    gateway sends) is in *rows* already: same sender, receiver and header id."""
    from ..ethdb.planner import TX
    have = {(r[0], r[8], r[6]) for r in rows}
    out = []
    for ecu, cp in com_plans.items():
        nodes = {n.name: n for n in (cp.cfg.nodes if cp.cfg is not None else [])}

        def addr(name):
            n = nodes.get(name)
            return f"{n.ip}:{n.port}" if n is not None and n.ip and n.port else (n.ip if n is not None else "")
        for r in cp.enabled_rows:
            if r.direction != TX and r.name in cp.shared:
                continue
            lin = cp.lin_bus.get((r.direction, r.name))
            bus = f"{lin} (LIN)" if lin else r.bus
            m = r.message
            for peer, hid in cp.ids.get((r.direction, r.name), {}).items():
                sender, receiver = (ecu, peer) if r.direction == TX else (peer, ecu)
                key = (sender, receiver, f"0x{hid:08X}")
                if key in have:
                    continue
                have.add(key)
                out.append((sender, f"{COM_TX} ({bus})" if r.direction == TX else "", r.name,
                            f"0x{m.can_id:02X}" if lin else m.id_text, m.length, (r.pdu or "").rsplit("/", 1)[-1],
                            key[2], addr(sender), receiver, addr(receiver),
                            "" if r.direction == TX else f"{COM_RX} ({bus})/{r.name}", r.header_note))
    return out


def _kept_com_rows(path: str, now: set, ecus: set) -> list[tuple]:
    """Com rows of the contract file *path* of the ECUs (Com TX: sender, Com RX: receiver) in *ecus* whose Com PDUs
    are not planned now (*now*): kept when only some ECUs are generated."""
    if not os.path.isfile(path):
        return []
    out = []
    try:
        with open(path, newline="", encoding="utf-8-sig") as fh:
            data = list(csv.reader(fh, delimiter=";"))
    except (OSError, UnicodeError, csv.Error):
        return []
    for row in data[1:]:
        if len(row) != len(CONTRACT_COLUMNS):
            continue
        owner = row[0] if row[1].startswith(COM_TX) else row[8] if row[10].startswith(COM_RX) else ""
        if owner and owner in ecus and owner not in now:
            out.append(tuple(row))
    return out


def write_contract(tplan: TopologyPlan, path: str | None = None, com_plans: dict | None = None) -> str:
    """The contract file: every Ethernet PDU of the network (contract_rows). The Com rows of the ECUs without Com plan
    now are kept from the file (only some ECUs generated)."""
    path = path or tplan.cfg.contract_path
    cfg = tplan.cfg
    ecus = {e.name for e in cfg.ecus} | set(getattr(cfg, "peer_com", None) or {})
    rows = contract_rows(tplan, com_plans)
    seen = {(r[0], r[8], r[6]) for r in rows}
    kept = [r for r in _kept_com_rows(path, set(com_plans or {}), ecus) if (r[0], r[8], r[6]) not in seen]
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh, delimiter=";")
        w.writerow(CONTRACT_COLUMNS)
        w.writerows(rows + kept)
    return path


def generate_topology(tplan: TopologyPlan, only: list[str] | None = None, writers: dict | None = None,
                      com_plans: dict | None = None) -> list[tuple[str, Result]]:
    """Write the gateway file of the selected ECUs (default: those with generate = True), then the lock file, the
    contract and the message report next to the topology file. *writers*: ECU -> make_writer(plan, base) for an ECU
    whose file gets more than the gateway (Com PDUs on Ethernet, gateway/ethcom.py); *com_plans*: {ECU: ComPlan} for
    the Com section of the message report."""
    if not tplan.ok:
        raise ValueError("The topology plan has errors:\n" + "\n".join(
            tplan.errors + [f"[{n}] {e}" for n, p in tplan.plans.items() for e in p.errors]))
    cfg = tplan.cfg
    names = list(only) if only else [n.name for n in cfg.ecus if n.generate]
    unknown = [n for n in names if n not in tplan.plans]
    if unknown:
        raise ValueError("Not an ECU of the topology: " + ", ".join(unknown))
    results = []
    for name in names:
        plan = tplan.plans[name]
        results.append((name, generate(plan, load_base(plan.cfg), make_writer=(writers or {}).get(name),
                                       meta=False)))      # the network file has the configuration
    if cfg.path:
        cfg.save_lock(tplan.header_ids)
        write_contract(tplan, com_plans=com_plans)
        from ..paths import report_of_topology, write_report
        write_report(report_of_topology(tplan, com_plans), os.path.splitext(cfg.path)[0])
    return results
