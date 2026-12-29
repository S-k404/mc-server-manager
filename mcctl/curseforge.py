"""CurseForge API integration for mcctl.

Allows searching, resolving and downloading mods from CurseForge (https://api.curseforge.com/v1)
using a user-provided API key stored in .mc-settings.json or the CURSEFORGE_API_KEY environment variable.
Never broadcasts or prints secrets.
"""
import os
import urllib.error
import urllib.parse
from pathlib import Path

from . import core, loaders, platform

BASE_URL = "https://api.curseforge.com/v1"
GAME_ID = 432           # Minecraft
CLASS_MODS = 6          # Mods
CLASS_PLUGINS = 5       # Bukkit plugins


# ---------- API Key Security & Configuration ----------

def get_api_key() -> str | None:
    """Retrieve CurseForge API key from environment or .mc-settings.json."""
    key = os.environ.get("CURSEFORGE_API_KEY") or core.setting("curseforge_key")
    if key and isinstance(key, str):
        key = key.strip()
        return key if key else None
    return None


def set_api_key(key: str | None) -> None:
    """Save or remove CurseForge API key; the settings file that holds it is closed to other users."""
    if not key or str(key).strip().lower() in ("none", "off", "clear"):
        core.save_setting("curseforge_key", None)
    else:
        core.save_setting("curseforge_key", str(key).strip())      # save_setting keeps a file holding it owner-only


def mask_key(key: str | None = None) -> str:
    """Return a masked representation of the API key for safe display."""
    k = key if key is not None else get_api_key()
    if not k:
        return "not set"
    if len(k) <= 8:
        return "****"
    return f"{k[:4]}...{k[-4:]}"


def is_configured() -> bool:
    """True if a valid CurseForge API key is present."""
    return bool(get_api_key())


# ---------- Loader Mappings ----------

def loader_type_for(loader_name: str) -> int:
    """CurseForge modLoaderType enum (1=Forge, 4=Fabric, 5=Quilt, 6=NeoForge, 0=Any)."""
    ldr = loaders.get(loader_name)
    types = getattr(ldr, "curseforge_types", ())
    return types[0] if types else 0


# ---------- Murmur2 Jar Fingerprinting ----------

def murmur2(data: bytes, seed: int = 1) -> int:
    """MurmurHash2 32-bit (unsigned) algorithm used by CurseForge."""
    m = 0x5BD1E995
    r = 24
    length = len(data)
    h = (seed ^ length) & 0xFFFFFFFF

    i = 0
    while length >= 4:
        k = (data[i] | (data[i + 1] << 8) | (data[i + 2] << 16) | (data[i + 3] << 24)) & 0xFFFFFFFF
        k = (k * m) & 0xFFFFFFFF
        k ^= (k >> r)
        k = (k * m) & 0xFFFFFFFF

        h = (h * m) & 0xFFFFFFFF
        h ^= k

        i += 4
        length -= 4

    if length == 3:
        h ^= (data[i + 2] << 16)
        h ^= (data[i + 1] << 8)
        h ^= data[i]
        h = (h * m) & 0xFFFFFFFF
    elif length == 2:
        h ^= (data[i + 1] << 8)
        h ^= data[i]
        h = (h * m) & 0xFFFFFFFF
    elif length == 1:
        h ^= data[i]
        h = (h * m) & 0xFFFFFFFF

    h ^= (h >> 13)
    h = (h * m) & 0xFFFFFFFF
    h ^= (h >> 15)
    return h & 0xFFFFFFFF


def curseforge_fingerprint(data: bytes) -> int:
    """Compute CurseForge jar fingerprint (Murmur2 after stripping whitespace bytes 9, 10, 13, 32)."""
    cleaned = bytes(b for b in data if b not in (9, 10, 13, 32))
    return murmur2(cleaned, 1)


def fingerprint_jar(path: Path) -> int:
    """Compute the CurseForge fingerprint for a .jar file on disk."""
    return curseforge_fingerprint(Path(path).read_bytes())


# ---------- API Calls ----------

def cf_http(endpoint: str, params: dict | None = None, data: dict | None = None):
    """Make an authenticated request to CurseForge API v1."""
    key = get_api_key()
    if not key:
        core.die("CurseForge API key not configured. Set it with: mc config curseforge-key <KEY>\n"
                 "Or get a free key from https://console.curseforge.com/")
    headers = {"x-api-key": key, "Accept": "application/json"}
    url = f"{BASE_URL}{endpoint}"
    if params:
        clean_params = {k: v for k, v in params.items() if v is not None}
        if clean_params:
            url = f"{url}?{urllib.parse.urlencode(clean_params)}"
    try:
        return core.http(url, data=data, headers=headers)
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            core.die("CurseForge rejected the API key (HTTP 401/403). Check or update your key with: mc config curseforge-key <KEY>")
        raise


def search(query: str, mc_version: str | None = None, loader: str | None = None, limit: int = 15, class_id: int = CLASS_MODS):
    """Search mods on CurseForge."""
    params = {
        "gameId": GAME_ID,
        "searchFilter": query,
        "pageSize": limit,
        "sortField": 2,     # Popularity
        "sortOrder": "desc",
        "classId": class_id,
    }
    if mc_version:
        params["gameVersion"] = mc_version
    if loader:
        l_type = loader_type_for(loader)
        if l_type:
            params["modLoaderType"] = l_type
    res = cf_http("/mods/search", params=params)
    return (res or {}).get("data", [])


def get_mod(slug_or_id):
    """Fetch mod info by ID or slug."""
    val = str(slug_or_id).strip()
    if val.isdigit():
        res = cf_http(f"/mods/{val}")
        return (res or {}).get("data")

    # Look up by exact slug
    res = cf_http("/mods/search", params={"gameId": GAME_ID, "slug": val})
    data = (res or {}).get("data", [])
    if data:
        return data[0]

    # Fallback to search query
    res = cf_http("/mods/search", params={"gameId": GAME_ID, "searchFilter": val, "pageSize": 10})
    for item in (res or {}).get("data", []):
        if item.get("slug") == val or item.get("name", "").lower() == val.lower():
            return item
    return None


def get_files(mod_id: int | str, mc_version: str | None = None, loader: str | None = None, page_size: int = 50):
    """Fetch files for a mod matching Minecraft version and loader."""
    ldr = loaders.get(loader) if loader else None
    types_to_try = list(getattr(ldr, "curseforge_types", ())) if ldr else [0]
    if not types_to_try:
        types_to_try = [0]

    for l_type in types_to_try:
        params = {"gameId": GAME_ID, "pageSize": page_size}
        if mc_version:
            params["gameVersion"] = mc_version
        if l_type:
            params["modLoaderType"] = l_type
        res = cf_http(f"/mods/{mod_id}/files", params=params)
        files = (res or {}).get("data", [])
        if files:
            return files
    return []


def latest_compatible_file(mod_id: int | str, mc_version: str, loader: str):
    """Find the newest compatible file for this Minecraft version and loader."""
    files = get_files(mod_id, mc_version=mc_version, loader=loader)
    if not files:
        return None

    def sort_key(f):
        rel = f.get("releaseType", 3)  # 1=Release, 2=Beta, 3=Alpha
        rel_priority = 0 if rel == 1 else (1 if rel == 2 else 2)
        return (rel_priority, -int(f.get("id", 0)))

    return sorted(files, key=sort_key)[0]


def file_sha1(file_obj: dict) -> str | None:
    """Extract SHA1 hash from a CurseForge file object."""
    for h in file_obj.get("hashes", []):
        if h.get("algo") == 1:
            return h.get("value")
    return None


def file_required_dependencies(file_obj: dict) -> list[int]:
    """Extract required dependency mod IDs (relationType == 3)."""
    return [d.get("modId") for d in file_obj.get("dependencies", []) if d.get("relationType") == 3 and d.get("modId")]


def download_file(file_obj: dict, dest_dir: Path | str, slug: str | None = None) -> tuple[str, Path]:
    """Download a CurseForge mod file into dest_dir, verifying SHA1.
    
    If the author forbade third-party automated downloads (downloadUrl is null),
    checks ~/Downloads/fileName or provides instructions with the browser link.
    """
    dest_dir = Path(dest_dir)
    filename = core.safe_filename(file_obj["fileName"], "CurseForge mod file name")
    dest = dest_dir / filename
    sha1 = file_sha1(file_obj)
    url = file_obj.get("downloadUrl")

    if url:
        core.download(url, dest, sha1_expected=sha1)
        return filename, dest

    # downloadUrl is null: author blocked automated 3rd-party distribution
    downloads_dir = Path.home() / "Downloads"
    local_candidate = downloads_dir / filename
    if local_candidate.is_file():
        core.ok(f"Found {filename} in ~/Downloads; copying into place.")
        platform.clone_file(local_candidate, dest)
        return filename, dest

    mod_ident = slug or file_obj.get("modId")
    page_url = f"https://www.curseforge.com/minecraft/mc-mods/{mod_ident}/files/{file_obj.get('id')}"
    core.warn(f"'{filename}': Author disabled automated third-party downloads.")
    core.info(f"Download it manually: {page_url}")
    core.info(f"Save to ~/Downloads, then run: mc mods add-jar ~/Downloads/{filename}")
    raise core.Fail(f"{filename}: author disabled automated downloads. Download from {page_url}")


def lookup_fingerprints(fingerprints: list[int]) -> dict:
    """Post fingerprints to /v1/fingerprints/432 to identify mods."""
    if not fingerprints or not is_configured():
        return {}
    res = cf_http("/fingerprints/432", data={"fingerprints": fingerprints})
    matches = ((res or {}).get("data") or {}).get("exactMatches", [])
    result = {}
    for m in matches:
        file_info = m.get("file", {})
        fp = file_info.get("packageFingerprint")
        if fp:
            result[fp] = m
    return result
