"""Blind test: which model writes the best file summaries?

Run from backend/ (Docker running):
    python -m scripts.compare_summaries 22

Writes two files in backend/:
    summary_comparison.md      - read this first; models are called A, B, C, D
    summary_comparison_key.txt - open this LAST; says which letter is which model
"""

import random
import sys
import time
from pathlib import Path

import httpx

from app.core.config import CLOUDFLARE_ACCOUNT_ID, CLOUDFLARE_API_TOKEN, REPO_STORAGE_DIR

# Units ("neurons") per million input / output tokens, from Cloudflare's pricing page.
MODELS = {
    "@cf/google/gemma-4-26b-a4b-it": (9091, 27273),
    "@cf/zai-org/glm-4.7-flash": (5500, 36400),
    "@cf/ibm-granite/granite-4.0-h-micro": (1542, 10158),
}
# These two "think" before answering unless told not to.
THINKING_MODELS = {"@cf/google/gemma-4-26b-a4b-it", "@cf/zai-org/glm-4.7-flash"}
CURRENT = "Current summary (Groq, from your database)"

FILES = [
    "server/routes/habitRoutes.js",
    "server/middleware/authMiddleware.js",
    "server/models/Habit.js",
    "client/src/context/AuthContext.jsx",
    "client/src/pages/Login.jsx",
]
MAX_CHARS = 8000  # same as CHUNK_SIZE_CHARS in file_analysis_service.py


# Asks one model for one summary, with the same prompt the app uses today.
# Returns (summary text, seconds, units used).
def ask(client: httpx.Client, model: str, path: str, text: str) -> tuple[str, float, float]:
    prompt = (
        f"Explain in plain English what this file does, in 2-3 sentences. "
        f"File: {path}\n\n{text}"
    )
    body = {"model": model, "messages": [{"role": "user", "content": prompt}], "max_tokens": 1000}
    if model in THINKING_MODELS:
        body["chat_template_kwargs"] = {"enable_thinking": False}

    started = time.time()
    response = client.post(
        f"https://api.cloudflare.com/client/v4/accounts/{CLOUDFLARE_ACCOUNT_ID}/ai/v1/chat/completions",
        json=body,
    )
    seconds = time.time() - started
    if response.status_code != 200:
        return f"[ERROR {response.status_code}: {response.text[:300]}]", seconds, 0.0

    data = response.json()
    summary = data["choices"][0]["message"].get("content") or "[EMPTY ANSWER]"
    usage = data.get("usage") or {}
    price_in, price_out = MODELS[model]
    units = (usage.get("prompt_tokens", 0) * price_in + usage.get("completion_tokens", 0) * price_out) / 1_000_000
    return summary.strip(), seconds, units


# Reads the summaries the app already saved, so they can join the blind test.
# If the database can't be reached, the test simply runs without them.
def load_current_summaries(repo_id: int) -> dict[str, str]:
    try:
        from app.data_access.file_knowledge_data_access import get_knowledge_with_files_by_repository
        from app.db.database import SessionLocal

        db = SessionLocal()
        try:
            rows = get_knowledge_with_files_by_repository(db, repo_id)
            return {file.path: knowledge.summary for file, knowledge in rows if knowledge.summary}
        finally:
            db.close()
    except Exception as exc:
        print(f"Skipping the current summaries ({type(exc).__name__}).")
        return {}


def main() -> None:
    if len(sys.argv) != 2 or not sys.argv[1].isdigit():
        sys.exit("Usage: python -m scripts.compare_summaries <repo_id>")
    if not CLOUDFLARE_ACCOUNT_ID or not CLOUDFLARE_API_TOKEN:
        sys.exit("CLOUDFLARE_ACCOUNT_ID or CLOUDFLARE_API_TOKEN is missing from backend/.env.")

    repo_id = int(sys.argv[1])
    root = Path(REPO_STORAGE_DIR) / str(repo_id)
    paths = [path for path in FILES if (root / path).is_file()]
    if not paths:
        sys.exit(f"None of the test files were found in {root}. Is this the habit tracker's id?")

    current = load_current_summaries(repo_id)
    contestants = list(MODELS) + ([CURRENT] if any(path in current for path in paths) else [])
    random.shuffle(contestants)
    letters = {name: "ABCD"[i] for i, name in enumerate(contestants)}

    report = ["# Which summaries are best?", "", "Pick your favorite letter before opening the key.", ""]
    totals = {name: [0.0, 0.0, 0] for name in MODELS}  # seconds, units, answers

    with httpx.Client(headers={"Authorization": f"Bearer {CLOUDFLARE_API_TOKEN}"}, timeout=120) as client:
        for number, path in enumerate(paths, start=1):
            print(f"[{number}/{len(paths)}] {path}")
            text = (root / path).read_bytes().decode("utf-8", errors="ignore")[:MAX_CHARS]
            report += [f"## {path}", ""]
            for name in contestants:
                if name == CURRENT:
                    summary = current.get(path, "[no saved summary for this file]")
                else:
                    try:
                        summary, seconds, units = ask(client, name, path, text)
                    except httpx.HTTPError as exc:
                        summary, seconds, units = f"[ERROR: {type(exc).__name__}]", 0.0, 0.0
                    if not summary.startswith("["):
                        totals[name][0] += seconds
                        totals[name][1] += units
                        totals[name][2] += 1
                report += [f"**{letters[name]}:** {summary}", ""]

    key = ["Which letter is which:", ""]
    for name in contestants:
        line = f"{letters[name]} = {name}"
        if name in totals:
            seconds, units, answers = totals[name]
            if answers:
                line += (
                    f"  |  {answers} answers, {seconds / answers:.1f} s each, "
                    f"{units / answers:.1f} units each, about {int(10_000 / (units / answers)) if units else '?'} summaries a day"
                )
            else:
                line += "  |  no successful answers"
        key.append(line)

    Path("summary_comparison.md").write_text("\n".join(report), encoding="utf-8")
    Path("summary_comparison_key.txt").write_text("\n".join(key), encoding="utf-8")
    print("\nDone. Read summary_comparison.md, pick a letter, then open summary_comparison_key.txt.")


if __name__ == "__main__":
    main()