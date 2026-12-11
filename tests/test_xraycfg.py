import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from lerk_vpn.xraycfg import apply_order, build_node_config, client_links, users_at

from .helpers import make


def outbound(cfg, tag):
    return next(o for o in cfg["outbounds"] if o["tag"] == tag)


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.topo, self.clients, self.state = make()

    def test_entry_has_only_enabled_clients(self):
        emails = [e for _, e, _ in users_at(self.topo, self.clients, self.state, "fi1")]
        self.assertIn("c.main.ann", emails)
        self.assertIn("c.triple.ann", emails)
        self.assertNotIn("c.main.off", emails)

    def test_relay_has_hop_user_and_forwards(self):
        cfg = build_node_config(self.topo, self.clients, self.state, "de1")
        emails = [c["email"] for c in cfg["inbounds"][0]["settings"]["clients"]]
        self.assertIn("h.triple.0", emails)
        self.assertIn("c.solo.bob", emails)
        out = outbound(cfg, "to.triple")
        target = out["settings"]["vnext"][0]
        self.assertEqual(target["address"], "203.0.113.12")
        self.assertEqual(target["port"], 8443)
        self.assertEqual(target["users"][0]["id"], self.state.hop_uuid("triple", 1))
        self.assertEqual(out["streamSettings"]["realitySettings"]["publicKey"], self.state.node("fr1")["public_key"])

    def test_exit_routes_to_direct_and_blocks_private(self):
        cfg = build_node_config(self.topo, self.clients, self.state, "fr1")
        rules = cfg["routing"]["rules"]
        self.assertEqual(rules[0]["outboundTag"], "api")
        self.assertEqual(rules[1]["outboundTag"], "block")
        self.assertEqual(rules[1]["ip"], ["geoip:private"])
        by_tag = {tuple(r.get("user", [])): r["outboundTag"] for r in rules if "user" in r}
        self.assertEqual(by_tag[("h.main.0",)], "direct")
        self.assertEqual(by_tag[("h.triple.1",)], "direct")
        self.assertTrue(cfg["inbounds"][0]["sniffing"]["routeOnly"])
        self.assertEqual(cfg["inbounds"][0]["port"], 8443)

    def test_entry_not_exit_has_no_direct(self):
        cfg = build_node_config(self.topo, self.clients, self.state, "fi1")
        tags = [o["tag"] for o in cfg["outbounds"]]
        self.assertNotIn("direct", tags)
        self.assertEqual(set(tags), {"block", "to.main", "to.triple"})
        self.assertNotIn("sniffing", cfg["inbounds"][0])

    def test_first_outbound_is_block_for_unmatched(self):
        cfg = build_node_config(self.topo, self.clients, self.state, "de1")
        self.assertEqual(cfg["outbounds"][0]["tag"], "block")

    def test_single_node_chain_goes_direct(self):
        cfg = build_node_config(self.topo, self.clients, self.state, "de1")
        solo = next(r for r in cfg["routing"]["rules"] if r.get("user") == ["c.solo.bob"])
        self.assertEqual(solo["outboundTag"], "direct")

    def test_apply_order_exit_first(self):
        order = apply_order(self.topo)
        self.assertLess(order.index("fr1"), order.index("de1"))
        self.assertLess(order.index("de1"), order.index("fi1"))

    def test_link_fields(self):
        ann = self.clients[0]
        links = client_links(self.topo, self.state, ann)
        self.assertEqual(len(links), 2)
        url = urlparse(links[0])
        q = parse_qs(url.query)
        self.assertEqual(url.scheme, "vless")
        self.assertEqual(url.hostname, "203.0.113.10")
        self.assertEqual(url.port, 443)
        self.assertEqual(url.username, self.state.client_uuid("ann", "main"))
        self.assertEqual(q["security"], ["reality"])
        self.assertEqual(q["sni"], ["dl.google.com"])
        self.assertEqual(q["pbk"], [self.state.node("fi1")["public_key"]])
        self.assertEqual(q["flow"], ["xtls-rprx-vision"])
        self.assertTrue(links[0].endswith("#FI-FR-ann"))

    def test_link_name_with_flag_and_description(self):
        import base64
        from urllib.parse import unquote

        from lerk_vpn.model import Client, parse_topology
        from lerk_vpn.state import State
        from lerk_vpn.xraycfg import flag

        self.assertEqual(flag("de"), "\U0001F1E9\U0001F1EA")
        self.assertEqual(flag(""), "")
        topo = parse_topology({
            "nodes": {
                "ru": {"host": "203.0.113.1", "country": "RU"},
                "de": {"host": "203.0.113.2", "country": "DE"},
                "de2": {"host": "203.0.113.3", "country": "DE"},
                "nl": {"host": "203.0.113.4", "country": "NL"},
            },
            "chains": {
                "ru-de": {"path": ["ru", "de"], "title": "RU-DE"},
                "de-only": {"path": ["de2"], "title": "DE"},
                "nl": {"path": ["nl"]},
            },
        })
        clients = [Client("ann", ["ru-de", "de-only", "nl"])]
        st = State(Path(tempfile.mkdtemp()) / "state.json")
        st.ensure(topo, clients)
        frags = [link.split("#", 1)[1] for link in client_links(topo, st, clients[0])]
        names = [unquote(f.split("?serverDescription=")[0]) for f in frags]
        descs = [base64.b64decode(f.split("?serverDescription=")[1]).decode() for f in frags]
        self.assertEqual(names[0], "\U0001F1E9\U0001F1EA Германия-1")
        self.assertEqual(names[1], "\U0001F1E9\U0001F1EA Германия-2")
        self.assertEqual(names[2], "\U0001F1F3\U0001F1F1 Нидерланды")
        self.assertEqual(descs[0], "Каскад RU → DE · Reality")
        self.assertEqual(descs[2], "VLESS · Reality")
        self.assertTrue(all(len(d) <= 30 for d in descs))

    def test_extra_sni_accepted_but_not_in_links(self):
        from lerk_vpn.model import Client, parse_topology
        from lerk_vpn.state import State
        from lerk_vpn.xraycfg import build_node_config

        punycode = "xn----7sbbdrcbtsfnu5aey.xn--p1ai"
        topo = parse_topology({"nodes": {"a": {"host": "203.0.113.1", "sni": punycode, "extra_sni": ["ya.ru", punycode]}},
                               "chains": {"d": {"path": ["a"]}}})
        self.assertEqual(topo.nodes["a"].extra_sni, ("ya.ru",))
        clients = [Client("ann", ["d"])]
        st = State(Path(tempfile.mkdtemp()) / "state.json")
        st.ensure(topo, clients)
        cfg = build_node_config(topo, clients, st, "a")
        reality = cfg["inbounds"][0]["streamSettings"]["realitySettings"]
        self.assertEqual(reality["serverNames"], [punycode, "ya.ru"])
        self.assertEqual(reality["dest"], f"{punycode}:443")
        link = client_links(topo, st, clients[0])[0]
        self.assertIn(f"sni={punycode}", link)
        self.assertNotIn("ya.ru", link)

    def test_idle_default_xray_disabled_only_with_instance(self):
        from lerk_vpn.provision import xray_script

        self.assertIn("systemctl disable --now xray", xray_script(None, "lerk"))
        self.assertNotIn("disable --now xray", xray_script(None))

    def test_state_is_stable_between_ensure_calls(self):
        before = dict(self.state.data["nodes"]["fi1"])
        self.state.ensure(self.topo, self.clients)
        self.assertEqual(before, self.state.data["nodes"]["fi1"])


class StatsTests(unittest.TestCase):
    def test_stats_api_is_local_only(self):
        topo, clients, state = make()
        cfg = build_node_config(topo, clients, state, "fi1")
        api = next(i for i in cfg["inbounds"] if i["tag"] == "api-in")
        self.assertEqual(api["listen"], "127.0.0.1")
        self.assertEqual(cfg["api"]["services"], ["StatsService"])
        self.assertTrue(cfg["policy"]["levels"]["0"]["statsUserDownlink"])
        self.assertEqual(cfg["routing"]["rules"][0]["inboundTag"], ["api-in"])


class FlowMuxTests(unittest.TestCase):
    def test_mux_on_hop_without_flow(self):
        from lerk_vpn.model import parse_topology
        from lerk_vpn.xraycfg import build_node_config, client_links

        topo = parse_topology({"nodes": {"a": {"host": "203.0.113.1"}, "b": {"host": "203.0.113.2", "flow": "", "mux": True, "mux_concurrency": 16, "port": 8443}}, "chains": {"c": {"path": ["a", "b"]}}})
        import tempfile
        from pathlib import Path
        from lerk_vpn.model import Client
        from lerk_vpn.state import State

        clients = [Client("ann", ["c"])]
        st = State(Path(tempfile.mkdtemp()) / "s.json")
        st.ensure(topo, clients)
        cfg = build_node_config(topo, clients, st, "a")
        hop = next(o for o in cfg["outbounds"] if o["tag"].startswith("to."))
        self.assertEqual(hop["mux"], {"enabled": True, "concurrency": 16})
        self.assertEqual(hop["settings"]["vnext"][0]["port"], 8443)
        self.assertEqual(hop["settings"]["vnext"][0]["users"][0]["flow"], "")
        self.assertIn("flow=xtls-rprx-vision", client_links(topo, st, clients[0])[0])
        topo2 = parse_topology({"nodes": {"a": {"host": "203.0.113.1", "flow": "", "port": 2053}}, "chains": {"c": {"path": ["a"]}}})
        self.assertNotIn("flow=", client_links(topo2, st, clients[0])[0])


class DirectChainTests(unittest.TestCase):
    def test_single_server_chain_goes_direct(self):
        import tempfile
        from pathlib import Path
        from lerk_vpn.model import Client, parse_topology
        from lerk_vpn.state import State

        topo = parse_topology({"nodes": {"a": {"host": "203.0.113.1", "port": 2053, "mux": False}}, "chains": {"d": {"path": ["a"], "title": "FI-direct"}}})
        clients = [Client("ann", ["d"])]
        st = State(Path(tempfile.mkdtemp()) / "s.json")
        st.ensure(topo, clients)
        cfg = build_node_config(topo, clients, st, "a")
        self.assertEqual(len(cfg["inbounds"][0]["settings"]["clients"]), 1)
        rule = next(r for r in cfg["routing"]["rules"] if r.get("user"))
        self.assertEqual(rule["outboundTag"], "direct")
        self.assertTrue(client_links(topo, st, clients[0])[0].startswith("vless://"))
        self.assertIn(":2053?", client_links(topo, st, clients[0])[0])
