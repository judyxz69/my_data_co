import os
import re
import sqlite3
import time
from urllib.parse import urljoin

import pandas as pd
import plotly.express as px
import requests
import streamlit as st
from bs4 import BeautifulSoup

st.set_page_config(page_title="Collecte de données", page_icon="", layout="wide")

# ----- À REMPLACER par tes vrais liens -----
KOBO_URL = "https://ee.kobotoolbox.org/x/vT8hbobl"
GOOGLE_FORM_URL = "https://docs.google.com/forms/d/e/1FAIpQLSebYCPn-IkdfJyyMIGG0U8SVuhPCVI9hioW4s_InpACLrxUfA/viewform"
# --------------------------------------------

HEADERS = {"User-Agent": "Mozilla/5.0"}
DATA = "data"
MARQUES_2MOTS = ["Land Rover", "Alfa Romeo", "Great Wall", "Rolls Royce", "Aston Martin", "Range Rover"]


# ================= Scraping (requests + BeautifulSoup) =================
def scrape_books(n_pages, progress):
    rows = []
    for p in range(1, n_pages + 1):
        r = requests.get(f"https://books.toscrape.com/catalogue/page-{p}.html", headers=HEADERS, timeout=20)
        r.encoding = "utf-8"
        soup = BeautifulSoup(r.text, "html.parser")
        for art in soup.select("article.product_pod"):
            rows.append({
                "title": art.select_one("h3 a")["title"],
                "price": art.select_one("p.price_color").get_text(strip=True),
                "availability": art.select_one("p.availability").get_text(strip=True),
                "rating": art.select_one("p.star-rating")["class"][1],
                "url": urljoin("https://books.toscrape.com/catalogue/", art.select_one("h3 a")["href"]),
                "page": p,
            })
        progress.progress(p / n_pages)
    return pd.DataFrame(rows)


def parse_card(card):
    t = re.sub(r"\s+", " ", card.get_text(" ")).strip()
    d = {"url": urljoin("https://www.gaaraas.com", card["href"])}
    d["statut"] = "Vendu" if t.startswith("Vendu") else "Disponible"
    m = re.search(r"Acheter (Occasion|Neuf)", t)
    d["etat"] = m.group(1) if m else None
    m = re.search(r"(\d+) ((?:19|20)\d{2}) (.+?) (\S+) Prix CFA", t)
    if m:
        d["annee"] = int(m.group(2))
        titre = m.group(3)
        d["region"] = m.group(4)
        marque = next((b for b in MARQUES_2MOTS if titre.startswith(b)), titre.split(" ")[0])
        d["marque"] = marque
        d["modele"] = titre[len(marque):].strip()
    m = re.search(r"Prix CFA ([\d ]+?) Kilom", t)
    d["prix"] = m.group(1).replace(" ", "") if m else None
    m = re.search(r"Kilométrage ([\d ]+?) ?km", t)
    d["kilometrage"] = m.group(1).replace(" ", "") if m else None
    m = re.search(r"Engine xs (.+?) Transmission", t)
    d["carburant"] = re.search(r"\((.+?)\)", m.group(1)).group(1) if m and "(" in m.group(1) else None
    m = re.search(r"Transmission xs (\w+)", t)
    d["boite_vitesses"] = m.group(1) if m else None
    img = card.find("img")
    d["image"] = (img.get("data-src") or img.get("src")) if img else None
    return d


def scrape_gaaraas(n_pages, progress):
    annonces = {}
    for p in range(1, n_pages + 1):
        r = requests.get(f"https://www.gaaraas.com/fr/users/dakar-auto?page={p}", headers=HEADERS, timeout=20)
        soup = BeautifulSoup(r.text, "html.parser")
        cards = soup.select("a[href*='/vehicle_listings/annonce-']")
        if not cards:
            break
        for c in cards:
            d = parse_card(c)
            d["page"] = p
            annonces[d["url"]] = d
        progress.progress(p / n_pages)
        time.sleep(0.3)
    return pd.DataFrame(list(annonces.values()))


def parse_annonce(d):
    """Extrait les variables d'une annonce Dakar-Auto (l'état, la catégorie et la marque viennent de l'URL)."""
    t = re.sub(r"\s+", " ", d["texte"]).strip()
    out = {"url": d["url"], "titre": d["titre"]}
    m = re.search(r"/motos-and-scooters/(neuf|occasion)/([^/]+)/([^/]+)/([^/]+)/annonce-(\d+)", d["url"])
    marque_slug = None
    if m:
        out["etat"] = m.group(1).capitalize()
        out["categorie"] = m.group(2).capitalize()
        marque_slug = m.group(3)
        out["ref"] = int(m.group(5))
    m = re.match(r"^(.*?)\s*((?:19|20)\d{2})$", d["titre"] or "")
    nom = m.group(1) if m else (d["titre"] or "")
    out["annee"] = int(m.group(2)) if m else None
    if marque_slug:
        n = len(marque_slug.split("-"))
        mots = nom.split()
        out["marque"] = " ".join(mots[:n])
        out["modele"] = " ".join(mots[n:])
    m = re.search(r"([\d ]+) F CFA", d.get("prix") or t)
    out["prix"] = m.group(1).replace(" ", "") if m else None
    m = re.search(r"F CFA (.+?) Ref\.", t)
    lieu = m.group(1) if m else None
    out["quartier"] = lieu.split(",")[0].strip() if lieu else None
    out["ville"] = lieu.split(",")[-1].strip() if lieu else None
    m = re.search(r"Ref\. \d+ ([\d ]+) km", t)
    out["kilometrage"] = m.group(1).replace(" ", "") if m else None
    m = re.search(r"Passée, (.+?)(?: Par |$)", t)
    out["publie"] = m.group(1) if m else None
    p = d.get("proprietaire") or ""
    out["proprietaire"] = re.sub(r"^Par\s+", "", p).strip() or None
    out["image"] = d.get("image")
    return out


def extraire_cartes(soup, base="https://dakar-auto.com"):
    """Trouve chaque annonce sans dépendre des classes CSS : on remonte depuis le titre (h2)
    jusqu'au plus grand bloc qui ne contient qu'UNE seule annonce."""
    def n_hrefs(e):
        return len({a["href"] for a in e.select("a[href*='/annonce-']")})
    cartes = []
    for a in soup.select("h2 a[href*='/annonce-']"):
        el = a
        while el.parent is not None and n_hrefs(el.parent) == 1:
            el = el.parent
        own = el.select_one("a[href*='/vehicules-']")
        h3 = el.find("h3")
        img = el.find("img")
        cartes.append({
            "url": urljoin(base, a["href"]),
            "titre": a.get("title") or a.get_text(strip=True),
            "prix": h3.get_text(" ", strip=True) if h3 else None,
            "proprietaire": own.get_text(" ", strip=True) if own else None,
            "texte": el.get_text(" "),
            "image": (img.get("data-src") or img.get("src")) if img else None,
        })
    return cartes


def scrape_dakarauto(n_pages, progress):
    annonces = {}
    for p in range(1, n_pages + 1):
        r = requests.get(f"https://dakar-auto.com/senegal/motos-and-scooters-3?&page={p}", headers=HEADERS, timeout=20)
        soup = BeautifulSoup(r.text, "html.parser")
        cartes = extraire_cartes(soup)
        if not cartes:
            break
        for c in cartes:
            d = parse_annonce(c)
            d["page"] = p
            annonces[d["url"]] = d
        progress.progress(p / n_pages)
        time.sleep(0.3)
    return pd.DataFrame(list(annonces.values()))


# ================= Nettoyage =================
def clean_books(df):
    df = df.copy()
    df["price"] = df["price"].str.replace("£", "", regex=False).astype(float)
    notes = {"One": 1, "Two": 2, "Three": 3, "Four": 4, "Five": 5}
    df["rating"] = df["rating"].map(notes)
    return df


def clean_gaaraas(df):
    df = df.copy()
    for col in ["prix", "kilometrage", "annee"]:
        df[col] = pd.to_numeric(df[col], errors="coerce")
        df[col] = df[col].fillna(df[col].median())
    for col in ["marque", "modele", "region", "carburant", "boite_vitesses", "etat"]:
        df[col] = df[col].fillna("Non renseigné")
    df["annee"] = df["annee"].astype(int)
    return df


def clean_dakarauto(df):
    df = df.copy()
    for col in ["prix", "kilometrage", "annee"]:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df.loc[df["prix"] < 50000, "prix"] = None  # prix aberrants (ex : 450 F CFA)
    for col in ["prix", "kilometrage", "annee"]:
        df[col] = df[col].fillna(df[col].median())
    for col in ["marque", "modele", "etat", "categorie", "quartier", "ville", "proprietaire"]:
        df[col] = df[col].fillna("Non renseigné")
    df["annee"] = df["annee"].astype(int)
    return df


def save_sql(df, table):
    conn = sqlite3.connect("app.db")
    df.to_sql(table, conn, if_exists="replace", index=False)
    conn.close()


@st.cache_data
def load_csv(name):
    path = os.path.join(DATA, name)
    return pd.read_csv(path) if os.path.exists(path) else None


# ================= Interface =================
if "page" not in st.session_state:
    st.session_state.page = "scrape"
if "dash" not in st.session_state:
    st.session_state.dash = "Books"

st.title(" Collecte de données : Books to Scrape, Gaaraas, Dakar-Auto et bulletins climatologiques")

c1, c2, c3 = st.columns(3)
if c1.button(" Scraper des données", width="stretch"):
    st.session_state.page = "scrape"
if c2.button("⬇ Données non nettoyées", width="stretch"):
    st.session_state.page = "brut"
if c3.button(" Dashboard (données nettoyées)", width="stretch"):
    st.session_state.page = "dashboard"

with st.sidebar:
    st.header(" Évaluer l'application")
    st.link_button("Formulaire Kobo", KOBO_URL, width="stretch")
    st.link_button("Formulaire Google Forms", GOOGLE_FORM_URL, width="stretch")

st.divider()

# ---------- Option 1 : scraping ----------
if st.session_state.page == "scrape":
    st.subheader("Scraper plusieurs pages")
    source = st.radio("Source", ["Books to Scrape", "Gaaraas (Dakar auto)", "Dakar-Auto (motos & scooters)"], horizontal=True)
    max_pages = {"Books to Scrape": 50, "Gaaraas (Dakar auto)": 13}.get(source, 55)
    n_pages = st.slider("Nombre de pages à scraper", 1, max_pages, 3)
    nettoyer = st.checkbox("Nettoyer les données", value=True)
    if st.button("Lancer le scraping"):
        progress = st.progress(0)
        try:
            if source == "Books to Scrape":
                df = scrape_books(n_pages, progress)
                table = "scrape_books"
                if nettoyer:
                    df = clean_books(df)
            elif source.startswith("Gaaraas"):
                df = scrape_gaaraas(n_pages, progress)
                table = "scrape_gaaraas"
                if nettoyer and not df.empty:
                    df = clean_gaaraas(df)
            else:
                df = scrape_dakarauto(n_pages, progress)
                table = "scrape_dakarauto"
                if nettoyer and not df.empty:
                    df = clean_dakarauto(df)
            save_sql(df, table)
            st.success(f"{len(df)} lignes collectées et enregistrées dans la base SQL (table {table}).")
            st.dataframe(df, width="stretch")
            st.download_button("Télécharger en CSV", df.to_csv(index=False).encode("utf-8"), f"{table}.csv", "text/csv")
        except Exception as e:
            st.error(f"Erreur pendant le scraping : {e}")

# ---------- Option 2 : données brutes ----------
elif st.session_state.page == "brut":
    st.subheader("Données brutes (Web Scraper, non nettoyées)")
    for label, fichier in [("Books to Scrape", "books_webscraper.csv"), ("Gaaraas (Dakar auto)", "gaaraas_webscraper.csv"), ("Dakar-Auto (motos & scooters)", "dakarauto_webscraper.csv")]:
        df = load_csv(fichier)
        if df is None:
            st.warning(f"Fichier {fichier} introuvable dans le dossier data/.")
            continue
        st.markdown(f"**{label}** : {len(df)} lignes")
        st.dataframe(df.head(20), width="stretch")
        st.download_button(f"Télécharger {fichier}", df.to_csv(index=False).encode("utf-8"), fichier, "text/csv", key=fichier)

# ---------- Option 3 : dashboard ----------
else:
    st.subheader("Dashboard (données nettoyées, scraping Selenium)")
    b1, b2, b3, b4 = st.columns(4)
    if b1.button(" Books", width="stretch"):
        st.session_state.dash = "Books"
    if b2.button(" Voitures (Gaaraas)", width="stretch"):
        st.session_state.dash = "Voitures"
    if b3.button(" Motos & scooters (Dakar-Auto)", width="stretch"):
        st.session_state.dash = "Motos"
    if b4.button(" Bulletins climatologiques", width="stretch"):
        st.session_state.dash = "Bulletins"
    dash = st.session_state.dash

    if dash == "Books":
        df = load_csv("books_clean.csv")
        if df is None:
            st.warning("books_clean.csv introuvable dans data/.")
        else:
            k1, k2, k3 = st.columns(3)
            k1.metric("Livres", len(df))
            k2.metric("Prix moyen (£)", f"{df['price'].mean():.2f}")
            k3.metric("Note moyenne", f"{df['rating'].mean():.2f}")
            a, b = st.columns(2)
            a.plotly_chart(px.histogram(df, x="price", nbins=30, title="Distribution des prix (£)"), width="stretch")
            rating_counts = df["rating"].value_counts().sort_index().reset_index()
            rating_counts.columns = ["rating", "nombre"]
            b.plotly_chart(px.bar(rating_counts, x="rating", y="nombre", title="Répartition des notes"), width="stretch")
            cat = df["category"].value_counts().head(15).reset_index()
            cat.columns = ["category", "nombre"]
            st.plotly_chart(px.bar(cat, x="nombre", y="category", orientation="h", title="Top 15 des catégories"), width="stretch")
            st.plotly_chart(px.box(df, x="rating", y="price", title="Prix selon la note"), width="stretch")

    elif dash == "Voitures":
        df = load_csv("gaaraas_clean.csv")
        if df is None:
            st.warning("gaaraas_clean.csv introuvable dans data/.")
        else:
            k1, k2, k3 = st.columns(3)
            k1.metric("Annonces", len(df))
            k2.metric("Prix médian (FCFA)", f"{df['prix'].median():,.0f}")
            k3.metric("Kilométrage médian", f"{df['kilometrage'].median():,.0f}")
            a, b = st.columns(2)
            marques = df["marque"].value_counts().head(10).reset_index()
            marques.columns = ["marque", "nombre"]
            a.plotly_chart(px.bar(marques, x="marque", y="nombre", title="Top 10 des marques"), width="stretch")
            b.plotly_chart(px.pie(df, names="boite_vitesses", title="Boîte de vitesses"), width="stretch")
            st.plotly_chart(px.histogram(df, x="annee", title="Année des véhicules"), width="stretch")
            st.plotly_chart(px.scatter(df, x="kilometrage", y="prix", color="boite_vitesses", hover_data=["marque", "modele"], title="Prix selon le kilométrage"), width="stretch")

    elif dash == "Motos":
        df = load_csv("dakarauto_clean.csv")
        if df is None:
            st.warning("dakarauto_clean.csv introuvable dans data/.")
        else:
            k1, k2, k3 = st.columns(3)
            k1.metric("Annonces", len(df))
            k2.metric("Prix médian (FCFA)", f"{df['prix'].median():,.0f}")
            k3.metric("Kilométrage médian", f"{df['kilometrage'].median():,.0f}")
            a, b = st.columns(2)
            marques = df["marque"].value_counts().head(10).reset_index()
            marques.columns = ["marque", "nombre"]
            a.plotly_chart(px.bar(marques, x="marque", y="nombre", title="Top 10 des marques"), width="stretch")
            b.plotly_chart(px.pie(df, names="etat", title="Neuf / Occasion"), width="stretch")
            c, d = st.columns(2)
            c.plotly_chart(px.histogram(df, x="annee", title="Année des motos et scooters"), width="stretch")
            d.plotly_chart(px.pie(df, names="categorie", title="Motos / Scooters"), width="stretch")
            st.plotly_chart(px.scatter(df, x="kilometrage", y="prix", color="etat", hover_data=["marque", "modele"], title="Prix selon le kilométrage"), width="stretch")
            prop = df["proprietaire"].value_counts().head(10).reset_index()
            prop.columns = ["proprietaire", "annonces"]
            st.plotly_chart(px.bar(prop, x="annonces", y="proprietaire", orientation="h", title="Top 10 des vendeurs (propriétaires)"), width="stretch")

    else:
        df = load_csv("bulletins_clean.csv")
        if df is None:
            st.warning("bulletins_clean.csv introuvable dans data/.")
        else:
            df = df.copy()
            df["date"] = pd.to_datetime(dict(year=df["annee"], month=df["mois"], day=1))
            station = st.selectbox("Station", sorted(df["station"].unique()))
            d = df[df["station"] == station].sort_values("date")
            st.plotly_chart(px.line(d, x="date", y=["tmax_maxmax", "tmin_minmin"], markers=True, title=f"Températures extrêmes : {station}"), width="stretch")
            moy = df.groupby("station", as_index=False)["tmax_maxmax"].mean().sort_values("tmax_maxmax")
            st.plotly_chart(px.bar(moy, x="tmax_maxmax", y="station", orientation="h", title="Température maximale moyenne par station"), width="stretch")
