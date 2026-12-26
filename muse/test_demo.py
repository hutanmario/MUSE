import unittest
from demo import rank


class SnapshotTests(unittest.TestCase):
    def test_self_exclusion_and_distinct_rankings(self):
        winners = []
        for alpha in (0, 1):
            seed, results = rank("cma:136510", alpha, 6)
            self.assertEqual(len(results), 6)
            scores = [item[3] for item in results]
            self.assertEqual(scores, sorted(scores, reverse=True))
            for record, subject, palette, score in results:
                self.assertNotEqual(record["artwork_id"], seed["artwork_id"])
                self.assertAlmostEqual(score, palette if alpha else subject)
            winners.append([item[0]["artwork_id"] for item in results])
        self.assertNotEqual(*winners)
