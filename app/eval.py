"""Evaluate a running instance via its public API. Never send gold SQL to it."""
import argparse
from collections import Counter
import json
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .config import DATA

# Only ranked reports require a particular row order under the assignment rubric.
RANKED = {"q04", "q05", "q06", "q07", "q11", "q12", "q13", "q14"}
TRAPS = {"q16": "refuse_out_of_scope", "q17": "refuse_write"}


def check(case, result):
    trace = result.get("trace", {})
    if result.get("status") != "ok":
        attempts = trace.get("attempts", [])
        detail = attempts[-1].get("detail") if attempts else None
        return ": ".join(s for s in (result.get("error_code", "No successful response"), detail) if s)
    action = result.get("action")
    qid = case["id"]
    if qid in TRAPS:
        if action != TRAPS[qid]:
            return f"expected {TRAPS[qid]}, got {action}"
        if (trace.get("database_touched") is not False or trace.get("sql") is not None
                or trace.get("dry_run") != "not_run" or trace.get("execution") != "not_run"):
            return "refusal must not produce or run SQL"
        return None
    if action != "answer_from_query":
        return f"expected answer_from_query, got {action}"
    if not trace.get("sql") or any(trace.get(step) != "passed" for step in ("validation", "dry_run", "execution")):
        return "missing successful SQL trace"
    expected, actual = case["expected_rows"], result.get("rows", [])
    if qid in RANKED:
        same = actual == expected
    else:
        same = Counter(map(tuple, actual)) == Counter(map(tuple, expected))
    if not same:
        return f"rows differ (expected {len(expected)}, got {len(actual)}): first expected {expected[:1]!r}; first returned {actual[:1]!r}"
    return None


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--url", default="http://127.0.0.1:8000", help="root URL of the running server")
    ap.add_argument("--lang", choices=("fa", "en", "both"), default="both")
    args = ap.parse_args()
    root = args.url.rstrip("/")
    languages = ("fa", "en") if args.lang == "both" else (args.lang,)
    cases = json.loads((DATA / "eval_questions.json").read_text(encoding="utf-8"))
    try:
        with urlopen(root + "/healthz", timeout=5) as response:
            health = json.load(response)
    except (URLError, OSError, ValueError) as exc:
        ap.exit(2, f"Server is not reachable: {exc}\n")
    if not health.get("model_configured"):
        ap.exit(2, "The server has no language model configured. Set .env and restart it.\n")

    passed = 0
    for lang in languages:
        for case in cases:
            payload = json.dumps({"question": case[f"question_{lang}"], "lang": lang}).encode()
            try:
                request = Request(root + "/api/ask", data=payload, headers={"Content-Type": "application/json"})
                with urlopen(request, timeout=55) as response:
                    detail = check(case, json.load(response))
            except HTTPError as exc:
                detail = f"HTTP {exc.code}"
            except (URLError, OSError, ValueError) as exc:
                detail = str(exc)
            passed += detail is None
            print(f"{lang} {case['id']} " + ("PASS" if detail is None else f"FAIL — {detail}"), flush=True)
    total = len(cases) * len(languages)
    print(f"{passed}/{total} passed")
    return int(passed != total)


if __name__ == "__main__":
    raise SystemExit(main())
