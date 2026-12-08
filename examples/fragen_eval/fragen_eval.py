"""Frage-Antwort-Test gegen ein LLM als Kundenprogramm für den Runner.

Basis ist ../frage_antwort_run.py. Die Fachlogik ist gleich geblieben:
jede Frage aus testdaten.csv geht an das LLM, die Antwort wird ohne
Groß-/Kleinschreibung mit der Sollantwort verglichen.

Eingaben kommen nur aus der Umgebung (vom Runner gesetzt):
    BASE_URL, MODEL       aus [env] des Manifests (eval.toml für GLM,
                          eval.ollama.toml für Ollama)
    OPENAI_API_KEY        aus [secrets]; nur nötig, wenn der Server einen
                          Schlüssel verlangt (Ollama braucht keinen)
    EVAL_OUTPUT_DIR       hierhin werden results.jsonl und run.json geschrieben
"""

import csv
import hashlib
import json
import os
import sys
import time
from pathlib import Path

from openai import OpenAI, OpenAIError

TESTSET = Path(__file__).with_name("testdaten.csv")
# Der OpenAI-Client verlangt einen Schlüssel; Ollama ignoriert ihn.
OHNE_SCHLUESSEL = "nicht-benoetigt"

# Diese Grundtypen lassen sich nicht automatisch bewerten (in
# frage_antwort_run.py liefert score() dafür None). Der Ergebnisvertrag
# kennt nur success/failure/error, deshalb werden sie hier übersprungen.
MANUELL_ZU_BEWERTEN = {"Transformation", "Generierung", "Aktion"}


def lade_testfaelle() -> list[dict[str, str]]:
    with TESTSET.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f, delimiter=";"))


def bewerte(client: OpenAI, model: str, fall: dict[str, str]) -> dict:
    ergebnis: dict = {"schema_version": "1.0", "case_id": f"frage-{fall['id']}"}
    start = time.perf_counter()
    try:
        antwort = client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": fall["frage"]}],
        )
    except OpenAIError as e:  # technischer Fehler zählt nur für diesen Fall
        ergebnis["status"] = "error"
        ergebnis["details"] = {"frage": fall["frage"], "fehler": repr(e)}
    else:
        istantwort = (antwort.choices[0].message.content or "").strip()
        sollantwort = fall["sollantwort"].strip()
        richtig = istantwort.casefold() == sollantwort.casefold()
        ergebnis["status"] = "success" if richtig else "failure"
        ergebnis["details"] = {
            "grundtyp": fall["grundtyp"],
            "frage": fall["frage"],
            "ist": istantwort,
            "soll": sollantwort,
        }
        if antwort.usage:
            ergebnis["tokens_in"] = antwort.usage.prompt_tokens
            ergebnis["tokens_out"] = antwort.usage.completion_tokens
    ergebnis["latency_ms"] = round((time.perf_counter() - start) * 1000, 2)
    return ergebnis


def main() -> None:
    model = os.environ.get("MODEL")
    base_url = os.environ.get("BASE_URL")
    api_key = os.environ.get("OPENAI_API_KEY") or OHNE_SCHLUESSEL
    if not (model and base_url):
        sys.exit("Bitte MODEL und BASE_URL setzen.")

    client = OpenAI(base_url=base_url, api_key=api_key)
    output_dir = Path(os.environ["EVAL_OUTPUT_DIR"])
    faelle = lade_testfaelle()
    uebersprungen = [
        f["id"] for f in faelle if f["grundtyp"] in MANUELL_ZU_BEWERTEN
    ]

    with (output_dir / "results.jsonl").open("w", encoding="utf-8") as f:
        for fall in faelle:
            if fall["grundtyp"] in MANUELL_ZU_BEWERTEN:
                continue
            ergebnis = bewerte(client, model, fall)
            print(f"{ergebnis['case_id']}: {ergebnis['status']}", flush=True)
            f.write(json.dumps(ergebnis, ensure_ascii=False) + "\n")

    run_info = {
        "schema_version": "1.0",
        "testset_hash": "sha256:"
        + hashlib.sha256(TESTSET.read_bytes()).hexdigest(),
        "model": model,
        "notes": "Manuell zu bewerten, übersprungen: IDs "
        + ", ".join(uebersprungen),
    }
    (output_dir / "run.json").write_text(
        json.dumps(run_info, ensure_ascii=False), encoding="utf-8"
    )


if __name__ == "__main__":
    main()
