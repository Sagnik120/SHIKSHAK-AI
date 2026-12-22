
#!/usr/bin/env python3
"""Start the Shikshak AI server with the configured host and port.

Equivalent to invoking uvicorn directly, but reads HOST/PORT from .env and
prints the checks worth seeing before a demo.
"""
import os
import sys
from pathlib import Path

# macOS: Pillow shapes Hindi (matras, conjuncts) only when it can load
# libfribidi, which Homebrew installs outside the default library path. The
# path must be set before Python starts, so re-launch once with it.
_BREW_LIB = "/opt/homebrew/lib" if os.path.isdir("/opt/homebrew/lib") else "/usr/local/lib"
if (
    sys.platform == "darwin"
    and os.path.exists(os.path.join(_BREW_LIB, "libfribidi.0.dylib"))
    and _BREW_LIB not in os.environ.get("DYLD_LIBRARY_PATH", "").split(":")
):
    os.environ["DYLD_LIBRARY_PATH"] = ":".join(p for p in (_BREW_LIB, os.environ.get("DYLD_LIBRARY_PATH")) if p)
    os.execv(sys.executable, [sys.executable] + sys.argv)

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from modules.backend.src.config import settings  # noqa: E402


def preflight() -> None:
    print(f"  Database        {settings.database_url}")
    print(f"  Environment     {settings.environment}")

    if settings.smtp_configured:
        print(f"  Email           SMTP via {settings.smtp_host} as {settings.smtp_user}")
    else:
        print("  Email           NOT CONFIGURED — codes go to data/outbox/ and the API response")
        if settings.environment == "production":
            print("                  ^ set SMTP_USER and SMTP_PASSWORD before going live")

    try:
        from PIL import features
        shaped = features.check("raqm")
    except Exception:
        shaped = False
    print("  Hindi boards    " + ("shaped (raqm)" if shaped else "NOT SHAPED — install fribidi (brew install fribidi / apt libfribidi0)"))

    if os.getenv("GEMINI_API_KEY", "").strip():
        print("  LLM             Gemini (live)")
    else:
        print("  LLM             offline fallback adapter — set GEMINI_API_KEY for real lessons")

    if not os.getenv("SECRET_KEY", "").strip():
        print("  Secret key      generated and stored in data/.secret_key")
        if settings.environment == "production":
            print("                  ^ set SECRET_KEY explicitly in production")

    if settings.environment == "production" and settings.expose_dev_otp:
        print("\n  NOTE: OTP codes are shown on screen and not emailed (demo mode).")
        print("        Set ENABLE_SMTP_SEND=true with SMTP/Resend configured to email them.\n")

    if settings.environment == "production":
        _production_warnings()


def _production_warnings() -> None:
    """Flag the deploy-time footguns that are invisible until they bite."""
    from modules.backend.src.db.base import IS_POSTGRES

    if IS_POSTGRES:
        print("\n  Database: PostgreSQL (accounts and lessons survive redeploys).")
        print("            Run `alembic upgrade head` on every deploy; set DB_AUTO_CREATE=false.")
        print("  WARNING: uploads, rendered media and the vector index are still on the")
        print(f"           local filesystem ({settings.upload_root}, {settings.media_root}).")
        print("           Mount a persistent disk there or they reset on redeploy.")
    else:
        db_path = str(settings.database_url).replace("sqlite:///", "")
        if not os.path.isabs(db_path):
            db_path = str(settings.project_root / db_path)

        # Hosts like Render give a container an ephemeral filesystem: everything
        # written is discarded on every deploy and restart. With SQLite and no
        # mounted disk the database, uploads, rendered videos and the Chroma
        # index all reset, accounts included. Point DATABASE_URL at PostgreSQL.
        print("\n  WARNING: all state is on the local filesystem:")
        print(f"             database  {db_path}")
        print(f"             uploads   {settings.upload_root}")
        print(f"             media     {settings.media_root}")
        print(f"             index     {os.getenv('CHROMA_PERSIST_DIR', './chroma_db')}")
        print("           If this host has an ephemeral filesystem (Render free tier,")
        print("           Heroku, most container PaaS), every deploy or restart wipes")
        print("           accounts, lessons and uploads. Set DATABASE_URL to PostgreSQL")
        print("           (docs/SETUP_GUIDE.md) and mount a disk for media.")

    print("\n  WARNING: retrieval models are loaded lazily on the FIRST document")
    print("           upload, not at startup. Defaults need roughly:")
    print("             BAAI/bge-m3              ~2.4 GB resident")
    print("             BAAI/bge-reranker-v2-m3  ~1.3 GB on top of that")
    print("           An instance smaller than ~4 GB will be OOM-killed the first")
    print("           time a learner uploads a file. For a small instance set")
    print("           EMBEDDING_BACKEND/EMBEDDING_MODEL to a MiniLM-sized model")
    print("           and RERANKER_ENABLED=false.\n")


def main() -> None:
    import uvicorn

    host = os.getenv("HOST", "0.0.0.0")
    port = int(os.getenv("PORT", "8000"))

    # Cloud environments (Render, Railway, Heroku, Fly, Cloud Run) provide $PORT or $RENDER.
    # Never enable reloader in cloud deployments: file writes to SQLite/data trigger
    # WatchFiles restart loops, which shut down the worker and cause port scan timeouts.
    is_cloud = bool(
        os.getenv("RENDER")
        or os.getenv("PORT")
        or os.getenv("DYNO")
        or os.getenv("FLY_APP_NAME")
        or os.getenv("K_SERVICE")
        or os.getenv("ENVIRONMENT", "").strip().lower() == "production"
    )
    # Opt-in (RELOAD=true): every code save restarts the server, which drops
    # every live classroom mid-lesson — confusing when you're testing lessons.
    reload_enabled = (
        os.getenv("RELOAD", "").strip().lower() in ("1", "true", "yes")
        and settings.environment == "development"
        and not is_cloud
    )

    print(f"\nShikshak AI — starting on http://{host}:{port}\n")
    preflight()
    print()

    kwargs = {
        "host": host,
        "port": port,
        "reload": reload_enabled,
        "timeout_keep_alive": 75,
    }
    if reload_enabled:
        kwargs["reload_dirs"] = [str(ROOT / "modules"), str(ROOT / "scripts")]
        kwargs["reload_excludes"] = ["data/*", "chroma_db/*", "*.db*", "*.wal", "*.shm", "storage/*"]

    uvicorn.run("modules.backend.src.main:app", **kwargs)


if __name__ == "__main__":
    main()
