"""Prüft die Mesh-Rechenfunktionen gegen die Beispieldaten der
Bluetooth-Mesh-Spezifikation (Mesh Profile 1.0.1, Kapitel 8).

Aufruf:  python3 -m unittest panel/licht/test_mesh.py
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import mesh  # noqa: E402

h = bytes.fromhex


class SpecSamples(unittest.TestCase):
    def test_s1(self):
        self.assertEqual(mesh.s1(b"test"), h("b73cefbd641ef2ea598c2b6efb62f79c"))

    def test_k1(self):
        self.assertEqual(
            mesh.k1(h("3216d1509884b533248541792b877f98"),
                    h("2ba14ffa0df84a2831938d57d276cab4"),
                    h("5a09d60797eeb4478aada59db3352a0d")),
            h("f6ed15a8934afbe7d83e8dcb57fcf5d7"))

    def test_k2(self):
        nid, enc, priv = mesh.k2(h("f7a2a44f8e8a8029064f173ddc1e2b00"))
        self.assertEqual(nid, 0x7F)
        self.assertEqual(enc, h("9f589181a0f50de73c8070c7a6d27f46"))
        self.assertEqual(priv, h("4c715bd4a64b938f99b453351653124f"))

    def test_k3(self):
        self.assertEqual(mesh.k3(h("f7a2a44f8e8a8029064f173ddc1e2b00")), h("ff046958233db014"))

    def test_k4(self):
        self.assertEqual(mesh.k4(h("3216d1509884b533248541792b877f98")), 0x38)
        self.assertEqual(mesh.AppKey(h("63964771734fbd76e3b40519d1d94a48")).aid, 0x26)

    def test_netkey_derivations(self):
        nk = mesh.NetKey(h("7dd7364cd842ad18c17c2b820c84c3d6"))
        self.assertEqual(nk.nid, 0x68)
        self.assertEqual(nk.encryption_key, h("0953fa93e7caac9638f58820220a398e"))
        self.assertEqual(nk.privacy_key, h("8b84eedec100067d670971dd2aa700cf"))
        self.assertEqual(nk.network_id, h("3ecaff672f673370"))
        self.assertEqual(nk.identity_key, h("84396c435ac48560b5965385253e210c"))

    def test_node_identity(self):
        nk = mesh.NetKey(h("7dd7364cd842ad18c17c2b820c84c3d6"))
        data = h("0100861765aefcc57b34ae608fbbc1f2c6")
        self.assertTrue(nk.matches_node_identity(data[1:9], data[9:17], 0x1201))
        self.assertFalse(nk.matches_node_identity(data[1:9], data[9:17], 0x1202))

    # 8.3.16 Message #16: Config AppKey Status vom Low Power Node 0x1201 an 0x0003
    M16 = dict(seq=0x000006, src=0x1201, dst=0x0003, iv=0x12345678, ttl=0x0B)

    def test_message_16_encode(self):
        nk = mesh.NetKey(h("7dd7364cd842ad18c17c2b820c84c3d6"))
        devkey = h("9d6dd0e96eb25dc19a40ed9914f8f03f")
        m = self.M16
        lower = mesh.encode_access(devkey, m["seq"], m["src"], m["dst"], m["iv"],
                                   h("800300563412"), device_key=True)
        self.assertEqual(lower, h("00") + h("89511bf1d1a81c11dcef"))
        pdu = mesh.encode_network_pdu(nk, m["iv"], 0, m["ttl"], m["seq"], m["src"],
                                      m["dst"], lower)
        self.assertEqual(pdu, h("68e80e5da5af0e6b9be7f5a642f2f98680e61c3a8b47f228"))

    def test_message_16_decode(self):
        nk = mesh.NetKey(h("7dd7364cd842ad18c17c2b820c84c3d6"))
        d = mesh.decode_network_pdu(nk, 0x12345678,
                                    h("68e80e5da5af0e6b9be7f5a642f2f98680e61c3a8b47f228"))
        self.assertIsNotNone(d)
        self.assertEqual((d["src"], d["dst"], d["seq"], d["ttl"], d["ctl"]),
                         (0x1201, 0x0003, 6, 0x0B, 0))
        self.assertEqual(d["transport"], h("00") + h("89511bf1d1a81c11dcef"))
        # Falscher Schlüssel -> None
        other = mesh.NetKey(h("f7a2a44f8e8a8029064f173ddc1e2b00"))
        self.assertIsNone(mesh.decode_network_pdu(other, 0x12345678, h("68" + "00" * 23)))


class RoundTrips(unittest.TestCase):
    def setUp(self):
        self.nk = mesh.NetKey(h("7dd7364cd842ad18c17c2b820c84c3d6"))
        self.ak = mesh.AppKey(h("63964771734fbd76e3b40519d1d94a48"))

    def test_appkey_message_roundtrip(self):
        payload = mesh.msg_hsl_set(32768, 0x5555, 0xFFFF, 7)
        self.assertEqual(len(payload), 9)
        lower = mesh.encode_access(self.ak, 42, 0x7F00, 0x0004, 0, payload)
        self.assertEqual(lower[0], 0x40 | self.ak.aid)
        pdu = mesh.encode_network_pdu(self.nk, 0, 0, 7, 42, 0x7F00, 0x0004, lower)
        d = mesh.decode_network_pdu(self.nk, 0, pdu)
        self.assertEqual(d["src"], 0x7F00)
        self.assertEqual(mesh.decode_access(self.ak, d["seq"], d["src"], d["dst"], 0,
                                            d["transport"]), payload)

    def test_proxy_config_roundtrip(self):
        pdu = mesh.proxy_set_filter_reject_list(self.nk, 5, 99, 0x7F00)
        d = mesh.decode_network_pdu(self.nk, 5, pdu, proxy_config=True)
        self.assertEqual((d["ctl"], d["ttl"], d["dst"], d["transport"]), (1, 0, 0, b"\x00\x01"))

    def test_proxy_segmentation(self):
        data = bytes(range(45))
        segs = mesh.proxy_segments(mesh.PDU_NETWORK, data, max_payload=19)
        self.assertEqual(len(segs), 3)
        self.assertTrue(all(len(s) <= 20 for s in segs))
        r = mesh.ProxyReassembler()
        out = [r.feed(s) for s in segs]
        self.assertEqual(out[:2], [None, None])
        self.assertEqual(out[2], (mesh.PDU_NETWORK, data))
        self.assertEqual(r.feed(mesh.proxy_segments(1, b"abc")[0]), (1, b"abc"))

    def test_status_parsing(self):
        self.assertEqual(mesh.parse_status(h("820401")), {"on": True})
        self.assertEqual(mesh.parse_status(h("8278") + bytes([0, 0x80, 0x55, 0x55, 0xFF, 0xFF])),
                         {"lightness": 0x8000, "hue": 0x5555, "saturation": 0xFFFF})
        self.assertEqual(mesh.parse_status(h("8260") + bytes([0xFF, 0xFF, 0x8C, 0x0A])),
                         {"lightness": 0xFFFF, "temperature": 2700, "mode": "weiss"})


if __name__ == "__main__":
    unittest.main()
