# veille_cmp.py — toutes les montres des prochaines ventes du Crédit Municipal de Paris (v2)
import json, os, re, smtplib, time, random, unicodedata, html as htmlmod
from datetime import date, datetime, timezone
from email.message import EmailMessage
from pathlib import Path
from curl_cffi import requests

DIAGNOSTIC = True   # True = détaille la lecture d'un lot dans le journal (remettre False ensuite)

BASE = "https://www.creditmunicipal.fr/ventes-aux-encheres/catalogue-des-ventes/"
EMAIL = os.environ["EMAIL"]
MDP = os.environ["EMAIL_MDP_APPLI"]
FICHIER = Path("cmp_deja_vus.json")
PASSAGE = Path("cmp_dernier_passage.txt")   # date et heure (UTC) du dernier passage réussi
cache = json.loads(FICHIER.read_text()) if FICHIER.exists() else {}

# Lots dont l'adresse commence ainsi = bijoux ou autres objets, inutile de les ouvrir
PAS_MONTRE = ("bague", "collier", "bracelet", "boucle", "pendentif", "broche", "alliance",
              "chaine", "lot-dor", "lot-d-or", "nul", "parure", "demi-parure", "medaille",
              "piece", "epingle", "gourmette", "solitaire", "sautoir", "clip", "chevaliere",
              "croix", "diamant", "perle", "lingot", "jonc", "boutons", "stylo", "briquet")

# Accessoires de montre (pas des montres) reconnus dans l'adresse du lot
ACCESSOIRES = ("chaine-de-montre", "chaine-montre", "bracelet-de-montre", "chatelaine")
TYPES_VENTE = ("LOTS D'OR", "BIJOUX", "HORLOGERIE", "JOAILLERIE", "ART DE LA TABLE",
               "VENTE D'EXCEPTION", "MONTRES", "OBJETS D'ART", "TABLEAUX", "VINS", "MODE")

JOURS = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]
MOIS = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août",
        "septembre", "octobre", "novembre", "décembre"]

def norm(t):
    return unicodedata.normalize("NFKD", str(t)).encode("ascii", "ignore").decode().lower()

def charger(url):
    rep = requests.get(url, impersonate="chrome", timeout=30)
    return rep.status_code, rep.text

def texte(h):
    h = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", h)
    h = re.sub(r"(?i)<br\s*/?>|</(p|div|li|h\d|tr|section|article|span)>", "\n", h)
    h = htmlmod.unescape(re.sub(r"<[^>]+>", " ", h))
    lignes = [re.sub(r"[ \t\u00a0\u202f]+", " ", l).strip() for l in h.splitlines()]
    return "\n".join(l for l in lignes if l)

def meta(h, prop):
    for tag in re.findall(r"<meta[^>]+>", h):
        if f'property="{prop}"' in tag or f'name="{prop}"' in tag:
            m = re.search(r'content="([^"]*)"', tag)
            if m:
                return htmlmod.unescape(m.group(1)).strip()
    return ""

def sans_suffixe(t):
    return re.sub(r"\s*[-|–]\s*Cr[ée]dit Municipal.*$", "", t).strip()

def date_vente(sid):
    try:
        return date(2000 + int(sid[:2]), int(sid[2:4]), int(sid[4:6]))
    except ValueError:
        return None

def date_fr(d):
    return f"{JOURS[d.weekday()]} {d.day} {MOIS[d.month - 1]} {d.year}"

def balise(h, nom):
    m = re.search(r"(?is)<%s[^>]*>(.*?)</%s>" % (nom, nom), h)
    return sans_suffixe(texte(m.group(1)).replace("\n", " ")) if m else ""

def infos_calendrier(accueil, sid):
    # Type de vente et heure, lus dans le bloc du calendrier qui précède le dernier lien de la vente
    liens = [(m.start(), m.group(1)) for m in re.finditer(r"/catalogue-des-ventes/(\d{9})/", accueil)]
    positions = [p for p, s in liens if s == sid]
    if not positions:
        return "", ""
    debut = max([p for p, s in liens if s != sid and p < positions[0]], default=0)
    bloc = texte(accueil[debut:positions[-1]]).replace("’", "'").upper()
    types = re.findall("|".join(re.escape(t) for t in TYPES_VENTE), bloc)
    heures = re.findall(r"\b\d{1,2}H\d{2}\b", bloc)
    if DIAGNOSTIC:
        print(f"DIAG CALENDRIER {sid} : …{bloc[-200:]!r}")
    return (types[-1] if types else ""), (heures[-1].lower() if heures else "")

def lire_lot(h, slug):
    t = texte(h)
    titre = sans_suffixe(meta(h, "og:title")) or balise(h, "h1") or balise(h, "title") or slug
    m = re.search(r"Lot\s*n°\s*(\d+(?:\s*(?:bis|ter))?)", t, re.I)
    numero = m.group(1).strip() if m else "?"
    m = re.search(r"Estimation\s*:?\s*([\d .]+)\s*€?\s*/\s*([\d .]+)\s*€", t)
    estimation = f"{m.group(1).strip()} / {m.group(2).strip()} €" if m else "?"
    m = re.search(r"\nDescription\s*\n(.*?)\n(?:Cr[ée]dit Municipal de Paris|Commissaire|Adjug|Estimation)",
                  "\n" + t, re.S)
    description = m.group(1) if m else meta(h, "og:description")
    return {"titre": titre, "numero": numero, "estimation": estimation,
            "description": re.sub(r"\s+", " ", description).strip()}

def cle_num(lot):
    m = re.match(r"\d+", lot["numero"])
    return int(m.group(0)) if m else 99999

def envoyer(sujet, corps):
    msg = EmailMessage()
    msg["Subject"] = sujet
    msg["From"] = msg["To"] = EMAIL
    msg.set_content(corps)
    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as s:
        s.login(EMAIL, MDP)
        s.send_message(msg)

code, accueil = charger(BASE)
ids = sorted(set(re.findall(r"/catalogue-des-ventes/(\d{9})/", accueil)))
ventes = [s for s in ids if date_vente(s) and date_vente(s) >= date.today()]
print(f"Calendrier : code {code} — ventes à venir avec catalogue : {ventes}")
diag_fait = not DIAGNOSTIC
passage_ok = code == 200 and bool(ids)   # calendrier bien lu

for sid in ventes:
    url_vente = BASE + sid + "/"
    code, page1 = charger(url_vente)
    passage_ok = passage_ok and code == 200
    t1 = texte(page1)
    type_vente, heure = infos_calendrier(accueil, sid)
    nom_vente = type_vente or sans_suffixe(meta(page1, "og:title")) or balise(page1, "h1") or "Vente"
    quand = date_fr(date_vente(sid)) + (f" à {heure}" if heure else "")
    lignes = t1.splitlines()
    expo = next((" ".join(lignes[i:i + 2])[:250] for i, l in enumerate(lignes) if "xposition" in l), "")
    m = re.search(r"Page\s+\d+\s+sur\s+(\d+)", t1)
    nb_pages = int(m.group(1)) if m else 1

    slugs = []
    for n in range(1, min(nb_pages, 30) + 1):
        if n == 1:
            h = page1
        else:
            time.sleep(random.uniform(1, 2))
            h = charger(f"{url_vente}?_paged={n}")[1]
        for s in re.findall(r"/catalogue-des-ventes/%s/([a-z0-9][a-z0-9\-]*)/" % sid, h):
            if s not in slugs:
                slugs.append(s)
    print(f"[{nom_vente} — {quand}] code {code} — {nb_pages} page(s), {len(slugs)} lots")

    montres = []
    for s in slugs:
        url_lot = url_vente + s + "/"
        if cache.get(url_lot) in ("autre", "envoyé"):
            continue
        if s.startswith(ACCESSOIRES) or ("montre" not in s and s.startswith(PAS_MONTRE)):
            cache[url_lot] = "autre"
            continue
        time.sleep(random.uniform(1, 2.5))
        c, h = charger(url_lot)
        if c != 200:
            print(f"   {s} — code {c}")
            continue
        lot = lire_lot(h, s)
        if "montre" in s or re.search(r"\bmontres?\b", norm(lot["titre"] + " " + lot["description"])):
            lot["url"] = url_lot
            montres.append(lot)
            print(f"   montre : lot {lot['numero']} — {lot['titre']} — {lot['estimation']}")
            if not diag_fait:
                diag_fait = True
                print(f"DIAG lot {s} : titre={lot['titre']!r} n°={lot['numero']} "
                      f"estimation={lot['estimation']} description={lot['description'][:200]!r}")
        else:
            cache[url_lot] = "autre"

    print(f"   → {len(montres)} nouvelle(s) montre(s)")
    if montres:
        corps = [f"{nom_vente} — {quand}"]
        if expo:
            corps.append(expo)
        corps += [url_vente, ""]
        for lot in sorted(montres, key=cle_num):
            corps += [f"Lot {lot['numero']} — {lot['titre']} — Estimation : {lot['estimation']}",
                      lot["description"][:300], lot["url"], ""]
        envoyer(f"Crédit Municipal : {len(montres)} montre(s) — {nom_vente}, {quand}", "\n".join(corps))
        for lot in montres:
            cache[lot["url"]] = "envoyé"
    FICHIER.write_text(json.dumps(cache, ensure_ascii=False, indent=0))
    time.sleep(random.uniform(2, 4))

FICHIER.write_text(json.dumps(cache, ensure_ascii=False, indent=0))

# Preuve de passage, réécrite à chaque passage réussi, même sans nouvelle montre
if passage_ok:
    PASSAGE.write_text(datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC") + "\n")
    print(f"Passage réussi : {PASSAGE.read_text().strip()}")
else:
    print("Passage incomplet : calendrier ou page de vente illisible, date de passage non mise à jour")
