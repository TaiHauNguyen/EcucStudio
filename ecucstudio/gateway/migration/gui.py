"""Window of the zonal migration, step 1: the old network. One page.

Left: the DBC files of the old network (one per bus; double-click Table column to choose the routing table column of
a bus), the routing table of the old gateway and the gateway node name(s) (empty = guessed). Right: every message
with where it starts, the gateway routes and where it ends (open a row: one line per destination). The analysis runs
again after every change. Excel report…: the same as an .xlsx file (Message flow, Paths, Problems, Buses).
"""
from __future__ import annotations

import os
import queue
import threading
import tkinter as tk
import traceback
from tkinter import filedialog, messagebox, ttk

from ...gui.theme import init_style
from ...gui.widgets import FilterEntry
from ..ethdb.gui import _error_lines, _settings, _tree
from . import asis, report
from .config import MigrationConfig

TITLE = "Zonal Migration"
SETTINGS_KEY = "migration_file"
GRAY, RED, BLUE = "#888888", "#c62828", "#1f5fa8"
SHOW = ("All messages", "Routed by the gateway", "Only on their bus", "From the gateway itself",
        "From LIN / Ethernet (no DBC)", "With a problem")
NO_COLUMN = "(none)"


def _choose_menu(widget, event, values, current, done):
    """Pop-up menu of *values* at the mouse; *done(value)* when another value is chosen."""
    m = tk.Menu(widget, tearoff=False)
    for v in values:
        m.add_command(label=("● " if v == current else "   ") + v,
                      command=lambda v=v: done(v) if v != current else None)
    m.tk_popup(event.x_root, event.y_root)


class MigrationWindow:
    def __init__(self, win, path: str | None = None):
        self.win = win
        self.cfg = MigrationConfig()
        self.rep: asis.FlowReport | None = None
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
            self.log("Add… the DBC files of the old network (one per bus) and choose the routing table of the old "
                     "gateway.")

    # ------------------------------------------------------------------ layout
    def _build(self):
        w = self.win
        tb = ttk.Frame(w, padding=(8, 6))
        tb.pack(fill="x")
        for text, cmd in (("New", self.new), ("Open…", self.open_dialog), ("Save", self.save)):
            ttk.Button(tb, text=text, command=cmd).pack(side="left", padx=(0, 4))
        self.file_label = ttk.Label(tb, text="", foreground="#555555")
        self.file_label.pack(side="left", padx=12)
        ttk.Button(tb, text="Excel report…", command=self.export).pack(side="right")

        outer = ttk.PanedWindow(w, orient="vertical")
        outer.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        pw = ttk.PanedWindow(outer, orient="horizontal")
        outer.add(pw, weight=6)
        self.win.after(150, lambda: pw.sashpos(0, max(430, int(pw.winfo_width() * 0.32))))

        left = ttk.Frame(pw)
        pw.add(left, weight=2)
        lf = ttk.LabelFrame(left, text="1  Old network (domain architecture)", padding=6)
        lf.pack(fill="both", expand=True)
        ttk.Label(lf, text="DBC files, one per bus (bus name = DBName):").pack(anchor="w")
        bar = ttk.Frame(lf)
        bar.pack(fill="x", pady=(2, 0))
        ttk.Button(bar, text="Add…", command=self.add_dbc).pack(side="left")
        ttk.Button(bar, text="Remove", command=self.remove_dbc).pack(side="left", padx=4)
        f, self.bus_tv = _tree(lf, (("bus", "Bus", 110, False), ("col", "Table column", 105, False),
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
        f, self.net_tv = _tree(lf, (("col", "Column", 105, False), ("kind", "Kind", 60, False),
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
                                  placeholder="<Search message / node / bus / id>")
        self.filter.pack(side="left")
        self.show_var = tk.StringVar(value=SHOW[0])
        cb = ttk.Combobox(bar, textvariable=self.show_var, values=SHOW, state="readonly", width=28)
        cb.pack(side="left", padx=6)
        cb.bind("<<ComboboxSelected>>", lambda _e: self.show_flows())
        self.summary = ttk.Label(bar, text="", foreground="#555555")
        self.summary.pack(side="left", padx=6)
        ttk.Label(mf, text="Open a row (▸) for one line per destination.  Blue = routed by the gateway, red = "
                           "problem.  'uses it' = the gateway receives it and routes it nowhere.",
                  foreground=GRAY).pack(fill="x", pady=(4, 2))
        cols = (("id", "CAN ID", 80, False), ("msg", "Message", 190, False), ("type", "Type", 90, False),
                ("from", "From", 170, False), ("via", "Routed by the gateway", 330, False),
                ("to", "To", 300, False), ("note", "Problem / note", 300, True))
        f = ttk.Frame(mf)
        f.pack(fill="both", expand=True)
        tv = ttk.Treeview(f, columns=[c[0] for c in cols], show="tree headings", height=24)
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
        tv.tag_configure("leg", foreground="#444444")
        self.flow_tv = tv

        lf = ttk.LabelFrame(outer, text="Log", padding=4)
        outer.add(lf, weight=1)
        self.log_text = tk.Text(lf, height=6, wrap="word")
        sb = ttk.Scrollbar(lf, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=sb.set)
        self.log_text.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.log_text.tag_configure("error", foreground=RED)
        self.log_text.tag_configure("warning", foreground="#a15c00")

    def log(self, text, tag=None):
        self.log_text.insert("end", text + "\n", tag or ())
        self.log_text.see("end")

    # ------------------------------------------------------------------ file
    def _title(self):
        name = os.path.basename(self.cfg.path) if self.cfg.path else "(not saved)"
        self.win.title(f"{TITLE} - {name}{' *' if self.dirty else ''}")
        self.file_label.configure(text=self.cfg.path or "")

    def changed(self):
        self.dirty = True
        self.refresh()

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
        self.cfg, self.rep, self.dirty = MigrationConfig(), None, False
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
        if not self.cfg.path:
            p = filedialog.asksaveasfilename(parent=self.win, title="Save", defaultextension=".json",
                                             initialfile="ZonalMigration.json",
                                             filetypes=[("Zonal migration", "*.json")])
            if not p:
                return False
            try:
                self.cfg.save(p)
            except (OSError, ValueError) as exc:
                messagebox.showerror(TITLE, str(exc), parent=self.win)
                return False
        else:
            try:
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

    # ------------------------------------------------------------------ inputs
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

    # ------------------------------------------------------------------ analysis
    def refresh(self):
        self._title()
        self.table_var.set(self.cfg.table_path())
        self.gw_var.set(", ".join(self.cfg.gateways))
        if not self.cfg.dbcs:
            self.rep = None
            self.show_inputs()
            self.show_flows()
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
        self.show_inputs()
        self.show_flows()
        self.log(rep.summary())
        for i in rep.infos:
            self.log("[INFO] " + i)
        for p in rep.problems:
            self.log("[PROBLEM] " + p, "error")
        n = sum(1 for f in rep.flows if f.problems)
        if n:
            self.log(f"[PROBLEM] {n} message(s) with a problem: Show 'With a problem'", "error")

    def show_inputs(self):
        tv = self.bus_tv
        tv.delete(*tv.get_children())
        buses = {b.path.lower(): b for b in (self.rep.buses if self.rep else [])}
        for p in self.cfg.dbc_paths():
            b = buses.get(os.path.abspath(p).lower())
            if b is None:
                tv.insert("", "end", values=("?", "", "", "", p), tags=("bad",))
                continue
            col = b.column or ("-" if self.rep.table is None else "? (choose)")
            bad = self.rep.table is not None and not b.column
            tv.insert("", "end", values=(b.name, col + (" *" if b.column_by_user and b.column else ""),
                                         ", ".join(b.gateways), len(b.db.messages), b.path),
                      tags=("bad",) if bad else ())
        rep = self.rep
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
        hay = " ".join([f.id_text, f.message, f.from_text, f.via_text, f.to_text]).lower()
        return all(w in hay for w in text.split())

    def show_flows(self):
        tv = self.flow_tv
        tv.delete(*tv.get_children())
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
            for leg in f.legs():
                to = f"{leg.node or '?'} @ {leg.bus}" + (" (uses it)" if leg.uses else "")
                name = leg.message if leg.message != f.message else ""
                tv.insert(parent, "end", values=("", f"   -> {name}" if name else "", "", "", leg.via or "direct",
                                                 to, ", ".join(leg.signals)), tags=("leg",))
        self.summary.configure(text=f"{shown} of {len(rep.flows)} shown.   " + rep.summary())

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
        try:
            out = report.write_xlsx(self.rep, p, {"Migration file": self.cfg.path or "(not saved)"})
        except (OSError, RuntimeError) as exc:
            self.log("[ERROR] " + _error_lines(exc)[0], "error")
            return
        self.log(f"Excel report: {out}")
        try:
            os.startfile(out)            # type: ignore[attr-defined]  # Windows: open it
        except (AttributeError, OSError):
            pass


def open_migration(master: tk.Misc | None = None, path: str | None = None):
    """Open the window in a Toplevel of *master* or in its own root window."""
    from ...gui.startup import bring_to_front, show_main_window
    if master is None:
        root = tk.Tk()
        init_style(root)
        root.migration = MigrationWindow(root, path)
        show_main_window(root, TITLE, None, "1500x900")
        return root
    top = tk.Toplevel(master)
    top.geometry("1500x900")
    top.migration = MigrationWindow(top, path)
    bring_to_front(top)
    return top


def main(path: str | None = None):
    root = open_migration(None, path)
    root.mainloop()
