import unittest
from pcb_fault import seed, clearance_findings, segments

BOARD='''(kicad_pcb
(segment (start 0 0) (end 4 0) (width 0.2) (layer "F.Cu") (net "A") (uuid "a"))
(segment (start 0 4) (end 2 4) (width 0.2) (layer "F.Cu") (net "B") (uuid "b")))'''

class FaultTests(unittest.TestCase):
    def test_seed(self):
        patched,uid,details=seed(BOARD,1)
        self.assertIn(uid,patched)
        self.assertEqual(segments(patched)[:2],segments(BOARD))
        track=segments(patched)[2]
        self.assertEqual(track["net"],'(net "B")')
        self.assertEqual(track["start"],(1.0,0.25))
        self.assertEqual(track["end"],(3.0,0.25))
    def test_exact_finding(self):
        raw={"violations":[{"type":"clearance","items":[{"uuid":"seed"}]},
                            {"type":"shorting_items","items":[{"uuid":"seed"}]},
                            {"type":"clearance","items":[{"uuid":"other"}]}]}
        self.assertEqual(len(clearance_findings(raw,"seed")),1)
        self.assertFalse(clearance_findings(raw,"missing"))

if __name__=="__main__":
    unittest.main()
