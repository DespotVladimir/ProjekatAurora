// 1. Pregled svih kontradikcija (tabela)
MATCH (d:Document)-[:STATES]->(c:Claim)-[:SUBJECT]->(s:Entity),
      (c)-[:OBJECT]->(o:Entity)
WITH s.name AS projekat,
     c.predicate AS relacija,
     collect(DISTINCT o.name) AS vrijednosti,
     count(DISTINCT d) AS broj_dokumenata
WHERE size(vrijednosti) > 1
RETURN projekat, relacija, vrijednosti, broj_dokumenata
ORDER BY size(vrijednosti) DESC, broj_dokumenata DESC;


// 2. Ko šta tvrdi i kada (tabela za jednu relaciju)
MATCH (d:Document)-[:STATES]->(c:Claim)-[:SUBJECT]->(s:Entity),
      (c)-[:OBJECT]->(o:Entity)
WHERE c.predicate = 'HAS_BUDGET'
RETURN d.id AS dokument,
       d.date AS datum,
       d.reliability AS pouzdanost,
       o.name AS vrijednost,
       c.quote AS citat
ORDER BY d.date;


// 3. Rangiranje pouzdanosti konfliktnih vrijednosti (tabela)
MATCH (all_d:Document)-[:STATES]->(:Claim)
WITH min(all_d.date) AS min_datum, max(all_d.date) AS max_datum
WITH min_datum, toFloat(duration.inDays(min_datum, max_datum).days) AS raspon

MATCH (d:Document)-[:STATES]->(c:Claim)-[:SUBJECT]->(s:Entity),
      (c)-[:OBJECT]->(o:Entity)
WITH min_datum, raspon, s.name AS projekat, c.predicate AS relacija,
     collect(DISTINCT o.name) AS sve
WHERE size(sve) > 1

MATCH (d:Document)-[:STATES]->(c:Claim)-[:SUBJECT]->(:Entity {name: projekat}),
      (c)-[:OBJECT]->(o:Entity)
WHERE c.predicate = relacija
WITH relacija, o.name AS vrijednost, d, c,
     CASE WHEN raspon = 0 THEN 1.0
          ELSE toFloat(duration.inDays(min_datum, d.date).days) / raspon
     END AS svjezina
WITH relacija, vrijednost,
     count(DISTINCT d) AS broj_izvora,
     max(d.reliability) AS max_pouzdanost,
     max(d.reliability * svjezina) AS svjez_autoritet,
     avg(c.confidence) AS llm_sigurnost,
     max(d.date) AS zadnji_datum
WITH relacija, vrijednost, broj_izvora, max_pouzdanost, zadnji_datum,
     round((0.40 * max_pouzdanost
          + 0.35 * svjez_autoritet
          + 0.15 * CASE WHEN broj_izvora >= 3 THEN 1.0 ELSE broj_izvora / 3.0 END
          + 0.10 * llm_sigurnost) * 100) / 100 AS skor
RETURN relacija, vrijednost, skor, broj_izvora, max_pouzdanost, zadnji_datum
ORDER BY relacija, skor DESC, zadnji_datum DESC;


// 4. Svi dokumenti sortirani po pouzdanosti (tabela)
MATCH (d:Document)-[:STATES]->(c:Claim)
RETURN d.id AS dokument,
       d.doc_type AS tip,
       d.author AS autor,
       d.date AS datum,
       d.reliability AS pouzdanost,
       count(c) AS broj_tvrdnji
ORDER BY d.reliability ASC, d.date ASC;


// 5. Podgraf — budžet (120000 EUR vs 150000 EUR)
MATCH p = (d:Document)-[:STATES]->(c:Claim {predicate: 'HAS_BUDGET'})-[:SUBJECT]->(s:Entity),
      p2 = (c)-[:OBJECT]->(o:Entity)
RETURN p, p2;


// 6. Podgraf — cloud provajder (AWS vs Azure)
MATCH p = (d:Document)-[:STATES]->(c:Claim {predicate: 'USES_VENDOR'})-[:SUBJECT]->(s:Entity),
      p2 = (c)-[:OBJECT]->(o:Entity)
RETURN p, p2;


// 7. Podgraf — rok završetka (2026-06-30 vs 2026-07-31 vs 2026-09-15)
MATCH p = (d:Document)-[:STATES]->(c:Claim {predicate: 'HAS_DEADLINE'})-[:SUBJECT]->(s:Entity),
      p2 = (c)-[:OBJECT]->(o:Entity)
RETURN p, p2;


// 8. Podgraf — svi konflikti zajedno
MATCH (d:Document)-[:STATES]->(c:Claim)-[:SUBJECT]->(s:Entity),
      (c)-[:OBJECT]->(o:Entity)
WITH s, c.predicate AS relacija, collect(DISTINCT o) AS objekti
WHERE size(objekti) > 1
MATCH p = (d:Document)-[:STATES]->(c:Claim {predicate: relacija})-[:SUBJECT]->(s),
      p2 = (c)-[:OBJECT]->(o:Entity)
RETURN p, p2;
