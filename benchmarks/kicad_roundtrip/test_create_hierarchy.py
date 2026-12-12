import unittest
from create_hierarchy import generate, validate, ids, CHILD, NAMES
from spike import children
from collections import Counter

ROOT='''(kicad_sch (version 20250114) (uuid "root") (sheet (uuid "old")
(property "Sheetname" "old") (property "Sheetfile" "channel.kicad_sch")))'''
CH='''(kicad_sch (version 20250114) (generator "eeschema") (uuid "child") (paper "A4")
(lib_symbols (symbol "Device:R" (symbol "R_1_1"
(pin passive line (at 0 3.81 270) (number "1"))
(pin passive line (at 0 -3.81 90) (number "2"))))))'''

class GenerationTests(unittest.TestCase):
    def test_deterministic(self):
        a=generate(ROOT,CH,"fixture")
        self.assertEqual(a,generate(ROOT,CH,"fixture"))
        root,child,mid=a
        self.assertFalse(Counter(t for t,_,_ in children(ROOT))-Counter(t for t,_,_ in children(root)))
        self.assertEqual(sum(t[1]=="sheet" for t,_,_ in children(root)),3)
        self.assertEqual(sum(t[1]=="symbol" for t,_,_ in children(child)),2)
        self.assertIn(mid,child)
        self.assertIn(CHILD,root)
    def test_expected_instances(self):
        u=ids("root")
        after={"components":[],"nets":[]}
        for i,name in enumerate(NAMES):
            a,b="R"+str(5+2*i),"R"+str(6+2*i)
            for j,ref in enumerate((a,b)):
                after["components"].append([ref,"4.7k","Resistor_SMD:R_0805_2012Metric",
                    [["tstamps","/"+u(name)+"/"]],u("resistor"+str(j))])
            after["nets"] += [[name+"IN",[[a,"1"]]],[name+"MID",[[a,"2"],[b,"1"]]],[name+"OUT",[[b,"2"]]]]
        before={"components":[],"nets":[]}
        self.assertTrue(validate(before,after,"root")["new_connectivity_correct"])
        after["nets"][1][1].pop()
        self.assertFalse(validate(before,after,"root")["new_connectivity_correct"])

if __name__=="__main__":
    unittest.main()
