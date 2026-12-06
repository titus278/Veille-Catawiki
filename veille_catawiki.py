# veille_catawiki.py — marque + un mot, sans quartz ni manuel, pays lu hors traductions, diagnostic
import json, os, re, smtplib, time, random, unicodedata
from email.message import EmailMessage
from pathlib import Path
from curl_cffi import requests

DIAGNOSTIC = True   # True = affiche la structure d'un lot dans le journal (remettre False ensuite)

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
MAX_FICHES = 40              # fiches lots ouvertes max par passage

RECHERCHES = []
for ligne in Path("recherches.txt").read_text(encoding="utf-8").splitlines():
    if ";" in ligne and not ligne.strip().startswith("#"):
        mots, budget = ligne.split(";", 1)
        RECHERCHES.append({"mots_cles": mots.strip(), "budget_max": int(budget.strip())})

EMAIL = os.environ["EMAIL"]
MDP = os.environ["EMAIL_MDP_APPLI"]
FICHIER_VUS = Path("lots_deja_vus.json")
vus = set(json.loads(FICHIER_VUS.read_text())) if FICHIER_VUS.exists() else set()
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
    return rep.status_code, (sans_traductions(json.loads(m.group(1))) if m else None)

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

def nombre(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return v
    if isinstance(v, dict):
        for c in ("EUR", "eur", "amount", "value"):
            n = nombre(v.get(c))
            if n is not None:
                return n
    return None

CLES_PRIX = ("currentbid", "highestbid", "bidamount", "currentprice", "price", "amount")
IGNORES = ("ship", "fee", "estimate", "reserve")

def prix_du_lot(obj, prof=0):
    if not isinstance(obj, dict) or prof > 4:
        return None
    for cle in CLES_PRIX:
        for k, v in obj.items():
            kl = k.lower().replace("_", "")
            if cle in kl and not any(x in kl for x in IGNORES):
                n = nombre(v)
                if n is not None:
                    return int(n)
    for k, v in obj.items():
        if isinstance(v, dict) and not any(x in k.lower() for x in IGNORES):
            p = prix_du_lot(v, prof + 1)
            if p is not None:
                return p
    return None

def code_valide(v):
    # N'accepte qu'un vrai code pays (2 lettres) ou un nom de pays connu
    if not isinstance(v, str) or "%" in v:
        return None
    v = v.strip()
    if re.fullmatch(r"[A-Za-z]{2}", v):
        return v.upper()
    return NOMS_PAYS.get(norm(v))

def code_pays(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if "country" in k.lower():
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

def _pro_dans(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            kl = k.lower().replace("_", "")
            if kl in ("ispro", "pro", "isprofessional", "professional", "isbusiness", "business") \
                    and isinstance(v, bool):
                return v
            if kl in ("type", "sellertype", "accounttype") and isinstance(v, str):
                vl = v.lower()
                if vl.startswith("pro") or "business" in vl or "company" in vl:
                    return True
                if "private" in vl or "consumer" in vl or "individual" in vl:
                    return False
        for v in obj.values():
            r = _pro_dans(v)
            if r is not None:
                return r
    elif isinstance(obj, list):
        for v in obj:
            r = _pro_dans(v)
            if r is not None:
                return r
    return None

def statut_pro(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            kl = k.lower().replace("_", "")
            if "seller" in kl and "pro" in kl and isinstance(v, bool):
                return v
            if ("seller" in kl or "shop" in kl) and isinstance(v, (dict, list)):
                r = _pro_dans(v)
                if r is not None:
                    return r
        for v in obj.values():
            r = statut_pro(v)
            if r is not None:
                return r
    elif isinstance(obj, list):
        for v in obj:
            r = statut_pro(v)
            if r is not None:
                return r
    return None

def lot_autorise(pays, pro):
    if pays in PAYS_EXCLUS:
        return False
    if not pays:
        return GARDER_PAYS_INCONNU
    if pays in PAYS_UE:
        return True
    return pro is True   # hors UE : seulement les pros

MOTS_DIAG = ("seller", "shop", "country", "bid", "price", "amount", "ship",
             "professional", "business", "ispro", "currency", "estimate")

def sonder_prix(lid):
    for chemin in (f"/buyer/api/v3/bidding/lots?ids={lid}",
                   f"/buyer/api/v3/bidding/lots?lot_ids={lid}",
                   f"/buyer/api/v3/lots/{lid}/bids"):
        try:
            rep = requests.get("https://www.catawiki.com" + chemin, impersonate="chrome",
                               timeout=30, headers={"Accept": "application/json"})
            print(f"DIAG API {chemin} -> {rep.status_code} {rep.text[:300]!r}")
        except Exception as e:
            print(f"DIAG API {chemin} -> erreur {e}")

def chemins(obj, prefixe="", out=None, prof=0):
    if out is None:
        out = []
    if prof > 14:
        return out
    if isinstance(obj, dict):
        for k, v in obj.items():
            if len(out) >= 150:
                break
            p = f"{prefixe}.{k}" if prefixe else str(k)
            if not isinstance(v, (dict, list)) and any(m in str(k).lower() for m in MOTS_DIAG):
                texte = str(v)
                if "%{" not in texte and not (" " in texte and len(texte) > 25):
                    out.append(f"DIAG {p} = {texte[:60]}")
            chemins(v, p, out, prof + 1)
    elif isinstance(obj, list):
        for i, v in enumerate(obj[:2]):
            chemins(v, f"{prefixe}[{i}]", out, prof + 1)
    return out

nouveaux, fiches, diag_fait = [], 0, not DIAGNOSTIC
for r in RECHERCHES:
    code, data = donnees("https://www.catawiki.com/fr/s?q=" + r["mots_cles"].replace(" ", "+"))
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
        sous_titre = norm(lot.get("subtitle") or "")
        if any(x in sous_titre for x in MOUVEMENTS_EXCLUS):
            continue
        if not diag_fait:
            diag_fait = True
            print("DIAG RECHERCHE " + json.dumps(lot, ensure_ascii=False)[:1500])
            _, fiche_diag = donnees(f"https://www.catawiki.com/fr/l/{lid}")
            for ligne_diag in chemins(fiche_diag or {}):
                print(ligne_diag)
            print(f"DIAG LU prix={prix_du_lot(lot)} "
                  f"pays={pays_vendeur(lot) or pays_vendeur(fiche_diag or {})} "
                  f"pro={statut_pro(lot) if statut_pro(lot) is not None else statut_pro(fiche_diag or {})}")
            sonder_prix(lid)
        if lid in vus:
            continue
        retenus += 1
        p = prix_du_lot(lot)
        if p is not None and p > r["budget_max"]:
            continue
        pays, pro = pays_vendeur(lot), statut_pro(lot)
        if pays is None or (pays not in PAYS_UE and pro is None):
            if fiches >= MAX_FICHES:
                continue  # vérifié au prochain passage
            fiches += 1
            time.sleep(random.uniform(2, 4))
            _, fiche = donnees(f"https://www.catawiki.com/fr/l/{lid}")
            if fiche:
                pays = pays or pays_vendeur(fiche)
                pro = pro if pro is not None else statut_pro(fiche)
        vus.add(lid)
        ok = lot_autorise(pays, pro)
        print(f"   lot {lid} — prix: {p} — pays: {pays} — pro: {pro} — {'GARDÉ' if ok else 'exclu'}")
        if ok:
            nouveaux.append((lid, titre, p, pays, pro))
    print(f"[{r['mots_cles']}] code {code} — {len(lots)} objets, {retenus} nouveaux au bon titre")
    time.sleep(random.uniform(5, 15))

print(f"TOTAL nouveaux lots: {len(nouveaux)}")
if nouveaux:
    msg = EmailMessage()
    msg["Subject"] = f"Catawiki : {len(nouveaux)} nouveau(x) lot(s)"
    msg["From"] = msg["To"] = EMAIL
    msg.set_content("\n\n".join(
        f"{t}\nOffre : {p if p is not None else '?'} € — Vendeur : {pays or '?'}"
        f"{' (pro)' if pro else ''}\nhttps://www.catawiki.com/fr/l/{i}"
        for i, t, p, pays, pro in nouveaux))
    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as s:
        s.login(EMAIL, MDP)
        s.send_message(msg)
FICHIER_VUS.write_text(json.dumps(sorted(vus)))
