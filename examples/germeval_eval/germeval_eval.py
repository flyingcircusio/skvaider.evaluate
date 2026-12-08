"""GermEval 2014 NER als Kundenprogramm für den Runner.

Ein LLM soll in deutschen Sätzen Named Entities finden (Personen, Orte,
Organisationen, Sonstiges). Die Antwort wird je Satz mit den Soll-Entitäten
aus GermEval 2014 verglichen.

Ablauf:
1. Testset laden. Liegt ``testset.jsonl`` neben diesem Skript, wird es
   unverändert genutzt. Sonst wird es einmalig erzeugt: eine feste,
   per Seed gezogene Stichprobe aus dem Test-Split von GermEval 2014
   (CC BY 4.0), aus der Original-TSV-Datei: aus dem Netz von derselben
   Quelle, die auch das Hugging-Face-Skript GermanEval/germeval_14 nutzt,
   oder offline aus einer lokalen Kopie.
   Danach bleibt die Datei liegen, damit alle Läufe dasselbe Testset nutzen
   (testset_hash in run.json ist der SHA-256 dieser Datei).
2. Jeder Satz geht an das LLM, das die Entitäten als JSON zurückgibt.
3. Vergleich Ist gegen Soll je Satz (Text ohne Leerzeichen und
   Groß-/Kleinschreibung, Typ exakt), Ergebnis in den Ergebnisvertrag.

Ergebnisvertrag (siehe contract.py des Runners):
    results.jsonl   eine Zeile je Satz: success, wenn alle Entitäten exakt
                    getroffen sind, sonst failure; error nur bei technischen
                    Fehlern (API nicht erreichbar o. Ä.). In ``details``
                    stehen tp/fp/fn, daraus lassen sich Precision, Recall und
                    F1 im Nachgang aus der Ergebnisdatenbank berechnen.
    run.json        testset_hash, Modell, Notizen.

Eingaben aus der Umgebung (vom Runner gesetzt):
    BASE_URL, MODEL       aus [env] des Manifests
    OPENAI_API_KEY        aus [secrets]; nur nötig, wenn der Server einen
                          Schlüssel verlangt (Ollama braucht keinen)
    EVAL_OUTPUT_DIR       hierhin werden results.jsonl und run.json geschrieben
    GERMEVAL_SAMPLE       optional, Größe der Stichprobe (Standard 50); wirkt
                          nur beim Erzeugen von testset.jsonl
    GERMEVAL_SEED         optional, Seed der Stichprobe (Standard 42); dito
    GERMEVAL_TSV          optional, Pfad zur Original-Datei NER-de-test.tsv;
                          dann wird nichts heruntergeladen. Ist testset.jsonl
                          eingecheckt, wird ebenfalls nichts heruntergeladen.
    GERMEVAL_TIMEOUT      optional, Sekunden je Anfrage (Standard 120). Danach
                          zählt der Satz als error, ohne Wiederholung; ein
                          hängender Satz hält so nicht den ganzen Lauf auf.
    GERMEVAL_MAX_TOKENS   optional, Obergrenze der Antwort-Tokens (Standard
                          2048), inklusive Denkphase von Reasoning-Modellen.
                          Eine abgeschnittene Antwort zählt als failure.
    GERMEVAL_THINK        optional; "false" schaltet die Denkphase von
                          Reasoning-Modellen ab (reasoning_effort="none",
                          von Ollama über /v1 unterstützt). Ohne Angabe
                          entscheidet der Server.

Testset vorab erzeugen (ohne Runner, ohne LLM):
    uv run python germeval_eval.py --prepare
"""

import hashlib
import json
import os
import random
import re
import sys
import time
import urllib.request
from collections import Counter
from pathlib import Path

TESTSET = Path(__file__).with_name("testset.jsonl")
# Der OpenAI-Client verlangt einen Schlüssel; Ollama ignoriert ihn.
OHNE_SCHLUESSEL = "nicht-benoetigt"
# Grenzen je Anfrage. Reasoning-Modelle (z. B. Qwen 3.5) geraten bei
# temperature=0 gelegentlich in endlose Denkschleifen; ohne Grenze hängt
# dann ein einzelner Satz bis zum Timeout des Runners.
TIMEOUT_S = float(os.environ.get("GERMEVAL_TIMEOUT", "120"))
MAX_TOKENS = int(os.environ.get("GERMEVAL_MAX_TOKENS", "2048"))
# Qwen 3.5 auf Ollama denkt ohne diese Option bei vielen Sätzen länger als
# 2048 Tokens und kommt nie zur Antwort; mit ihr antwortet es in ~1 s.
DENKEN = os.environ.get("GERMEVAL_THINK", "").strip().lower() != "false"

# Test-Split im Originalformat (NoSta-D, CC BY 4.0). Dieselbe Datei lädt das
# Hugging-Face-Skript GermanEval/germeval_14; dessen Datasets-Server liefert
# den Datensatz nicht mehr, weil er Dataset-Skripte nicht mehr ausführt.
TSV_URL = (
    "https://drive.google.com/uc?export=download"
    "&id=1u9mb7kNJHWQCWyweMDRMuTFoOHOfeBTH"
)

# Bewertet werden nur die vier Grundtypen der äußeren Ebene. Ableitungen
# (LOCderiv, z. B. "deutsche") und Teile (LOCpart, z. B. "EU-weit") bleiben
# außen vor: Sie sind für ein allgemeines LLM ohne die NoSta-D-Richtlinien
# kaum reproduzierbar und würden das Ergebnis verzerren.
TYPEN = ("PER", "LOC", "ORG", "OTH")

PROMPT = """\
Finde alle Named Entities im folgenden deutschen Satz.

Typen:
- PER: Personen (Vor- und Nachnamen, auch Künstlernamen)
- LOC: Orte (Länder, Städte, Regionen, Gewässer, Gebäude, Straßen)
- ORG: Organisationen (Firmen, Vereine, Parteien, Behörden, Medien, Bands)
- OTH: Sonstige Eigennamen (Werktitel, Produkte, Ereignisse, Sprachen)

Regeln:
- Gib jede Entität genau so an, wie sie im Satz steht.
- Keine abgeleiteten Wörter wie "deutsche" oder "Berliner" (als Adjektiv),
  keine Wortteile wie "EU" in "EU-weit".
- Kommt eine Entität mehrfach vor, gib sie mehrfach an.
- Antworte ausschließlich mit JSON in dieser Form, ohne weiteren Text:
  {{"entities": [{{"text": "...", "type": "PER"}}]}}
- Gibt es keine Entitäten, antworte mit {{"entities": []}}.

Satz: {satz}"""


# --- Testset -----------------------------------------------------------------


def spans(tokens: list[str], tags: list[str]) -> list[dict[str, str]]:
    """BIO-Tags in Entitäten umwandeln, nur die Grundtypen aus TYPEN."""
    entitaeten: list[dict[str, str]] = []
    aktuell: list[str] = []
    typ = None
    for token, tag in [*zip(tokens, tags, strict=True), ("", "O")]:
        prefix, _, label = tag.partition("-")
        if prefix == "I" and label == typ:
            aktuell.append(token)
            continue
        if typ in TYPEN:
            entitaeten.append({"text": " ".join(aktuell), "type": typ})
        aktuell, typ = ([token], label) if prefix in ("B", "I") else ([], None)
    return entitaeten


def fall(nummer: int, tokens: list[str], tags: list[str]) -> dict:
    return {
        "case_id": f"germeval14-test-{nummer:05d}",
        "satz": " ".join(tokens),
        "soll": spans(tokens, tags),
    }


def parse_tsv(text: str) -> list[tuple[list[str], list[str]]]:
    """Original-Format: '# Quelle', dann je Zeile Nr, Token, Tag, Tag2."""
    saetze: list[tuple[list[str], list[str]]] = []
    tokens: list[str] = []
    tags: list[str] = []
    for zeile in [*text.splitlines(), ""]:
        if zeile.startswith("#"):
            continue
        if not zeile.strip():
            if tokens:
                saetze.append((tokens, tags))
            tokens, tags = [], []
            continue
        teile = zeile.split("	")
        tokens.append(teile[1])
        tags.append(teile[2])
    return saetze


def lade_tsv(url: str = TSV_URL, versuche: int = 4) -> str:
    for versuch in range(versuche):
        try:
            with urllib.request.urlopen(url, timeout=60) as antwort:
                return antwort.read().decode("utf-8")
        except OSError:
            if versuch == versuche - 1:
                raise
            time.sleep(2**versuch)
    raise AssertionError("unreachable")


def erzeuge_testset(ziel: Path | None = None) -> None:
    ziel = ziel or TESTSET
    anzahl = int(os.environ.get("GERMEVAL_SAMPLE", "50"))
    seed = int(os.environ.get("GERMEVAL_SEED", "42"))
    tsv = os.environ.get("GERMEVAL_TSV")
    if tsv:
        text = Path(tsv).read_text(encoding="utf-8")
    else:
        print(f"Lade GermEval-2014-Test-Split von {TSV_URL}", flush=True)
        text = lade_tsv()
    saetze = parse_tsv(text)
    auswahl = sorted(random.Random(seed).sample(range(len(saetze)), anzahl))
    faelle = [fall(i, *saetze[i]) for i in auswahl]
    with ziel.open("w", encoding="utf-8", newline="\n") as f:
        for eintrag in faelle:
            f.write(json.dumps(eintrag, ensure_ascii=False) + "\n")
    print(f"{len(faelle)} Sätze (Seed {seed}) nach {ziel} geschrieben")


def lade_testfaelle(pfad: Path | None = None) -> list[dict]:
    pfad = pfad or TESTSET
    if not pfad.exists():
        erzeuge_testset(pfad)
    zeilen = pfad.read_text(encoding="utf-8").splitlines()
    return [json.loads(z) for z in zeilen if z.strip()]


# --- Bewertung ---------------------------------------------------------------


def schluessel(entitaet: dict) -> tuple[str, str]:
    """Vergleichsschlüssel: Text ohne Leerzeichen und Groß/klein, Typ exakt.

    Die Tokens in GermEval sind durch Leerzeichen getrennt ("U.S.A ."), das
    LLM schreibt normalen Text. Ohne Leerzeichen passen beide zusammen.
    """
    text = re.sub(r"\s+", "", str(entitaet.get("text", ""))).casefold()
    return text, str(entitaet.get("type", "")).strip().upper()


def parse_antwort(text: str) -> list[dict]:
    """JSON aus der Modellantwort holen; ValueError, wenn keines drin ist."""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL)
    text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.MULTILINE)
    start, ende = text.find("{"), text.rfind("}")
    if start == -1 or ende < start:
        raise ValueError("kein JSON-Objekt in der Antwort")
    daten = json.loads(text[start : ende + 1])
    entitaeten = daten.get("entities") if isinstance(daten, dict) else None
    if not isinstance(entitaeten, list):
        raise ValueError('JSON ohne Liste "entities"')  # noqa: TRY004
    return [e for e in entitaeten if isinstance(e, dict)]


def vergleiche(soll: list[dict], ist: list[dict]) -> dict[str, int]:
    soll_z = Counter(map(schluessel, soll))
    ist_z = Counter(map(schluessel, ist))
    tp = sum((soll_z & ist_z).values())
    return {
        "tp": tp,
        "fp": sum(ist_z.values()) - tp,
        "fn": sum(soll_z.values()) - tp,
    }


def bewerte(
    client,
    model: str,
    fall: dict,
    max_tokens: int = MAX_TOKENS,
    denken: bool = DENKEN,
) -> dict:
    from openai import OpenAIError

    ergebnis: dict = {"schema_version": "1.0", "case_id": fall["case_id"]}
    details: dict = {"satz": fall["satz"], "soll": fall["soll"]}
    # Nur mitschicken, wenn gewünscht: Server ohne Reasoning-Unterstützung
    # könnten den Parameter sonst ablehnen.
    extra = {} if denken else {"reasoning_effort": "none"}
    start = time.perf_counter()
    try:
        antwort = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "user", "content": PROMPT.format(satz=fall["satz"])}
            ],
            temperature=0,
            max_tokens=max_tokens,
            **extra,
        )
    except OpenAIError as e:  # technischer Fehler zählt nur für diesen Fall
        ergebnis["status"] = "error"
        details["fehler"] = repr(e)
    else:
        wahl = antwort.choices[0]
        roh = wahl.message.content or ""
        abgeschnitten = getattr(wahl, "finish_reason", None) == "length"
        try:
            ist = parse_antwort(roh)
        except ValueError as e:
            # Das Modell hat das Format nicht eingehalten oder ist nicht
            # fertig geworden: fachlicher Fehler, alle Soll-Entitäten gelten
            # als nicht gefunden.
            ist = []
            grund = (
                f"Antwort nach {max_tokens} Tokens abgeschnitten"
                if abgeschnitten
                else "Antwort nicht auswertbar"
            )
            details["fehler"] = f"{grund}: {e}"
            details["roh"] = roh[:2000]
        zaehler = vergleiche(fall["soll"], ist)
        ok = zaehler["fp"] == zaehler["fn"] == 0 and "fehler" not in details
        ergebnis["status"] = "success" if ok else "failure"
        details["ist"] = [
            {"text": e.get("text"), "type": e.get("type")} for e in ist
        ]
        details.update(zaehler)
        if antwort.usage:
            ergebnis["tokens_in"] = antwort.usage.prompt_tokens
            ergebnis["tokens_out"] = antwort.usage.completion_tokens
    ergebnis["latency_ms"] = round((time.perf_counter() - start) * 1000, 2)
    ergebnis["details"] = details
    return ergebnis


def micro_f1(ergebnisse: list[dict]) -> tuple[float, float, float]:
    summe = Counter()
    for e in ergebnisse:
        summe.update({k: e["details"].get(k, 0) for k in ("tp", "fp", "fn")})
    tp, fp, fn = summe["tp"], summe["fp"], summe["fn"]
    p = tp / (tp + fp) if tp + fp else 0.0
    r = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * p * r / (p + r) if p + r else 0.0
    return p, r, f1


def main() -> None:
    if "--prepare" in sys.argv[1:]:
        if TESTSET.exists():
            sys.exit(f"{TESTSET} existiert schon; zum Neuerzeugen löschen.")
        erzeuge_testset()
        return

    from openai import OpenAI

    model = os.environ.get("MODEL")
    base_url = os.environ.get("BASE_URL")
    api_key = os.environ.get("OPENAI_API_KEY") or OHNE_SCHLUESSEL
    if not (model and base_url):
        sys.exit("Bitte MODEL und BASE_URL setzen.")

    output_dir = Path(os.environ["EVAL_OUTPUT_DIR"])
    faelle = lade_testfaelle()
    client = OpenAI(
        base_url=base_url,
        api_key=api_key,
        timeout=TIMEOUT_S,
        max_retries=0,
    )

    ergebnisse = []
    with (output_dir / "results.jsonl").open("w", encoding="utf-8") as f:
        for eintrag in faelle:
            ergebnis = bewerte(client, model, eintrag)
            ergebnisse.append(ergebnis)
            print(f"{ergebnis['case_id']}: {ergebnis['status']}", flush=True)
            f.write(json.dumps(ergebnis, ensure_ascii=False) + "\n")
            # Sofort auf die Platte: Bricht der Runner den Lauf ab, bleiben
            # die fertigen Sätze erhalten.
            f.flush()

    p, r, f1 = micro_f1([e for e in ergebnisse if e["status"] != "error"])
    zusammenfassung = f"Micro P {p:.3f} | R {r:.3f} | F1 {f1:.3f}"
    print(zusammenfassung)

    run_info = {
        "schema_version": "1.0",
        "testset_hash": "sha256:"
        + hashlib.sha256(TESTSET.read_bytes()).hexdigest(),
        "model": model,
        "notes": (
            f"GermEval 2014 NER, Test-Split, {len(faelle)} Sätze, "
            f"Typen {'/'.join(TYPEN)} (äußere Ebene, ohne deriv/part), "
            f"max_tokens {MAX_TOKENS}"
            + ("" if DENKEN else ", Denkphase aus")
            + ". "
            + zusammenfassung
        ),
    }
    (output_dir / "run.json").write_text(
        json.dumps(run_info, ensure_ascii=False), encoding="utf-8"
    )


if __name__ == "__main__":
    main()
