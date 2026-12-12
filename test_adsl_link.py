import unittest

import adsl_link
import annex_c_bench
import gdmt_init
from ghs_pcm import NegotiationTimeout, simulate_negotiation


class DiscoveryToShowtimeTests(unittest.TestCase):
    def check(self, remote, central, annex, detected):
        selected, heard, delivered = adsl_link.run(remote, central)
        self.assertEqual(selected, annex)
        self.assertEqual({side: set(sets) for side, sets in heard.items()}, detected)
        self.assertEqual(delivered, {"down": True, "up": True})

    def test_remote_preference_selects_annex_b(self):
        self.check("CBA", "AB", "B", {"R": {"A", "B"}, "C": {"A", "B"}})

    def test_annex_a_when_preferred(self):
        self.check("AB", "ABC", "A", {"R": {"A", "B"}, "C": {"A", "B"}})

    def test_central_offering_only_annex_c(self):
        self.check("ABC", "C", "C", {"R": {"C"}, "C": {"C"}})

    def test_no_shared_carrier_set_times_out(self):
        with self.assertRaises(NegotiationTimeout):
            adsl_link.run("B", "A")


class HandoffTests(unittest.TestCase):
    def test_each_bench_refuses_the_other_annex(self):
        c_session = simulate_negotiation(remote_capabilities=adsl_link.modes("C"),
                                         central_capabilities=adsl_link.modes("AC"))
        with self.assertRaisesRegex(RuntimeError, "selected Annex C"):
            gdmt_init.run(remote_capabilities=adsl_link.modes("C"),
                          central_capabilities=adsl_link.modes("AC"), ghs=c_session)
        a_session = simulate_negotiation(remote_capabilities=adsl_link.modes("A"),
                                         central_capabilities=adsl_link.modes("AC"))
        with self.assertRaisesRegex(ValueError, "selected Annex A"):
            annex_c_bench.run((), (), ghs=a_session)


if __name__ == "__main__":
    unittest.main()
