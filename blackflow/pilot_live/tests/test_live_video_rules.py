"""Check evidence packets with the same shape as the host's live callback."""
from unittest import TestCase
from unittest.mock import patch

from bfpilot import llm_decision as llm, types as T


class HostPacketVideo(TestCase):
    def test_guide_table_cannot_bypass_scope_via_generic_lookup(self):
        wrong = dict(path="knowledge/sources/BV1nHYc6XEFF_awsdf9_决策条件.md",section="会串分队",
                     title="地质调查",excerpt="误用其他分队",kind="笔记")
        state = T.RunState(floor=1, squad_name="地质调查分队", target_ending="II", difficulty=13)
        ctx = T.Ctx(state, T.PilotConfig(), None, None)
        board = dict(nodes=[{"kind":"未知的诡秘"}],residents=[],utopia={},
                     template_fit="吻合",template="floor-1-horizontal-fork")
        live = dict(goals=dict(squad=state.squad_name,difficulty=13,ending="II"),
                    page=dict(kind="map"),choices=[dict(label="移动")],inventory={})
        with patch("guide.search.prepare",return_value={"version":"test"}), \
             patch.object(llm,"_lookup",return_value=[wrong]):
            _, evidence = llm.references(ctx, "整层路线",board,(),live=live)
        self.assertNotIn(wrong["excerpt"],str(evidence))
        clips = [d for d in evidence if d.get("video") and d["path"].endswith("_决策条件.md")]
        self.assertTrue(any("单绿双尽头" in q["title"] for q in clips))
        self.assertTrue(all("通用" in q["title"] for q in clips))
        self.assertEqual([e["id"] for e in evidence],list(range(1,len(evidence)+1)))
