# Detekcija kontradikcija u korporativnim bazama znanja (Fact-Checking Graph)

Projekat realizuje sistem za detekciju kontradikcija u internim dokumentima o **Projektu Aurora** koristeći lokalni **Ollama** (`qwen3.5:4b`) za ekstrakciju tripleta i lokalni **Neo4j** (baza `projekataurora`) za čuvanje grafa znanja, detekciju konflikata i rangiranje pouzdanosti izvora.

---

## Opis realizovanog zadatka

1. **Korpus dokumenata (`docs/`)**: Pripremljeno je **15 kratkih dokumenata** na srpskom jeziku različitog tipa i nivoa pouzdanosti:
   - Zvanična odluka uprave (`0.95`)
   - Bezbjednosni izvještaj (`0.90`)
   - Mjesečni izvještaj (`0.85`)
   - Zapisnik sa sastanka (`0.75`)
   - Interni mejl (`0.60`)
   - Neformalna bilješka (`0.45`)

2. **LLM ekstrakcija i normalizacija (`app.py`)**: Lokalni model `qwen3.5:4b` preko Ollame izvlači strukturisane triplete (`subjekat – predikat – objekat`) sa metapodacima (`izvor`, `datum`, `citat`, `confidence`) i čuva ih u `izlaz/triples.json`. Koriste se kanonski predikati: `HAS_BUDGET`, `HAS_DEADLINE`, `USES_VENDOR`, `LED_BY`, `HAS_SECURITY_STATUS` i `HAS_TEAM_SIZE`.

3. **Model grafa u Neo4j (`projekataurora`)**: Korišćen je reifikovani čvor tvrdnje (`:Claim`) kako bi svaka tvrdnja imala sopstvene metapodatke i vezu ka izvoru:
   - `(:Document {id, title, doc_type, author, date, reliability})`
   - `(:Claim {id, predicate, confidence, quote, claim_date})`
   - `(:Entity {id, name, entity_type})`
   - Relacije: `(:Document)-[:STATES]->(:Claim)`, `(:Claim)-[:SUBJECT]->(:Entity)`, `(:Claim)-[:OBJECT]->(:Entity)`

4. **Detekcija kontradikcija i rangiranje (`queries.cypher` i `app.py`)**: Pronalaze se svi parovi `(subjekat, predikat)` sa više različitih vrijednosti i rangiraju formulom koja kombinuje autoritet izvora, vremensku svježinu, konsenzus i sigurnost LLM-a:

   ```text
   skor = 0.40 * max_pouzdanost
        + 0.35 * max(reliability * svježina)
        + 0.15 * min(broj_izvora / 3, 1.0)
        + 0.10 * prosj_llm_sigurnost
   ```

   Pored rangiranja, vrši se i **revizija izvora** koja razdvaja **sporna** odstupanja (npr. neformalne glasine i paralelne mejlove) od **zastarjelih** dokumenata (nastalih prije novijih zvaničnih odluka).

---

## Rezultati na pripremljenom skupu dokumenata

- **Statistika grafa**: 15 dokumenata, 38 ekstrahovanih tvrdnji, 15 entiteta
- **Detektovano konfliktnih relacija**: 6

| Relacija | Najpouzdanija vrijednost | Skor | Ostale konfliktne vrijednosti |
|---|---|---|---|
| `HAS_BUDGET` | `150000 EUR` | `0.92` | `120000 EUR` (`0.70`) |
| `HAS_DEADLINE` | `2026-07-31` | `0.92` | `2026-06-30` (`0.75`), `2026-09-15` (`0.52`) |
| `HAS_SECURITY_STATUS` | `Odobreno` | `0.85` | `Na čekanju` (`0.75`), `Blokirano` (`0.59`) |
| `HAS_TEAM_SIZE` | `8 članova` | `0.67` | `6 članova` (`0.46`) |
| `LED_BY` | `Ana Kovačević` | `0.88` | `Marko Petrović` (`0.83`) |
| `USES_VENDOR` | `AWS` | `0.92` | `Azure` (`0.62`) |

Detaljan ispis i revizija izvora nalaze se u `izlaz/izvestaj_kontradikcija.txt`.

---

## Struktura projekta

```text
Zadatak4/
├── docs/              # 15 dokumenata o Projektu Aurora
├── izlaz/             # Izlaz LLM-a (triples.json) i izvještaj (izvestaj_kontradikcija.txt)
├── app.py             # Ekstrakcija (Ollama) + učitavanje u Neo4j + generisanje izvještaja
├── queries.cypher     # Cypher upiti za analizu i vizuelizaciju u Neo4j Browseru
└── README.md          # Opis zadatka i uputstvo za pokretanje
```

---

## Uputstvo za pokretanje

### Preduslovi
- Pokrenut lokalni **Ollama** sa modelom `qwen3.5:4b`
- Pokrenut lokalni **Neo4j** sa kreiranom bazom `projekataurora`
- Instaliran Python paket za Neo4j:

### Cypher upiti (`queries.cypher`)
Fajl `queries.cypher` sadrži 6 upita za pokretanje u Neo4j Browseru (baza `projekataurora`):
1. Osnovna detekcija kontradikcija
2. Detaljno rangiranje pouzdanosti konfliktnih tvrdnji
3. Izbor najpouzdanije ("pobjedničke") vrijednosti po relaciji
4. Temporalna analiza (razlika u danima između konfliktnih tvrdnji)
5. Revizija izvora (sporna vs zastarjela odstupanja)
6. Vizuelizacija podgrafa svih konflikata
