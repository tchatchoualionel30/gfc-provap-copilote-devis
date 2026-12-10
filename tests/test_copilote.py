import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from copilote import DATA, Store, ValidationError, analyze, demo_document, read_document
from evaluation.benchmark import evaluate


def _decisions(document, store) -> list[dict]:
    return [
        {"line_index": row.line_index, "sku": row.sku, "units": row.units}
        for row in analyze(document, store) if row.status == "ok"
    ]


def _sample(name: str):
    return read_document(name, (DATA / name).read_bytes())


class ReadingTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)

    def test_text_source_and_price(self):
        document = demo_document()
        short, ready = analyze(document, self.store)
        self.assertEqual((short.sku, short.units, short.stock, short.unit_price_cents, short.status),
                         ("CART-PULSE-08", 24, 12, 395, "stock_insuffisant"))
        self.assertEqual((ready.sku, ready.units, ready.unit_price_cents), ("ADAP-USB-C", 6, 350))
        self.assertTrue(short.source.startswith("Ligne "))

    def test_csv_rows(self):
        document = demo_document("simple")
        rows = analyze(document, self.store)
        self.assertEqual([(row.sku, row.units) for row in rows], [("KIT-LUMA-BLEU", 12), ("ACC-JOINT-PULSE", 10)])
        self.assertEqual(rows[0].source, "CSV · ligne 5")

    def test_xlsx_source_and_language(self):
        document = _sample("devis-tableur.xlsx")
        one, two = analyze(document, self.store)
        self.assertEqual(document.language, "EN")
        self.assertEqual(one.source, "Bon de commande · ligne 5")
        self.assertEqual((one.sku, one.units, two.sku, two.units), ("KIT-LUMA-NOIR", 12, "ADAP-USB-C", 5))

    def test_pdf_source(self):
        document = _sample("devis-lisible.pdf")
        self.assertEqual(document.order_ref, "BC-2401")
        self.assertEqual(len(document.lines), 2)
        self.assertIn("PDF · page 1", document.lines[0].source)

    def test_multipart_email_attached_pdf(self):
        document = _sample("devis-email.eml")
        self.assertEqual(document.order_ref, "BC-2401")
        self.assertTrue(all(row.source.startswith("bon-de-commande.pdf · PDF · page 1") for row in document.lines))

    def test_scan_preserves_ocr_provenance(self):
        with patch("copilote._ocr_page", return_value="Client : Démo\nRéférence : BC-101\n2 cartons de KIT-LUMA-BLEU"):
            document = _sample("devis-scan.pdf")
        row, = analyze(document, self.store)
        self.assertEqual((row.source, row.sku, row.units), ("OCR · page 1 · ligne 3", "KIT-LUMA-BLEU", 12))
        self.assertIn("lue par OCR", document.warnings[0])

    def test_unavailable_ocr_never_creates_false_products(self):
        with patch("copilote._ocr_page", return_value=""):
            document = _sample("devis-scan.pdf")
        self.assertEqual(document.lines, ())
        self.assertTrue(any("sans texte exploitable" in warning for warning in document.warnings))

    def test_near_identical_variants_require_human(self):
        candidate, ready = analyze(demo_document("ambigu"), self.store)
        self.assertEqual(candidate.status, "ambigu")
        self.assertIsNone(candidate.sku)
        self.assertEqual({item.sku for item in candidate.candidates}, {"CART-PULSE-06", "CART-PULSE-08"})
        self.assertEqual(ready.sku, "KIT-LUMA-NOIR")

    def test_unsupported_format(self):
        with self.assertRaises(ValidationError):
            read_document("commande.zip", b"fictif")

    def test_disagreeing_headers_require_review(self):
        document = read_document(
            "duplicate.txt", "Client: Démo A\nClient: Démo B\nRéférence : A-1\n3x ADAP-USB-C".encode(),
        )
        self.assertEqual(document.customer, "Démo A")
        self.assertTrue(any("contradictoires" in warning for warning in document.warnings))
        self.assertEqual(analyze(document, self.store)[0].units, 3)

    def test_synthetic_evaluation_keeps_critical_errors_out(self):
        summary, rows = evaluate()
        self.assertEqual(len(rows), 80)
        self.assertEqual(summary["revues_attendues"], summary["revues_detectees"])
        self.assertEqual(summary["erreurs_critiques"], 0)
        self.assertGreaterEqual(summary["exacts_sku_unites_statut"], 75)


class ApprovalTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)
        self.document = demo_document("simple")
        self.decisions = _decisions(self.document, self.store)

    def _stock(self, sku="KIT-LUMA-BLEU"):
        return next(item.stock for item in self.store.catalog() if item.sku == sku)

    def test_quote_then_order_and_retry(self):
        initial = self._stock()
        quote = self.store.approve(self.document, self.decisions, "Commercial démo")
        self.assertEqual((quote["kind"], quote["total_cents"]), ("devis", 21_340))
        self.assertEqual(self._stock(), initial)
        order = self.store.approve(self.document, self.decisions, "Commercial démo", kind="commande")
        self.assertEqual(order["quote_id"], quote["dossier_id"])
        self.assertEqual(self._stock(), initial - 12)
        retry = self.store.approve(self.document, self.decisions, "Commercial démo", kind="commande")
        self.assertEqual(retry["dossier_id"], order["dossier_id"])
        self.assertTrue(retry["reused"])
        self.assertEqual(self._stock(), initial - 12)
        self.assertEqual(len(self.store.history()), 2)
        self.assertEqual(len(self.store.audit(order["dossier_id"])), 1)

    def test_resending_new_content_with_same_customer_ref_is_blocked(self):
        self.store.approve(self.document, self.decisions, "Commercial démo")
        revised = read_document(
            "nouveau.txt", "Client : Atelier Demo Nord\nRéférence : BC-2402\n8 unités KIT-LUMA-BLEU".encode(),
        )
        self.assertIsNotNone(self.store.lookup(revised))
        with self.assertRaisesRegex(ValidationError, "même référence"):
            self.store.approve(revised, _decisions(revised, self.store), "Commercial démo")

    def test_partial_approval_requires_note_and_preserves_original_qty(self):
        original = demo_document()
        decisions = [
            {"line_index": 0, "sku": "CART-PULSE-08", "units": 12},
            {"line_index": 1, "sku": "ADAP-USB-C", "units": 6},
        ]
        with self.assertRaisesRegex(ValidationError, "Ajouter une note"):
            self.store.approve(original, decisions, "Commercial démo")
        result = self.store.approve(original, decisions, "Commercial démo", "Livraison d’un carton confirmée.")
        line = result["lines"][0]
        self.assertEqual(
            (line["requested_qty"], line["requested_unit"], line["requested_units"], line["units"]),
            (2, "cartons", 24, 12),
        )
        event, = self.store.audit(result["dossier_id"])
        self.assertEqual(json.loads(event["details"])["note"], "Livraison d’un carton confirmée.")

    def test_stock_is_aggregated_across_lines_and_failure_changes_nothing(self):
        original_stock = self._stock("CART-PULSE-08")
        document = read_document(
            "double.txt",
            "Client : Boutique Démo\nRéférence : DD-01\n8 unités CART-PULSE-08\n8 unités CART-PULSE-08".encode(),
        )
        with self.assertRaisesRegex(ValidationError, "Stock insuffisant"):
            self.store.approve(document, _decisions(document, self.store), "Test", kind="commande")
        self.assertEqual(self._stock("CART-PULSE-08"), original_stock)
        self.assertFalse(self.store.history())

    def test_review_omission_is_audited(self):
        document = demo_document("ambigu")
        result = self.store.approve(document, _decisions(document, self.store), "Commercial", "Référence à préciser.")
        self.assertEqual(len(result["lines"]), 1)
        self.assertEqual(result["omitted_lines"][0]["line_index"], 0)

    def test_duplicate_line_decision_is_rejected(self):
        with self.assertRaisesRegex(ValidationError, "dupliquée"):
            self.store.approve(self.document, self.decisions + self.decisions[:1], "Commercial démo")

    def test_concurrent_retries_consume_stock_once(self):
        with tempfile.TemporaryDirectory() as working:
            path = Path(working) / "dossiers.sqlite3"
            first = Store(path)
            second = Store(path)
            initial = next(item.stock for item in first.catalog() if item.sku == "KIT-LUMA-BLEU")

            def submit(store):
                return store.approve(self.document, self.decisions, "Commercial démo", kind="commande")

            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(submit, (first, second)))
            self.assertEqual(len({result["dossier_id"] for result in results}), 1)
            self.assertEqual(sum(result["reused"] for result in results), 1)
            self.assertEqual(next(item.stock for item in first.catalog() if item.sku == "KIT-LUMA-BLEU"), initial - 12)


if __name__ == "__main__":
    unittest.main()
