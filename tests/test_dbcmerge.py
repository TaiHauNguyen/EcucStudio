"""DBC merge (gateway/dbcmerge): several DBC nodes become one node, messages that became internal are not written."""
import os
import shutil
import tempfile
import unittest

from ecucstudio.gateway.dbcmerge import core, move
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
CH1 = os.path.join(FX, "dbcmerge_ch1.dbc")
CH2 = os.path.join(FX, "dbcmerge_ch2.dbc")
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

    def test_no_change_no_file(self):
        res = core.write_all(self._plan(groups={}))
        self.assertTrue(res[0].skipped)
        self.assertEqual(os.listdir(self.tmp), [])
        d = core.plan_dbc(DEMO, {}, output=os.path.join(self.tmp, "same.dbc"))       # written anyway: same bytes
        core.write(d)
        with open(DEMO, "rb") as a, open(os.path.join(self.tmp, "same.dbc"), "rb") as b:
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


class MoveTest(unittest.TestCase):
    """Door is on channel 1 (with Lamp, Seat), Gw is in both files; Door moves to channel 2 (Dash, Climate)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _write(self, groups=None, moves=None, gateway="", move_msgs=None):
        plan = core.make_plan([CH1, CH2], groups or {}, output_dir=self.tmp, moves=moves or {"Door": CH2},
                              gateway=gateway, move_msgs=move_msgs)
        self.assertTrue(plan.ok, plan.errors)
        res = core.write_all(plan)
        text = ""
        if not res[1].skipped:
            with open(res[1].output, encoding="utf-8") as fh:
                text = fh.read()
        return plan, res, text

    def test_move_through_gateway(self):
        plan, res, text = self._write()
        ch1, ch2 = plan.dbcs
        self.assertTrue(res[0].skipped)                        # channel 1 does not change
        self.assertEqual(ch2.added_nodes, ["Door"])
        self.assertEqual(ch2.moved, ["GwRouted", "DoorToDash", "LampToDoor", "SeatToDoor", "DoorStatus", "NM_Door"])
        act = {m.name: m.action for m in ch2.messages if m.action}
        self.assertEqual(act, {"GwRouted": "move", "DoorToDash": "move", "LampToDoor": "move", "SeatToDoor": "move",
                               "DoorStatus": "move", "NM_Door": "move", "NM_Lamp": "stay", "IdClash": "stay"})
        self.assertNotIn("LampToSeat", act)                    # Lamp -> Seat: nothing to do with Door
        clash = next(m for m in ch2.messages if m.name == "IdClash")
        self.assertTrue(clash.absent and clash.conflict)
        self.assertIn("CAN id 0x300 is DashInfo", clash.note)
        self.assertIn("NM stays on its channel", next(m for m in ch2.messages if m.name == "NM_Lamp").note)
        self.assertEqual(ch2.message("LampToDoor").before, (["Lamp"], ["Door", "Seat"]))
        self.assertIn("replaced by the gateway Gw", ch2.infos[0])
        # the new file
        self.assertIn("BU_: Dash Climate Gw Door\n", text)
        self.assertIn('BO_ 256 LampToDoor: 8 Gw\n SG_ LampCmd : 0|8@1+ (1,0) [0|255] "" Door\n'
                      ' SG_ LampSeat : 8|8@1+ (1,0) [0|255] "" Vector__XXX\n', text)       # Seat stays on channel 1
        self.assertIn('BO_ 304 DoorStatus: 4 Door\n SG_ DoorOpen : 0|1@1+ (1,0) [0|1] "" Gw\n', text)
        self.assertIn('BO_ 1024 GwRouted: 4 Gw\n SG_ RoutedA : 0|8@1+ (1,0) [0|255] "" Dash,Door\n', text)
        self.assertIn('BO_ 1040 DoorToDash: 2 Door\n SG_ DoorInfo : 0|8@1+ (1,0) [0|255] "" Dash\n', text)
        self.assertIn('BO_ 1281 NM_Door: 8 Door\n SG_ NmDoor : 0|8@1+ (1,0) [0|255] "" Dash,Climate\n', text)
        for gone in ("LampToSeat", "NM_Lamp", "IdClash", "BO_ 288", "Lamp", "Seat,"):
            self.assertNotIn(gone, text.replace("LampToDoor", "").replace("LampCmd", "").replace("LampSeat", "")
                             .replace("Lamp command", ""), gone)
        # statements along: comments, attributes (missing definitions copied, enum value translated), relations
        for line in ('CM_ BU_ Door "Door unit.";', 'CM_ BO_ 256 "Lamp command for the door.";',
                     'CM_ SG_ 272 SeatPos "Seat position.";', 'BA_DEF_ BU_  "NmStationAddress" HEX 0 255;',
                     'BA_DEF_REL_ BU_SG_REL_  "GenSigTimeoutTime" INT 0 65535;',
                     'BA_DEF_DEF_REL_ "GenSigTimeoutTime" 0;', 'BA_ "NmStationAddress" BU_ Door 33;',
                     'BA_ "NmAsrNode" BU_ Door 1;', 'BA_ "GenMsgCycleTime" BO_ 256 100;',
                     'BA_ "GenMsgSendType" BO_ 304 0;',          # OnEvent: 1 on channel 1, 0 on channel 2
                     'BA_ "NmAsrMessage" BO_ 1281 1;',
                     'BA_REL_ "GenSigTimeoutTime" BU_SG_REL_ Door SG_ 256 LampCmd 500;',
                     'BA_REL_ "GenSigTimeoutTime" BU_SG_REL_ Door SG_ 1024 RoutedA 300;',
                     'VAL_ 256 LampCmd 0 "Off" 1 "On" ;', "SIG_GROUP_ 304 DoorGroup 1 : DoorOpen DoorLock;"):
            self.assertEqual(text.count(line + "\n"), 1, line)
        self.assertNotIn("BU_SG_REL_ Seat", text)
        self.assertNotIn('BA_ "NmStationAddress" BU_ Lamp', text)
        self.assertEqual(text.count("BA_DEF_ BO_  \"GenMsgSendType\""), 1)
        # lines of channel 2 stay as they are
        with open(CH2, encoding="utf-8") as fh:
            for line in fh.read().splitlines():
                if line.strip() and not line.startswith(("BU_", " SG_ RoutedA", "BO_ 1040")):
                    self.assertIn(line + "\n", text, line)
        self.assertEqual(res[1].check, "")

    def test_move_by_hand_and_original_names(self):
        plan, _res, text = self._write(gateway="*", move_msgs={"NM_Lamp": True, "SeatToDoor": False})
        ch2 = plan.dbcs[1]
        self.assertIn("keep their names", ch2.infos[0])
        self.assertEqual(ch2.added_nodes, ["Door", "Lamp"])          # Seat: only in SeatToDoor, not moved
        self.assertIn("BO_ 256 LampToDoor: 8 Lamp\n", text)
        self.assertIn('SG_ DoorOpen : 0|1@1+ (1,0) [0|1] "" Lamp,Gw\n', text)
        self.assertIn('BO_ 1282 NM_Lamp: 8 Lamp\n SG_ NmLamp : 0|8@1+ (1,0) [0|255] "" Dash,Climate,Door\n',
                      text)                                                    # moved by hand
        self.assertNotIn("SeatToDoor", text)
        stay = next(m for m in ch2.messages if m.name == "SeatToDoor")
        self.assertEqual((stay.action, stay.by_hand, stay.note), ("stay", True, "not moved (by hand)"))
        dash = next(m for m in ch2.messages if m.name == "DoorToDash" and m.absent)   # sent by Gw there
        self.assertTrue(dash.conflict)
        self.assertNotIn("BO_ 1040 DoorToDash: 2 Door", text)

    def test_move_merged_node(self):
        plan, _res, text = self._write(groups={"Zone": ["Door", "Dash"]}, moves={"Zone": CH2})
        ch1, ch2 = plan.dbcs
        self.assertEqual(ch1.groups, {})                       # Zone left channel 1: Door is not renamed there
        self.assertIn("BU_: Zone Climate Gw\n", text)
        self.assertNotIn("DoorToDash", text)                   # Door -> Dash: internal now
        self.assertEqual(next(m for m in ch2.messages if m.name == "DoorToDash").action, "remove")
        self.assertIn('SG_ RoutedA : 0|8@1+ (1,0) [0|255] "" Zone\n', text)
        self.assertIn("BO_ 1281 NM_Door: 8 Zone\n", text)      # one NM message: of the first member
        self.assertNotIn("NM_Dash", text)
        self.assertIn('BA_ "NmAsrNode" BU_ Zone 1;', text)
        self.assertEqual(text.count('BU_ Zone 1;'), 1)

    def _bus_files(self):
        """The gateway is one ECU named per bus (Hub_L / Hub_B); a dummy node is in both files."""
        old_bus, new_bus = os.path.join(self.tmp, "old_bus.dbc"), os.path.join(self.tmp, "new_bus.dbc")
        sig = ' : 0|8@1+ (1,0) [0|255] "" '
        with open(old_bus, "w", encoding="utf-8", newline="\n") as fh:
            fh.write('VERSION ""\n\nBS_:\n\nBU_: Audio Hub_L Mirror DummyNode\n\n'
                     f'BO_ 100 HubToMirror: 1 Hub_L\n SG_ A{sig}Mirror,Audio\n\n'
                     f'BO_ 101 AudioToMirror: 1 Audio\n SG_ B{sig}Mirror\n\n'
                     f'BO_ 102 MirrorStatus: 1 Mirror\n SG_ C{sig}Hub_L\n\n'
                     f'BO_ 103 MirrorToBody: 1 Mirror\n SG_ D{sig}Hub_L\n\n'
                     f'BO_ 104 AudioToHub: 1 Audio\n SG_ E{sig}Hub_L\n\n'
                     f'BO_ 105 FromDummy: 1 DummyNode\n SG_ F{sig}Mirror\n')
        with open(new_bus, "w", encoding="utf-8", newline="\n") as fh:
            fh.write('VERSION ""\n\nBS_:\n\nBU_: Hub_B Body DummyNode\n\n'
                     f'BO_ 200 BodyInfo: 1 Body\n SG_ G{sig}Hub_B\n\n'
                     f'BO_ 103 MirrorToBody: 1 Hub_B\n SG_ D{sig}Body\n')
        return old_bus, new_bus

    def test_gateway_named_per_bus(self):
        old_bus, new_bus = self._bus_files()
        out = os.path.join(self.tmp, "out")
        plan = core.make_plan([old_bus, new_bus], {}, output_dir=out, moves={"Mirror": new_bus})
        b = plan.dbcs[1]
        self.assertIn("replaced by the gateway Hub_B (Hub_L on the old channel)", b.infos[0])
        self.assertNotIn("AudioToHub", b.moved)
        res = core.write_all(plan)
        with open(res[1].output, encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("BU_: Hub_B Body DummyNode Mirror\n", text)
        self.assertIn('BO_ 100 HubToMirror: 1 Hub_B\n SG_ A : 0|8@1+ (1,0) [0|255] "" Mirror\n', text)
        self.assertIn("BO_ 101 AudioToMirror: 1 Hub_B\n", text)
        self.assertIn("BO_ 105 FromDummy: 1 Hub_B\n", text)                # dummy node: not the gateway
        self.assertIn('BO_ 102 MirrorStatus: 1 Mirror\n SG_ C : 0|8@1+ (1,0) [0|255] "" Hub_B\n', text)
        # routed to the new channel by the gateway: now sent by Mirror, the gateway does not need it any more
        self.assertIn('BO_ 103 MirrorToBody: 1 Mirror\n SG_ D : 0|8@1+ (1,0) [0|255] "" Body\n', text)
        self.assertNotIn("Hub_L", text)
        # the gateway chosen by hand (either name), or kept names
        for setting in ("Hub_B", "Hub_L"):
            p = core.make_plan([old_bus, new_bus], {}, output_dir=out, moves={"Mirror": new_bus}, gateway=setting)
            self.assertIn("gateway Hub_B (Hub_L on the old channel) (Options)", p.dbcs[1].infos[0])
        p = core.make_plan([old_bus, new_bus], {}, output_dir=out, moves={"Mirror": new_bus}, gateway="*")
        self.assertEqual(p.dbcs[1].message("HubToMirror").new_senders, ["Hub_L"])

    def test_gateway_pairs(self):
        pairs = move.gateway_pairs
        self.assertEqual(pairs(["A", "Gw"], ["Gw", "B"], {}, {}), ([("Gw", "Gw")], "the node in both files"))
        self.assertEqual(pairs(["A", "DummyNode"], ["DummyNode"], {}, {})[0], [])
        self.assertEqual(pairs(["Hub_L", "X"], ["Hub_B", "Y"], {"X": "Ctl"}, {"Y": "Ctl"}),
                         ([("X", "Y")], "same ECU attribute"))
        self.assertEqual(pairs(["Hub_L", "Mirror_R"], ["Hub_B", "Mirror_L"], {}, {}, moved={"Mirror_R"})[0],
                         [("Hub_L", "Hub_B")])

    @unittest.skipUnless(HAVE_CANTOOLS, "cantools not installed")
    def test_cantools_reads_the_moved_file(self):
        _plan, res, _text = self._write()
        db = cantools.database.load_file(res[1].output, strict=False)
        self.assertEqual([n.name for n in db.nodes], ["Dash", "Climate", "Gw", "Door"])
        self.assertEqual(db.get_message_by_name("LampToDoor").senders, ["Gw"])
        self.assertEqual(db.get_message_by_name("LampToDoor").get_signal_by_name("LampCmd").choices[1], "On")

    def test_config_and_cli(self):
        cfg = MergeConfig(dbcs=[CH1, CH2])
        cfg.move("Door", CH2)
        cfg.merge(["Door", "Dash"], "Zone")                    # the move goes with the new node
        self.assertEqual(cfg.moves, {"Zone": os.path.abspath(CH2)})
        self.assertEqual(cfg.target_of("Dash"), os.path.abspath(CH2))
        cfg.rename("Zone", "Cabin")
        self.assertEqual(list(cfg.moves), ["Cabin"])
        cfg.split("Cabin")                                     # each node moves
        self.assertEqual(sorted(cfg.moves), ["Dash", "Door"])
        cfg.move("Dash", "")
        cfg.set_move("NM_Lamp", True, default=False)
        cfg.set_move("NM_Lamp", False, default=False)          # back to automatic
        cfg.set_move("SeatToDoor", False, default=True)
        cfg.gateway = "Gw"
        js = os.path.join(self.tmp, "m.json")
        cfg.save(js)
        back = MergeConfig.load(js)
        self.assertEqual((back.gateway, back.move_msgs), ("Gw", {"SeatToDoor": False}))
        self.assertEqual(back.move_paths(), {"Door": os.path.normpath(CH2)})
        from ecucstudio.gateway.cli import main
        rc = main(["dbcmerge", "write", CH1, CH2, "--move", "Door=dbcmerge_ch2.dbc", "-o", self.tmp])
        self.assertEqual(rc, 0)
        self.assertEqual(sorted(x for x in os.listdir(self.tmp) if x.endswith(".dbc")), ["dbcmerge_ch2_merged.dbc"])
        with self.assertRaises(SystemExit):
            main(["dbcmerge", "plan", CH1, "--move", "Door=unknown.dbc"])


if __name__ == "__main__":
    unittest.main()
