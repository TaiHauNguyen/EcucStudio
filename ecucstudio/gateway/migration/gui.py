"""Window of the zonal migration. One page per step:

    1 Old network     the DBC files of the old network (one per bus; double-click Table column to choose the routing
                      table column of a bus), the routing table of the old gateway, the gateway node name(s) (empty =
                      guessed) and every message: where it starts, the gateway routes, where it ends
    2 Zonal network   the Ethernet nodes (HPC + zonal ECUs) and the Ethernet cables between them (default: a ring in
                      their order), the CAN buses of the new network (by default one per old bus, same name: choose
                      its Ethernet node) and where every old node goes (right-click: merged into an Ethernet node, on
                      another CAN bus, ignored)
    3 New paths       what every sender -> receiver pair becomes (Ethernet, CAN->CAN, Com in the same ECU, direct,
                      internal …), what each Ethernet node does, the checks of the new CAN buses
    4 Network diagram a picture of the new network (diagram.py): the HPC and the zonal ECUs with their merged nodes,
                      the Ethernet cables, the CAN / LIN buses of each ECU with their nodes; Path of: the path of
                      one message or signal highlighted (sender, buses, what each Ethernet node does, receivers);
                      Ctrl + wheel zooms, drag moves; Save as SVG…

The old network is read again after a change of step 1 (in the background); step 2 changes only plan the new paths
again. Excel report…: every table as an .xlsx file. Generate files…: the DBC file of every CAN bus of the zonal
ECUs, the new routing table and the network file of the CAN Gateway window (generate.py), which it can open.
"""
from __future__ import annotations

import os
import queue
import threading
import tkinter as tk
import traceback
from tkinter import filedialog, messagebox, simpledialog, ttk
from tkinter import font as tkfont

from ...gui.theme import init_style
from ...gui.widgets import FilterEntry
from .. import nodes as eth_nodes
from ..ethdb.gui import _edit_cell, _error_lines, _settings, _tree
from . import asis, diagram, generate, report, tobe
from .config import BUS, HPC, IGNORE, MERGE, SPEEDS, ZONAL, MigrationConfig, speed_text

TITLE = "Zonal Migration"
SETTINGS_KEY = "migration_file"
GRAY, RED, BLUE, ORANGE = "#888888", "#c62828", "#1f5fa8", "#a15c00"
OLD_ONLY = "oldbus"                 # tag of a row of the CAN buses: an old bus without new bus (only its channel id)
_HINT_BG = "#e8f0fb"
SHOW = ("All messages", "Routed by the gateway", "Only on their bus", "From the gateway itself",
        "From LIN / Ethernet (no DBC)", "With a problem")
SHOW_NEW = ("All pairs", "Over Ethernet", "CAN->CAN in one ECU", "Com in the same ECU", "Direct on one bus",
            "Internal (no network)", "Not converted (NM / Diag / XCP)", "Later (LIN / no DBC)", "Ignored",
            "Not for the HPC (BSW IO list)", "With a problem")
_SHOW_CASE = {SHOW_NEW[1]: tobe.ETH, SHOW_NEW[2]: tobe.CAN_CAN, SHOW_NEW[3]: tobe.COM_CAN, SHOW_NEW[4]: tobe.DIRECT,
              SHOW_NEW[5]: tobe.INTERNAL, SHOW_NEW[6]: tobe.NOT_CONVERTED, SHOW_NEW[7]: tobe.LATER,
              SHOW_NEW[8]: tobe.SKIPPED, SHOW_NEW[9]: tobe.NOT_USED}
NO_COLUMN = "(none)"


def _sash_when_shown(pw, frac: float, least: int = 0):
    """Put the first sash of *pw* at *frac* of its size the first time it is on the screen. Set earlier (a notebook
    tab not shown yet has no size) the sash stays at 0 and the first pane is hidden."""
    done = []
    vertical = str(pw.cget("orient")) == "vertical"

    def place():
        size = pw.winfo_height() if vertical else pw.winfo_width()
        if size > 100:
            pw.sashpos(0, max(least, int(size * frac)))

    def configured(_e):
        size = pw.winfo_height() if vertical else pw.winfo_width()
        if not done and size > 100:
            done.append(1)
            pw.after_idle(place)
    pw.bind("<Configure>", configured, add="+")


def _channel_text(in_file, shown) -> str:
    """Cell of the column Channel id: the migration file's id, else the one the user settings suggest."""
    if shown is None:
        return "-"
    return f"0x{shown:02X}" if in_file is not None else f"0x{shown:02X} (suggested)"


def _autofit(tv, cap: int = 900):
    """Every column as wide as its texts (at most *cap* pixels, never narrower than its first width). The few longest
    texts (3 %) do not count: one node on every bus would push the other columns out of sight; the mouse shows a cut
    text in full. A column that stretches only grows: shrunk to the window it would cut its texts, with nothing for
    the horizontal scroll bar to show."""
    font = tkfont.nametofont("TkDefaultFont")
    cols = list(tv["columns"])
    base = getattr(tv, "_fit_base", None)
    if base is None:
        base = tv._fit_base = {c: (int(tv.column(c, "width")), str(tv.column(c, "stretch")) in ("1", "True", "true"))
                               for c in cols}
    items = list(tv.get_children())
    for i in tuple(items):
        items.extend(tv.get_children(i))
    texts = [[str(tv.heading(c, "text"))] for c in cols]
    for i in items:
        for k, v in enumerate(tv.item(i, "values")[:len(cols)]):
            texts[k].append(str(v))
    skip = len(items) // 33
    for k, c in enumerate(cols):
        head = font.measure(texts[k][0])
        longest = sorted(texts[k][1:], key=len, reverse=True)[:skip + 12]
        widths = sorted((font.measure(t) for t in longest), reverse=True)
        want = max(head, widths[min(skip, len(widths) - 1)] if widths else 0) + 22
        first, stretch = base[c]
        w = min(cap, max(first, want))
        tv.column(c, width=w, minwidth=w if stretch else 20)


class _CellTip:
    """The full text of a cut cell, next to the mouse."""

    def __init__(self, tv):
        self.tv, self.tip, self.cell = tv, None, None
        self.font = tkfont.nametofont("TkDefaultFont")
        tv.bind("<Motion>", self._move, add="+")
        for seq in ("<Leave>", "<ButtonPress>", "<MouseWheel>"):
            tv.bind(seq, self._leave, add="+")

    def _move(self, e):
        tv = self.tv
        cell = (tv.identify_row(e.y), tv.identify_column(e.x))
        if cell == self.cell:
            return
        self._hide()
        self.cell = cell
        row, col = cell
        if not row or not col or col == "#0":
            return
        text = str(tv.set(row, col))
        if not text or self.font.measure(text) + 14 <= int(tv.column(col, "width")):
            return
        tw = self.tip = tk.Toplevel(tv)
        tw.wm_overrideredirect(True)
        tw.attributes("-topmost", True)
        tk.Label(tw, text=text, background="#ffffe1", relief="solid", borderwidth=1, font=("Segoe UI", 9),
                 wraplength=900, justify="left", padx=4, pady=1).pack()
        tw.wm_geometry(f"+{e.x_root + 14}+{e.y_root + 18}")

    def _leave(self, _e=None):
        self._hide()
        self.cell = None

    def _hide(self):
        if self.tip is not None:
            self.tip.destroy()
            self.tip = None


def _table(parent, cols, height=10):
    """Table with scroll bars and the full text of a cut cell under the mouse."""
    f, tv = _tree(parent, cols, height=height)
    _CellTip(tv)
    return f, tv


def _choose_menu(widget, event, values, current, done):
    """Pop-up menu of *values* at the mouse; *done(value)* when another value is chosen."""
    m = tk.Menu(widget, tearoff=False)
    for v in values:
        m.add_command(label=("● " if v == current else "   ") + v,
                      command=lambda v=v: done(v) if v != current else None)
    m.tk_popup(event.x_root, event.y_root)


def _flow_tree(parent, cols, height):
    f = ttk.Frame(parent)
    tv = ttk.Treeview(f, columns=[c[0] for c in cols], show="tree headings", height=height)
    tv.column("#0", width=28, stretch=False)
    for cid, text, width, stretch in cols:
        tv.heading(cid, text=text)
        tv.column(cid, width=width, stretch=stretch, anchor="w")
    ys = ttk.Scrollbar(f, orient="vertical", command=tv.yview)
    xs = ttk.Scrollbar(f, orient="horizontal", command=tv.xview)
    tv.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
    tv.grid(row=0, column=0, sticky="nsew")
    ys.grid(row=0, column=1, sticky="ns")
    xs.grid(row=1, column=0, sticky="ew")
    f.rowconfigure(0, weight=1)
    f.columnconfigure(0, weight=1)
    tv.tag_configure("routed", foreground=BLUE)
    tv.tag_configure("problem", foreground=RED)
    tv.tag_configure("off", foreground=GRAY)
    tv.tag_configure("leg", foreground="#444444")
    _CellTip(tv)
    return f, tv


class MigrationWindow:
    def __init__(self, win, path: str | None = None):
        self.win = win
        self.cfg = MigrationConfig()
        self.rep: asis.FlowReport | None = None
        self.plan: tobe.ToBe | None = None
        self.cache: dict = {}
        self.dirty = False
        self._busy = False
        self._again = False
        self._q: queue.Queue = queue.Queue()
        self._build()
        self.win.protocol("WM_DELETE_WINDOW", self.close)
        if not path:
            s = _settings()
            last = s.get(SETTINGS_KEY) if s is not None else ""
            path = last if last and os.path.isfile(last) else None
        if path:
            self.open_file(path)
        else:
            self.refresh()

    # ------------------------------------------------------------------ layout
    def _build(self):
        w = self.win
        tb = ttk.Frame(w, padding=(8, 6))
        tb.pack(fill="x")
        for text, cmd in (("New", self.new), ("Open…", self.open_dialog), ("Save", self.save)):
            ttk.Button(tb, text=text, command=cmd).pack(side="left", padx=(0, 4))
        self.file_label = ttk.Label(tb, text="", foreground="#555555")
        self.file_label.pack(side="left", padx=12)
        ttk.Button(tb, text="Generate files…", command=self.generate_files).pack(side="right")
        ttk.Button(tb, text="Excel report…", command=self.export).pack(side="right", padx=(0, 4))
        hint = tk.Frame(w, background=_HINT_BG)
        hint.pack(fill="x", padx=8)
        tk.Label(hint, text="Next step:", background=_HINT_BG, font=("Segoe UI", 9, "bold")).pack(
            side="left", padx=(8, 4), pady=5)
        self.hint_text = tk.Label(hint, text="", background=_HINT_BG, anchor="w")
        self.hint_text.pack(side="left", fill="x", expand=True)
        self._hint_tab = 0
        ttk.Button(hint, text="Show", command=lambda: self.nb.select(self._hint_tab)).pack(side="right", padx=6,
                                                                                          pady=3)
        outer = ttk.PanedWindow(w, orient="vertical")
        outer.pack(fill="both", expand=True, padx=8, pady=(4, 8))
        self.nb = ttk.Notebook(outer)
        outer.add(self.nb, weight=6)
        self._page_old()
        self._page_zonal()
        self._page_new()
        self._page_diagram()
        self.nb.bind("<<NotebookTabChanged>>", lambda _e: self.show_diagram())
        lf = ttk.LabelFrame(outer, text="Log", padding=4)
        outer.add(lf, weight=1)
        self.log_text = tk.Text(lf, height=6, wrap="word")
        sb = ttk.Scrollbar(lf, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=sb.set)
        self.log_text.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.log_text.tag_configure("error", foreground=RED)
        self.log_text.tag_configure("warning", foreground=ORANGE)

    # ---------------------------------------------------------------- page 1
    def _page_old(self):
        page = ttk.Frame(self.nb, padding=6)
        self.nb.add(page, text="  1  Old network  ")
        pw = ttk.PanedWindow(page, orient="horizontal")
        pw.pack(fill="both", expand=True)
        _sash_when_shown(pw, 0.32, 430)
        left = ttk.Frame(pw)
        pw.add(left, weight=2)
        lf = ttk.LabelFrame(left, text="Old network (domain architecture)", padding=6)
        lf.pack(fill="both", expand=True)
        ttk.Label(lf, text="DBC files, one per bus (bus name = DBName):").pack(anchor="w")
        bar = ttk.Frame(lf)
        bar.pack(fill="x", pady=(2, 0))
        ttk.Button(bar, text="Add…", command=self.add_dbc).pack(side="left")
        ttk.Button(bar, text="Remove", command=self.remove_dbc).pack(side="left", padx=4)
        f, self.bus_tv = _table(lf, (("bus", "Bus", 110, False), ("col", "Table column", 105, False),
                                    ("gw", "Gateway", 70, False), ("n", "Msgs", 45, False),
                                    ("file", "DBC file", 200, True)), height=8)
        f.pack(fill="both", expand=True, pady=(4, 0))
        self.bus_tv.tag_configure("bad", foreground=RED)
        self.bus_tv.bind("<Double-1>", self._bus_double)
        ttk.Label(lf, text="Double-click Table column: the routing table column of the bus, when the names differ.",
                  foreground=GRAY, wraplength=420).pack(fill="x", pady=(2, 6))
        ttk.Label(lf, text="Routing table of the old gateway (.xlsx / .csv):").pack(anchor="w")
        row = ttk.Frame(lf)
        row.pack(fill="x", pady=(2, 6))
        self.table_var = tk.StringVar()
        ttk.Entry(row, textvariable=self.table_var, state="readonly").pack(side="left", fill="x", expand=True)
        ttk.Button(row, text="…", width=3, command=self.choose_table).pack(side="left", padx=(4, 0))
        ttk.Button(row, text="×", width=3, command=self.clear_table).pack(side="left", padx=(2, 0))
        ttk.Label(lf, text="BSW IO list of the HPC software (.xlsx, sheet SWC_INF, status ADD; empty = the HPC gets "
                           "everything the old gateway received):", wraplength=420).pack(anchor="w")
        row = ttk.Frame(lf)
        row.pack(fill="x", pady=(2, 6))
        self.hpc_io_var = tk.StringVar()
        ttk.Entry(row, textvariable=self.hpc_io_var, state="readonly").pack(side="left", fill="x", expand=True)
        ttk.Button(row, text="…", width=3, command=self.choose_hpc_io).pack(side="left", padx=(4, 0))
        ttk.Button(row, text="×", width=3, command=self.clear_hpc_io).pack(side="left", padx=(2, 0))
        row = ttk.Frame(lf)
        row.pack(fill="x")
        ttk.Label(row, text="Gateway node(s) in the DBC files:").pack(side="left")
        self.gw_var = tk.StringVar()
        e = ttk.Entry(row, textvariable=self.gw_var, width=22)
        e.pack(side="left", padx=4)
        e.bind("<Return>", lambda _e: self.gateways_changed())
        e.bind("<FocusOut>", lambda _e: self.gateways_changed())
        self.gw_hint = ttk.Label(lf, text="", foreground=GRAY, wraplength=420)
        self.gw_hint.pack(fill="x", pady=(2, 6))
        ttk.Label(lf, text="Networks of the routing table:").pack(anchor="w")
        f, self.net_tv = _table(lf, (("col", "Column", 105, False), ("kind", "Kind", 60, False),
                                    ("bus", "Bus (DBC)", 110, False), ("src", "As S", 45, False),
                                    ("dst", "As D", 45, False)), height=7)
        f.pack(fill="both", expand=True, pady=(2, 0))
        self.net_tv.tag_configure("bad", foreground=RED)
        self.net_tv.tag_configure("other", foreground=GRAY)

        right = ttk.Frame(pw)
        pw.add(right, weight=5)
        mf = ttk.LabelFrame(right, text="Message flow: from (node @ bus) -> gateway -> to (node @ bus)", padding=6)
        mf.pack(fill="both", expand=True)
        bar = ttk.Frame(mf)
        bar.pack(fill="x")
        self.filter = FilterEntry(bar, on_change=lambda _t: self.show_flows(), width=30,
                                  placeholder="<Search message / signal / node / bus / id>")
        self.filter.pack(side="left")
        self.show_var = tk.StringVar(value=SHOW[0])
        cb = ttk.Combobox(bar, textvariable=self.show_var, values=SHOW, state="readonly", width=28)
        cb.pack(side="left", padx=6)
        cb.bind("<<ComboboxSelected>>", lambda _e: self.show_flows())
        self.summary = ttk.Label(bar, text="", foreground="#555555")
        self.summary.pack(side="left", padx=6)
        ttk.Label(mf, text="Open a row (▸) for one line per destination.  Blue = routed by the gateway, red = "
                           "problem: click the row, the problem is shown below the list.  'uses it' = the gateway "
                           "receives it and routes it nowhere.",
                  foreground=GRAY).pack(fill="x", pady=(4, 2))
        cols = (("id", "CAN ID", 80, False), ("msg", "Message", 190, False), ("type", "Type", 90, False),
                ("from", "From", 170, False), ("via", "Routed by the gateway", 330, False),
                ("to", "To", 300, False), ("note", "Problem / note", 300, True))
        f, self.flow_tv = _flow_tree(mf, cols, 24)
        f.pack(fill="both", expand=True)
        self._flow_of: dict[str, asis.Flow] = {}
        self.flow_detail = tk.Text(mf, height=4, wrap="word", relief="flat", background=self.win.cget("background"),
                                   font=("Segoe UI", 9), state="disabled")
        self.flow_detail.tag_configure("problem", foreground=RED)
        self.flow_detail.tag_configure("note", foreground="#444444")
        self.flow_detail.pack(fill="x", pady=(4, 0))
        self.flow_tv.bind("<<TreeviewSelect>>", lambda _e: self._show_flow_detail())

    # ---------------------------------------------------------------- page 2
    def _page_zonal(self):
        page = ttk.Frame(self.nb, padding=6)
        self.nb.add(page, text="  2  Zonal network  ")
        pw = ttk.PanedWindow(page, orient="horizontal")
        pw.pack(fill="both", expand=True)
        _sash_when_shown(pw, 0.42, 520)
        left = ttk.Frame(pw)
        pw.add(left, weight=2)
        ef = ttk.LabelFrame(left, text="Ethernet nodes (the HPC and the zonal ECUs)", padding=6)
        ef.pack(fill="x")
        bar = ttk.Frame(ef)
        bar.pack(fill="x")
        ttk.Button(bar, text="Add…", command=self.add_eth).pack(side="left")
        ttk.Button(bar, text="Remove", command=self.remove_eth).pack(side="left", padx=4)
        ttk.Label(bar, text="Double-click: rename / role / Ethernet cables (default: a ring)",
                  foreground=GRAY).pack(side="left", padx=6)
        f, self.eth_tv = _table(ef, (("name", "Name", 100, False), ("role", "Role", 120, False),
                                    ("cables", "Ethernet cables to", 130, False),
                                    ("buses", "CAN buses", 160, True), ("merged", "Merged nodes", 160, True)),
                               height=5)
        f.pack(fill="x", pady=(4, 0))
        self.eth_tv.bind("<Double-1>", self._eth_double)
        self.eth_tv.tag_configure("hpc", font=("Segoe UI", 9, "bold"))

        cf = ttk.LabelFrame(left, text="CAN buses of the new network", padding=6)
        cf.pack(fill="both", expand=True, pady=(8, 0))
        bar = ttk.Frame(cf)
        bar.pack(fill="x")
        ttk.Button(bar, text="Add…", command=self.add_bus).pack(side="left")
        ttk.Button(bar, text="Remove", command=self.remove_bus).pack(side="left", padx=4)
        ttk.Label(cf, text="One bus per old bus (same name) until you change it: double-click Ethernet node to give "
                           "each bus its zonal ECU (or the HPC). Add… a bus that does not exist yet (an old bus "
                           "split in two). Double-click the other columns: rename, old bus, CAN FD, channel id "
                           "(0x01..0xFF: header id 0x00 <channel id> <CAN id> of every CAN PDU of the bus on "
                           "Ethernet; one per bus, kept in the migration file). Gray rows: old buses without a new "
                           "bus - only their channel id (header ids of what was sent on them in the old network). "
                           "Ctrl+V: paste a table 'CAN bus <tab> id' (Excel); the channel ids are remembered per bus "
                           "name and suggested for the next files ('suggested': not in the file yet, written into it "
                           "by Generate files…).",
                  foreground=GRAY, wraplength=500).pack(fill="x", pady=(4, 2))
        f, self.can_tv = _table(cf, (("bus", "CAN bus", 120, False), ("ecu", "Ethernet node", 100, False),
                                    ("old", "Made from old bus", 115, False), ("fd", "CAN FD", 75, False),
                                    ("ch", "Channel id", 75, False), ("nodes", "Nodes", 200, True)), height=10)
        f.pack(fill="both", expand=True)
        self.can_tv.bind("<Double-1>", self._can_double)
        self.can_tv.bind("<Control-v>", self._paste_channels)
        self.can_tv.bind("<Control-V>", self._paste_channels)
        self.can_tv.tag_configure("bad", foreground=RED)
        self.can_tv.tag_configure(OLD_ONLY, foreground=GRAY)

        right = ttk.Frame(pw)
        pw.add(right, weight=3)
        nf = ttk.LabelFrame(right, text="Nodes of the old network: where they go", padding=6)
        nf.pack(fill="both", expand=True)
        bar = ttk.Frame(nf)
        bar.pack(fill="x")
        self.node_filter = FilterEntry(bar, on_change=lambda _t: self.show_nodes(), width=30,
                                       placeholder="<Search node / bus>")
        self.node_filter.pack(side="left")
        ttk.Label(nf, text="Select nodes (Ctrl / Shift+click), right-click or double-click: merged into an Ethernet "
                           "node, on another CAN bus, ignored for now, or back to the default. Default: the node "
                           "stays on the new bus made from its old bus; the old gateway is merged into the HPC.  "
                           "Blue = set by you, gray = ignored, red = no place.",
                  foreground=GRAY, wraplength=760).pack(fill="x", pady=(4, 2))
        f, self.node_tv = _table(nf, (("node", "Node", 140, False), ("old", "Old bus(es)", 170, False),
                                     ("tx", "TX", 40, False), ("rx", "RX", 40, False),
                                     ("place", "New place", 240, True), ("ecu", "Ethernet node", 110, False)),
                                height=24)
        f.pack(fill="both", expand=True)
        self.node_tv.configure(selectmode="extended")
        self.node_tv.tag_configure("user", foreground=BLUE)
        self.node_tv.tag_configure("off", foreground=GRAY)
        self.node_tv.tag_configure("bad", foreground=RED)
        self.node_tv.bind("<Button-3>", self._node_menu)
        self.node_tv.bind("<Double-1>", self._node_menu)

    # ---------------------------------------------------------------- page 3
    def _page_new(self):
        page = ttk.Frame(self.nb, padding=6)
        self.nb.add(page, text="  3  New paths  ")
        pv = ttk.PanedWindow(page, orient="vertical")
        pv.pack(fill="both", expand=True)
        top = ttk.PanedWindow(pv, orient="horizontal")
        pv.add(top, weight=2)
        _sash_when_shown(pv, 0.3, 160)
        _sash_when_shown(top, 0.6, 400)
        ef = ttk.LabelFrame(top, text="What each Ethernet node does (number of messages)", padding=6)
        top.add(ef, weight=3)
        cols = [("name", "Ethernet node", 100, False), ("role", "Role", 120, False), ("buses", "CAN buses", 150, False),
                ("merged", "Merged nodes", 150, False)]
        cols += [(f"a{i}", a, 82, False) for i, a in enumerate(tobe.ACTIONS)] + [("int", "Internal", 60, False)]
        f, self.ecu_tv = _table(ef, cols, height=5)
        f.pack(fill="both", expand=True)
        bf = ttk.LabelFrame(top, text="CAN buses of the new network: checks", padding=6)
        top.add(bf, weight=2)
        f, self.check_tv = _table(bf, (("bus", "CAN bus", 110, False), ("ecu", "Ethernet node", 90, False),
                                      ("fd", "FD", 40, False), ("msgs", "Messages", 70, False),
                                      ("note", "Problems / warnings", 320, True)), height=5)
        f.pack(fill="both", expand=True)
        self.check_tv.tag_configure("bad", foreground=RED)
        self.check_tv.tag_configure("warn", foreground=ORANGE)

        mf = ttk.LabelFrame(pv, text="New paths: every sender -> receiver pair of the old network in the zonal "
                                     "network", padding=6)
        pv.add(mf, weight=5)
        bar = ttk.Frame(mf)
        bar.pack(fill="x")
        self.new_filter = FilterEntry(bar, on_change=lambda _t: self.show_new(), width=30,
                                      placeholder="<Search message / signal / node / bus / ECU>")
        self.new_filter.pack(side="left")
        self.new_show = tk.StringVar(value=SHOW_NEW[0])
        cb = ttk.Combobox(bar, textvariable=self.new_show, values=SHOW_NEW, state="readonly", width=30)
        cb.pack(side="left", padx=6)
        cb.bind("<<ComboboxSelected>>", lambda _e: self.show_new())
        self.new_summary = ttk.Label(bar, text="", foreground="#555555")
        self.new_summary.pack(side="left", padx=6)
        cols = (("id", "CAN ID", 80, False), ("msg", "Message", 170, False), ("from", "From (new)", 190, False),
                ("to", "To (new)", 200, False), ("case", "Case", 110, False), ("path", "New path", 420, True),
                ("old", "Old path", 280, False))
        f, self.new_tv = _flow_tree(mf, cols, 16)
        f.pack(fill="both", expand=True, pady=(4, 0))

    # ---------------------------------------------------------------- page 4
    def _page_diagram(self):
        page = ttk.Frame(self.nb, padding=6)
        self.nb.add(page, text="  4  Network diagram  ")
        self.diagram_page = page
        self._pic: diagram.Picture | None = None
        self._zoom = 1.0
        self._tips: dict = {}
        self._net_cache: tuple = (None, None)
        self._model: diagram.Model | None = None
        self._index: tuple = (None, [])
        bar = ttk.Frame(page)
        bar.pack(fill="x")
        ttk.Button(bar, text="Save as SVG…", command=self.save_diagram).pack(side="right")
        ttk.Label(bar, text="Path of:").pack(side="left")
        self.path_var = tk.StringVar()
        cb = self.path_cb = ttk.Combobox(bar, textvariable=self.path_var, width=44, postcommand=self._path_values)
        cb.pack(side="left", padx=(4, 8))
        cb.bind("<<ComboboxSelected>>", lambda _e: self.show_path())
        cb.bind("<Return>", lambda _e: self.show_path())
        cb.bind("<Escape>", lambda _e: (self.path_var.set(""), self.show_path()))
        cb.bind("<KeyRelease>", self._path_typed)
        ttk.Label(bar, text="message (name, CAN id) or signal (▼: the list).   Ctrl + wheel: zoom · drag: move · "
                            "point at a line / node: details · LIN buses: from the network file of Generate files…",
                  foreground=GRAY).pack(side="left", fill="x", expand=True)
        pv = ttk.PanedWindow(page, orient="vertical")
        pv.pack(fill="both", expand=True, pady=(4, 0))
        f = ttk.Frame(pv)
        pv.add(f, weight=5)
        c = self.canvas = tk.Canvas(f, background="#ffffff", highlightthickness=0)
        xs = ttk.Scrollbar(f, orient="horizontal", command=c.xview)
        ys = ttk.Scrollbar(f, orient="vertical", command=c.yview)
        c.configure(xscrollcommand=xs.set, yscrollcommand=ys.set)
        c.grid(row=0, column=0, sticky="nsew")
        ys.grid(row=0, column=1, sticky="ns")
        xs.grid(row=1, column=0, sticky="ew")
        f.rowconfigure(0, weight=1)
        f.columnconfigure(0, weight=1)
        self.diagram_tip = ttk.Label(f, text="", foreground="#555555")
        self.diagram_tip.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(2, 0))
        pf = ttk.Frame(pv)
        pv.add(pf, weight=1)
        self.path_text = tk.Text(pf, height=5, wrap="none", relief="flat", font=("Segoe UI", 9),
                                 background=self.win.cget("background"), state="disabled")
        ps = ttk.Scrollbar(pf, orient="vertical", command=self.path_text.yview)
        self.path_text.configure(yscrollcommand=ps.set)
        self.path_text.pack(side="left", fill="both", expand=True)
        ps.pack(side="right", fill="y")
        c.bind("<ButtonPress-1>", lambda e: c.scan_mark(e.x, e.y))
        c.bind("<B1-Motion>", lambda e: c.scan_dragto(e.x, e.y, gain=1))
        c.bind("<MouseWheel>", self._diagram_wheel)
        c.bind("<Shift-MouseWheel>", lambda e: c.xview_scroll(-1 if e.delta > 0 else 1, "units"))
        c.bind("<Control-MouseWheel>", self._diagram_zoom)
        c.bind("<Motion>", self._diagram_motion)

    def _diagram_wheel(self, e):
        self.canvas.yview_scroll(-1 if e.delta > 0 else 1, "units")

    def _diagram_zoom(self, e):
        z = min(3.0, max(0.3, self._zoom * (1.1 if e.delta > 0 else 1 / 1.1)))
        if abs(z - self._zoom) > 1e-6:
            self._zoom = z
            self._draw_diagram()

    def _diagram_motion(self, _e):
        cur = self.canvas.find_withtag("current")
        self.diagram_tip.configure(text=self._tips.get(cur[0], "") if cur else "")

    def _network(self):
        """The network file of Generate files… (its LIN buses), read again when it changed."""
        from .generate import NETWORK_NAME, default_folder
        p = os.path.join(default_folder(self.cfg), NETWORK_NAME) if self.cfg.path else ""
        key = (p, os.path.getmtime(p)) if p and os.path.isfile(p) else None
        if key != self._net_cache[0]:
            self._net_cache = (key, diagram.network_of(self.cfg) if key else None)
        return self._net_cache[1]

    def show_diagram(self):
        """Draw the picture of the new network when page 4 is shown (else at the next visit)."""
        if self.nb.select() != str(self.diagram_page):
            return
        self._model = None
        if self.rep is not None and self.plan is not None and self.cfg.ethernet:
            try:
                self._model = diagram.model(self.cfg, self.rep, self.plan, self._network(), self._channels())
            except Exception as exc:    # shown in the log
                self.log("[ERROR] Network diagram: " + _error_lines(exc)[0], "error")
        self.show_path()

    def _path_index(self) -> list:
        """The messages and signals to search (diagram.path_index), kept per report."""
        if self._index[0] is not self.rep:
            self._index = (self.rep, diagram.path_index(self.rep) if self.rep is not None else [])
        return self._index[1]

    def _path_values(self):
        hits = diagram.find_paths(self._path_index(), self.path_var.get())
        self.path_cb.configure(values=[e.label for e in hits[:500]])

    def _path_typed(self, e):
        if e.keysym in ("Return", "Escape", "Up", "Down", "Left", "Right", "Tab"):
            return
        self._path_values()
        if not self.path_var.get().strip():
            self.show_path()

    def show_path(self):
        """The picture with the path of the message or signal of Path of (none: the plain picture)."""
        self._pic = None
        text = self.path_var.get().strip()
        entry = diagram.choose_path(self._path_index(), text) if text else None
        hl = None
        lines: list[tuple[str, str]] = []
        if self._model is not None:
            try:
                hl = diagram.highlight(self.cfg, self.rep, self.plan, entry.name, entry.kind) if entry else None
                self._pic = diagram.layout(self._model, hl)
            except Exception as exc:    # shown in the log
                self.log("[ERROR] Network diagram: " + _error_lines(exc)[0], "error")
        if hl is not None:
            lines = hl.lines()
        elif text and self.rep is not None:
            hits = diagram.find_paths(self._path_index(), text)
            lines = [(f"No message or signal '{text}'." if not hits else
                      f"{len(hits)} messages / signals match '{text}': choose one in the list (▼).", ORANGE)]
        else:
            lines = [("Path of: choose a message (name, CAN id) or a signal to see where it goes in the new network.",
                      GRAY)]
        t = self.path_text
        t.configure(state="normal")
        t.delete("1.0", "end")
        for k, (line, color) in enumerate(lines):
            tag = f"c{color}"
            t.tag_configure(tag, foreground=color, font=("Segoe UI", 9, "normal" if line.startswith(" ") else "bold"))
            t.insert("end", line + ("\n" if k < len(lines) - 1 else ""), tag)
        t.configure(state="disabled")
        self._draw_diagram()

    def _draw_diagram(self):
        c, z = self.canvas, self._zoom
        c.delete("all")
        self._tips = {}
        if self._pic is None:
            c.create_text(20, 20, anchor="nw", fill=GRAY, font=("Segoe UI", 10),
                          text="First the old network (1) and the Ethernet nodes of the zonal network (2).")
            c.configure(scrollregion=(0, 0, 600, 100))
            return
        anchors = {"w": "w", "center": "center", "e": "e"}
        for s in self._pic.shapes:
            xy = [v * z for v in s.xy]
            if s.kind == "rect":
                i = c.create_rectangle(*xy, fill=s.fill or "", outline=s.color, width=max(1, s.width * z))
            elif s.kind == "line":
                w = max(1, s.width * z)
                i = c.create_line(*xy, fill=s.color, width=w, dash=(6, 4) if s.dash else (),
                                  arrow="last" if s.arrow else "none", arrowshape=(4 * w, 4 * w, 1.6 * w))
            else:
                i = c.create_text(*xy, text=s.text, fill=s.color, anchor=anchors[s.anchor],
                                  font=("Segoe UI", max(5, round(s.size * z)), "bold" if s.bold else "normal"))
            if s.tip:
                self._tips[i] = s.tip
        c.configure(scrollregion=(0, 0, self._pic.width * z, self._pic.height * z))

    def save_diagram(self):
        if self._pic is None:
            messagebox.showinfo(TITLE, "First the old network (1) and the zonal network (2).", parent=self.win)
            return
        folder = os.path.dirname(self.cfg.path) if self.cfg.path else ""
        stem = os.path.splitext(os.path.basename(self.cfg.path))[0] if self.cfg.path else "ZonalNetwork"
        entry = diagram.choose_path(self._path_index(), self.path_var.get())
        if entry is not None:
            stem += "_" + "".join(ch if ch.isalnum() or ch in "_-" else "_" for ch in entry.name)
        p = filedialog.asksaveasfilename(parent=self.win, title="Network diagram", defaultextension=".svg",
                                         initialdir=folder or None, initialfile=f"{stem}_diagram.svg",
                                         filetypes=[("SVG picture (browser)", "*.svg")])
        if not p:
            return
        try:
            diagram.write_svg(self._pic, p)
        except OSError as exc:
            self.log("[ERROR] " + _error_lines(exc)[0], "error")
            return
        self.log(f"Network diagram: {p}")

    def log(self, text, tag=None):
        self.log_text.insert("end", text + "\n", tag or ())
        self.log_text.see("end")

    # ------------------------------------------------------------------ file
    def _title(self):
        name = os.path.basename(self.cfg.path) if self.cfg.path else "(not saved)"
        self.win.title(f"{TITLE} - {name}{' *' if self.dirty else ''}")
        self.file_label.configure(text=self.cfg.path or "")

    def changed(self):
        """Step 1 changed: read the old network again."""
        self.dirty = True
        self.refresh()

    def zonal_changed(self):
        """Step 2 changed: plan the new paths again."""
        self.dirty = True
        self._title()
        self.replan()

    def ask_save(self) -> bool:
        if not self.dirty or not (self.cfg.dbcs or self.cfg.table or self.cfg.path):
            return True
        r = messagebox.askyesnocancel(TITLE, "Save the changes?", parent=self.win)
        if r is None:
            return False
        return self.save() if r else True

    def new(self):
        """Start again from nothing; the window opens empty next time until this one is saved."""
        if not self.ask_save():
            return
        self.cfg, self.rep, self.plan, self.dirty = MigrationConfig(), None, None, False
        s = _settings()
        if s is not None and s.pop(SETTINGS_KEY, None):
            try:
                s.save()
            except OSError:
                pass
        self.log("New: Add… the DBC files of the old network and choose the routing table.")
        self.refresh()

    def open_dialog(self):
        if not self.ask_save():
            return
        p = filedialog.askopenfilename(parent=self.win, title="Open",
                                       filetypes=[("Zonal migration", "*.json"), ("All files", "*.*")])
        if p:
            self.open_file(p)

    def open_file(self, path):
        try:
            self.cfg = MigrationConfig.load(path)
        except (OSError, ValueError) as exc:
            messagebox.showerror(TITLE, str(exc), parent=self.win)
            return
        self.dirty = False
        self._remember()
        self.log(f"Opened {self.cfg.path}")
        self.refresh()

    def _remember(self):
        s = _settings()
        if s is not None and self.cfg.path:
            s[SETTINGS_KEY] = self.cfg.path
            try:
                s.save()
            except OSError:
                pass

    def save(self) -> bool:
        try:
            if not self.cfg.path:
                p = filedialog.asksaveasfilename(parent=self.win, title="Save", defaultextension=".json",
                                                 initialfile="ZonalMigration.json",
                                                 filetypes=[("Zonal migration", "*.json")])
                if not p:
                    return False
                self.cfg.save(p)
            else:
                self.cfg.save()
        except (OSError, ValueError) as exc:
            messagebox.showerror(TITLE, str(exc), parent=self.win)
            return False
        self.dirty = False
        self._remember()
        self._title()
        self.log(f"Saved {self.cfg.path}")
        return True

    def close(self):
        if self.ask_save():
            self.win.destroy()

    # ------------------------------------------------------------------ step 1 inputs
    def add_dbc(self):
        ps = filedialog.askopenfilenames(parent=self.win, title="DBC files of the old network",
                                         filetypes=[("CAN database", "*.dbc"), ("All files", "*.*")])
        known = {os.path.normcase(p) for p in self.cfg.dbc_paths()}
        new = [os.path.abspath(p) for p in ps if os.path.normcase(os.path.abspath(p)) not in known]
        if new:
            self.cfg.dbcs = self.cfg.dbc_paths() + new
            self.changed()

    def remove_dbc(self):
        sel = set(self.bus_tv.selection())
        if not sel:
            return
        gone = {os.path.normcase(self.bus_tv.set(i, "file")) for i in sel}
        self.cfg.dbcs = [p for p in self.cfg.dbc_paths() if os.path.normcase(p) not in gone]
        names = {self.bus_tv.set(i, "bus") for i in sel}
        self.cfg.columns = {k: v for k, v in self.cfg.columns.items() if k not in names}
        self.changed()

    def choose_table(self):
        p = filedialog.askopenfilename(parent=self.win, title="Routing table of the old gateway",
                                       filetypes=[("Routing table", "*.xlsx *.xlsm *.csv *.txt"),
                                                  ("All files", "*.*")])
        if p:
            self.cfg.table = os.path.abspath(p)
            self.changed()

    def clear_table(self):
        if self.cfg.table:
            self.cfg.table = ""
            self.changed()

    def choose_hpc_io(self):
        p = filedialog.askopenfilename(parent=self.win, title="BSW IO list of the HPC software (sheet SWC_INF)",
                                       filetypes=[("Excel", "*.xlsx *.xlsm"), ("All files", "*.*")])
        if p:
            self.cfg.hpc_io = os.path.abspath(p)
            self.changed()

    def clear_hpc_io(self):
        if self.cfg.hpc_io:
            self.cfg.hpc_io = ""
            self.changed()

    def gateways_changed(self):
        names = [g.strip() for g in self.gw_var.get().replace(";", ",").split(",") if g.strip()]
        if names != self.cfg.gateways:
            self.cfg.gateways = names
            self.changed()

    def _bus_double(self, event):
        item = self.bus_tv.identify_row(event.y)
        if not item or self.bus_tv.identify_column(event.x) != "#2":
            return
        if self.rep is None or self.rep.table is None:
            self.log("Choose the routing table first.", "warning")
            return
        bus = self.bus_tv.set(item, "bus")
        nets = [NO_COLUMN + " = automatic"] + list(self.rep.table.networks)
        current = self.cfg.columns.get(bus, NO_COLUMN + " = automatic")

        def done(value):
            if value.startswith(NO_COLUMN):
                self.cfg.columns.pop(bus, None)
            else:
                self.cfg.columns[bus] = value
            self.changed()
        _choose_menu(self.bus_tv, event, nets, current, done)

    # ------------------------------------------------------------------ step 2 edits
    def _olds(self) -> list[str]:
        return tobe.old_bus_names(self.rep) if self.rep else []

    def _name(self, title, prompt, initial="", taken=()) -> str:
        name = simpledialog.askstring(TITLE, prompt, initialvalue=initial, parent=self.win)
        name = (name or "").strip()
        if not name:
            return ""
        if not all(c.isalnum() or c in "_-" for c in name):
            messagebox.showerror(TITLE, f"'{name}': letters, digits, _ and - only.", parent=self.win)
            return ""
        if name in taken:
            messagebox.showerror(TITLE, f"{title} {name} exists already.", parent=self.win)
            return ""
        return name

    def add_eth(self):
        name = self._name("Ethernet node", "Name of the Ethernet node (HPC or zonal ECU):",
                          taken={e.name for e in self.cfg.ethernet})
        if name:
            self.cfg.add_eth(name, ZONAL if self.cfg.hpc() else HPC)
            self.zonal_changed()

    def remove_eth(self):
        for i in self.eth_tv.selection():
            self.cfg.remove_eth(self.eth_tv.set(i, "name"))
        self.zonal_changed()

    def _eth_double(self, event):
        item = self.eth_tv.identify_row(event.y)
        if not item:
            return
        name = self.eth_tv.set(item, "name")
        if self.eth_tv.identify_column(event.x) == "#3":
            self._cable_menu(event, name)
            return
        if self.eth_tv.identify_column(event.x) == "#2":
            cur = "HPC" if self.cfg.eth(name).role == HPC else "Zonal ECU"

            def done(v):
                self.cfg.set_role(name, HPC if v == "HPC" else ZONAL)
                self.zonal_changed()
            _choose_menu(self.eth_tv, event, ["HPC", "Zonal ECU"], cur, done)
            return

        def renamed(text):
            if text and text != name and self.cfg.eth(text) is None:
                self.cfg.rename_eth(name, text)
                self.zonal_changed()
        _edit_cell(self.eth_tv, item, "#1", name, renamed)

    def _cable_menu(self, event, name):
        """Ethernet cables of node *name* (check = a cable to that node) and the speed of every cable."""
        m = tk.Menu(self.eth_tv, tearoff=False)
        now = set(self.cfg.cabled_to(name))
        self._menu_vars = []

        def cable(other, var):
            self.cfg.set_cable(name, other, var.get())
            self.zonal_changed()
        for e in self.cfg.ethernet:
            if e.name != name:
                v = tk.BooleanVar(value=e.name in now)
                self._menu_vars.append(v)
                m.add_checkbutton(label=f"Ethernet cable {name} – {e.name}", variable=v,
                                  command=lambda o=e.name, v=v: cable(o, v))
        m.add_separator()
        sub = tk.Menu(m, tearoff=False)
        sv = tk.IntVar(value=self.cfg.eth_speed)
        self._menu_vars.append(sv)

        def speed(v):
            self.cfg.eth_speed = v
            self.zonal_changed()
        for v in SPEEDS:
            sub.add_radiobutton(label=speed_text(v), variable=sv, value=v, command=lambda v=v: speed(v))
        m.add_cascade(label=f"Speed of every Ethernet cable: {speed_text(self.cfg.eth_speed)}", menu=sub)
        if self.cfg.cables is not None:
            def ring():
                self.cfg.cables = None
                self.zonal_changed()
            m.add_command(label="Default: a ring in the order of the Ethernet nodes", command=ring)
        m.tk_popup(event.x_root, event.y_root)

    def add_bus(self):
        olds = self._olds()
        name = self._name("CAN bus", "Name of the new CAN bus:",
                          taken={b.name for b in self.cfg.effective_buses(olds)})
        if name:
            self.cfg.add_bus(name, old_buses=olds)
            self.zonal_changed()

    def remove_bus(self):
        olds = self._olds()
        for i in self.can_tv.selection():
            if OLD_ONLY not in self.can_tv.item(i, "tags"):
                self.cfg.remove_bus(self.can_tv.set(i, "bus"), olds)
        self.zonal_changed()

    def _can_double(self, event):
        item = self.can_tv.identify_row(event.y)
        if not item:
            return
        olds = self._olds()
        name = self.can_tv.set(item, "bus")
        col = self.can_tv.identify_column(event.x)
        if OLD_ONLY in self.can_tv.item(item, "tags"):
            self._old_double(item, name, col, olds)
            return

        def setter(fn):
            def done(v):
                self.cfg.materialize(olds)
                b = next(x for x in self.cfg.can_buses if x.name == name)
                fn(b, v)
                self.zonal_changed()
            return done
        b = self.cfg.bus(name, olds)
        if b is None:
            return
        if col == "#2":
            eths = [e.name for e in self.cfg.ethernet]
            if not eths:
                self.log("Add the Ethernet nodes first.", "warning")
                return
            _choose_menu(self.can_tv, event, eths, b.ecu, setter(lambda x, v: setattr(x, "ecu", v)))
        elif col == "#3":
            _choose_menu(self.can_tv, event, [NO_COLUMN] + olds, b.old or NO_COLUMN,
                         setter(lambda x, v: setattr(x, "old", "" if v == NO_COLUMN else v)))
        elif col == "#4":
            vals = ["automatic (like the old bus)", "CAN FD", "classic CAN"]
            cur = vals[0] if b.fd is None else vals[1] if b.fd else vals[2]
            _choose_menu(self.can_tv, event, vals, cur,
                         setter(lambda x, v: setattr(x, "fd", None if v == vals[0] else v == vals[1])))
        elif col == "#5":
            def channel(text):
                v = eth_nodes.parse_channel(text)
                if text.strip() and v is None:
                    self.log(f"Channel id of {name}: 0x01..0xFF (or 1..255; empty = none)", "warning")
                    return
                setter(lambda x, _v: setattr(x, "channel_id", v))(text)
                try:
                    eth_nodes.remember_channel(name, v, _settings())
                except Exception:       # no settings: kept in the migration file only
                    pass
            cur = self.cfg.channel_of(b, self._channels())
            _edit_cell(self.can_tv, item, "#5", "" if cur is None else f"0x{cur:02X}", channel)
        elif col == "#1":
            def renamed(text):
                if text and text != name and self.cfg.bus(text, olds) is None:
                    self.cfg.rename_bus(name, text, olds)
                    self.zonal_changed()
            _edit_cell(self.can_tv, item, "#1", name, renamed)

    def _old_double(self, item, name: str, col: str, olds):
        """A gray row (an old bus without new bus): only its channel id can be set."""
        if col != "#5":
            self.log(f"{name} is an old bus without a new bus: only its channel id is used (header ids of what was "
                     f"sent on it in the old network). Add… a bus made from it to have it again.", "info")
            return

        def channel(text):
            v = eth_nodes.parse_channel(text)
            if text.strip() and v is None:
                self.log(f"Channel id of {name}: 0x01..0xFF (or 1..255; empty = none)", "warning")
                return
            self.cfg.set_old_channel(name, v)
            try:
                eth_nodes.remember_channel(name, v, _settings())
            except Exception:       # no settings: kept in the migration file only
                pass
            self.zonal_changed()
        cur = self.cfg.old_channel(name, olds, self._channels())
        _edit_cell(self.can_tv, item, "#5", "" if cur is None else f"0x{cur:02X}", channel)

    def _paste_channels(self, _event=None):
        """Ctrl+V on the CAN buses: a table 'CAN bus <tab> id' gives the buses of that name their channel id and is
        remembered (user settings) for the next files."""
        try:
            text = self.win.clipboard_get()
        except tk.TclError:
            return "break"
        table = eth_nodes.parse_channel_table(text)
        if not table:
            self.log("Paste a table of CAN bus names and channel ids (two columns, e.g. from Excel).", "warning")
            return "break"
        try:
            eth_nodes.remember_channels(table, _settings())
        except Exception:               # no settings: only this file
            pass
        olds = self._olds()
        self.cfg.materialize(olds)
        keys = {eth_nodes.bus_key(k): v for k, v in table.items()}
        hits = [b.name for b in self.cfg.can_buses if eth_nodes.bus_key(b.name) in keys]
        for b in self.cfg.can_buses:
            if eth_nodes.bus_key(b.name) in keys:
                b.channel_id = keys[eth_nodes.bus_key(b.name)]
        for o in self.cfg.old_only(olds):       # the gray rows: old buses without new bus
            if eth_nodes.bus_key(o) in keys:
                self.cfg.set_old_channel(o, keys[eth_nodes.bus_key(o)])
                hits.append(o)
        self.log(f"Channel ids: {len(table)} remembered, {len(hits)} bus(es) of this network set"
                 + (f" ({', '.join(hits)})" if hits else ""), "info")
        self.zonal_changed()
        return "break"

    def _node_menu(self, event):
        item = self.node_tv.identify_row(event.y)
        if not item:
            return
        if item not in self.node_tv.selection():
            self.node_tv.selection_set(item)
        names = [self.node_tv.set(i, "node") for i in self.node_tv.selection()]
        olds = self._olds()

        def put(place):
            self.cfg.set_place(names, place)
            self.zonal_changed()
        m = tk.Menu(self.node_tv, tearoff=False)
        what = names[0] if len(names) == 1 else f"{len(names)} nodes"
        m.add_command(label=f"{what}: default (stays on the new bus of its old bus; old gateway: in the HPC)",
                      command=lambda: put(None))
        m.add_separator()
        sub = tk.Menu(m, tearoff=False)
        for e in self.cfg.ethernet:
            sub.add_command(label=e.name + (" (HPC)" if e.role == HPC else ""),
                            command=lambda e=e.name: put(MERGE + e))
        m.add_cascade(label="Merged into (its software runs on)", menu=sub,
                      state="normal" if self.cfg.ethernet else "disabled")
        sub = tk.Menu(m, tearoff=False)
        for b in self.cfg.effective_buses(olds):
            sub.add_command(label=f"{b.name} ({b.ecu or 'no Ethernet node'})",
                            command=lambda b=b.name: put(BUS + b))
        m.add_cascade(label="On the CAN bus", menu=sub)
        m.add_command(label="Ignore for now (not converted, listed)", command=lambda: put(IGNORE))
        m.tk_popup(event.x_root, event.y_root)

    # ------------------------------------------------------------------ analysis
    def refresh(self):
        self._title()
        self.table_var.set(self.cfg.table_path())
        self.hpc_io_var.set(self.cfg.hpc_io_path())
        self.gw_var.set(", ".join(self.cfg.gateways))
        if not self.cfg.dbcs:
            self.rep = None
            self.replan()
            return
        if self._busy:
            self._again = True
            return
        self._busy = True
        self.win.configure(cursor="watch")
        self.summary.configure(text="Reading the DBC files …")
        cfg = MigrationConfig.from_dict(self.cfg.to_dict(), self.cfg.path)
        cache = self.cache

        def work():
            try:
                self._q.put((cfg.analyze(cache), None))
            except Exception as exc:            # shown in the log
                self._q.put((None, (exc, traceback.format_exc())))
        threading.Thread(target=work, daemon=True).start()
        self.win.after(100, self._poll)

    def _poll(self):
        try:
            rep, err = self._q.get_nowait()
        except queue.Empty:
            self.win.after(100, self._poll)
            return
        self._busy = False
        self.win.configure(cursor="")
        if self._again:
            self._again = False
            self.refresh()
            return
        if err:
            lines = _error_lines(err[0])
            self.log("[ERROR] " + lines[0], "error")
            for line in lines[1:]:
                self.log("        " + line, "error")
            return
        self.rep = rep
        self.log(rep.summary())
        for i in rep.infos:
            self.log("[INFO] " + i)
        for p in rep.problems:
            self.log("[PROBLEM] " + p, "error")
        n = sum(1 for f in rep.flows if f.problems)
        if n:
            self.log(f"[PROBLEM] {n} message(s) of the old network with a problem: 1 Old network, Show 'With a "
                     f"problem'", "error")
        self._default_ethernet()
        self.replan(log=True)

    def _default_ethernet(self):
        """No Ethernet node yet: take the HPC and the zonal ECUs of the gateway node table (user settings)."""
        if self.cfg.ethernet or self.rep is None or not self.rep.buses:
            return
        try:
            table = eth_nodes.load(_settings())
        except Exception:           # no settings: nothing to take
            table = []
        if not table:
            return
        hpc = next((n for n in table if n.role == "hpc"), None)
        for n in table:
            self.cfg.add_eth(n.name, HPC if n is hpc else ZONAL)
        self.dirty = True
        self._title()
        self.log(f"Ethernet nodes from the gateway node table: {', '.join(n.name for n in table)} (2 Zonal network: "
                 f"change or remove them)")

    def replan(self, log=False):
        self.plan = tobe.plan(self.cfg, self.rep) if self.rep is not None else None
        self.show_inputs()
        self.show_flows()
        self.show_zonal()
        self.show_new()
        self.show_diagram()
        self._hint()
        if log and self.plan is not None and self.cfg.ethernet:
            self.log("New network: " + self.plan.summary())
            for tag, items in (("error", self.plan.problems), ("warning", self.plan.warnings)):
                for p in items[:15]:
                    self.log(f"[{'PROBLEM' if tag == 'error' else 'WARNING'}] {p}", tag)
                if len(items) > 15:
                    self.log(f"  (+{len(items) - 15} more: 3 New paths, Excel report… sheet Problems)", tag)

    def _hint(self):
        tab, text = 0, ""
        rep, plan = self.rep, self.plan
        if not self.cfg.dbcs:
            text = "1 Old network: Add… the DBC files of the old network (one per bus)."
        elif rep is None:
            text = "Reading the DBC files …"
        elif not self.cfg.table:
            text = "1 Old network: choose the routing table of the old gateway (…)."
        elif any(not b.column for b in rep.buses):
            b = next(b for b in rep.buses if not b.column)
            text = f"1 Old network: bus {b.name} has no routing table column: double-click its Table column."
        elif not self.cfg.ethernet:
            tab, text = 1, "2 Zonal network: Add… the HPC and the zonal ECUs."
        elif plan is not None and any(not b.ecu for b in self.cfg.effective_buses(self._olds())):
            b = next(b for b in self.cfg.effective_buses(self._olds()) if not b.ecu)
            tab, text = 1, (f"2 Zonal network: CAN bus {b.name}: double-click Ethernet node to choose its zonal ECU "
                            f"(or remove the bus); then right-click the nodes that are merged or move.")
        elif plan is not None and plan.problems:
            tab, text = 2, (f"3 New paths: {len(plan.problems)} problem(s): the bus checks and Show 'With a "
                            f"problem' (or the sheet Problems of the Excel report).")
        else:
            tab, text = 2, ("3 New paths: check what each Ethernet node does and the new paths; then Generate files… "
                            "(DBC files, routing table and network of the zonal ECUs).")
        self._hint_tab = tab
        self.hint_text.configure(text=text)

    # ------------------------------------------------------------------ views
    def show_inputs(self):
        tv = self.bus_tv
        tv.delete(*tv.get_children())
        rep = self.rep
        buses = {os.path.normcase(b.path): b for b in (rep.buses if rep else [])}
        for p in self.cfg.dbc_paths():
            b = buses.get(os.path.normcase(os.path.abspath(p)))
            if b is None:
                tv.insert("", "end", values=("?", "", "", "", p), tags=("bad",))
                continue
            col = b.column or ("-" if rep.table is None else "? (choose)")
            bad = rep.table is not None and not b.column
            tv.insert("", "end", values=(b.name, col + (" *" if b.column_by_user and b.column else ""),
                                         ", ".join(b.gateways), len(b.db.messages), b.path),
                      tags=("bad",) if bad else ())
        if rep is None or not rep.gateways:
            self.gw_hint.configure(text="Empty = guessed from the DBC files and the routing table.")
        elif rep.gateways_guessed:
            self.gw_hint.configure(text=f"Empty = guessed: {', '.join(rep.gateways)}")
        else:
            missing = [g for g in rep.gateways if not any(g in b.gateways for b in rep.buses)]
            self.gw_hint.configure(text=f"Not in any DBC file: {', '.join(missing)}" if missing else "")
        tv = self.net_tv
        tv.delete(*tv.get_children())
        for n in (rep.networks if rep else []):
            tag = () if n.bus else ("other",) if n.kind != asis.CAN or not (n.as_source or n.as_dest) else ("bad",)
            tv.insert("", "end", values=(n.column, n.kind, n.bus or "-", n.as_source, n.as_dest), tags=tag)
        _autofit(self.bus_tv)
        _autofit(self.net_tv)

    def _visible(self, f: asis.Flow) -> bool:
        mode = self.show_var.get()
        if mode == SHOW[1] and not f.routed:
            return False
        if mode == SHOW[2] and (f.routed or f.own or f.origin_kind != asis.CAN):
            return False
        if mode == SHOW[3] and not f.own:
            return False
        if mode == SHOW[4] and f.origin_kind == asis.CAN:
            return False
        if mode == SHOW[5] and not f.problems:
            return False
        text = self.filter.get_text().strip().lower()
        if not text:
            return True
        hay = " ".join([f.id_text, f.message, f.from_text, f.via_text, f.to_text]).lower() + self._signal_text(f)
        return all(w in hay for w in text.split())

    def _signal_text(self, f: asis.Flow) -> str:
        """' ' + signal names of flow *f* in lower case (search by signal), kept per report."""
        if getattr(self, "_sig_rep", None) is not self.rep:
            self._sig_rep, self._sig_text = self.rep, {}
        key = id(f)
        if key not in self._sig_text:
            self._sig_text[key] = " " + " ".join(asis.flow_signals(self.rep, f)).lower() if self.rep else ""
        return self._sig_text[key]

    def show_flows(self):
        tv = self.flow_tv
        tv.delete(*tv.get_children())
        self._flow_of = {}
        self._show_flow_detail()
        rep = self.rep
        if rep is None:
            self.summary.configure(text="")
            return
        shown = 0
        for f in rep.flows:
            if not self._visible(f):
                continue
            shown += 1
            tag = "problem" if f.problems else "routed" if f.routed else ""
            note = "; ".join(f.problems + f.notes)
            parent = tv.insert("", "end", values=(f.id_text, f.message, f.kind + (" (gateway)" if f.own else ""),
                                                  f.from_text, f.via_text, f.to_text, note), tags=(tag,) if tag else ())
            self._flow_of[parent] = f
            for leg in f.legs():
                to = f"{leg.node or '?'} @ {leg.bus}" + (" (receives it)" if leg.uses else "")
                name = leg.message if leg.message != f.message else ""
                tv.insert(parent, "end", values=("", f"   -> {name}" if name else "", "", "", leg.via or "direct",
                                                 to, ", ".join(leg.signals)), tags=("leg",))
        self.summary.configure(text=f"{shown} of {len(rep.flows)} shown.   " + rep.summary())
        _autofit(tv)

    def _show_flow_detail(self):
        """Problems and notes of the selected message, in full, below the list."""
        sel = self.flow_tv.selection()
        iid = sel[0] if sel else ""
        f = self._flow_of.get(iid) or self._flow_of.get(self.flow_tv.parent(iid)) if iid else None
        t = self.flow_detail
        t.configure(state="normal")
        t.delete("1.0", "end")
        if f is not None:
            t.insert("end", f"{f.id_text} {f.message}  from {f.from_text}\n")
            for p in f.problems:
                t.insert("end", f"PROBLEM: {p}\n", "problem")
            for n in f.notes:
                t.insert("end", f"note: {n}\n", "note")
            if not f.problems and not f.notes:
                t.insert("end", "no problem\n", "note")
        t.configure(state="disabled")

    def show_zonal(self):
        rep, plan = self.rep, self.plan
        olds = self._olds()
        buses = self.cfg.effective_buses(olds)
        tv = self.eth_tv
        tv.delete(*tv.get_children())
        merged = {}
        if plan is not None:
            for s in plan.ecus:
                merged[s.name] = s.merged
        for e in self.cfg.ethernet:
            tv.insert("", "end", values=(e.name, "HPC (not generated)" if e.role == HPC else "zonal ECU",
                                         ", ".join(self.cfg.cabled_to(e.name)) or "-",
                                         ", ".join(b.name for b in buses if b.ecu == e.name),
                                         ", ".join(merged.get(e.name, []))), tags=("hpc",) if e.role == HPC else ())
        tv = self.can_tv
        tv.delete(*tv.get_children())
        on_bus: dict[str, list] = {}
        if plan is not None:
            for (n, o), p in plan.places.items():
                if p.kind == tobe.ON_CAN:
                    on_bus.setdefault(p.bus, []).append(n if o == next((b.old for b in buses if b.name == p.bus),
                                                                       None) else f"{n} (from {o})")
        channels = self._channels()
        auto_fd = {c.bus.name: c.fd for c in plan.buses} if plan is not None else {}
        for b in buses:
            fd = "CAN FD" if b.fd else "classic"
            if b.fd is None:        # like the old bus, else like the old buses of its nodes
                fd = f"auto ({'CAN FD' if auto_fd[b.name] else 'classic'})" if b.name in auto_fd else "auto"
            tv.insert("", "end", values=(b.name, b.ecu or "? (choose)", b.old or "-", fd,
                                         _channel_text(self.cfg.channel_of(b), self.cfg.channel_of(b, channels)),
                                         ", ".join(dict.fromkeys(on_bus.get(b.name, [])))),
                      tags=("bad",) if not b.ecu else ())
        for o in self.cfg.old_only(olds):        # old buses without new bus: their channel id (header ids)
            tv.insert("", "end", values=(o, "- (no new bus)", o, "-",
                                         _channel_text(self.cfg.old_channel(o, olds),
                                                       self.cfg.old_channel(o, olds, channels)),
                                         "header ids of what was sent on it in the old network"), tags=(OLD_ONLY,))
        _autofit(self.eth_tv)
        _autofit(tv)
        self.show_nodes()

    @staticmethod
    def _channels() -> dict:
        """Channel ids the user gave bus names before (user settings): defaults of the Channel id column."""
        try:
            return eth_nodes.load_channels(_settings())
        except Exception:               # no settings
            return {}

    def show_nodes(self):
        tv = self.node_tv
        keep = {tv.set(i, "node") for i in tv.selection()}
        tv.delete(*tv.get_children())
        if self.rep is None:
            return
        text = self.node_filter.get_text().strip().lower()
        for row in tobe.node_rows(self.cfg, self.rep):
            node, olds, tx, rx, place, ecu, user = row
            if text and not all(w in f"{node} {olds} {place} {ecu}".lower() for w in text.split()):
                continue
            tag = "bad" if place.startswith("?") else "off" if place == "ignored" else "user" if user else ""
            iid = tv.insert("", "end", values=(node, olds, tx, rx, place, ecu), tags=(tag,) if tag else ())
            if node in keep:
                tv.selection_add(iid)
        _autofit(tv)

    def _new_visible(self, x: tobe.NewLeg) -> bool:
        mode = self.new_show.get()
        if mode == SHOW_NEW[-1]:
            if not x.problem:
                return False
        elif mode in _SHOW_CASE and x.case != _SHOW_CASE[mode]:
            return False
        text = self.new_filter.get_text().strip().lower()
        if not text:
            return True
        hay = " ".join([x.flow.id_text, x.flow.message, x.flow.from_text, x.leg.node, x.leg.bus, x.src.text,
                        x.dst.text, x.text]).lower() + self._signal_text(x.flow)
        return all(w in hay for w in text.split())

    def show_new(self):
        for tv in (self.ecu_tv, self.check_tv, self.new_tv):
            tv.delete(*tv.get_children())
        plan = self.plan
        if plan is None or self.rep is None:
            self.new_summary.configure(text="")
            return
        for r in tobe.ecu_rows(plan):
            self.ecu_tv.insert("", "end", values=r)
        for c in plan.buses:
            note = "; ".join(c.problems + c.warnings)
            tag = "bad" if c.problems else "warn" if c.warnings else ""
            self.check_tv.insert("", "end", values=(c.bus.name, c.bus.ecu or "?", "yes" if c.fd else "",
                                                    len(c.messages), note), tags=(tag,) if tag else ())
        by_flow: dict[int, list] = {}
        for x in plan.legs:
            if self._new_visible(x):
                by_flow.setdefault(id(x.flow), []).append(x)
        shown = 0
        for f in self.rep.flows:
            legs = by_flow.get(id(f))
            if not legs:
                continue
            shown += len(legs)
            cases = list(dict.fromkeys(x.case for x in legs))
            bad = any(x.problem for x in legs)
            off = all(x.case in (tobe.SKIPPED, tobe.NOT_CONVERTED, tobe.LATER, tobe.NOT_USED) for x in legs)
            tag = "problem" if bad else "off" if off else "routed" if tobe.ETH in cases else ""
            who = ", ".join(f.origin_nodes) if f.origin_kind == asis.CAN else f.origin_kind
            parent = self.new_tv.insert("", "end", values=(f.id_text, f.message, f"{who or '?'}: {legs[0].src.text}",
                                                           f"{len(legs)} receiver(s)", ", ".join(cases), "",
                                                           f.via_text or "direct"), tags=(tag,) if tag else ())
            for x in legs:
                t = "problem" if x.problem else "leg"
                self.new_tv.insert(parent, "end",
                                   values=("", f"   -> {x.leg.message}" if x.leg.message != f.message else "", "",
                                           f"{x.leg.node or '?'}: {x.dst.text}", x.case, x.text,
                                           x.leg.via or "direct"), tags=(t,))
        self.new_summary.configure(text=f"{shown} of {len(plan.legs)} pairs shown.   {plan.summary()}")
        for tv in (self.ecu_tv, self.check_tv, self.new_tv):
            _autofit(tv)

    # ------------------------------------------------------------------ report
    def export(self):
        if self.rep is None or not self.rep.buses:
            messagebox.showinfo(TITLE, "Add the DBC files first.", parent=self.win)
            return
        if self._busy:
            self.log("Still reading the files, try again in a moment.", "warning")
            return
        folder = os.path.dirname(self.cfg.path) if self.cfg.path else os.path.dirname(self.rep.buses[0].path)
        stem = os.path.splitext(os.path.basename(self.cfg.path))[0] if self.cfg.path else "MessageFlow"
        p = filedialog.asksaveasfilename(parent=self.win, title="Excel report", defaultextension=".xlsx",
                                         initialdir=folder, initialfile=f"{stem}_flow.xlsx",
                                         filetypes=[("Excel", "*.xlsx")])
        if not p:
            return
        plan = self.plan if self.cfg.ethernet else None
        try:
            out = report.write_xlsx(self.rep, p, {"Migration file": self.cfg.path or "(not saved)"}, plan, self.cfg)
        except (OSError, RuntimeError) as exc:
            self.log("[ERROR] " + _error_lines(exc)[0], "error")
            return
        self.log(f"Excel report: {out}")
        try:
            os.startfile(out)            # type: ignore[attr-defined]  # Windows: open it
        except (AttributeError, OSError):
            pass


    # ------------------------------------------------------------------ step 3: the files of the new network
    def generate_files(self):
        if self.rep is None or not self.rep.buses or self.plan is None or not self.cfg.ethernet:
            messagebox.showinfo(TITLE, "First the old network (1) and the zonal network (2).", parent=self.win)
            return
        if self._busy:
            self.log("Still reading the files, try again in a moment.", "warning")
            return
        taken = self.cfg.take_channels(self._channels(), self._olds())     # suggestions -> the file (ZN-12)
        if taken:
            self.dirty = True
            self.log(f"Channel ids from your settings written into the migration file: {', '.join(taken)}", "info")
            self.show_zonal()
        if (self.dirty or not self.cfg.path) and not self.save():
            return
        folder = generate.default_folder(self.cfg)
        force = False
        if self.plan.problems:
            force = messagebox.askyesno(
                TITLE, f"The new network has {len(self.plan.problems)} problem(s) (3 New paths). The messages with a "
                       f"problem are left out.\n\nWrite the files anyway?", icon="warning", parent=self.win)
            if not force:
                return
        try:
            table = eth_nodes.load(_settings())
        except Exception:               # no settings: addresses are entered in the CAN Gateway window
            table = []
        self.win.configure(cursor="watch")
        self.win.update_idletasks()
        try:
            g = generate.generate(self.cfg, self.rep, self.plan, folder, table, force)   # the file's ids
        except Exception as exc:        # shown in the log
            lines = _error_lines(exc)
            self.log("[ERROR] " + lines[0], "error")
            for line in lines[1:]:
                self.log("        " + line, "error")
            return
        finally:
            self.win.configure(cursor="")
        for tag, items in (("error", g.problems), ("warning", g.warnings)):
            for p in items[:15]:
                self.log(f"[{'PROBLEM' if tag == 'error' else 'WARNING'}] {p}", tag)
            if len(items) > 15:
                self.log(f"  (+{len(items) - 15} more: sheet Problems of {generate.REPORT_NAME})", tag)
        if not g.network_path:
            return
        for i in g.infos:
            self.log("[INFO] " + i)
        self.log(f"Files of the new network in {g.folder}: " + ", ".join(
            os.path.basename(p) for p in [*g.dbc_files.values(), g.table_path, g.network_path, g.report_path,
                                          g.diagram_path] if p))
        self.show_diagram()
        self.log(g.summary())
        if messagebox.askyesno(TITLE, f"{g.summary()}.\n\nOpen the new network in the CAN Gateway window? It "
                                      f"generates the gateway file of each zonal ECU for DaVinci.",
                               parent=self.win):
            from ..app import open_app
            open_app(self.win, g.network_path)


def open_migration(master: tk.Misc | None = None, path: str | None = None):
    """Open the window in a Toplevel of *master* or in its own root window."""
    from ...gui.startup import bring_to_front, show_main_window
    if master is None:
        root = tk.Tk()
        init_style(root)
        root.migration = MigrationWindow(root, path)
        show_main_window(root, TITLE, None, "1500x940")
        return root
    top = tk.Toplevel(master)
    top.geometry("1500x940")
    top.migration = MigrationWindow(top, path)
    bring_to_front(top)
    return top


def main(path: str | None = None):
    root = open_migration(None, path)
    root.mainloop()
