"""Validate MWK data against the MWK SHACL shapes.

Usage:
    python validate.py SHAPES ONTOLOGY DATA [DATA ...]
    python validate.py mwk-shapes.ttl mwk.ttl data/mwk-data.ttl

The ontology and the data are loaded into ONE graph before validation.
This is needed because the shapes check that quality and importance values
are skos:Concept, and those concepts are defined in the ontology (mwk.ttl).
Exit code 0 if the data conforms, 1 if it does not.
"""
import sys

from pyshacl import validate
from rdflib import Graph


def validate_graph(data: Graph, shapes_path: str, ontology_path: str):
    """Return (conforms, report_text) for data + ontology against the shapes."""
    merged = Graph()
    merged.parse(ontology_path, format="turtle")
    for triple in data:
        merged.add(triple)
    shapes = Graph().parse(shapes_path, format="turtle")
    conforms, _, report_text = validate(merged, shacl_graph=shapes, inference="none")
    return conforms, report_text


def main(argv):
    if len(argv) < 4:
        print(__doc__)
        return 2
    shapes_path, ontology_path, data_paths = argv[1], argv[2], argv[3:]
    data = Graph()
    for path in data_paths:
        data.parse(path, format="turtle")
    conforms, report_text = validate_graph(data, shapes_path, ontology_path)
    if not conforms:
        print(report_text)
    print(f"Conforms: {conforms}")
    return 0 if conforms else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
