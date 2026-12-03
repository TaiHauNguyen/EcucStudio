"""ETH database, 'use the project's Ethernet stack' (gateway/ethdb/adopt.py) on a small synthetic ECUC.

The ECUC holds the project's own stack (EthCtrl_0, EthIfCtrl_0, TcpIpCtrl, TcpIpLocalAddr_Unicast, ...) and the
containers DaVinci derives from the ETH database of BodyCtrl (names + 8 hex digits).
"""
import os
import shutil
import tempfile
import unittest

from lxml import etree

from ecucstudio.gateway.ethdb import EthDbConfig
from ecucstudio.gateway.ethdb import adopt

NS = "{http://autosar.org/schema/r4.0}"
HERE = os.path.dirname(os.path.abspath(__file__))
NETWORK = os.path.join(HERE, "fixtures", "ethdb_network.json")


def _num(d, v):
    return (f'<ECUC-NUMERICAL-PARAM-VALUE><DEFINITION-REF DEST="ECUC-INTEGER-PARAM-DEF">{d}</DEFINITION-REF>'
            f'<VALUE>{v}</VALUE></ECUC-NUMERICAL-PARAM-VALUE>')


def _txt(d, v):
    return (f'<ECUC-TEXTUAL-PARAM-VALUE><DEFINITION-REF DEST="ECUC-ENUMERATION-PARAM-DEF">{d}</DEFINITION-REF>'
            f'<VALUE>{v}</VALUE></ECUC-TEXTUAL-PARAM-VALUE>')


def _ref(d, v):
    return (f'<ECUC-REFERENCE-VALUE><DEFINITION-REF DEST="ECUC-REFERENCE-DEF">{d}</DEFINITION-REF>'
            f'<VALUE-REF DEST="ECUC-CONTAINER-VALUE">{v}</VALUE-REF></ECUC-REFERENCE-VALUE>')


def _cont(name, d, params="", refs="", subs=""):
    return (f'<ECUC-CONTAINER-VALUE><SHORT-NAME>{name}</SHORT-NAME>'
            f'<DEFINITION-REF DEST="ECUC-PARAM-CONF-CONTAINER-DEF">{d}</DEFINITION-REF>'
            + (f'<PARAMETER-VALUES>{params}</PARAMETER-VALUES>' if params else "")
            + (f'<REFERENCE-VALUES>{refs}</REFERENCE-VALUES>' if refs else "")
            + (f'<SUB-CONTAINERS>{subs}</SUB-CONTAINERS>' if subs else "") + '</ECUC-CONTAINER-VALUE>')


def _module(name, conts):
    return (f'<ECUC-MODULE-CONFIGURATION-VALUES><SHORT-NAME>{name}</SHORT-NAME>'
            f'<DEFINITION-REF DEST="ECUC-MODULE-DEF">/MICROSAR/{name}</DEFINITION-REF>'
            f'<CONTAINERS>{"".join(conts)}</CONTAINERS></ECUC-MODULE-CONFIGURATION-VALUES>')


A = "/ActiveEcuC"
TI = "/MICROSAR/TcpIp/TcpIpConfig"


def _addr(name, kind, ip=None):
    st = _cont("TcpIpStaticIpAddressConfig", f"{TI}/TcpIpLocalAddr/TcpIpStaticIpAddressConfig",
               _txt(f"{TI}/TcpIpLocalAddr/TcpIpStaticIpAddressConfig/TcpIpStaticIpAddress", ip)) if ip else ""
    return _cont(name, f"{TI}/TcpIpLocalAddr",
                 _txt(f"{TI}/TcpIpLocalAddr/TcpIpAddressType", kind)
                 + _txt(f"{TI}/TcpIpLocalAddr/TcpIpDomainType", "TCPIP_AF_INET"),
                 _ref(f"{TI}/TcpIpLocalAddr/TcpIpCtrlRef", f"{A}/TcpIp/TcpIpConfig/TcpIpCtrl"), st)


def _group(name, addr):
    return _cont(name, "/MICROSAR/SoAd/SoAdConfig/SoAdSocketConnectionGroup", "",
                 _ref("/MICROSAR/SoAd/SoAdConfig/SoAdSocketConnectionGroup/SoAdSocketLocalAddressRef",
                      f"{A}/TcpIp/TcpIpConfig/{addr}"))


ECUC = (
    '<?xml version="1.0" encoding="UTF-8"?>\n<AUTOSAR xmlns="http://autosar.org/schema/r4.0"><AR-PACKAGES>'
    '<AR-PACKAGE><SHORT-NAME>ActiveEcuC</SHORT-NAME><ELEMENTS>'
    + _module("Eth", [_cont("EthConfigSet", "/MICROSAR/Eth/EthConfigSet", subs=(
        _cont("EthCtrl_0", "/MICROSAR/Eth/EthConfigSet/EthCtrlConfig")
        + _cont("CT_VLAN10_0a1b2c3d", "/MICROSAR/Eth/EthConfigSet/EthCtrlConfig")))])
    + _module("EthIf", [_cont("EthIfConfigSet", "/MICROSAR/EthIf/EthIfConfigSet", subs=(
        _cont("EthIfCtrl_0", "/MICROSAR/EthIf/EthIfConfigSet/EthIfController")
        + _cont("CN_VLAN10_11223344", "/MICROSAR/EthIf/EthIfConfigSet/EthIfController",
                _num("/MICROSAR/EthIf/EthIfConfigSet/EthIfController/EthIfVlanId", 10))))])
    + _module("EthSM", [_cont("EthSMNetwork", "/MICROSAR/EthSM/EthSMNetwork"),
                        _cont("CN_VLAN10_11223344", "/MICROSAR/EthSM/EthSMNetwork")])
    + _module("ComM", [_cont("ComMConfigSet", "/MICROSAR/ComM/ComMConfigSet", subs=(
        _cont("ComMChannel_Eth", "/MICROSAR/ComM/ComMConfigSet/ComMChannel")
        + _cont("CN_VLAN10_11223344", "/MICROSAR/ComM/ComMConfigSet/ComMChannel")
        + _cont("CN_VLAN10_55667788", "/MICROSAR/ComM/ComMConfigSet/ComMUser")))])
    + _module("TcpIp", [_cont("TcpIpConfig", TI, subs=(
        _cont("TcpIpCtrl", f"{TI}/TcpIpCtrl", "",
              _ref(f"{TI}/TcpIpCtrl/TcpIpEthIfCtrlRef", f"{A}/EthIf/EthIfConfigSet/EthIfCtrl_0"))
        + _cont("CN_VLAN10_99aabbcc", f"{TI}/TcpIpCtrl", "",
                _ref(f"{TI}/TcpIpCtrl/TcpIpEthIfCtrlRef", f"{A}/EthIf/EthIfConfigSet/CN_VLAN10_11223344"))
        + _addr("TcpIpLocalAddr_Multi", "TCPIP_MULTICAST", "239.0.0.9")
        + _addr("TcpIpLocalAddr_Unicast", "TCPIP_UNICAST", "192.168.10.11")
        + _addr("NEP_BodyCtrl_deadbeef", "TCPIP_UNICAST", "192.168.10.11")))])
    + _module("SoAd", [_cont("SoAdConfig", "/MICROSAR/SoAd/SoAdConfig", subs=(
        _group("Diag_Group", "TcpIpLocalAddr_Unicast") + _group("SA_BodyCtrl_cafebabe", "NEP_BodyCtrl_deadbeef")))])
    + '</ELEMENTS></AR-PACKAGE></AR-PACKAGES></AUTOSAR>\n')


class AdoptTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.tmp, "Config", "ECUC"))
        self.ecuc = os.path.join(self.tmp, "Config", "ECUC", "Demo_ecuc.arxml")
        with open(self.ecuc, "w", encoding="utf-8") as fh:
            fh.write(ECUC)
        self.dpa = os.path.join(self.tmp, "Demo.dpa")
        with open(self.dpa, "w", encoding="utf-8") as fh:
            fh.write("<Project><Folders><ECUC>.\\Config\\ECUC</ECUC></Folders></Project>")
        self.cfg = EthDbConfig.load(NETWORK)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _plan(self, local=""):
        m = adopt.load_model(self.dpa)
        return m, adopt.plan(m, self.cfg, "BodyCtrl", local)

    def test_plan(self):
        m, p = self._plan()
        self.assertEqual(sorted(m.path_of(e) for e in p.remove), [
            f"{A}/ComM/ComMConfigSet/CN_VLAN10_11223344", f"{A}/ComM/ComMConfigSet/CN_VLAN10_55667788",
            f"{A}/Eth/EthConfigSet/CT_VLAN10_0a1b2c3d", f"{A}/EthIf/EthIfConfigSet/CN_VLAN10_11223344",
            f"{A}/EthSM/CN_VLAN10_11223344", f"{A}/TcpIp/TcpIpConfig/CN_VLAN10_99aabbcc",
            f"{A}/TcpIp/TcpIpConfig/NEP_BodyCtrl_deadbeef"])
        self.assertEqual([m.path_of(e) for e in p.groups], [f"{A}/SoAd/SoAdConfig/SA_BodyCtrl_cafebabe"])
        self.assertEqual(p.local.name, "TcpIpLocalAddr_Unicast")       # unicast, same IP as BodyCtrl
        self.assertEqual(p.local.ip, "192.168.10.11")
        self.assertIsNone(p.local.vlan)
        self.assertTrue(any("VLAN none" in w and "VLAN 10" in w for w in p.warnings), p.warnings)
        self.assertFalse(any("has IP" in w for w in p.warnings), p.warnings)

    def test_unknown_local(self):
        m = adopt.load_model(self.dpa)
        with self.assertRaises(adopt.AdoptError):
            adopt.plan(m, self.cfg, "BodyCtrl", "NoSuchAddr")

    def test_apply(self):
        m, p = self._plan()
        saved = adopt.apply(m, p)
        self.assertEqual(saved, [os.path.abspath(self.ecuc)])
        root = etree.parse(self.ecuc).getroot()
        names = [e.text for e in root.iter(NS + "SHORT-NAME")]
        for gone in ("CT_VLAN10_0a1b2c3d", "CN_VLAN10_11223344", "CN_VLAN10_55667788", "CN_VLAN10_99aabbcc",
                     "NEP_BodyCtrl_deadbeef"):
            self.assertNotIn(gone, names)
        for kept in ("EthCtrl_0", "EthIfCtrl_0", "EthSMNetwork", "ComMChannel_Eth", "TcpIpCtrl",
                     "TcpIpLocalAddr_Unicast", "SA_BodyCtrl_cafebabe", "Diag_Group"):
            self.assertIn(kept, names)
        # removal notes on the parents, as DaVinci writes them
        notes = {}
        for a in root.iter(NS + "ANNOTATION"):
            if a.findtext(NS + "ANNOTATION-ORIGIN") == "DV:RemovedDerivedContainer":
                owner = a.getparent().getparent()
                notes.setdefault(owner.findtext(NS + "SHORT-NAME"), []).append(a.findtext(f"{NS}LABEL/{NS}L-4"))
        self.assertEqual({k: sorted(v) for k, v in notes.items()}, {
            "EthConfigSet": ["CT_VLAN10_0a1b2c3d"], "EthIfConfigSet": ["CN_VLAN10_11223344"],
            "EthSM": ["CN_VLAN10_11223344"], "ComMConfigSet": ["CN_VLAN10_11223344", "CN_VLAN10_55667788"],
            "TcpIpConfig": ["CN_VLAN10_99aabbcc", "NEP_BodyCtrl_deadbeef"]})
        # module-level note sits before DEFINITION-REF (schema order)
        eth_sm = [e for e in root.iter(NS + "ECUC-MODULE-CONFIGURATION-VALUES")
                  if e.findtext(NS + "SHORT-NAME") == "EthSM"][0]
        self.assertEqual([etree.QName(c).localname for c in eth_sm][:3],
                         ["SHORT-NAME", "ANNOTATIONS", "DEFINITION-REF"])
        # the derived socket group uses the project's address, marked user-defined
        grp = [e for e in root.iter(NS + "ECUC-CONTAINER-VALUE")
               if e.findtext(NS + "SHORT-NAME") == "SA_BodyCtrl_cafebabe"][0]
        ref = grp.find(f"{NS}REFERENCE-VALUES/{NS}ECUC-REFERENCE-VALUE")
        self.assertEqual(ref.findtext(NS + "VALUE-REF"), f"{A}/TcpIp/TcpIpConfig/TcpIpLocalAddr_Unicast")
        self.assertEqual([etree.QName(c).localname for c in ref], ["DEFINITION-REF", "ANNOTATIONS", "VALUE-REF"])
        self.assertEqual(ref.findtext(f"{NS}ANNOTATIONS/{NS}ANNOTATION/{NS}ANNOTATION-ORIGIN"), "DV:UserDefined")
        # a second run finds nothing left to remove and knows what was removed
        m, p = self._plan()
        self.assertEqual(p.remove, [])
        self.assertEqual(len(p.done), 5)          # CN_VLAN10_11223344 three times
        self.assertFalse(p.pending())
        adopt.apply(m, p)
        root = etree.parse(self.ecuc).getroot()
        origins = [a.text for a in root.iter(NS + "ANNOTATION-ORIGIN")]
        self.assertEqual(origins.count("DV:RemovedDerivedContainer"), 7)
        self.assertEqual(origins.count("DV:UserDefined"), 1)

    def test_other_ip_warns(self):
        self.cfg.node("BodyCtrl").ip = "192.168.10.99"
        _m, p = self._plan()
        self.assertEqual(p.local.name, "TcpIpLocalAddr_Unicast")        # first IPv4 unicast address
        self.assertTrue(any("has IP 192.168.10.11" in w for w in p.warnings), p.warnings)


if __name__ == "__main__":
    unittest.main()
