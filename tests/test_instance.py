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
