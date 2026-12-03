"""
Actualiza setlists.json todos los días (lo corre GitHub Actions).

1. Quita los conciertos que ya pasaron.
2. Si hay clave de Ticketmaster (secreto TICKETMASTER_KEY), agrega los
   conciertos nuevos de CDMX y Querétaro de los próximos 12 meses.
   Los que vienen de Ticketmaster llevan "fuente": "ticketmaster" y se
   vuelven a descargar en cada corrida (así desaparecen los cancelados).
   Los que se agregaron a mano nunca se borran, salvo cuando ya pasaron.
3. Si hay clave de YouTube (secreto YOUTUBE_KEY), busca un clip en vivo de
   cada artista nuevo y lo guarda en "videos" (la app lo muestra 15 s en bucle).
4. Si algo cambió, pone la fecha de hoy en "actualizado".

Solo usa la biblioteca estándar de Python.
"""
import json
import os
import sys
import time
import unicodedata
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

ARCHIVO = os.environ.get("CARTELERA", "setlists.json")
CLAVE = os.environ.get("TICKETMASTER_KEY", "").strip()
CLAVE_YT = os.environ.get("YOUTUBE_KEY", "").strip()
MAX_BUSQUEDAS_YT = 40  # cada búsqueda gasta 100 de las 10,000 unidades diarias gratis
MX = timezone(timedelta(hours=-6))  # hora del centro de México
HOY = datetime.now(MX).date()

CIUDADES = [
    ("Ciudad de México", "19.4326,-99.1332", 40),
    ("Querétaro", "20.5888,-100.3899", 35),
]
# Cosas que Ticketmaster vende pero no son conciertos
DESCARTAR = ("estacionamiento", "parking", "paquete", "package", "upgrade", "acceso anticipado",
             "meet & greet", "meet and greet", "locker", "transporte", "shuttle")


def normal(t):
    """minúsculas y sin acentos, para comparar nombres"""
    t = unicodedata.normalize("NFD", t or "").encode("ascii", "ignore").decode()
    return " ".join(t.lower().replace("–", " ").replace("-", " ").split())


def fin(e):
    return e.get("fechaFin") or e["fecha"]


def pedir_ticketmaster(ciudad, latlong, radio):
    eventos, pagina = [], 0
    hasta = (HOY + timedelta(days=365)).isoformat()
    while pagina < 5:  # máximo 1000 eventos por ciudad
        q = urllib.parse.urlencode({
            "apikey": CLAVE, "countryCode": "MX", "classificationName": "music",
            "latlong": latlong, "radius": radio, "unit": "km", "size": 200, "page": pagina,
            "sort": "date,asc", "locale": "*",
            "startDateTime": f"{HOY.isoformat()}T00:00:00Z", "endDateTime": f"{hasta}T23:59:59Z",
        })
        with urllib.request.urlopen("https://app.ticketmaster.com/discovery/v2/events.json?" + q, timeout=30) as r:
            datos = json.load(r)
        eventos += datos.get("_embedded", {}).get("events", [])
        total = datos.get("page", {}).get("totalPages", 1)
        pagina += 1
        if pagina >= total:
            break
        time.sleep(0.3)  # Ticketmaster permite 5 consultas por segundo
    return [(ciudad, e) for e in eventos]


def convertir(ciudad, e):
    nombre = (e.get("name") or "").strip()
    fecha = e.get("dates", {}).get("start", {}).get("localDate")
    if not nombre or not fecha or any(p in nombre.lower() for p in DESCARTAR):
        return None
    if e.get("dates", {}).get("status", {}).get("code") in ("cancelled", "canceled"):
        return None
    emb = e.get("_embedded", {})
    lugar = (emb.get("venues") or [{}])[0]
    artistas = [a.get("name") for a in emb.get("attractions", []) if a.get("name")]
    clas = (e.get("classifications") or [{}])[0]
    genero = (clas.get("genre") or {}).get("name") or "Música"
    if genero in ("Undefined", "Other"):
        genero = "Música"
    ev = {
        "nombre": nombre,
        "tipo": "Festival" if "fest" in nombre.lower() or len(artistas) > 3 else "Concierto",
        "artistas": artistas or [nombre],
        "fecha": fecha,
        "ciudad": ciudad,
        "lugar": lugar.get("name") or "Por confirmar",
        "genero": genero,
        "boletera": "Ticketmaster",
        "boletos": e.get("url") or "https://www.ticketmaster.com.mx",
        "fuente": "ticketmaster",
    }
    calle = (lugar.get("address") or {}).get("line1")
    if calle:
        ev["direccion"] = ", ".join(x for x in [calle, (lugar.get("city") or {}).get("name")] if x)
    loc = lugar.get("location") or {}
    try:
        ev["lat"], ev["lon"] = round(float(loc["latitude"]), 5), round(float(loc["longitude"]), 5)
    except (KeyError, TypeError, ValueError):
        pass
    return ev


def agrupar(eventos):
    """Junta las varias fechas de un mismo show (mismo nombre y lugar) en uno solo."""
    grupos = {}
    for ev in sorted(eventos, key=lambda x: x["fecha"]):
        grupos.setdefault((normal(ev["nombre"]), normal(ev["lugar"])), []).append(ev)
    salida = []
    for lista in grupos.values():
        fechas = sorted({x["fecha"] for x in lista})
        ev = dict(lista[0])
        if len(fechas) > 1:
            ev["fechaFin"] = fechas[-1]
            meses = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
                     "septiembre", "octubre", "noviembre", "diciembre"]
            mismo_mes = len({f[:7] for f in fechas}) == 1
            dias = [str(int(f[8:])) + ("" if mismo_mes else " de " + meses[int(f[5:7]) - 1]) for f in fechas]
            texto = ", ".join(dias[:-1]) + " y " + dias[-1]
            if mismo_mes:
                texto += " de " + meses[int(fechas[0][5:7]) - 1]
            ev["notas"] = "Fechas: " + texto + "."
        salida.append(ev)
    return salida


def es_el_mismo(a, b):
    """¿El evento de Ticketmaster `a` es el mismo que el evento a mano `b`?"""
    if a["ciudad"] != b["ciudad"]:
        return False
    if not (a["fecha"] <= fin(b) and b["fecha"] <= fin(a)):  # fechas se cruzan
        return False
    na, nb = normal(a["nombre"]), normal(b["nombre"])
    artistas_b = [normal(x) for x in b.get("artistas", [])] or [nb]
    artistas_a = [normal(x) for x in a.get("artistas", [])] or [na]
    return (any(x and x in na for x in artistas_b) or any(x and x in nb for x in artistas_a)
            or na in nb or nb in na)


def buscar_clip(artista):
    """Primer video en vivo del artista que se pueda incrustar en apps."""
    q = urllib.parse.urlencode({
        "part": "snippet", "type": "video", "videoEmbeddable": "true", "maxResults": 5,
        "q": f"{artista} live", "key": CLAVE_YT, "relevanceLanguage": "es", "safeSearch": "strict",
    })
    with urllib.request.urlopen("https://www.googleapis.com/youtube/v3/search?" + q, timeout=30) as r:
        items = json.load(r).get("items", [])
    nombre = normal(artista)
    for it in items:  # de preferencia uno cuyo título traiga el nombre del artista
        if nombre in normal(it["snippet"].get("title", "")):
            return it["id"]["videoId"]
    return items[0]["id"]["videoId"] if items else None


def llenar_videos(datos):
    videos = datos.setdefault("videos", {})
    ya = {normal(k) for k in videos}
    faltan = []
    for e in datos["proximos"]:
        for a in e.get("artistas", [])[:2]:
            if a and normal(a) not in ya and a not in faltan:
                faltan.append(a)
    nuevos = 0
    for a in faltan[:MAX_BUSQUEDAS_YT]:
        try:
            vid = buscar_clip(a)
        except Exception as err:
            print(f"YouTube falló: {err}", file=sys.stderr)
            break
        if vid:
            videos[a] = {"id": vid, "inicio": 45}  # se salta la intro del video
            nuevos += 1
        time.sleep(0.2)
    return nuevos


def main():
    with open(ARCHIVO, encoding="utf-8") as f:
        datos = json.load(f)
    antes = json.dumps(datos["proximos"], ensure_ascii=False, sort_keys=True)
    hoy = HOY.isoformat()

    # 1) Fuera los que ya pasaron
    proximos = [e for e in datos["proximos"] if fin(e) >= hoy]
    quitados = len(datos["proximos"]) - len(proximos)

    # 2) Ticketmaster
    nuevos = 0
    if CLAVE:
        crudos = []
        for ciudad, latlong, radio in CIUDADES:
            try:
                crudos += pedir_ticketmaster(ciudad, latlong, radio)
            except Exception as err:  # si Ticketmaster falla, se queda lo que ya había
                print(f"Ticketmaster falló para {ciudad}: {err}", file=sys.stderr)
                crudos = None
                break
        if crudos is not None:
            de_tm = agrupar([x for x in (convertir(c, e) for c, e in crudos) if x])
            a_mano = [e for e in proximos if e.get("fuente") != "ticketmaster"]
            for tm in de_tm:
                igual = next((m for m in a_mano if es_el_mismo(tm, m)), None)
                if igual:
                    # Ya estaba a mano: solo se mejora el link de boletos y el mapa
                    if igual.get("boletera") in (None, "Ticketmaster") and "/search?" in (igual.get("boletos") or "https://x/search?"):
                        igual["boletera"], igual["boletos"] = "Ticketmaster", tm["boletos"]
                    if "lat" not in igual and "lat" in tm:
                        igual["lat"], igual["lon"] = tm["lat"], tm["lon"]
                    continue
                a_mano.append(tm)
            nuevos = sum(1 for e in a_mano if e.get("fuente") == "ticketmaster")
            proximos = a_mano
    else:
        print("Sin TICKETMASTER_KEY: solo se quitan los conciertos que ya pasaron.")

    proximos.sort(key=lambda e: (e["fecha"], e["nombre"]))
    datos["proximos"] = proximos

    # 3) Clips de YouTube para los artistas nuevos
    clips = 0
    videos_antes = json.dumps(datos.get("videos", {}), sort_keys=True)
    if CLAVE_YT:
        clips = llenar_videos(datos)
        print(f"Clips de YouTube nuevos: {clips}")

    if (json.dumps(proximos, ensure_ascii=False, sort_keys=True) != antes
            or json.dumps(datos.get("videos", {}), sort_keys=True) != videos_antes):
        datos["actualizado"] = hoy
        with open(ARCHIVO, "w", encoding="utf-8") as f:
            json.dump(datos, f, ensure_ascii=False, indent=1)
            f.write("\n")
        print(f"Cartelera actualizada: {len(proximos)} conciertos ({quitados} pasados quitados, {nuevos} de Ticketmaster).")
    else:
        print("Sin cambios.")


if __name__ == "__main__":
    main()
