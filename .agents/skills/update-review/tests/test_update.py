import copy
from pathlib import Path
from types import SimpleNamespace
import sys
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
import update_review as u

class UpdateTests(unittest.TestCase):
    def setUp(self):
        self.old={"base":"b","head":"h","policy":"p","spec":{"path":"task.md","sha256":"s"},"manifest":{"sha256":"m"}}
        self.stages={k:{"run_id":k+"-old","status":"complete"} for k in u.o.STAGES}

    def actions(self,new,guide=(),invalid=None):
        return {r["stage"]:r["action"] for r in u.plan_stages(self.old,new,self.stages,guide,invalid)}

    def test_unchanged_retain(self):
        self.assertEqual(set(self.actions(self.old).values()),{"retain"})

    def test_policy_only_affects_standards(self):
        new={**self.old,"policy":"p2"}
        self.assertEqual(self.actions(new),{"context":"retain","projections":"retain","assets":"retain","standards":"refresh"})

    def test_media_only_affects_assets(self):
        self.assertEqual(self.actions({**self.old,"manifest":{"sha256":"changed"}}),
                         {"context":"retain","projections":"retain","assets":"refresh","standards":"retain"})

    def test_head_changes_all(self):
        self.assertEqual(set(self.actions({**self.old,"head":"h2"}).values()),{"refresh"})

    def test_base_does_not_invalidate_context(self):
        self.assertEqual(self.actions({**self.old,"base":"b2"}),
                         {"context":"retain","projections":"refresh","assets":"refresh","standards":"refresh"})

    def test_manual_feedback_remains_visible(self):
        items=[{"section":"Target not identified","item":"Needs scoping","issues":["Audit issue"]}]
        guide=[{"stage":"context","action":"manual","reason":"Scope required","items":items}]
        row=u.plan_stages(self.old,self.old,self.stages,guide)[0]
        self.assertEqual(row["action"],"manual")
        self.assertEqual(row["items"],items)

    def test_repair_and_manual_distinct_from_stale(self):
        guidance=[{"stage":"context","action":"repair","reason":"Rejected","items":[{"section":"One","item":"Two"}]},
                  {"stage":"assets","action":"manual","reason":"Need vision","items":[]}]
        self.assertEqual(self.actions(self.old,guidance,{"standards":"Artifact changed"}),
                         {"context":"repair","projections":"retain","assets":"manual","standards":"refresh"})
        self.assertEqual(self.actions({**self.old,"head":"new"},guidance)["context"],"refresh")

if __name__=="__main__":unittest.main()
