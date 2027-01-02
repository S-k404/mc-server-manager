"""The optional small language model (Ollama) that reads a mod's page (modnotes.py) and explains things (advice.py).

The Ollama already running on this Mac is used first (127.0.0.1:11434, the normal Ollama app): no Docker. Only when this Mac has
no Ollama of its own does `mc llm start` run a copy in Docker: one container, `minecraft-llm`, published on loopback only, with its
models in the volume `minecraft-llm-models`. It restarts with Docker and unloads the model by itself when idle. When something
already answers on 11434, mc never starts that copy.

Rules that keep it private and predictable:
  - mc never downloads a model unless you ask (`mc llm start` for its own Docker copy; `ollama pull` for your Ollama);
  - models that run on Ollama's servers ("cloud" models) are refused, and proxies are not used: nothing leaves this Mac;
  - mc only ever sends text and shows what comes back as plain text.
Model names are Ollama's (`ollama.com/library`); `mc llm model <name>` changes the one in use.
It calls urllib directly instead of core.http on purpose: the model is on localhost, a slow answer is normal, and a retry would
send the same question twice.
"""
import json
import re
import shutil
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import container as dk
from . import platform
from .core import Fail, die, info, ok, port_open, save_setting, setting, warn

CONTAINER = "minecraft-llm"
IMAGE = "ollama/ollama:latest"
VOLUME = "minecraft-llm-models"
HOST, PORT = "127.0.0.1", 11434
DEFAULT_MODEL = "qwen2.5:1.5b"          # about 1 GB; follows JSON instructions well for its size
MEMORY = "4g"                           # a cap, not a reservation (the Docker copy only)

NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/\-]{0,127}")
CLOUD_RE = re.compile(r"(?i)[:\-]cloud$")          # qwen3-coder:480b-cloud, glm-4.6:cloud: these run on Ollama's servers
NAME_HELP = "A model name looks like qwen2.5:1.5b or llama3.2:1b (see ollama.com/library)."


def model():
    return setting("llm_model") or DEFAULT_MODEL


def enabled():
    """True once `mc llm start` has been run (and not stopped): the notes after installing a mod are written then."""
    return setting("llm") in ("docker", "host")


def allowed():
    """False only after `mc llm stop`. Something a person asks for (explain) may use an Ollama that is simply running."""
    return setting("llm") != "off"


def notes_on():
    """Should a newly installed mod's page be read? Needs the model enabled; `mc llm notes off` turns just this off."""
    return enabled() and bool(setting("mod_notes", True))


def host_app():
    """Where the Ollama installed on this Mac is (its command or its app), or None."""
    found = shutil.which("ollama")
    if found:
        return found
    if platform.IS_MAC:
        for app in (Path("/Applications/Ollama.app"), Path.home() / "Applications" / "Ollama.app"):
            if app.exists():
                return str(app)
    return None


def _url(path):
    return f"http://{HOST}:{PORT}{path}"


def _open(req, timeout):
    """urlopen that never goes through a proxy: an HTTP_PROXY in the environment must not see what is asked."""
    send = urllib.request.build_opener(urllib.request.ProxyHandler({})).open
    return send(req, timeout=timeout)


def _call(path, data=None, timeout=10):
    """JSON in, JSON out. Dies with a plain message when Ollama isn't there or answers with an error."""
    body = json.dumps(data).encode() if data is not None else None
    req = urllib.request.Request(_url(path), data=body, headers={"Content-Type": "application/json"})
    try:
        with _open(req, timeout) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        try:
            detail = json.load(e).get("error", "")
        except (ValueError, AttributeError):
            detail = ""
        die(f"The local model answered with an error ({e.code}){': ' + detail if detail else ''}")
    except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
        die(f"Can't reach the local model ({getattr(e, 'reason', e)}). Open the Ollama app, or run: mc llm start")
    except ValueError:
        die("The local model sent something that isn't JSON.")


def _listing():
    """What /api/tags lists (one dict per downloaded model), or None when Ollama isn't answering. Never raises."""
    try:
        with _open(urllib.request.Request(_url("/api/tags")), 2) as r:
            data = json.load(r)
        return [m for m in data.get("models") or [] if isinstance(m, dict) and isinstance(m.get("name"), str)]
    except Exception:                        # noqa: BLE001 - a status check must not fail, whatever is on that port
        return None


def ready():
    """Is Ollama answering? Never raises (a status check must not fail because the model is absent)."""
    return _listing() is not None


def _is_cloud(entry):
    return bool(CLOUD_RE.search(entry["name"]) or entry.get("remote_host") or entry.get("remote_model"))


def _is_embedding(entry):
    """A model that only turns text into numbers (for search) and can't answer a question."""
    caps = entry.get("capabilities")
    if caps:
        return "completion" not in caps
    details = entry.get("details") or {}
    families = details.get("families") or [details.get("family") or ""]
    return "embed" in entry["name"].lower() or any("bert" in str(f) for f in families)


def _match(name, listing):
    return next((m for m in listing if m["name"] == name or (":" not in name and m["name"] == f"{name}:latest")), None)


def models():
    """Names of the models already downloaded."""
    return [m["name"] for m in _call("/api/tags").get("models", [])]


def usable_models(listing=None):
    """The downloaded models that can answer a question here (not embedding-only, not on Ollama's servers)."""
    listing = _listing() if listing is None else listing
    return [m["name"] for m in listing or [] if not _is_cloud(m) and not _is_embedding(m)]


def has_model(name=None):
    name = name or model()
    have = models()
    return name in have or (":" not in name and f"{name}:latest" in have)


def check_name(name):
    """A model name mc will use: well formed, not a cloud model, and not one that can only make embeddings."""
    name = str(name).strip()
    if not NAME_RE.fullmatch(name):
        raise Fail(NAME_HELP)
    if CLOUD_RE.search(name):
        raise Fail(f"'{name}' runs on Ollama's servers, not on this Mac. mc only uses models that run here.")
    entry = _match(name, _listing() or [])
    if entry and _is_cloud(entry):
        raise Fail(f"'{name}' runs on Ollama's servers, not on this Mac. mc only uses models that run here.")
    if _is_embedding(entry or {"name": name}):
        raise Fail(f"'{name}' only makes embeddings (it is for search), so it can't answer questions. Pick a chat model.")
    return name


def chat(system, user, schema=None, timeout=120):
    """Ask the model once and return its answer text. `schema` (a JSON schema) makes Ollama return matching JSON."""
    name = check_name(model())
    reply = _call("/api/chat", {
        "model": name, "stream": False, "format": schema or "json",
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "options": {"temperature": 0, "num_ctx": 4096}}, timeout=timeout)
    return (reply.get("message") or {}).get("content", "")


# ---------- lifecycle ----------
def ours():
    """Is mc's own Docker copy the thing running? False when Docker is closed or missing (and nothing is started)."""
    return dk.state(CONTAINER) == "running"


def pull_model(name=None):
    """Download a model (a few hundred MB to ~1 GB; Ollama verifies every layer's sha256). Only when a person asked."""
    name = name or model()
    info(f"Downloading the model '{name}' (this happens once)...")
    req = urllib.request.Request(_url("/api/pull"), data=json.dumps({"model": name, "stream": True}).encode(),
                                 headers={"Content-Type": "application/json"})
    last = -1
    try:
        with _open(req, 1800) as r:
            for line in r:
                msg = json.loads(line)
                if msg.get("error"):
                    die(f"Ollama couldn't pull '{name}': {msg['error']}. Pick another model: mc llm model <name>")
                if msg.get("total") and msg.get("completed") is not None:
                    pct = int(msg["completed"] * 100 / msg["total"]) // 20 * 20          # report every 20 %
                    if pct != last:
                        last = pct
                        info(f"  {msg.get('status', 'downloading')}: {pct}%")
    except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
        die(f"Lost the connection to the local model while downloading ({getattr(e, 'reason', e)}).")
    ok(f"Model '{name}' is ready.")


def start(wait=True):
    """Use the Ollama that is already running. Without one, and only if this Mac has no Ollama of its own, run a copy in
    Docker (pulling its image and the model the first time)."""
    if ready():
        docker = ours()
        save_setting("llm", "docker" if docker else "host")
        where = "the copy in Docker" if docker else "the Ollama on this Mac"
        ok(f"Using {where} ({HOST}:{PORT}, this Mac only).")
        if not has_model():
            if docker:
                pull_model()
            else:
                warn(f"The model '{model()}' isn't downloaded. Download it with: ollama pull {model()}")
        return
    if port_open(HOST, PORT, 0.5):
        die(f"Something else is using port {PORT} on this Mac and it doesn't answer like Ollama, so nothing was started.")
    if host_app():
        die("Ollama is installed on this Mac but isn't open. Open the Ollama app, then run: mc llm start")
    dk.require()
    dk.pull(IMAGE, say=ok)
    dk.remove(CONTAINER)
    dk.run("--name", CONTAINER, "--restart", "unless-stopped", *dk.HARDENING, "--memory", MEMORY,
           "-v", f"{VOLUME}:/root/.ollama", "-p", f"{HOST}:{PORT}:{PORT}", IMAGE)
    save_setting("llm", "docker")
    if not wait:
        return
    for _ in range(60):
        if ready():
            break
        time.sleep(1)
    else:
        die("The local model didn't answer within a minute. See: docker logs " + CONTAINER)
    ok(f"Local model running in Docker ({HOST}:{PORT}, this Mac only).")
    if not has_model():
        pull_model()


def stop():
    """Stop using the model. Only mc's own Docker copy is stopped: an Ollama you run yourself is left alone."""
    removed = False
    if dk.state(CONTAINER) != "missing":
        dk.remove(CONTAINER)
        removed = True
    elif setting("llm") == "docker" and not dk.available():
        warn(f"Docker isn't running, so its copy ({CONTAINER}) couldn't be removed and will start again with Docker. "
             "Run mc llm stop again while Docker is open.")
    save_setting("llm", "off")
    if removed:
        ok("Local model stopped. Its downloaded models stay in the Docker volume.")
    else:
        ok("mc has stopped using the local model.")
        if ready():
            info("Your own Ollama is still running. Quit the Ollama app if you want to free its memory.")


def set_model(name):
    name = check_name(name)
    save_setting("llm_model", name)
    ok(f"mc will use '{name}'.")
    if ready() and not has_model(name):
        info(f"It isn't downloaded yet. Download it with: {'mc llm start' if ours() else 'ollama pull ' + name}")


def status():
    """For `mc llm`, the doctor and mc serv. Never starts or downloads anything."""
    listing = _listing()
    up = listing is not None
    out = {"source": ("docker" if ours() else "host") if up else "none", "ready": up, "running": up,
           "enabled": enabled(), "allowed": allowed(), "model": model(), "models": usable_models(listing or []),
           "notes": bool(setting("mod_notes", True)), "host_installed": bool(host_app())}
    out["model_present"] = up and (_match(out["model"], listing) or {}).get("name") in out["models"]
    return out
