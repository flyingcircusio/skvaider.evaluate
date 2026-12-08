# Customer Test

Dieses Programm prüft, wie gut ein konfiguriertes KI-Modell vorgegebene
Aufgaben beantwortet. Es liest Aufgaben aus einer CSV-Datei, schickt sie
einzeln an die KI, vergleicht jede Antwort mit einer erwarteten Antwort und
speichert die Ergebnisse.

## Der Ablauf

1. **Aufgaben laden:** Das Programm liest standardmäßig
   `src/customer_test/test_set/test1.csv`. Jede Zeile ist eine Aufgabe.
2. **Eingabe prüfen:** Die CSV muss die Spalten `id`, `system_prompt`,
   `user_prompt` und `expected_response` enthalten. Fehlende Spalten, ungültige
   Zeilen oder eine leere Datei stoppen den Lauf, bevor Anfragen an die KI
   gesendet werden.
3. **Aufgabe an die KI senden:** Für jede Aufgabe werden der System-Prompt und
   die Frage an das konfigurierte Modell geschickt. Pro Anfrage gilt ein
   Timeout von 30 Sekunden.
4. **Antwort bewerten:** Die Antwort wird exakt mit `expected_response`
   verglichen. Auch Antwortzeit und – sofern die API diese Daten liefert –
   Ein- und Ausgabetokens werden erfasst.
5. **Ergebnisse speichern:** Nach jeder Aufgabe wird ihr Ergebnis als Zeile an
   `results.jsonl` angehängt. Am Ende schreibt das Programm `run.json` mit den
   Metadaten des Laufs. Beide Dateien folgen dem Ergebnisvertrag des Runners
   ([`docs/runner/runner-prototyp.md`](../../docs/runner/runner-prototyp.md)).

## Aufbau des Programms

| Datei | Aufgabe |
| --- | --- |
| `main.py` | Steuert den Ablauf: Aufgaben laden, KI-Anfragen starten, bewerten und Ergebnisse speichern. |
| `data_preperation.py` | Beschreibt eine Aufgabe, liest und validiert die Aufgaben-CSV und erzeugt IDs für Lauf und Ergebniszeilen. |
| `ai_connection.py` | Baut die Anfrage an die KI, sendet sie und erfasst Antwort, Latenz, Tokenzahlen und technische Fehler. |
| `scorer.py` | Vergleicht KI-Antworten mit den erwarteten Antworten und berechnet den Gesamtscore. |
| `data_storage.py` | Definiert das Ergebnisformat des Runner-Vertrags und schreibt `results.jsonl` und `run.json`. |
| `api_data.py` | Legt die verfügbaren Modell- und API-Konfigurationen fest. |

## Eingabe: Aufgaben-CSV

Die Datei `src/customer_test/test_set/test1.csv` enthält eine Kopfzeile und
eine Zeile pro Aufgabe:

| Spalte | Bedeutung |
| --- | --- |
| `id` | ID der Aufgabe in der Eingabedatei |
| `system_prompt` | Anweisung, die der KI als Systemnachricht gesendet wird |
| `user_prompt` | Frage oder Aufgabe für die KI |
| `expected_response` | Erwarteter Antworttext für den Vergleich |

## Bewertung verstehen

Die Bewertung vergleicht den Antworttext exakt. Groß-/Kleinschreibung,
Leerzeichen oder zusätzliche Erklärungen können daher zu einer abweichenden
Antwort führen.

Die Statuswerte entsprechen dem Ergebnisvertrag des Runners:

- **`success`**: Die KI-Antwort stimmt exakt mit der erwarteten Antwort überein.
- **`failure`**: Die KI hat geantwortet, aber die Antwort stimmt nicht exakt
  überein (fachlich falsch).
- **`error`**: Ein technischer Fehler ist aufgetreten, zum Beispiel ein
  Timeout, ein HTTP-Fehler oder eine ungültige Antwort der API.

Erfolgsquote, Latenz und Tokensummen des ganzen Laufs berechnet der Runner
aus den einzelnen Ergebniszeilen.

## Ausgabedateien

Beide Dateien liegen im Ordner aus der Umgebungsvariable `EVAL_OUTPUT_DIR`,
die der Runner setzt. Ohne Runner legt das Programm für jeden Lauf einen
eigenen Ordner `results/<run_id>/` an. Die Lauf-ID besteht aus einem
UTC-Zeitstempel im Format `YYYY-MM-DDTHH-MM-SS.ffffffZ` und einer UUID.

### `results.jsonl`

Eine JSON-Zeile pro Aufgabe:

- `schema_version`: Version des Ergebnisvertrags, `"1.0"`
- `case_id`: die `id` der Aufgabe aus der CSV
- `status`: `success`, `failure` oder `error`
- `latency_ms`: Dauer der Anfrage in Millisekunden
- `tokens_in` und `tokens_out`: Tokenzahlen, falls die API sie zurückgibt
- `details`: bei einer Antwort `{"expected": ..., "actual": ...}`, bei einem
  technischen Fehler `{"error": ..., "response": ...}`

### `run.json`

Ein JSON-Objekt für den gesamten Lauf:

- `schema_version`: `"1.0"`
- `testset_hash`: SHA-256 der Aufgaben-CSV, damit Läufe vergleichbar sind
- `model`: verwendetes Modell
- `notes`: Lauf-ID des Programms

## Modell und API

Modellname und API-Adresse werden beim Programmstart aus diesen
Umgebungsvariablen gelesen:

- `CUSTOMER_TEST_MODEL`
- `CUSTOMER_TEST_URL`

Das Programm spricht Ollamas Endpunkt `/api/generate` an, die URL lautet
also zum Beispiel `https://ollama.hshbot.de/api/generate`.

Beide Variablen sind erforderlich. Fehlt eine davon, bricht das Programm mit
einer Fehlermeldung ab. Lokal kannst du sie vor dem Start in deiner Shell
setzen:

```bash
export CUSTOMER_TEST_MODEL="dein-modell"
export CUSTOMER_TEST_URL="deine-api-adresse"
uv run --project examples/customer_test customer-test
```

In GitHub Actions kannst du die Werte unter **Settings → Secrets and variables
→ Actions** hinterlegen und im Workflow als Umgebungsvariablen bereitstellen.
Für vertrauliche Werte eignen sich Actions Secrets; nicht vertrauliche Werte
können als Actions Variables gespeichert werden. Die Variablen im Workflow
müssen `CUSTOMER_TEST_MODEL` und `CUSTOMER_TEST_URL` heißen.

## Programm über den Runner starten

Aus dem Wurzelverzeichnis des Repos (Modell und URL stehen in `eval.toml`):

```bash
uv run skvaider-runner run erik
```

## Programm ohne Runner starten

Aus dem Wurzelverzeichnis des Repos ausführen:

```bash
uv run --project examples/customer_test customer-test
```

## Tests ausführen

Aus dem Wurzelverzeichnis des Repos:

```bash
uv run pytest examples/customer_test/tests -q --no-cov
```

Die Tests simulieren KI-Antworten und technische Fehler; sie senden keine
echten Anfragen an die API.
