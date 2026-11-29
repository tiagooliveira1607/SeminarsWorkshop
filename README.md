# MWK: 5-star Linked Data for WikiProject Medicine article quality

This project turns a 3-star CSV dataset about the quality of health-related Wikipedia
articles into a 5-star knowledge graph. It contains the vocabulary (ontology), the
Linked Data Application Profile expressed as SHACL shapes, the conversion pipeline and
the generated RDF data.

Data Interoperability workshop, Seminars, Master in Informatics and Computing Engineering
(MEIC), Faculty of Engineering, University of Porto.
Authors: Pedro João and Tiago Oliveira.

## Source dataset

Couto, L., Lopes, C. T., Domingues, G. *Wikipedia information quality assessment*. 
INESC TEC research data repository, 2021. https://doi.org/10.25747/wfzk-h937
Licence: CC BY-SA 3.0.

It describes the 1,000 most viewed English Wikipedia articles listed by WikiProject
Medicine, with 45 columns of editing, structure, readability and quality metrics.
The source data was collected from Wikipedia, whose content is also under CC BY-SA.

The dataset is **static** (a 2021 snapshot).

## Repository

| Path | Content |
|---|---|
| `mwk.ttl` | MWK vocabulary (minted terms, SKOS scales, DQV metrics) |
| `mwk-shapes.ttl` | SHACL shapes: the application profile as machine-checkable rules |
| `docs/matrix.tsv` | Vocabulary alignment and constraints matrix |
| `pipeline/pipeline.py` | Conversion pipeline |
| `validate.py` | Validates data against the shapes |
| `source/dataset.csv` | The source CSV, unchanged |
| `data/mwk-data.ttl` | The generated 5-star data |
| `data/issues.csv` | Every cleaning and linking decision |
| `data/wikidata_links.csv` | Cached Wikipedia/Wikidata lookups |
| `data/stats.json` | Summary numbers of the last run |

## How to run

```bash
pip install -r requirements.txt
python pipeline/pipeline.py              # uses the cached Wikidata links, no network needed
python pipeline/pipeline.py --refresh    # queries the Wikipedia API again
python validate.py mwk-shapes.ttl mwk.ttl data/mwk-data.ttl
```

The pipeline stops with an error if the data does not conform to the shapes.
The ontology is loaded together with the data for validation, because the shapes check
that quality and importance values are concepts defined in `mwk.ttl`.

## Vocabulary and identifiers

- Vocabulary namespace: `https://w3id.org/mwk/` (prefix `mwk:`). Every term resolves to `mwk.ttl`.
- Reused vocabularies: Dublin Core (`dcterms:`, `dctype:`), FOAF, SKOS, DQV and SIOC.
- Instance IRIs are hash IRIs on the data file:
  `https://raw.githubusercontent.com/tiagooliveira1607/SeminarsWorkshop/master/data/mwk-data.ttl#article{id}`,
  with `-edits`, `-structure` and `-{Metric}` suffixes for the related nodes. `{id}` is the `id` column of the source.
- Each article links to its topic on Wikidata with `foaf:primaryTopic` (the fifth star).

## Results of the current run

From `data/stats.json`: 1,000 articles, 89,996 triples, 12,995 quality measurements,
999 articles linked to Wikidata. The data conforms to the shapes.

## Known issues

All are listed in `data/issues.csv`:

- 4 articles have no rank in the source, so they have no `mwk:rank`.
- 5 Flesch values are `-1` ("not assessed" in the source), so they have no Flesch measurement.
- 7 quality classes and 7 importance levels are `Unknown`, mapped to `mwk:Unassessed` and `mwk:Unknown`.
- 47 articles were renamed on Wikipedia since 2021. They are linked through their current title, and `dcterms:title` keeps the 2021 title. All 47 links were checked by hand. One is a looser match (id 60609, "FFP standards" → Q3297368, the FFP mask), which was kept because Wikipedia links it to the page.
- 1 article ("List of youngest birth mothers") no longer exists on Wikipedia, so it has no Wikidata link.

## Licences

- Data (`data/`): CC BY-SA 4.0, adapted from the CC BY-SA 3.0 source dataset.
- Vocabulary (`mwk.ttl`): CC BY 4.0.
- Code: MIT (see `LICENSE`).

## How to cite

- 5-star data: https://doi.org/10.5281/zenodo.24661879
- Project snapshot (this repository): the DOI is added after the v1.0 release.
- Source dataset: https://doi.org/10.25747/wfzk-h937
