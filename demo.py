"""Compare paintings from the frozen MUSE index without inference or a server."""
import argparse
from muse.app.index import load
from muse.encoders import CLIP_SPACE, Vectors, image_scores


def rank(artwork_id, alpha, count):
    records, clip, hsv, _ = load()
    positions = {item["artwork_id"]: i for i, item in enumerate(records)}
    if artwork_id not in positions:
        raise ValueError(f"No artwork with ID {artwork_id} in this snapshot")
    i = positions[artwork_id]
    subject, palette, scores = image_scores(
        Vectors(CLIP_SPACE, clip[i:i+1]), Vectors(CLIP_SPACE, clip), hsv[i], hsv, alpha
    )
    candidates = (j for j in range(len(records)) if j != i)
    order = sorted(candidates, key=lambda j: (-float(scores[j]), records[j]["artwork_id"]))
    return records[i], [(records[j], float(subject[j]), float(palette[j]), float(scores[j]))
                        for j in order[:count]]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artwork", default="cma:136510", help="Catalog ID, e.g. cma:136510")
    parser.add_argument("--alpha", type=float, default=0.25, help="Palette weight between zero and one")
    parser.add_argument("--top", type=int, default=5)
    args = parser.parse_args()
    if not 0 <= args.alpha <= 1 or not 1 <= args.top <= 1499:
        parser.error("Choose alpha in [0,1] and top in [1,1499]")
    try:
        seed, results = rank(args.artwork, args.alpha, args.top)
    except ValueError as exc:
        parser.error(str(exc))
    print(f"{seed['title']}  |  {seed['artwork_id']}  |  palette weight {args.alpha:g}")
    for r, subject, palette, score in results:
        print(f"{score:.3f}  {r['artwork_id']}  {r['title']} ({r['date_display']})")
        print(f"       subject {subject:.3f}   palette {palette:.3f}   {r['source_url']}")


if __name__ == "__main__":
    main()
