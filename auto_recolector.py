import base64
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash").strip()
GEMINI_URL = "".join([
    "ht", "tps://",
    "generativelanguage.", "googleapis", ".com",
    "/v1beta/models/",
    f"{GEMINI_MODEL}:generateContent?key={GEMINI_API_KEY}",
])

REDDIT_SEARCH_URLS = (
    "".join([
        "ht", "tps://",
        "www.", "reddit", ".com",
        "/r/Warframe/search.json?q=build&restrict_sr=1&sort=new&limit=12",
    ]),
    "".join([
        "ht", "tps://",
        "old.", "reddit", ".com",
        "/r/Warframe/search.json?q=build&restrict_sr=1&sort=new&limit=12",
    ]),
)

WFCD_BASE = "".join([
    "ht", "tps://",
    "cdn.", "jsdelivr", ".net",
    "/npm/@wfcd/items/data/json",
])
WFCD_FILES = (
    "Warframes.json",
    "Primary.json",
    "Secondary.json",
    "Melee.json",
    "Mods.json",
    "Arcanes.json",
)

OUT_BUILDS = Path("builds_comunidad.json")
OUT_SINERGIAS = Path("sinergias_aprendidas.json")
USER_AGENT = "linux:forja-builds-warframe-bot:1.0 (by /u/forjaframe)"

PROMPT_EXTRACCION = """
Eres un analista técnico de Warframe. Extrae la build del post (texto e imagen si hay).
Responde SOLO un JSON válido con estas claves exactas:
{
  "esBuild": true,
  "equipo": "nombre exacto en inglés del arma, Warframe, Archwing o compañero",
  "categoria": "warframe | primaria | secundaria | cuerpo_a_cuerpo | archwing | companero",
  "mods": [{"nombre": "nombre en inglés", "rango": 10}],
  "arcanos": [{"nombre": "nombre en inglés", "rango": 5}],
  "rotacion": ["paso corto 1", "paso corto 2"],
  "numeroMostrado": null,
  "metricaMostrada": "por_disparo | dps_sostenido | desconocido"
}
Si el post NO contiene una build concreta con al menos 2 mods, devuelve {"esBuild": false}.
No inventes mods, arcanos ni cifras.
""".strip()


def http_get_bytes(url: str, timeout: int = 20, max_bytes: int = 6_000_000, reintentos: int = 2) -> bytes:
    req = Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json, text/plain, */*",
        },
    )
    ultimo_error: Exception | None = None
    for intento in range(reintentos + 1):
        try:
            with urlopen(req, timeout=timeout) as resp:
                data = resp.read(max_bytes + 1)
            if len(data) > max_bytes:
                raise ValueError("Respuesta demasiado grande")
            return data
        except (HTTPError, URLError, TimeoutError, OSError) as err:
            ultimo_error = err
            if intento < reintentos:
                time.sleep(2)
    raise URLError(f"No respondió {url}: {ultimo_error}")


def http_get_json(url: str, timeout: int = 20) -> Any:
    return json.loads(http_get_bytes(url, timeout=timeout).decode("utf-8"))


def cargar_json_local(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return default


def cargar_catalogo() -> dict[str, dict[str, Any]]:
    indice: dict[str, dict[str, Any]] = {}
    for archivo in WFCD_FILES:
        try:
            items = http_get_json(f"{WFCD_BASE}/{archivo}")
        except (HTTPError, URLError, ValueError, TimeoutError) as err:
            print(f"Aviso cargando {archivo}: {err}")
            continue
        if not isinstance(items, list):
            continue
        for item in items:
            nombre = str(item.get("name", "")).strip()
            if not nombre:
                continue
            clave = nombre.lower()
            if clave not in indice:
                indice[clave] = item
    return indice


def obtener_posts_reddit() -> list[dict[str, Any]]:
    for url in REDDIT_SEARCH_URLS:
        try:
            data = http_get_json(url, timeout=20)
            hijos = data.get("data", {}).get("children", [])
            if isinstance(hijos, list) and hijos:
                return hijos
        except (HTTPError, URLError, ValueError, TimeoutError) as err:
            print(f"Aviso leyendo Reddit ({url}): {err}")
    return []


def descargar_imagen_base64(url: str) -> dict[str, str] | None:
    limpia = url.strip().lower()
    if not limpia.startswith("https://"):
        return None
    if not any(limpia.endswith(ext) for ext in (".png", ".jpg", ".jpeg", ".webp")):
        return None
    try:
        raw = http_get_bytes(url, timeout=15, max_bytes=3_500_000, reintentos=1)
    except (HTTPError, URLError, ValueError, TimeoutError):
        return None
    mime = "image/png" if limpia.endswith(".png") else "image/webp" if limpia.endswith(".webp") else "image/jpeg"
    return {
        "mime_type": mime,
        "data_base64": base64.b64encode(raw).decode("ascii"),
    }


def extraer_con_gemini(texto: str, imagen: dict[str, str] | None) -> dict[str, Any]:
    parts: list[dict[str, Any]] = [
        {"text": f"{PROMPT_EXTRACCION}\n\nPost:\n{texto[:4000]}"}
    ]
    if imagen:
        parts.append(
            {
                "inline_data": {
                    "mime_type": imagen["mime_type"],
                    "data": imagen["data_base64"],
                }
            }
        )

    body = json.dumps(
        {
            "contents": [{"parts": parts}],
            "generationConfig": {
                "temperature": 0.1,
                "responseMimeType": "application/json",
            },
        }
    ).encode("utf-8")

    req = Request(
        GEMINI_URL,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urlopen(req, timeout=45) as resp:
        raw = json.loads(resp.read().decode("utf-8"))
    contenido = raw["candidates"][0]["content"]["parts"][0]["text"]
    return json.loads(contenido)


def estimar_metricas_arma(item: dict[str, Any], mods_ok: list[dict[str, Any]]) -> dict[str, float] | None:
    total = float(item.get("totalDamage") or 0)
    if total <= 0:
        return None

    cc = float(item.get("criticalChance") or 0)
    cm = float(item.get("criticalMultiplier") or 1.5)
    cadencia = float(item.get("fireRate") or 1.0)
    cargador = float(item.get("magazineSize") or 0)
    recarga = float(item.get("reloadTime") or 0)
    multishot = float(item.get("multishot") or 1.0)

    bonus_dano = 0.0
    bonus_multi = 0.0
    bonus_cc = 0.0
    bonus_cm = 0.0
    bonus_cad = 0.0
    bonus_elem = 0.0

    for mod in mods_ok:
        n = mod["nombre"].lower()
        if "serration" in n or "hornet strike" in n or "pressure point" in n or "point blank" in n:
            bonus_dano += 1.65
        elif "galvanized chamber" in n or "split chamber" in n or "barrel diffusion" in n:
            bonus_multi += 0.9
        elif "critical delay" in n or "point strike" in n or "pistol gambit" in n:
            bonus_cc += 1.5
        elif "blood rush" in n:
            bonus_cc += 2.2
        elif "vital sense" in n or "organ shatter" in n or "target cracker" in n:
            bonus_cm += 1.2
        elif "shred" in n or "speed trigger" in n or "berserker" in n:
            bonus_cad += 0.55
        elif any(k in n for k in ("malignant", "rime", "stormbringer", "infected", "virulent", "vicious")):
            bonus_elem += 0.6

    cc_final = cc * (1.0 + bonus_cc)
    cm_final = cm * (1.0 + bonus_cm)
    prom_crit = 1.0 + cc_final * max(0.0, cm_final - 1.0)
    por_disparo = total * (1.0 + bonus_dano) * (1.0 + bonus_elem) * (multishot + bonus_multi) * prom_crit
    cad_final = max(0.1, cadencia * (1.0 + bonus_cad))
    rafaga = por_disparo * cad_final
    if cargador > 0 and recarga > 0:
        tiempo_ciclo = (cargador / cad_final) + recarga
        sostenido = (por_disparo * cargador) / tiempo_ciclo
    else:
        sostenido = rafaga

    return {
        "por_disparo": round(por_disparo, 1),
        "dps_sostenido": round(sostenido, 1),
        "prob_critica": round(cc_final * 100.0, 1),
        "mult_critico": round(cm_final, 2),
    }


def evaluar_verificacion(
    extraida: dict[str, Any],
    calculo: dict[str, float] | None,
) -> tuple[str, float | None]:
    mostrado = extraida.get("numeroMostrado")
    metrica = extraida.get("metricaMostrada")
    if not isinstance(mostrado, (int, float)) or mostrado <= 0 or not calculo:
        return "Parcial / revisar buffs", None
    clave = "dps_sostenido" if metrica == "dps_sostenido" else "por_disparo"
    interno = calculo.get(clave, 0.0)
    if interno <= 0:
        return "Parcial / revisar buffs", None
    desvio = abs(interno - float(mostrado)) / float(mostrado) * 100.0
    estado = "Verificada" if desvio <= 15.0 else "Parcial / revisar buffs"
    return estado, round(desvio, 1)


def actualizar_sinergias(sinergias: dict[str, Any], build: dict[str, Any]) -> None:
    categoria = build.get("categoria", "general")
    bucket = sinergias.setdefault("porCategoria", {}).setdefault(
        categoria, {"mods": {}, "arcanos": {}, "pares": {}}
    )
    peso = 2 if build.get("estado") == "Verificada" else 1
    nombres_mods = sorted({m["nombre"] for m in build.get("mods", [])})
    for m in nombres_mods:
        bucket["mods"][m] = bucket["mods"].get(m, 0) + peso
    for a in build.get("arcanos", []):
        nombre_a = a["nombre"]
        bucket["arcanos"][nombre_a] = bucket["arcanos"].get(nombre_a, 0) + peso
    for i in range(len(nombres_mods)):
        for j in range(i + 1, len(nombres_mods)):
            par = f"{nombres_mods[i]} + {nombres_mods[j]}"
            bucket["pares"][par] = bucket["pares"].get(par, 0) + peso


def main() -> None:
    if not GEMINI_API_KEY:
        raise SystemExit("Falta GEMINI_API_KEY en el entorno.")

    estado_builds = cargar_json_local(
        OUT_BUILDS,
        {"actualizado": None, "builds": []},
    )
    sinergias = cargar_json_local(
        OUT_SINERGIAS,
        {"actualizado": None, "porCategoria": {}},
    )

    urls_vistas = {
        b.get("fuente", {}).get("url")
        for b in estado_builds.get("builds", [])
        if isinstance(b, dict)
    }

    catalogo = cargar_catalogo()
    hijos = obtener_posts_reddit()
    agregadas = 0

    for child in hijos:
        post = child.get("data", {})
        permalink = post.get("permalink", "")
        url_post = f"https://www.reddit.com{permalink}" if permalink else ""
        if not url_post or url_post in urls_vistas:
            continue

        texto = f"{post.get('title', '')}\n{post.get('selftext', '')}".strip()
        imagen = descargar_imagen_base64(str(post.get("url_overridden_by_dest", "")))
        if len(texto) < 25 and not imagen:
            continue

        try:
            extraida = extraer_con_gemini(texto, imagen)
        except (HTTPError, URLError, KeyError, ValueError, TimeoutError):
            continue

        if not isinstance(extraida, dict) or not extraida.get("esBuild"):
            continue

        equipo_nombre = str(extraida.get("equipo") or "").strip()
        item_cat = catalogo.get(equipo_nombre.lower())
        if not item_cat:
            continue

        mods_ok = []
        for m in extraida.get("mods") or []:
            if not isinstance(m, dict):
                continue
            ref = catalogo.get(str(m.get("nombre", "")).strip().lower())
            if ref:
                mods_ok.append(
                    {
                        "nombre": ref["name"],
                        "rango": int(m.get("rango") or 0),
                    }
                )
        if len(mods_ok) < 2:
            continue

        arcanos_ok = []
        for a in extraida.get("arcanos") or []:
            if not isinstance(a, dict):
                continue
            ref = catalogo.get(str(a.get("nombre", "")).strip().lower())
            if ref:
                arcanos_ok.append(
                    {
                        "nombre": ref["name"],
                        "rango": int(a.get("rango") or 0),
                    }
                )

        calculo = estimar_metricas_arma(item_cat, mods_ok)
        estado, desvio = evaluar_verificacion(extraida, calculo)
        ahora = datetime.now(timezone.utc).isoformat()

        registro = {
            "id": f"reddit-{post.get('id', agregadas)}",
            "equipo": item_cat["name"],
            "categoria": str(extraida.get("categoria") or "primaria"),
            "origen": "comunidad",
            "estado": estado,
            "desvioPorcentaje": desvio,
            "calculo": calculo,
            "mods": mods_ok,
            "arcanos": arcanos_ok,
            "rotacion": [str(s) for s in (extraida.get("rotacion") or [])[:5]],
            "fuente": {
                "red": "Reddit",
                "autor": str(post.get("author") or ""),
                "url": url_post,
                "fecha": ahora,
            },
        }
        estado_builds["builds"].insert(0, registro)
        actualizar_sinergias(sinergias, registro)
        urls_vistas.add(url_post)
        agregadas += 1

    ahora_iso = datetime.now(timezone.utc).isoformat()
    estado_builds["builds"] = estado_builds["builds"][:200]
    estado_builds["actualizado"] = ahora_iso
    sinergias["actualizado"] = ahora_iso

    OUT_BUILDS.write_text(
        json.dumps(estado_builds, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    OUT_SINERGIAS.write_text(
        json.dumps(sinergias, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"Listo: {agregadas} builds nuevas | Total guardadas: {len(estado_builds['builds'])}")


if __name__ == "__main__":
    main()
