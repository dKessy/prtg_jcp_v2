import html
import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlencode

import requests
import urllib3
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware

load_dotenv()

# Vérification du certificat HTTPS de PRTG : chemin d'un fichier .pem/.crt, "true" (certificat public)
# ou vide = pas de vérification (certificat auto-signé, comportement d'origine).
_verify = os.getenv("PRTG_VERIFY", "").strip()
PRTG_VERIFY = True if _verify.lower() in ("1", "true", "oui", "yes") else (_verify or False)
if PRTG_VERIFY is False:
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

PRTG_URL = os.getenv("PRTG_URL", "").rstrip("/")
PRTG_TOKEN = os.getenv("PRTG_TOKEN", "").strip()
SENSORS_FILE = Path(__file__).parent / "sensors.json"
CACHE_SECONDS = 20
IPFIX_SENSOR_ID = int(os.getenv("IPFIX_SENSOR_ID", "18676") or 0)
# ID des classements (subid dans l'URL toplist.htm) : 1 adresses IP, 2 connexions, 3 protocoles
IPFIX_TOPLISTS = {
    1: "Adresses IP les plus actives",
    2: "Connexions les plus utilisées",
    3: "Protocoles les plus utilisés",
}
IPFIX_TOPNUMBER = os.getenv("IPFIX_TOPNUMBER", "live").strip() or "live"
# Sans liste de colonnes, PRTG renvoie group,device,sensor,status (vides pour un classement).
# On demande donc large : les colonnes inconnues reviennent vides et sont retirées.
# L'interface PRTG demande columns=position,value_ : "value_" renvoie tous les champs du classement,
# octets compris (avec "value", PRTG répond « Introuvable » pour les octets).
IPFIX_TOPLIST_COLUMNS = os.getenv("IPFIX_TOPLIST_COLUMNS", "").strip() or "position,value_"
# durée de cache par plage : l'historique long bouge peu
IPFIX_CACHE_SECONDS = {"10h": 60, "2j": 300, "30j": 900}
# plage -> (durée, moyenne en secondes)
IPFIX_RANGES = {"10h": (timedelta(hours=10), 300), "2j": (timedelta(days=2), 3600), "30j": (timedelta(days=30), 21600)}

app = FastAPI()
app.add_middleware(GZipMiddleware, minimum_size=1000)  # l'historique 30 j pèse lourd non compressé
app.add_middleware(
    CORSMiddleware,
    # En production le site et l'API sont servis par nginx sur la même adresse : CORS ne sert pas.
    # CORS_ORIGINS permet d'ajouter d'autres origines (séparées par des virgules) si besoin.
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"]
    + [o.strip() for o in os.getenv("CORS_ORIGINS", "").split(",") if o.strip()],
    allow_methods=["GET"],
    allow_headers=["*"],
)

_cache = {"ts": 0.0, "data": None}
_dashboard_lock = threading.Lock()
_pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix="prtg")
_local = threading.local()
_prtg_lock = threading.Lock()


def _session() -> requests.Session:
    """Une session par thread : la connexion HTTPS vers PRTG est réutilisée (pas de nouvelle poignée TLS à chaque appel)."""
    if not hasattr(_local, "s"):
        _local.s = requests.Session()
    return _local.s


def prtg_raw(path: str, params: dict):
    """Appelle l'API PRTG avec le token. Le token ne sort jamais du backend."""
    if not PRTG_URL or not PRTG_TOKEN:
        raise HTTPException(status_code=500, detail="PRTG_URL ou PRTG_TOKEN manquant dans .env")

    # safe="=," : on garde les "=" du token et les virgules des colonnes tels quels
    qs = urlencode({**params, "apitoken": PRTG_TOKEN}, safe="=,", doseq=True)
    try:
        # une seule requête PRTG à la fois : en parallèle, PRTG refuse au hasard (HTTP 400 « pas de droits »)
        with _prtg_lock:
            r = _session().get(f"{PRTG_URL}{path}?{qs}", verify=PRTG_VERIFY, timeout=10)
    except requests.RequestException as e:
        print(f"[PRTG] {type(e).__name__}")  # pas de message complet : il contiendrait l'URL
        raise HTTPException(status_code=502, detail="PRTG injoignable")

    print(f"[PRTG] {path} -> HTTP {r.status_code}")
    if not r.ok:
        raise HTTPException(status_code=502, detail=f"PRTG a refusé l'accès (HTTP {r.status_code})")
    return r


def prtg_get(path: str, params: dict):
    return prtg_raw(path, params).json()


def load_sensors():
    """Relit sensors.json à chaque appel : pas besoin de relancer le serveur après une modification."""
    try:
        sensors = json.loads(SENSORS_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise HTTPException(status_code=500, detail="sensors.json introuvable dans le dossier backend")
    except json.JSONDecodeError as e:
        raise HTTPException(status_code=500, detail=f"sensors.json invalide (ligne {e.lineno})")
    if not isinstance(sensors, list):
        raise HTTPException(status_code=500, detail="sensors.json doit contenir une liste")
    return sensors


@app.get("/")
@app.get("/api/health")
def root():
    """Vérification rapide que le backend tourne (utilisée après l'installation)."""
    return {"status": "ok"}


@app.get("/api/prtg/sensors")
def list_sensors():
    """Liste brute des capteurs, pratique pour retrouver un ID."""
    data = prtg_get("/api/table.json", {
        "content": "sensors",
        "output": "json",
        "columns": "objid,device,sensor,status,lastvalue",
        "count": 2000,
    })
    return data.get("sensors", [])


@app.get("/api/prtg/search")
def search_sensors(q: str):
    """Ex : /api/prtg/search?q=cpu  (cherche dans le nom du capteur et de l'appareil)."""
    q = q.lower()
    return [
        s for s in list_sensors()
        if q in s.get("sensor", "").lower() or q in s.get("device", "").lower()
    ]


@app.get("/api/prtg/channels/{sensor_id}")
def get_channels(sensor_id: int):
    """Canaux d'un capteur, pour voir leurs noms exacts."""
    data = prtg_get("/api/table.json", {
        "content": "channels",
        "output": "json",
        "id": sensor_id,
        "columns": "name,lastvalue,lastvalue_raw",
    })
    return data.get("channels", [])


@app.get("/api/prtg/dashboard")
def dashboard():
    """Renvoie les capteurs listés dans sensors.json, prêts à afficher."""
    if _cache["data"] is not None and time.time() - _cache["ts"] < CACHE_SECONDS:
        return _cache["data"]
    # un seul calcul à la fois : deux onglets ouverts n'interrogent pas PRTG deux fois
    with _dashboard_lock:
        if _cache["data"] is not None and time.time() - _cache["ts"] < CACHE_SECONDS:
            return _cache["data"]
        resultat = _build_dashboard()
        _cache.update(ts=time.time(), data=resultat)
        return resultat


def _sensor_channels(sensor_id: int):
    ch = prtg_get("/api/table.json", {
        "content": "channels",
        "output": "json",
        "id": sensor_id,
        "columns": "name,lastvalue",
    })
    return [
        {"name": c.get("name"), "value": c.get("lastvalue")}
        for c in ch.get("channels", [])
        if c.get("name") != "Downtime"  # canal technique ajouté par PRTG
    ]


def _build_dashboard():
    config = load_sensors()
    ids = sorted({c["id"] for c in config if isinstance(c.get("id"), int)})
    # uniquement les capteurs de sensors.json (au lieu des 2000 premiers du serveur)
    data = prtg_get("/api/table.json", {
        "content": "sensors",
        "output": "json",
        "columns": "objid,device,sensor,status,status_raw,lastvalue,message",
        "count": max(len(ids), 1),
        "filter_objid": ids,
    })
    par_id = {int(s["objid"]): s for s in data.get("sensors", []) if int(s.get("objid") or 0) in ids}
    if ids and not par_id:
        # filtre non pris en charge par cette version de PRTG : on revient à la liste complète
        data = prtg_get("/api/table.json", {
            "content": "sensors",
            "output": "json",
            "columns": "objid,device,sensor,status,status_raw,lastvalue,message",
            "count": 2000,
        })
        par_id = {int(s["objid"]): s for s in data.get("sensors", [])}

    # canaux de tous les capteurs concernés, en parallèle
    with_channels = {c["id"] for c in config if c.get("channels") and c.get("id") in par_id}
    futures = {sid: _pool.submit(_sensor_channels, sid) for sid in with_channels}

    resultat = []
    for cfg in config:
        base = {
            "key": cfg.get("key"),
            "label": cfg.get("label"),
            "group": cfg.get("group"),
            "wide": bool(cfg.get("wide")),
        }
        s = par_id.get(cfg.get("id"))
        if not s:
            resultat.append({**base, "found": False})
            continue
        item = {
            **base,
            "found": True,
            "device": s.get("device"),
            "status": s.get("status"),
            "status_raw": int(s.get("status_raw") or 0),
            "value": s.get("lastvalue"),
            "message": s.get("message"),
        }
        if cfg["id"] in futures:
            item["channels"] = futures[cfg["id"]].result()
        resultat.append(item)
    return resultat

# ---------------------------------------------------------------- IPFIX

_ipfix_cache = {}
_ipfix_locks = {r: threading.Lock() for r in IPFIX_RANGES}


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _part(fn):
    """Exécute un morceau de la réponse IPFIX : une erreur n'empêche pas le reste de s'afficher."""
    try:
        return fn(), None
    except HTTPException as e:
        return None, e.detail
    except Exception as e:  # format inattendu
        print(f"[IPFIX] {type(e).__name__}: {e}")
        return None, f"réponse PRTG inattendue ({type(e).__name__})"


def _ipfix_sensor():
    data = prtg_get("/api/table.json", {
        "content": "sensors",
        "output": "json",
        "filter_objid": IPFIX_SENSOR_ID,
        "columns": "objid,device,sensor,status,status_raw,lastvalue,message,lastcheck,lastup,interval,type",
    })
    rows = data.get("sensors", [])
    if not rows:
        raise HTTPException(status_code=404, detail=f"capteur {IPFIX_SENSOR_ID} introuvable")
    s = rows[0]
    s["status_raw"] = int(s.get("status_raw") or 0)
    return s


def _ipfix_channels():
    data = prtg_get("/api/table.json", {
        "content": "channels",
        "output": "json",
        "id": IPFIX_SENSOR_ID,
        "columns": "objid,name,lastvalue,lastvalue_raw",
    })
    return [
        {"id": c.get("objid"), "name": c.get("name"), "value": c.get("lastvalue"), "raw": _num(c.get("lastvalue_raw"))}
        for c in data.get("channels", [])
        if c.get("name") not in ("Downtime", "Temps mort")
    ]


def _ipfix_history(rng: str):
    span, avg = IPFIX_RANGES[rng]
    end = datetime.now()
    fmt = "%Y-%m-%d-%H-%M-%S"
    data = prtg_get("/api/historicdata.json", {
        "id": IPFIX_SENSOR_ID,
        "avg": avg,
        "sdate": (end - span).strftime(fmt),
        "edate": end.strftime(fmt),
        "usecaption": 1,
    })
    points = []
    for row in data.get("histdata", []):
        # créneau sans aucune mesure (en cours ou trou de collecte) : on l'ignore
        if _num(row.get("coverage_raw")) == 0:
            continue
        values = {
            k: _num(v) for k, v in row.items()
            if k not in ("datetime", "datetime_raw", "coverage", "coverage_raw") and _num(v) is not None
        }
        points.append({"t": row.get("datetime"), "t_raw": _num(row.get("datetime_raw")), "values": values})
    return {"range": rng, "avg": avg, "points": points}


_TAG = re.compile(r"<[^>]*>")
_SPACES = re.compile(r"[ \t\r\n]+")  # l'espace insécable des milliers ("7 297 Ko") est conservée


def _ipfix_toplist(subid: int, columns: str = "", with_xml: bool = False):
    """Les classements ne sont disponibles qu'en XML : on renvoie chaque <item> sous forme de dictionnaire."""
    r = prtg_raw("/api/table.xml", {
        "content": "topdata",
        "id": IPFIX_SENSOR_ID,
        "subid": subid,
        "topnumber": IPFIX_TOPNUMBER,
        "count": 50,
        "columns": columns or IPFIX_TOPLIST_COLUMNS,
    })
    root = ET.fromstring(r.content)
    rows = []
    for item in root.iter("item"):
        row = {}
        for child in item:
            # PRTG met du HTML dans les valeurs affichées ("37 <span>Mo</span>") : on garde le texte seul
            text = _SPACES.sub(" ", html.unescape(_TAG.sub("", child.text or ""))).strip()
            # PRTG répète <value channel="IP de l'expéditeur" channelid="5">…</value> : une colonne par attribut channel
            ch = child.get("channel")
            if ch is not None:
                if ch == "Introuvable" or ch.lower() == "not found":
                    continue
                key = f"{ch}_raw" if child.tag.endswith("_raw") else ch
                if key.endswith("_raw") and text and not text.isdigit():
                    text = ""  # valeur brute invalide (ligne « Autre »)
                row[key] = text
            elif text or child.tag not in row:
                row[child.tag] = text
        if row:
            rows.append(row)
    # on retire les colonnes vides partout (colonnes inconnues de PRTG)
    filled = [k for k in (rows[0].keys() if rows else []) if any(r.get(k) for r in rows)]
    rows = [{k: r.get(k, "") for k in filled} for r in rows]
    out = {"subid": subid, "title": IPFIX_TOPLISTS.get(subid, f"Classement {subid}"), "rows": rows}
    if with_xml:
        out["xml"] = r.content.decode("utf-8", "replace")[:4000]
    return out


@app.get("/api/prtg/ipfix")
def ipfix(range: str = "10h"):
    """Capteur IPFIX : infos, canaux, historique et les trois classements (Top lists)."""
    if not IPFIX_SENSOR_ID:
        raise HTTPException(status_code=500, detail="IPFIX_SENSOR_ID manquant dans .env")
    if range not in IPFIX_RANGES:
        raise HTTPException(status_code=400, detail=f"range doit valoir {', '.join(IPFIX_RANGES)}")

    ttl = IPFIX_CACHE_SECONDS[range]
    cached = _ipfix_cache.get(range)
    if cached and time.time() - cached[0] < ttl:
        return cached[1]

    with _ipfix_locks[range]:
        cached = _ipfix_cache.get(range)
        if cached and time.time() - cached[0] < ttl:
            return cached[1]

        # Appels PRTG l'un après l'autre : en parallèle, PRTG refuse au hasard certains classements
        # (« pas de droits », HTTP 400) et renvoie une liste de capteurs vide.
        errors = {}
        sensor, errors["sensor"] = _part(_ipfix_sensor)
        channels, errors["channels"] = _part(_ipfix_channels)
        history, errors["history"] = _part(lambda: _ipfix_history(range))
        toplists = []
        for subid in IPFIX_TOPLISTS:
            top, err = _part(lambda subid=subid: _ipfix_toplist(subid))
            toplists.append(top or {"subid": subid, "title": IPFIX_TOPLISTS[subid], "rows": [], "error": err})

        result = {
            "id": IPFIX_SENSOR_ID,
            "sensor": sensor,
            "channels": channels or [],
            "history": history or {"range": range, "points": []},
            "toplists": toplists,
            "errors": {k: v for k, v in errors.items() if v},
        }
        if not result["errors"] and all(not t.get("error") for t in toplists):
            _ipfix_cache[range] = (time.time(), result)
        return result


@app.get("/api/prtg/ipfix/rawjson/{subid}")
def ipfix_rawjson(subid: int):
    """Diagnostic : toplist.json, la source des graphiques de classement dans l'interface PRTG."""
    r = prtg_raw("/toplist.json", {"id": IPFIX_SENSOR_ID, "subid": subid, "topnumber": IPFIX_TOPNUMBER})
    try:
        return r.json()
    except ValueError:
        return {"text": r.content.decode("utf-8", "replace")[:4000]}


@app.get("/api/prtg/ipfix/raw/{subid}")
def ipfix_raw(subid: int, columns: str = ""):
    """Diagnostic : contenu brut d'un classement (colonnes remplies + début du XML).
    Ex. : /api/prtg/ipfix/raw/3?columns=channel,bytes,bytes_raw pour tester des noms de colonnes."""
    return _ipfix_toplist(subid, columns, with_xml=True)
