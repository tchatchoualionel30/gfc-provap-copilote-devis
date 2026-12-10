"""Passerelle locale de pré-analyse pour l'automatisation des demandes."""

import argparse
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path

from copilote import Store, analyze, read_document


ROOT = Path(__file__).resolve().parent
LIMIT = 64 * 1024


def prepare(body: dict, store: Store) -> dict:
    if not isinstance(body, dict) or not isinstance(body.get("text"), str) or not body["text"].strip():
        raise ValueError("Le corps doit contenir un champ text.")
    name = body.get("name", "demande-automatisation.txt")
    if not isinstance(name, str) or not name.lower().endswith(".txt"):
        raise ValueError("Utilisez un nom de fichier .txt pour cette passerelle.")
    document = read_document(name[:180], body["text"].encode("utf-8"))
    existing = store.lookup(document)
    return {
        "document": document.name,
        "client": document.customer,
        "bon": document.order_ref,
        "doublon": existing["dossier_id"] if existing else None,
        "lignes": [asdict(line) for line in analyze(document, store)],
        "avertissements": document.warnings,
    }


class AnalysisHandler(BaseHTTPRequestHandler):
    def _respond(self, code, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if self.path != "/analyse":
            self._respond(404, {"erreur": "Route inconnue."})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= LIMIT:
                self._respond(413, {"erreur": "Corps JSON de 1 à 65 536 octets attendu."})
                return
            payload = json.loads(self.rfile.read(length))
            self._respond(200, prepare(payload, self.server.store))
        except (UnicodeError, ValueError) as exc:
            self._respond(400, {"erreur": str(exc)})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8017)
    parser.add_argument("--db", default=os.environ.get("GFC_DEVIS_DB", ROOT / "runtime" / "commandes.sqlite3"))
    args = parser.parse_args()
    with ThreadingHTTPServer(("127.0.0.1", args.port), AnalysisHandler) as server:
        server.store = Store(args.db)
        print(f"Pré-analyse en écoute sur http://127.0.0.1:{args.port}/analyse", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
