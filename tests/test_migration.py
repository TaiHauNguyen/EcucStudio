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

from ecucstudio.gateway.migration import asis
from ecucstudio.gateway.migration.config import MigrationConfig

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
        self.assertIn("14 messages", self.rep.summary())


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
        d = json.load(open(p, encoding="utf-8"))
        self.assertEqual((d["kind"], d["gateways"], d["columns"]), ("ecucstudio-migration", ["CGW"], COLUMNS))
        back = MigrationConfig.load(p)
        self.assertEqual([os.path.normcase(x) for x in back.dbc_paths()], [os.path.normcase(x) for x in DBCS])
        self.assertEqual(os.path.normcase(back.table_path()), os.path.normcase(TABLE))
        self.assertEqual(len(back.analyze().flows), 14)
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
        self.assertEqual(len(rows), 15)
        self.assertTrue(any(r[1] == "LampReq" and "no row" in (r[10] or "") for r in rows))
        wb.close()
        self.assertEqual(MigrationConfig.load(os.path.join(self.tmp, "m.json")).columns, COLUMNS)


if __name__ == "__main__":
    unittest.main()
