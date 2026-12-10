import json
import unittest
from unittest.mock import MagicMock, patch

from copilote import Store, ValidationError, read_document
from model_advice import _request, configured_providers, suggest


class ModelTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)

    def test_consent_required_before_network_request(self):
        document = read_document("exemple.txt", b"3 cartons de cartouches Pulse")
        with patch("model_advice._request") as network:
            with self.assertRaisesRegex(ValidationError, "Confirmer"):
                suggest(document, self.store, "OpenAI")
            network.assert_not_called()

    def test_only_review_lines_are_sent_and_evidence_is_checked(self):
        document = read_document(
            "exemple.txt",
            "Client : Exemple confidentiel\nRéférence : BC-3\n2 unités ADAP-USB-C\n"
            "3 cartons de cartouches Pulse · contact@example.invalid · BC-3".encode(),
        )
        reply = json.dumps({"suggestions": [
            {"index": 1, "sku": None, "quantity": 3, "unit": "carton", "proof": "3 cartons", "reason": "Variante absente."},
            {"index": 0, "sku": "ADAP-USB-C", "quantity": 2, "unit": "unite", "proof": "2 unités", "reason": "Hors corpus."},
        ]})
        with patch.dict("os.environ", {"OPENAI_API_KEY": "demo-token", "GFC_OPENAI_MODEL": "demo-model"}, clear=True):
            self.assertEqual(configured_providers(), ("OpenAI",))
            with patch("model_advice._request", return_value=reply) as network:
                values = suggest(document, self.store, "OpenAI", consent=True)
        inputs = json.loads(network.call_args.args[3])
        self.assertEqual(len(inputs["lignes"]), 1)
        self.assertNotIn("contact@example.invalid", json.dumps(inputs))
        self.assertNotIn("BC-3", json.dumps(inputs))
        self.assertNotIn("Exemple confidentiel", json.dumps(inputs))
        self.assertEqual([(row.line_index, row.quantity, row.sku) for row in values], [(1, 3, None)])

    def test_three_response_protocols_with_mock_transport(self):
        expected = '{"suggestions":[]}'
        responses = {
            "OpenAI": {"output": [{"type": "message", "content": [{"type": "output_text", "text": expected}]}]},
            "Claude": {"content": [{"type": "text", "text": expected}]},
            "Gemini": {"candidates": [{"content": {"parts": [{"text": expected}]}}]},
        }
        for provider, payload in responses.items():
            with self.subTest(provider=provider):
                context = MagicMock()
                context.__enter__.return_value.read.return_value = json.dumps(payload).encode()
                with patch("model_advice.urllib.request.urlopen", return_value=context) as network:
                    self.assertEqual(_request(provider, "demo-key", "demo-model", "{}"), expected)
                self.assertEqual(network.call_args.kwargs["timeout"], 30)


if __name__ == "__main__":
    unittest.main()
