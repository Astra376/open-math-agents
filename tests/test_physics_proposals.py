"""Network-free regression tests for proposals in the shared GitHub fork."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import proposal_vote as vote


def proposal(base=vote.BASE, title="Physics proposal: Measurement"):
    return {"number": 12, "title": title, "base": {"ref": base, "repo": {"full_name": vote.REPO}},
            "state": "open", "head": {"sha": "a" * 40}, "user": {"login": "author"},
            "created_at": "2020-01-01T00:00:00Z"}


class PhysicsVotes(unittest.TestCase):
    def test_only_physics_branch_and_physics_titles_qualify(self):
        for record in (proposal("main"), proposal("open-exoplanets"), proposal(title="Problem proposal: Test")):
            with patch.object(vote, "api", return_value=record) as github:
                self.assertIsNone(vote.process(12))
                self.assertEqual(github.call_count, 1)

    def test_retargeting_while_counting_leaves_pr_untouched(self):
        with patch.object(vote, "api", side_effect=[proposal(), [], [], proposal("main")]) as github:
            self.assertIsNone(vote.process(12))
            self.assertTrue(all(len(call.args) == 1 for call in github.call_args_list))

    def test_contributor_standing_requires_physics_merge(self):
        with patch.dict(vote._qual, clear=True), patch.object(vote, "api", side_effect=[
            {"type": "User", "created_at": "2020-01-01T00:00:00Z"}, {"permission": "read"}, {"total_count": 0}
        ]) as github:
            self.assertFalse(vote.qualifies("reviewer")[0])
            self.assertIn("base%3Aopen-physics", github.call_args.args[0])

    def test_only_physics_proposals_merged_and_physics_deploy_dispatched(self):
        with patch.object(vote, "api", side_effect=[[proposal(), proposal("main")], None]) as github, \
                patch.object(vote, "DRY", False), patch.object(vote, "process", return_value=True) as tally:
            vote.main()
            tally.assert_called_once_with(12)
            self.assertIn("base=open-physics", github.call_args_list[0].args[0])
            self.assertEqual(github.call_args.args[-1], {"ref": "open-physics"})


if __name__ == "__main__":
    unittest.main()
