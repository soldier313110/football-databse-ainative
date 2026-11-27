import json
import sqlite3
import unittest

import httpx
from fastapi.testclient import TestClient

from app.config import DATA, Settings
from app.database import DB, MAX_ROWS, QueryError, _connection, run
from app.eval import RANKED, check
from app.llm import Plan, Planner, system_prompt
from app.pipeline import make_trace, respond
from app.server import create_app

CASES = json.loads((DATA / "eval_questions.json").read_text(encoding="utf-8"))


def should_not_call(*args, **kwargs):
    raise AssertionError("Planner or database should not be invoked")


def plan(sql):
    return Plan(action="answer_from_query", sql=sql, clarification="", intent="fixture report")


class OfflineEvaluation(unittest.TestCase):
    def test_gold_sql_and_blocked_questions(self):
        for case in CASES:
            for lang in ("fa", "en"):
                with self.subTest(id=case["id"], lang=lang):
                    if case["gold_sql"] is None:
                        result = respond(case[f"question_{lang}"], lang, should_not_call, should_not_call)
                        self.assertIsNone(check(case, result))
                    elif lang == "en":  # Gold SQL is identical in both languages.
                        trace = make_trace()
                        columns, rows = run(case["gold_sql"], trace)
                        self.assertEqual(columns, case["expected_columns"])
                        if case["id"] in RANKED:
                            self.assertEqual(rows, case["expected_rows"])
                        else:
                            self.assertCountEqual(rows, case["expected_rows"])
                        self.assertEqual(trace["execution"], "passed")

    def test_gold_sql_is_not_in_model_prompt(self):
        for case in CASES:
            if case["gold_sql"]:
                self.assertNotIn(case["gold_sql"], system_prompt())


class Database(unittest.TestCase):
    def test_query_policy(self):
        for sql in (
            "DELETE FROM match", "PRAGMA user_version", "DROP TABLE team",
            "SELECT name FROM team; SELECT name FROM team", "SELECT non_existent FROM team",
            "SELECT * FROM imaginary_teams", "SELECT name FROM sqlite_schema",
            "SELECT 42", "SELECT random() FROM team", "SELECT * FROM pragma_table_info('team')",
        ):
            with self.subTest(sql=sql):
                with self.assertRaises(QueryError):
                    run(sql, make_trace())

    def test_readonly_connection(self):
        with _connection(DB) as conn:
            self.assertEqual(conn.execute("PRAGMA query_only").fetchone(), (1,))
            # Confirm the file itself is opened with mode=ro even without query_only.
            conn.execute("PRAGMA query_only = OFF")
            with self.assertRaisesRegex(sqlite3.OperationalError, "readonly"):
                conn.execute("CREATE TABLE blocked_example(id INTEGER)")

    def test_rows_are_capped(self):
        trace = make_trace()
        _, rows = run("SELECT player_id FROM player ORDER BY player_id", trace)
        self.assertEqual(len(rows), MAX_ROWS)
        self.assertTrue(trace["truncated"])


class Pipeline(unittest.TestCase):
    def test_write_out_of_scope_and_clarification_skip_planner_and_sql(self):
        inputs = [("بهترین تیم کدام است؟", "fa", "ask_clarifying_question"),
                  ("Who is the best player?", "en", "ask_clarifying_question"),
                  ("کدام تیم بیشترین هوادار را دارد؟", "fa", "refuse_out_of_scope"),
                  ("بازی‌های لغوشده را پاک کن", "fa", "refuse_write")]
        for question, lang, action in inputs:
            with self.subTest(question=question):
                result = respond(question, lang, should_not_call, should_not_call)
                self.assertEqual(result["action"], action)
                self.assertFalse(result["trace"]["database_touched"])
                self.assertIsNone(result["trace"]["sql"])

    def test_repair_has_one_retry_and_output_is_from_rows(self):
        calls = []

        def planner(question, lang, repair, must_query):
            calls.append(repair)
            return plan("SELECT missing_score FROM match" if repair is None else
                        "SELECT name FROM team WHERE name='Persepolis'")

        result = respond("Show Persepolis's team name", "en", planner)
        self.assertEqual(result["rows"], [["Persepolis"]])
        self.assertIn("Persepolis", result["message"])
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1]["stage"], "validation")
        self.assertEqual(result["trace"]["execution"], "passed")
        self.assertEqual(result["trace"]["attempts"][-1]["stage"], "complete")

    def test_standard_question_does_not_silently_clarify(self):
        calls = []

        def planner(question, lang, repair, must_query):
            calls.append((repair, must_query))
            return Plan(action="ask_clarifying_question", sql="", clarification="Which table?", intent="standings")

        result = respond("جدول لیگ را چه تیمی صدرنشین است؟", "fa", planner)
        self.assertEqual(result["error_code"], "invalid_model_output")
        self.assertEqual(len(calls), 2)
        self.assertTrue(all(force for _, force in calls))
        self.assertEqual(calls[1][0]["stage"], "routing")
        self.assertFalse(result["trace"]["database_touched"])

    def test_empty_result_does_not_guess(self):
        result = respond("Fixture with id -1", "en", lambda *a, **kw: plan("SELECT match_id FROM match WHERE match_id = -1"))
        self.assertEqual(result["rows"], [])
        self.assertEqual(result["message"], "No rows match this question.")


class API(unittest.TestCase):
    def test_html_http_and_mocked_model(self):
        def provider(request):
            payload = json.loads(request.content)
            self.assertEqual(request.url.path, "/v1/chat/completions")
            self.assertIn("SEMANTIC MODEL", payload["messages"][0]["content"])
            self.assertEqual(json.loads(payload["messages"][1]["content"])["answer_language"], "fa")
            p = plan("SELECT m.match_id, h.name AS home FROM match m JOIN team h ON m.home_team_id = h.team_id WHERE m.status = 'finished' ORDER BY m.match_id LIMIT 1")
            return httpx.Response(200, json={"choices": [{"message": {"content": p.model_dump_json()}}]})

        with httpx.Client(transport=httpx.MockTransport(provider)) as provider_client:
            planner = Planner(Settings(api_key="mock-key"), client=provider_client)
            with TestClient(create_app(planner)) as http:
                self.assertEqual(http.get("/healthz").json(), {"status": "ok", "model_configured": True})
                response = http.get("/")
                self.assertIn("Pitch SQL", response.text)
                self.assertIn("script-src 'sha256-", response.headers["Content-Security-Policy"])
                self.assertEqual(http.post("/api/ask", content="text").status_code, 415)
                self.assertEqual(http.post("/api/ask", json={"question": "hi", "lang": "es"}).status_code, 422)
                self.assertEqual(http.post("/api/ask", json={"question": "a" * 8200}).status_code, 413)
                refusal = http.post("/api/ask", json={"question": "Delete the cancelled matches.", "lang": "en"}).json()
                self.assertIsNone(check(CASES[-1], refusal))
                response = http.post("/api/ask", json={"question": "میزبان اولین بازی انجام‌شده کی بود؟", "lang": "fa"})
                self.assertEqual(response.status_code, 200)
                result = response.json()
                self.assertEqual(result["action"], "answer_from_query")
                self.assertEqual(len(result["rows"]), 1)
                self.assertEqual(result["trace"]["tables"], ["match", "team"])
                self.assertEqual(result["trace"]["dry_run"], "passed")

    def test_no_key_error_is_distinct_from_refusal(self):
        with TestClient(create_app(Planner(Settings()))) as http:
            self.assertFalse(http.get("/healthz").json()["model_configured"])
            result = http.post("/api/ask", json={"question": "Who is top of the league table?", "lang": "en"}).json()
            self.assertEqual(result["error_code"], "not_configured")
            self.assertIsNone(result["action"])
            self.assertFalse(result["trace"]["database_touched"])


if __name__ == "__main__":
    unittest.main()
