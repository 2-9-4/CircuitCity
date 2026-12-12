import unittest
from spike import add_note, compare, children, fixture_check, MARK

SAMPLE = '(kicad_sch (version 20250114) (uuid "root")\n' \
         ' (text "human edit (keep) \\"quoted\\"" (at 1 2 0) (uuid "a"))\n' \
         ' (sheet (at 10 20) (uuid "s") (unknown (nested "opaque"))))\n'

class RoundtripTests(unittest.TestCase):
    def test_preserve_bytes(self):
        result = add_note(SAMPLE)
        self.assertTrue(compare(SAMPLE, result)["unrelated_objects_preserved"])
        self.assertEqual(result[:SAMPLE.rfind(")")], SAMPLE[:SAMPLE.rfind(")")])
        self.assertEqual(result[result.rfind(")"):], SAMPLE[SAMPLE.rfind(")"):])
    def test_detect_loss(self):
        self.assertFalse(compare(SAMPLE, add_note(SAMPLE).replace("opaque", "lost"))["unrelated_objects_preserved"])
    def test_detect_geometry_change(self):
        self.assertFalse(compare(SAMPLE, add_note(SAMPLE).replace("(at 1 2 0)", "(at 2 2 0)"))["unrelated_objects_preserved"])
    def test_malformed(self):
        for s in ['(kicad_sch (text "unterminated))', '(kicad_sch', '(kicad_sch) extra']:
            with self.subTest(s=s), self.assertRaises(ValueError):
                add_note(s)
    def test_duplicate(self):
        with self.assertRaises(ValueError):
            add_note(add_note(SAMPLE))
    def test_fixture(self):
        components = [(f"R{i}", "10k", "R", (("names", "/" + ("A" if i < 3 else "B") + "/"),), "")
                      for i in range(1, 5)]
        nets = [(str(j), nodes) for j, nodes in enumerate([
            [("R1","1")], [("R1","2"),("R2","1")], [("R2","2")],
            [("R3","1")], [("R3","2"),("R4","1")], [("R4","2")]])]
        self.assertTrue(fixture_check({"components": components,"nets": nets})["expected_connectivity"])
        nets[0][1].append(("R3","1"))
        self.assertFalse(fixture_check({"components": components,"nets": nets})["expected_connectivity"])

if __name__ == "__main__":
    unittest.main()
