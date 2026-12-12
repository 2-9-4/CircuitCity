import unittest
from followup import patch_symbol_value, inspect_changes

SCH = """(kicad_sch
  (lib_symbols (symbol "Device:R" (property "Value" "10k")))
  (symbol (lib_id "Device:R") (uuid "a") (property "Value" "10k" (at 1 2 0)))
  (symbol (lib_id "Device:R") (uuid "b") (property "Value" "10k" (at 3 4 0)))
  (text "10k" (uuid "note")))"""

class FollowupTests(unittest.TestCase):
    def test_targeted_value(self):
        patched = patch_symbol_value(SCH, "a", "10k", "22k")
        self.assertEqual(patched, SCH.replace('"10k" (at 1 2 0)', '"22k" (at 1 2 0)'))
        diff = inspect_changes(SCH, patched)
        self.assertEqual(len(diff["uuid_objects"]), 1)
        self.assertEqual(diff["uuid_objects"][0]["uuid"], "a")
        self.assertEqual(diff["anonymous_added"], [])
    def test_preconditions(self):
        for uid, old in [("missing", "10k"), ("a", "1k")]:
            with self.assertRaises(ValueError):
                patch_symbol_value(SCH, uid, old, "22k")
    def test_geometry_diff(self):
        diff = inspect_changes(SCH, SCH.replace("(at 3 4 0)", "(at 3 5 0)"))
        self.assertEqual(diff["uuid_objects"][0]["uuid"], "b")
    def test_anonymous_change(self):
        diff = inspect_changes(SCH, SCH.replace('Device:R" (property', 'Device:C" (property'))
        self.assertEqual(len(diff["anonymous_removed"]), 1)
        self.assertEqual(len(diff["anonymous_added"]), 1)

if __name__ == "__main__":
    unittest.main()
