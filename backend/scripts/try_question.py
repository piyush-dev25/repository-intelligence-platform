"""Dev tool: see how the chat understands a question.

Run from backend/:
    python -m scripts.try_question 22 "first question" "follow-up"
    python -m scripts.try_question 22 --eval        (all cases)
    python -m scripts.try_question 22 --eval new    (only the 6 newer ones)
"""
import argparse
import sys
import time

from app.data_access.repository_file_data_access import get_files_by_repository
from app.db import base  # noqa: F401 - imported for side effect (registers all models)
from app.db.database import SessionLocal
from app.services.chat.question_service import understand_question
from app.services.llm_service import DailyLimitReached, LLMNotConfiguredError
from scripts.question_eval_cases import CASES, NEW_CASES

# Groq allows about 10 requests a minute. Going faster would test the fallback
# model instead, without it showing in the score.
SECONDS_BETWEEN_CASES = 7


# Reads the repo's file list, the same one the chat will use.
def load_paths(repo_id: int) -> list[str]:
    with SessionLocal() as db:
        paths = [file.path for file in get_files_by_repository(db, repo_id)]
    if not paths:
        sys.exit(f"Repo {repo_id} doesn't exist or was never scanned.")
    return paths


# Shows the result for each question, using the earlier ones as history.
def ask(questions: list[str], paths: list[str]) -> None:
    history: list[dict] = []
    for question in questions:
        info = understand_question(question, history, paths)
        print(f"\n> {question}")
        print(f"  intent:   {info.intent}")
        print(f"  files:    {', '.join(info.target_files) or '-'}")
        print(f"  question: {info.question}")
        history.append({"role": "user", "content": question})


# Runs the fixed cases and prints a table with the scores. A case passes if the
# intent and the files are both right; the rewritten question is for a human.
def run_eval(paths: list[str], only_new: bool) -> None:
    numbered = list(enumerate(CASES + NEW_CASES, start=1))
    if only_new:
        numbered = numbered[len(CASES):]

    rows = []
    for position, (number, case) in enumerate(numbered):
        if position > 0:
            time.sleep(SECONDS_BETWEEN_CASES)
        print(f"[{position + 1}/{len(numbered)}] {case.question}", flush=True)
        try:
            info = understand_question(case.question, case.history, paths)
        except RuntimeError as exc:
            print(f"    {exc}")
            rows.append((number, False, case, "ERROR", (), ""))
            continue
        passed = info.intent == case.intent and set(info.target_files) == set(case.files)
        rows.append((number, passed, case, info.intent, info.target_files, info.question))

    print(f"\n{'#':>2}  {'':4}  {'expected':12}  {'got':12}  files found")
    for number, passed, case, intent, files, rewritten in rows:
        print(f"{number:>2}  {'ok' if passed else 'MISS':4}  {case.intent:12}  {intent:12}  {', '.join(files) or '-'}")
        if set(files) != set(case.files):
            print(f"{'':10}expected files: {', '.join(case.files) or '-'}")
        print(f"{'':10}{case.question}{f' ({case.note})' if case.note else ''}")
        if rewritten != case.question:
            print(f"{'':10}-> {rewritten}")

    print()
    first = [row[1] for row in rows if row[0] <= len(CASES)]
    new = [row[1] for row in rows if row[0] > len(CASES)]
    if first:
        print(f"First {len(first)}: {sum(first)} of {len(first)}")
    print(f"New {len(new)}:    {sum(new)} of {len(new)}")
    print(f"Total:    {sum(first + new)} of {len(rows)}")


# Reads the command line and runs the chosen mode.
def main() -> None:
    # Windows terminals can't show every character; print "?" instead of crashing.
    sys.stdout.reconfigure(errors="replace")

    parser = argparse.ArgumentParser(prog="python -m scripts.try_question")
    parser.add_argument("repo_id", type=int)
    parser.add_argument("questions", nargs="*", help="a question, then follow-ups")
    parser.add_argument(
        "--eval", nargs="?", const="all", choices=["all", "new"],
        help="run the fixed cases about the habit tracker, or only the newer ones",
    )
    args = parser.parse_args()
    if bool(args.eval) == bool(args.questions):
        parser.error("give either questions or --eval")

    paths = load_paths(args.repo_id)
    try:
        if args.eval:
            run_eval(paths, only_new=args.eval == "new")
        else:
            ask(args.questions, paths)
    except (DailyLimitReached, LLMNotConfiguredError, RuntimeError) as exc:
        sys.exit(f"Stopped: {exc}")


if __name__ == "__main__":
    main()
