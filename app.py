import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import date
from pathlib import Path

from neo4j import GraphDatabase

# --- Putanje ---
BASE_DIR = Path(__file__).resolve().parent
DOCS_DIR = BASE_DIR / "docs"
OUT_DIR = BASE_DIR / "izlaz"
TRIPLES_PATH = OUT_DIR / "triples.json"
REPORT_PATH = OUT_DIR / "izvestaj_kontradikcija.txt"

# --- Konfiguracija (može se pregaziti env varijablama) ---
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434/api/chat")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "qwen3.5:4b")

NEO4J_URI = os.getenv("NEO4J_URI", "bolt://localhost:7687")
NEO4J_USER = os.getenv("NEO4J_USER", "neo4j")
NEO4J_PASSWORD = os.getenv("NEO4J_PASSWORD", "lozinka12345")
NEO4J_DATABASE = os.getenv("NEO4J_DATABASE", "projekataurora")

# --- Pouzdanost po tipu dokumenta ---
RELIABILITY_BY_TYPE = {
    "zvanična odluka uprave": 0.95,
    "bezbjednosni izvještaj": 0.90,
    "mjesečni izvještaj": 0.85,
    "zapisnik sa sastanka": 0.75,
    "interni mejl": 0.60,
    "neformalna bilješka": 0.45,
}

# --- Dozvoljeni kanonski predikati ---
PREDICATE_LABELS = {
    "HAS_BUDGET": "Budžet",
    "HAS_DEADLINE": "Rok završetka",
    "USES_VENDOR": "Cloud provajder",
    "LED_BY": "Voditelj projekta",
    "HAS_SECURITY_STATUS": "Status bezbjednosne revizije",
    "HAS_TEAM_SIZE": "Veličina tima",
}

ALLOWED_PREDICATES = set(PREDICATE_LABELS.keys())

SYSTEM_PROMPT = """Ti si sistem za ekstrakciju činjenica (triplete: subjekat - predikat - objekat) iz korporativnih dokumenata na srpskom jeziku.

Iz teksta izvuci isključivo eksplicitne tvrdnje o Projektu Aurora i vrati isključivo validan JSON objekat formata:
{
  "claims": [
    {
      "subject": "Projekat Aurora",
      "predicate": "HAS_BUDGET | HAS_DEADLINE | USES_VENDOR | LED_BY | HAS_SECURITY_STATUS | HAS_TEAM_SIZE",
      "object": "normalizovana vrijednost",
      "quote": "kratak doslovan citat iz teksta",
      "confidence": 0.95
    }
  ]
}

Pravila normalizacije:
- subject je uvijek: "Projekat Aurora"
- Koristi isključivo ove predikate:
  - HAS_BUDGET -> object u formatu "<broj> EUR" (npr. "120000 EUR" ili "150000 EUR", bez tačke za hiljade)
  - HAS_DEADLINE -> object u ISO formatu "YYYY-MM-DD" (npr. "2026-06-30")
  - USES_VENDOR -> object tačno "AWS" ili "Azure"
  - LED_BY -> object puno ime i prezime u nominativu (npr. "Marko Petrović", "Ana Kovačević")
  - HAS_SECURITY_STATUS -> object tačno jedna od vrijednosti: "Na čekanju", "Blokirano", "Odobreno"
  - HAS_TEAM_SIZE -> object u formatu "<broj> članova" (npr. "6 članova", "8 članova")
- Izvuci samo tvrdnje koje su direktno navedene u tekstu. Ne izmišljaj ništa.
- Ako dokument ne sadrži nijednu od ovih tvrdnji, vrati {"claims": []}.
"""


def parse_document(path: Path) -> dict:
    """Čita zaglavlje i tekst dokumenta iz docs/."""
    text = path.read_text(encoding="utf-8").strip()
    parts = re.split(r"\r?\n\s*\r?\n", text, maxsplit=1)
    header_block = parts[0] if len(parts) > 1 else ""
    body = parts[1].strip() if len(parts) > 1 else text

    meta = {}
    for line in header_block.splitlines():
        if ":" in line:
            key, val = line.split(":", 1)
            meta[key.strip().lower()] = val.strip()

    doc_type = meta.get("tip", "Nepoznato")
    reliability = RELIABILITY_BY_TYPE.get(doc_type.lower(), 0.50)

    return {
        "id": path.stem,
        "filename": path.name,
        "title": meta.get("naslov", path.stem),
        "doc_type": doc_type,
        "author": meta.get("autor", "Nepoznato"),
        "date": meta.get("datum", str(date.today())),
        "reliability": reliability,
        "body": body,
    }


def normalize_object(predicate: str, value: str) -> str:
    """Čisti i standardizuje vrijednost objekta radi pouzdanog poređenja u grafu."""
    val = str(value).strip().rstrip(".,;")
    low = val.lower()

    if predicate == "HAS_BUDGET":
        digits = re.sub(r"[^\d]", "", val)
        return f"{digits} EUR" if digits else val

    if predicate == "HAS_DEADLINE":
        m = re.search(r"(\d{4}-\d{2}-\d{2})", val)
        return m.group(1) if m else val

    if predicate == "USES_VENDOR":
        if "aws" in low or "amazon" in low:
            return "AWS"
        if "azure" in low or "microsoft" in low:
            return "Azure"
        return val

    if predicate == "LED_BY":
        if "marko" in low:
            return "Marko Petrović"
        if "ana" in low:
            return "Ana Kovačević"
        return val

    if predicate == "HAS_SECURITY_STATUS":
        if "odobr" in low:
            return "Odobreno"
        if "blok" in low:
            return "Blokirano"
        if "ček" in low or "cek" in low:
            return "Na čekanju"
        return val

    if predicate == "HAS_TEAM_SIZE":
        m = re.search(r"(\d+)", val)
        return f"{m.group(1)} članova" if m else val

    return val


def entity_type_for(predicate: str) -> str:
    return {
        "HAS_BUDGET": "Budget",
        "HAS_DEADLINE": "Date",
        "USES_VENDOR": "Vendor",
        "LED_BY": "Person",
        "HAS_SECURITY_STATUS": "Status",
        "HAS_TEAM_SIZE": "TeamSize",
    }.get(predicate, "Value")


def call_ollama(doc: dict) -> list[dict]:
    """Poziva lokalni Ollama API i vraća listu ekstrahovanih tvrdnji."""
    payload = {
        "model": OLLAMA_MODEL,
        "stream": False,
        "think": False,
        "format": "json",
        "options": {"temperature": 0.0},
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": f"Dokument: {doc['title']}\nAutor: {doc['author']}\nDatum: {doc['date']}\nTekst:\n{doc['body']}",
            },
        ],
    }

    req = urllib.request.Request(
        OLLAMA_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=180) as resp:
            raw = json.loads(resp.read().decode("utf-8"))
    except urllib.error.URLError as exc:
        raise RuntimeError(
            f"Ne mogu da se povežem na Ollama ({OLLAMA_URL}). Provjeri da li Ollama radi. Greška: {exc}"
        ) from exc

    content = raw.get("message", {}).get("content", "{}").strip()
    data = json.loads(content)
    raw_claims = data.get("claims", [])

    cleaned = []
    seen = set()
    for idx, c in enumerate(raw_claims, start=1):
        predicate = str(c.get("predicate", "")).strip().upper()
        if predicate not in ALLOWED_PREDICATES:
            continue

        obj = normalize_object(predicate, c.get("object", ""))
        if not obj:
            continue

        # Izbjegavanje duplikata iste tvrdnje unutar istog dokumenta
        dedup_key = (predicate, obj)
        if dedup_key in seen:
            continue
        seen.add(dedup_key)

        try:
            confidence = round(max(0.0, min(1.0, float(c.get("confidence", 0.8)))), 2)
        except (TypeError, ValueError):
            confidence = 0.8

        cleaned.append(
            {
                "id": f"{doc['id']}_c{idx}",
                "subject": "Projekat Aurora",
                "subject_type": "Project",
                "predicate": predicate,
                "object": obj,
                "object_type": entity_type_for(predicate),
                "quote": str(c.get("quote", "")).strip(),
                "confidence": confidence,
                "claim_date": doc["date"],
            }
        )

    return cleaned


def extract_all_documents() -> list[dict]:
    """Prolazi kroz sve dokumente u docs/, izvlači triplete i čuva u izlaz/triples.json."""
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    doc_files = sorted(DOCS_DIR.glob("*.txt"))
    if not doc_files:
        raise FileNotFoundError(f"Nema .txt dokumenata u folderu {DOCS_DIR}")

    results = []
    total_claims = 0
    print(f"Pokrećem LLM ekstrakciju ({OLLAMA_MODEL}) za {len(doc_files)} dokumenata...")
    for path in doc_files:
        doc = parse_document(path)
        claims = call_ollama(doc)
        doc["claims"] = claims
        total_claims += len(claims)
        print(f"  [OK] {path.name}: {len(claims)} tvrdnji")
        results.append(doc)

    output = {
        "model": OLLAMA_MODEL,
        "generated_at": str(date.today()),
        "documents_count": len(results),
        "claims_count": total_claims,
        "documents": results,
    }
    TRIPLES_PATH.write_text(
        json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"Sačuvano: {TRIPLES_PATH} (ukupno {total_claims} tvrdnji)")
    return results


def load_saved_triples() -> list[dict]:
    """Učitava prethodno izvučene triplete iz izlaz/triples.json."""
    if not TRIPLES_PATH.exists():
        raise FileNotFoundError(
            f"Fajl {TRIPLES_PATH} ne postoji. Pokreni skriptu bez --skip-llm."
        )
    data = json.loads(TRIPLES_PATH.read_text(encoding="utf-8"))
    return data["documents"]


def slug_id(prefix: str, text: str) -> str:
    clean = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")
    return f"{prefix}:{clean}"


def load_into_neo4j(documents: list[dict]) -> None:
    """Čisti i puni bazu projekataurora u lokalnom Neo4j."""
    print(f"Povezivanje na Neo4j ({NEO4J_URI}, baza='{NEO4J_DATABASE}')...")
    driver = GraphDatabase.driver(NEO4J_URI, auth=(NEO4J_USER, NEO4J_PASSWORD))
    try:
        driver.verify_connectivity()
        with driver.session(database=NEO4J_DATABASE) as session:
            # Čišćenje starih podataka radi ponovljivog pokretanja
            session.run("MATCH (n) DETACH DELETE n")

            # Ograničenja jedinstvenosti
            session.run(
                "CREATE CONSTRAINT doc_id IF NOT EXISTS FOR (d:Document) REQUIRE d.id IS UNIQUE"
            )
            session.run(
                "CREATE CONSTRAINT entity_id IF NOT EXISTS FOR (e:Entity) REQUIRE e.id IS UNIQUE"
            )
            session.run(
                "CREATE CONSTRAINT claim_id IF NOT EXISTS FOR (c:Claim) REQUIRE c.id IS UNIQUE"
            )

            for doc in documents:
                session.run(
                    """
                    MERGE (d:Document {id: $id})
                    SET d.filename = $filename,
                        d.title = $title,
                        d.doc_type = $doc_type,
                        d.author = $author,
                        d.date = date($date),
                        d.reliability = $reliability
                    """,
                    id=doc["id"],
                    filename=doc["filename"],
                    title=doc["title"],
                    doc_type=doc["doc_type"],
                    author=doc["author"],
                    date=doc["date"],
                    reliability=doc["reliability"],
                )

                for c in doc.get("claims", []):
                    subj_id = slug_id("project", c["subject"])
                    obj_id = slug_id(c["object_type"].lower(), c["object"])
                    session.run(
                        """
                        MATCH (d:Document {id: $doc_id})
                        MERGE (s:Entity {id: $subj_id})
                        SET s.name = $subj_name, s.entity_type = $subj_type
                        MERGE (o:Entity {id: $obj_id})
                        SET o.name = $obj_name, o.entity_type = $obj_type
                        CREATE (cl:Claim {
                            id: $claim_id,
                            predicate: $predicate,
                            confidence: $confidence,
                            quote: $quote,
                            claim_date: date($claim_date)
                        })
                        MERGE (d)-[:STATES]->(cl)
                        MERGE (cl)-[:SUBJECT]->(s)
                        MERGE (cl)-[:OBJECT]->(o)
                        """,
                        doc_id=doc["id"],
                        subj_id=subj_id,
                        subj_name=c["subject"],
                        subj_type=c["subject_type"],
                        obj_id=obj_id,
                        obj_name=c["object"],
                        obj_type=c["object_type"],
                        claim_id=c["id"],
                        predicate=c["predicate"],
                        confidence=c["confidence"],
                        quote=c["quote"],
                        claim_date=c["claim_date"],
                    )
        print("Uspješno učitani svi dokumenti i tvrdnje u Neo4j.")
    finally:
        driver.close()


def generate_report() -> None:
    """Izvršava Cypher upite za detekciju kontradikcija i rangiranje pouzdanosti."""
    driver = GraphDatabase.driver(NEO4J_URI, auth=(NEO4J_USER, NEO4J_PASSWORD))
    lines = []

    def log(text: str = "") -> None:
        print(text)
        lines.append(text)

    try:
        with driver.session(database=NEO4J_DATABASE) as session:
            # 1. Statistika baze
            stats = session.run(
                """
                MATCH (d:Document) WITH count(d) AS docs
                MATCH (c:Claim) WITH docs, count(c) AS claims
                MATCH (e:Entity) RETURN docs, claims, count(e) AS entities
                """
            ).single()

            log("=" * 72)
            log("IZVJEŠTAJ DETEKCIJE KONTRADIKCIJA — PROJEKAT AURORA")
            log(f"Baza: {NEO4J_DATABASE} | Dokumenti: {stats['docs']} | Tvrdnje: {stats['claims']} | Entiteti: {stats['entities']}")
            log("=" * 72)

            # 2. Detekcija konflikata i rangiranje po vremenski ponderisanom autoritetu
            conflict_rows = list(
                session.run(
                    """
                    MATCH (all_d:Document)-[:STATES]->(:Claim)
                    WITH min(all_d.date) AS min_datum, max(all_d.date) AS max_datum
                    WITH min_datum, toFloat(duration.inDays(min_datum, max_datum).days) AS raspon

                    MATCH (d:Document)-[:STATES]->(c:Claim)-[:SUBJECT]->(s:Entity),
                          (c)-[:OBJECT]->(o:Entity)
                    WITH min_datum, raspon, s.name AS subjekat, c.predicate AS predikat,
                         collect(DISTINCT o.name) AS vrijednosti
                    WHERE size(vrijednosti) > 1

                    MATCH (d:Document)-[:STATES]->(c:Claim)-[:SUBJECT]->(s:Entity {name: subjekat}),
                          (c)-[:OBJECT]->(o:Entity)
                    WHERE c.predicate = predikat
                    WITH subjekat, predikat, o.name AS vrijednost,
                         d, c,
                         CASE WHEN raspon = 0 THEN 1.0
                              ELSE toFloat(duration.inDays(min_datum, d.date).days) / raspon
                         END AS svjezina
                    WITH subjekat, predikat, vrijednost,
                         count(DISTINCT d) AS broj_izvora,
                         max(d.reliability) AS max_pouzdanost_izvora,
                         max(d.reliability * svjezina) AS max_svjez_autoritet,
                         avg(c.confidence) AS prosj_llm_sigurnost,
                         max(d.date) AS najnoviji_datum,
                         collect(DISTINCT d.id + ' (' + toString(d.date) + ')') AS izvori
                    WITH subjekat, predikat, vrijednost, broj_izvora,
                         max_pouzdanost_izvora, max_svjez_autoritet,
                         prosj_llm_sigurnost, najnoviji_datum, izvori,
                         round((0.40 * max_pouzdanost_izvora
                              + 0.35 * max_svjez_autoritet
                              + 0.15 * CASE WHEN broj_izvora >= 3 THEN 1.0 ELSE broj_izvora / 3.0 END
                              + 0.10 * prosj_llm_sigurnost) * 100) / 100 AS skor
                    ORDER BY subjekat, predikat, skor DESC, najnoviji_datum DESC
                    RETURN subjekat, predikat, vrijednost, broj_izvora,
                           max_pouzdanost_izvora AS max_rel,
                           round(max_svjez_autoritet * 100) / 100 AS svjez_aut,
                           toString(najnoviji_datum) AS najnoviji_datum,
                           skor, izvori
                    """
                )
            )

            grouped = {}
            for r in conflict_rows:
                key = (r["subjekat"], r["predikat"])
                grouped.setdefault(key, []).append(r)

            log(f"\nPronađeno konfliktnih relacija: {len(grouped)}\n")
            for idx, ((subj, pred), items) in enumerate(grouped.items(), start=1):
                label = PREDICATE_LABELS.get(pred, pred)
                log(f"{idx}. [{pred}] {label} ({subj})")
                log("-" * 72)
                for rank, it in enumerate(items, start=1):
                    oznaka = " << NAJPOUZDANIJA" if rank == 1 else ""
                    log(
                        f"   #{rank}  {it['vrijednost']:<18} | skor: {it['skor']:.2f} "
                        f"| izvora: {it['broj_izvora']} | max_rel: {it['max_rel']:.2f} "
                        f"| svjez_aut: {it['svjez_aut']:.2f} | zadnji: {it['najnoviji_datum']}{oznaka}"
                    )
                    log(f"       Izvori: {', '.join(sorted(it['izvori']))}")
                log()

            # 3. Trust Audit — razdvajanje zastarjelih i stvarno spornih odstupanja
            audit_rows = list(
                session.run(
                    """
                    MATCH (all_d:Document)-[:STATES]->(:Claim)
                    WITH min(all_d.date) AS min_datum, max(all_d.date) AS max_datum
                    WITH min_datum, toFloat(duration.inDays(min_datum, max_datum).days) AS raspon

                    MATCH (d:Document)-[:STATES]->(c:Claim)-[:SUBJECT]->(s:Entity),
                          (c)-[:OBJECT]->(o:Entity)
                    WITH s.name AS subjekat, c.predicate AS predikat, o.name AS vrijednost,
                         d, c,
                         CASE WHEN raspon = 0 THEN 1.0
                              ELSE toFloat(duration.inDays(min_datum, d.date).days) / raspon
                         END AS svjezina
                    WITH subjekat, predikat, vrijednost,
                         count(DISTINCT d) AS broj_izvora,
                         max(d.reliability) AS max_rel,
                         max(d.reliability * svjezina) AS max_svjez_aut,
                         avg(c.confidence) AS avg_conf,
                         min(CASE WHEN d.reliability >= 0.75 THEN d.date ELSE null END) AS prvi_pouzdan_datum,
                         min(d.date) AS prvi_datum,
                         max(d.date) AS najnoviji_datum
                    WITH subjekat, predikat, vrijednost,
                         coalesce(prvi_pouzdan_datum, prvi_datum) AS pobjednik_od,
                         najnoviji_datum,
                         (0.40 * max_rel
                        + 0.35 * max_svjez_aut
                        + 0.15 * CASE WHEN broj_izvora >= 3 THEN 1.0 ELSE broj_izvora / 3.0 END
                        + 0.10 * avg_conf) AS skor
                    ORDER BY subjekat, predikat, skor DESC, najnoviji_datum DESC
                    WITH subjekat, predikat,
                         collect({vrijednost: vrijednost, od: pobjednik_od})[0] AS pobjednik

                    MATCH (d:Document)-[:STATES]->(c:Claim)-[:SUBJECT]->(s:Entity {name: subjekat}),
                          (c)-[:OBJECT]->(o:Entity)
                    WHERE c.predicate = predikat AND o.name <> pobjednik.vrijednost
                    WITH d,
                         sum(CASE WHEN d.date < pobjednik.od AND d.reliability >= 0.60 THEN 1 ELSE 0 END) AS zastarjelih,
                         sum(CASE WHEN d.date >= pobjednik.od OR d.reliability < 0.60 THEN 1 ELSE 0 END) AS spornih,
                         count(c) AS ukupno
                    RETURN d.id AS doc_id, d.doc_type AS tip, d.author AS autor,
                           toString(d.date) AS datum, d.reliability AS pouzdanost,
                           zastarjelih, spornih, ukupno
                    ORDER BY spornih DESC, zastarjelih DESC, pouzdanost ASC, datum ASC
                    """
                )
            )

            log("=" * 72)
            log("REVIZIJA IZVORA (SPORNA VS ZASTARJELA ODSTUPANJA)")
            log("=" * 72)
            for row in audit_rows:
                log(
                    f" - {row['doc_id']:<32} | sporno: {row['spornih']} | zastarjelo: {row['zastarjelih']} "
                    f"| pouzdanost: {row['pouzdanost']:.2f} | {row['datum']} | {row['autor']}"
                )
    finally:
        driver.close()

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\nIzvještaj sačuvan u: {REPORT_PATH}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Fact-Checking Graph: Ollama ekstrakcija -> Neo4j (projekataurora) -> izvještaj"
    )
    parser.add_argument(
        "--skip-llm",
        action="store_true",
        help="Preskoči Ollamu i koristi postojeći izlaz/triples.json",
    )
    parser.add_argument(
        "--extract-only",
        action="store_true",
        help="Uradi samo LLM ekstrakciju u izlaz/triples.json bez upisa u Neo4j",
    )
    args = parser.parse_args()

    if args.skip_llm:
        documents = load_saved_triples()
    else:
        documents = extract_all_documents()

    if args.extract_only:
        return

    load_into_neo4j(documents)
    generate_report()


if __name__ == "__main__":
    try:
        main()
    except Exception as err:
        print(f"[GREŠKA] {err}", file=sys.stderr)
        sys.exit(1)
