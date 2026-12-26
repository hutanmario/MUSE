"""Reciprocal rank fusion. Each channel contributes once per artwork."""
from collections import Counter


def fuziune_rrf(liste, k=60):
    if k < 0:
        raise ValueError("The rank constant must be nonnegative")
    scores = Counter()
    for channel in liste:
        seen = set()
        for key in channel:
            if key not in seen:
                seen.add(key)
                scores[key] += 1.0 / (len(seen) + k)
    return sorted(scores.items(), key=lambda pair: (-pair[1], pair[0]))
