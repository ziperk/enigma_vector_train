"""Интеграция CLI с пакетным классификатором, без сетевых запросов."""

import io
import json
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from evals import run_classifier
from evals.evaluate import COLUMNS, load_csv, write_records


@unittest.skipUnless(all(find_spec(name) for name in ("dotenv", "httpx", "pydantic")),
                     "для пакетной классификации нужны зависимости агента")
class BatchClassificationTests(unittest.TestCase):
    def setUp(self):
        import httpx

        root = Path(self.enterContext(TemporaryDirectory()))
        (root / "check_reference").mkdir()
        write_records(root / "messages.csv", ("id", "text"),
                      {"open": ("Мой тариф",), "control": ("Баланс",)})
        write_records(root / "evaluation_split.csv", ("id", "split"),
                      {"open": ("open",), "control": ("control",)})
        write_records(root / "check_reference/control_labels.csv", COLUMNS,
                      {"control": ("13", "self")})
        self.output = root / "predictions.csv"
        self.enterContext(patch.object(run_classifier, "ROOT", root))
        self.enterContext(patch("dotenv.load_dotenv"))
        self.enterContext(patch.dict(os.environ, LLM_BASE_URL="https://primary.test/v1",
                                     LLM_MODEL="jev-latest", FALLBACK_LLM_BASE_URL="https://backup.test/v1",
                                     FALLBACK_LLM_MODEL="backup"))
        self.requests = []
        self.payloads = []
        self.response = httpx.Response(200, json={"answers": {
            key: {"type": "choice", "choice": value, "confidence": 0.1}
            for key, value in (("topic", "motif"), ("intent_id", "money_balance"), ("decision", "self"),
                               ("authority", "ordinary"), ("number_use", "undisclosed"), ("connection_target", "other"))
        }})

        def respond(request):
            self.requests.append(str(request.url))
            self.payloads.append(json.loads(request.content))
            return self.response

        client = httpx.AsyncClient
        self.enterContext(patch.object(httpx, "AsyncClient", side_effect=lambda **kw:
                                      client(transport=httpx.MockTransport(respond), **kw)))

    def test_control_only_scores_primary_even_at_low_confidence(self):
        with redirect_stdout(io.StringIO()) as out:
            status = run_classifier.main([str(self.output), "--control-only"])
        self.assertEqual(status, 0)
        self.assertEqual(self.requests, ["https://primary.test/v1/systemone"])
        self.assertEqual(load_csv(self.output, COLUMNS), {"control": ("15", "self")})
        self.assertIn("0/1 (0.00%)", out.getvalue())
        self.assertIn("1/1 (100.00%)", out.getvalue())
        self.assertRegex(out.getvalue(), r"control\s+13,self\s+15,self")

    def test_reference_is_opened_only_after_blind_predictions_are_saved(self):
        load_reference = run_classifier.load_labels

        def verify_order(*args):
            self.assertEqual(set(load_csv(self.output, COLUMNS)), {"open", "control"})
            return load_reference(*args)

        with patch.object(run_classifier, "load_labels", side_effect=verify_order), redirect_stdout(io.StringIO()):
            self.assertEqual(run_classifier.main([str(self.output)]), 0)
        self.assertCountEqual([row["state"] for row in self.payloads],
                              [{"message": "Баланс", "history": []}, {"message": "Мой тариф", "history": []}])
        self.assertEqual(self.payloads[0]["questions"], self.payloads[1]["questions"])

    def test_primary_failure_stops_batch_without_output(self):
        import httpx

        self.response = httpx.Response(401)
        with redirect_stderr(io.StringIO()) as err, redirect_stdout(io.StringIO()):
            status = run_classifier.main([str(self.output), "--control-only"])
        self.assertEqual(status, 1)
        self.assertEqual(self.requests, ["https://primary.test/v1/systemone"])
        self.assertIn("control: HTTP 401", err.getvalue())
        self.assertFalse(self.output.exists())
