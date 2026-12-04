"""Zonal migration, step 1: message flow of the old network (DBC files + routing table of the old gateway)."""
import json
import os
import shutil
import tempfile
import unittest

try:
    import cantools  # noqa: F401
    HAVE_CANTOOLS = True
except ImportError:         # pragma: no cover
    HAVE_CANTOOLS = False
try:
    import openpyxl
    HAVE_OPENPYXL = True
except ImportError:         # pragma: no cover
    HAVE_OPENPYXL = False

from ecucstudio.gateway.migration import asis, tobe
from ecucstudio.gateway.migration.config import EthNode, MigrationConfig

FIX = os.path.join(os.path.dirname(__file__), "fixtures", "migration")
DBCS = [os.path.join(FIX, f) for f in ("power.dbc", "chassis.dbc", "info.dbc", "body.dbc")]
TABLE = os.path.join(FIX, "routing.csv")
COLUMNS = {"PowerCAN": "PwrCAN"}    # the DBC bus name differs from the routing table column


def flows(rep):
    return {(f.origin_bus, f.message): f for f in rep.flows}


def legs(f):
    return sorted((leg.node, leg.bus) for leg in f.legs())


@unittest.skipUnless(HAVE_CANTOOLS, "cantools is not installed")
class FlowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rep = asis.analyze(DBCS, TABLE, None, COLUMNS)
        cls.f = flows(cls.rep)

    def test_inputs(self):
        """Gateway node guessed from the table, columns found by name (case and _ ignored) or chosen, LIN column
        without DBC file only reported."""
        rep = self.rep
        self.assertEqual((rep.gateways, rep.gateways_guessed), (["CGW"], True))
        self.assertEqual({b.name: b.column for b in rep.buses},
                         {"PowerCAN": "PwrCAN", "Chassis_CAN": "ChassisCAN", "InfoCAN": "InfoCAN",
                          "BodyCAN": "BodyCAN"})
        self.assertTrue(any("LIN network BodyLIN1" in i for i in rep.infos), rep.infos)
        self.assertFalse(any("PwrCAN" in p for p in rep.problems), rep.problems)

    def test_message_routing(self):
        """A message routed to two buses: one flow from its transmitter, one hop per bus, receivers on each bus; the
        gateway copies are no flows of their own."""
        f = self.f[("PowerCAN", "BattState")]
        self.assertEqual(f.origin_nodes, ["Battery"])
        self.assertEqual([h.text for h in f.hops], ["CGW: PowerCAN -> BodyCAN", "CGW: PowerCAN -> InfoCAN"])
        self.assertEqual(legs(f), [("DoorCtl", "BodyCAN"), ("Inverter", "PowerCAN"), ("Radio", "InfoCAN")])
        self.assertNotIn(("BodyCAN", "BattState"), self.f)
        self.assertNotIn(("InfoCAN", "BattState"), self.f)

    def test_chain(self):
        """Routed to InfoCAN, then from InfoCAN on to BodyCAN: the second hop continues the first."""
        f = self.f[("Chassis_CAN", "SteerAngle")]
        leg = next(x for x in f.legs() if x.node == "LampCtl")
        self.assertEqual(leg.via, "CGW: Chassis_CAN -> InfoCAN ; CGW: InfoCAN -> BodyCAN")
        self.assertEqual(legs(f), [("Brake", "Chassis_CAN"), ("LampCtl", "BodyCAN"), ("Telematics", "InfoCAN")])

    def test_signal_routing(self):
        """Signals into a gateway message with another name: receivers of those signals only; the signals no row
        covers are the gateway's own (a flow of the gateway)."""
        f = self.f[("Chassis_CAN", "BrakeInfo")]
        self.assertEqual(f.hops[0].text, "CGW: Chassis_CAN -> PowerCAN as PwrToGw (signal BrakePressed)")
        self.assertEqual(legs(f), [("Battery", "PowerCAN"), ("Steering", "Chassis_CAN")])
        own = self.f[("PowerCAN", "PwrToGw")]
        self.assertTrue(own.own)
        self.assertEqual((own.own_signals, legs(own)), (["GwCounter"], [("Inverter", "PowerCAN")]))
        f = self.f[("BodyCAN", "DoorState")]
        self.assertEqual(f.hops[0].signals, ["DoorOpen", "DoorLocked"])
        self.assertEqual(f.hops[0].rows, ["row 6 #5", "row 7 #6"])
        self.assertNotIn(("InfoCAN", "GwBodyInfo"), self.f)       # every signal routed: no own part

    def test_lin_source(self):
        f = self.f[("BodyLIN1", "LinSwitch")]
        self.assertEqual((f.origin_kind, f.origin_nodes, f.id_text), (asis.LIN, [], "0x021"))
        self.assertEqual(legs(f), [("DoorCtl", "BodyCAN")])

    def test_gateway_own_and_uses(self):
        self.assertTrue(self.f[("BodyCAN", "GwOwnBody")].own)
        diag = self.f[("PowerCAN", "Diag_Inverter_Req")]
        self.assertEqual((diag.own, diag.kind), (True, asis.DIAG))
        self.assertEqual(self.f[("PowerCAN", "NM_Battery")].kind, asis.NM)
        f = self.f[("PowerCAN", "PwrMode")]      # only the gateway receives it, routed nowhere: it uses it
        self.assertEqual([(x.node, x.uses) for x in f.legs()], [("CGW", True)])
        f = self.f[("BodyCAN", "DoorToLamp")]
        self.assertEqual((f.routed, legs(f)), (False, [("LampCtl", "BodyCAN")]))

    def test_missing_row(self):
        """The gateway sends a message without a table row, another node sends the same CAN id on another bus:
        taken as routed, with a problem."""
        f = self.f[("InfoCAN", "LampReq")]
        self.assertEqual((f.hops[0].kind, f.hops[0].dst_msg), (asis.SAME_ID, "LampCmd"))
        self.assertEqual(legs(f), [("LampCtl", "BodyCAN")])
        self.assertTrue(any("no row" in p for p in f.problems), f.problems)
        self.assertNotIn(("BodyCAN", "LampCmd"), self.f)

    def test_row_problems(self):
        self.assertTrue(any("GhostMsg is not in the DBC file of bus Chassis_CAN" in p for p in self.rep.problems))
        f = self.f[("Chassis_CAN", "GhostMsg")]
        self.assertEqual(f.problems, ["source not found in the DBC files"])

    def test_columns_and_gateway(self):
        """Without the chosen column the bus has none (problem); a gateway given by hand is used as it is."""
        rep = asis.analyze(DBCS, TABLE, None, {})
        self.assertTrue(any(p.startswith("bus PowerCAN: no network column") for p in rep.problems), rep.problems)
        self.assertTrue(any(p.startswith("network PwrCAN: no DBC file") for p in rep.problems), rep.problems)
        rep = asis.analyze(DBCS, TABLE, ["Nobody"], COLUMNS)
        self.assertTrue(any("Nobody is in none of the DBC files" in p for p in rep.problems), rep.problems)
        rep = asis.analyze(DBCS, "", None, None)      # no table: the node found in every DBC file
        self.assertEqual(rep.gateways, ["CGW"])
        f = flows(rep)[("PowerCAN", "BattState")]   # without a table: routed by the same CAN id (problem)
        self.assertEqual(legs(f), [("DoorCtl", "BodyCAN"), ("Inverter", "PowerCAN"), ("Radio", "InfoCAN")])
        self.assertEqual({h.kind for h in f.hops}, {asis.SAME_ID})
        self.assertTrue(f.problems)

    def test_duplicate_bus(self):
        tmp = tempfile.mkdtemp()
        try:
            dup = os.path.join(tmp, "copy.dbc")
            shutil.copy(DBCS[0], dup)
            rep = asis.analyze(DBCS + [dup], TABLE, None, COLUMNS)
            self.assertTrue(any("are both the bus PowerCAN" in p for p in rep.problems), rep.problems)
            self.assertEqual(len(rep.buses), 4)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_tables(self):
        rows = asis.flow_rows(self.rep)
        self.assertEqual(len(rows), len(self.rep.flows))
        paths = asis.path_rows(self.rep)
        lamp = [r for r in paths if r[1] == "SteerAngle" and r[6] == "LampCtl"]
        self.assertEqual(lamp[0][10], "message")
        self.assertIn("15 messages", self.rep.summary())


_DBC_HEAD = 'VERSION ""\n\nNS_ :\n\tBA_DEF_\n\tBA_\n\nBS_:\n\n'
_DBC_TAIL = '\nBA_DEF_  "DBName" STRING ;\nBA_DEF_DEF_  "DBName" "";\nBA_ "DBName" "{}";\n'


def _dbc(path, bus, nodes, msgs):
    """msgs: (id, name, sender, receiver)."""
    body = "BU_: " + " ".join(nodes) + "\n\n" + "".join(
        f'BO_ {i} {n}: 8 {s}\n SG_ {n}_Sig : 0|8@1+ (1,0) [0|0] "" {r}\n\n' for i, n, s, r in msgs)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(_DBC_HEAD + body + _DBC_TAIL.format(bus))
    return path


@unittest.skipUnless(HAVE_CANTOOLS, "cantools is not installed")
class DiagBusTest(unittest.TestCase):
    """A diagnostic bus the routing table never routes to, its gateway node named differently (as often: one gateway
    node name per DBC file)."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        a = _dbc(os.path.join(cls.tmp, "a.dbc"), "BusA", ["Ecu1", "Ecu2", "GW_A", "Tester"], [
            (0x100, "Ecu1Status", "Ecu1", "Ecu2"), (0x200, "GwInfo", "GW_A", "Ecu1"),
            (0x6A0, "Ecu1_DiagReq", "GW_A", "Ecu1"), (0x6A8, "Ecu1_DiagResp", "Ecu1", "GW_A"),
            (0x6A9, "Ecu2_DiagResp", "Ecu2", "GW_A"), (0x500, "NM_Ecu1", "Ecu1", "Ecu2")])
        d = _dbc(os.path.join(cls.tmp, "d.dbc"), "DiagBus", ["Tester", "GW_D"], [
            (0x6A0, "Ecu1_DiagReq", "Tester", "GW_D"), (0x6A8, "Ecu1_DiagResp", "GW_D", "Tester"),
            (0x6A9, "Ecu2_DiagResp", "GW_D", "Tester"), (0x500, "NM_GwD", "GW_D", "Tester"),
            (0x100, "GwOwnStatus", "GW_D", "Tester")])
        table = os.path.join(cls.tmp, "routing.csv")
        with open(table, "w", encoding="utf-8") as fh:
            fh.write(";Signal name;Src Message/PDU name;Src Protocol (CAN/Ethernet/LIN);Receive CAN Container PduID"
                     "(Hex)/ ETH Pdu ID (Hex);Routing Type (Signal = 1, Message = 0);HW-Accelerator (LLCE/PFE) "
                     "(Yes = 1, No = 0);Lin1;BusA;DiagBus;Dest Signal name;Dest Message/PDU name;Dest Protocol "
                     "(CAN/Ethernet/LIN);Transmit CAN Container PduID(Hex)/ ETH Pdu ID (Hex)\n"
                     "1;SwPos;LinSwitch;LIN;0x21;1;0;S;D;;SwPos;GwInfo;CAN_HS;0x200\n"
                     "2;;Ecu1Status;CAN_HS;0x100;0;0;D;S;;;Ecu1Status;LIN;0x10\n")
        cls.rep = asis.analyze([a, d], table)
        cls.f = flows(cls.rep)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_gateway_guessed(self):
        """The node that sends copies of other nodes' messages there is the gateway of the diagnostic bus."""
        self.assertEqual(self.rep.gateways, ["GW_A", "GW_D"])
        self.assertEqual(self.rep.bus("DiagBus").gateways, ["GW_D"])

    def test_diag_routing_is_no_problem(self):
        """Diagnostic messages routed by the same CAN id without a table row: a note, not a problem."""
        f = self.f[("DiagBus", "Ecu1_DiagReq")]
        self.assertEqual((f.origin_nodes, legs(f)), (["Tester"], [("Ecu1", "BusA")]))
        self.assertEqual(f.problems, [])
        self.assertIn("Diag: routed to BusA without a routing table row (same CAN id)", f.notes)
        f = self.f[("BusA", "Ecu1_DiagResp")]
        self.assertEqual((legs(f), f.problems), ([("Tester", "DiagBus")], []))
        self.assertNotIn(("DiagBus", "Ecu1_DiagResp"), self.f)

    def test_same_id_other_message(self):
        """A CAN id is unique per bus only: the gateway's message with the id of another message on another bus, but
        another name and other signals, is the gateway's own (no copy, no problem)."""
        f = self.f[("DiagBus", "GwOwnStatus")]
        self.assertEqual((f.own, f.hops, f.problems), (True, [], []))
        self.assertEqual([h.text for h in self.f[("BusA", "Ecu1Status")].hops], ["GW_A: BusA -> Lin1"])

    def test_no_place_on_one_bus(self):
        """A node on two old buses, one of them removed from the new network: its place text starts with the
        problem, so the row is red."""
        cfg = MigrationConfig(ethernet=[EthNode("Hpc", "hpc"), EthNode("Zone")])
        olds = tobe.old_bus_names(self.rep)
        cfg.materialize(olds)
        for b in cfg.can_buses:
            b.ecu = "Zone"
        cfg.remove_bus("DiagBus", olds)
        row = next(r for r in tobe.node_rows(cfg, self.rep) if r[0] == "Tester")
        self.assertEqual(row[4], "? (no new bus is made from DiagBus) / BusA (Zone)")

    def test_nm_never_routed(self):
        """An NM message of the gateway with the CAN id of another node's NM message is the gateway's own."""
        f = self.f[("DiagBus", "NM_GwD")]
        self.assertEqual((f.own, f.hops, f.problems), (True, [], []))
        self.assertEqual(self.f[("BusA", "NM_Ecu1")].hops, [])


@unittest.skipUnless(HAVE_CANTOOLS, "cantools is not installed")
class ConfigTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_round_trip(self):
        cfg = MigrationConfig(dbcs=list(DBCS), table=TABLE, gateways=["CGW"], columns=dict(COLUMNS))
        p = os.path.join(self.tmp, "mig.json")
        cfg.save(p)
        with open(p, encoding="utf-8") as fh:
            d = json.load(fh)
        self.assertEqual((d["kind"], d["gateways"], d["columns"]), ("ecucstudio-migration", ["CGW"], COLUMNS))
        back = MigrationConfig.load(p)
        self.assertEqual([os.path.normcase(x) for x in back.dbc_paths()], [os.path.normcase(x) for x in DBCS])
        self.assertEqual(os.path.normcase(back.table_path()), os.path.normcase(TABLE))
        self.assertEqual(len(back.analyze().flows), 15)
        with open(p, "w", encoding="utf-8") as fh:
            json.dump({"kind": "something-else"}, fh)
        with self.assertRaises(ValueError):
            MigrationConfig.load(p)

    @unittest.skipUnless(HAVE_OPENPYXL, "openpyxl is not installed")
    def test_excel_and_cli(self):
        from ecucstudio.gateway.cli import main
        out = os.path.join(self.tmp, "flow.xlsx")
        self.assertEqual(main(["migrate", "flow", *DBCS, "-t", TABLE, "--column", "PowerCAN=PwrCAN", "-o", out,
                               "--save", os.path.join(self.tmp, "m.json")]), 0)
        wb = openpyxl.load_workbook(out, read_only=True)
        self.assertEqual(wb.sheetnames, ["Summary", "Message flow", "Paths", "Problems", "Buses", "Table networks"])
        rows = list(wb["Message flow"].iter_rows(values_only=True))
        self.assertEqual(rows[0], asis.FLOW_COLUMNS)
        self.assertEqual(len(rows), 16)
        self.assertTrue(any(r[1] == "LampReq" and "no row" in (r[10] or "") for r in rows))
        wb.close()
        self.assertEqual(MigrationConfig.load(os.path.join(self.tmp, "m.json")).columns, COLUMNS)


def zonal_config(**places):
    """The synthetic old network as a zonal network: Central (HPC), ZoneA (power + chassis buses), ZoneB (body bus
    and a new bus ZoneB_Extra, CAN FD); InfoCAN is dissolved: Radio merged into Central, Telematics on ZoneB_Extra;
    DoorCtl merged into ZoneB, Inverter ignored."""
    cfg = MigrationConfig(dbcs=list(DBCS), table=TABLE, columns=dict(COLUMNS),
                          ethernet=[EthNode("Central", "hpc"), EthNode("ZoneA"), EthNode("ZoneB")])
    rep = cfg.analyze()
    olds = tobe.old_bus_names(rep)
    cfg.materialize(olds)
    owner = {"PowerCAN": "ZoneA", "Chassis_CAN": "ZoneA", "BodyCAN": "ZoneB", "InfoCAN": "ZoneB"}
    for b in cfg.can_buses:
        b.ecu = owner[b.name]
    cfg.remove_bus("InfoCAN", olds)
    cfg.add_bus("ZoneB_Extra", "ZoneB", "", olds)
    cfg.bus("ZoneB_Extra", olds).fd = True
    p = {"DoorCtl": "merge:ZoneB", "Radio": "merge:Central", "Telematics": "bus:ZoneB_Extra", "Inverter": "ignore"}
    p.update(places)
    for n, v in p.items():
        cfg.set_place([n], v)
    return cfg, rep


@unittest.skipUnless(HAVE_CANTOOLS, "cantools is not installed")
class ZonalTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg, cls.rep = zonal_config()
        cls.plan = tobe.plan(cls.cfg, cls.rep)

    def leg(self, msg, node, plan=None):
        return next(x for x in (plan or self.plan).legs if x.flow.message == msg and x.leg.node == node)

    def steps(self, x):
        return [(s.ecu, s.action, s.message) for s in x.steps]

    def test_places(self):
        rows = {r[0]: r for r in tobe.node_rows(self.cfg, self.rep)}
        self.assertEqual(rows["CGW"][4], "in Central  (old gateway)")     # the old gateway goes into the HPC
        self.assertEqual(rows["Battery"][4:7], ("PowerCAN (ZoneA)", "ZoneA", False))
        self.assertEqual(rows["Telematics"][4:7], ("ZoneB_Extra (ZoneB)", "ZoneB", True))
        self.assertEqual(rows["Inverter"][4], "ignored")

    def test_cases(self):
        x = self.leg("DoorState", "LampCtl")        # merged into ZoneB -> CAN of ZoneB
        self.assertEqual((x.case, x.text), (tobe.COM_CAN, "ZoneB: Com TX on BodyCAN"))
        x = self.leg("DoorState", "Telematics")     # the old gateway built GwBodyInfo: ZoneB sends it itself
        self.assertEqual((x.case, x.text), (tobe.COM_CAN, "ZoneB: Com TX on ZoneB_Extra as GwBodyInfo"))
        x = self.leg("DoorState", "Radio")          # merged -> merged in another Ethernet node
        self.assertEqual(self.steps(x), [("ZoneB", tobe.A_TX_ETH, "DoorState"),
                                         ("Central", tobe.A_RX_ETH, "DoorState")])
        x = self.leg("BrakeInfo", "Steering")
        self.assertEqual(x.case, tobe.DIRECT)
        x = self.leg("BrakeInfo", "Battery")        # two buses of ZoneA, signal routing into PwrToGw
        self.assertEqual(self.steps(x), [("ZoneA", tobe.A_CAN_CAN, "PwrToGw"), ("ZoneA", tobe.A_SIG, "PwrToGw")])
        x = self.leg("SteerAngle", "LampCtl")       # CAN of ZoneA -> CAN of ZoneB
        self.assertEqual((x.case, self.steps(x)), (tobe.ETH, [("ZoneA", tobe.A_CAN_ETH, "SteerAngle"),
                                                              ("ZoneB", tobe.A_ETH_CAN, "SteerAngle")]))
        x = self.leg("GwOwnBody", "DoorCtl")        # own message of the old gateway: now from the HPC
        self.assertEqual(self.steps(x), [("Central", tobe.A_TX_ETH, "GwOwnBody"), ("ZoneB", tobe.A_RX_ETH,
                                                                                   "GwOwnBody")])
        x = self.leg("LampReq", "LampCtl")          # same CAN id without table row: no signal gateway
        self.assertEqual(self.steps(x), [("Central", tobe.A_TX_ETH, "LampReq"), ("ZoneB", tobe.A_ETH_CAN, "LampCmd")])
        self.assertEqual(self.leg("BattState", "Inverter").case, tobe.SKIPPED)
        self.assertEqual(self.leg("NM_Battery", "Inverter").case, tobe.NOT_CONVERTED)
        self.assertEqual(self.leg("LinSwitch", "DoorCtl").case, tobe.LATER)
        x = self.leg("GhostMsg", "")
        self.assertEqual(x.case, tobe.PROBLEM)
        self.assertTrue(any(p.startswith("GhostMsg -> ?") for p in self.plan.problems), self.plan.problems)

    def test_internal(self):
        cfg, rep = zonal_config(LampCtl="merge:ZoneB")
        plan = tobe.plan(cfg, rep)
        x = self.leg("DoorToLamp", "LampCtl", plan)
        self.assertEqual((x.case, x.text), (tobe.INTERNAL, "inside ZoneB (no network)"))
        self.assertEqual(next(s for s in plan.ecus if s.name == "ZoneB").internal, 2)    # DoorToLamp, DoorState

    def test_ecu_summary(self):
        s = {x.name: x for x in self.plan.ecus}
        self.assertEqual(s["ZoneA"].counts, {tobe.A_CAN_CAN: 1, tobe.A_SIG: 1, tobe.A_CAN_ETH: 2})
        self.assertEqual(s["ZoneA"].buses, ["PowerCAN", "Chassis_CAN"])
        self.assertEqual(s["ZoneB"].counts, {tobe.A_TX_CAN: 3, tobe.A_TX_ETH: 1, tobe.A_RX_ETH: 2, tobe.A_ETH_CAN: 3,
                                             tobe.A_CAN_ETH: 1})
        self.assertEqual((s["Central"].merged, s["Central"].counts), (["CGW", "Radio"], {tobe.A_RX_ETH: 3,
                                                                                         tobe.A_TX_ETH: 2}))
        self.assertEqual(tobe.ecu_rows(self.plan)[0][1], "HPC (not generated)")

    def test_bus_checks(self):
        c = {x.bus.name: x for x in self.plan.buses}
        self.assertEqual(sorted(n for n, _ in c["ZoneB_Extra"].nodes), ["Telematics"])
        self.assertTrue(c["ZoneB_Extra"].fd)
        self.assertTrue(any("Telematics comes from the classic CAN bus InfoCAN" in w
                            for w in c["ZoneB_Extra"].warnings))
        self.assertEqual(len(c["BodyCAN"].messages), 4)     # DoorState, DoorToLamp (Com), SteerAngle, LampCmd
        self.assertEqual(self.plan.problems, ["GhostMsg -> ? @ InfoCAN: sender has no place (the source message is "
                                              "not in the DBC files)"])
        cfg, rep = zonal_config(Telematics="bus:PowerCAN", Inverter=None)   # 0x110 twice on PowerCAN
        cfg.set_place(["Inverter"], None)
        plan = tobe.plan(cfg, rep)
        self.assertTrue(any(p.startswith("CAN bus PowerCAN: CAN id 0x110 twice on PowerCAN: InvStatus (from "
                                         "Inverter), TeleStatus (from Telematics)") for p in plan.problems),
                        plan.problems)

    def test_missing_settings(self):
        cfg = MigrationConfig(dbcs=list(DBCS), table=TABLE, columns=dict(COLUMNS))
        rep = cfg.analyze()
        plan = tobe.plan(cfg, rep)
        self.assertTrue(plan.problems[0].startswith("No Ethernet node yet"), plan.problems)
        self.assertTrue(any("CAN bus BodyCAN: choose the Ethernet node" in p for p in plan.problems))
        x = next(x for x in plan.legs if x.flow.message == "SteerAngle" and x.leg.node == "Brake")
        self.assertEqual(x.problem, "CAN bus Chassis_CAN of the sender has no Ethernet node")
        cfg, rep = zonal_config(Battery="bus:Nowhere", Brake="merge:Nobody")
        plan = tobe.plan(cfg, rep)
        self.assertIn("node Battery: CAN bus Nowhere does not exist", plan.problems)
        self.assertIn("node Brake: Ethernet node Nobody does not exist", plan.problems)

    def test_config_round_trip(self):
        tmp = tempfile.mkdtemp()
        try:
            cfg, rep = zonal_config()
            p = os.path.join(tmp, "z.json")
            cfg.save(p)
            back = MigrationConfig.load(p)
            self.assertEqual((back.ethernet, back.can_buses, back.dropped, back.places),
                             (cfg.ethernet, cfg.can_buses, cfg.dropped, cfg.places))
            self.assertEqual(back.dropped, ["InfoCAN"])
            olds = tobe.old_bus_names(rep)
            self.assertNotIn("InfoCAN", [b.name for b in back.effective_buses(olds)])
            back.rename_eth("ZoneB", "ZoneR")
            back.rename_bus("ZoneB_Extra", "ZoneR_FD", olds)
            self.assertEqual((back.places["DoorCtl"], back.places["Telematics"]), ("merge:ZoneR", "bus:ZoneR_FD"))
            self.assertEqual(back.bus("BodyCAN", olds).ecu, "ZoneR")
            back.remove_eth("ZoneR")
            self.assertNotIn("DoorCtl", back.places)
            self.assertEqual(back.bus("BodyCAN", olds).ecu, "")
            back.set_role("ZoneA", "hpc")
            self.assertEqual((back.hpc(), back.eth("Central").role), ("ZoneA", "zonal"))
            if HAVE_OPENPYXL:
                from ecucstudio.gateway.migration import report
                out = report.write_xlsx(rep, os.path.join(tmp, "z.xlsx"), None, tobe.plan(cfg, rep), cfg)
                wb = openpyxl.load_workbook(out, read_only=True)
                self.assertEqual(wb.sheetnames[-4:], ["New paths", "Ethernet nodes", "New CAN buses", "Node places"])
                self.assertEqual(next(wb["New paths"].iter_rows(values_only=True)), tobe.LEG_COLUMNS)
                wb.close()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
