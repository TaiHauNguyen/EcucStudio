"""DBC merge (gateway/dbcmerge): several DBC nodes become one node, messages that became internal are not written."""
import os
import shutil
import tempfile
import unittest

from ecucstudio.gateway.dbcmerge import core
from ecucstudio.gateway.dbcmerge.config import MergeConfig

try:
    import cantools  # noqa: F401
    HAVE_CANTOOLS = True
except ImportError:
    HAVE_CANTOOLS = False

HERE = os.path.dirname(os.path.abspath(__file__))
FX = os.path.join(HERE, "fixtures")
DEMO = os.path.join(FX, "dbcmerge_demo.dbc")
BODY = os.path.join(FX, "ethdb_body.dbc")
ZONE = {"Zone": ["Front", "Rear"]}


class DbcMergeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _plan(self, groups=ZONE, keep=(), remove=(), dbcs=(DEMO,)):
        return core.make_plan(list(dbcs), groups, keep, remove, self.tmp)

    def _write(self, **kw):
        plan = self._plan(**kw)
        res = core.write_all(plan)
        with open(res[0].output, encoding="utf-8") as fh:
            return plan, res, fh.read()

    def test_plan(self):
        d = self._plan().dbcs[0]
        act = {m.name: m.action for m in d.messages}
        self.assertEqual(act, {"FrontCmd": "change", "FrontToRear": "remove", "RearStatus": "remove",
                               "SeatInfo": "change", "GwToFront": "change", "Shared": "remove",
                               "NoReceiver": "change", "MuxFront": "remove", "FrontExt": "remove"})
        self.assertEqual(d.new_nodes, ["Zone", "Seat", "Dash", "Gw"])
        cmd = d.message("FrontCmd")
        self.assertEqual(cmd.new_senders, ["Zone"])
        self.assertEqual(cmd.new_receivers, ["Seat", "Dash"])       # the sender does not receive its own message
        self.assertEqual(cmd.lost, ["Level"])
        self.assertIn("Level", cmd.note)
        shared = d.message("Shared")                                 # two transmitters, both in Zone
        self.assertEqual(shared.senders, ["Front", "Rear"])
        self.assertTrue(shared.internal)
        self.assertFalse(d.message("NoReceiver").internal)          # had no receiver before: not internal
        self.assertEqual(d.message("GwToFront").new_receivers, ["Zone"])
        self.assertEqual(d.message("FrontExt").id_text, "0x19000100x")
        self.assertEqual(d.warnings, ["dbcmerge_demo.dbc: node attribute NmStationAddress of Zone: Front = 16 is "
                                      "kept, Rear = 17 is dropped"])

    def test_write(self):
        _plan, res, text = self._write()
        r = res[0]
        self.assertEqual(r.removed, ["FrontToRear", "RearStatus", "Shared", "MuxFront", "FrontExt"])
        self.assertEqual(r.check, "")
        self.assertTrue(os.path.isfile(r.changes))
        self.assertIn("\nBU_: Zone Seat Dash Gw\n", text)
        self.assertIn("BO_ 256 FrontCmd: 8 Zone\n SG_ Mode : 0|4@1+ (1,0) [0|15] \"\" Seat\n"
                      " SG_ Level : 8|8@1+ (1,0) [0|255] \"%\" Vector__XXX\n", text)
        self.assertIn('SG_ SeatState : 0|8@1+ (1,0) [0|255] "" Zone', text)
        for gone in ("FrontToRear", "RearStatus", "Shared", "MuxFront", "FrontExt", "BO_ 272", "BO_ 288", "BO_ 336",
                     "BO_TX_BU_ ", " 272 ", " 368 ", " 2566914304 ", "RearGroup"):
            self.assertNotIn(gone, text, gone)
        for line in text.splitlines():                             # the old nodes are gone (comments aside)
            if not line.startswith(("CM_", "Rear: ", "on two")):
                self.assertNotRegex(line, r"\b(Front|Rear)\b", line)
        # untouched lines stay as they are
        with open(DEMO, encoding="utf-8") as fh:
            src = fh.read()
        for line in src.splitlines():
            if line.startswith(("BA_DEF_", "VAL_TABLE_", 'CM_ "', "VAL_ 256", 'BA_ "GenMsgCycleTime" BO_ 256')):
                self.assertIn(line + "\n", text)
        # node attributes: first member's value, once
        self.assertIn('BA_ "NmStationAddress" BU_ Zone 16;\n', text)
        self.assertEqual(text.count('BU_ Zone "ZoneUnit"'), 1)
        self.assertNotIn("BU_ Zone 17", text)
        # node comments joined; signal relations: one per signal, none for a signal the node no longer receives
        self.assertIn('CM_ BU_ Zone "Front: Front zone.\nRear: Rear zone; \\"quoted\\" text\non two lines.";', text)
        self.assertIn('BA_REL_ "GenSigTimeoutTime" BU_SG_REL_ Zone SG_ 320 GwData 400;', text)
        self.assertEqual(text.count("BA_REL_ \"GenSigTimeoutTime\" BU_SG_REL_"), 1)
        # removed blocks and statements leave no extra empty lines
        self.assertIn('BO_ 352 NoReceiver: 2 Zone\n SG_ Spare : 0|8@1+ (1,0) [0|255] "" Vector__XXX\n\nCM_ "', text)

    @unittest.skipUnless(HAVE_CANTOOLS, "cantools not installed")
    def test_cantools_reads_the_result(self):
        _plan, res, _text = self._write()
        db = cantools.database.load_file(res[0].output, strict=False)
        self.assertEqual([n.name for n in db.nodes], ["Zone", "Seat", "Dash", "Gw"])
        self.assertEqual(sorted(m.name for m in db.messages), ["FrontCmd", "GwToFront", "NoReceiver", "SeatInfo"])
        self.assertEqual(db.get_message_by_name("FrontCmd").senders, ["Zone"])
        self.assertEqual(db.get_message_by_name("FrontCmd").get_signal_by_name("Mode").choices[2], "Sport")

    def test_keep_and_remove_by_hand(self):
        plan, res, text = self._write(keep=["FrontToRear"], remove=["SeatInfo"])
        d = plan.dbcs[0]
        self.assertEqual(d.message("FrontToRear").action, "keep")
        self.assertEqual(d.message("SeatInfo").action, "remove")
        self.assertIn("BO_ 272 FrontToRear: 4 Zone\n SG_ RearReq : 0|8@1+ (1,0) [0|255] \"\" Vector__XXX\n", text)
        self.assertIn('VAL_ 272 RearReq 0 "None" 1 "Open" ;', text)
        self.assertIn("SIG_GROUP_ 272 RearGroup", text)
        self.assertNotIn("BU_SG_REL_ Zone SG_ 272", text)            # Zone sends it: no receiver relation
        self.assertNotIn("SeatInfo", text)
        self.assertNotIn("BO_ 304", text)
        self.assertEqual(res[0].removed, ["RearStatus", "SeatInfo", "Shared", "MuxFront", "FrontExt"])

    def test_no_group_writes_the_same_bytes(self):
        res = core.write_all(self._plan(groups={}))
        with open(DEMO, "rb") as a, open(res[0].output, "rb") as b:
            self.assertEqual(a.read(), b.read())

    def test_encoding_and_line_ends_kept(self):
        src = os.path.join(self.tmp, "cp.dbc")
        text = ('VERSION ""\r\n\r\nBS_:\r\n\r\nBU_: A B C\r\n\r\n'
                'BO_ 100 AtoB: 1 A\r\n SG_ S : 0|8@1+ (1,0) [0|255] "°C" B\r\n'
                '\r\nBO_ 101 AtoC: 1 A\r\n SG_ T : 0|8@1+ (1,0) [0|255] "" B,C\r\n\r\n'
                'CM_ BU_ A "Größe";\r\nCM_ BO_ 100 "intern";\r\n')
        with open(src, "wb") as fh:
            fh.write(text.encode("cp1252"))
        plan = core.make_plan([src], {"AB": ["A", "B"]}, output_dir=os.path.join(self.tmp, "out"))
        res = core.write_all(plan, check=False)
        with open(res[0].output, "rb") as fh:
            raw = fh.read()
        out = raw.decode("cp1252")
        self.assertNotIn(b"\n\n", raw.replace(b"\r\n", b""))       # only CRLF
        self.assertIn("BU_: AB C\r\n", out)
        self.assertIn('CM_ BU_ AB "Größe";', out)
        self.assertNotIn("AtoB", out)
        self.assertNotIn("intern", out)
        self.assertIn('SG_ T : 0|8@1+ (1,0) [0|255] "" C\r\n', out)

    def _nm_dbc(self):
        src = os.path.join(self.tmp, "nm.dbc")
        with open(src, "w", encoding="utf-8", newline="\n") as fh:
            fh.write('VERSION ""\n\nBS_:\n\nBU_: A B C\n\n'
                     'BO_ 1280 NM_A: 8 A\n SG_ NmA : 0|8@1+ (1,0) [0|255] "" B,C\n\n'
                     'BO_ 1281 NM_B: 8 B\n SG_ NmB : 0|8@1+ (1,0) [0|255] "" A,C\n\n'
                     'BO_ 1282 NM_C: 8 C\n SG_ NmC : 0|8@1+ (1,0) [0|255] "" A,B\n\n'
                     'BO_ 256 BData: 2 B\n SG_ Bd : 0|8@1+ (1,0) [0|255] "" C\n\n'
                     'BA_DEF_ BO_  "NmAsrMessage" ENUM  "No","Yes";\nBA_DEF_DEF_  "NmAsrMessage" "No";\n'
                     'BA_ "NmAsrMessage" BO_ 1280 1;\nBA_ "NmAsrMessage" BO_ 1281 1;\nBA_ "NmAsrMessage" BO_ 1282 1;\n')
        return src

    def test_one_nm_message_per_node(self):
        src = self._nm_dbc()
        plan = core.make_plan([src], {"AB": ["B", "A"]}, output_dir=os.path.join(self.tmp, "o"))
        d = plan.dbcs[0]
        self.assertEqual([m.name for m in d.messages if m.nm], ["NM_A", "NM_B", "NM_C"])
        self.assertEqual(d.message("NM_B").action, "change")        # B is the first member: its NM message stays
        nm_a = d.message("NM_A")
        self.assertEqual((nm_a.action, nm_a.extra_nm), ("remove", True))
        self.assertIn("AB sends one NM message (NM_B is kept)", nm_a.note)
        self.assertEqual(d.message("NM_C").new_receivers, ["AB"])
        res = core.write_all(plan, check=False)
        with open(res[0].output, encoding="utf-8") as fh:
            text = fh.read()
        self.assertNotIn("NM_A", text)
        self.assertNotIn("BO_ 1280", text)
        self.assertIn("BO_ 1281 NM_B: 8 AB\n SG_ NmB : 0|8@1+ (1,0) [0|255] \"\" C\n", text)
        plan = core.make_plan([src], {"AB": ["B", "A"]}, keep=["NM_A"], output_dir=os.path.join(self.tmp, "o"))
        self.assertEqual(plan.dbcs[0].message("NM_A").action, "keep")
        self.assertTrue(any("2 NM messages" in w for w in plan.dbcs[0].warnings))

    def test_two_files(self):
        plan = self._plan(groups={"BodyCtrl": ["Door", "Seat"]}, dbcs=(BODY, DEMO))
        body, demo = plan.dbcs
        self.assertEqual([m.name for m in body.removed], ["SeatMux", "DoorExt", "DoorEvent", "DoorMixed"])
        self.assertEqual(demo.new_nodes, ["Front", "Rear", "BodyCtrl", "Dash", "Gw"])   # Seat alone is renamed
        self.assertEqual(demo.removed, [])
        self.assertEqual(body.ecu_values, {"BodyCtrl": "BodyCtrl"})   # Door_Unit + Seat: two ECUs -> the new name
        self.assertIn("joins the ECUs Door_Unit, Seat", body.infos[0])
        res = core.write_all(plan)
        self.assertEqual([os.path.basename(r.output) for r in res],
                         ["ethdb_body_merged.dbc", "dbcmerge_demo_merged.dbc"])
        self.assertTrue(all(r.check == "" for r in res))
        with open(res[0].output, encoding="utf-8") as fh:
            self.assertIn('BA_ "ECU" BU_ BodyCtrl "BodyCtrl";', fh.read())
        self.assertEqual(self._plan().dbcs[0].ecu_values, {})          # Front, Rear: both ZoneUnit -> kept

    def test_errors(self):
        self.assertIn("Seat is in A and in B", "; ".join(core.check_groups({"A": ["Seat"], "B": ["Seat"]})))
        self.assertTrue(core.check_groups({"1bad": ["Seat"]}))
        plan = self._plan(groups={"Gw": ["Front", "Rear"]})
        self.assertFalse(plan.ok)
        self.assertIn("Gw is already a node", plan.dbcs[0].errors[0])
        plan = core.make_plan([DEMO], ZONE, output_dir=FX, suffix="")
        self.assertFalse(plan.ok)
        with self.assertRaises(core.MergeError):
            core.write_all(plan)

    def test_config(self):
        cfg = MergeConfig(dbcs=[DEMO])
        cfg.merge(["Front", "Rear"], "Zone")
        cfg.merge(["Zone", "Dash"], "Zone2")             # a group and a node
        self.assertEqual(cfg.groups, {"Zone2": ["Front", "Rear", "Dash"]})
        cfg.merge(["Dash", "Seat"], "Cabin")              # Dash moves to the new group
        self.assertEqual(cfg.groups, {"Zone2": ["Front", "Rear"], "Cabin": ["Dash", "Seat"]})
        cfg.rename("Zone2", "Zone")
        cfg.set_kept("FrontToRear", internal=True, written=True)
        cfg.set_kept("SeatInfo", internal=False, written=False)
        path = os.path.join(self.tmp, "m.json")
        cfg.output_dir = "out"
        cfg.save(path)
        back = MergeConfig.load(path)
        self.assertEqual(back.groups, {"Zone": ["Front", "Rear"], "Cabin": ["Dash", "Seat"]})
        self.assertEqual((back.keep, back.remove), (["FrontToRear"], ["SeatInfo"]))
        self.assertEqual(back.dbc_paths(), [os.path.normpath(DEMO)])
        self.assertEqual(back.output_folder(), os.path.join(self.tmp, "out"))
        back.split("Cabin")
        self.assertEqual(list(back.groups), ["Zone"])
        plan = back.plan()
        self.assertEqual(plan.dbcs[0].output, os.path.join(self.tmp, "out", "dbcmerge_demo_merged.dbc"))

    def test_cli(self):
        from ecucstudio.gateway.cli import main
        js = os.path.join(self.tmp, "m.json")
        rc = main(["dbcmerge", "write", DEMO, "--merge", "Zone=Front,Rear", "--keep", "Shared", "-o", self.tmp,
                   "--save", js])
        self.assertEqual(rc, 0)
        out = os.path.join(self.tmp, "dbcmerge_demo_merged.dbc")
        with open(out, encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("BO_ 336 Shared: 2 Zone", text)
        self.assertIn("BO_TX_BU_ 336 : Zone;", text)
        self.assertEqual(MergeConfig.load(js).keep, ["Shared"])
        self.assertEqual(main(["dbcmerge", "plan", js]), 0)


if __name__ == "__main__":
    unittest.main()
