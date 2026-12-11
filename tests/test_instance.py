import copy
import unittest

from lerk_vpn.model import SpecError, parse_topology
from lerk_vpn.provision import config_script, instance_script, status_script

from .helpers import RAW


class InstanceTests(unittest.TestCase):
    def topo(self, instance=None):
        raw = copy.deepcopy(RAW)
        if instance is not None:
            raw["nodes"]["fi1"]["instance"] = instance
        return parse_topology(raw)

    def test_default_is_shared_xray(self):
        n = self.topo().nodes["fi1"]
        self.assertEqual((n.service, n.xray_dir, n.marker_path), ("xray", "/usr/local/etc/xray", "/etc/lerk-vpn.json"))
        self.assertIn("общая служба", instance_script(n))

    def test_instance_paths(self):
        n = self.topo("lerk").nodes["fi1"]
        self.assertEqual(n.service, "xray-lerk")
        self.assertEqual(n.xray_dir, "/usr/local/etc/xray-lerk")
        self.assertEqual(n.marker_path, "/etc/lerk-vpn-lerk.json")

    def test_instance_never_touches_shared_service(self):
        n = self.topo("lerk").nodes["fi1"]
        scripts = instance_script(n) + config_script(n) + status_script(n)
        self.assertNotIn("/usr/local/etc/xray/", scripts.replace("/usr/local/etc/xray-lerk", ""))
        self.assertNotIn("restart xray\n", scripts)
        self.assertNotIn("is-active xray ", scripts)
        self.assertIn("xray-lerk.service", instance_script(n))

    def test_bad_instance(self):
        for bad in ("Bad Name", "a;b", "../x", "x" * 30):
            with self.assertRaises(SpecError):
                self.topo(bad)


if __name__ == "__main__":
    unittest.main()


class RuDirectTests(unittest.TestCase):
    def build(self, ru_direct):
        import copy as _c
        from lerk_vpn.xraycfg import build_node_config
        from .helpers import RAW as R
        from lerk_vpn.model import Client
        from lerk_vpn.state import State
        from pathlib import Path
        import tempfile

        raw = _c.deepcopy(R)
        raw["nodes"]["fi1"]["ru_direct"] = ru_direct
        topo = parse_topology(raw)
        clients = [Client("ann", ["main"])]
        state = State(Path(tempfile.mkdtemp()) / "state.json")
        state.ensure(topo, clients)
        return build_node_config(topo, clients, state, "fi1")

    def test_off_by_default(self):
        cfg = self.build(False)
        self.assertFalse(any("geoip:ru" in r.get("ip", []) for r in cfg["routing"]["rules"]))

    def test_ru_goes_direct_before_chain_for_clients_only(self):
        cfg = self.build(True)
        rules = cfg["routing"]["rules"]
        ru = [i for i, r in enumerate(rules) if "geoip:ru" in r.get("ip", []) or "domain:ru" in r.get("domain", [])]
        chain = [i for i, r in enumerate(rules) if r.get("outboundTag", "").startswith("to.")]
        self.assertEqual(len(ru), 2)
        self.assertLess(max(ru), min(chain))
        for i in ru:
            self.assertEqual(rules[i]["outboundTag"], "direct")
            self.assertEqual(rules[i]["user"], ["c.main.ann"])
            self.assertNotIn("geoip:private", rules[i].get("ip", []))
        self.assertTrue(any(o["tag"] == "direct" for o in cfg["outbounds"]))
        self.assertTrue(cfg["inbounds"][0]["sniffing"]["enabled"])
