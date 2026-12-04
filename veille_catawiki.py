# veille_catawiki.py — marque dans le titre, UE ou pro hors UE, pas de Turquie
import json, os, re, smtplib, time, random, unicodedata
from email.message import EmailMessage
from pathlib import Path
from curl_cffi import requests

MOTS_EXCLUS = ["pièces", "parts", "bracelet seul", "boîte seule", "quartz", "quarz",
               "redial", "refinished", "repainted", "cadran refait", "repeint"]

# Marques de tes recherches (minuscules, sans accent) — ajoute-en si besoin
MARQUES = {"seiko", "omega", "jaeger", "lecoultre", "iwc", "universal", "longines",
           "sinn", "tudor", "fortis", "muhle", "nomos"}

PAYS_UE = {"AT","BE","BG","HR","CY","CZ","DK","EE","FI","FR","DE","GR","HU","IE",
           "IT","LV","LT","LU","MT","NL","PL","PT","RO","SK","SI","ES","SE"}
PAYS_EXCLUS = {"TR", "TURKEY", "TURKIYE", "TURQUIE"}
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

def donnees(url):
    rep = requests.get(url, impersonate="chrome", timeout=30)
    m = NEXT.search(rep.text)
    return rep.status_code, (json.loads(m.group(1)) if m else None)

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

def titre_correspond(titre, mots_cles):
    t = norm(titre).replace("-", " ")
    mots = norm(mots_cles).split()
    marques = [m for m in mots if m in MARQUES]
    autres = [m for m in mots if m not in MARQUES]
    if not marques:
        marques, autres = mots[:1], mots[1:]
    if not all(m in t for m in marques):
        return False
    return not autres or any(m in t for m in autres)

def prix_du_lot(lot):
    for cle in ("currentBidAmount", "current_bid", "bidAmount", "price", "amount"):
        v = lot.get(cle)
        if isinstance(v, dict):
            v = v.get("EUR") or v.get("amount") or v.get("value")
        if isinstance(v, (int, float)):
            return int(v)
    return None

def code_pays(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if "country" in k.lower():
                if isinstance(v, str) and v.strip():
                    return v.strip()
                if isinstance(v, dict):
                    for c in ("code", "isoCode", "iso", "shortCode", "countryCode"):
                        if isinstance(v.get(c), str):
                            return v[c]
        for v in obj.values():
            p = code_pays(v)
            if p: return p
    elif isinstance(obj, list):
        for v in obj:
            p = code_pays(v)
            if p: return p
    return None

def pays_vendeur(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            kl = k.lower()
            if "seller" in kl and "country" in kl and isinstance(v, str):
                return v.strip()
            if "seller" in kl and isinstance(v, (dict, list)):
                p = code_pays(v)
                if p: return p
        for v in obj.values():
            p = pays_vendeur(v)
            if p: return p
    elif isinstance(obj, list):
        for v in obj:
            p = pays_vendeur(v)
            if p: return p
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
            if r is not None: return r
    elif isinstance(obj, list):
        for v in obj:
            r = _pro_dans(v)
            if r is not None: return r
    return None

def statut_pro(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            kl = k.lower().replace("_", "")
            if "seller" in kl and "pro" in kl and isinstance(v, bool):
                return v
            if ("seller" in kl or "shop" in kl) and isinstance(v, (dict, list)):
                r = _pro_dans(v)
                if r is not None: return r
        for v in obj.values():
            r = statut_pro(v)
            if r is not None: return r
    elif isinstance(obj, list):
        for v in obj:
            r = statut_pro(v)
            if r is not None: return r
    return None

def code_norm(pays):
    return norm(pays).upper().strip() if pays else ""

def hors_ue(pays):
    c = code_norm(pays)
    return len(c) == 2 and c not in PAYS_UE

def lot_autorise(pays, pro):
    c = code_norm(pays)
    if c in PAYS_EXCLUS:
        return False
    if len(c) != 2:
        return GARDER_PAYS_INCONNU
    if c in PAYS_UE:
        return True
    return pro is True   # hors UE : seulement les pros

nouveaux, fiches = [], 0
for r in RECHERCHES:
    code, data = donnees("https://www.catawiki.com/fr/s?q=" + r["mots_cles"].replace(" ", "+"))
    if not data:
        print(f"[{r['mots_cles']}] code {code} — pas de données")
        continue
    lots = trouver_lots(data, [])
    print(f"[{r['mots_cles']}] code {code} — {len(lots)} objets lus")
    for lot in lots:
        lid = str(lot.get("id") or lot.get("lotId"))
        titre = lot.get("title") or lot.get("name")
        if lid in vus or not titre_correspond(titre, r["mots_cles"]):
            continue
        if any(norm(x) in norm(titre) for x in MOTS_EXCLUS):
            continue
        p = prix_du_lot(lot)
        if p is not None and p > r["budget_max"]:
            continue
        pays, pro = pays_vendeur(lot), statut_pro(lot)
        if pays is None or (hors_ue(pays) and pro is None):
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
        print(f"   lot {lid} — pays: {pays} — pro: {pro} — {'GARDÉ' if ok else 'exclu'}")
        if ok:
            nouveaux.append((lid, titre, p, pays, pro))
    time.sleep(random.uniform(5, 15))

print(f"TOTAL nouveaux lots: {len(nouveaux)}")
if nouveaux:
    msg = EmailMessage()
    msg["Subject"] = f"Catawiki : {len(nouveaux)} nouveau(x) lot(s)"
    msg["From"] = msg["To"] = EMAIL
    msg.set_content("\n\n".join(
        f"{t}\nOffre : {p or '?'} € — Vendeur : {pays or '?'}{' (pro)' if pro else ''}\n"
        f"https://www.catawiki.com/fr/l/{i}"
        for i, t, p, pays, pro in nouveaux))
    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as s:
        s.login(EMAIL, MDP)
        s.send_message(msg)
FICHIER_VUS.write_text(json.dumps(sorted(vus)))
