# germeval_eval – GermEval 2014 NER als Kundenprogramm

Ein LLM findet in deutschen Sätzen Named Entities (PER, LOC, ORG, OTH). Die
Antwort wird je Satz mit den Soll-Entitäten aus GermEval 2014 verglichen und
als Ergebnisvertrag (`results.jsonl` + `run.json`) in `EVAL_OUTPUT_DIR`
geschrieben. Das Aggregat (`aggregate.json`) erzeugt danach der Runner.

Datensatz: https://huggingface.co/datasets/GermanEval/germeval_14
(Test-Split, CC BY 4.0, Benikova et al., LREC 2014)

## Testset

`testset.jsonl` ist eine feste Stichprobe aus dem Test-Split (Standard:
50 Sätze, Seed 42). Fehlt die Datei, erzeugt das Programm sie beim ersten
Lauf aus der Original-TSV-Datei des Test-Splits. Das ist dieselbe Quelle,
die das Hugging-Face-Skript `GermanEval/germeval_14` nutzt; dessen
Datasets-Server liefert den Datensatz nicht mehr, weil er keine
Dataset-Skripte mehr ausführt. Einmal erzeugt, bleibt sie
unverändert liegen und sollte eingecheckt werden: `testset_hash` in
`run.json` ist ihr SHA-256, damit sind Läufe verschiedener Modelle
vergleichbar.

Vorab erzeugen, ohne LLM:

    uv run python germeval_eval.py --prepare

Offline aus der Originaldatei `NER-de-test.tsv` (GermEval-Website):

    GERMEVAL_TSV=pfad/zu/NER-de-test.tsv uv run python germeval_eval.py --prepare

Stichprobengröße und Seed: `GERMEVAL_SAMPLE`, `GERMEVAL_SEED` (wirken nur
beim Erzeugen). Für ein neues Testset `testset.jsonl` löschen.

## Bewertung

- Nur die äußere Annotationsebene und die vier Grundtypen; Ableitungen
  (`LOCderiv`, z. B. „deutsche“) und Teile (`LOCpart`, z. B. „EU-weit“)
  werden nicht bewertet.
- Vergleich je Entität: Text ohne Leerzeichen, ohne Groß-/Kleinschreibung;
  Typ exakt. Mehrfach vorkommende Entitäten zählen mehrfach.
- `success`: alle Entitäten exakt gefunden, keine zusätzlichen.
  `failure`: sonst, auch wenn die Antwort kein gültiges JSON ist.
  `error`: nur technische Fehler (API nicht erreichbar o. Ä.).
- `details` enthält `satz`, `soll`, `ist`, `tp`, `fp`, `fn`. Precision,
  Recall und F1 lassen sich daraus im Nachgang aus der Ergebnisdatenbank
  berechnen; zur Orientierung steht das Micro-F1 auch in `run.json/notes`
  und im `runner.log`.

## Im Runner

    uv run skvaider-runner check germeval
    uv run skvaider-runner run germeval

Hinweis: Die Sätze sind öffentlich und sehr wahrscheinlich in den
Trainingsdaten aktueller Modelle enthalten. Für echte Modellvergleiche
zählen die kundenspezifischen Testsets; GermEval dient als Mock-Kunde und
Referenzlauf.
