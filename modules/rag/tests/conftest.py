import sys
import os

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../.."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

# Query translation calls a live LLM; tests enable it explicitly with a fake one.
os.environ.setdefault("RAG_TRANSLATE_QUERIES", "off")
