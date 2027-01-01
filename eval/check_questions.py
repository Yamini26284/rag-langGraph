"""
Check eval/questions.json against corpus/: ids, sections and key phrases.
This catches typos only. It cannot tell whether a question is fair: review by hand.

Run from the repo root:  python -m eval.check_questions
"""
import json
import re
from pathlib import Path

from ingest.ingest import CORPUS_DIR, chunk_markdown


def main():
    sections = {}
    for path in CORPUS_DIR.glob("*.md"):
        for chunk in chunk_markdown(path.read_text(encoding="utf-8"), path.name):
            key = (path.name, re.sub(r" \(part \d+\)$", "", chunk["heading"]))
            sections[key] = sections.get(key, "") + chunk["text"].lower()

    questions = json.loads(Path(__file__).with_name("questions.json").read_text(encoding="utf-8"))
    problems = []
    if len({q["id"] for q in questions}) != len(questions):
        problems.append("duplicate ids")
    for q in questions:
        if q["category"] != "grounded":
            continue
        wanted = [(q["expected_source_files"][0], q["expected_section"])]
        if "also_needs" in q:  # questions that need a second section
            wanted.append(tuple(q["also_needs"]))
        if any(key not in sections for key in wanted):
            problems.append(f"Q{q['id']}: section not found")
            continue
        text = "".join(sections[key] for key in wanted)
        for phrase in q["expected_answer_contains"].split(","):
            if phrase.strip().lower() not in text:
                problems.append(f"Q{q['id']}: '{phrase.strip()}' not in section")

    reviewed = sum(q["reviewed"] for q in questions)
    print("\n".join(problems) or "No problems found.")
    print(f"{len(questions)} questions, {reviewed} reviewed by hand")
    raise SystemExit(1 if problems else 0)


if __name__ == "__main__":
    main()