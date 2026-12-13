# veille_catawiki.py — prix et statut pro lus sur la fiche du lot, sans quartz ni manuel (+ fiches pour l'agent Claude)
import json, os, re, smtplib, time, random, unicodedata, html as htmlmod
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path
from curl_cffi import requests

DIAGNOSTIC = True   # True = détaille un lot dans le journal (remettre False ensuite)

MOTS_EXCLUS = ["pièces", "parts", "bracelet seul", "boîte seule", "quartz", "quarz",
               "redial", "refinished", "repainted", "cadran refait", "repeint"]
MOTS_GENERIQUES = {"vintage", "automatic", "automatique", "auto"}  # pas exigés dans le titre
# Mouvements exclus, lus dans le sous-titre Catawiki (ex. « Automatique - Acier inoxydable »)
MOUVEMENTS_EXCLUS = ("quartz", "quarz", "manuel", "manual", "handaufzug", "manuale")

PAYS_UE = {"AT","BE","BG","HR","CY","CZ","DK","EE","FI","FR","DE","GR","HU","IE",
           "IT","LV","LT","LU","MT","NL","PL","PT","RO","SK","SI","ES","SE","MC"}
PAYS_EXCLUS = {"TR"}
NOMS_PAYS = {  # au cas où Catawiki donne le nom du pays au lieu du code
    "france": "FR", "germany": "DE", "allemagne": "DE", "deutschland": "DE", "italy": "IT",
    "italie": "IT", "italia": "IT", "spain": "ES", "espagne": "ES", "espana": "ES",
    "netherlands": "NL", "pays-bas": "NL", "nederland": "NL", "belgium": "BE", "belgique": "BE",
    "austria": "AT", "autriche": "AT", "osterreich": "AT", "portugal": "PT", "ireland": "IE",
    "irlande": "IE", "luxembourg": "LU", "greece": "GR", "grece": "GR", "poland": "PL",
    "pologne": "PL", "czech republic": "CZ", "czechia": "CZ", "tchequie": "CZ",
    "republique tcheque": "CZ", "slovakia": "SK", "slovaquie": "SK", "slovenia": "SI",
    "slovenie": "SI", "hungary": "HU", "hongrie": "HU", "romania": "RO", "roumanie": "RO",
    "bulgaria": "BG", "bulgarie": "BG", "croatia": "HR", "croatie": "HR", "denmark": "DK",
    "danemark": "DK", "sweden": "SE", "suede": "SE", "finland": "FI", "finlande": "FI",
    "estonia": "EE", "estonie": "EE", "latvia": "LV", "lettonie": "LV", "lithuania": "LT",
    "lituanie": "LT", "malta": "MT", "malte": "MT", "cyprus": "CY", "chypre": "CY",
    "monaco": "MC", "turkey": "TR", "turkiye": "TR", "turquie": "TR", "japan": "JP",
    "japon": "JP", "united states": "US", "etats-unis": "US", "usa": "US",
    "united kingdom": "GB", "royaume-uni": "GB", "switzerland": "CH", "suisse": "CH",
    "hong kong": "HK", "china": "CN", "chine": "CN", "israel": "IL", "ukraine": "UA",
    "serbia": "RS", "serbie": "RS", "norway": "NO", "norvege": "NO", "singapore": "SG",
    "singapour": "SG", "canada": "CA", "australia": "AU", "australie": "AU",
    "united arab emirates": "AE", "emirats arabes unis": "AE", "thailand": "TH",
    "thailande": "TH", "south korea": "KR", "coree du sud": "KR", "taiwan": "TW"}
GARDER_PAYS_INCONNU = True   # False = on jette les lots dont le pays n'est pas trouvé
MAX_FICHES = 60              # fiches lots ouvertes max par passage (le reste attend le lendemain)

RECHERCHES = []
for ligne in Path("recherches.txt").read_text(encoding="utf-8").splitlines():
    if ";" in ligne and not ligne.strip().startswith("#"):
        mots, budget = ligne.split(";", 1)
        RECHERCHES.append({"mots_cles": mots.strip(), "budget_max": int(budget.strip())})

EMAIL = os.environ["EMAIL"]
MDP = os.environ["EMAIL_MDP_APPLI"]
FICHIER_VUS = Path("lots_deja_vus.json")
vus = set(json.loads(FICHIER_VUS.read_text())) if FICHIER_VUS.exists() else set()
# Fiches des lots envoyés par mail, lues ensuite par l'agent d'estimation de Claude
FICHIER_ENVOYES = Path("catawiki_envoyes.json")
envoyes = json.loads(FICHIER_ENVOYES.read_text()) if FICHIER_ENVOYES.exists() else {}
MAINTENANT = datetime.now(timezone.utc)
envoyes = {k: v for k, v in envoyes.items() if (v.get("fin") or "9999") >= MAINTENANT.isoformat()}
NEXT = re.compile(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S)

def norm(t):
    return unicodedata.normalize("NFKD", str(t)).encode("ascii", "ignore").decode().lower()

def sans_traductions(obj):
    # Retire les textes de l'interface du site (source des faux « Envoyé depuis %{country_code} »)
    if isinstance(obj, dict):
        return {k: sans_traductions(v) for k, v in obj.items() if "i18n" not in str(k).lower()}
    if isinstance(obj, list):
        return [sans_traductions(v) for v in obj]
    return obj

def donnees(url):
    rep = requests.get(url, impersonate="chrome", timeout=30)
    m = NEXT.search(rep.text)
    return rep.status_code, (sans_traductions(json.loads(m.group(1))) if m else None), rep.text

def trouver_lots(obj, acc):
    if isinstance(obj, dict):
        titre = obj.get("title") or obj.get("name")
        lid = obj.get("id") or obj.get("lotId")
        if titre and lid and isinstance(titre, str):
            acc.append(obj)
        for v in obj.values():
            trouver_lots(v, acc)
    elif isinstance(obj, list):
        for v in obj:
            trouver_lots(v, acc)
    return acc

MARQUES = {"seiko", "omega", "jaeger", "lecoultre", "iwc", "universal", "longines",
           "sinn", "tudor", "fortis", "muhle", "nomos"}

def titre_correspond(titre, mots_cles):
    # La marque doit être dans le titre, plus au moins un des autres mots
    t = norm(titre).replace("-", " ")
    mots = [m for m in norm(mots_cles).replace("-", " ").split() if m not in MOTS_GENERIQUES]
    marques = [m for m in mots if m in MARQUES] or mots[:1]
    autres = [m for m in mots if m not in marques]
    if not all(m in t for m in marques):
        return False
    return not autres or any(m in t for m in autres)

def code_valide(v):
    # N'accepte qu'un vrai code pays (2 lettres) ou un nom de pays connu
    if not isinstance(v, str) or "%" in v:
        return None
    v = v.strip()
    if re.fullmatch(r"[A-Za-z]{2}", v):
        return v.upper()
    return NOMS_PAYS.get(norm(v))

CLES_LIEU = ("country", "location", "origin", "shipsfrom", "shipfrom")

def code_pays(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            kl = k.lower().replace("_", "")
            if any(c in kl for c in CLES_LIEU):
                c = code_valide(v)
                if c:
                    return c
                if isinstance(v, dict):
                    for cc in ("code", "isoCode", "iso", "shortCode", "countryCode", "name", "label"):
                        c = code_valide(v.get(cc))
                        if c:
                            return c
        for v in obj.values():
            c = code_pays(v)
            if c:
                return c
    elif isinstance(obj, list):
        for v in obj:
            c = code_pays(v)
            if c:
                return c
    return None

def pays_vendeur(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            kl = k.lower()
            if "seller" in kl and "country" in kl:
                c = code_valide(v)
                if c:
                    return c
            if ("seller" in kl or "shop" in kl) and isinstance(v, (dict, list)):
                c = code_pays(v)
                if c:
                    return c
        for v in obj.values():
            c = pays_vendeur(v)
            if c:
                return c
    elif isinstance(obj, list):
        for v in obj:
            c = pays_vendeur(v)
            if c:
                return c
    return None

def infos_fiche(fiche):
    # Emplacements trouvés grâce au diagnostic du 6 décembre
    pp = ((fiche or {}).get("props") or {}).get("pageProps") or {}
    bloc = pp.get("biddingBlockResponse") or {}
    prix = bloc.get("localizedCurrentBidAmount") or bloc.get("localizedStartBidAmount")
    prix = int(prix) if isinstance(prix, (int, float)) and not isinstance(prix, bool) else None
    vendeur = (pp.get("lotDetailsData") or {}).get("sellerInfo") or {}
    pro = vendeur.get("isPro") if isinstance(vendeur.get("isPro"), bool) else None
    return prix, pays_vendeur(pp), pro

def plus_long_texte(obj, cle, prof=0):
    # Texte le plus long rangé sous une clé qui contient « cle » (ex. description)
    meilleur = ""
    if prof > 8:
        return meilleur
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(v, str) and cle in str(k).lower() and len(v) > len(meilleur):
                meilleur = v
            elif isinstance(v, (dict, list)):
                t = plus_long_texte(v, cle, prof + 1)
                if len(t) > len(meilleur):
                    meilleur = t
    elif isinstance(obj, list):
        for v in obj:
            t = plus_long_texte(v, cle, prof + 1)
            if len(t) > len(meilleur):
                meilleur = t
    return meilleur

def details_fiche(fiche, page):
    pp = ((fiche or {}).get("props") or {}).get("pageProps") or {}
    ldd = pp.get("lotDetailsData") or {}
    desc = plus_long_texte(ldd, "description")
    if not desc:
        m = re.search(r'<meta[^>]+(?:property|name)="(?:og:)?description"[^>]+content="([^"]*)"', page or "")
        desc = htmlmod.unescape(m.group(1)) if m else ""
    desc = re.sub(r"<[^>]+>", " ", desc)
    fin = (pp.get("biddingBlockResponse") or {}).get("biddingEndTime")
    fin = (datetime.fromtimestamp(fin / 1000, timezone.utc).isoformat()
           if isinstance(fin, (int, float)) and not isinstance(fin, bool) else None)
    return re.sub(r"\s+", " ", desc).strip()[:2500], fin

def lot_autorise(pays, pro):
    if pays in PAYS_EXCLUS:
        return False
    if not pays:
        return GARDER_PAYS_INCONNU
    if pays in PAYS_UE:
        return True
    return pro is True   # hors UE : seulement les pros

def diagnostic(lot, lid):
    print("DIAG RECHERCHE titre=" + repr(lot.get("title")) + " sous-titre=" + repr(lot.get("subtitle")))
    _, fiche, page = donnees(f"https://www.catawiki.com/fr/l/{lid}")
    pp = ((fiche or {}).get("props") or {}).get("pageProps") or {}
    ldd = pp.get("lotDetailsData") or {}
    print("DIAG VENDEUR " + json.dumps(ldd.get("sellerInfo"), ensure_ascii=False)[:800])
    print("DIAG CLES pageProps : " + ", ".join(list(pp.keys())[:60]))
    print("DIAG CLES lotDetailsData : " + ", ".join(list(ldd.keys())[:80]))
    for extrait in re.findall(r"(?i)(?:envoy|exp[ée]di)\S*\s+depuis.{0,120}", page)[:3]:
        print("DIAG PAGE " + extrait)
    print(f"DIAG LU prix/pays/pro = {infos_fiche(fiche)}")

nouveaux, fiches, diag_fait = [], 0, not DIAGNOSTIC
for r in RECHERCHES:
    code, data, _ = donnees("https://www.catawiki.com/fr/s?q=" + r["mots_cles"].replace(" ", "+"))
    if not data:
        print(f"[{r['mots_cles']}] code {code} — pas de données")
        continue
    lots = trouver_lots(data, [])
    retenus = 0
    for lot in lots:
        lid = str(lot.get("id") or lot.get("lotId"))
        titre = lot.get("title") or lot.get("name")
        if not titre_correspond(titre, r["mots_cles"]):
            continue
        if any(norm(x) in norm(titre) for x in MOTS_EXCLUS):
            continue
        if any(x in norm(lot.get("subtitle") or "") for x in MOUVEMENTS_EXCLUS):
            continue
        if not diag_fait:
            diag_fait = True
            diagnostic(lot, lid)
        if lid in vus:
            continue
        retenus += 1
        if fiches >= MAX_FICHES:
            continue  # sera vu au prochain passage
        fiches += 1
        time.sleep(random.uniform(2, 4))
        _, fiche, page = donnees(f"https://www.catawiki.com/fr/l/{lid}")
        if not fiche:
            continue
        prix, pays, pro = infos_fiche(fiche)
        vus.add(lid)
        if prix is not None and prix > r["budget_max"]:
            print(f"   lot {lid} — offre {prix} € > budget {r['budget_max']} € — exclu")
            continue
        ok = lot_autorise(pays, pro)
        print(f"   lot {lid} — offre: {prix} — pays: {pays} — pro: {pro} — {'GARDÉ' if ok else 'exclu'}")
        if ok:
            nouveaux.append((lid, titre, prix, pays, pro, r["budget_max"]))
            description, fin = details_fiche(fiche, page)
            envoyes[lid] = {"titre": titre, "sous_titre": lot.get("subtitle") or "",
                            "url": f"https://www.catawiki.com/fr/l/{lid}", "offre": prix,
                            "plafond": r["budget_max"], "recherche": r["mots_cles"],
                            "pays": pays, "pro": pro, "fin": fin, "description": description,
                            "envoye_le": MAINTENANT.isoformat()}
    print(f"[{r['mots_cles']}] code {code} — {len(lots)} objets, {retenus} nouveaux au bon titre")
    time.sleep(random.uniform(5, 15))

print(f"TOTAL nouveaux lots: {len(nouveaux)}")
if nouveaux:
    msg = EmailMessage()
    msg["Subject"] = f"Catawiki : {len(nouveaux)} nouveau(x) lot(s)"
    msg["From"] = msg["To"] = EMAIL
    msg.set_content("\n\n".join(
        f"{t}\nOffre actuelle : {p if p is not None else '?'} € (ton plafond : {b} €)"
        f" — Vendeur : {'pro' if pro else 'particulier' if pro is False else '?'}"
        f"{', ' + pays if pays else ''}\nhttps://www.catawiki.com/fr/l/{i}"
        for i, t, p, pays, pro, b in nouveaux))
    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as s:
        s.login(EMAIL, MDP)
        s.send_message(msg)
FICHIER_VUS.write_text(json.dumps(sorted(vus)))
FICHIER_ENVOYES.write_text(json.dumps(envoyes, ensure_ascii=False, indent=1))
