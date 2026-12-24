import os
import shutil
import sys
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
from flask import jsonify
import os
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
from functools import wraps
from flask import Flask, redirect, render_template, session, request, url_for, jsonify
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flasgger import Swagger
from dotenv import load_dotenv


# --- Dynamic Agent Loader: MUST be before any Flask app/routes ---
from core.agent_loader import discover_agents
AGENT_CLASSES = discover_agents()
print(f"[AgentLoader] Discovered agents: {list(AGENT_CLASSES.keys())}")

load_dotenv(ROOT / ".env")

PREMIUM_FEATURES_ENABLED = os.getenv("PREMIUM_FEATURES_ENABLED", "true").lower() == "true"

from platform_ops.web import platform_bp
from live.web import live_bp
from studio.web import studio_bp
from label.web import label_bp
from dashboard.label.focus import focus_bp

from dashboard.label.ledger import ledger_bp
from dashboard.label.sage import sage_bp
from dashboard.label.scribe import scribe_bp

TEMPLATES_DIR = ROOT / "templates"
STATIC_DIR = ROOT / "static"


app = Flask(
    __name__,
    template_folder=str(TEMPLATES_DIR),
    static_folder=str(STATIC_DIR)
)


# --- Flask-Limiter setup with Redis backend ---
redis_url = os.getenv("REDIS_URL")
# Fall back to in-memory limiter when Redis is unavailable (local dev)
limiter = Limiter(
    get_remote_address,
    app=app,
    storage_uri=redis_url if redis_url else "memory://",
    default_limits=["60 per minute"]
)



# --- Flasgger Swagger UI config ---
swagger_config = {
    "headers": [],
    "specs": [
        {
            "endpoint": 'apispec_1',
            "route": '/apispec_1.json',
            "rule_filter": lambda rule: True,  # all endpoints
            "model_filter": lambda tag: True,  # all models
        }
    ],
    "static_url_path": "/flasgger_static",
    "swagger_ui": True,
    "specs_route": "/apidocs/"
}
swagger = Swagger(app, config=swagger_config)

SECRET_KEY = os.getenv("SECRET_KEY", os.urandom(24).hex())
app.secret_key = SECRET_KEY

MAESTRO_TOKEN = (os.getenv("MAESTRO_TOKEN") or "").strip()
MAESTRO_DEV_MODE = os.getenv("MAESTRO_DEV_MODE", "").strip() == "1"

if not MAESTRO_TOKEN and not MAESTRO_DEV_MODE:
    # Don't crash — run in locked mode and show a helpful message on /login
    app.logger.warning(
        "MAESTRO_TOKEN is not set. Dashboard is locked. "
        "Set MAESTRO_TOKEN in .env (recommended) or set MAESTRO_DEV_MODE=1 for local dev."
    )

def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not session.get("authenticated"):
            return redirect(url_for("login_page", next=request.path))
        return f(*args, **kwargs)
    return decorated_function


def _normalize_token(value: str) -> str:
    """Normalize token strings for safe exact-match comparisons."""
    token = (value or "").strip()
    if len(token) >= 2 and token[0] == token[-1] and token[0] in {"'", '"'}:
        token = token[1:-1].strip()
    return token

# Register blueprints
app.register_blueprint(platform_bp, url_prefix="/platform")
app.register_blueprint(live_bp, url_prefix="/live")
app.register_blueprint(studio_bp, url_prefix="/studio")
app.register_blueprint(label_bp,   url_prefix="/label")
app.register_blueprint(ledger_bp,  url_prefix="/label/ledger")
app.register_blueprint(sage_bp,    url_prefix="/label/sage")
app.register_blueprint(scribe_bp,  url_prefix="/label/scribe")
app.config["LABEL_URL_PREFIX"] = "/label"
app.register_blueprint(focus_bp,   url_prefix="/label")

# --- Public site / SEO -------------------------------------------------------
# The root URL serves a public landing page for search engines and new
# visitors. Everything else (dashboard, APIs, login) stays out of search.
CANONICAL_HOST = os.getenv("CANONICAL_HOST", "rascalworks.lrrecords.com.au").strip()
LEGACY_HOSTS = {
    h.strip().lower()
    for h in os.getenv("LEGACY_HOSTS", "maestro-ai.up.railway.app").split(",")
    if h.strip()
}
PUBLIC_INDEXABLE_PATHS = {"/", "/robots.txt", "/sitemap.xml", "/llms.txt", "/favicon.ico"}


@app.before_request
def redirect_legacy_host():
    """301 GET/HEAD requests on the old Railway hostname to the canonical domain.

    Only GET/HEAD are redirected so webhooks and API POSTs to the old
    hostname keep working.
    """
    host = (request.host or "").split(":")[0].lower()
    if CANONICAL_HOST and host in LEGACY_HOSTS and request.method in ("GET", "HEAD"):
        qs = request.query_string.decode("utf-8", "ignore")
        target = f"https://{CANONICAL_HOST}{request.path}" + (f"?{qs}" if qs else "")
        return redirect(target, code=301)
    return None


@app.after_request
def add_robots_header(response):
    """Keep app screens, APIs and the login page out of search results."""
    path = request.path or "/"
    if path not in PUBLIC_INDEXABLE_PATHS and not path.startswith("/static/"):
        response.headers.setdefault("X-Robots-Tag", "noindex, nofollow")
    return response


def _site_url() -> str:
    return f"https://{CANONICAL_HOST}" if CANONICAL_HOST else request.url_root.rstrip("/")


@app.route("/healthz")
@limiter.exempt
def healthz():
    server = "gunicorn" if "gunicorn" in request.environ.get("SERVER_SOFTWARE", "") else "other"
    return jsonify({"status": "ok", "server": server}), 200


@app.route("/")
def index():
    if session.get("authenticated"):
        return redirect(url_for("hub"))
    return render_template("landing.html")


@app.route("/robots.txt")
def robots_txt():
    body = "\n".join([
        "User-agent: *",
        "Allow: /$",
        "Allow: /static/",
        "Allow: /llms.txt",
        "Disallow: /hub",
        "Disallow: /agents",
        "Disallow: /label",
        "Disallow: /live",
        "Disallow: /studio",
        "Disallow: /platform",
        "Disallow: /apidocs",
        "Disallow: /apispec_1.json",
        "Disallow: /flasgger_static",
        "Disallow: /api",
        "",
        f"Sitemap: {_site_url()}/sitemap.xml",
        "",
    ])
    return app.response_class(body, mimetype="text/plain")


@app.route("/sitemap.xml")
def sitemap_xml():
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f"  <url><loc>{_site_url()}/</loc><changefreq>monthly</changefreq><priority>1.0</priority></url>\n"
        "</urlset>\n"
    )
    return app.response_class(xml, mimetype="application/xml")


@app.route("/llms.txt")
def llms_txt():
    body = "\n".join([
        "# Rascalworks OS",
        "",
        "> Open-source, multi-agent AI operating system for independent music labels, studios, "
        "managers and touring teams. Built at LRRecords (Little Rascal Records), Rockingham, Western Australia.",
        "",
        f"- [Product overview]({_site_url()}/): what Rascalworks OS does, departments, agents and pricing tiers",
        "- [Source code (MIT)](https://github.com/lrrecords/maestro-ai)",
        "- [Quickstart](https://github.com/lrrecords/maestro-ai/blob/main/docs/quickstart.md)",
        "- [LRRecords](https://lrrecords.com.au/rascalworks-os)",
        "",
    ])
    return app.response_class(body, mimetype="text/plain")


@app.route("/favicon.ico")
def favicon():
    return app.send_static_file("favicon.ico")

@app.route("/label")
@login_required
def label_root_alias():
    return redirect(url_for("label.index"))

@app.route("/hub")
@login_required
def hub():
    return render_template("hub.html")

@app.route("/login", methods=["GET", "POST"])
def login_page():
    next_url = request.form.get("next") or request.args.get("next", url_for("hub"))
    error = None

    configured_token = _normalize_token(MAESTRO_TOKEN)
    token_configured = bool(configured_token)
    if request.method == "POST":
        token = _normalize_token(request.form.get("token", ""))

        # Dev bypass: if explicitly enabled and no real token is configured
        if MAESTRO_DEV_MODE and not token_configured:
            if token:
                session["authenticated"] = True
                return redirect(next_url)
            error = "Enter any token to continue (dev mode)."

        else:
            # Normal mode: must have MAESTRO_TOKEN configured and match exactly
            if not token_configured:
                error = "Dashboard not configured: MAESTRO_TOKEN is missing. Set it in your .env."
            elif token == configured_token:
                session["authenticated"] = True
                return redirect(next_url)
            else:
                error = "Invalid token. Try again."

    return render_template(
        "login.html",
        error=error,
        next_url=next_url,
        token_configured=token_configured,
        dev_mode=MAESTRO_DEV_MODE,
    )

@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login_page"))

@app.route("/agents")
@login_required
def list_agents():
    """
    List all discovered agent class names (open core + premium).
    """
    page_routes = {
        "FOCUS": "/agents/focus",
        "MULTI_LABEL_ONBOARDING": "/agents/multi-label-onboarding",
        "SCRIBE": "/label/scribe/",
        "LEDGER": "/label/ledger/",
    }
    department_routes = {
        "label": "/label",
        "studio": "/studio",
        "live": "/live",
        "platform": "/platform",
        "platform_ops": "/platform",
    }

    agent_entries = []
    for class_name, agent_cls in AGENT_CLASSES.items():
        display_name = getattr(agent_cls, "name", class_name.replace("Agent", "").upper())
        department = str(getattr(agent_cls, "department", "") or "").strip().lower()
        is_premium = bool(getattr(agent_cls, "premium", False))
        fields = getattr(agent_cls, "FIELDS", [])
        if not isinstance(fields, list):
            fields = []

        # Hide framework/internal entries from the user-facing list.
        if class_name == "BaseAgent" or display_name in {"BASE", "BASEAGENT"} or department == "core":
            continue

        action_label = "UNAVAILABLE"
        action_url = None
        action_enabled = False
        action_kind = "disabled"

        if display_name in page_routes:
            action_label = "OPEN"
            action_url = page_routes[display_name]
            action_enabled = True
            action_kind = "open"
        elif department in department_routes:
            action_label = "OPEN"
            action_url = department_routes[department]
            action_enabled = True
            action_kind = "open"
        else:
            action_label = "RUN"
            action_url = f"/agents/run/{class_name}"
            action_enabled = True
            action_kind = "run"

        agent_entries.append({
            "name": display_name,
            "class_name": class_name,
            "department": department or "unknown",
            "premium": is_premium,
            "fields": fields,
            "action_label": action_label,
            "action_url": action_url,
            "action_enabled": action_enabled,
            "action_kind": action_kind,
        })

    agent_entries.sort(key=lambda item: item["name"])

    premium_agent_pages = []
    if PREMIUM_FEATURES_ENABLED:
        premium_agent_pages = [
            {"name": "FOCUS", "url": "/agents/focus"},
            {"name": "MULTI_LABEL_ONBOARDING", "url": "/agents/multi-label-onboarding"},
            {"name": "SCRIBE", "url": "/label/scribe/"},
        ]
    return render_template(
        "agents_list.html",
        agent_entries=agent_entries,
        premium_agent_pages=premium_agent_pages,
    )


@app.route("/agents/focus", methods=["GET", "POST"])
@login_required
def agent_focus():
    """Dashboard page for the FOCUS (CEO Priority Queue) premium agent."""
    result = None
    error = None
    form = {}

    if PREMIUM_FEATURES_ENABLED and request.method == "POST":
        form = {
            "max_items": request.form.get("max_items", "10"),
            "artist_slug": request.form.get("artist_slug", "").strip() or None,
        }
        try:
            from premium_agents.focus import FocusAgent
            agent = FocusAgent()
            context = {k: v for k, v in form.items() if v is not None}
            result = agent.run(context)
        except Exception as exc:
            error = str(exc)
    elif request.method == "POST":
        # POST attempted while premium disabled — ignore silently (gate shows)
        pass

    return render_template(
        "agents/focus.html",
        premium_enabled=PREMIUM_FEATURES_ENABLED,
        result=result,
        error=error,
        form=form,
    )


@app.route("/agents/multi-label-onboarding", methods=["GET", "POST"])
@login_required
def agent_multi_label_onboarding():
    """Dashboard page for the Multi-Label Onboarding premium agent."""
    result = None
    error = None
    form = {}

    if PREMIUM_FEATURES_ENABLED and request.method == "POST":
        form = {
            "label_name": request.form.get("label_name", "").strip(),
            "label_slug": request.form.get("label_slug", "").strip(),
            "owner_name": request.form.get("owner_name", "").strip(),
            "owner_email": request.form.get("owner_email", "").strip(),
            "genre_focus": request.form.get("genre_focus", "").strip(),
            "artist_count": request.form.get("artist_count", "").strip(),
            "use_llm": request.form.get("use_llm", "no"),
        }
        try:
            from premium_agents.multi_label_onboarding import MultiLabelOnboardingAgent
            agent = MultiLabelOnboardingAgent()
            result = agent.run(form)
        except Exception as exc:
            error = str(exc)
    elif request.method == "POST":
        pass

    return render_template(
        "agents/multi_label_onboarding.html",
        premium_enabled=PREMIUM_FEATURES_ENABLED,
        result=result,
        error=error,
        form=form,
    )

# Run an agent by name and return its output as JSON
@app.route("/agents/run/<agent_name>", methods=["POST", "GET"])
@login_required
def run_agent(agent_name):
    agent_cls = AGENT_CLASSES.get(agent_name)
    if not agent_cls:
        return jsonify({"error": f"Agent '{agent_name}' not found."}), 404
    try:
        agent = agent_cls()
        # For demo, use empty context or pass JSON from POST body if desired
        context = {}
        result = agent.run(context)
        return jsonify({"result": result})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

print("Registered routes:")
for rule in app.url_map.iter_rules():
    print(rule)
if __name__ == "__main__":
    port = int(os.getenv("PORT", "8080"))
    if os.getenv("RAILWAY_ENVIRONMENT_NAME") == "production" and shutil.which("gunicorn"):
        print("server=gunicorn", flush=True)
        os.execvp("gunicorn", [
            "gunicorn", "--chdir", str(ROOT / "dashboard"),
            "app:app", "--bind", f"0.0.0.0:{port}", "--workers", "2",
            "--threads", "4", "--timeout", "120", "--access-logfile", "-",
        ])
    debug = os.getenv("FLASK_DEBUG", "").strip() == "1"
    app.run(host="0.0.0.0", port=port, debug=debug)