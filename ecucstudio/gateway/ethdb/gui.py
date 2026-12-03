"""Window of the ETH database generator.

1 Ethernet: the Ethernet ECUs (IP, MAC, port) and the channel.
2 DBC files: the CAN databases (run through the Vector DBC converter once, in the background).
3 DBC nodes: which DBC node belongs to which Ethernet ECU (several nodes = merged).
4 Messages: per ECU what it sends / receives on Ethernet; switch messages on / off, header ids, the internal list.
"""
from __future__ import annotations

import os
import queue
import threading
import tkinter as tk
import traceback
from tkinter import filedialog, messagebox, simpledialog, ttk

from ...gui.theme import init_style
from ...gui.widgets import FilterEntry, Tooltip
from ..base import SCHEMAS
from .config import EthDbConfig, EthDbNode
from .planner import RX, TX, Source, dbc_ecu, make_plan, nodes_from_dbc, suggest_members
from .writer import generate

TITLE = "ETH Database"
SETTINGS_KEY = "ethdb_network"
NONE = "(none)"


def _settings():
    try:
        from ...settings import Settings
        return Settings()
    except Exception:       # pragma: no cover
        return None


class NodeDialog(tk.Toplevel):
    def __init__(self, master, node: EthDbNode | None):
        super().__init__(master)
        self.title("Ethernet ECU")
        self.transient(master)
        self.result = None
        f = ttk.Frame(self, padding=10)
        f.pack(fill="both")
        self.vars = {}
        for i, (key, label) in enumerate((("name", "Name"), ("ip", "IPv4 address"), ("mac", "MAC address"),
                                          ("port", "UDP port"))):
            ttk.Label(f, text=label + ":").grid(row=i, column=0, sticky="w", pady=2)
            v = tk.StringVar(value="" if node is None else str(getattr(node, key) or ""))
            ttk.Entry(f, textvariable=v, width=28).grid(row=i, column=1, sticky="w", pady=2)
            self.vars[key] = v
        ttk.Label(f, text="The ECU sends and receives on its port (one UDP socket).", foreground="#666666").grid(
            row=4, column=0, columnspan=2, sticky="w", pady=(6, 0))
        bb = ttk.Frame(self, padding=(10, 0, 10, 10))
        bb.pack(fill="x")
        ttk.Button(bb, text="Cancel", command=self.destroy).pack(side="right")
        ttk.Button(bb, text="OK", command=self.ok).pack(side="right", padx=6)
        self.bind("<Return>", lambda e: self.ok())
        self.grab_set()

    def ok(self):
        import re
        name = self.vars["name"].get().strip()
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", name):
            messagebox.showerror(TITLE, "The name must start with a letter and contain letters, digits and _ only.",
                                 parent=self)
            return
        port = self.vars["port"].get().strip()
        if port and not port.isdigit():
            messagebox.showerror(TITLE, "The port must be a number.", parent=self)
            return
        self.result = EthDbNode(name, self.vars["ip"].get().strip(), self.vars["mac"].get().strip(),
                                int(port) if port else None)
        self.destroy()


class EthDbWindow:
    def __init__(self, win, path: str | None = None):
        self.win = win
        self.cfg = EthDbConfig()
        self.src: Source | None = None
        self.plan = None
        self.dirty = False
        self._busy = False
        self._last_errors = None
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
            self.refresh_all()

    # ------------------------------------------------------------------ layout
    def _build(self):
        w = self.win
        tb = ttk.Frame(w, padding=(8, 6))
        tb.pack(fill="x")
        for text, cmd in (("New", self.new), ("Open…", self.open_dialog), ("Save", self.save),
                          ("Save As…", self.save_as)):
            ttk.Button(tb, text=text, command=cmd).pack(side="left", padx=(0, 4))
        self.file_label = ttk.Label(tb, text="", foreground="#555555")
        self.file_label.pack(side="left", padx=12)
        ttk.Button(tb, text="Generate every ECU", command=lambda: self.generate(True)).pack(side="right")
        self.gen_btn = ttk.Button(tb, text="Generate", command=lambda: self.generate(False))
        self.gen_btn.pack(side="right", padx=6)
        pw = ttk.PanedWindow(w, orient="vertical")
        pw.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        self.nb = ttk.Notebook(pw)
        pw.add(self.nb, weight=5)
        logf = ttk.Frame(pw)
        pw.add(logf, weight=1)
        self.log_text = tk.Text(logf, height=7, wrap="word", font=("Consolas", 9))
        sb = ttk.Scrollbar(logf, command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=sb.set)
        self.log_text.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.log_text.tag_configure("error", foreground="#c62828")
        self.log_text.tag_configure("warning", foreground="#a15c00")
        self._tab_ethernet()
        self._tab_dbcs()
        self._tab_members()
        self._tab_messages()

    @staticmethod
    def _tree(parent, columns, widths, height=12):
        f = ttk.Frame(parent)
        tv = ttk.Treeview(f, columns=[c for c, _ in columns], show="headings", height=height)
        for (cid, text), wdt in zip(columns, widths):
            tv.heading(cid, text=text)
            tv.column(cid, width=wdt, stretch=wdt >= 200, anchor="w")
        ys = ttk.Scrollbar(f, orient="vertical", command=tv.yview)
        xs = ttk.Scrollbar(f, orient="horizontal", command=tv.xview)
        tv.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
        tv.grid(row=0, column=0, sticky="nsew")
        ys.grid(row=0, column=1, sticky="ns")
        xs.grid(row=1, column=0, sticky="ew")
        f.rowconfigure(0, weight=1)
        f.columnconfigure(0, weight=1)
        return f, tv

    def _tab_ethernet(self):
        t = ttk.Frame(self.nb, padding=8)
        self.nb.add(t, text="1  Ethernet ECUs")
        g = ttk.LabelFrame(t, text="Network", padding=6)
        g.pack(fill="x")
        self.v = {}
        fields = (("cluster", "Cluster", 18), ("channel", "Channel (empty = VLAN<id>)", 14), ("vlan", "VLAN id", 6),
                  ("netmask", "Netmask", 14))
        for i, (key, label, wd) in enumerate(fields):
            ttk.Label(g, text=label + ":").grid(row=0, column=2 * i, sticky="w", padx=(0 if i == 0 else 10, 2))
            v = tk.StringVar()
            e = ttk.Entry(g, textvariable=v, width=wd)
            e.grid(row=0, column=2 * i + 1, sticky="w")
            e.bind("<FocusOut>", lambda _e: self.read_settings())
            self.v[key] = v
        ttk.Label(g, text="Schema:").grid(row=1, column=0, sticky="w", pady=(6, 0))
        self.v["schema"] = tk.StringVar()
        cb = ttk.Combobox(g, textvariable=self.v["schema"], values=SCHEMAS, width=16, state="readonly")
        cb.grid(row=1, column=1, sticky="w", pady=(6, 0))
        cb.bind("<<ComboboxSelected>>", lambda _e: self.read_settings())
        Tooltip(cb, "DaVinci 5.24 reads up to AUTOSAR_00049, DaVinci 5.31 up to AUTOSAR_00053.")
        self.v["system"] = tk.BooleanVar(value=True)
        ck = ttk.Checkbutton(g, text="Write a SYSTEM (/VehicleProject/System)", variable=self.v["system"],
                             command=self.read_settings)
        ck.grid(row=1, column=2, columnspan=3, sticky="w", padx=10, pady=(6, 0))
        ttk.Label(g, text="Output folder:").grid(row=2, column=0, sticky="w", pady=(6, 0))
        self.v["output_dir"] = tk.StringVar()
        e = ttk.Entry(g, textvariable=self.v["output_dir"], width=60)
        e.grid(row=2, column=1, columnspan=5, sticky="we", pady=(6, 0))
        e.bind("<FocusOut>", lambda _e: self.read_settings())
        ttk.Button(g, text="…", width=3, command=self.browse_output).grid(row=2, column=6, sticky="w", pady=(6, 0))
        ttk.Label(g, text="DBC converter:").grid(row=3, column=0, sticky="w", pady=(6, 0))
        self.v["converter"] = tk.StringVar()
        e = ttk.Entry(g, textvariable=self.v["converter"], width=60)
        e.grid(row=3, column=1, columnspan=5, sticky="we", pady=(6, 0))
        e.bind("<FocusOut>", lambda _e: self.read_settings())
        ttk.Button(g, text="…", width=3, command=self.browse_converter).grid(row=3, column=6, sticky="w",
                                                                            pady=(6, 0))
        self.conv_label = ttk.Label(g, text="", foreground="#666666")
        self.conv_label.grid(row=4, column=1, columnspan=6, sticky="w")
        bar = ttk.Frame(t)
        bar.pack(fill="x", pady=(10, 4))
        ttk.Label(bar, text="Ethernet ECUs", font=("Segoe UI", 9, "bold")).pack(side="left")
        for text, cmd in (("Add…", self.add_node), ("Edit…", self.edit_node), ("Remove", self.remove_node),
                          ("One ECU per DBC ECU", self.nodes_from_dbc)):
            ttk.Button(bar, text=text, command=cmd).pack(side="left", padx=(8, 0))
        f, self.node_tv = self._tree(t, (("name", "ECU"), ("ip", "IPv4"), ("mac", "MAC"), ("port", "Port"),
                                         ("members", "DBC nodes")), (140, 120, 140, 70, 600))
        f.pack(fill="both", expand=True)
        self.node_tv.bind("<Double-1>", lambda e: self.edit_node())

    def _tab_dbcs(self):
        t = ttk.Frame(self.nb, padding=8)
        self.nb.add(t, text="2  DBC files")
        bar = ttk.Frame(t)
        bar.pack(fill="x", pady=(0, 4))
        for text, cmd in (("Add…", self.add_dbc), ("Remove", self.remove_dbc), ("Up", lambda: self.move_dbc(-1)),
                          ("Down", lambda: self.move_dbc(1)), ("Reload", self.load_source)):
            ttk.Button(bar, text=text, command=cmd).pack(side="left", padx=(0, 6))
        ttk.Label(bar, text="The order is the order DaVinci imports them in (a signal name defined twice: the first "
                            "one wins).", foreground="#666666").pack(side="left", padx=8)
        f, self.dbc_tv = self._tree(t, (("file", "File"), ("bus", "Bus"), ("nodes", "Nodes"), ("msgs", "Messages")),
                                    (600, 140, 70, 80))
        f.pack(fill="both", expand=True)

    def _tab_members(self):
        t = ttk.Frame(self.nb, padding=8)
        self.nb.add(t, text="3  DBC nodes → ECU")
        bar = ttk.Frame(t)
        bar.pack(fill="x", pady=(0, 4))
        ttk.Label(bar, text="Selected nodes belong to:").pack(side="left")
        self.assign_var = tk.StringVar()
        self.assign_cb = ttk.Combobox(bar, textvariable=self.assign_var, width=20, state="readonly")
        self.assign_cb.pack(side="left", padx=4)
        ttk.Button(bar, text="Assign", command=self.assign).pack(side="left", padx=4)
        ttk.Button(bar, text="Assign the rest by ECU attribute", command=self.assign_by_attribute).pack(
            side="left", padx=12)
        ttk.Label(bar, text="A node without ECU is not on Ethernet (e.g. the old central gateway).",
                  foreground="#666666").pack(side="left", padx=8)
        f, self.mem_tv = self._tree(t, (("node", "DBC node"), ("buses", "Buses"), ("attr", "ECU attribute"),
                                        ("tx", "Sends"), ("rx", "Receives"), ("ecu", "Ethernet ECU")),
                                    (180, 260, 130, 60, 70, 160))
        f.pack(fill="both", expand=True)
        self.mem_tv.tag_configure("none", foreground="#999999")

    def _tab_messages(self):
        t = ttk.Frame(self.nb, padding=8)
        self.nb.add(t, text="4  Messages")
        bar = ttk.Frame(t)
        bar.pack(fill="x", pady=(0, 4))
        ttk.Label(bar, text="ECU:").pack(side="left")
        self.target_var = tk.StringVar()
        self.target_cb = ttk.Combobox(bar, textvariable=self.target_var, width=20, state="readonly")
        self.target_cb.pack(side="left", padx=4)
        self.target_cb.bind("<<ComboboxSelected>>", lambda e: self.set_target())
        self.filter = FilterEntry(bar, on_change=lambda _t: self.show_messages(), width=24)
        self.filter.pack(side="left", padx=10)
        for text, cmd in (("Switch on", lambda: self.switch(True)), ("Switch off", lambda: self.switch(False)),
                          ("Header id…", self.set_header)):
            ttk.Button(bar, text=text, command=cmd).pack(side="left", padx=(0, 6))
        self.summary = ttk.Label(bar, text="", foreground="#555555")
        self.summary.pack(side="left", padx=10)
        pw = ttk.PanedWindow(t, orient="vertical")
        pw.pack(fill="both", expand=True)
        top = ttk.Frame(pw)
        pw.add(top, weight=4)
        cols = (("on", "On"), ("dir", "Dir"), ("msg", "Message"), ("bus", "Bus"), ("id", "CAN id"), ("len", "Len"),
                ("cycle", "Cycle"), ("sigs", "Signals"), ("peers", "From / to ECU"), ("hid", "Header id"),
                ("note", "Status / note"))
        f, self.msg_tv = self._tree(top, cols, (40, 40, 220, 90, 90, 40, 50, 55, 200, 90, 420), height=18)
        f.pack(fill="both", expand=True)
        self.msg_tv.tag_configure("off", foreground="#888888")
        self.msg_tv.tag_configure("blocked", foreground="#aaaaaa")
        self.msg_tv.tag_configure("error", foreground="#c62828")
        self.msg_tv.bind("<Double-1>", self._toggle_click)
        self.msg_tv.bind("<space>", lambda e: self.toggle_selected())
        bot = ttk.LabelFrame(pw, text="Internal: sender and receiver in this ECU - connect the SWCs in its "
                                      "composition (not on Ethernet)", padding=4)
        pw.add(bot, weight=1)
        f, self.int_tv = self._tree(bot, (("msg", "Message"), ("bus", "Bus"), ("sender", "Sender node"),
                                          ("recv", "Receiver nodes"), ("sigs", "Signals"), ("eth", "Also on ETH")),
                                    (220, 90, 140, 200, 420, 80), height=5)
        f.pack(fill="both", expand=True)

    # ------------------------------------------------------------------ log, busy
    def log(self, text, tag=None):
        self.log_text.insert("end", text + "\n", tag or ())
        self.log_text.see("end")

    def _run(self, label, fn, done):
        if self._busy:
            return
        self._busy = True
        self.win.configure(cursor="watch")
        self.log(label + " …")

        def work():
            try:
                self._q.put((done, fn(), None))
            except Exception as exc:            # shown in the log
                self._q.put((done, None, (exc, traceback.format_exc())))
        threading.Thread(target=work, daemon=True).start()
        self.win.after(100, self._poll)

    def _poll(self):
        try:
            done, result, err = self._q.get_nowait()
        except queue.Empty:
            self.win.after(100, self._poll)
            return
        self._busy = False
        self.win.configure(cursor="")
        if err:
            self.log(f"[ERROR] {err[0]}", "error")
            return
        done(result)

    # ------------------------------------------------------------------ file
    def _title(self):
        name = os.path.basename(self.cfg.path) if self.cfg.path else "(new network)"
        self.win.title(f"{TITLE} - {name}{' *' if self.dirty else ''}")
        self.file_label.configure(text=self.cfg.path or "not saved")

    def changed(self, replan=True):
        self.dirty = True
        self._title()
        if replan:
            self.replan()

    def ask_save(self) -> bool:
        if not self.dirty:
            return True
        r = messagebox.askyesnocancel(TITLE, "Save the changes of the network file?", parent=self.win)
        if r is None:
            return False
        return self.save() if r else True

    def new(self):
        if not self.ask_save():
            return
        self.cfg, self.src, self.plan, self.dirty = EthDbConfig(), None, None, False
        try:
            from .. import nodes as ethnodes
            for n in ethnodes.load():
                self.cfg.nodes.append(EthDbNode(n.name, n.ip, n.mac, n.port))
            if self.cfg.nodes:
                self.log(f"{len(self.cfg.nodes)} Ethernet ECU(s) taken from the Ethernet node table of the settings.")
        except Exception:
            pass
        self.refresh_all()

    def open_dialog(self):
        if not self.ask_save():
            return
        p = filedialog.askopenfilename(parent=self.win, title="Open network file",
                                       filetypes=[("ETH database network", "*.json"), ("All files", "*.*")])
        if p:
            self.open_file(p)

    def open_file(self, path):
        try:
            self.cfg = EthDbConfig.load(path)
        except (OSError, ValueError) as exc:
            messagebox.showerror(TITLE, str(exc), parent=self.win)
            return
        self.src, self.plan, self.dirty = None, None, False
        self._remember()
        self.refresh_all()
        if self.cfg.dbcs:
            self.load_source()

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
            return self.save_as()
        self.read_settings(replan=False)
        try:
            self.cfg.save()
        except (OSError, ValueError) as exc:
            messagebox.showerror(TITLE, str(exc), parent=self.win)
            return False
        self.dirty = False
        self._title()
        self._remember()
        return True

    def save_as(self) -> bool:
        p = filedialog.asksaveasfilename(parent=self.win, title="Save network file", defaultextension=".json",
                                         filetypes=[("ETH database network", "*.json")])
        if not p:
            return False
        old = self.cfg.dbc_paths()
        self.cfg.path = os.path.abspath(p)
        self.cfg.dbcs = old         # absolute; written relative to the new folder
        return self.save()

    def close(self):
        if self.ask_save():
            self.win.destroy()

    # ------------------------------------------------------------------ settings tab
    def read_settings(self, replan=True):
        c = self.cfg
        vlan = self.v["vlan"].get().strip()
        new = dict(cluster=self.v["cluster"].get().strip() or "EthernetCluster",
                   channel=self.v["channel"].get().strip(),
                   vlan=int(vlan) if vlan.isdigit() else None, netmask=self.v["netmask"].get().strip(),
                   schema=self.v["schema"].get() or c.schema, system=bool(self.v["system"].get()),
                   output_dir=self.v["output_dir"].get().strip(), converter=self.v["converter"].get().strip())
        if any(getattr(c, k) != v for k, v in new.items()):
            for k, v in new.items():
                setattr(c, k, v)
            self.changed(replan)
        self._converter_label()

    def _converter_label(self):
        from .vlc import find
        exe = find(self.cfg.converter)
        self.conv_label.configure(text=("found: " + exe) if exe else
                                  "not found: set the path of LegacyDb2SystemDescrConverter.exe "
                                  "(<SIP>/Core/Misc/LegacyDb2SystemDescrConverter/Application)")

    def browse_output(self):
        d = filedialog.askdirectory(parent=self.win, title="Output folder")
        if d:
            self.v["output_dir"].set(d)
            self.read_settings()

    def browse_converter(self):
        p = filedialog.askopenfilename(parent=self.win, title="LegacyDb2SystemDescrConverter.exe",
                                       filetypes=[("Converter", "LegacyDb2SystemDescrConverter.exe"),
                                                  ("Programs", "*.exe")])
        if p:
            self.v["converter"].set(p)
            self.read_settings()

    # ------------------------------------------------------------------ nodes
    def _selected_node(self):
        sel = self.node_tv.selection()
        return self.cfg.node(sel[0]) if sel else None

    def add_node(self):
        d = NodeDialog(self.win, None)
        self.win.wait_window(d)
        if d.result:
            if self.cfg.node(d.result.name):
                messagebox.showerror(TITLE, f"There is already an ECU {d.result.name}.", parent=self.win)
                return
            self.cfg.nodes.append(d.result)
            self.changed()
            self.refresh_all()

    def edit_node(self):
        node = self._selected_node()
        if node is None:
            return
        d = NodeDialog(self.win, node)
        self.win.wait_window(d)
        r = d.result
        if not r:
            return
        if r.name != node.name:
            if self.cfg.node(r.name):
                messagebox.showerror(TITLE, f"There is already an ECU {r.name}.", parent=self.win)
                return
            for k, v in list(self.cfg.members.items()):
                if v == node.name:
                    self.cfg.members[k] = r.name
            self.cfg.disabled = [x.replace(f"@{node.name}", f"@{r.name}") if x.endswith(f"@{node.name}") else x
                                 for x in self.cfg.disabled]
            if self.cfg.target == node.name:
                self.cfg.target = r.name
        node.name, node.ip, node.mac, node.port = r.name, r.ip, r.mac, r.port
        self.changed()
        self.refresh_all()

    def remove_node(self):
        node = self._selected_node()
        if node is None:
            return
        if not messagebox.askyesno(TITLE, f"Remove the Ethernet ECU {node.name}? Its DBC nodes get no ECU.",
                                   parent=self.win):
            return
        self.cfg.nodes.remove(node)
        self.cfg.members = {k: v for k, v in self.cfg.members.items() if v != node.name}
        if self.cfg.target == node.name:
            self.cfg.target = ""
        self.changed()
        self.refresh_all()

    def nodes_from_dbc(self):
        if self.src is None:
            messagebox.showinfo(TITLE, "Add the DBC files first (step 2).", parent=self.win)
            return
        ecus = sorted({dbc_ecu(self.src, n) for n in self.src.nodes} - {n.name for n in self.cfg.nodes})
        if not ecus:
            messagebox.showinfo(TITLE, "Every ECU of the DBC files has an Ethernet ECU.", parent=self.win)
            return
        skip = simpledialog.askstring(TITLE, "One Ethernet ECU is added for every ECU of the DBC files (node "
                                      "attribute \"ECU\", else the node):\n" + ", ".join(ecus) +
                                      "\n\nLeave out (comma separated, e.g. the old central gateway):",
                                      parent=self.win)
        if skip is None:
            return
        added = nodes_from_dbc(self.cfg, self.src, {s.strip() for s in skip.split(",") if s.strip()})
        n = suggest_members(self.cfg, self.src)
        self.log(f"{len(added)} Ethernet ECU(s) added, {n} DBC node(s) assigned. Check IP addresses and ports.")
        self.changed()
        self.refresh_all()

    # ------------------------------------------------------------------ DBC files
    def add_dbc(self):
        ps = filedialog.askopenfilenames(parent=self.win, title="DBC files",
                                         filetypes=[("DBC", "*.dbc"), ("All files", "*.*")])
        if not ps:
            return
        have = {os.path.normcase(p) for p in self.cfg.dbc_paths()}
        self.cfg.dbcs = self.cfg.dbc_paths() + [os.path.abspath(p) for p in ps if os.path.normcase(
            os.path.abspath(p)) not in have]
        self.changed(replan=False)
        self.load_source()

    def remove_dbc(self):
        sel = self.dbc_tv.selection()
        if not sel:
            return
        paths = self.cfg.dbc_paths()
        drop = {int(i) for i in sel}
        self.cfg.dbcs = [p for i, p in enumerate(paths) if i not in drop]
        self.changed(replan=False)
        self.load_source()

    def move_dbc(self, step):
        sel = self.dbc_tv.selection()
        if len(sel) != 1:
            return
        i = int(sel[0])
        paths = self.cfg.dbc_paths()
        j = i + step
        if not 0 <= j < len(paths):
            return
        paths[i], paths[j] = paths[j], paths[i]
        self.cfg.dbcs = paths
        self.changed(replan=False)
        self.load_source(select=str(j))

    def load_source(self, select=None):
        if not self.cfg.dbcs:
            self.src = None
            self.refresh_all()
            return
        cfg = self.cfg

        def work():
            return Source(cfg, log=lambda t: None)

        def done(src):
            self.src = src
            for n in src.notes[:200]:
                self.log("  converter: " + n, "error" if n.startswith("[error]") else "warning")
            if len(src.notes) > 200:
                self.log(f"  converter: … {len(src.notes) - 200} more", "warning")
            self.log(f"{len(src.dbs)} DBC file(s), {len(src.nodes)} nodes, {len(src.messages)} messages loaded.")
            if not self.cfg.members and self.cfg.nodes:
                n = suggest_members(self.cfg, src)
                if n:
                    self.log(f"{n} DBC node(s) assigned to the Ethernet ECU of their name / ECU attribute.")
                    self.changed(replan=False)
            self.refresh_all()
            if select is not None:
                self.dbc_tv.selection_set(select)
        self._run("Reading the DBC files (Vector DBC converter)", work, done)

    # ------------------------------------------------------------------ members
    def assign(self):
        ecu = self.assign_var.get()
        sel = self.mem_tv.selection()
        if not sel or not ecu:
            return
        for node in sel:
            if ecu == NONE:
                self.cfg.members.pop(node, None)
            else:
                self.cfg.members[node] = ecu
        self.changed()
        self.refresh_all()

    def assign_by_attribute(self):
        if self.src is None:
            return
        n = suggest_members(self.cfg, self.src)
        self.log(f"{n} DBC node(s) assigned.")
        if n:
            self.changed()
            self.refresh_all()

    # ------------------------------------------------------------------ messages
    def set_target(self):
        self.cfg.target = self.target_var.get()
        self.dirty = True
        self._title()
        self.replan()

    def replan(self):
        self.plan = None
        if self.src is not None and self.cfg.target:
            try:
                self.plan = make_plan(self.cfg, self.src, self.cfg.target)
            except Exception as exc:        # shown in the log
                self.log(f"[ERROR] {exc}", "error")
        errors = (self.plan.target, tuple(self.plan.errors)) if self.plan is not None else None
        if errors and errors[1] and errors != self._last_errors:
            for e in errors[1]:
                self.log(f"[ERROR] {errors[0]}: {e}", "error")
        self._last_errors = errors
        self.show_messages()

    def _rows_selected(self):
        if self.plan is None:
            return []
        by = {r.name: r for r in self.plan.rows}
        return [by[i] for i in self.msg_tv.selection() if i in by]

    def switch(self, on: bool, rows=None):
        rows = rows if rows is not None else self._rows_selected()
        rows = [r for r in rows if not r.blocked]
        if not rows:
            return
        for r in rows:
            self.cfg.set_enabled(r.key, on)
            if on and r.direction == TX:
                for x in [k for k in self.cfg.disabled if k.startswith(r.name + "@")]:
                    self.cfg.set_enabled(x, True)
            if on and r.direction == RX:
                self.cfg.set_enabled(r.name, True)
        sel = self.msg_tv.selection()
        self.changed()
        try:
            self.msg_tv.selection_set([s for s in sel if self.msg_tv.exists(s)])
        except tk.TclError:
            pass

    def toggle_selected(self):
        rows = self._rows_selected()
        if rows:
            self.switch(not rows[0].enabled, rows)

    def _toggle_click(self, event):
        item = self.msg_tv.identify_row(event.y)
        if item and self.plan is not None:
            r = next((x for x in self.plan.rows if x.name == item), None)
            if r is not None:
                self.switch(not r.enabled, [r])

    def set_header(self):
        rows = self._rows_selected()
        if len(rows) != 1:
            messagebox.showinfo(TITLE, "Select one message.", parent=self.win)
            return
        r = rows[0]
        cur = self.cfg.header_ids.get(r.name)
        text = simpledialog.askstring(
            TITLE, f"Header id of {r.name} (CAN id {r.id_text}); empty = the CAN id.\nThe sending and the receiving "
                   f"ECUs use the same value (generate both).", initialvalue="" if cur is None else f"0x{cur:X}",
            parent=self.win)
        if text is None:
            return
        text = text.strip()
        if not text:
            self.cfg.header_ids.pop(r.name, None)
        else:
            try:
                v = int(text, 0)
            except ValueError:
                messagebox.showerror(TITLE, "Not a number.", parent=self.win)
                return
            if not 0 <= v <= 0xFFFFFFFF:
                messagebox.showerror(TITLE, "The header id has 32 bits.", parent=self.win)
                return
            self.cfg.header_ids[r.name] = v
        self.changed()

    # ------------------------------------------------------------------ refresh
    def refresh_all(self):
        c = self.cfg
        self._title()
        for key in ("cluster", "channel", "netmask", "output_dir", "converter"):
            self.v[key].set(getattr(c, key) or "")
        self.v["vlan"].set("" if c.vlan is None else str(c.vlan))
        self.v["schema"].set(c.schema)
        self.v["system"].set(c.system)
        self._converter_label()
        # nodes
        self.node_tv.delete(*self.node_tv.get_children())
        for n in c.nodes:
            self.node_tv.insert("", "end", iid=n.name, values=(n.name, n.ip, n.mac, n.port or "",
                                                               ", ".join(c.members_of(n.name))))
        ecus = [n.name for n in c.nodes]
        self.assign_cb.configure(values=ecus + [NONE])
        self.target_cb.configure(values=[e for e in ecus if c.members_of(e)] or ecus)
        if c.target not in ecus:
            c.target = next((e for e in ecus if c.members_of(e)), "")
        self.target_var.set(c.target)
        # DBC files
        self.dbc_tv.delete(*self.dbc_tv.get_children())
        dbs = {os.path.normcase(db.path): db for db in self.src.dbs} if self.src else {}
        for i, p in enumerate(c.dbc_paths()):
            db = dbs.get(os.path.normcase(p))
            self.dbc_tv.insert("", "end", iid=str(i), values=(p, db.name if db else "", len(db.nodes) if db else "",
                                                             len(db.messages) if db else ""))
        # members
        self.mem_tv.delete(*self.mem_tv.get_children())
        if self.src is not None:
            info = self.src.node_info()
            for node in self.src.nodes:
                i = info[node]
                ecu = c.members.get(node, "")
                self.mem_tv.insert("", "end", iid=node, values=(node, ", ".join(i["buses"]), dbc_ecu(self.src, node),
                                                                i["tx"], i["rx"], ecu or NONE),
                                   tags=() if ecu else ("none",))
        self.replan()

    def show_messages(self):
        tv = self.msg_tv
        tv.delete(*tv.get_children())
        self.int_tv.delete(*self.int_tv.get_children())
        p = self.plan
        if p is None:
            self.summary.configure(text="Load the DBC files and choose the ECU." if self.src is None else "")
            return
        flt = self.filter.get_text().strip().lower()
        for r in p.rows:
            m = r.message
            if flt and flt not in (r.name + " " + r.bus + " " + m.id_text + " " + " ".join(r.peers)).lower():
                continue
            note = r.clash or (r.reason if not r.enabled else "") or ""
            note = "; ".join(x for x in [note] + r.notes if x)
            on = "–" if r.blocked else ("☑" if r.enabled else "☐")
            tag = "blocked" if r.blocked else "error" if r.clash else "" if r.enabled else "off"
            hid = "" if r.blocked else r.header_text + (" *" if r.name in self.cfg.header_ids else "")
            tv.insert("", "end", iid=r.name, values=(on, r.direction, r.name, r.bus, m.id_text, m.length,
                                                     m.cycle_ms or "", len(m.signals), ", ".join(r.peers), hid, note),
                      tags=(tag,) if tag else ())
        for i in p.internal:
            self.int_tv.insert("", "end", values=(i.name, i.bus, i.sender, ", ".join(i.receivers),
                                                  ", ".join(i.signals), "yes" if i.on_ethernet else "no"))
        on = [r for r in p.rows if r.enabled and not r.blocked]
        txt = (f"{p.target}: {sum(r.direction == RX for r in on)} RX + {sum(r.direction == TX for r in on)} TX on "
               f"Ethernet, {sum(not r.enabled and not r.blocked for r in p.rows)} off, "
               f"{sum(bool(r.blocked) for r in p.rows)} not possible, {len(p.internal)} internal")
        if p.errors:
            txt += f"  -  {len(p.errors)} error(s), see the log"
        self.summary.configure(text=txt, foreground="#c62828" if p.errors else "#555555")

    # ------------------------------------------------------------------ generate
    def generate(self, every: bool):
        if self.src is None:
            messagebox.showinfo(TITLE, "Load the DBC files first.", parent=self.win)
            return
        if not self.save():
            return
        targets = [n.name for n in self.cfg.nodes if self.cfg.members_of(n.name)] if every else [self.cfg.target]
        targets = [t for t in targets if t]
        if not targets:
            return
        cfg, src = self.cfg, self.src

        def work():
            out = []
            for t in targets:
                plan = make_plan(cfg, src, t)
                if not plan.ok:
                    out.append((t, None, plan.errors))
                    continue
                out.append((t, generate(plan, src), []))
            return out

        def done(results):
            for t, res, errors in results:
                if res is None:
                    self.log(f"[ERROR] {t}: " + " | ".join(errors), "error")
                    continue
                self.log(f"{t}: {res.output}  ({len(res.rows)} PDUs on Ethernet; lists: "
                         + ", ".join(os.path.basename(f) for f in res.files) + ")")
                for w in res.warnings:
                    self.log(f"  [WARNING] {w}", "warning")
            self.log("Import the file of an ECU into its DaVinci project (Input Files, category: communication "
                     "system extract, ECU instance = the ECU name) instead of the DBC files.")
        self._run(f"Generating {', '.join(targets)}", work, done)


def open_ethdb(master: tk.Misc | None = None, path: str | None = None):
    """Open the window in a Toplevel of *master* or in its own root window."""
    from ...gui.startup import bring_to_front, show_main_window
    if master is None:
        root = tk.Tk()
        init_style(root)
        root.ethdb = EthDbWindow(root, path)
        show_main_window(root, TITLE, None, "1400x880")
        return root
    top = tk.Toplevel(master)
    top.geometry("1400x880")
    top.ethdb = EthDbWindow(top, path)
    bring_to_front(top)
    return top


def main(path: str | None = None):
    root = open_ethdb(None, path)
    root.mainloop()


__all__ = ["EthDbWindow", "open_ethdb", "main"]
