"""Проверка парного прогона и отделения эталона от входа модели без платных вызовов."""
import io
import asyncio
import json
import os
import unittest
from contextlib import redirect_stdout
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from evals import compare_classifiers as comparison


@unittest.skipUnless(all(find_spec(p) for p in ("fastapi", "httpx", "dotenv")), "Нужны зависимости агента")
class CompareTests(unittest.TestCase):
    def test_blind_paired_run_uses_real_routes_and_records_billing(self):
        import httpx

        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            cases_file, reference_file = directory / "cases.jsonl", directory / "reference.jsonl"
            out = directory / "out"
            cases = [{"id": f"blind-{n}", "message": f"Какой баланс на {'моём' if n else 'этом'} номере?",
                      "history": []} for n in range(2)]
            labels = {"topic": "motif", "intent_id": 15, "decision": "self"}
            refs = [{"id": row["id"], "group": "закрытая группа", **labels} for row in cases]
            cases_file.write_text("\n".join(map(json.dumps, cases)), encoding="utf-8")
            reference_file.write_text("\n".join(map(json.dumps, refs)), encoding="utf-8")
            requests = {"jev": [], "deepseek": []}

            def respond(request):
                body = json.loads(request.content)
                if request.url.path.endswith("/systemone"):
                    name = "jev"
                    state = body["state"]
                    choices = {"topic": "motif", "intent_id": "money_balance", "decision": "self",
                               "number_use": "undisclosed", "authority": "ordinary", "connection_target": "other"}
                    response = {"answers": {k: {"type": "choice", "choice": v} for k, v in choices.items()},
                                "usage": {"input_tokens": 25, "output_tokens": 7}}
                else:
                    name = "deepseek"
                    self.assertEqual(request.url.host, "deepseek.test")
                    state = json.loads(body["messages"][1]["content"])
                    response = {"choices": [{"message": {"content": json.dumps(labels)}}],
                                "usage": {"prompt_tokens": 50, "completion_tokens": 10, "prompt_cache_hit_tokens": 4}}
                self.assertEqual(set(state), {"message", "history"})
                requests[name].append(state)
                return httpx.Response(200, json=response)

            read = comparison.read_records
            def check_reference(path):
                if path == reference_file:
                    self.assertEqual(len((out / "predictions.jsonl").read_text().splitlines()), 4)
                return read(path)

            env = {"JEV_BASE_URL": "https://jev.test/v1", "JEV_MODEL": "jev-latest", "LLM_BASE_URL": "",
                   "FALLBACK_LLM_BASE_URL": "https://backup.test/v1", "FALLBACK_LLM_MODEL": "gpt-5.4-mini",
                   "DEEPSEEK_BASE_URL": "https://deepseek.test/v1", "DEEPSEEK_API_KEY": "test-key"}
            client = httpx.AsyncClient
            with patch.dict(os.environ, env), patch("dotenv.load_dotenv"), patch.object(comparison, "DATA", directory), \
                    patch.object(comparison, "read_records", side_effect=check_reference), redirect_stdout(io.StringIO()), \
                    patch.object(httpx, "AsyncClient", side_effect=lambda **kw:
                                 client(transport=httpx.MockTransport(respond), **kw)):
                self.assertEqual(comparison.main(["--output", str(out)]), 0)

            self.assertEqual(requests["jev"], requests["deepseek"])
            rows = [json.loads(line) for line in (out / "predictions.jsonl").read_text().splitlines()]
            self.assertEqual([row["variant"] for row in rows], ["jev_gpt", "deepseek", "deepseek", "jev_gpt"])
            summary = json.loads((out / "summary.json").read_text())
            self.assertIsNone(summary["run"]["classification_budget_s"])
            self.assertEqual(summary["variants"]["deepseek"]["correct_all"], 2)
            self.assertEqual(summary["variants"]["jev_gpt"]["usage"]["known_prompt_tokens"], 50)
            self.assertNotIn("test-key", (out / "summary.json").read_text())

    def test_explicit_experiment_budget_cancels_the_model_and_records_timeout(self):
        import httpx

        async def stalled(request):
            await asyncio.Event().wait()

        with TemporaryDirectory() as tmp:
            out = Path(tmp) / "run"
            env = {"DEEPSEEK_BASE_URL": "https://deepseek.test/v1", "DEEPSEEK_API_KEY": "test-key"}
            client = httpx.AsyncClient
            with patch.dict(os.environ, env), patch("dotenv.load_dotenv"), redirect_stdout(io.StringIO()), \
                    patch.object(httpx, "AsyncClient", side_effect=lambda **kw:
                                 client(transport=httpx.MockTransport(stalled), **kw)):
                self.assertEqual(comparison.main(["--output", str(out), "--variant", "deepseek", "--limit", "1",
                                                  "--classification-budget", "0.05"]), 0)
            row = json.loads((out / "predictions.jsonl").read_text())
            self.assertTrue(row["budget_exceeded"])
            self.assertIsNone(row["prediction"])
            self.assertEqual(row["attempts"][0]["status"], "cancelled")
