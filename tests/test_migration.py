"""Zonal migration, step 1: message flow of the old network (DBC files + routing table of the old gateway)."""
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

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
        # the gateway also receives it (DBC): a destination too (in the zonal network the HPC gets it), listed last
        self.assertEqual(legs(f), [("CGW", "PowerCAN"), ("DoorCtl", "BodyCAN"), ("Inverter", "PowerCAN"),
                                   ("Radio", "InfoCAN")])
        self.assertEqual([(x.node, x.uses) for x in f.legs()][-1], ("CGW", True))
        self.assertNotIn(("BodyCAN", "BattState"), self.f)
        self.assertNotIn(("InfoCAN", "BattState"), self.f)

    def test_chain(self):
        """Routed to InfoCAN, then from InfoCAN on to BodyCAN: the second hop continues the first."""
        f = self.f[("Chassis_CAN", "SteerAngle")]
        leg = next(x for x in f.legs() if x.node == "LampCtl")
        self.assertEqual(leg.via, "CGW: Chassis_CAN -> InfoCAN ; CGW: InfoCAN -> BodyCAN")
        self.assertEqual(legs(f), [("Brake", "Chassis_CAN"), ("CGW", "Chassis_CAN"), ("LampCtl", "BodyCAN"),
                                   ("Telematics", "InfoCAN")])

    def test_signal_routing(self):
        """Signals into a gateway message with another name: receivers of those signals only; the signals no row
        covers are the gateway's own (a flow of the gateway)."""
        f = self.f[("Chassis_CAN", "BrakeInfo")]
        self.assertEqual(f.hops[0].text, "CGW: Chassis_CAN -> PowerCAN as PwrToGw (signal BrakePressed)")
        self.assertEqual(legs(f), [("Battery", "PowerCAN"), ("CGW", "Chassis_CAN"), ("Steering", "Chassis_CAN")])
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
        self.assertEqual(legs(f), [("CGW", "InfoCAN"), ("LampCtl", "BodyCAN")])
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
        self.assertEqual(legs(f), [("CGW", "PowerCAN"), ("DoorCtl", "BodyCAN"), ("Inverter", "PowerCAN"),
                                   ("Radio", "InfoCAN")])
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

    def test_removed_bus_keeps_its_channel_id(self):
        """Network channel table: an old bus without new bus keeps the channel id (header ids of what was sent on it
        in the old network), in the migration file; a bus made from it again takes it back."""
        olds = ["BusA", "BusB"]
        cfg = MigrationConfig()
        cfg.materialize(olds)
        cfg.bus("BusA", olds).channel_id = 4
        cfg.remove_bus("BusA", olds)
        self.assertEqual((cfg.old_only(olds), cfg.old_channels, cfg.old_channel("BusA", olds)), (["BusA"],
                                                                                                {"BusA": 4}, 4))
        self.assertEqual(cfg.channel_table(olds), {"BusB": None, "BusA": 4})
        p = os.path.join(self.tmp, "mig.json")
        cfg.save(p)
        back = MigrationConfig.load(p)
        self.assertEqual(back.old_channels, {"BusA": 4})
        back.add_bus("NewA", "ZoneA", "BusA", olds)                 # made from BusA again: it has the channel id
        self.assertEqual((back.bus("NewA", olds).channel_id, back.old_channels, back.old_only(olds)), (4, {}, []))

    def test_user_settings_only_suggest_channel_ids(self):
        """REQ-MIG-ZN-12: the ids of the user settings are suggestions; take_channels writes them into the file."""
        olds = ["BusA", "BusB"]
        cfg = MigrationConfig()
        cfg.remove_bus("BusB", olds)
        table = {"BUSA": 3, "BUSB": 8}
        self.assertEqual((cfg.channel_of(cfg.bus("BusA", olds)), cfg.channel_of(cfg.bus("BusA", olds), table)),
                         (None, 3))
        self.assertEqual(cfg.take_channels(table, olds), ["BusA 0x03", "BusB 0x08"])
        self.assertEqual((cfg.bus("BusA", olds).channel_id, cfg.old_channels), (3, {"BusB": 8}))
        self.assertEqual(cfg.take_channels(table, olds), [])                  # already in the file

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

    def test_old_gateway_receiver_goes_to_the_hpc(self):
        """What the old gateway receives (DBC receiver) also when it routes it: the HPC (the old gateway's place in the
        zonal network) must get it from the zonal ECU that now has the bus, or from the merged sender's ECU."""
        x = self.leg("BrakeInfo", "CGW")            # also routed to PowerCAN (signal routing)
        self.assertEqual((x.case, x.text), (tobe.ETH, "ZoneA: CAN->ETH from Chassis_CAN -> Central: Com RX"))
        self.assertEqual(self.steps(x), [("ZoneA", tobe.A_CAN_ETH, "BrakeInfo"), ("Central", tobe.A_RX_ETH,
                                                                                    "BrakeInfo")])
        cfg, rep = zonal_config(Battery="merge:ZoneA")
        x = self.leg("BattState", "CGW", tobe.plan(cfg, rep))      # sender merged into ZoneA: Com TX on Ethernet
        self.assertEqual(self.steps(x), [("ZoneA", tobe.A_TX_ETH, "BattState"), ("Central", tobe.A_RX_ETH,
                                                                                   "BattState")])

    def test_internal(self):
        cfg, rep = zonal_config(LampCtl="merge:ZoneB")
        plan = tobe.plan(cfg, rep)
        x = self.leg("DoorToLamp", "LampCtl", plan)
        self.assertEqual((x.case, x.text), (tobe.INTERNAL, "inside ZoneB (no network)"))
        self.assertEqual(next(s for s in plan.ecus if s.name == "ZoneB").internal, 2)    # DoorToLamp, DoorState

    def test_ecu_summary(self):
        s = {x.name: x for x in self.plan.ecus}
        self.assertEqual(s["ZoneA"].counts, {tobe.A_CAN_CAN: 1, tobe.A_SIG: 1, tobe.A_CAN_ETH: 3})   # BrakeInfo: HPC
        self.assertEqual(s["ZoneA"].buses, ["PowerCAN", "Chassis_CAN"])
        self.assertEqual(s["ZoneB"].counts, {tobe.A_TX_CAN: 3, tobe.A_TX_ETH: 1, tobe.A_RX_ETH: 2, tobe.A_ETH_CAN: 3,
                                             tobe.A_CAN_ETH: 1})
        # the HPC (old gateway CGW, Radio) also receives what CGW received in the old DBC files
        self.assertEqual((s["Central"].merged, s["Central"].counts), (["CGW", "Radio"], {tobe.A_RX_ETH: 5,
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
            self.assertIsNone(back.cables)                                     # not set: no "cables" in the file
            self.assertNotIn("cables", back.to_dict())
            if HAVE_OPENPYXL:
                from ecucstudio.gateway.migration import report
                out = report.write_xlsx(rep, os.path.join(tmp, "z.xlsx"), None, tobe.plan(cfg, rep), cfg)
                wb = openpyxl.load_workbook(out, read_only=True)
                self.assertEqual(wb.sheetnames[-4:], ["New paths", "Ethernet nodes", "New CAN buses", "Node places"])
                self.assertEqual(next(wb["New paths"].iter_rows(values_only=True)), tobe.LEG_COLUMNS)
                wb.close()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class CableTest(unittest.TestCase):
    """The Ethernet cables between the Ethernet nodes (config.py): by default a ring in their order."""

    def cfg(self, *names):
        cfg = MigrationConfig()
        for n in names:
            cfg.add_eth(n)
        return cfg

    def test_default_ring(self):
        self.assertEqual(self.cfg("Hpc", "Z1", "Z2", "Z3").effective_cables(),
                         [("Hpc", "Z1"), ("Z1", "Z2"), ("Z2", "Z3"), ("Z3", "Hpc")])
        self.assertEqual(self.cfg("Hpc", "Z1").effective_cables(), [("Hpc", "Z1")])     # two nodes: one cable
        self.assertEqual(self.cfg("Hpc").effective_cables(), [])

    def test_set_cables(self):
        cfg = self.cfg("Hpc", "Z1", "Z2", "Z3")
        cfg.set_cable("Z1", "Z2", False)            # the default ring becomes the set cables first
        cfg.set_cable("Z3", "Z1", True)
        cfg.set_cable("Z2", "Z1", False)            # gone already: nothing
        cfg.set_cable("Z1", "Z3", True)             # there already (the other way round): once
        self.assertEqual(cfg.effective_cables(), [("Hpc", "Z1"), ("Z2", "Z3"), ("Z3", "Hpc"), ("Z3", "Z1")])
        self.assertEqual(cfg.cabled_to("Z3"), ["Z2", "Hpc", "Z1"])
        cfg.rename_eth("Z3", "Rear")
        self.assertEqual(cfg.cabled_to("Rear"), ["Z2", "Hpc", "Z1"])
        cfg.eth_speed = 100
        back = MigrationConfig.from_dict(cfg.to_dict())
        self.assertEqual((back.cables, back.eth_speed), (cfg.cables, 100))
        back.remove_eth("Rear")
        self.assertEqual(back.effective_cables(), [("Hpc", "Z1")])
        self.assertEqual(MigrationConfig.from_dict({"cables": [["A", "B"], ["bad"]], "eth_speed": "x"}).cables,
                         [["A", "B"]])

    def test_speed_text(self):
        from ecucstudio.gateway.migration.config import speed_text
        self.assertEqual([speed_text(v) for v in (100, 1000, 2500, 10000)],
                         ["100 Mbit/s", "1 Gbit/s", "2.5 Gbit/s", "10 Gbit/s"])


@unittest.skipUnless(HAVE_CANTOOLS and HAVE_OPENPYXL, "cantools / openpyxl is not installed")
class DiagramTest(unittest.TestCase):
    """Tab 4: the picture of the new network (migration/diagram.py)."""

    @classmethod
    def setUpClass(cls):
        cls.cfg, cls.rep = zonal_config()
        cls.plan = tobe.plan(cls.cfg, cls.rep)

    def test_model(self):
        from ecucstudio.gateway.migration import diagram
        m = diagram.model(self.cfg, self.rep, self.plan, None, {"BODYCAN": 3})
        e = {d.name: d for d in m.ecus}
        self.assertEqual((e["Central"].role, e["Central"].gateways, e["Central"].merged), ("hpc", ["CGW"], ["Radio"]))
        self.assertEqual(e["ZoneB"].merged, ["DoorCtl"])
        self.assertEqual([(b.name, b.kind, [n.name for n in b.nodes]) for b in e["ZoneB"].buses],
                         [("BodyCAN", "CAN", ["LampCtl"]), ("ZoneB_Extra", "CAN FD", ["Telematics"])])
        self.assertIn("ch 0x03", e["ZoneB"].buses[0].detail)                  # channel id remembered for the name
        self.assertTrue(e["ZoneB"].buses[1].nodes[0].moved)                   # from another old bus
        self.assertEqual(e["ZoneA"].counts[tobe.A_CAN_ETH], 3)
        # messages between the Ethernet nodes, each way
        self.assertEqual([(lk.a, lk.b, lk.ab, lk.ba) for lk in m.links],
                         [("Central", "ZoneA", 0, 3), ("Central", "ZoneB", 2, 2), ("ZoneA", "ZoneB", 2, 0)])
        self.assertEqual((m.ignored, m.no_place, m.old_lin), (["Inverter"], [], ["BodyLIN1"]))
        # Ethernet cables: not set, a ring in the order of the Ethernet nodes
        self.assertEqual([(c.a, c.b) for c in m.cables], [("Central", "ZoneA"), ("ZoneA", "ZoneB"),
                                                          ("ZoneB", "Central")])
        self.assertEqual((m.speed, m.cables_assumed, m.eth_problems), (1000, True, []))

    def test_cable_problems(self):
        from ecucstudio.gateway.migration import diagram
        cfg, rep = zonal_config()
        cfg.add_eth("ZoneC")
        cfg.cables = [["Central", "ZoneA"], ["ZoneB", "ZoneC"]]
        m = diagram.model(cfg, rep, tobe.plan(cfg, rep))
        self.assertFalse(m.cables_assumed)
        self.assertEqual(m.eth_problems, [
            "Central → ZoneB: 2 message(s), but no chain of Ethernet cables connects them",
            "ZoneA → ZoneB: 2 message(s), but no chain of Ethernet cables connects them",
            "ZoneB → Central: 2 message(s), but no chain of Ethernet cables connects them"])
        cfg.cables = [["Central", "ZoneA"], ["ZoneA", "ZoneB"]]
        m = diagram.model(cfg, rep, tobe.plan(cfg, rep))
        self.assertEqual(m.eth_problems, ["ZoneC: no Ethernet cable (2 Zonal network: double-click its Ethernet "
                                          "cables)"])
        texts = [s.text for s in diagram.layout(m).shapes if s.kind == "text"]
        self.assertIn("Ethernet: " + m.eth_problems[0], texts)

    def test_path_search(self):
        from ecucstudio.gateway.migration import diagram
        idx = diagram.path_index(self.rep)
        labels = lambda text: [e.label for e in diagram.find_paths(idx, text)]   # noqa: E731
        self.assertEqual(labels("0x210"), ["SteerAngle"])                         # CAN id
        self.assertEqual(labels("braketemp"), ["BrakeTemp  (signal of BrakeInfo)", "BrakeInfo"])  # exact name first
        self.assertEqual(labels("DoorOpen"), ["DoorOpen  (signal of GwBodyInfo, DoorState)", "DoorState",
                                              "GwBodyInfo"])
        self.assertEqual(labels("DoorState")[:2], ["DoorState", "GwBodyInfo"])     # built from it
        pick = lambda text: (lambda e: e and (e.kind, e.name))(diagram.choose_path(idx, text))  # noqa: E731
        self.assertEqual(pick("doorstate"), ("message", "DoorState"))             # exact message name
        self.assertEqual(pick("doorlocked"), ("signal", "DoorLocked"))            # exact signal name
        self.assertEqual(pick("BrakeTemp  (signal of BrakeInfo)"), ("signal", "BrakeTemp"))   # an entry of the list
        self.assertEqual(pick("0x210"), ("message", "SteerAngle"))                # the only one found
        self.assertIsNone(pick("door"))                                           # several: choose
        self.assertIsNone(pick("nothing"))

    def test_signal_path(self):
        """A signal goes only where the routing carries it and to the nodes that receive it (DBC)."""
        from ecucstudio.gateway.migration import diagram
        rx = lambda hl: sorted(n for c in hl.copies for _e, _b, n in c.rx)        # noqa: E731
        # BrakePressed: Steering (direct), the old gateway (HPC), Battery by signal routing into PwrToGw
        hl = diagram.highlight(self.cfg, self.rep, self.plan, "BrakePressed", diagram.SIGNAL)
        self.assertEqual((hl.kind, hl.title), ("signal", "signal BrakePressed"))
        c = hl.copies[0]
        self.assertEqual(c.label, "signal BrakePressed in 0x200 BrakeInfo from Brake @ Chassis_CAN")
        self.assertEqual((rx(hl), c.arrows), (["Battery", "Steering"], [("ZoneA", "Central")]))
        self.assertEqual(c.ecus["Central"]["rx"], ["CGW"])
        # BrakeTemp: only Steering receives it, and it is not routed: no Ethernet, no ECU step
        hl = diagram.highlight(self.cfg, self.rep, self.plan, "BrakeTemp", diagram.SIGNAL)
        c = hl.copies[0]
        self.assertEqual((rx(hl), c.arrows, c.ecus), (["Steering"], [], {}))
        self.assertEqual(c.lines, ["Brake @ Chassis_CAN (ZoneA) → Steering @ Chassis_CAN (ZoneA): direct on "
                                   "Chassis_CAN"])
        # DoorOpen / DoorLocked: one signal routing hop carries both into GwBodyInfo, each has its own receivers
        c = diagram.highlight(self.cfg, self.rep, self.plan, "DoorOpen", diagram.SIGNAL).copies[0]
        self.assertEqual((c.rx, c.ecus["Central"]["rx"]), ([("ZoneB", "BodyCAN", "LampCtl")], ["Radio", "CGW"]))
        c = diagram.highlight(self.cfg, self.rep, self.plan, "DoorLocked", diagram.SIGNAL).copies[0]
        self.assertEqual((c.rx, c.ecus["Central"]["rx"]), ([("ZoneB", "ZoneB_Extra", "Telematics")], ["CGW"]))
        self.assertIsNone(diagram.highlight(self.cfg, self.rep, self.plan, "NoSignal", diagram.SIGNAL))
        pic = diagram.picture(self.cfg, self.rep, self.plan, None, {}, signal="DoorLocked")
        self.assertIn("Path of signal DoorLocked:", [x.text for x in pic.shapes if x.kind == "text"])

    def test_message_path(self):
        from ecucstudio.gateway.migration import diagram
        hl = diagram.highlight(self.cfg, self.rep, self.plan, "SteerAngle")
        self.assertEqual(len(hl.copies), 1)
        c = hl.copies[0]
        self.assertEqual(c.label, "0x210 SteerAngle from Steering @ Chassis_CAN")
        self.assertEqual(c.tx, [("ZoneA", "Chassis_CAN", "Steering")])
        self.assertEqual(c.rx, [("ZoneA", "Chassis_CAN", "Brake"), ("ZoneB", "ZoneB_Extra", "Telematics"),
                                ("ZoneB", "BodyCAN", "LampCtl")])
        self.assertEqual(c.arrows, [("ZoneA", "ZoneB"), ("ZoneA", "Central")])
        self.assertEqual(c.trunks, [("ZoneA", "Chassis_CAN"), ("ZoneB", "ZoneB_Extra"), ("ZoneB", "BodyCAN")])
        self.assertEqual(c.ecus["ZoneA"]["steps"], ["CAN→ETH from Chassis_CAN"])
        self.assertEqual(c.ecus["ZoneB"]["steps"], ["ETH→CAN on ZoneB_Extra", "ETH→CAN on BodyCAN"])
        self.assertEqual(c.ecus["Central"], {"tx": [], "steps": ["Com RX from ETH (ZoneA)"], "rx": ["CGW"]})
        self.assertIn("Steering @ Chassis_CAN (ZoneA) → Brake @ Chassis_CAN (ZoneA): direct on Chassis_CAN", c.lines)
        # a merged sender: its Ethernet node sends it (Com), one line per receiver
        c = diagram.highlight(self.cfg, self.rep, self.plan, "DoorState").copies[0]
        self.assertEqual((c.tx, c.ecus["ZoneB"]["tx"], c.arrows), ([], ["DoorCtl"], [("ZoneB", "Central")]))
        self.assertIn("DoorCtl in ZoneB → Radio in Central: ZoneB: Com TX on ETH -> Central: Com RX", c.lines)
        # a message the old gateway built from another one
        c = diagram.highlight(self.cfg, self.rep, self.plan, "GwBodyInfo").copies[0]
        self.assertTrue(c.label.startswith("GwBodyInfo: built by the old gateway from 0x300 DoorState"), c.label)
        self.assertEqual(c.rx, [("ZoneB", "ZoneB_Extra", "Telematics")])
        self.assertIsNone(diagram.highlight(self.cfg, self.rep, self.plan, "Nothing"))

    def test_highlight_layout(self):
        import xml.etree.ElementTree as ET
        from ecucstudio.gateway.migration import diagram
        pic = diagram.picture(self.cfg, self.rep, self.plan, None, {}, "SteerAngle")
        color = diagram.C_PATH[0]
        arrows = [s for s in pic.shapes if s.kind == "line" and s.arrow and s.key == diagram.PATH]
        self.assertEqual(len(arrows), 2)                                       # ZoneA -> ZoneB, ZoneA -> Central
        self.assertTrue(all(s.color == color for s in arrows))
        node = {(s.key, s.kind): s for s in pic.shapes if s.key.startswith("N:")}
        self.assertEqual(node[("N:ZoneA/Chassis_CAN/Steering", "rect")].fill, diagram.C_TX_FILL)   # sender
        self.assertEqual(node[("N:ZoneB/BodyCAN/LampCtl", "rect")].fill, diagram.C_RX_FILL)        # receiver
        self.assertNotEqual(node[("N:ZoneA/PowerCAN/Battery", "rect")].color, "#9e9e9e")           # faded
        texts = [s.text for s in pic.shapes if s.kind == "text"]
        for t in ("▶ CAN→ETH from Chassis_CAN", "▶ ETH→CAN on BodyCAN", "Path of SteerAngle:", "ZoneA → ZoneB"):
            self.assertIn(t, texts)
        svg = diagram.to_svg(pic)
        ET.fromstring(svg)                                                     # well-formed SVG
        self.assertIn(f'marker-end="url(#head{color[1:]})"', svg)

    def test_layout_and_svg(self):
        import xml.etree.ElementTree as ET
        from ecucstudio.gateway.migration import diagram
        pic = diagram.picture(self.cfg, self.rep, self.plan, None, {})
        texts = [s.text for s in pic.shapes if s.kind == "text"]
        for t in ("Central", "ZoneA", "ZoneB", "PowerCAN", "LampCtl", "Telematics", "old gateway: CGW",
                  "Ethernet cable (1 Gbit/s)"):
            self.assertIn(t, texts)
        self.assertIn("ZoneA → Central: 3  ·  Central → ZoneB: 2  ·  ZoneB → Central: 2", " ".join(texts))
        cables = [s for s in pic.shapes if s.key.startswith("C:")]
        self.assertEqual(sorted(s.key for s in cables), ["C:Central|ZoneA", "C:ZoneA|ZoneB", "C:ZoneB|Central"])
        x = {s.text: s.xy[0] for s in pic.shapes if s.kind == "text" and s.size == 11}
        self.assertLess(x["ZoneA"], x["Central"])                              # the HPC in the middle
        self.assertLess(x["Central"], x["ZoneB"])
        self.assertTrue(all(0 <= v <= max(pic.width, pic.height) for s in pic.shapes for v in s.xy))
        root = ET.fromstring(diagram.to_svg(pic))                              # well-formed SVG
        self.assertTrue(root.tag.endswith("svg"))
        self.assertIn("LampCtl", diagram.to_svg(pic))

    def test_lin_buses_of_the_network_file(self):
        from ecucstudio.gateway.migration import diagram
        from ecucstudio.gateway.topology.config import EcuNode, TopologyConfig
        t = TopologyConfig()
        t.ecus.append(EcuNode(name="ZoneA", lin=[{"ldf": os.path.join(FIX, "..", "lin", "body_lin.ldf"),
                                                  "name": "BodyLin", "channel": 2}]))
        m = diagram.model(self.cfg, self.rep, self.plan, t)
        lin = next(b for d in m.ecus for b in d.buses if b.kind == "LIN")
        self.assertEqual((lin.name, [n.name for n in lin.nodes]), ("BodyLin", ["Seat", "Mirror", "Sensor"]))
        self.assertIn("master ZoneA", lin.detail)
        self.assertIn("ch 0x02", lin.detail)
        self.assertEqual(m.old_lin, [])                                        # a LIN bus is known


class GenerateTest(unittest.TestCase):
    """Step 3: the DBC files, the routing table and the network file of the zonal ECUs."""

    @classmethod
    def setUpClass(cls):
        from ecucstudio.gateway import nodes as node_table
        from ecucstudio.gateway.migration import generate
        cls.gen = generate
        cls.tmp = tempfile.mkdtemp()
        cls.cfg, cls.rep = zonal_config()
        cls.cfg.path = os.path.join(cls.tmp, "Zonal.json")
        cls.plan = tobe.plan(cls.cfg, cls.rep)
        cls.table = [node_table.EthNode("Central", "", "10.0.0.1", 50000, "hpc"),
                     node_table.EthNode("ZoneA", "", "10.0.0.2", 50000, "zonal"),
                     node_table.EthNode("ZoneB", "", "10.0.0.3", 50000, "zonal")]
        cls.g = generate.generate(cls.cfg, cls.rep, cls.plan, "", cls.table, force=True, channels={"BODYCAN": 3})

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def db(self, bus):
        from ecucstudio.gateway import dbcread
        return dbcread.load(self.g.dbc_files[bus])

    def msg(self, db, name):
        return next((m for m in db.messages if m.name == name), None)

    def test_diagram_file(self):
        self.assertEqual(os.path.basename(self.g.diagram_path), "ZonalNetwork_diagram.svg")
        with open(self.g.diagram_path, encoding="utf-8") as fh:
            self.assertIn("ZoneB_Extra", fh.read())

    def test_refused_with_problems(self):
        g = self.gen.generate(self.cfg, self.rep, self.plan, os.path.join(self.tmp, "not"), [])
        self.assertTrue(g.problems[0].startswith("The new network has 1 problem(s)"), g.problems)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "not")))

    def test_files(self):
        g = self.g
        self.assertEqual(g.folder, os.path.join(self.tmp, "Zonal_zonal"))
        self.assertEqual(sorted(os.path.basename(p) for p in g.dbc_files.values()),
                         ["BodyCAN.dbc", "Chassis_CAN.dbc", "PowerCAN.dbc", "ZoneB_Extra.dbc"])
        # a channel id missing is an error (rule R-HID-07): the zonal buses, and the old bus InfoCAN (no new bus) whose
        # channel TeleStatus has from ZoneB_Extra (a bus not made from an old bus); PowerCAN only once
        self.assertEqual(g.problems, [
            "The new network has 1 problem(s) (3 New paths): solve them first",
            "CAN bus(es) of the zonal ECUs without channel id: PowerCAN, Chassis_CAN, ZoneB_Extra: every CAN PDU on "
            "Ethernet has the header id <channel id><CAN id>; set it in 2 Zonal network (column Channel id, or Ctrl+V "
            "a table 'CAN bus <tab> id')",
            "Old CAN bus(es) without channel id: InfoCAN (TeleStatus from ZoneB_Extra): these header ids have the "
            "channel id of the old bus the message was sent on in the old network; set it in 2 Zonal network (the bus "
            "made from the old bus, or the gray row of an old bus without new bus)"])
        self.assertEqual(g.warnings, [])
        wb = openpyxl.load_workbook(g.report_path, read_only=True)
        self.assertEqual(wb.sheetnames, ["Summary", "New CAN messages", "Routing table", "Ethernet Com", "Problems"])
        wb.close()

    def test_dbc_body(self):
        db = self.db("BodyCAN")
        self.assertEqual((db.name, db.nodes), ("BodyCAN", ["LampCtl", "ZoneB"]))
        self.assertEqual([(m.name, m.senders) for m in db.messages],
                         [("SteerAngle", ["ZoneB"]), ("DoorState", ["ZoneB"]), ("LampCmd", ["ZoneB"]),
                          ("DoorToLamp", ["ZoneB"])])
        self.assertEqual(self.msg(db, "SteerAngle").receivers, ["LampCtl"])
        self.assertEqual(self.msg(db, "DoorState").cycle_ms, 100)     # attributes of the old file kept

    def test_new_bus_takes_the_protocol_of_the_old_bus_of_its_nodes(self):
        """A new CAN bus (not made from an old bus) with CAN FD 'auto': CAN FD when a node of it comes from a CAN FD
        bus; its header (BusType, baud rates) from the old bus of its nodes."""
        from ecucstudio.gateway import dbcread
        folder = os.path.join(self.tmp, "fd")
        os.makedirs(folder, exist_ok=True)
        dbcs = []
        for p in DBCS:
            with open(p, encoding="utf-8") as fh:
                text = fh.read()
            if p.endswith("info.dbc"):                  # InfoCAN is a CAN FD bus
                text = text.replace('BA_ "DBName" "InfoCAN";', 'BA_ "DBName" "InfoCAN";\nBA_ "BusType" "CAN FD";')
            dbcs.append(os.path.join(folder, os.path.basename(p)))
            with open(dbcs[-1], "w", encoding="utf-8", newline="") as fh:
                fh.write(text)
        with mock.patch.dict(globals(), {"DBCS": dbcs}):
            cfg, rep = zonal_config(Steering="bus:ZoneA_New")
        olds = tobe.old_bus_names(rep)
        cfg.bus("ZoneB_Extra", olds).fd = None          # auto: Telematics comes from InfoCAN
        cfg.add_bus("ZoneA_New", "ZoneA", "", olds)     # auto: Steering comes from the classic Chassis_CAN
        cfg.path = os.path.join(folder, "Fd.json")
        plan = tobe.plan(cfg, rep)
        self.assertEqual({c.bus.name: c.fd for c in plan.buses if c.bus.name in ("ZoneB_Extra", "ZoneA_New")},
                         {"ZoneB_Extra": True, "ZoneA_New": False})
        g = self.gen.generate(cfg, rep, plan, "", self.table, force=True, channels={})
        self.assertEqual((g.base["ZoneB_Extra"], g.base["ZoneA_New"]), ("InfoCAN", "Chassis_CAN"))
        self.assertTrue(dbcread.load(g.dbc_files["ZoneB_Extra"]).fd_bus)
        self.assertFalse(dbcread.load(g.dbc_files["ZoneA_New"]).fd_bus)
        cfg.bus("ZoneB_Extra", olds).fd = False         # set in tab 2: kept
        g = self.gen.generate(cfg, rep, tobe.plan(cfg, rep), "", self.table, force=True, channels={})
        self.assertFalse(dbcread.load(g.dbc_files["ZoneB_Extra"]).fd_bus)

    def test_dbc_moved_node_on_new_fd_bus(self):
        db = self.db("ZoneB_Extra")
        self.assertEqual((db.name, db.fd_bus, db.nodes), ("ZoneB_Extra", True, ["Telematics", "ZoneB"]))
        self.assertEqual((self.msg(db, "TeleStatus").senders, self.msg(db, "TeleStatus").receivers),
                         (["Telematics"], ["ZoneB"]))                  # the zonal ECU sends it on to the HPC
        self.assertEqual(self.msg(db, "GwBodyInfo").senders, ["ZoneB"])   # built by the old gateway: Com now

    def test_dbc_gateway_and_ignored_node_gone(self):
        db = self.db("PowerCAN")
        self.assertEqual(db.nodes, ["Battery", "ZoneA"])
        self.assertEqual([m.name for m in db.messages], ["BattState", "PwrToGw", "NM_Battery"])
        self.assertEqual(self.msg(db, "BattState").receivers, ["ZoneA"])
        self.assertEqual(self.msg(db, "PwrToGw").senders, ["ZoneA"])
        db = self.db("Chassis_CAN")
        self.assertEqual(sorted(self.msg(db, "BrakeInfo").receivers), ["Steering", "ZoneA"])

    def test_long_names_of_the_old_dbc(self):
        """Names longer than CANdb++ takes (32): a signal written short with SystemSignalLongSymbol keeps its
        receivers; a message name too long in BO_ is written short with SystemMessageLongSymbol."""
        from ecucstudio.gateway import dbcread
        folder = os.path.join(self.tmp, "long")
        os.makedirs(folder, exist_ok=True)
        msg, sig = "PwrToGw_" + "Long" * 7, "NmBattery_" + "Long" * 7
        files = []
        for p in DBCS + [TABLE]:
            with open(p, encoding="utf-8") as fh:
                text = fh.read().replace("PwrToGw", msg)
            if p.endswith("power.dbc"):
                text = text.replace(" SG_ NmBattery ", f" SG_ {sig[:32]} ").replace(
                    'BA_DEF_DEF_  "DBName" "";', 'BA_DEF_ SG_  "SystemSignalLongSymbol" STRING ;\nBA_DEF_DEF_  "DBName" "";')
                text += f'BA_ "SystemSignalLongSymbol" SG_ 1280 {sig[:32]} "{sig}";\n'
            files.append(os.path.join(folder, os.path.basename(p)))
            with open(files[-1], "w", encoding="utf-8", newline="") as fh:
                fh.write(text)
        with mock.patch.dict(globals(), {"DBCS": files[:-1], "TABLE": files[-1]}):
            cfg, rep = zonal_config()
        cfg.path = os.path.join(folder, "Long.json")
        g = self.gen.generate(cfg, rep, tobe.plan(cfg, rep), "", self.table, force=True, channels={})
        with open(g.dbc_files["PowerCAN"], encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn(f"BO_ 304 {msg[:32]}: 2 ZoneA", text)
        self.assertIn(f'BA_ "SystemMessageLongSymbol" BO_ 304 "{msg}";', text)
        self.assertIn(f'SG_ {sig[:32]} : 0|8@1+ (1,0) [0|0] "" ZoneA', text)
        db = dbcread.load(g.dbc_files["PowerCAN"])
        self.assertEqual([m.name for m in db.messages], ["BattState", msg, "NM_Battery"])
        self.assertEqual(self.msg(db, "NM_Battery").receivers, ["ZoneA"])

    def test_frames_and_gateway_texts(self):
        rows = {(r[0], r[3]): r for r in self.gen.frame_rows(self.g)}
        self.assertEqual(rows[("BodyCAN", "DoorState")][8], "Com TX (merged node), not routed")
        self.assertEqual(rows[("BodyCAN", "SteerAngle")][7], "SteerAngle @ Chassis_CAN (Ethernet from ZoneA)")
        self.assertEqual(rows[("PowerCAN", "BattState")][8], "CAN->ETH (ZoneB, Central)")
        self.assertEqual(rows[("Chassis_CAN", "BrakeInfo")][8], "CAN->ETH (Central) + CAN->CAN to PowerCAN")
        self.assertEqual(rows[("ZoneB_Extra", "TeleStatus")][8], "CAN->ETH (Central)")    # Radio is in the HPC
        self.assertEqual([(e.ecu, e.action, e.message) for e in self.g.eth_com],
                         [("ZoneB", tobe.A_RX_ETH, "BattState"), ("ZoneB", tobe.A_RX_ETH, "GwOwnBody"),
                          ("ZoneB", tobe.A_TX_ETH, "DoorState")])

    def test_routing_table(self):
        from ecucstudio.gateway import routing_table
        t = routing_table.read(self.g.table_path)
        self.assertEqual((t.networks, t.warnings), (["PowerCAN", "Chassis_CAN", "BodyCAN", "ZoneB_Extra"], []))
        self.assertEqual([(r.routing, r.signal, r.src_msg, r.src_id, r.source, r.dests, r.target_msg,
                           r.target_signal, r.dst_id, r.problems) for r in t.rows],
                         [("signal", "BrakePressed", "BrakeInfo", 0x200, "Chassis_CAN", ["PowerCAN"], "PwrToGw",
                           "BrakePressed", 0x130, []),
                          ("message", "", "SteerAngle", 0x210, "Chassis_CAN", ["BodyCAN", "ZoneB_Extra"],
                           "SteerAngle", "", 0x210, [])])

    def test_signal_rows_into_the_same_frame_are_a_message_row(self):
        """The old gateway copied SteerAngle to BodyCAN by signal rows (same frame): one message row, so the CAN
        Gateway pairs the receiving ETH -> CAN with the sender's PDU (not the default peer)."""
        from ecucstudio.gateway import routing_table
        folder = os.path.join(self.tmp, "sigrow")
        os.makedirs(folder, exist_ok=True)
        table = os.path.join(folder, "routing.csv")
        with open(TABLE, encoding="utf-8") as fh:
            text = fh.read()
        old = "4;;SteerAngle;CAN_FD;0x210;0;1;;;D;;S;;;SteerAngle;CAN_HS;0x210"
        self.assertIn(old, text)
        with open(table, "w", encoding="utf-8", newline="") as fh:
            fh.write(text.replace(old, "4;Angle;SteerAngle;CAN_FD;0x210;1;0;;;D;;S;;Angle;SteerAngle;CAN_HS;0x210"))
        with mock.patch.dict(globals(), {"TABLE": table}):
            cfg, rep = zonal_config()
        cfg.path = os.path.join(folder, "Sig.json")
        g = self.gen.generate(cfg, rep, tobe.plan(cfg, rep), "", self.table, force=True, channels={})
        t = routing_table.read(g.table_path)
        self.assertEqual([(r.routing, r.src_msg, r.source, r.dests) for r in t.rows],
                         [("signal", "BrakeInfo", "Chassis_CAN", ["PowerCAN"]),
                          ("message", "SteerAngle", "Chassis_CAN", ["BodyCAN", "ZoneB_Extra"])])
        from ecucstudio.gateway import zonal
        from ecucstudio.gateway.topology.config import TopologyConfig
        from ecucstudio.gateway.topology.planner import make_topology_plan
        t = TopologyConfig.load(g.network_path)
        t.target = "ZoneB"
        plan = make_topology_plan(zonal.planning_config(t))
        r = next(r for r in plan.plans["ZoneB"].routes if (r.direction, r.bus.name, r.message.name) ==
                 ("ETH->CAN", "BodyCAN", "SteerAngle"))
        self.assertEqual((r.enabled, r.peers), (True, ["ZoneA"]))       # not the default peer

    def test_network_plans(self):
        from ecucstudio.gateway import zonal
        from ecucstudio.gateway.topology.config import TopologyConfig
        from ecucstudio.gateway.topology.planner import make_topology_plan
        t = TopologyConfig.load(self.g.network_path)
        self.assertEqual(([e.name for e in t.ecus], t.default_peer, t.peers[0].ip), (["ZoneA", "ZoneB"], "Central",
                                                                                     "10.0.0.1"))
        self.assertEqual(os.path.basename(t.routing_table), self.gen.TABLE_NAME)
        bodies = {os.path.basename(b.dbc): b for e in t.ecus for b in e.gateway.buses}
        self.assertEqual(bodies["BodyCAN.dbc"].messages["DoorState"]["enabled"], False)
        self.assertEqual(bodies["PowerCAN.dbc"].messages["BattState"]["eth_peers"], ["ZoneB", "Central"])
        routes = {}
        for target in ("ZoneA", "ZoneB"):
            t.target = target
            plan = make_topology_plan(zonal.planning_config(t))
            self.assertEqual(plan.errors, [])
            routes.update({(r.direction, r.bus.name, r.message.name): r for r in plan.plans[target].routes})
        r = routes[("CAN->ETH", "PowerCAN", "BattState")]   # also to the zonal ECU of a merged receiver
        self.assertEqual((r.enabled, r.peers), (True, ["ZoneB", "Central"]))
        r = routes[("ETH->CAN", "BodyCAN", "SteerAngle")]   # from the other zonal ECU (routing table)
        self.assertEqual((r.enabled, r.peers), (True, ["ZoneA"]))
        self.assertFalse(routes[("ETH->CAN", "BodyCAN", "DoorState")].enabled)     # Com of the merged node
        self.assertEqual(routes[("ETH->CAN", "BodyCAN", "LampCmd")].peers, ["Central"])

    def test_channel_ids(self):
        """Channel id of each new CAN bus: set in tab 2, else remembered for the bus name (user settings); written to
        the network file for the header ids <channel id><CAN id>."""
        from ecucstudio.gateway import nodes
        from ecucstudio.gateway.migration.config import MigrationConfig, NewBus
        from ecucstudio.gateway.topology.config import TopologyConfig
        t = TopologyConfig.load(self.g.network_path)
        chans = {os.path.basename(b.dbc): b.channel_id for e in t.ecus for b in e.gateway.buses}
        self.assertEqual(chans["BodyCAN.dbc"], 3)                     # remembered for "BODYCAN"
        self.assertIsNone(chans["PowerCAN.dbc"])
        self.assertEqual(nodes.channel_for({"REARCAN": 6}, "Rear_CAN"), 6)     # case and '_' ignored
        cfg = MigrationConfig(can_buses=[NewBus("Rear_CAN", "ZoneA", "RearCAN", None, 6)])
        again = MigrationConfig.from_dict(cfg.to_dict())
        self.assertEqual(again.can_buses[0].channel_id, 6)
        self.assertEqual(again.channel_of(NewBus("X", old="Rear_CAN"), {"REARCAN": 4}), 4)    # by its old bus

        class FakeSettings(dict):
            def save(self):
                pass
        st = FakeSettings()
        nodes.remember_channel("Body_CAN", 7, st)
        self.assertEqual(nodes.load_channels(st), {"BODYCAN": 7})
        nodes.remember_channel("BODYCAN", None, st)
        self.assertEqual(nodes.load_channels(st), {})
        # ids as the user writes them, and a table pasted from Excel into tab 2 (Ctrl+V)
        self.assertEqual([nodes.parse_channel(x) for x in ("0x0A", "10", "0B", "08", "0x00", "0x100", "ID")],
                         [10, 10, 11, 8, None, None, None])
        table = nodes.parse_channel_table("CAN bus\tID\nBodyCAN\t0x01\nRear_CAN\t0x0B\nSpare 0x0C\n")
        self.assertEqual(table, {"BodyCAN": 1, "Rear_CAN": 11, "Spare": 12})
        nodes.remember_channels(table, st)
        self.assertEqual(nodes.load_channels(st), {"BODYCAN": 1, "REARCAN": 11, "SPARE": 12})
        self.assertEqual(MigrationConfig.from_dict({"can_buses": [{"name": "B", "channel_id": "0x0A"}]})
                         .can_buses[0].channel_id, 10)

    def test_window_module_loads(self):
        import importlib
        gui = importlib.import_module("ecucstudio.gateway.migration.gui")
        self.assertTrue(hasattr(gui.MigrationWindow, "_paste_channels"))

    def test_gateway_or_app(self):
        """Each message of a zonal ECU's bus: routed by the gateway only when an Ethernet node needs it (the HPC: also
        what the old gateway received); what only the software of a merged node uses is handled by the App (Com),
        shown so in the route table."""
        from ecucstudio.gateway import planner, report, zonal
        from ecucstudio.gateway.topology.config import TopologyConfig
        from ecucstudio.gateway.topology.planner import make_topology_plan
        t = TopologyConfig.load(self.g.network_path)
        buses = {os.path.basename(b.dbc): b for e in t.ecus for b in e.gateway.buses}
        # BrakeInfo: its signal goes to PowerCAN (CAN->CAN in ZoneA) and the old gateway receives it (DBC): to the HPC
        self.assertNotIn("ethernet", buses["Chassis_CAN.dbc"].messages.get("BrakeInfo", {}))
        self.assertEqual(buses["BodyCAN.dbc"].messages["DoorState"]["app"], ["DoorCtl"])
        role = {}
        for target in ("ZoneA", "ZoneB"):
            t.target = target
            plan = make_topology_plan(zonal.planning_config(t)).plans[target]
            role.update({(row[3], row[4], row[2]): row[0] for row in report.route_rows(plan)})
        self.assertEqual(role["Chassis_CAN", "BrakeInfo", "CAN->ETH"], planner.GATEWAY)
        self.assertEqual(role["Chassis_CAN", "SteerAngle", "CAN->ETH"], planner.GATEWAY)
        self.assertEqual(role["BodyCAN", "DoorState", "ETH->CAN"], planner.APP)            # Com of DoorCtl
        self.assertEqual(role["PowerCAN", "NM_Battery", "CAN->ETH"], planner.NM)
        self.assertEqual(role["PowerCAN", "PwrToGw", "ETH->CAN"], planner.GATEWAY_SIG)     # built from signals
        self.assertEqual(role["ZoneB_Extra", "TeleStatus", "CAN->ETH"], planner.GATEWAY)   # to Radio in the HPC
        # Radio merged into ZoneB: TeleStatus stays in ZoneB (Com RX of Radio), not on Ethernet
        from ecucstudio.gateway.migration import tobe as tobe_
        cfg, rep = zonal_config(Radio="merge:ZoneB")
        cfg.path = os.path.join(self.tmp, "radio", "Zonal.json")
        os.makedirs(os.path.dirname(cfg.path))
        g = self.gen.generate(cfg, rep, tobe_.plan(cfg, rep), "", self.table, force=True)
        t = TopologyConfig.load(g.network_path)
        tele = next(b for b in t.ecu("ZoneB").gateway.buses if b.dbc.endswith("ZoneB_Extra.dbc")).messages["TeleStatus"]
        self.assertEqual({k: v for k, v in tele.items() if k != self.gen.MARK},
                         {"app": ["Radio"], "ethernet": False,
                          "reason": "not needed on Ethernet: Com of Radio in ZoneB (App)"})
        t.target = "ZoneB"
        plan = make_topology_plan(zonal.planning_config(t)).plans["ZoneB"]
        r = next(r for r in plan.routes if r.message.name == "TeleStatus")
        self.assertEqual((r.enabled, planner.handled_by(r)), (False, planner.APP))

    def test_from_lin_comes_from_the_hpc(self):
        """A message the old gateway sent from a LIN network onto a CAN bus: the zonal ECU of that bus gets it from the
        HPC on Ethernet (ETH->CAN) already now, so nothing changes on the zonal ECU when the HPC gets the LIN network
        (later)."""
        from ecucstudio.gateway import planner, zonal
        from ecucstudio.gateway.migration import tobe as tobe_
        from ecucstudio.gateway.topology.config import TopologyConfig
        from ecucstudio.gateway.topology.planner import make_topology_plan
        cfg, rep = zonal_config(DoorCtl=None)           # DoorCtl stays on BodyCAN (ZoneB)
        plan = tobe_.plan(cfg, rep)
        x = next(x for x in plan.legs if x.flow.message == "LinSwitch" and x.leg.node == "DoorCtl")
        self.assertEqual((x.case, [(s.ecu, s.action, s.message) for s in x.steps]),
                         (tobe_.ETH, [("ZoneB", tobe_.A_ETH_CAN, "BodyLinInfo")]))
        self.assertIn("at Central (LIN later)", x.text)
        cfg.path = os.path.join(self.tmp, "lin", "Zonal.json")
        os.makedirs(os.path.dirname(cfg.path))
        g = self.gen.generate(cfg, rep, plan, "", self.table, force=True)
        fr = g.frames["BodyCAN"]["BodyLinInfo"]
        self.assertEqual((fr.later, self.gen.gateway_text(fr, "ZoneB")), ("", "ETH->CAN (HPC) / CAN->CAN (table)"))
        t = TopologyConfig.load(g.network_path)
        bus = next(b for b in t.ecu("ZoneB").gateway.buses if b.dbc.endswith("BodyCAN.dbc"))
        self.assertNotIn("BodyLinInfo", bus.messages)                 # no override: routed as from the HPC
        t.target = "ZoneB"
        r = next(r for r in make_topology_plan(zonal.planning_config(t)).plans["ZoneB"].routes
                 if r.message.name == "BodyLinInfo" and r.direction == planner.ETH_TO_CAN)
        self.assertEqual((r.enabled, r.peers, planner.handled_by(r)), (True, ["Central"], planner.GATEWAY))
        # merged into a zonal ECU (Com RX on Ethernet): still later
        self.assertEqual(self.plan.legs[[i for i, x in enumerate(self.plan.legs) if x.flow.message == "LinSwitch"
                                         and x.leg.node == "DoorCtl"][0]].case, tobe_.LATER)

    def test_again_keeps_user_settings(self):
        from ecucstudio.gateway.topology.config import TopologyConfig
        folder = os.path.join(self.tmp, "again")
        g = self.gen.generate(self.cfg, self.rep, self.plan, folder, [], force=True)
        t = TopologyConfig.load(g.network_path)
        za = t.ecu("ZoneA")
        za.ip, za.gateway.base = "10.1.1.2", os.path.join(folder, "ZoneA.dpa")
        za.gateway.buses[0].messages["BattState"]["header_id"] = "0x1100"        # edited, still the generator's
        za.gateway.buses[0].messages["PwrToGw"] = {"enabled": False}             # the user's own
        za.gateway.buses[0].baudrate = 250000
        za.lin = [{"ldf": os.path.join(self.tmp, "body.ldf"), "name": "BodyLin", "channel": 2}]   # 2 Buses: LIN
        t.target = "ZoneB"
        t.save()
        g = self.gen.generate(self.cfg, self.rep, self.plan, folder, [], force=True)
        self.assertIn("ZonalNetwork.json existed: the settings made in the CAN Gateway window are kept", g.infos)
        t = TopologyConfig.load(g.network_path)
        za = t.ecu("ZoneA")
        self.assertEqual((za.ip, os.path.basename(za.gateway.base), t.target), ("10.1.1.2", "ZoneA.dpa", "ZoneB"))
        b = za.gateway.buses[0]
        self.assertEqual((b.baudrate, b.messages["PwrToGw"]), (250000, {"enabled": False}))
        self.assertNotIn("header_id", b.messages["BattState"])
        self.assertEqual([(x["name"], x["channel"]) for x in za.lin], [("BodyLin", 2)])     # the LIN bus stays

    def test_one_nm_message_per_bus(self):
        a = _dbc(os.path.join(self.tmp, "na.dbc"), "BusA", ["Ecu1", "GW_A"], [
            (0x100, "Ecu1Status", "Ecu1", "GW_A"), (0x500, "NM_Ecu1", "Ecu1", "GW_A"),
            (0x501, "NM_GwA", "GW_A", "Ecu1")])
        b = _dbc(os.path.join(self.tmp, "nb.dbc"), "BusB", ["Ecu2", "GW_B"], [
            (0x200, "Ecu2Status", "Ecu2", "GW_B"), (0x100, "Ecu1Status", "GW_B", "Ecu2"),
            (0x503, "NM_Ecu2", "Ecu2", "GW_B"), (0x502, "NM_GwB", "GW_B", "Ecu2")])
        cfg = MigrationConfig(dbcs=[a, b], gateways=["GW_A", "GW_B"], ethernet=[EthNode("Hpc", "hpc"),
                                                                                  EthNode("Zone1")])
        rep = cfg.analyze()
        olds = tobe.old_bus_names(rep)
        cfg.materialize(olds)
        cfg.bus("BusA", olds).ecu = "Zone1"
        cfg.remove_bus("BusB", olds)
        cfg.set_place(["Ecu2"], "bus:BusA")
        g = self.gen.generate(cfg, rep, tobe.plan(cfg, rep), os.path.join(self.tmp, "nm"), [], force=True)
        db = self.db_of(g, "BusA")
        self.assertEqual(db.nodes, ["Ecu1", "Ecu2", "Zone1"])
        self.assertEqual([(m.name, m.senders) for m in db.messages if m.name.startswith("NM_")],
                         [("NM_Ecu1", ["Ecu1"]), ("NM_GwA", ["Zone1"]), ("NM_Ecu2", ["Ecu2"])])
        self.assertEqual(self.msg(db, "NM_GwA").receivers, ["Ecu1", "Ecu2"])
        # routed to BusB before: direct now; GW_A received it: Zone1 sends it to the HPC
        self.assertEqual(self.msg(db, "Ecu1Status").receivers, ["Ecu2", "Zone1"])
        self.assertTrue(any("NM_GwB (from BusB) not written" in w for w in g.warnings), g.warnings)

    def test_new_bus_gets_the_nm_message_of_the_old_gateway(self):
        """A CAN bus added in tab 2 (no old bus): the zonal ECU sends the NM message of the old gateway of the bus its
        nodes come from, also when the old DBC names no receiver of it."""
        a = _dbc(os.path.join(self.tmp, "ma.dbc"), "BusA", ["Ecu1", "GW_A"], [
            (0x100, "Ecu1Status", "Ecu1", "GW_A"), (0x501, "NM_GwA", "GW_A", "Ecu1")])
        b = _dbc(os.path.join(self.tmp, "mb.dbc"), "BusB", ["Ecu2", "Ecu3", "GW_B"], [
            (0x200, "Ecu2Status", "Ecu2", "GW_B"), (0x503, "NM_Ecu2", "Ecu2", "GW_B"),
            (0x502, "NM_GwB", "GW_B", "Vector__XXX")])
        cfg = MigrationConfig(dbcs=[a, b], gateways=["GW_A", "GW_B"], ethernet=[EthNode("Hpc", "hpc"),
                                                                                  EthNode("Zone1")])
        rep = cfg.analyze()
        olds = tobe.old_bus_names(rep)
        cfg.materialize(olds)
        cfg.bus("BusA", olds).ecu = "Zone1"
        cfg.remove_bus("BusB", olds)
        cfg.add_bus("NewBus", "Zone1", "", olds)
        cfg.set_place(["Ecu2", "Ecu3"], "bus:NewBus")
        g = self.gen.generate(cfg, rep, tobe.plan(cfg, rep), os.path.join(self.tmp, "newnm"), [], force=True)
        db = self.db_of(g, "NewBus")
        self.assertEqual([(m.name, m.can_id, m.senders) for m in db.messages if m.name.startswith("NM_")],
                         [("NM_GwB", 0x502, ["Zone1"]), ("NM_Ecu2", 0x503, ["Ecu2"])])
        self.assertEqual(self.msg(db, "NM_GwB").receivers, ["Ecu2"])       # the NM node of the bus
        self.assertIn("CAN bus NewBus: Zone1 sends NM_GwB, the NM message of the old gateway on BusB", g.infos)
        self.assertEqual([m.senders for m in self.db_of(g, "BusA").messages if m.name == "NM_GwA"], [["Zone1"]])

    def test_everything_the_gateway_receives_goes_to_the_hpc(self):
        """The old gateway goes into the HPC: every message it received in the old network reaches the HPC, also one
        it only routed (its DBC does not list the gateway as receiver)."""
        a = _dbc(os.path.join(self.tmp, "ga.dbc"), "BusA", ["Ecu1", "Ecu3", "GW_A"], [
            (0x100, "Ecu1Status", "Ecu1", "Ecu3"), (0x101, "Ecu1Local", "Ecu1", "Ecu3")])
        b = _dbc(os.path.join(self.tmp, "gb.dbc"), "BusB", ["Ecu2", "GW_B"], [
            (0x100, "Ecu1Status", "GW_B", "Ecu2")])
        cfg = MigrationConfig(dbcs=[a, b], gateways=["GW_A", "GW_B"], ethernet=[EthNode("Hpc", "hpc"),
                                                                                  EthNode("Zone1")])
        rep = cfg.analyze()
        f = next(x for x in rep.flows if x.message == "Ecu1Status")
        self.assertEqual([(x.node, x.bus, x.uses) for x in f.legs()],
                         [("Ecu3", "BusA", False), ("Ecu2", "BusB", False), ("GW_A", "BusA", True)])
        local = next(x for x in rep.flows if x.message == "Ecu1Local")       # not routed, not received: no HPC
        self.assertEqual([x.node for x in local.legs()], ["Ecu3"])
        olds = tobe.old_bus_names(rep)
        cfg.materialize(olds)
        cfg.bus("BusA", olds).ecu = cfg.bus("BusB", olds).ecu = "Zone1"
        plan = tobe.plan(cfg, rep)
        x = next(x for x in plan.legs if x.flow.message == "Ecu1Status" and x.leg.node == "GW_A")
        self.assertEqual([(s.ecu, s.action, s.message) for s in x.steps],
                         [("Zone1", tobe.A_CAN_ETH, "Ecu1Status"), ("Hpc", tobe.A_RX_ETH, "Ecu1Status")])
        x = next(x for x in plan.legs if x.flow.message == "Ecu1Status" and x.leg.node == "Ecu2")
        self.assertEqual(x.case, tobe.CAN_CAN)

    def test_merged_receiver_in_third_zonal_ecu(self):
        cfg, rep = zonal_config(Telematics="merge:ZoneC")
        cfg.add_eth("ZoneC")
        g = self.gen.build(cfg, rep, tobe.plan(cfg, rep))
        self.assertEqual(g.frames["Chassis_CAN"]["SteerAngle"].eth_to, ["ZoneC"])
        self.assertFalse(any("by hand" in w for w in g.warnings), g.warnings)      # the CAN Gateway keeps ZoneC

    def test_nm_message_does_not_go_on_ethernet(self):
        """A node merged into another zonal ECU received an NM message on its old bus: no Com RX on Ethernet (NM is
        not routed), unlike an application message."""
        a = _dbc(os.path.join(self.tmp, "ea.dbc"), "BusA", ["Ecu1", "Ecu2", "GW_A"], [
            (0x100, "Ecu1Status", "Ecu1", "Ecu2"), (0x500, "NM_Ecu1", "Ecu1", "Ecu2")])
        cfg = MigrationConfig(dbcs=[a], gateways=["GW_A"], ethernet=[EthNode("Hpc", "hpc"), EthNode("Zone1"),
                                                                      EthNode("Zone2")])
        rep = cfg.analyze()
        olds = tobe.old_bus_names(rep)
        cfg.materialize(olds)
        cfg.bus("BusA", olds).ecu = "Zone1"
        cfg.set_place(["Ecu2"], "merge:Zone2")
        g = self.gen.build(cfg, rep, tobe.plan(cfg, rep))
        self.assertEqual((g.frames["BusA"]["Ecu1Status"].eth_to, g.frames["BusA"]["NM_Ecu1"].eth_to), (["Zone2"], []))
        self.assertEqual([(e.ecu, e.direction, e.message) for e in g.eth_com], [("Zone2", "RX", "Ecu1Status")])

    def db_of(self, g, bus):
        from ecucstudio.gateway import dbcread
        return dbcread.load(g.dbc_files[bus])

    def test_cli(self):
        from ecucstudio.gateway.cli import main
        p = os.path.join(self.tmp, "cli.json")
        MigrationConfig.from_dict(self.cfg.to_dict()).save(p)
        out = os.path.join(self.tmp, "cli_out")
        self.assertEqual(main(["migrate", "generate", p, "-o", out]), 1)          # problems: nothing written
        self.assertFalse(os.path.exists(out))
        self.assertEqual(main(["migrate", "generate", p, "-o", out, "--force"]), 0)
        self.assertTrue(os.path.isfile(os.path.join(out, "ZonalNetwork.json")))


def _hpc_io(path, rows, sheet="SWC_INF"):
    """A synthetic BSW IO list: a title row, an empty row, the header row, then *rows* (Type, Description, Status,
    TxEcu, RxEcu)."""
    wb = openpyxl.Workbook()
    wb.active.title = "Cover"
    ws = wb.create_sheet(sheet)
    ws.append(["Software IO list"])
    ws.append([])
    ws.append(["Port Interface", "Type", "Description", "DataType", "Min", "Max", "Unit", "Sender", "Interface Type",
               "SWC", "Status", "Receiver", "Checked", "TxEcu", "RxEcu"])
    for t, d, st, tx, rx in rows:
        ws.append([f"If_{d}", t, d, "uint8", 0, 255, "", "", "SenderReceiver", "AppSwc", st, "", "", tx, rx])
    wb.save(path)
    return path


HPC_IO_ROWS = [("CAN", "BrakePressed", "ADD", "Brake", "CGW"),     # BrakeInfo (TxEcu: not the gateway's PwrToGw)
               ("CAN", "BrakePressed", "ADD", "Brake", "CGW"),     # the same signal again: once
               ("CAN", "Angle", "DEL", "Steering", "CGW"),         # not used: SteerAngle no longer goes to the HPC
               ("CAN", "light", "add", "DoorCtl", "LampCtl"),      # DoorToLamp: the old gateway did not receive it
               ("CAN", "GwTime", "ADD", "CGW", ""),                # the old gateway's own message: the HPC sends it
               ("CAN", "NoSuchSignal", "ADD", "Brake", "CGW"),     # in no DBC file
               ("LIN", "SwPos", "ADD", "", ""),                    # LIN: not applied
               ("IoHwAb", "AdcValue", "ADD", "", "")]              # not a bus signal


@unittest.skipUnless(HAVE_CANTOOLS and HAVE_OPENPYXL, "cantools / openpyxl is not installed")
class HpcSoftwareTest(unittest.TestCase):
    """BSW IO list of the HPC software: the HPC gets only the messages with a signal its software uses."""

    @classmethod
    def setUpClass(cls):
        from ecucstudio.gateway import nodes as node_table
        from ecucstudio.gateway.migration import generate
        cls.gen = generate
        cls.tmp = tempfile.mkdtemp()
        cls.io = _hpc_io(os.path.join(cls.tmp, "io.xlsx"), HPC_IO_ROWS)
        cls.cfg, _rep = zonal_config()
        cls.cfg.hpc_io = cls.io
        cls.cfg.path = os.path.join(cls.tmp, "Zonal.json")
        cls.rep = cls.cfg.analyze()
        cls.plan = tobe.plan(cls.cfg, cls.rep)
        cls.table = [node_table.EthNode("Central", "", "10.0.0.1", 50000, "hpc"),
                     node_table.EthNode("ZoneA", "", "10.0.0.2", 50000, "zonal"),
                     node_table.EthNode("ZoneB", "", "10.0.0.3", 50000, "zonal")]
        cls.g = generate.generate(cls.cfg, cls.rep, cls.plan, "", cls.table, force=True, channels={"BODYCAN": 3})

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def leg(self, msg, node):
        return next(x for x in self.plan.legs if x.flow.message == msg and x.leg.node == node)

    def test_read(self):
        from ecucstudio.gateway.migration import appio
        app = appio.read(self.io)
        self.assertEqual((app.sheet, app.rows), ("SWC_INF", 8))
        self.assertEqual([(s.signal, s.kind, s.tx, s.rx, s.row) for s in app.signals][:2],
                         [("BrakePressed", "CAN", "Brake", ["CGW"], 4), ("BrakePressed", "CAN", "Brake", ["CGW"], 5)])
        self.assertEqual([s.signal for s in app.signals],
                         ["BrakePressed", "BrakePressed", "light", "GwTime", "NoSuchSignal", "SwPos", "AdcValue"])
        with self.assertRaisesRegex(ValueError, "has no sheet SWC_INF"):
            appio.read(_hpc_io(os.path.join(self.tmp, "other.xlsx"), HPC_IO_ROWS, sheet="Other"))

    def test_match(self):
        use = self.rep.hpc_use
        self.assertEqual(sorted(f.message for f in self.rep.flows if id(f) in use.flows), ["BrakeInfo", "DoorToLamp"])
        self.assertEqual((use.own, use.missing, use.other), (["GwTime"], ["NoSuchSignal"], ["SwPos"]))
        self.assertIn("HPC software (io.xlsx): 4 CAN signal(s) with status ADD -> 2 message(s) of the old network go "
                      "to the HPC; 1 not in the DBC files; 1 LIN signal(s) not applied", self.rep.infos)
        self.assertEqual(use.rows[0], ("BrakePressed", "CAN", "Brake", "CGW", "BrakeInfo (0x200)",
                                       "Brake @ Chassis_CAN", ""))

    def test_new_paths(self):
        for msg in ("SteerAngle", "BattState", "DoorState"):    # the old gateway received it, the software does not
            x = self.leg(msg, "CGW")
            self.assertEqual((x.case, x.steps, x.problem), (tobe.NOT_USED, [], ""))
        self.assertEqual(self.leg("BattState", "Radio").case, tobe.ETH)     # a node merged into the HPC: unchanged
        x = self.leg("BrakeInfo", "CGW")
        self.assertEqual((x.case, x.text), (tobe.ETH, "ZoneA: CAN->ETH from Chassis_CAN -> Central: Com RX "
                                                      "(HPC software: BrakePressed)"))
        x = self.leg("DoorToLamp", "CGW")                       # added: the old gateway did not receive it
        self.assertEqual((x.case, x.dst.ecu), (tobe.ETH, "Central"))
        self.assertIn("the old gateway did not receive it", x.text)
        self.assertEqual(self.leg("LampReq", "CGW").case, tobe.INTERNAL)
        self.assertEqual(self.leg("NM_Battery", "CGW").case, tobe.NOT_CONVERTED)
        self.assertEqual(self.plan.warnings[:2], [
            "1 CAN signal(s) of the HPC software (BSW IO list, status ADD) are in no DBC file of the old network: "
            "NoSuchSignal",
            "1 LIN signal(s) of the HPC software (BSW IO list, status ADD): not applied, the LIN frames go to the HPC "
            "as before"])

    def test_unreadable_list(self):
        cfg, _rep = zonal_config()
        cfg.hpc_io = os.path.join(self.tmp, "missing.xlsx")
        rep = cfg.analyze()
        self.assertIsNone(rep.hpc_use)
        self.assertTrue(any(p.startswith("BSW IO list of the HPC software: ") for p in rep.problems), rep.problems)
        self.assertTrue(any("cannot be read" in p for p in tobe.plan(cfg, rep).problems))

    def test_network_file(self):
        from ecucstudio.gateway import zonal
        from ecucstudio.gateway.topology.config import TopologyConfig
        from ecucstudio.gateway.topology.planner import make_topology_plan
        rows = {(r[0], r[3]): r for r in self.gen.frame_rows(self.g)}
        self.assertEqual(rows[("Chassis_CAN", "SteerAngle")][8], "CAN->ETH (ZoneB)")
        self.assertEqual(rows[("PowerCAN", "BattState")][8], "CAN->ETH (ZoneB, Central)")
        self.assertIn(("ZoneB", tobe.A_TX_ETH, "DoorToLamp"), [(e.ecu, e.action, e.message) for e in self.g.eth_com])
        t = TopologyConfig.load(self.g.network_path)
        bodies = {os.path.basename(b.dbc): b for e in t.ecus for b in e.gateway.buses}
        self.assertFalse(bodies["Chassis_CAN.dbc"].messages["SteerAngle"]["also_to_default_peer"])
        self.assertEqual(bodies["PowerCAN.dbc"].messages["BattState"]["eth_peers"], ["ZoneB", "Central"])
        t.target = "ZoneA"
        plan = make_topology_plan(zonal.planning_config(t))
        self.assertEqual(plan.errors, [])
        routes = {(r.direction, r.bus.name, r.message.name): r for r in plan.plans["ZoneA"].routes}
        self.assertEqual(routes[("CAN->ETH", "Chassis_CAN", "SteerAngle")].peers, ["ZoneB"])   # zone -> zone only
        self.assertEqual(routes[("CAN->ETH", "Chassis_CAN", "BrakeInfo")].peers, ["Central"])
        self.assertEqual(routes[("CAN->ETH", "PowerCAN", "BattState")].peers, ["ZoneB", "Central"])

    def test_report_and_config(self):
        from ecucstudio.gateway.migration import appio, report
        out = report.write_xlsx(self.rep, os.path.join(self.tmp, "flow.xlsx"), tobe=self.plan, cfg=self.cfg)
        wb = openpyxl.load_workbook(out, read_only=True)
        rows = list(wb["HPC software"].iter_rows(values_only=True))
        wb.close()
        self.assertEqual((rows[0], len(rows)), (appio.APP_COLUMNS, 5))
        os.makedirs(os.path.join(self.tmp, "sub"), exist_ok=True)
        p = os.path.join(self.tmp, "sub", "mig.json")
        cfg = MigrationConfig.from_dict(self.cfg.to_dict(), self.cfg.path)
        cfg.save(p)
        with open(p, encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["hpc_io"], "../io.xlsx")          # relative, as the other paths
        self.assertEqual(os.path.normcase(MigrationConfig.load(p).hpc_io_path()), os.path.normcase(self.io))


VLC_OLD = os.path.join(FIX, "vlc_old.arxml")            # converter output of the four old DBC files
ZONEB_IMPORT = os.path.join(FIX, "zoneb_import_paths.txt")   # converter paths of the new DBC files of ZoneB


@unittest.skipUnless(HAVE_CANTOOLS and HAVE_OPENPYXL, "cantools / openpyxl is not installed")
class EthComTest(unittest.TestCase):
    """Com PDUs on Ethernet of merged nodes: DoorCtl merged into ZoneC (a zonal ECU without CAN bus), Radio into
    ZoneB (whose gateway also routes DoorState from ZoneC to LampCtl on BodyCAN)."""

    @classmethod
    def setUpClass(cls):
        from ecucstudio.gateway import nodes as node_table
        from ecucstudio.gateway import zonal
        from ecucstudio.gateway.migration import generate
        from ecucstudio.gateway.topology.config import TopologyConfig
        from ecucstudio.gateway.topology.planner import make_topology_plan
        cls.tmp = tempfile.mkdtemp()
        cfg, rep = zonal_config(DoorCtl="merge:ZoneC", Radio="merge:ZoneB")
        cfg.ethernet.append(EthNode("ZoneC"))
        cfg.path = os.path.join(cls.tmp, "Zonal.json")
        plan = tobe.plan(cfg, rep)
        table = [node_table.EthNode(n, "", f"10.0.0.{i + 1}", 50000, r) for i, (n, r) in enumerate(
            [("Central", "hpc"), ("ZoneA", "zonal"), ("ZoneB", "zonal"), ("ZoneC", "zonal")])]
        cls.g = generate.generate(cfg, rep, plan, "", table, force=True, channels={"POWERCAN": 5, "BODYCAN": 3})
        cls.t = TopologyConfig.load(cls.g.network_path)
        cls.tp = {}
        for target in ("ZoneB", "ZoneC"):
            t = TopologyConfig.load(cls.g.network_path)
            t.target = target
            cls.tp[target] = make_topology_plan(zonal.planning_config(t, {}), {}, {})
        with open(ZONEB_IMPORT, encoding="utf-8") as fh:
            cls.zoneb_import = {x.strip() for x in fh if x.startswith("/")}

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def com_plan(self, target, t=None):
        from ecucstudio.gateway import ethcom
        return ethcom.make_com_plan(t or self.t, self.tp[target], target, {}, converter_output=VLC_OLD,
                                    external=self.zoneb_import if target == "ZoneB" else set())

    def test_import_paths_are_the_ecu_extract(self):
        """The fixture is what the converter gives for ZoneB as DaVinci runs it (DBCs + .vsde, ECU extract)."""
        from ecucstudio.gateway import ethcom, vsde
        from ecucstudio.gateway.ethdb import vlc
        from ecucstudio.gateway.writer import extension_data
        if not vlc.find():
            self.skipTest("the Vector DBC converter is not installed")
        own = self.tp["ZoneB"].plans["ZoneB"]
        self.assertEqual({vsde.converter_ecu(b) for b in own.buses}, {"ZoneB"})
        with tempfile.TemporaryDirectory() as d, mock.patch.object(vlc, "cache_dir", lambda: d):
            paths = ethcom.imported_paths([b.dbc for b in self.t.ecu("ZoneB").gateway.buses], {}, None, "ZoneB",
                                          extension_data(own))
        self.assertEqual(paths, self.zoneb_import)
        self.assertNotIn("/ISignal/DoorOpen_oDoorState_oBodyCAN", paths)     # fed from Ethernet: Com does not send it

    def test_rows_in_network_file(self):
        from ecucstudio.gateway import ethcom, zonal
        self.assertEqual(ethcom.com_ecus(self.t), ["ZoneB", "ZoneC"])
        rows = {(r["direction"], r["message"]): r for r in ethcom.rows_of(self.t, "ZoneC")}
        self.assertEqual(sorted(rows), [("RX", "BattState"), ("RX", "GwOwnBody"), ("TX", "DoorState"),
                                        ("TX", "DoorToLamp"), ("TX", "GwBodyInfo")])
        self.assertEqual((rows[("RX", "BattState")]["peers"], rows[("RX", "BattState")]["bus"]), (["ZoneA"],
                                                                                                    "PowerCAN"))
        # CAN id, length and channel id (of the new bus made from the old bus): for the header ids
        self.assertEqual([rows[("RX", "BattState")].get(k) for k in ("can_id", "length", "channel")],
                         ["0x100", 8, 5])
        self.assertNotIn("channel", rows[("TX", "GwBodyInfo")])           # InfoCAN: no bus, no channel id
        self.assertEqual(rows[("RX", "GwOwnBody")]["peers"], ["Central"])          # the old gateway's own message
        self.assertEqual(rows[("TX", "DoorState")]["nodes"], ["DoorCtl"])
        self.assertEqual((rows[("TX", "GwBodyInfo")]["bus"], rows[("TX", "GwBodyInfo")]["peers"]),
                         ("InfoCAN", ["ZoneB"]))          # built by the old gateway: ZoneB takes it as it is
        self.assertIn("built by the old gateway from signals of DoorState", rows[("TX", "GwBodyInfo")]["note"])
        # LampReq: Radio (merged into ZoneB) sends it and the old gateway received it (DBC): to the HPC
        self.assertEqual(sorted((r["direction"], r["message"], r["peers"][0]) for r in ethcom.rows_of(self.t, "ZoneB")),
                         [("RX", "BattState", "ZoneA"), ("RX", "DoorState", "ZoneC"), ("TX", "LampReq", "Central")])
        self.assertEqual([os.path.basename(p) for p in self.t.com_dbcs],
                         ["power.dbc", "chassis.dbc", "info.dbc", "body.dbc"])
        # the window: ZoneC (no CAN bus) can be generated, into a file of its own
        self.assertEqual(os.path.basename(zonal.default_output(self.t, "ZoneC")), "ZoneC_EthCom.arxml")
        self.assertEqual(os.path.basename(zonal.default_output(self.t, "ZoneB")), "ZoneB_Gateway.arxml")
        t = self.t
        old = t.target
        t.target = "ZoneC"
        try:
            self.assertEqual(zonal.missing(t), "")
        finally:
            t.target = old
        self.assertIn("Com PDU(s) on Ethernet of merged nodes (ZoneB, ZoneC)", " ".join(self.g.infos))
        self.assertIn("ZoneC has no CAN bus", " ".join(self.g.infos))

    def test_gateway_of_the_others_matches(self):
        # what ZoneC's Com sends, ZoneB takes from ZoneC (ETH -> CAN); what it receives, ZoneA sends to it
        p = self.tp["ZoneB"]
        zb = {(r.direction, r.message.name): r for r in p.plans["ZoneB"].enabled_routes}
        self.assertEqual(zb[("ETH->CAN", "DoorState")].peers, ["ZoneC"])
        self.assertEqual(zb[("ETH->CAN", "GwBodyInfo")].peers, ["ZoneC"])
        za = {(r.direction, r.message.name): r for r in p.plans["ZoneA"].enabled_routes}
        self.assertIn("ZoneC", za[("CAN->ETH", "BattState")].peers)
        self.assertIn("ZoneB", za[("CAN->ETH", "BattState")].peers)
        self.assertNotIn("ZoneC", p.plans)          # no CAN bus: an Ethernet node for the gateway planner

    def test_plan_without_can_bus(self):
        cp = self.com_plan("ZoneC")
        self.assertEqual((cp.errors, cp.warnings), ([], []))
        rows = {(r.direction, r.name): r for r in cp.enabled_rows}
        self.assertEqual(len(rows), 5)
        self.assertEqual(cp.ids[("RX", "BattState")], {"ZoneA": 0x00050100})     # as ZoneA sends it (PowerCAN)
        self.assertEqual(rows[("RX", "BattState")].header_note, "as ZoneA sends it (CAN->ETH)")
        self.assertEqual(rows[("RX", "BattState")].bus, "PowerCAN")             # the frame ZoneA routes
        self.assertEqual(cp.ids[("TX", "DoorState")], {"Central": 0x00030300, "ZoneB": 0x00030300})  # old BodyCAN
        self.assertEqual(rows[("TX", "DoorState")].members, ["DoorCtl"])
        self.assertTrue(rows[("TX", "GwBodyInfo")].whole)      # no merged node sends it in the old DBC
        self.assertEqual(cp.ids[("RX", "GwOwnBody")], {"Central": 0x00030330})   # from the HPC: channel of BodyCAN
        self.assertEqual(cp.shared, {})

    def test_file_without_can_bus(self):
        from ecucstudio.arxml import q
        from ecucstudio.gateway import ethcom
        from ecucstudio.gateway.base import Base
        cp = self.com_plan("ZoneC")
        res = ethcom.generate_alone(cp, os.path.join(self.tmp, "ZoneC_EthCom.arxml"))
        b = Base(res.output)
        self.assertEqual(b.ecus(), ["/Topology/HardwareComponents/ZoneC"])
        pdus = sorted(p.rsplit("/", 1)[-1] for p in b.of_type("I-SIGNAL-I-PDU"))
        self.assertEqual(pdus, ["BattState_oPowerCAN", "DoorState_oBodyCAN", "DoorToLamp_oBodyCAN",
                                "GwBodyInfo_oInfoCAN", "GwOwnBody_oBodyCAN"])
        ids = {b.el(p).findtext(q("HEADER-ID")) for p in b.of_type("SO-CON-I-PDU-IDENTIFIER")}
        self.assertEqual(ids, {str(x) for x in (0x00050100, 0x00030330, 0x00030300, 0x00030340, 0x400)})  # InfoCAN: none
        conns = sorted(p.rsplit("/", 1)[-1] for p in b.of_type("STATIC-SOCKET-CONNECTION"))
        self.assertEqual(conns, ["SC_ZoneC_Central", "SC_ZoneC_ZoneA", "SC_ZoneC_ZoneB"])
        ports = {b.el(p).findtext(q("TCP-UDP-CONFIG") + "/" + q("UDP-TP") + "/" + q("UDP-TP-PORT") + "/" +
                                  q("PORT-NUMBER")) for p in b.of_type("SOCKET-ADDRESS")} - {None}
        self.assertTrue(ports <= {"50000"}, ports)
        self.assertIn("/Signal/DoorOpen", b.of_type("SYSTEM-SIGNAL"))          # names of the old DBC import

    def test_gateway_file_with_com(self):
        from ecucstudio.arxml import q
        from ecucstudio.gateway import ethcom
        from ecucstudio.gateway.base import Base
        from ecucstudio.gateway.topology.writer import generate_topology
        cp = self.com_plan("ZoneB")
        self.assertEqual(cp.errors, [])
        self.assertEqual(sorted(cp.shared), ["DoorState"])          # one PDU with the gateway route from ZoneC
        self.assertEqual(cp.ids[("RX", "DoorState")], {"ZoneC": 0x00030300})
        tp = self.tp["ZoneB"]
        res = generate_topology(tp, ["ZoneB"], {"ZoneB": ethcom.gateway_writer(cp)})[0][1]
        b = Base(res.output)
        pdus = sorted(p.rsplit("/", 1)[-1] for p in b.of_type("I-SIGNAL-I-PDU"))
        self.assertIn("BattState_oPowerCAN", pdus)                   # copied: not in ZoneB's DBC import
        self.assertNotIn("DoorState_oBodyCAN", pdus)                # the DBC import has it
        # DoorState is fed from Ethernet (Com of ZoneB does not send it, .vsde): DaVinci's ECU extract of ZoneB has no
        # signals of it, so they are copied too
        self.assertEqual(sorted(b.of_type("SYSTEM-SIGNAL")),
                         ["/Signal/BattSoc", "/Signal/BattVolt", "/Signal/DoorLocked", "/Signal/DoorOpen"])
        eth_pdu = next(p for p in b.of_type("I-SIGNAL-I-PDU") if p.endswith("/DoorState_oBodyCAN_Eth"))
        path = f"{q('I-SIGNAL-TO-PDU-MAPPINGS')}/{q('I-SIGNAL-TO-I-PDU-MAPPING')}"     # schema names
        maps = [m.findtext(q("SHORT-NAME")) for m in b.el(eth_pdu).findall(path)]
        self.assertEqual(sorted(maps), ["DoorLocked", "DoorOpen"])      # Com receives the gateway's PDU
        sig_refs = {r.text for r in b.el(eth_pdu).iter(q("I-SIGNAL-REF"))}
        self.assertEqual(sig_refs, {"/ISignal/DoorLocked_oDoorState_oBodyCAN", "/ISignal/DoorOpen_oDoorState_oBodyCAN"})
        # one socket per node: the Com PDU from ZoneA uses the gateway's connection to ZoneA
        conns = {p.rsplit("/", 1)[-1]: p for p in b.of_type("STATIC-SOCKET-CONNECTION")}
        to_a = b.el(conns["SA_ZoneB_CanGw_to_SA_ZoneA_CanGw"])
        id_refs = [r.text.rsplit("/", 1)[-1] for r in to_a.iter(q("SO-CON-I-PDU-IDENTIFIER-REF"))]
        self.assertTrue(any(x.startswith("PT_BattState") for x in id_refs), id_refs)
        ports = [p.rsplit("/", 1)[-1] for p in b.of_type("I-SIGNAL-PORT")]
        self.assertIn("SP_BattSoc_oBattState_Rx", ports)
        groups = [p.rsplit("/", 1)[-1] for p in b.of_type("I-SIGNAL-I-PDU-GROUP")]
        self.assertTrue(groups and all("_Eth_" in g or "_oPowerCAN_" in g for g in groups), groups)
        # the DBC converter's SYSTEM as a skeleton lists the file's elements, also the Com PDUs and their signals:
        # DaVinci Developer's data mapping lists only signals of the system (Create Port(s) From Signal(s))
        self.assertEqual(b.of_type("SYSTEM"), ["/VehicleProject/System"])
        fibex = set(b.refs(b.el("/VehicleProject/System"), "FIBEX-ELEMENT-REF"))
        self.assertIn(next(p for p in b.of_type("I-SIGNAL-I-PDU") if p.endswith("/BattState_oPowerCAN")), fibex)
        self.assertIn(eth_pdu, fibex)
        self.assertTrue({"/ISignal/DoorLocked_oDoorState_oBodyCAN", "/ISignal/DoorOpen_oDoorState_oBodyCAN"} <= fibex,
                        fibex)
        self.assertTrue(all(p in b.by_path for p in fibex), fibex)
        # the generation can be repeated (regeneration keeps the names)
        res2 = generate_topology(tp, ["ZoneB"], {"ZoneB": ethcom.gateway_writer(self.com_plan("ZoneB"))})[0][1]
        with open(res.output, "rb") as a, open(res2.output, "rb") as c:
            self.assertEqual(a.read(), c.read())

    def test_com_tx_pdu_collection(self):
        """PDU collection (SoAd nPdu) of the ECU also for the Com TX PDUs of its merged nodes, as for its gateway's CAN
        -> ETH PDUs: collected (or immediate: chosen in the Com row of the network file / by the mode), the socket gets
        buffer and timeout also when only Com PDUs are collected (ZoneB's gateway sends none here); RX: nothing."""
        from ecucstudio.arxml import q
        from ecucstudio.gateway import ethcom, paths, zonal
        from ecucstudio.gateway.base import Base
        from ecucstudio.gateway.topology.config import TopologyConfig
        from ecucstudio.gateway.topology.planner import make_topology_plan
        from ecucstudio.gateway.topology.writer import generate_topology

        def plan(target, immediate=""):
            t = TopologyConfig.load(self.g.network_path)
            col = t.ecu(target).gateway.ethernet.collection
            col.enabled, col.timeout_ms, col.buffer = True, 5, 1400
            for row in t.ecu(target).com:
                if row["message"] == immediate:
                    row["eth_send"] = "immediate"
            t.target = target
            tp = make_topology_plan(zonal.planning_config(t, {}), {}, {})
            return tp, ethcom.make_com_plan(t, tp, target, {}, converter_output=VLC_OLD,
                                            external=self.zoneb_import if target == "ZoneB" else set())

        def collection(b, msg):             # the Com PDU's header id (PDU triggering PT_<message>)
            el = next(b.el(p) for p in b.of_type("SO-CON-I-PDU-IDENTIFIER")
                      if (b.el(p).findtext(q("PDU-TRIGGERING-REF")) or "").endswith(f"/PT_{msg}"))
            return (el.findtext(q("PDU-COLLECTION-SEMANTICS")), el.findtext(q("PDU-COLLECTION-TRIGGER")),
                    el.findtext(q("PDU-COLLECTION-PDU-TIMEOUT")))

        def socket_buffers(b):
            return [b.el(p).findtext(q("PDU-COLLECTION-MAX-BUFFER-SIZE")) for p in b.of_type("SOCKET-ADDRESS")
                    if b.el(p).find(q("CONNECTOR-REF")) is not None]
        # ZoneC (no CAN bus): a file of its own
        tp, cp = plan("ZoneC", immediate="GwBodyInfo")
        self.assertEqual(cp.errors, [])
        sends = {(r.direction, r.name): label for r, label in zip(cp.rows, (v[12] for v in ethcom.row_values(cp)))}
        self.assertEqual(sends, {("RX", "BattState"): "", ("RX", "GwOwnBody"): "", ("TX", "DoorState"): "collect <= 5 ms",
                                 ("TX", "DoorToLamp"): "collect <= 5 ms", ("TX", "GwBodyInfo"): "immediate (chosen)"})
        self.assertTrue(any(x.startswith("PDU collection of the Com PDUs to ZoneB: 3 PDUs (1 sent at once)")
                            for x in cp.infos), cp.infos)
        b = Base(ethcom.generate_alone(cp, os.path.join(self.tmp, "ZoneC_col.arxml")).output)
        self.assertEqual(collection(b, "DoorState"), ("QUEUED", "NEVER", "0.005"))
        self.assertEqual(collection(b, "GwBodyInfo"), ("QUEUED", "ALWAYS", None))
        self.assertEqual(collection(b, "BattState"), (None, None, None))         # RX
        self.assertIn("1400", socket_buffers(b))
        # ZoneB: its gateway file; only the Com TX LampReq is collected
        tp, cp = plan("ZoneB")
        self.assertEqual((tp.errors, cp.errors), ([], []))
        self.assertFalse(any(r.eth_send for r in tp.plans["ZoneB"].enabled_routes))
        self.assertEqual([r.eth_send for r in cp.enabled_rows if r.direction == "TX"], ["collect"])
        res = generate_topology(tp, ["ZoneB"], {"ZoneB": ethcom.gateway_writer(cp)})[0][1]
        b = Base(res.output)
        self.assertEqual(collection(b, "LampReq"), ("QUEUED", "NEVER", "0.005"))
        self.assertIn("1400", socket_buffers(b))
        rep = paths.report_of_topology(tp, {"ZoneB": cp})
        lamp = next(dict(zip(paths.COM_COLUMNS, r)) for r in rep.com if r[4] == "LampReq")
        self.assertEqual(lamp["ETH send"], "collect <= 5 ms")

    def test_contract_lists_the_com_pdus(self):
        """The contract (every Ethernet PDU of the network, for the other Ethernet nodes) lists the Com PDUs that are
        PDUs of their own: a Com TX (Bus "Com TX (<old bus>)"), a Com RX the sender sends only for it (Receiver bus
        "Com RX (<old bus>)/<message>"); a Com PDU that is the PDU of a gateway route is listed once. The Com rows of
        the ECUs not generated now stay in the file."""
        import csv
        from ecucstudio.gateway.topology.writer import contract_rows, write_contract
        cps = {n: self.com_plan(n) for n in ("ZoneB", "ZoneC")}
        tp = self.tp["ZoneB"]
        rows = contract_rows(tp, cps)
        com = {(r[0], r[8], r[2]): r for r in rows if r[1].startswith("Com TX") or r[10].startswith("Com RX")}
        self.assertEqual(sorted(com), [("Central", "ZoneC", "GwOwnBody"), ("ZoneB", "Central", "LampReq"),
                                       ("ZoneC", "Central", "DoorState")])
        self.assertEqual(com[("ZoneC", "Central", "DoorState")][1:7],
                         ("Com TX (BodyCAN)", "DoorState", "0x300", 2, "DoorState_oBodyCAN", "0x00030300"))
        self.assertEqual(com[("Central", "ZoneC", "GwOwnBody")][10], "Com RX (BodyCAN)/GwOwnBody")
        self.assertEqual(com[("Central", "ZoneC", "GwOwnBody")][6], "0x00030330")
        # DoorState ZoneC -> ZoneB: the gateway route's PDU (Com RX of ZoneB on it, Com TX of ZoneC): one row
        self.assertEqual(len([r for r in rows if (r[0], r[8], r[2]) == ("ZoneC", "ZoneB", "DoorState")]), 1)
        path = os.path.join(self.tmp, "contract_test.csv")
        write_contract(tp, path, cps)
        write_contract(tp, path, {"ZoneB": cps["ZoneB"]})       # only ZoneB now: the rows of ZoneC's Com stay
        with open(path, newline="", encoding="utf-8-sig") as fh:
            again = {(r[0], r[8], r[2]) for r in list(csv.reader(fh, delimiter=";"))[1:]
                     if r[1].startswith("Com TX") or r[10].startswith("Com RX")}
        self.assertEqual(again, set(com))

    def test_com_rx_from_a_gateway_route_takes_its_header_id(self):
        """A Com RX that another zonal ECU's gateway route sends (CAN -> ETH): the PDU of that route, its header id
        (channel id of the bus it comes from), also when the Com copy is of another old bus (another channel id)."""
        from ecucstudio.gateway import zonal
        from ecucstudio.gateway.topology.config import TopologyConfig
        from ecucstudio.gateway.topology.planner import make_topology_plan
        t = TopologyConfig.load(self.g.network_path)
        row = next(r for r in t.ecu("ZoneC").com if r["message"] == "BattState")
        row["channel"] = 9
        t.target = "ZoneC"
        tp = make_topology_plan(zonal.planning_config(t, {}), {}, {})
        self.assertEqual(tp.com_ids[("ZoneA", "ZoneC", "BattState")],
                         (0x00050100, "as ZoneA sends it (CAN->ETH)"))        # PowerCAN, not the channel 9

    def steer_network(self):
        """Steering merged into ZoneA (which has its old bus Chassis_CAN) sends SteerAngle; the old gateway routed it
        to BodyCAN (now ZoneB) and received it (now the HPC): (network file, its SteerAngle Com row)."""
        from ecucstudio.gateway import nodes as node_table
        from ecucstudio.gateway.migration import generate
        from ecucstudio.gateway.topology.config import TopologyConfig
        cfg, rep = zonal_config(Steering="merge:ZoneA")
        cfg.path = os.path.join(self.tmp, "Steer", "Zonal.json")
        os.makedirs(os.path.dirname(cfg.path), exist_ok=True)
        table = [node_table.EthNode(n, "", f"10.0.0.{i + 1}", 50000, r) for i, (n, r) in enumerate(
            [("Central", "hpc"), ("ZoneA", "zonal"), ("ZoneB", "zonal")])]
        g = generate.generate(cfg, rep, tobe.plan(cfg, rep), "", table, force=True,
                              channels={"POWERCAN": 5, "BODYCAN": 3, "CHASSISCAN": 2})
        t = TopologyConfig.load(g.network_path)
        return t, next(r for r in t.ecu("ZoneA").com if r["message"] == "SteerAngle")

    def test_com_tx_has_one_header_id_for_every_receiver(self):
        """Header id rule v3: ZoneA's Com sends one Com PDU (the copy of BodyCAN ZoneB needs) to ZoneB and the HPC,
        with one header id: the channel of the old bus the message itself was sent on (Chassis_CAN), for both - no
        other channel for one receiver (the "peer_channels" of rule v2)."""
        from ecucstudio.gateway import ethcom, zonal
        from ecucstudio.gateway.topology.planner import make_topology_plan
        from ecucstudio.gateway.topology.writer import contract_rows
        t, row = self.steer_network()
        self.assertEqual((row["direction"], row["bus"], row["channel"], row["peers"]),
                         ("TX", "BodyCAN", 2, ["ZoneB", "Central"]))
        self.assertNotIn("peer_channels", row)
        t.target = "ZoneA"
        tp = make_topology_plan(zonal.planning_config(t, {}), {}, {})
        self.assertEqual(tp.errors, [])
        self.assertEqual(tp.com_ids[("ZoneA", "ZoneB", "SteerAngle")][0], 0x00020210)
        self.assertEqual(tp.com_ids[("ZoneA", "Central", "SteerAngle")][0], 0x00020210)
        self.assertFalse(any("peer_channels" in w for w in tp.warnings), tp.warnings)
        cp = ethcom.make_com_plan(t, tp, "ZoneA", {}, converter_output=VLC_OLD, external=set())
        self.assertEqual(cp.ids[("TX", "SteerAngle")], {"ZoneB": 0x00020210, "Central": 0x00020210})
        rows = {(r[0], r[8], r[2]): r[6] for r in contract_rows(tp, {"ZoneA": cp})}
        self.assertEqual((rows[("ZoneA", "ZoneB", "SteerAngle")], rows[("ZoneA", "Central", "SteerAngle")]),
                         ("0x00020210", "0x00020210"))

    def test_network_file_of_rule_v2_gets_one_header_id(self):
        """A network file of rule v2: the Com row has the channel of the copy (BodyCAN, 3) and "peer_channels" for the
        HPC (Chassis_CAN, 2). The HPC's channel is the one of rule v3, for every receiver; a warning lists the
        receivers whose header id changes (the files of both ends have to be made again)."""
        from ecucstudio.gateway import zonal
        from ecucstudio.gateway.topology.planner import make_topology_plan
        t, row = self.steer_network()
        row["channel"], row["peer_channels"] = 3, {"Central": 2}
        t.target = "ZoneA"
        tp = make_topology_plan(zonal.planning_config(t, {}), {}, {})
        self.assertEqual(tp.errors, [])
        self.assertEqual(tp.com_ids[("ZoneA", "ZoneB", "SteerAngle")][0], 0x00020210)
        self.assertEqual(tp.com_ids[("ZoneA", "Central", "SteerAngle")][0], 0x00020210)
        self.assertTrue(any("peer_channels" in w and "ZoneA -> ZoneB SteerAngle (channel 3 -> 2)" in w
                            for w in tp.warnings), tp.warnings)

    def test_message_built_by_the_old_gateway_has_the_channel_of_its_own_bus(self):
        """Header id rule v3 for a Com TX: the old bus the message itself was sent on. GwBodyInfo was built by the old
        gateway from signals of DoorState (BodyCAN) and sent on InfoCAN: the channel of InfoCAN, not the one of the
        bus DoorCtl (merged into ZoneC) sent DoorState on - two messages with one CAN id from two old buses must not
        get one header id."""
        from ecucstudio.gateway import nodes as node_table
        from ecucstudio.gateway.migration import generate
        from ecucstudio.gateway.topology.config import TopologyConfig
        cfg, rep = zonal_config(DoorCtl="merge:ZoneC", Radio="merge:ZoneB")
        cfg.ethernet.append(EthNode("ZoneC"))
        cfg.path = os.path.join(self.tmp, "Built", "Zonal.json")
        os.makedirs(os.path.dirname(cfg.path), exist_ok=True)
        table = [node_table.EthNode(n, "", f"10.0.0.{i + 1}", 50000, r) for i, (n, r) in enumerate(
            [("Central", "hpc"), ("ZoneA", "zonal"), ("ZoneB", "zonal"), ("ZoneC", "zonal")])]
        g = generate.generate(cfg, rep, tobe.plan(cfg, rep), "", table, force=True,
                              channels={"POWERCAN": 5, "BODYCAN": 3, "INFOCAN": 7})
        rows = {(r["direction"], r["message"]): r for r in TopologyConfig.load(g.network_path).ecu("ZoneC").com}
        self.assertEqual((rows[("TX", "GwBodyInfo")]["bus"], rows[("TX", "GwBodyInfo")]["channel"]), ("InfoCAN", 7))
        self.assertEqual((rows[("TX", "DoorState")]["bus"], rows[("TX", "DoorState")]["channel"]), ("BodyCAN", 3))

    def test_com_rx_with_a_layout_clash_is_a_pdu_of_its_own(self):
        """The topology plan decides whether a Com RX is on the gateway's PDU (TopologyPlan.com_shared, the layout
        rule). Not on it (a clash): a PDU of its own, with the header id the topology plan chose (<channel id><CAN
        id>); without one the header id is twice on the link (error)."""
        tp = self.tp["ZoneB"]
        self.assertIn(("ZoneB", "DoorState"), tp.com_shared)
        shared, notes = dict(tp.com_shared), dict(tp.com_notes)
        try:
            tp.com_shared.pop(("ZoneB", "DoorState"))
            tp.com_notes[("ZoneB", "DoorState")] = "a PDU of its own, not the one of BodyCAN/DoorState: signal layout clash"
            cp = self.com_plan("ZoneB")
            self.assertEqual(cp.shared, {})
            row = next(r for r in cp.rows if r.name == "DoorState")
            self.assertTrue(any(n.startswith("a PDU of its own") for n in row.notes), row.notes)
            self.assertTrue(any("0x00030300 twice on the link ZoneC -> ZoneB" in e and "(Com RX)" in e
                                and "(gateway BodyCAN)" in e for e in cp.errors), cp.errors)
            tp.com_ids[("ZoneC", "ZoneB", "DoorState")] = (0x00090300, "channel 9 + CAN id")
            cp = self.com_plan("ZoneB")
            self.assertEqual(cp.errors, [])
            self.assertEqual(cp.ids[("RX", "DoorState")], {"ZoneC": 0x00090300})
        finally:
            tp.com_shared.clear()
            tp.com_shared.update(shared)
            tp.com_notes.clear()
            tp.com_notes.update(notes)
            tp.com_ids.pop(("ZoneC", "ZoneB", "DoorState"), None)

    def test_report_of_every_ecu(self):
        """The message report of the whole network has a section for the Com PDUs on Ethernet of every ECU."""
        from ecucstudio.gateway import paths
        cps = {"ZoneB": self.com_plan("ZoneB"), "ZoneC": self.com_plan("ZoneC")}
        rep = paths.report_of_topology(self.tp["ZoneC"], cps)
        rows = {(r[0], r[2], r[4]): r for r in rep.com}
        door = rows["ZoneC", "Com TX (ETH)", "DoorState"]
        self.assertEqual(dict(zip(paths.COM_COLUMNS, door))["Peer"], "Central, ZoneB")
        self.assertEqual(dict(zip(paths.COM_COLUMNS, door))["Header ID"], "0x00030300")
        self.assertIn(("ZoneB", "Com RX (ETH)", "BattState"), rows)
        stem = os.path.join(self.tmp, "every")
        html_path, csv_path = paths.write_report(rep, stem)
        for f in (html_path, csv_path):
            with open(f, encoding="utf-8-sig") as fh:
                self.assertIn("Com PDUs on Ethernet", fh.read())

    def test_search_by_signal(self):
        from ecucstudio.gateway.migration import asis
        cfg, rep = zonal_config()
        f = next(x for x in rep.flows if x.message == "DoorState")
        self.assertEqual(sorted(asis.flow_signals(rep, f)), ["DoorLocked", "DoorOpen"])

    def test_switched_off_and_kept(self):
        from ecucstudio.gateway import ethcom
        from ecucstudio.gateway.migration import generate
        from ecucstudio.gateway.topology.config import TopologyConfig
        t = TopologyConfig.load(self.g.network_path)
        row = next(r for r in t.ecu("ZoneC").com if r["message"] == "DoorToLamp")
        row["enabled"] = False
        cp = self.com_plan("ZoneC", t)
        self.assertNotIn("DoorToLamp", [r.name for r in cp.enabled_rows])
        self.assertIn("DoorToLamp", [r.name for r in cp.rows])
        self.assertEqual(ethcom.row_values(cp)[[r.name for r in cp.rows].index("DoorToLamp")][0], "Off")
        p = os.path.join(self.tmp, "kept.json")
        t.save(p)
        t2 = TopologyConfig.load(self.g.network_path)
        generate.keep_user_settings(t2, p)
        self.assertEqual([r.get("enabled") for r in t2.ecu("ZoneC").com if r["message"] == "DoorToLamp"], [False])

    def test_header_id_twice_on_a_link(self):
        from ecucstudio.gateway.topology.config import TopologyConfig
        t = TopologyConfig.load(self.g.network_path)
        t.ecu("ZoneB").com.append({"message": "SteerAngle", "direction": "RX", "bus": "BodyCAN", "peers": ["ZoneC"],
                                   "nodes": ["Radio"]})
        cp = self.com_plan("ZoneB", t)
        # SteerAngle (0x210) is fine; a second PDU with DoorState's id from ZoneC is not
        self.assertEqual(cp.errors, [])
        t.ecu("ZoneB").com.append({"message": "LampReq", "direction": "RX", "bus": "InfoCAN", "peers": ["ZoneC"],
                                   "nodes": ["Radio"]})
        cp = self.com_plan("ZoneB", t)
        lamp = next((r for r in cp.rows if r.name == "LampReq"), None)
        if lamp is not None and lamp.message.can_id == 0x300:      # pragma: no cover - fixture dependent
            self.assertTrue(any("twice on the link ZoneC -> ZoneB" in e for e in cp.errors))


@unittest.skipUnless(HAVE_CANTOOLS and HAVE_OPENPYXL, "cantools / openpyxl is not installed")
class ChannelIdTest(unittest.TestCase):
    """The channel ids of the whole network (rule R-HID-07, REQ-MIG-ZN-11 / ZN-12) and the header id of what a bus
    not made from an old bus sends (rule v3): ZoneB_Extra (a new bus) carries TeleStatus (0x110) of Telematics, which
    was on InfoCAN (removed: an old bus without new bus)."""
    ALL = {"POWERCAN": 5, "BODYCAN": 3, "CHASSISCAN": 2, "ZONEBEXTRA": 9}

    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def config(self):
        cfg, rep = zonal_config()
        cfg.path = os.path.join(self.tmp, "Zonal.json")
        return cfg, rep

    def generate(self, cfg, rep, channels, force=True, folder=""):
        from ecucstudio.gateway import nodes as node_table
        from ecucstudio.gateway.migration import generate
        table = [node_table.EthNode(n, "", f"10.0.0.{i + 1}", 50000, r) for i, (n, r) in enumerate(
            [("Central", "hpc"), ("ZoneA", "zonal"), ("ZoneB", "zonal")])]
        return generate.generate(cfg, rep, tobe.plan(cfg, rep), folder, table, force=force, channels=channels)

    def test_bus_not_made_from_an_old_bus_sends_with_the_channel_of_the_old_bus(self):
        from ecucstudio.gateway import zonal
        from ecucstudio.gateway.topology.config import TopologyConfig
        from ecucstudio.gateway.topology.planner import make_topology_plan
        cfg, rep = self.config()
        cfg.set_old_channel("InfoCAN", 7)
        g = self.generate(cfg, rep, self.ALL)
        self.assertFalse([p for p in g.problems if "channel id" in p], g.problems)
        t = TopologyConfig.load(g.network_path)
        buses = {b.table_network: b for b in t.ecu("ZoneB").gateway.buses}
        self.assertEqual((buses["ZoneB_Extra"].channel_id, buses["ZoneB_Extra"].messages["TeleStatus"]["channel"]),
                         (9, 7))
        self.assertFalse(any("channel" in v for v in buses["BodyCAN"].messages.values()))   # made from an old bus
        t.target = "ZoneB"
        tp = make_topology_plan(zonal.planning_config(t, {}), {}, {})
        r = next(r for r in tp.plans["ZoneB"].routes if r.message.name == "TeleStatus" and r.direction == "CAN->ETH")
        self.assertEqual((r.bus.name, r.peers, r.header_id, r.header_note),
                         ("ZoneB_Extra", ["Central"], 0x00070110, "channel 7 + CAN id"))   # InfoCAN, not 9
        self.assertEqual(tp.errors, [])

    def test_channel_id_twice_is_an_error(self):
        cfg, rep = self.config()
        folder = os.path.join(self.tmp, "out")
        g = self.generate(cfg, rep, dict(self.ALL, INFOCAN=3), force=False, folder=folder)
        self.assertIn("CAN channel id 0x03 is used by BodyCAN, InfoCAN: one channel id per bus of the network (else "
                      "header ids <channel id><CAN id> can clash); change one in 2 Zonal network", g.problems)
        self.assertFalse(os.path.exists(folder))                            # nothing written

    def test_generating_takes_the_channel_ids_of_the_migration_file_only(self):
        """No channel ids given (the command line): the user settings of the PC are not used (REQ-MIG-ZN-12)."""
        from ecucstudio.gateway import nodes as node_table
        cfg, rep = self.config()
        with mock.patch.object(node_table, "load_channels", return_value=dict(self.ALL, INFOCAN=7)):
            g = self.generate(cfg, rep, None)
        self.assertTrue(any(p.startswith("CAN bus(es) of the zonal ECUs without channel id: PowerCAN, Chassis_CAN, "
                                         "BodyCAN, ZoneB_Extra:") for p in g.problems), g.problems)
        cfg.take_channels(dict(self.ALL, INFOCAN=7), tobe.old_bus_names(rep))         # Generate files… of tab 3
        g = self.generate(cfg, rep, None)
        self.assertFalse([p for p in g.problems if "channel id" in p], g.problems)


if __name__ == "__main__":
    unittest.main()
