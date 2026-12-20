"""The evaluation knowledge base: long, openly licensed school-subject articles.

Each article is one document, exactly as a learner's upload is one document in
production (retrieval is always scoped to a single document_id). Long articles
matter: a 4-chunk document makes every retriever look perfect.

Text comes from Wikipedia (CC BY-SA 4.0) and is cached under data/corpus/ so
every run evaluates the same knowledge base. `python -m modules.rag.eval.corpus`
fetches anything missing.
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
from dataclasses import dataclass
from pathlib import Path
from typing import List

import urllib.parse
import urllib.request

DATA_DIR = Path(__file__).resolve().parent / "data"
CORPUS_DIR = DATA_DIR / "corpus"

# (document id, Wikipedia title, subject). Spread across the subjects lessons are
# made for, including two humanities articles with very different vocabulary.
ARTICLES = [
    ("photosynthesis", "Photosynthesis", "biology"),
    ("cell_biology", "Cell (biology)", "biology"),
    ("human_digestive_system", "Human digestive system", "biology"),
    ("newtons_laws", "Newton's laws of motion", "physics"),
    ("electric_current", "Electric current", "physics"),
    ("chemical_bond", "Chemical bond", "chemistry"),
    ("periodic_table", "Periodic table", "chemistry"),
    ("water_cycle", "Water cycle", "geography"),
    ("monsoon", "Monsoon", "geography"),
    ("french_revolution", "French Revolution", "history"),
    ("indian_independence_movement", "Indian independence movement", "history"),
    ("machine_learning", "Machine learning", "computer science"),
]

_API = "https://en.wikipedia.org/w/api.php"
_HEADERS = {"User-Agent": "ShikshakEval/1.0 (education research)"}

# Trailing sections are lists of links and citations, not teachable prose.
_DROP_SECTIONS = re.compile(r"^==+\s*(See also|References|Notes|Further reading|External links|Bibliography|Sources|Citations|Footnotes)\s*==+\s*$", re.I | re.M)


@dataclass(frozen=True)
class CorpusDoc:
    document_id: str
    title: str
    subject: str
    text: str

    @property
    def filename(self) -> str:
        return f"{self.document_id}.txt"


def _clean(extract: str) -> str:
    cut = _DROP_SECTIONS.search(extract)
    if cut:
        extract = extract[: cut.start()]
    # Wikipedia's "== Heading ==" lines become plain headings, which the
    # project's own parser already turns into sections.
    extract = re.sub(r"^(=+)\s*(.*?)\s*\1\s*$", lambda m: m.group(2), extract, flags=re.M)
    return re.sub(r"\n{3,}", "\n\n", extract).strip()


def fetch(title: str) -> str:
    params = {"action": "query", "prop": "extracts", "explaintext": 1, "titles": title, "format": "json", "formatversion": 2, "redirects": 1}
    req = urllib.request.Request(f"{_API}?{urllib.parse.urlencode(params)}", headers=_HEADERS)
    for attempt in range(6):
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                page = json.load(resp)["query"]["pages"][0]
            break
        except urllib.error.HTTPError as e:
            if e.code != 429 or attempt == 5:
                raise
            # Polite back-off: honour Retry-After, else wait longer each time.
            time.sleep(float(e.headers.get("Retry-After") or 0) or 10 * (attempt + 1))
    if "extract" not in page:
        raise RuntimeError(f"Wikipedia has no article titled {title!r}")
    return _clean(page["extract"])


def build(refresh: bool = False) -> List[CorpusDoc]:
    """Fetch any article not cached yet (or all of them with refresh=True)."""
    CORPUS_DIR.mkdir(parents=True, exist_ok=True)
    manifest = []
    for doc_id, title, subject in ARTICLES:
        path = CORPUS_DIR / f"{doc_id}.txt"
        if refresh or not path.exists():
            path.write_text(fetch(title), encoding="utf-8")
            time.sleep(2)  # one request every couple of seconds is well inside their limits
        manifest.append({"document_id": doc_id, "title": title, "subject": subject,
                         "source": f"https://en.wikipedia.org/wiki/{title.replace(' ', '_')}", "license": "CC BY-SA 4.0"})
    (DATA_DIR / "corpus_manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return load()


def load() -> List[CorpusDoc]:
    docs = []
    for doc_id, title, subject in ARTICLES:
        path = CORPUS_DIR / f"{doc_id}.txt"
        if not path.exists():
            raise FileNotFoundError(f"{path} is missing; run `python -m modules.rag.eval.corpus` first")
        docs.append(CorpusDoc(doc_id, title, subject, path.read_text(encoding="utf-8")))
    return docs


if __name__ == "__main__":
    for d in build():
        print(f"{d.document_id:32s} {len(d.text.split()):6d} words")
