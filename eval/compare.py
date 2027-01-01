"""
Compare plain RAG with the LangGraph flow on the same questions.

Run from the repo root (the API server is not needed):
    python -m eval.compare            # dev questions
    python -m eval.compare hard       # harder tuning questions
    python -m eval.compare test       # only for the final score

Progress is saved after every question. If a quota runs out, run the same
command again later and it continues where it stopped.
"""
import hashlib
import json
import re
import statistics
import sys
import time
from pathlib import Path

from google.genai import errors

from app import graph
from ingest.ingest import CORPUS_DIR, chunk_markdown, make_chunk_id

HERE = Path(__file__).parent
PAUSE = 5  # seconds between questions, not counted in latency
usage = {"llm_calls": 0, "tokens_in": 0, "tokens_out": 0, "waited": 0.0}


class OutOfQuota(Exception):
    pass


def patient(call, is_llm):
    """Wait out rate limits, and count LLM calls and tokens."""
    def wrapped(**kwargs):
        for attempt in range(5):
            try:
                response = call(**kwargs)
                break
            except errors.APIError as e:
                if e.code not in (429, 500, 503):
                    raise
                if attempt == 4:
                    raise OutOfQuota(str(e))
                pause = 20 * (attempt + 1)
                print(f"  API returned {e.code}, waiting {pause}s")
                time.sleep(pause)
                usage["waited"] += pause
        if is_llm:
            meta = getattr(response, "usage_metadata", None)
            usage["llm_calls"] += 1
            usage["tokens_in"] += getattr(meta, "prompt_token_count", 0) or 0
            usage["tokens_out"] += (getattr(meta, "candidates_token_count", 0) or 0) + (
                getattr(meta, "thoughts_token_count", 0) or 0)
        return response
    return wrapped


models = graph.client.models
models.generate_content = patient(models.generate_content, is_llm=True)
models.embed_content = patient(models.embed_content, is_llm=False)


def plain_rag(question):
    """Baseline: retrieve once, call the model once, allow it to refuse."""
    chunks = graph.retrieve_node({"question": question})["chunks"]
    context = "\n\n".join(f"[chunk_id={c['chunk_id']} | source={c['source_file']}]\n{c['text']}" for c in chunks)
    prompt = (
        "Answer the question using ONLY the passages below. Do not use outside knowledge.\n"
        "If the passages do not answer it, reply with exactly NOT_FOUND.\n\n"
        f"Passages:\n{context}\n\nQuestion: {question}\n\n"
        "Otherwise respond in exactly this format:\nANSWER: <your answer>\n"
        "USED_CHUNK_IDS: <comma-separated chunk_ids you relied on>"
    )
    raw = (models.generate_content(model=graph.GENERATION_MODEL, contents=prompt).text or "").strip()
    refused = "NOT_FOUND" in raw
    parts = re.split(r"USED_CHUNK_IDS\s*:", raw, maxsplit=1, flags=re.IGNORECASE)
    answer = re.sub(r"^\s*ANSWER\s*:", "", parts[0], flags=re.IGNORECASE).strip()
    used = parts[1] if len(parts) == 2 else ""
    cited = [] if refused else [c["chunk_id"] for c in chunks if c["chunk_id"] in used]
    return answer, refused, cited, chunks


def langgraph_flow(question):
    result = graph.ask(question)
    refused = result["answer"].startswith("I can't find this")
    cited = [c["chunk_id"] for c in result["citations"]]
    return result["answer"], refused, cited, result["trace"]["retrieved_chunks"]


SYSTEMS = {"plain": plain_rag, "graph": langgraph_flow}


def section_map():
    """chunk_id -> (file, heading), rebuilt the same way ingest builds ids."""
    found = {}
    for path in CORPUS_DIR.glob("*.md"):
        for i, chunk in enumerate(chunk_markdown(path.read_text(encoding="utf-8"), path.name)):
            heading = re.sub(r" \(part \d+\)$", "", chunk["heading"])
            found[make_chunk_id(path.name, i)] = (path.name, heading)
    return found


def normalise(text):
    return re.sub(r"[`*]", "", text.lower()).replace("'", '"')


def run_one(system, q, sections):
    before, start = dict(usage), time.perf_counter()
    row = {"id": q["id"], "answerable": q["category"] == "grounded", "question": q["question"]}
    try:
        answer, refused, cited, chunks = SYSTEMS[system](q["question"])
        want = []
        if row["answerable"]:
            want.append((q["expected_source_files"][0], q["expected_section"]))
        if "also_needs" in q:
            want.append(tuple(q["also_needs"]))
        retrieved = [sections.get(c["chunk_id"]) for c in chunks]
        used = [sections.get(c) for c in cited]
        scores = [c["score"] for c in chunks]
        row.update(
            answer=answer,
            refused=refused,
            found_section=all(w in retrieved for w in want),
            cited_section=all(w in used for w in want),
            correct=not refused and all(
                normalise(p.strip()) in normalise(answer) for p in q["expected_answer_contains"].split(",")),
            avg_score=sum(scores) / len(scores) if scores else None,
            top_score=max(scores, default=None),
        )
    except OutOfQuota:
        raise
    except Exception as e:
        row["error"] = f"{type(e).__name__}: {e}"[:300]
    row["seconds"] = time.perf_counter() - start - (usage["waited"] - before["waited"])
    for key in ("llm_calls", "tokens_in", "tokens_out"):
        row[key] = usage[key] - before[key]
    return row


def share(rows, test):
    return f"{sum(map(test, rows))}/{len(rows)}" if rows else "-"


def report(results):
    table = {}
    for system in SYSTEMS:
        rows = [r for key, r in results.items() if key.startswith(system + ":")]
        ok = [r for r in rows if "error" not in r]
        yes = [r for r in ok if r["answerable"]]
        no = [r for r in ok if not r["answerable"]]
        mean = lambda key: f"{statistics.mean(r[key] for r in ok):.1f}" if ok else "-"
        table[system] = {
            "right section retrieved": share(yes, lambda r: r["found_section"]),
            "correct answers": share(yes, lambda r: r["correct"]),
            "right section cited": share(yes, lambda r: r["cited_section"]),
            "false refusals": share(yes, lambda r: r["refused"]),
            "false answers": share(no, lambda r: not r["refused"]),
            "errors": share(rows, lambda r: "error" in r),
            "median seconds": f"{statistics.median(r['seconds'] for r in ok):.1f}" if ok else "-",
            "LLM calls per question": mean("llm_calls"),
            "input tokens per question": mean("tokens_in"),
            "output tokens per question": mean("tokens_out"),
        }
    print(f"\n{'':28}{'plain RAG':>12}{'LangGraph':>12}")
    for name in table["plain"]:
        print(f"{name:28}{table['plain'][name]:>12}{table['graph'][name]:>12}")

    print("\nRetrieval scores (do they separate the two groups?)")
    for label, wanted in (("answerable", True), ("unanswerable", False)):
        rows = [r for k, r in results.items()
                if k.startswith("plain:") and r.get("avg_score") is not None and r["answerable"] == wanted]
        for key in ("avg_score", "top_score"):
            if rows:
                values = [r[key] for r in rows]
                print(f"  {label:13}{key:10} min {min(values):.3f}  max {max(values):.3f}")

    print("\nRead these by hand, the automatic check can be wrong:")
    for key, r in results.items():
        wrong = "error" in r or (not r["correct"] if r["answerable"] else not r["refused"])
        if wrong:
            print(f"  {key}: {r['question']}\n      {r.get('answer', r.get('error'))[:200]!r}")


def main():
    split = sys.argv[1] if len(sys.argv) > 1 else "dev"
    everything = json.loads((HERE / "questions.json").read_text(encoding="utf-8"))
    questions = [q for q in everything if q["split"] == split]
    if not questions:
        raise SystemExit(f"No questions in split '{split}'")
    unreviewed = sum(not q["reviewed"] for q in questions)
    if unreviewed:
        print(f"WARNING: {unreviewed} of {len(questions)} questions are not reviewed. Do not quote these results.")

    # saved progress is only reused if code, model, index and questions are unchanged
    settings = [graph.GENERATION_MODEL, graph.INDEX_NAME,
                (HERE.parent / "app" / "graph.py").read_text(encoding="utf-8"), Path(__file__).read_text(encoding="utf-8"),
                [{k: v for k, v in q.items() if k != "reviewed"} for q in questions]]
    fingerprint = hashlib.sha256(json.dumps(settings).encode()).hexdigest()[:12]
    out = HERE / "runs" / f"{split}.json"
    out.parent.mkdir(exist_ok=True)
    saved = json.loads(out.read_text(encoding="utf-8")) if out.exists() else {"fingerprint": fingerprint, "results": {}}
    if saved["fingerprint"] != fingerprint:
        raise SystemExit(f"Code, model or questions changed since {out} was made. Rename or delete it, then rerun.")
    saved["model"] = graph.GENERATION_MODEL
    results, sections = saved["results"], section_map()

    for n, q in enumerate(questions, 1):
        for system in SYSTEMS:
            key = f"{system}:{q['id']}"
            if key in results:
                continue
            print(f"[{n}/{len(questions)}] {system}: {q['question']}")
            try:
                results[key] = run_one(system, q, sections)
            except OutOfQuota as e:
                report(results)
                raise SystemExit(f"\nStopped, quota or server limit: {e}\nProgress is saved. Run again later.")
            out.write_text(json.dumps(saved, indent=2), encoding="utf-8")
            time.sleep(PAUSE)

    report(results)
    print(f"\nModel {graph.GENERATION_MODEL}. Details saved in {out}")


if __name__ == "__main__":
    main()