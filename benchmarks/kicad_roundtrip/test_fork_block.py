import unittest
from fork_block import retarget, prune_instances, new_root_uuid

ROOT='''(kicad_sch (uuid "root")
(sheet (uuid "a") (property "Sheetfile" "shared.kicad_sch"))
(sheet (uuid "b") (property "Sheetfile" "shared.kicad_sch"))
(group (uuid "g") (members "a")))'''
SYMBOL='''(symbol (uuid "{id}") (instances (project "blocktest"
(path "/root/a" (reference "{a}") (unit 1))
(path "/root/b" (reference "{b}") (unit 1)))))'''
SHEET='(kicad_sch (uuid "child") '+SYMBOL.format(id="s1",a="R1",b="R3")+SYMBOL.format(id="s2",a="R2",b="R4")+')'

class ForkTests(unittest.TestCase):
    def test_retarget(self):
        result=retarget(ROOT,"a","shared.kicad_sch","fork.kicad_sch")
        self.assertEqual(result,ROOT.replace('"shared.kicad_sch"','"fork.kicad_sch"',1))
        self.assertIn('(members "a")',result)
    def test_prune(self):
        a=prune_instances(SHEET,"blocktest","/root/a",True)
        b=prune_instances(SHEET,"blocktest","/root/a",False)
        self.assertNotIn('"/root/b"',a)
        self.assertNotIn('"/root/a"',b)
        self.assertIn('(uuid "s1")',a)
        self.assertIn('(uuid "s1")',b)
    def test_root_uuid(self):
        self.assertNotIn('(uuid "child")',new_root_uuid(SHEET))
        self.assertIn('(uuid "s1")',new_root_uuid(SHEET))

if __name__=="__main__":
    unittest.main()
