"""
How far down the search results is the answer? No answer-model calls,
only one embedding call per answerable question.

Run from the repo root:
    python -m eval.retrieval_check              # dev and hard questions

exact section  = the section named in questions.json is in the top k
answer phrases = the expected key phrases appear somewhere in the top k text,
                 even if from another section (lenient: short words match easily)
"""
import json
import sys
from pathlib import Path

from app import graph
# importing compare also makes embedding calls wait out rate limits
from eval.compare import normalise, section_map

HERE = Path(__file__).parent
DEPTHS = (4, 10, 20)


def check(q, sections):
    matches = graph.index.query(vector=graph.embed(q["question"]), top_k=max(DEPTHS), include_metadata=True)["matches"]
    found = [sections.get(m["id"]) for m in matches]
    wanted = [(q["expected_source_files"][0], q["expected_section"])]
    if "also_needs" in q:
        wanted.append(tuple(q["also_needs"]))
    # with two sections, both are needed, so the deeper one counts
    ranks = [found.index(w) + 1 if w in found else None for w in wanted]
    exact = None if None in ranks else max(ranks)

    phrases = [normalise(p.strip()) for p in q["expected_answer_contains"].split(",")]
    text, by_text = "", None
    for rank, m in enumerate(matches, 1):
        text += normalise(m["metadata"]["text"])
        if all(p in text for p in phrases):
            by_text = rank
            break
    return {"id": q["id"], "split": q["split"], "kind": q.get("kind", "simple"), "question": q["question"],
            "exact_rank": exact, "phrase_rank": by_text,
            "top4": [" | ".join(s) if s else "?" for s in found[:4]]}


def line(rows, key):
    return "   ".join(f"top {k}: {sum(1 for r in rows if r[key] and r[key] <= k)}/{len(rows)}" for k in DEPTHS)


def main():
    splits = sys.argv[1:] or ["dev", "hard"]
    questions = json.loads((HERE / "questions.json").read_text(encoding="utf-8"))
    sections, rows = section_map(), []
    for q in questions:
        if q["split"] in splits and q["category"] == "grounded":
            rows.append(check(q, sections))

    for split in splits:
        group = [r for r in rows if r["split"] == split]
        if group:
            print(f"\n{split} ({len(group)} answerable questions)")
            print("  exact section   ", line(group, "exact_rank"))
            print("  answer phrases  ", line(group, "phrase_rank"))

    print("\nExact section not in the top 4:")
    for r in rows:
        if not r["exact_rank"] or r["exact_rank"] > 4:
            print(f"\nQ{r['id']} ({r['kind']}) rank: {r['exact_rank'] or 'not in top 20'}  {r['question'][:80]}")
            for name in r["top4"]:
                print("    got:", name)

    out = HERE / "runs" / "retrieval.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(rows, indent=2), encoding="utf-8")
    print(f"\nSaved to {out}")


if __name__ == "__main__":
    main()