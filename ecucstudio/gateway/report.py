"""Human readable output of a gateway plan: route table, CSV report and an inventory of the base file."""
from __future__ import annotations

import collections
import csv

from .base import Base
from .planner import CAN_TO_ETH, ETH_TO_CAN, REMOVED, Plan, Route, eth_send_label, handled_by

COLUMNS = ("Handled by", "Change", "Direction", "Bus", "Message", "CAN ID", "Frame", "Length", "Cycle ms", "CAN PDU",
           "Ethernet PDU", "Peer", "ETH send", "Header ID", "Header note", "Remark")


def route_rows(plan: Plan, removed: bool = True) -> list[tuple]:
    """One row per planned route; with *removed* also one per route of the previous file that is not
    generated any more."""
    return [row for _, row in route_items(plan, removed)]


def route_items(plan: Plan, removed: bool = True) -> list[tuple]:
    """(Route | CanRoute | SignalRoute | PrevRoute, row): CAN <-> Ethernet routes (not listed when that routing is
    off), CAN -> CAN routes, signal routes (routing table), then the removed routes of the previous file."""
    rows = []
    eth = plan.cfg.options.eth_routes if plan.cfg is not None else True
    for r in plan.routes if eth else ():
        m = r.message
        rows.append((r, (
            handled_by(r), r.change if r.enabled else "", r.direction, r.bus.name, m.name, m.id_text,
            ("EXT" if m.extended else "STD") + (" FD" if m.fd else ""), r.length, m.cycle_ms or "",
            (r.can_pdu or "").rsplit("/", 1)[-1] or r.can_pdu, r.eth_pdu, ", ".join(r.peers) if r.enabled else "",
            eth_send_label(r, plan) if r.enabled else "",
            r.header_text if r.header_id >= 0 and r.enabled else "", r.header_note if r.enabled else "",
            "; ".join(([r.reason] if r.reason else []) + r.notes))))
    for c in plan.can_routes:
        s, d = c.src.message, c.dst.message
        msg = s.name if s.name == d.name else f"{s.name} -> {d.name}"
        cid = s.id_text if s.can_id == d.can_id else f"{s.id_text} -> {d.id_text}"
        pdus = f"{(c.src.can_pdu or '').rsplit('/', 1)[-1]} -> {(c.dst.can_pdu or '').rsplit('/', 1)[-1]}"
        rows.append((c, (
            handled_by(c), c.change if c.enabled else "", "CAN->CAN",
            f"{c.src.bus.name} -> {c.dst.bus.name}", msg, cid,
            ("EXT" if d.extended else "STD") + (" FD" if d.fd else ""), c.dst.length, s.cycle_ms or "", pdus,
            "", "", "", "", "", "; ".join(([c.reason] if c.reason else []) + c.notes))))
    for sr in plan.signal_routes:
        s, d = sr.src.message, sr.dst.message
        rows.append((sr, (
            handled_by(sr), sr.change if sr.enabled else "", "SIGNAL",
            f"{sr.src.bus.name} -> {sr.dst.bus.name}",
            f"{s.name}.{sr.src_signal.name} -> {d.name}.{sr.dst_signal.name}",
            f"{s.id_text} -> {d.id_text}", ("EXT" if d.extended else "STD") + (" FD" if d.fd else ""),
            f"{sr.dst_signal.length} bit", d.cycle_ms or "", "", "", "", "", "", "",
            "; ".join(([sr.reason] if sr.reason else []) + [f"routing table {sr.row}"] + sr.notes))))
    if removed:
        for p in plan.removed:
            can_id = "" if p.can_id is None else f"0x{p.can_id:X}"
            target = p.eth_pdu or p.dst_pt.rsplit("/", 1)[-1]
            rows.append((p, (REMOVED, "removed", p.direction, "", p.can_frame or p.can_pt.rsplit("/", 1)[-1], can_id, "",
                             "", "", p.can_pt.rsplit("/", 1)[-1], target, "", "",
                             "" if p.header_id is None else f"0x{p.header_id:08X}", "",
                             "in the previous file, not generated any more")))
    return rows


def same_id_items(items) -> set[int]:
    """Indexes of the rows of *items* ((ecu, route or Com PDU, ...) as the route table of the main window lists them)
    whose CAN id is used on the same Ethernet link (sender -> receiver) by another PDU (another message, the same
    message with another length, or the same message routed CAN -> ETH from another CAN bus), or whose header id had to
    change (channel id, collision flag) or clashes. Both ends of one PDU (sender and receiver ECU) and the buses of one
    1:N PDU are one PDU."""
    groups: dict = collections.defaultdict(lambda: collections.defaultdict(list))
    sources: dict = collections.defaultdict(set)    # (group, layout) -> CAN buses its CAN -> ETH routes come from
    out = set()
    for i, (ecu, r, *_rest) in enumerate(items):
        note = getattr(r, "header_note", "") or ""
        if getattr(r, "header_clash", "") or getattr(r, "clash", "") or note.startswith(("channel ", "flag ",
                                                                                          "conflict")):
            out.add(i)
        m, d = getattr(r, "message", None), getattr(r, "direction", "")
        peers = [p for p in getattr(r, "peers", None) or [] if p]
        if m is None or not peers or d not in (CAN_TO_ETH, ETH_TO_CAN, "TX", "RX"):
            continue
        if not getattr(r, "enabled", True) or getattr(r, "blocked", ""):
            continue                            # not on Ethernet
        # the PDU on the link: a 1:N bus and a Com RX on the gateway's Ethernet PDU are the PDU of the route that owns it
        owner = (r.fanout_of or r) if isinstance(r, Route) else getattr(r, "shared_route", None)
        if owner is not None:
            key = (owner.message.name, owner.length, owner.bus.name if owner.fanout_conflict else "")
        else:
            key = (m.name, m.length, "")
        links = [(ecu, p) for p in peers] if d in (CAN_TO_ETH, "TX") else [(peers[0], ecu)]
        for link in links:
            g = (link, m.can_id, m.extended)
            groups[g][key].append(i)
            if isinstance(r, Route) and d == CAN_TO_ETH:
                sources[(g, key)].add(r.bus.name)
    for g, pdus in groups.items():
        if len(pdus) > 1 or any(len(sources.get((g, k), ())) > 1 for k in pdus):
            out.update(i for ids in pdus.values() for i in ids)
    return out


def write_csv(plan: Plan, path: str):
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh, delimiter=";")
        w.writerow(COLUMNS)
        w.writerows(route_rows(plan))


def text_table(plan: Plan) -> str:
    peers = len(plan.cfg.ethernet.peers) if plan.cfg is not None else 0
    collect = plan.cfg is not None and plan.cfg.ethernet.collection.enabled
    cols = (0, 1, 2, 3, 4, 5, 6, 7, 10) + ((11,) if peers else ()) + ((12,) if collect else ()) + (13, 14)
    rows = [tuple(str(x) for x in r) for r in route_rows(plan)]
    head = tuple(COLUMNS[i] for i in cols)
    data = [tuple(r[i] for i in cols) for r in rows]
    widths = [max(len(h), *(len(d[k]) for d in data)) if data else len(h) for k, h in enumerate(head)]
    line = lambda vals: "  ".join(v.ljust(w) for v, w in zip(vals, widths)).rstrip()
    out = [line(head), line(tuple("-" * w for w in widths))] + [line(d) for d in data]
    return "\n".join(out)


def summary(plan: Plan) -> str:
    lines = [f"ECU              : {plan.ecu or '-'}",
             f"Ethernet channel : {plan.eth_channel or '-'}",
             f"ECU connector    : {plan.eth_connector or '-'}",
             f"Local endpoint   : {plan.local_endpoint or '-'}",
             f"Header id set    : {plan.id_set or '-'}{' (new)' if plan.id_set_new else ''}",
             f"Gateway          : {plan.gateway or '-'}{' (new)' if plan.gateway_new else ''}"]
    for (d, peer), sp in plan.sides.items():
        label = d if peer == plan.default_peer and not plan.cfg.ethernet.peers else f"{d} {peer}"
        lines.append(f"{label:<17}: {sp.local.rsplit('/', 1)[-1]}{' (new' if sp.local_new else ' (existing'}, port "
                     f"{sp.local_port}) -> {sp.remote.rsplit('/', 1)[-1]}{' (new' if sp.remote_new else ' (existing'}"
                     f", port {sp.remote_port}) via {sp.connection.rsplit('/', 1)[-1]}")
    for bp in plan.buses:
        lines.append(f"CAN bus {bp.name:<9}: {bp.channel}{' (new cluster)' if bp.new_cluster else ''}, "
                     f"connector {bp.connector.rsplit('/', 1)[-1]}{' (new)' if bp.new_connector else ''}")
    n = len(plan.enabled_routes)
    lines.append(f"Routes           : {n} enabled of {len(plan.routes)}")
    if plan.can_routes:
        lines.append(f"CAN -> CAN       : {len(plan.enabled_can_routes)} enabled of {len(plan.can_routes)}")
    if plan.signal_routes:
        lines.append(f"Signal routes    : {len(plan.enabled_signal_routes)} enabled of {len(plan.signal_routes)}")
    if plan.table_file:
        lines.append(f"Routing table    : {plan.table_file} ({len(plan.table_rows)} rows)")
    return "\n".join(lines)


def count_text(eth: int, can: int, sig: int = 0) -> str:
    """"3 CAN<->Ethernet + 2 CAN->CAN + 4 signal route(s)" (only the parts that exist)."""
    parts = [f"{eth} CAN<->Ethernet"] if eth or not (can or sig) else []
    if can:
        parts.append(f"{can} CAN->CAN")
    if sig:
        parts.append(f"{sig} signal")
    return " + ".join(parts) + " route(s)"


def inventory(base: Base) -> str:
    """What the base file offers for the Ethernet settings (ECUs, channels, connectors, endpoints, sockets)."""
    out = [f"Schema: {base.schema or '?'}", "ECU instances:"]
    for e in base.ecus():
        gw = base.gateway_of(e)
        out.append(f"  {e}" + (f"   (gateway {gw.rsplit('/', 1)[-1]})" if gw else ""))
    out.append("Ethernet channels:")
    if not base.eth_channels():
        out.append("  (none - the generator creates an Ethernet cluster and channel: set ethernet.ecu_ip and,"
                   " for a tagged channel, ethernet.vlan_id)")
    for ch in base.eth_channels():
        out.append(f"  {ch.label}   {ch.path}")
        for c in ch.connectors:
            out.append(f"      connector {c}")
        for ep in ch.endpoints:
            out.append(f"      endpoint  {ep.name:<40} {ep.ip or ''}")
        for s in ch.sockets:
            owner = f"local, {s.connector.rsplit('/', 1)[-1]}" if s.connector else "remote"
            out.append(f"      socket    {s.name:<40} {s.ip or '?'}:{s.port} {s.protocol} ({owner})")
            for c in s.connections:
                out.append(f"          -> {', '.join(r.rsplit('/', 1)[-1] for r in c.remotes)}  "
                           f"[{c.name}, {len(c.ids)} PDU ids]")
    out.append("CAN channels:")
    for c in base.can_channels():
        out.append(f"  {c.name:<20} {c.path}  baud {c.baudrate or '?'}" +
                   (f" / FD {c.fd_baudrate}" if c.fd_baudrate else ""))
    out.append("Header id sets:")
    for s in base.id_sets():
        out.append(f"  {s}")
    return "\n".join(out)
