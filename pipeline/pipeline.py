"""MWK conversion pipeline: source CSV -> cleaned -> linked -> RDF -> validated.

Stages (handbook, Class 4):
  1. Ingest      source/dataset.csv (1,000 rows)
  2. Clean       deterministic rules, every decision logged to data/issues.csv
  3. Link        Wikipedia API -> Wikidata QID per article (foaf:primaryTopic), cached in data/wikidata_links.csv
  4. Map to RDF  following docs/matrix.tsv
  5. Validate    data + mwk.ttl against mwk-shapes.ttl, fail loudly
  6. Write       data/mwk-data.ttl, data/issues.csv, data/stats.json

The dataset is static (a 2021 snapshot). The Wikidata links are cached, so the
pipeline rebuilds the same data without the network. Use --refresh to query
the Wikipedia API again.

Usage:
    python pipeline/pipeline.py [--refresh]
"""
import argparse
import csv
import json
import sys
import time
from decimal import Decimal
from pathlib import Path

import pandas as pd
import requests
from rdflib import Graph, Literal, Namespace, URIRef
from rdflib.namespace import DCTERMS, FOAF, RDF, XSD

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from validate import validate_graph  # noqa: E402

SOURCE_CSV = ROOT / "source" / "dataset.csv"
ONTOLOGY = ROOT / "mwk.ttl"
SHAPES = ROOT / "mwk-shapes.ttl"
OUT_DIR = ROOT / "data"
OUT_TTL = OUT_DIR / "mwk-data.ttl"
OUT_ISSUES = OUT_DIR / "issues.csv"
OUT_STATS = OUT_DIR / "stats.json"
LINK_CACHE = OUT_DIR / "wikidata_links.csv"

MWK = Namespace("https://w3id.org/mwk/")
DATA = Namespace("https://raw.githubusercontent.com/tiagooliveira1607/SeminarsWorkshop/master/data/mwk-data.ttl#")
DCTYPE = Namespace("http://purl.org/dc/dcmitype/")
DQV = Namespace("http://www.w3.org/ns/dqv#")
SIOC = Namespace("http://rdfs.org/sioc/ns#")
WD = Namespace("http://www.wikidata.org/entity/")

OUR_DATASET = URIRef("https://doi.org/10.5281/zenodo.24661879")
SOURCE_DATASET = URIRef("https://doi.org/10.25747/wfzk-h937")
SPDX = "http://spdx.org/licenses/"

WIKI_API = "https://en.wikipedia.org/w/api.php"
USER_AGENT = "MWK-pipeline/1.0 (https://github.com/tiagooliveira1607/SeminarsWorkshop)"
BATCH = 50

# Column -> property, per node (docs/matrix.tsv)
ARTICLE_INT = {"articleLength": MWK.articleLength, "age": MWK.age, "codes": MWK.codes}
EDIT_INT = {
    "numEdits": MWK.numEdits, "numUniqueEditors": SIOC.num_authors,
    "numAnonEdits": MWK.numAnonEdits, "numRegisteredEdits": MWK.numRegisteredEdits,
    "numReverts": MWK.numReverts, "numWpEdits": MWK.numWpEdits, "connectivity": MWK.connectivity,
}
EDIT_DEC = {"medianRevertTime": MWK.medianRevertTime, "diversity": MWK.diversity,
            "adminShare": MWK.adminShare, "wpmShare": MWK.wpmShare}
STRUCT_INT = {
    "numInnerLinks": MWK.numInnerLinks, "numExternalLinks": MWK.numExternalLinks,
    "numBrokenLinks": MWK.numBrokenLinks, "repLinks": MWK.repLinks, "numImages": MWK.numImages,
    "numInfobox": MWK.numInfobox, "InfoboxValues": MWK.infoboxValues,
    "InfoboxImages": MWK.infoboxImages, "numTemplates": MWK.numTemplates,
    "numRecSections": MWK.numRecSections,
}
STRUCT_DEC = {"infoNoise": MWK.infoNoise}
METRICS = {
    "flesch": "Flesch", "kincaid": "Kincaid", "authority": "Authority",
    "completeness": "Completeness", "informativeness": "Informativeness",
    "consistency": "Consistency", "currency": "Currency", "volatility": "Volatility",
    "complexity": "Complexity", "HAuthority": "HAuthority", "HCompleteness": "HCompleteness",
    "HInformativeness": "HInformativeness", "HConsistency": "HConsistency",
}
NOT_ASSESSED_METRICS = {"flesch", "kincaid"}  # the source uses -1 for "not assessed"

# Manual review of the Wikidata links of the 47 renamed titles: all QIDs kept.
# Notes recorded here so that every run writes them to data/issues.csv.
# id -> (column, value, issue, action)
LINK_REVIEW_NOTES = {
    "60609": ("primaryTopic", "Q3297368",
              "looser match: item describes the FFP mask, article describes the FFP standards",
              "kept: it is the item Wikipedia links to the page"),
}


# ---------------------------------------------------------------- helpers
class Issues:
    def __init__(self):
        self.rows = []

    def log(self, row, column, value, issue, action):
        self.rows.append({"id": row["id"], "title": row["name"], "column": column,
                          "value": value, "issue": issue, "action": action})

    def count(self, issue):
        return sum(1 for r in self.rows if r["issue"] == issue)


def nonneg_int(value, column, row_id):
    """Parse an integer count. Anything else stops the pipeline (fail loudly)."""
    number = Decimal(value)
    if number != number.to_integral_value() or number < 0:
        raise ValueError(f"row {row_id}: {column}={value!r} is not a non-negative integer")
    return Literal(int(number), datatype=XSD.nonNegativeInteger)


def decimal(value):
    return Literal(Decimal(str(value)), datatype=XSD.decimal)


def release_date_from_ontology():
    """Single source of truth for the release date: dcterms:created of the ontology."""
    g = Graph().parse(ONTOLOGY, format="turtle")
    value = g.value(URIRef("https://w3id.org/mwk"), DCTERMS.created)
    if value is None:
        raise SystemExit("mwk.ttl has no dcterms:created on the ontology; pass --release-date")
    return str(value)


# ---------------------------------------------------------------- stage 1
def ingest():
    df = pd.read_csv(SOURCE_CSV, dtype=str, keep_default_na=False, encoding="utf-8-sig")
    if len(df) != 1000:
        raise SystemExit(f"expected 1,000 rows, found {len(df)}")
    return df.to_dict("records")


# ---------------------------------------------------------------- stage 2
def clean(rows, issues):
    """Deterministic cleaning. Returns rows with decisions stored under '_' keys."""
    for row in rows:
        rank = row["rank"].strip()
        if rank.isdigit():
            row["_rank"] = int(rank)
        else:
            row["_rank"] = None
            issues.log(row, "rank", rank, "missing rank", "no mwk:rank triple")

        if row["assess"] == "Unknown":
            row["_quality"] = MWK.Unassessed
            issues.log(row, "assess", "Unknown", "unknown quality class", "mapped to mwk:Unassessed")
        else:
            row["_quality"] = MWK[row["assess"]]

        row["_importance"] = MWK[row["Importance"]]
        if row["Importance"] == "Unknown":
            issues.log(row, "Importance", "Unknown", "unknown importance", "mapped to mwk:Unknown")

        if row["translated"] not in ("0", "1"):
            raise ValueError(f"row {row['id']}: translated={row['translated']!r} is not 0/1")

        row["_skip_metrics"] = set()
        for column in NOT_ASSESSED_METRICS:
            if Decimal(row[column]) == -1:
                row["_skip_metrics"].add(column)
                issues.log(row, column, row[column], "-1 (not assessed)", "no measurement node")
    return rows


# ---------------------------------------------------------------- stage 3
def query_wikipedia(titles, session):
    params = {"action": "query", "prop": "pageprops", "ppprop": "wikibase_item",
              "redirects": 1, "format": "json", "formatversion": 2, "maxlag": 5,
              "titles": "|".join(titles)}
    for attempt in range(6):
        response = session.get(WIKI_API, params=params, timeout=60)
        if response.status_code in (429, 500, 502, 503, 504):
            wait = int(response.headers.get("Retry-After", 10 * (attempt + 1)))
            print(f"  Wikipedia API {response.status_code}, waiting {wait}s")
            time.sleep(wait)
            continue
        response.raise_for_status()
        body = response.json()
        if body.get("error", {}).get("code") == "maxlag":
            time.sleep(10 * (attempt + 1))
            continue
        return body["query"]
    raise SystemExit("Wikipedia API kept failing; try again later")


def link(rows, refresh):
    """Return {id: (original_title, resolved_title, qid)}, from cache or the API."""
    ids = [row["id"] for row in rows]
    if LINK_CACHE.exists() and not refresh:
        with open(LINK_CACHE, encoding="utf-8") as f:
            cached = {r["id"]: (r["original_title"], r["resolved_title"], r["qid"]) for r in csv.DictReader(f)}
        if set(cached) == set(ids):
            print(f"Stage 3: using cached links ({LINK_CACHE.relative_to(ROOT)})")
            return cached
        print("Stage 3: cache does not match the source rows, querying the API")

    session = requests.Session()
    session.headers["User-Agent"] = USER_AGENT
    links = {}
    for start in range(0, len(rows), BATCH):
        batch = rows[start:start + BATCH]
        query = query_wikipedia([row["name"] for row in batch], session)
        normalized = {n["from"]: n["to"] for n in query.get("normalized", [])}
        redirects = {r["from"]: r["to"] for r in query.get("redirects", [])}
        pages = {p["title"]: p for p in query.get("pages", [])}
        for row in batch:
            title = normalized.get(row["name"], row["name"])
            resolved = redirects.get(title, title)
            page = pages.get(resolved)
            if page is None or page.get("missing") or page.get("invalid"):
                links[row["id"]] = (row["name"], "", "")
            else:
                qid = page.get("pageprops", {}).get("wikibase_item", "")
                links[row["id"]] = (row["name"], resolved, qid)
        print(f"Stage 3: {min(start + BATCH, len(rows))}/{len(rows)} titles")
        time.sleep(1)

    with open(LINK_CACHE, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(["id", "original_title", "resolved_title", "qid"])
        for row_id in ids:
            writer.writerow([row_id, *links[row_id]])
    return links


def log_link_issues(rows, links, issues):
    for row in rows:
        original, resolved, qid = links[row["id"]]
        if not resolved:
            issues.log(row, "name", original, "page not found on Wikipedia", "no foaf:primaryTopic")
            continue
        if resolved != original and resolved.replace(" ", "_") != original.replace(" ", "_"):
            issues.log(row, "name", original, "page renamed since 2021",
                       f"linked through current title '{resolved}', dcterms:title keeps the 2021 title")
        if not qid:
            issues.log(row, "name", original, "no Wikidata item", "no foaf:primaryTopic")
        if row["id"] in LINK_REVIEW_NOTES:
            issues.log(row, *LINK_REVIEW_NOTES[row["id"]])


# ---------------------------------------------------------------- stage 4
def build_graph(rows, links, release_date):
    g = Graph()
    for prefix, ns in [("data", DATA), ("mwk", MWK), ("dcterms", DCTERMS), ("dctype", DCTYPE),
                       ("foaf", FOAF), ("dqv", DQV), ("sioc", SIOC), ("xsd", XSD), ("wd", WD)]:
        g.bind(prefix, ns)

    people = {"pedro": "Pedro João", "tiago": "Tiago Oliveira",
              "couto": "Luis Couto", "lopes": "Carla Teixeira Lopes"}
    for key, name in people.items():
        g.add((DATA[key], RDF.type, FOAF.Person))
        g.add((DATA[key], FOAF.name, Literal(name)))

    g.add((OUR_DATASET, RDF.type, DCTYPE.Dataset))
    g.add((OUR_DATASET, DCTERMS.title, Literal(
        "MWK: 5-star Linked Data version of the WikiProject Medicine article quality dataset", lang="en")))
    g.add((OUR_DATASET, DCTERMS.creator, DATA.pedro))
    g.add((OUR_DATASET, DCTERMS.creator, DATA.tiago))
    g.add((OUR_DATASET, DCTERMS.license, URIRef(SPDX + "CC-BY-SA-4.0")))
    g.add((OUR_DATASET, DCTERMS.created, Literal(release_date, datatype=XSD.date)))
    g.add((OUR_DATASET, DCTERMS.source, SOURCE_DATASET))

    g.add((SOURCE_DATASET, RDF.type, DCTYPE.Dataset))
    g.add((SOURCE_DATASET, DCTERMS.title, Literal("Wikipedia information quality assessment", lang="en")))
    g.add((SOURCE_DATASET, DCTERMS.creator, DATA.couto))
    g.add((SOURCE_DATASET, DCTERMS.creator, DATA.lopes))
    g.add((SOURCE_DATASET, DCTERMS.license, URIRef(SPDX + "CC-BY-SA-3.0")))
    g.add((SOURCE_DATASET, DCTERMS.created, Literal("2021-07-29", datatype=XSD.date)))

    for row in rows:
        rid = row["id"]
        article = DATA[f"article{rid}"]
        edits = DATA[f"article{rid}-edits"]
        structure = DATA[f"article{rid}-structure"]

        g.add((article, RDF.type, MWK.Article))
        g.add((article, DCTERMS.title, Literal(row["name"], lang="en")))
        g.add((article, DCTERMS.language, Literal(row["lang"], datatype=XSD.language)))
        g.add((article, DCTERMS.isPartOf, OUR_DATASET))
        if row["_rank"] is not None:
            g.add((article, MWK.rank, Literal(row["_rank"], datatype=XSD.positiveInteger)))
        for column, prop in ARTICLE_INT.items():
            g.add((article, prop, nonneg_int(row[column], column, rid)))
        g.add((article, MWK.translated, Literal(row["translated"] == "1")))
        g.add((article, MWK.qualityClass, row["_quality"]))
        g.add((article, MWK.importance, row["_importance"]))
        qid = links[rid][2]
        if qid:
            g.add((article, FOAF.primaryTopic, WD[qid]))

        g.add((article, MWK.hasEditActivity, edits))
        g.add((edits, RDF.type, MWK.EditActivity))
        for column, prop in EDIT_INT.items():
            g.add((edits, prop, nonneg_int(row[column], column, rid)))
        for column, prop in EDIT_DEC.items():
            g.add((edits, prop, decimal(row[column])))

        g.add((article, MWK.hasStructure, structure))
        g.add((structure, RDF.type, MWK.ArticleStructure))
        for column, prop in STRUCT_INT.items():
            g.add((structure, prop, nonneg_int(row[column], column, rid)))
        for column, prop in STRUCT_DEC.items():
            g.add((structure, prop, decimal(row[column])))

        for column, metric in METRICS.items():
            if column in row["_skip_metrics"]:
                continue
            measurement = DATA[f"article{rid}-{metric}"]
            g.add((article, DQV.hasQualityMeasurement, measurement))
            g.add((measurement, RDF.type, DQV.QualityMeasurement))
            g.add((measurement, DQV.isMeasurementOf, MWK[metric]))
            g.add((measurement, DQV.value, decimal(row[column])))
    return g


# ---------------------------------------------------------------- main
def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--refresh", action="store_true", help="query the Wikipedia API again")
    parser.add_argument("--release-date", help="dcterms:created of our dataset (default: from mwk.ttl)")
    args = parser.parse_args()
    release_date = args.release_date or release_date_from_ontology()
    OUT_DIR.mkdir(exist_ok=True)
    issues = Issues()

    rows = ingest()
    print(f"Stage 1: {len(rows)} rows from {SOURCE_CSV.relative_to(ROOT)}")
    rows = clean(rows, issues)
    print(f"Stage 2: {len(issues.rows)} cleaning decisions logged")
    links = link(rows, args.refresh)
    log_link_issues(rows, links, issues)
    graph = build_graph(rows, links, release_date)
    print(f"Stage 4: {len(graph)} triples")

    conforms, report = validate_graph(graph, str(SHAPES), str(ONTOLOGY))
    print(f"Stage 5: Conforms: {conforms}")
    if not conforms:
        print(report)
        sys.exit(1)

    OUT_TTL.write_text(graph.serialize(format="turtle").rstrip() + "\n", encoding="utf-8")
    with open(OUT_ISSUES, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=["id", "title", "column", "value", "issue", "action"],
                                lineterminator="\n")
        writer.writeheader()
        writer.writerows(issues.rows)
    stats = {
        "release_date": release_date,
        "triples": len(graph),
        "articles": len(rows),
        "measurements": sum(1 for _ in graph.subjects(RDF.type, DQV.QualityMeasurement)),
        "wikidata_links": sum(1 for _ in graph.subject_objects(FOAF.primaryTopic)),
        "renamed_titles": issues.count("page renamed since 2021"),
        "missing_pages": issues.count("page not found on Wikipedia"),
        "pages_without_wikidata_item": issues.count("no Wikidata item"),
        "skipped_flesch": sum(1 for r in issues.rows if r["column"] == "flesch"),
        "skipped_kincaid": sum(1 for r in issues.rows if r["column"] == "kincaid"),
        "missing_ranks": issues.count("missing rank"),
        "unknown_quality_class": issues.count("unknown quality class"),
        "unknown_importance": issues.count("unknown importance"),
        "conforms": conforms,
    }
    OUT_STATS.write_text(json.dumps(stats, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Stage 6: wrote {OUT_TTL.relative_to(ROOT)}, {OUT_ISSUES.relative_to(ROOT)}, {OUT_STATS.relative_to(ROOT)}")
    print(json.dumps(stats, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
