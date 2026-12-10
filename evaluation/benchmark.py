"""Exécuter les mesures sur le jeu synthétique annoté avec python -m evaluation.benchmark."""

import argparse
import csv
import json
import statistics
import time
from contextlib import closing
from pathlib import Path

from copilote import Store, analyze, read_document

from .cases import build_cases


def evaluate() -> tuple[dict, list[dict]]:
    results = []
    runtimes = []
    with closing(Store(":memory:")) as store:
        for case in build_cases():
            payload = f"Client : Démo validation\nRéférence : {case.key}\n{case.text}\n".encode()
            start = time.perf_counter_ns()
            result, = analyze(read_document("evaluation.txt", payload), store)
            runtimes.append((time.perf_counter_ns() - start) / 1_000_000)
            sku_ok = result.sku == case.sku
            units_ok = result.units == case.units
            status_ok = result.status == case.status
            results.append({
                "cas": case.key, "categorie": case.category, "ligne": case.text,
                "sku_attendu": case.sku or "", "sku_obtenu": result.sku or "",
                "unites_attendues": case.units, "unites_obtenues": result.units,
                "statut_attendu": case.status, "statut_obtenu": result.status,
                "exact": sku_ok and units_ok and status_ok,
                "revue_attendue": case.status != "ok", "revue_obtenue": result.status != "ok",
                "erreur_critique": result.status == "ok" and not (sku_ok and units_ok and status_ok),
            })
    expected_review = sum(row["revue_attendue"] for row in results)
    detected_review = sum(row["revue_attendue"] and row["revue_obtenue"] for row in results)
    summary = {
        "jeu": "Lignes synthétiques annotées. Aucun gain humain mesuré.",
        "moteur": "Local, hors API de modèles",
        "cas": len(results),
        "exacts_sku_unites_statut": sum(row["exact"] for row in results),
        "revues_attendues": expected_review, "revues_detectees": detected_review,
        "erreurs_critiques": sum(row["erreur_critique"] for row in results),
        "lignes_pretes_envoyees_en_revue": sum(not row["revue_attendue"] and row["revue_obtenue"] for row in results),
        "temps_median_moteur_ms": round(statistics.median(runtimes), 3),
    }
    return summary, results


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, help="Dossier de sortie CSV et JSON")
    args = parser.parse_args()
    summary, results = evaluate()
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
        (args.out / "rapport.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        with (args.out / "resultats.csv").open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=tuple(results[0]), delimiter=";")
            writer.writeheader()
            writer.writerows(results)
    print(json.dumps(summary, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
