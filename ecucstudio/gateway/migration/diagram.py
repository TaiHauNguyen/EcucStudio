"""Zonal migration: a picture of the new network, to see the whole vehicle network at a glance.

    model()   what is in the picture: the Ethernet nodes (HPC, zonal ECUs) with the old nodes merged into them, the
              CAN buses of each (CAN / CAN FD, baud rate, channel id) with their nodes, the LIN buses of the network
              file of the CAN Gateway window (master, slaves), the messages between the Ethernet nodes (new paths of
              tobe.plan, one per message and direction) and the nodes that are ignored or have no place yet
    layout()  where everything goes: one column per Ethernet node (the HPC in the middle), its box on top and its
              buses below as combs (a line per bus, the nodes hanging from it); the Ethernet connections as brackets
              above the boxes, labelled with the number of messages each way
    to_svg()  the picture as an SVG file (Generate files... writes one next to the other files); the window draws the
              same shapes on a canvas (gui.py)
"""
from __future__ import annotations

import html
import os
from dataclasses import dataclass, field

from . import asis, tobe
from .config import HPC, MigrationConfig

# colours
C_ETH, C_ETH_ZONE, C_CAN, C_FD, C_LIN = "#1f5fa8", "#00897b", "#b26a00", "#7b3fa0", "#2e7d32"
C_HPC_FILL, C_ZONAL_FILL, C_NODE_FILL, C_TEXT, C_GRAY, C_RED, C_ORANGE = ("#dbe8f8", "#e3f2e9", "#ffffff", "#222222",
                                                                         "#777777", "#c62828", "#a15c00")
C_MOVED = "#1f5fa8"

# sizes (pixels at zoom 1, font 9 pt)
MARGIN, COL_W, COL_GAP = 20, 340, 36
CHAR_W, LINE_H = 6.3, 15
NODE_H, NODE_GAP, ROW_H = 20, 6, 38
LEVEL_H = 30


# ---------------------------------------------------------------------------- what is in the picture
@dataclass
class DNode:
    name: str
    tip: str = ""                   # shown when pointing at it
    moved: bool = False             # comes from another old bus than the one the bus is made from


@dataclass
class DBus:
    name: str
    kind: str                       # "CAN" | "CAN FD" | "LIN"
    detail: str = ""
    nodes: list[DNode] = field(default_factory=list)
    problems: int = 0
    warnings: int = 0


@dataclass
class DEcu:
    name: str
    role: str
    gateways: list[str] = field(default_factory=list)       # old gateway nodes merged into it
    merged: list[str] = field(default_factory=list)         # other old nodes merged into it
    buses: list[DBus] = field(default_factory=list)
    counts: dict = field(default_factory=dict)              # tobe action -> number of messages


@dataclass
class DLink:
    a: str
    b: str
    ab: int = 0                     # messages a -> b
    ba: int = 0


@dataclass
class Model:
    ecus: list[DEcu] = field(default_factory=list)
    links: list[DLink] = field(default_factory=list)
    ignored: list[str] = field(default_factory=list)
    no_place: list[str] = field(default_factory=list)
    old_lin: list[str] = field(default_factory=list)        # LIN networks of the old table when no LIN bus is known
    title: str = ""


def _baud(v) -> str:
    if not v:
        return ""
    return f"{v / 1e6:g}M" if v >= 1e6 else f"{v / 1e3:g}k"


def model(cfg: MigrationConfig, rep: asis.FlowReport, plan: tobe.ToBe, network=None,
          channels: dict | None = None) -> Model:
    """The picture's content. *network*: TopologyConfig of the CAN Gateway window (its LIN buses), or None."""
    from .. import lineth
    m = Model(title=os.path.splitext(os.path.basename(cfg.path))[0] if cfg.path else "")
    channels = channels or {}
    hpc = cfg.hpc()
    summaries = {s.name: s for s in plan.ecus}
    gw = set(rep.gateways)
    for e in cfg.ethernet:
        s = summaries.get(e.name)
        merged = list(s.merged) if s is not None else []
        d = DEcu(e.name, e.role, [n for n in merged if n in gw], [n for n in merged if n not in gw],
                 counts=dict(s.counts) if s is not None else {})
        for c in plan.buses:
            if c.bus.ecu != e.name:
                continue
            old = rep.bus(c.bus.old) if c.bus.old else None
            parts = []
            if old is not None and old.db.baudrate:
                parts.append(_baud(old.db.baudrate) + (f" / {_baud(old.db.fd_baudrate)}" if c.fd and
                                                       old.db.fd_baudrate else ""))
            ch = cfg.channel_of(c.bus, channels)
            if ch is not None:
                parts.append(f"ch 0x{ch:02X}")
            if c.bus.old and c.bus.old != c.bus.name:
                parts.append(f"from {c.bus.old}")
            nodes, seen = [], set()
            for n, o in c.nodes:
                if n in seen:
                    continue
                seen.add(n)
                moved = o != c.bus.old            # also every node of a bus made from no old bus
                nodes.append(DNode(n, f"{n}: old bus {o}", moved))
            d.buses.append(DBus(c.bus.name, "CAN FD" if c.fd else "CAN", " · ".join(parts), nodes,
                                len(c.problems), len(c.warnings)))
        for inp in lineth.inputs(network, e.name) if network is not None else []:
            try:
                db = lineth.load(inp)
            except Exception as exc:        # noqa: BLE001 - the picture shows it
                d.buses.append(DBus(inp.name or lineth.file_label(inp), "LIN", f"not readable: {exc}"))
                continue
            master = inp.master or db.master
            frames = [f for f in lineth.eth_frames(db, master)[0] if f.frame.name not in inp.disabled]
            tx = sum(1 for f in frames if f.direction == lineth.TX)
            parts = [f"master {master}" + (f" ({e.name})" if master != e.name else "")]
            if db.speed_kbps:
                parts.append(f"{db.speed_kbps:g} kbit/s")
            parts.append(f"ch 0x{inp.channel:02X}")
            if frames:
                parts.append(f"ETH: {tx} to / {len(frames) - tx} from the HPC")
            nodes = [DNode(n, f"{n}: LIN slave") for n in db.slaves if n != master]
            d.buses.append(DBus(lineth.bus_name(inp, db), "LIN", " · ".join(parts), nodes))
        m.ecus.append(d)
    # messages between the Ethernet nodes (one per message and direction)
    pairs: dict[tuple, set] = {}
    for x in plan.legs:
        if x.case != tobe.ETH:
            continue
        src = x.src.ecu if x.src.kind in (tobe.MERGED, tobe.ON_CAN) else hpc
        dst = x.dst.ecu
        if src and dst and src != dst:
            pairs.setdefault((src, dst), set()).add((x.flow.origin_bus, x.flow.message))
    order = [e.name for e in cfg.ethernet]
    links: dict[tuple, DLink] = {}
    for (s, t), msgs in pairs.items():
        if s not in order or t not in order:
            continue
        a, b = sorted((s, t), key=order.index)
        lk = links.setdefault((a, b), DLink(a, b))
        if s == a:
            lk.ab += len(msgs)
        else:
            lk.ba += len(msgs)
    m.links = sorted(links.values(), key=lambda lk: (order.index(lk.a), order.index(lk.b)))
    for (n, _o), p in sorted(plan.places.items()):
        if p.kind == tobe.IGNORED and n not in m.ignored:
            m.ignored.append(n)
        elif p.kind == tobe.NO_PLACE and n not in m.no_place and n not in gw:
            m.no_place.append(n)
    if not any(b.kind == "LIN" for d in m.ecus for b in d.buses):
        m.old_lin = [x.column for x in rep.networks if x.kind == asis.LIN]
    return m


# ---------------------------------------------------------------------------- shapes
@dataclass
class Shape:
    kind: str                       # "rect" | "line" | "text"
    xy: tuple                       # rect: x0, y0, x1, y1; line: x0, y0, x1, y1, ...; text: x, y
    text: str = ""
    fill: str = ""
    color: str = C_TEXT             # outline / line / text colour
    width: float = 1.0
    dash: bool = False
    size: int = 9
    bold: bool = False
    anchor: str = "w"               # text: w | center | e
    tip: str = ""


@dataclass
class Picture:
    width: float
    height: float
    shapes: list[Shape] = field(default_factory=list)


def text_w(text: str, size: int = 9, bold: bool = False) -> float:
    """Estimated width of *text* in pixels (capitals and digits are wider, i, l, punctuation narrower)."""
    units = sum(1.3 if c.isupper() or c in "MW_" else 0.55 if c in "ilj.,:;'|!" else 1.05 if c.isdigit() else 1.0
                for c in text)
    return units * CHAR_W * size / 9 * (1.1 if bold else 1.0)


def _wrap(items: list[str], width: float, first: str = "") -> list[str]:
    """*first* + items joined by ', ' in lines of at most *width* pixels."""
    lines, cur = [], first
    for i, it in enumerate(items):
        piece = it + ("," if i < len(items) - 1 else "")
        cand = f"{cur} {piece}".strip() if cur else piece
        if cur and text_w(cand) > width:
            lines.append(cur)
            cur = "    " + piece
        else:
            cur = cand
    if cur:
        lines.append(cur)
    return lines


def _ecu_lines(d: DEcu, width: float) -> list[tuple[str, str]]:
    """(text, colour) lines of an Ethernet node's box under its title."""
    out = []
    if d.gateways:
        out += [(t, C_TEXT) for t in _wrap(d.gateways, width, "old gateway:")]
    if d.merged:
        lines = _wrap(d.merged, width, "merged:")
        if len(lines) > 6:
            rest = len(d.merged) - sum(t.count(",") for t in lines[:5]) - 1
            lines = lines[:5] + [f"    … +{max(rest, 1)} more"]
        out += [(t, C_TEXT) for t in lines]
    c = d.counts
    act = [(tobe.A_CAN_ETH, "CAN→ETH"), (tobe.A_ETH_CAN, "ETH→CAN"), (tobe.A_CAN_CAN, "CAN→CAN")]
    g = [f"{label} {c[a]}" for a, label in act if c.get(a)]
    if g:
        out.append(("gateway: " + " · ".join(g), C_GRAY))
    com = [f"{label} {c[a]}" for a, label in ((tobe.A_TX_ETH, "TX ETH"), (tobe.A_RX_ETH, "RX ETH"),
                                              (tobe.A_TX_CAN, "TX CAN"), (tobe.A_RX_CAN, "RX CAN")) if c.get(a)]
    if com:
        out.append(("Com: " + " · ".join(com), C_GRAY))
    return out


def _columns(m: Model) -> list[DEcu]:
    """The HPC in the middle of the zonal ECUs."""
    hpc = [d for d in m.ecus if d.role == HPC]
    zon = [d for d in m.ecus if d.role != HPC]
    half = len(zon) // 2
    return zon[:half] + hpc + zon[half:]


def layout(m: Model) -> Picture:
    cols = _columns(m)
    n = max(1, len(cols))
    width = max(MARGIN * 2 + n * COL_W + (n - 1) * COL_GAP, 900)
    shapes: list[Shape] = []
    add = shapes.append
    # title and legend
    n_can = sum(1 for d in cols for b in d.buses if b.kind != "LIN")
    n_lin = sum(1 for d in cols for b in d.buses if b.kind == "LIN")
    title = (f"{m.title}: " if m.title else "") + (f"{len(cols)} Ethernet node(s), {n_can} CAN bus(es)" +
                                                   (f", {n_lin} LIN bus(es)" if n_lin else ""))
    add(Shape("text", (MARGIN, MARGIN + 6), title, size=12, bold=True))
    x, y = MARGIN, MARGIN + 30
    for label, color, dash, w in (("Ethernet to the HPC", C_ETH, False, 3), ("Ethernet zonal ↔ zonal", C_ETH_ZONE,
                                                                                   True, 2),
                                  ("CAN", C_CAN, False, 2), ("CAN FD", C_FD, False, 2), ("LIN", C_LIN, True, 2)):
        add(Shape("line", (x, y, x + 26, y), color=color, width=w, dash=dash))
        add(Shape("text", (x + 32, y), label, color=C_GRAY))
        x += 32 + text_w(label) + 22
    add(Shape("rect", (x, y - 7, x + 14, y + 7), fill=C_NODE_FILL, color=C_MOVED, width=2))
    add(Shape("text", (x + 20, y), "node from another old bus", color=C_GRAY))
    x += 20 + text_w("node from another old bus") + 22
    add(Shape("text", (x, y), "numbers on the Ethernet lines: messages each way", color=C_GRAY))
    top = MARGIN + 54
    # columns and boxes (heights first: the Ethernet brackets go above the highest box)
    col_x = {d.name: MARGIN + i * (COL_W + COL_GAP) for i, d in enumerate(cols)}
    box_lines = {d.name: _ecu_lines(d, COL_W - 24) for d in cols}
    # Ethernet brackets: shortest first, each on the lowest free level
    idx = {d.name: i for i, d in enumerate(cols)}
    links = sorted([lk for lk in m.links if lk.a in idx and lk.b in idx],
                   key=lambda lk: (abs(idx[lk.a] - idx[lk.b]), min(idx[lk.a], idx[lk.b])))
    levels: list[list[tuple]] = []
    placed = []
    for lk in links:
        i, j = sorted((idx[lk.a], idx[lk.b]))
        span = (i, j)
        lev = next((k for k, used in enumerate(levels) if all(j < a or i > b for a, b in used)), None)
        if lev is None:
            levels.append([])
            lev = len(levels) - 1
        levels[lev].append(span)
        placed.append((lk, lev))
    box_top = top + len(levels) * LEVEL_H + (20 if levels else 0)
    # attachment points on the top of each box, spread by the direction of the other end
    ports: dict[str, list] = {d.name: [] for d in cols}
    for lk, lev in placed:
        ports[lk.a].append((idx[lk.b], lev, id(lk)))
        ports[lk.b].append((idx[lk.a], lev, id(lk)))
    port_x = {}
    for name, ps in ports.items():
        me = idx[name]
        # to the left: the inner bracket (lower level) leftmost, to the right: rightmost (no crossing)
        ps.sort(key=lambda p: (p[0] > me, p[1] if p[0] < me else -p[1], p[0]))
        x0, x1 = col_x[name] + 30, col_x[name] + COL_W - 40
        for k, (_o, _lev, key) in enumerate(ps):
            port_x[(name, key)] = x0 + (x1 - x0) * (k + 1) / (len(ps) + 1)
    labels = []
    for lk, lev in placed:
        ly = box_top - 20 - lev * LEVEL_H
        xa, xb = port_x[(lk.a, id(lk))], port_x[(lk.b, id(lk))]
        hpc_link = any(d.role == HPC for d in cols if d.name in (lk.a, lk.b))
        color, w, dash = (C_ETH, 3, False) if hpc_link else (C_ETH_ZONE, 2, True)
        add(Shape("line", (xa, box_top, xa, ly, xb, ly, xb, box_top), color=color, width=w, dash=dash,
                  tip=f"{lk.a} → {lk.b}: {lk.ab} message(s), {lk.b} → {lk.a}: {lk.ba} message(s)"))
        parts = [f"{s} → {t}: {k}" for s, t, k in ((lk.a, lk.b, lk.ab), (lk.b, lk.a, lk.ba)) if k]
        labels.append(((xa + xb) / 2, ly, "  ·  ".join(parts), color))
    for lx, ly, text, color in labels:            # on top of the lines
        w = text_w(text, 8) + 10
        add(Shape("rect", (lx - w / 2, ly - 8, lx + w / 2, ly + 8), fill="#ffffff", color="#ffffff"))
        add(Shape("text", (lx, ly), text, color=color, size=8, anchor="center"))
    bottom = box_top
    for d in cols:
        x0 = col_x[d.name]
        lines = box_lines[d.name]
        h = 30 + LINE_H * len(lines) + 6
        hpc = d.role == HPC
        add(Shape("rect", (x0, box_top, x0 + COL_W, box_top + h), fill=C_HPC_FILL if hpc else C_ZONAL_FILL,
                  color=C_ETH if hpc else C_ETH_ZONE, width=2, tip=f"{d.name}: {'HPC' if hpc else 'zonal ECU'}"))
        add(Shape("text", (x0 + 10, box_top + 15), d.name, size=11, bold=True))
        add(Shape("text", (x0 + COL_W - 10, box_top + 15), "HPC" if hpc else "zonal ECU", color=C_GRAY,
                  anchor="e"))
        for k, (t, color) in enumerate(lines):
            add(Shape("text", (x0 + 10, box_top + 34 + k * LINE_H), t, color=color))
        y = _buses(add, d, x0, box_top + h)
        bottom = max(bottom, y)
    # what is not in the picture
    y = bottom + 16
    for head, names, color in (("Ignored (not in the new network):", m.ignored, C_GRAY),
                               ("No place yet (2 Zonal network):", m.no_place, C_RED)):
        if names:
            for k, t in enumerate(_wrap(names, width - 2 * MARGIN, head)):
                add(Shape("text", (MARGIN, y + k * LINE_H), t, color=color))
            y += LINE_H * len(_wrap(names, width - 2 * MARGIN, head)) + 6
    if m.old_lin:
        t = (f"LIN networks of the old gateway (routing table): {', '.join(m.old_lin)}. Add their LDF / ARXML in "
             f"the CAN Gateway window (2 Buses) to see them here.")
        add(Shape("text", (MARGIN, y), t, color=C_GRAY))
        y += LINE_H + 6
    return Picture(width, y + MARGIN, shapes)


def _buses(add, d: DEcu, x0: float, y_box: float) -> float:
    """The buses of Ethernet node *d* below its box (x0, y_box = bottom of the box): a trunk down from the box and
    one comb per bus (a line per row of nodes, each node hanging from it). Returns the bottom."""
    trunk, bx, right = x0 + 12, x0 + 28, x0 + COL_W
    y = y_box + 14
    last_line = None
    for b in d.buses:
        color = C_LIN if b.kind == "LIN" else C_FD if b.kind == "CAN FD" else C_CAN
        dash = b.kind == "LIN"
        add(Shape("text", (bx, y), b.name, color=C_RED if b.problems else color, size=10, bold=True,
                  tip=f"{b.name}: {b.kind}" + (f", {b.problems} problem(s)" if b.problems else "") +
                      (f", {b.warnings} warning(s)" if b.warnings else "") + " (3 New paths: bus checks)"))
        info = b.kind + (f" · {b.detail}" if b.detail else "")
        if b.problems:
            info += f" · {b.problems} problem(s)"
        elif b.warnings:
            info += f" · {b.warnings} warning(s)"
        add(Shape("text", (bx + text_w(b.name, 10, True) + 12, y), info, size=8,
                  color=C_RED if b.problems else C_ORANGE if b.warnings else C_GRAY))
        rows, cur, cx = [], [], x0 + 40
        for nd in b.nodes:
            w = text_w(nd.name) + 14
            if cur and cx + w > right - 4:
                rows.append(cur)
                cur, cx = [], x0 + 40
            cur.append((nd, cx, w))
            cx += w + NODE_GAP
        if cur:
            rows.append(cur)
        ly0 = last_line = y + 14
        if not rows:
            add(Shape("line", (trunk, ly0, x0 + 160, ly0), color=color, width=2, dash=dash))
            add(Shape("text", (x0 + 168, ly0), "(no node)", color=C_GRAY, size=8))
            y = ly0 + 26
            continue
        for k, row in enumerate(rows):
            ly = ly0 + k * ROW_H
            end = row[-1][1] + row[-1][2] + 6
            add(Shape("line", (trunk if k == 0 else bx, ly, end, ly), color=color, width=2, dash=dash))
            for nd, nx, w in row:
                mid = nx + w / 2
                add(Shape("line", (mid, ly, mid, ly + 10), color=color))
                add(Shape("rect", (nx, ly + 10, nx + w, ly + 10 + NODE_H), fill=C_NODE_FILL,
                          color=C_MOVED if nd.moved else "#9e9e9e", width=2 if nd.moved else 1, tip=nd.tip))
                add(Shape("text", (mid, ly + 10 + NODE_H / 2), nd.name, anchor="center", tip=nd.tip))
        if len(rows) > 1:
            add(Shape("line", (bx, ly0, bx, ly0 + (len(rows) - 1) * ROW_H), color=color, width=2, dash=dash))
        y = ly0 + len(rows) * ROW_H + 12
    if last_line is not None:
        add(Shape("line", (trunk, y_box, trunk, last_line), color="#555555", width=2))
    return y


# ---------------------------------------------------------------------------- SVG
def to_svg(pic: Picture) -> str:
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{pic.width:.0f}" height="{pic.height:.0f}" '
           f'viewBox="0 0 {pic.width:.0f} {pic.height:.0f}" font-family="Segoe UI, Arial, sans-serif">',
           '<rect width="100%" height="100%" fill="#ffffff"/>']
    for s in pic.shapes:
        tip = f"<title>{html.escape(s.tip)}</title>" if s.tip else ""
        if s.kind == "rect":
            x0, y0, x1, y1 = s.xy
            out.append(f'<rect x="{x0:.1f}" y="{y0:.1f}" width="{x1 - x0:.1f}" height="{y1 - y0:.1f}" rx="4" '
                       f'fill="{s.fill or "none"}" stroke="{s.color}" stroke-width="{s.width:g}">{tip}</rect>')
        elif s.kind == "line":
            pts = " ".join(f"{s.xy[i]:.1f},{s.xy[i + 1]:.1f}" for i in range(0, len(s.xy), 2))
            dash = ' stroke-dasharray="6 4"' if s.dash else ""
            out.append(f'<polyline points="{pts}" fill="none" stroke="{s.color}" stroke-width="{s.width:g}"'
                       f'{dash}>{tip}</polyline>')
        else:
            anchor = {"w": "start", "center": "middle", "e": "end"}[s.anchor]
            weight = ' font-weight="bold"' if s.bold else ""
            out.append(f'<text x="{s.xy[0]:.1f}" y="{s.xy[1]:.1f}" font-size="{s.size * 4 / 3:.1f}" '
                       f'fill="{s.color}" text-anchor="{anchor}" dominant-baseline="central"{weight}>'
                       f'{tip}{html.escape(s.text)}</text>')
    out.append("</svg>")
    return "\n".join(out) + "\n"


def write_svg(pic: Picture, path: str) -> str:
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(to_svg(pic))
    return path


def picture(cfg: MigrationConfig, rep: asis.FlowReport, plan: tobe.ToBe, network=None,
            channels: dict | None = None) -> Picture:
    return layout(model(cfg, rep, plan, network, channels))


def network_of(cfg: MigrationConfig):
    """The network file of the CAN Gateway window that Generate files... wrote for *cfg* (its LIN buses), or None."""
    from ..topology.config import TopologyConfig
    from .generate import NETWORK_NAME, default_folder
    if not cfg.path:
        return None
    p = os.path.join(default_folder(cfg), NETWORK_NAME)
    if not os.path.isfile(p):
        return None
    try:
        return TopologyConfig.load(p)
    except Exception:                   # noqa: BLE001 - no LIN buses then
        return None
