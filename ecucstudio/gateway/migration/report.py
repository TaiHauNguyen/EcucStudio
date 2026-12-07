"""Excel reports of the zonal migration: the message flow of the old network (asis.FlowReport) and the files of the
new network (generate.Generation).

Sheets: Summary, Message flow (one row per message), Paths (one row per destination node), Problems, Buses,
Table networks, HPC software (the signals of its BSW IO list and their messages); with the zonal network of step 2 (tobe.ToBe) also New paths (one row per sender -> receiver pair),
Ethernet nodes (what each one does), New CAN buses and Node places. Every sheet has a header row with a filter and
frozen panes.
"""
from __future__ import annotations

import datetime
import os

from . import asis, tobe as _tobe

_WIDTH = {"CAN ID": 11, "Message": 30, "Type": 12, "From node": 18, "From bus": 14, "Routed by the gateway": 60,
          "To (node @ bus)": 60, "Cycle ms": 9, "Length": 8, "Table rows": 16, "Problems": 60, "Note": 50,
          "Via": 60, "To node": 18, "To bus": 14, "Message on that bus": 30, "Signals": 30, "Routing": 16,
          "Bus": 16, "DBC file": 60, "Routing table column": 20, "Gateway node": 16, "Nodes": 8, "Messages": 10,
          "CAN FD": 8, "Baudrate": 10, "Network column": 18, "Kind": 10, "Bus (DBC file)": 16, "Rows as source": 14,
          "Rows as destination": 18, "Where": 34, "Problem": 110, "Item": 34, "Value": 110, "Old bus": 14,
          "From (new)": 24, "Old to bus": 14, "To (new)": 24, "Case": 16, "New path": 70, "Old path": 50,
          "Ethernet node": 16, "Role": 18, "CAN buses": 30, "Merged nodes": 30, "Internal": 9, "CAN bus": 16,
          "Made from old bus": 16, "Warnings": 60, "New place": 30, "Set by": 9, "Old bus(es)": 30, "TX": 6, "RX": 6,
          "Sender": 18, "Receivers": 40, "Comes from": 50, "In the gateway": 34, "Old DBC (bus)": 16,
          "Source bus": 16, "Signal": 26, "Destination bus(es)": 30, "Dest message": 30, "Dest signal": 26,
          "Com": 14, "Peer(s)": 20, "Merged node(s)": 24, "TxEcu": 16, "RxEcu": 30, "From": 30}


def _book():
    """(workbook, sheet(title, columns, rows, first=False, problem_col=None))."""
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font, PatternFill
    except ImportError as exc:      # pragma: no cover - depends on the installation
        raise RuntimeError("Writing the Excel report needs the 'openpyxl' package: pip install openpyxl") from exc
    wb = Workbook()
    head_font, head_fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="1F5FA8")
    red = Font(color="C62828")

    def sheet(title, columns, rows, first=False, problem_col=None):
        ws = wb.active if first else wb.create_sheet()
        ws.title = title
        ws.append(list(columns))
        for c in ws[1]:
            c.font, c.fill = head_font, head_fill
            c.alignment = Alignment(vertical="center")
        for r in rows:
            ws.append([("" if v is None else v) for v in r])
            if problem_col is not None and r[problem_col]:
                for c in ws[ws.max_row]:
                    c.font = red
        for i, name in enumerate(columns, start=1):
            ws.column_dimensions[ws.cell(1, i).column_letter].width = _WIDTH.get(name, 16)
        ws.freeze_panes = "A2"
        if rows:
            ws.auto_filter.ref = ws.dimensions
        return ws
    return wb, sheet


def _save(wb, path: str) -> str:
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    wb.save(path)
    return os.path.abspath(path)


def write_xlsx(rep: asis.FlowReport, path: str, inputs: dict | None = None, tobe=None, cfg=None) -> str:
    wb, sheet = _book()

    c = rep.counts()
    info = [("Created", datetime.datetime.now().strftime("%Y-%m-%d %H:%M")),
            ("Messages (flows)", c["messages"]), ("Routed by the gateway", c["routed"]),
            ("Only on their bus", c["local"]), ("From the gateway itself", c["gateway"]),
            ("From a network without DBC (LIN, Ethernet)", c["external"]), ("Problems", c["problems"]),
            ("Gateway node(s)", ", ".join(rep.gateways) + (" (guessed)" if rep.gateways_guessed else ""))]
    for k, v in (inputs or {}).items():
        info.append((k, v))
    if rep.table is not None:
        info.append(("Routing table", f"{rep.table.path}" + (f" (sheet {rep.table.sheet})" if rep.table.sheet
                                                               else "") + f", {len(rep.table.rows)} rows"))
    info += [("Info", i) for i in rep.infos]
    if tobe is not None:
        info.append(("New network", tobe.summary()))
    sheet("Summary", ("Item", "Value"), info, first=True)
    sheet("Message flow", asis.FLOW_COLUMNS, asis.flow_rows(rep), problem_col=asis.FLOW_COLUMNS.index("Problems"))
    sheet("Paths", asis.PATH_COLUMNS, asis.path_rows(rep))
    problems = asis.problem_rows(rep)
    if tobe is not None:
        problems += [("new network", p) for p in tobe.problems] + [("new network (warning)", w)
                                                                   for w in tobe.warnings]
    sheet("Problems", ("Where", "Problem"), problems)
    sheet("Buses", asis.BUS_COLUMNS, asis.bus_rows(rep))
    if rep.networks:
        sheet("Table networks", asis.NETWORK_COLUMNS, asis.network_rows(rep))
    if rep.hpc_use is not None:
        from . import appio
        sheet("HPC software", appio.APP_COLUMNS, rep.hpc_use.rows)
    if tobe is not None:
        sheet("New paths", _tobe.LEG_COLUMNS, _tobe.leg_rows(tobe), problem_col=_tobe.LEG_COLUMNS.index("Problem"))
        sheet("Ethernet nodes", _tobe.ECU_COLUMNS, _tobe.ecu_rows(tobe))
        sheet("New CAN buses", _tobe.BUS_COLUMNS, _tobe.bus_rows(tobe),
              problem_col=_tobe.BUS_COLUMNS.index("Problems"))
        if cfg is not None:
            sheet("Node places", _tobe.NODE_COLUMNS, _tobe.place_rows(cfg, rep))
    return _save(wb, path)


def write_generation(g, path: str) -> str:
    """Excel report of the files of the new network (generate.Generation): Summary, New CAN messages (one row per
    message and bus), Routing table, Ethernet Com (Com PDUs on Ethernet of merged nodes, for the ETH Database),
    Problems."""
    from . import generate as gen
    wb, sheet = _book()
    info = [("Created", datetime.datetime.now().strftime("%Y-%m-%d %H:%M")), ("Folder", g.folder),
            ("New network", g.summary())]
    info += [(f"DBC file {b}", p) for b, p in g.dbc_files.items()]
    info += [("Routing table", g.table_path), ("Network file (CAN Gateway window)", g.network_path)]
    info += [("Info", i) for i in g.infos]
    sheet("Summary", ("Item", "Value"), info, first=True)
    sheet("New CAN messages", gen.FRAME_COLUMNS, gen.frame_rows(g))
    sheet("Routing table", gen.ROW_COLUMNS, gen.row_rows(g))
    sheet("Ethernet Com", gen.ETHCOM_COLUMNS, gen.ethcom_rows(g))
    sheet("Problems", ("Where", "Problem"), [("problem", p) for p in g.problems] +
          [("warning", w) for w in g.warnings])
    return _save(wb, path)
