import json
import os
import io
import hmac
import zipfile
from urllib.parse import quote
import html
import base64
import re
from pathlib import Path
from datetime import datetime

import pandas as pd
import streamlit as st

try:
    import plotly.express as px
    PLOTLY_AVAILABLE = True
except ImportError:
    PLOTLY_AVAILABLE = False

# ============================================================
# AURIA - ALLIANCE UNIVERSITY RESEARCH INTELLIGENCE & ANALYTICS
# Dashboard Overview updated for Scopus + Web of Science + ORCID
# All dashboard operations are read-only.
# ============================================================

BASE_DIR = Path(__file__).resolve().parent
HEADER_IMAGE_PATH = BASE_DIR / "assets" / "alliance_header.png"
LOGO_PATH = BASE_DIR / "assets" / "alliance_logo.png"

MAROON = "#7A1226"
DARK_MAROON = "#3F0A14"
GOLD = "#C9A24D"
SOFT_GOLD = "#F6EEDB"
PAGE_BG = "#F7F6F3"
INK = "#1F2433"
MUTED = "#4B5563"
BORDER = "#D9D4CA"

# The app sets its own colours, so it looks the same in light or dark mode
# and does not depend on a config.toml file.
THEME = {
    "theme.base": "light",
    "theme.primaryColor": MAROON,
    "theme.backgroundColor": PAGE_BG,
    "theme.secondaryBackgroundColor": "#FFFFFF",
    "theme.textColor": INK,
    "theme.sidebar.backgroundColor": DARK_MAROON,
    "theme.sidebar.secondaryBackgroundColor": "#5C1B28",
    "theme.sidebar.textColor": "#FFFFFF",
    "theme.sidebar.primaryColor": "#E3BC62",
    "theme.sidebar.borderColor": "#A8707B",
}
theme_changed = False
for option, colour in THEME.items():
    try:
        if st.get_option(option) != colour:
            st._config.set_option(option, colour)
            theme_changed = True
    except Exception:  # older Streamlit versions do not know every option
        pass
if theme_changed:
    st.rerun()  # send the new colours to the browser straight away

st.set_page_config(
    page_title="AURIA | Alliance University",
    page_icon="📚",
    layout="wide",
    initial_sidebar_state="expanded"
)


# ============================================================
# DATABASE HELPERS
# ============================================================

# ============================================================
# NEON POSTGRESQL CONNECTION
# DATABASE_URL must be configured in Streamlit Cloud Secrets.
# ============================================================

from sqlalchemy import create_engine, text

DATABASE_URL = ""
try:
    DATABASE_URL = st.secrets.get("DATABASE_URL", "")
except Exception:
    DATABASE_URL = os.environ.get("DATABASE_URL", "")

if not DATABASE_URL:
    DATABASE_URL = os.environ.get("DATABASE_URL", "")

if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql://", 1)
if DATABASE_URL.startswith("postgresql://"):
    DATABASE_URL = DATABASE_URL.replace(
        "postgresql://", "postgresql+psycopg://", 1
    )


@st.cache_resource
def get_engine():
    if not DATABASE_URL:
        st.error(
            "DATABASE_URL is missing. Add the Neon connection string under "
            "Streamlit Cloud → Manage app → Settings → Secrets."
        )
        st.stop()
    return create_engine(
        DATABASE_URL,
        pool_pre_ping=True,
        connect_args={"sslmode": "require"},
    )


def get_connection():
    """Open a connection to the existing Neon PostgreSQL database."""
    return get_engine().connect()

def show_database_diagnostics():
    """Read-only Neon connection and key-table diagnostics; never changes data."""
    with st.expander("Database connection and data status", expanded=False):
        try:
            with get_connection() as conn:
                db_info = conn.execute(text(
                    "SELECT current_database(), current_schema()"
                )).one()
                st.success(
                    f"Neon connection successful · Database: {db_info[0]} · "
                    f"Schema: {db_info[1]}"
                )
                rows = conn.execute(text("""
                    SELECT table_name
                    FROM information_schema.tables
                    WHERE table_schema = 'public'
                      AND table_type = 'BASE TABLE'
                    ORDER BY table_name
                """)).fetchall()
                available = {row[0] for row in rows}
                key_tables = [
                    "publications", "authors", "publication_authors",
                    "scopus_document_index", "wos_documents",
                    "publication_sources", "faculty"
                ]
                counts = []
                for table_name in key_tables:
                    if table_name in available:
                        count = conn.execute(
                            text(f'SELECT COUNT(*) FROM "{table_name}"')
                        ).scalar_one()
                        counts.append({"Table": table_name, "Records": int(count)})
                    else:
                        counts.append({"Table": table_name, "Records": "Table not found"})
                st.dataframe(
                    pd.DataFrame(counts),
                    hide_index=True,
                    width="stretch"
                )
                st.caption(f"Public tables detected: {len(available)}. This check is read-only.")
        except Exception as exc:
            st.error("Neon database connection/check failed.")
            st.code(f"{type(exc).__name__}: {exc}")
            st.caption(
                "The connection string is not displayed. Check the DATABASE_URL "
                "secret and Neon role permissions if this error mentions authentication."
            )


@st.cache_data(ttl=60)
def get_tables():
    try:
        with get_connection() as conn:
            rows = conn.execute(text("""
                SELECT table_name
                FROM information_schema.tables
                WHERE table_schema = 'public'
                  AND table_type = 'BASE TABLE'
                ORDER BY table_name
            """)).fetchall()
        return [row[0] for row in rows]
    except Exception as exc:
        st.error(f"Could not read tables from Neon: {exc}")
        return []


@st.cache_data(ttl=60)
def get_columns(table_name):
    if table_name not in get_tables():
        return []
    try:
        with get_connection() as conn:
            rows = conn.execute(text("""
                SELECT column_name
                FROM information_schema.columns
                WHERE table_schema = 'public'
                  AND table_name = :table_name
                ORDER BY ordinal_position
            """), {"table_name": table_name}).fetchall()
        return [row[0] for row in rows]
    except Exception:
        return []


@st.cache_data(ttl=60)
def read_table(table_name, limit=None):
    if table_name not in get_tables():
        return pd.DataFrame()
    # The table name is selected from the public-schema table list above.
    sql = f'SELECT * FROM "{table_name}"'
    if limit is not None:
        sql += f" LIMIT {int(limit)}"
    try:
        with get_connection() as conn:
            return pd.read_sql_query(text(sql), conn)
    except Exception as exc:
        st.warning(f"Could not read table {table_name}: {exc}")
        return pd.DataFrame()


@st.cache_data(ttl=60)
def safe_count(table_name):
    if table_name not in get_tables():
        return 0
    try:
        with get_connection() as conn:
            result = conn.execute(
                text(f'SELECT COUNT(*) FROM "{table_name}"')
            ).scalar_one()
        return int(result or 0)
    except Exception:
        return 0


def find_column(df, candidates):
    if df.empty:
        return None
    lookup = {str(c).lower(): c for c in df.columns}
    for candidate in candidates:
        if candidate.lower() in lookup:
            return lookup[candidate.lower()]
    return None


def safe_text(value, default="Not available"):
    if value is None:
        return default
    try:
        if pd.isna(value):
            return default
    except (TypeError, ValueError):
        pass
    value = str(value).strip()
    return default if value.lower() in ("", "none", "nan", "null") else value


def safe_int(value, default=0):
    try:
        if pd.isna(value):
            return default
        return int(float(value))
    except (TypeError, ValueError):
        return default


def parse_json(value):
    if isinstance(value, (dict, list)):
        return value
    if value is None:
        return {}
    try:
        if pd.isna(value):
            return {}
    except (TypeError, ValueError):
        pass
    try:
        return json.loads(str(value))
    except Exception:
        return {}


def first_value(data, keys, default=None):
    if not isinstance(data, dict):
        return default
    for key in keys:
        value = data.get(key)
        if value is not None and str(value).strip():
            return value
    return default


def admin_password():
    try:
        value = st.secrets.get("ADMIN_PASSWORD", "")
    except Exception:  # no secrets.toml file
        value = ""
    return str(value or os.environ.get("AURIA_ADMIN_PASSWORD", ""))


def to_csv(df):
    # utf-8-sig so Excel shows non-English names correctly.
    return df.to_csv(index=False).encode("utf-8-sig")


def all_tables_zip():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for table in get_tables():
            archive.writestr(f"{table}.csv", to_csv(read_table(table)))
    return buffer.getvalue()


def bar_panel(title, data, label, value, horizontal=False, color=None):
    """Bar chart in a bordered panel. data has one row per label (and per color group)."""
    with st.container(border=True, key=f"panel_{title}"):
        section(title)
        if data.empty:
            st.info("No data for this selection.")
        elif PLOTLY_AVAILABLE:
            fig = px.bar(
                data, x=value if horizontal else label, y=label if horizontal else value,
                orientation="h" if horizontal else "v", color=color,
                text=None if color else value,
                color_discrete_sequence=[MAROON, GOLD, "#5B6B8C"]
            )
            fig.update_layout(
                height=340, plot_bgcolor="white", paper_bgcolor="white", bargap=0.3,
                font=dict(color=INK, size=14), margin=dict(l=10, r=10, t=24, b=10),
                legend=dict(title=None, orientation="h", y=1.12)
            )
            fig.update_xaxes(title=None, gridcolor=BORDER, showgrid=horizontal, automargin=True)
            fig.update_yaxes(title=None, gridcolor=BORDER, showgrid=not horizontal, automargin=True)
            if horizontal:
                fig.update_yaxes(type="category", autorange="reversed", automargin=True)
            else:
                fig.update_xaxes(type="category", categoryorder="category ascending")
            st.plotly_chart(fig, width="stretch", theme=None, key=f"chart_{title}")
        else:
            st.bar_chart(data, x=label, y=value, color=color)


def year_counts(df):
    col = find_column(df, ["publication_year", "year", "publish_year", "cover_date"])
    if not col:
        return pd.DataFrame(columns=["Year", "Documents"])
    years = pd.to_numeric(df[col].astype(str).str[:4], errors="coerce").dropna().astype(int)
    counts = years.value_counts().sort_index()
    return pd.DataFrame({"Year": counts.index, "Documents": counts.values})


def doi_link(value):
    doi = normalized_identifier(value)
    return f"https://doi.org/{quote(doi, safe='/():;')}" if doi.startswith("10.") else None


def publication_table(df):
    wanted = [
        ("Title", ["title", "document_title"]),
        ("Year", ["publication_year", "year", "cover_date"]),
        ("Journal / Source", ["publication_name", "journal_name", "journal", "source_title"]),
        ("Type", ["document_type", "publication_type"]),
        ("Citations", ["citation_count", "citedby_count", "cited_by_count", "times_cited"]),
    ]
    table = pd.DataFrame(index=df.index)
    for heading, names in wanted:
        col = find_column(df, names)
        if col:
            table[heading] = df[col]
    doi_col = find_column(df, ["doi", "prism_doi", "document_doi"])
    if doi_col:
        table["DOI Link"] = df[doi_col].apply(doi_link)
    if df.empty:
        st.info("No publications match these filters.")
        return
    st.dataframe(
        table, hide_index=True, width="stretch", height=460,
        column_config={
            "Title": st.column_config.TextColumn("Title", width="large"),
            "DOI Link": st.column_config.LinkColumn("DOI Link", display_text=r"https://doi\.org/(.*)"),
        }
    )
    if not doi_col:
        st.caption("DOI links are unavailable: the publications table has no DOI column.")


def logo_b64():
    if LOGO_PATH.exists():
        try:
            return base64.b64encode(LOGO_PATH.read_bytes()).decode()
        except Exception:
            return ""
    return ""


def initials(name):
    parts = [p for p in str(name).replace(",", " ").split() if p]
    if not parts:
        return "?"
    if len(parts) == 1:
        return parts[0][0].upper()
    return (parts[0][0] + parts[-1][0]).upper()


# ============================================================
# SCOPUS AUTHOR PROFILE HELPERS (existing profile page)
# ============================================================

def get_affiliation_details(raw):
    affiliation = "Not available"
    affiliation_id = "Not available"
    country = "Not available"
    current = raw.get("affiliation-current", {}) if isinstance(raw, dict) else {}
    if isinstance(current, list):
        current = current[0] if current else {}
    if isinstance(current, dict):
        affiliation = safe_text(current.get("affiliation-name"), affiliation)
        affiliation_id = safe_text(current.get("affiliation-id"), affiliation_id)
        country = safe_text(current.get("affiliation-country"), country)
    if affiliation == "Not available":
        affiliations = raw.get("affiliation", []) if isinstance(raw, dict) else []
        if isinstance(affiliations, dict):
            affiliations = [affiliations]
        if isinstance(affiliations, list) and affiliations and isinstance(affiliations[0], dict):
            a = affiliations[0]
            affiliation = safe_text(a.get("affiliation-name"), affiliation)
            affiliation_id = safe_text(a.get("affiliation-id"), affiliation_id)
            country = safe_text(a.get("affiliation-country"), country)
    return affiliation, affiliation_id, country


def prepare_scopus_profiles(source_df):
    if source_df.empty:
        return pd.DataFrame()
    prepared = []
    for _, row in source_df.iterrows():
        raw = parse_json(row.get("raw_json"))
        if not isinstance(raw, dict):
            raw = {}
        preferred = raw.get("preferred-name", {})
        if not isinstance(preferred, dict):
            preferred = {}
        given_name = safe_text(row.get("given_name"), "")
        if not given_name:
            given_name = safe_text(preferred.get("given-name"), "")
        surname = safe_text(row.get("surname"), "")
        if not surname:
            surname = safe_text(preferred.get("surname"), "")
        author_name = safe_text(row.get("author_name"), "")
        if not author_name:
            author_name = safe_text(preferred.get("indexed-name"), "")
        if not author_name:
            author_name = f"{given_name} {surname}".strip()
        author_name = author_name or "Name unavailable"
        author_id = safe_text(row.get("scopus_author_id"), "")
        if not author_id:
            author_id = str(raw.get("dc:identifier", "")).replace("AUTHOR_ID:", "")
        affiliation, affiliation_id, country = get_affiliation_details(raw)
        affiliation = safe_text(row.get("affiliation_name"), affiliation)
        affiliation_id = safe_text(row.get("affiliation_id"), affiliation_id)
        orcid = raw.get("orcid", "")
        if isinstance(orcid, dict):
            orcid = first_value(orcid, ["$", "value", "uri"], "")
        orcid = safe_text(orcid, "").strip("[] ")
        subjects = raw.get("subject-area", [])
        if isinstance(subjects, dict):
            subjects = [subjects]
        subject_names = []
        for subject in subjects if isinstance(subjects, list) else []:
            if isinstance(subject, dict):
                name = subject.get("$")
                if name and name not in subject_names:
                    subject_names.append(name)
        profile_url = (
            f"https://www.scopus.com/authid/detail.uri?authorId={author_id}"
            if author_id else ""
        )
        prepared.append({
            "author_name": author_name,
            "scopus_author_id": author_id,
            "given_name": given_name,
            "surname": surname,
            "affiliation_name": affiliation,
            "affiliation_id": affiliation_id,
            "country": country,
            "orcid": orcid,
            "document_count": safe_int(raw.get("document-count"), 0),
            "subject_areas": ", ".join(subject_names),
            "profile_url": profile_url,
            "raw_json": raw
        })
    result = pd.DataFrame(prepared)
    if "scopus_author_id" in result.columns:
        result = result.drop_duplicates(subset=["scopus_author_id"], keep="first")
    return result.reset_index(drop=True)


def get_author_metrics(author_id):
    metrics = read_table("scopus_author_metrics")
    if metrics.empty:
        return None
    id_col = find_column(metrics, ["scopus_author_id", "author_id", "authid", "scopus_id"])
    if not id_col:
        return None
    matched = metrics[metrics[id_col].astype(str) == str(author_id)]
    return None if matched.empty else matched.iloc[0]


def get_metric_value(row, candidates):
    if row is None:
        return None
    for candidate in candidates:
        if candidate in row.index and pd.notna(row[candidate]):
            return row[candidate]
    return None


def get_author_publications(author_id):
    publications_df = read_table("publications")
    index_df = read_table("scopus_document_index")
    sync_df = read_table("scopus_author_publication_sync")
    if sync_df.empty:
        return pd.DataFrame()
    sync_id_col = find_column(sync_df, ["scopus_author_id", "author_id", "authid", "scopus_id"])
    if not sync_id_col:
        return pd.DataFrame()
    matched = sync_df[sync_df[sync_id_col].astype(str) == str(author_id)]
    if matched.empty:
        return pd.DataFrame()
    pub_col = find_column(matched, ["publication_id", "pub_id"])
    if pub_col and not publications_df.empty and "publication_id" in publications_df.columns:
        ids = matched[pub_col].dropna().astype(str).unique()
        result = publications_df[publications_df["publication_id"].astype(str).isin(ids)].copy()
        if not result.empty:
            return result
    eid_col = find_column(matched, ["eid", "scopus_eid"])
    index_eid_col = find_column(index_df, ["eid", "scopus_eid"])
    if eid_col and index_eid_col and not index_df.empty:
        eids = matched[eid_col].dropna().astype(str).unique()
        return index_df[index_df[index_eid_col].astype(str).isin(eids)].copy()
    return pd.DataFrame()


# ============================================================
# UNIFIED OVERVIEW METRICS
# ============================================================

def normalized_identifier(value):
    value = safe_text(value, "")
    if not value:
        return ""
    value = value.strip().lower()
    value = re.sub(r"^https?://(dx\.)?doi\.org/", "", value)
    value = re.sub(r"^doi:\s*", "", value)
    return value.strip().rstrip(" .;,")


def row_first(row, candidates):
    for c in candidates:
        if c in row.index:
            v = safe_text(row[c], "")
            if v:
                return v
    return ""


def source_document_keys(table_name, source_name):
    """Return DOI-first unique keys for a source table, with source ID fallback."""
    df = read_table(table_name)
    if df.empty:
        return set()
    doi_col = find_column(df, ["doi", "prism_doi", "document_doi", "doi_value"])
    id_col = find_column(df, [
        "eid", "scopus_eid", "uid", "wos_uid", "orcid_put_code",
        "put_code", "work_id", "source_record_id", "id"
    ])
    title_col = find_column(df, ["title", "document_title", "work_title"])
    keys = set()
    for _, row in df.iterrows():
        doi = normalized_identifier(row[doi_col]) if doi_col else ""
        if doi:
            keys.add("doi:" + doi)
            continue
        source_id = safe_text(row[id_col], "") if id_col else ""
        if source_id:
            keys.add(f"{source_name.lower()}:{source_id}")
            continue
        title = normalized_identifier(row[title_col]) if title_col else ""
        if title:
            keys.add(f"title:{title}")
    return keys


def get_overview_metrics(publications_df, authors_df, sources_df, scopus_df,
                         wos_df, orcid_works_df, orcid_profiles_df):
    # Canonical publication table is included once. Source tables are used to
    # identify additional records, but DOI keys deduplicate across providers.
    document_keys = set()
    if not publications_df.empty:
        doi_col = find_column(publications_df, ["doi", "prism_doi", "document_doi"])
        id_col = find_column(publications_df, ["publication_id", "id"])
        title_col = find_column(publications_df, ["title", "document_title"])
        for _, row in publications_df.iterrows():
            doi = normalized_identifier(row[doi_col]) if doi_col else ""
            if doi:
                document_keys.add("doi:" + doi)
            else:
                pid = safe_text(row[id_col], "") if id_col else ""
                title = normalized_identifier(row[title_col]) if title_col else ""
                if pid:
                    document_keys.add("publication:" + pid)
                elif title:
                    document_keys.add("title:" + title)

    for table_name, source_name, df in [
        ("scopus_document_index", "Scopus", scopus_df),
        ("wos_documents", "Web of Science", wos_df),
        ("orcid_works", "ORCID", orcid_works_df),
    ]:
        if df.empty:
            continue
        doi_col = find_column(df, ["doi", "prism_doi", "document_doi"])
        id_col = find_column(df, [
            "eid", "scopus_eid", "uid", "wos_uid", "put_code",
            "orcid_put_code", "work_id", "id"
        ])
        title_col = find_column(df, ["title", "document_title", "work_title"])
        for _, row in df.iterrows():
            doi = normalized_identifier(row[doi_col]) if doi_col else ""
            if doi:
                document_keys.add("doi:" + doi)
            else:
                sid = safe_text(row[id_col], "") if id_col else ""
                if sid:
                    document_keys.add(f"{source_name.lower()}:{sid}")
                else:
                    title = normalized_identifier(row[title_col]) if title_col else ""
                    if title:
                        document_keys.add("title:" + title)

    # Count unique authors from the canonical authors table. Do not add profile
    # candidates by name: profile records are not guaranteed to be distinct people.
    author_id_col = find_column(authors_df, ["author_id", "id"])
    author_count = (
        int(authors_df[author_id_col].nunique())
        if author_id_col and not authors_df.empty else len(authors_df)
    )

    source_names = set()
    source_col = find_column(sources_df, ["source_name", "database", "source"])
    if source_col and not sources_df.empty:
        source_names = {
            str(x).strip().lower()
            for x in sources_df[source_col].dropna().unique()
            if str(x).strip()
        }
    # Include the three provider datasets if they contain records.
    if not scopus_df.empty:
        source_names.add("scopus")
    if not wos_df.empty:
        source_names.add("web of science")
    if not orcid_works_df.empty or not orcid_profiles_df.empty:
        source_names.add("orcid")

    # Cross-provider duplicates: count source rows sharing a DOI, beyond the
    # first occurrence. This is a transparent estimate, not a destructive merge.
    doi_occurrences = {}
    for df in [publications_df, scopus_df, wos_df, orcid_works_df]:
        if df.empty:
            continue
        doi_col = find_column(df, ["doi", "prism_doi", "document_doi"])
        if doi_col:
            for value in df[doi_col].dropna().tolist():
                doi = normalized_identifier(value)
                if doi:
                    doi_occurrences[doi] = doi_occurrences.get(doi, 0) + 1
    duplicate_dois = sum(1 for count in doi_occurrences.values() if count > 1)

    return {
        "documents": len(document_keys),
        "authors": author_count,
        "sources": len(source_names),
        "duplicate_dois": duplicate_dois,
    }


def provider_citation_total(df):
    if df.empty:
        return None
    col = find_column(df, ["citation_count", "citedby_count", "cited_by_count", "times_cited"])
    if not col:
        return None
    return int(pd.to_numeric(df[col], errors="coerce").fillna(0).sum())


def provider_author_count(df, candidates):
    if df.empty:
        return 0
    col = find_column(df, candidates)
    if col:
        return int(df[col].dropna().astype(str).nunique())
    return 0


# ============================================================
# LOAD DATA
# ============================================================

@st.cache_data(ttl=60)
def load_dashboard_data():
    return {
        "publications": read_table("publications"),
        "faculty": read_table("faculty"),
        "authors": read_table("authors"),
        "publication_authors": read_table("publication_authors"),
        "sources": read_table("publication_sources"),
        "scopus_index": read_table("scopus_document_index"),
        "candidates": read_table("candidate_author_profiles"),
        "citation_history": read_table("citation_history"),
        "wos_documents": read_table("wos_documents"),
        "orcid_profiles": read_table("orcid_profiles"),
        "orcid_works": read_table("orcid_works"),
        "scopus_author_metrics": read_table("scopus_author_metrics"),
    }


data = load_dashboard_data()
publications = data["publications"]
faculty = data["faculty"]
authors = data["authors"]
publication_authors = data["publication_authors"]
sources = data["sources"]
scopus_index = data["scopus_index"]
candidates = data["candidates"]
citation_history = data["citation_history"]
wos_documents = data["wos_documents"]
orcid_profiles = data["orcid_profiles"]
orcid_works = data["orcid_works"]
scopus_author_metrics = data["scopus_author_metrics"]
scopus_profiles = prepare_scopus_profiles(candidates)


# ============================================================
# SIDEBAR FILTER HELPERS
# Filters only change what is displayed. An empty selection means "All".
# ============================================================

YEAR_COLS = ["publication_year", "year", "publish_year", "cover_date"]
TITLE_COLS = ["title", "document_title", "work_title"]
TYPE_COLS = ["document_type", "publication_type", "work_type"]
DOI_COLS = ["doi", "prism_doi", "document_doi", "doi_value", "external_doi", "di"]
JOURNAL_COLS = ["publication_name", "journal_name", "journal", "source_title"]
CITATION_COLS = ["citation_count", "citedby_count", "cited_by_count", "times_cited"]
SOURCE_COLS = ["source_name", "database", "source"]


def fkey(name):
    # Changing the version number gives every filter widget a fresh (empty) state.
    return f"flt_{st.session_state.get('filter_version', 0)}_{name}"


def reset_filters():
    st.session_state["filter_version"] = st.session_state.get("filter_version", 0) + 1


def years_of(df):
    col = find_column(df, YEAR_COLS)
    if not col:
        return None
    return pd.to_numeric(df[col].astype(str).str[:4], errors="coerce")


def options_of(frames, candidates):
    values = set()
    for df in frames:
        col = find_column(df, candidates)
        if col:
            values.update(str(v).strip() for v in df[col].dropna() if str(v).strip())
    return sorted(values, key=str.lower)


def year_filter(frames):
    """Year slider. Returns None when the full range is selected."""
    found = [y.dropna() for y in (years_of(df) for df in frames) if y is not None]
    found = [y for y in found if not y.empty]
    if not found:
        return None
    low = int(min(y.min() for y in found))
    high = int(max(y.max() for y in found))
    if low == high:
        st.caption(f"Publication year: {low}")
        return None
    chosen = st.slider("Publication year", low, high, (low, high), key=fkey("years"))
    return None if chosen == (low, high) else chosen


def apply_filters(df, f, name, skipped):
    """Apply the publication filters to a table. Filters it cannot support are recorded."""
    if df.empty:
        return df
    mask = pd.Series(True, index=df.index)
    if f.get("years"):
        years = years_of(df)
        if years is None:
            skipped.append(f"year ({name})")
        else:
            mask &= years.between(*f["years"])
    for key, label, candidates in [("types", "document type", TYPE_COLS),
                                   ("journals", "journal", JOURNAL_COLS)]:
        if f.get(key):
            col = find_column(df, candidates)
            if col:
                mask &= df[col].astype(str).str.strip().isin(f[key])
            else:
                skipped.append(f"{label} ({name})")
    if f.get("title"):
        col = find_column(df, TITLE_COLS)
        if col:
            mask &= df[col].fillna("").astype(str).str.contains(f["title"], case=False, regex=False)
        else:
            skipped.append(f"title keyword ({name})")
    if f.get("doi_only"):
        col = find_column(df, DOI_COLS)
        if col:
            mask &= df[col].apply(lambda x: bool(normalized_identifier(x))).astype(bool)
        else:
            skipped.append(f"DOI ({name})")
    if f.get("min_citations"):
        col = find_column(df, CITATION_COLS)
        if col:
            mask &= pd.to_numeric(df[col], errors="coerce").fillna(0) >= f["min_citations"]
        else:
            skipped.append(f"citations ({name})")
    return df[mask]


def render_filters(page):
    """Draw the filters for the current page in the sidebar and return the selections."""
    f = {}
    if page == "Dashboard Overview":
        frames = [publications, scopus_index, wos_documents, orcid_works]
        f["sources"] = st.multiselect("Source", ["Scopus", "Web of Science", "ORCID"],
                                      placeholder="All sources", key=fkey("sources"))
        f["years"] = year_filter(frames)
        f["types"] = st.multiselect("Document type", options_of(frames, TYPE_COLS),
                                    placeholder="All types", key=fkey("types"))
        f["title"] = st.text_input("Title keyword", placeholder="e.g. machine learning",
                                   key=fkey("title")).strip()
        f["doi_only"] = st.checkbox("Only records with DOI", key=fkey("doi"))
    elif page == "Publications":
        f["title"] = st.text_input("Title keyword", placeholder="e.g. machine learning",
                                   key=fkey("title")).strip()
        f["years"] = year_filter([publications])
        f["types"] = st.multiselect("Document type", options_of([publications], TYPE_COLS),
                                    placeholder="All types", key=fkey("types"))
        f["journals"] = st.multiselect("Journal / source", options_of([publications], JOURNAL_COLS),
                                       placeholder="All journals", key=fkey("journals"))
        if find_column(publications, CITATION_COLS):
            f["min_citations"] = st.number_input("Minimum citations", 0, step=1, key=fkey("cites"))
        f["doi_only"] = st.checkbox("Only records with DOI", key=fkey("doi"))
    elif page == "Scopus Author Profiles" and not scopus_profiles.empty:
        p = scopus_profiles
        known = lambda col: sorted({v for v in p[col] if v and v != "Not available"}, key=str.lower)
        f["search"] = st.text_input("Name or Scopus ID", placeholder="Search authors",
                                    key=fkey("search")).strip()
        f["affiliations"] = st.multiselect("Affiliation", known("affiliation_name"),
                                           placeholder="All affiliations", key=fkey("aff"))
        f["countries"] = st.multiselect("Country", known("country"),
                                        placeholder="All countries", key=fkey("country"))
        subjects = sorted({s.strip() for v in p["subject_areas"] for s in str(v).split(",") if s.strip()})
        f["subjects"] = st.multiselect("Subject area", subjects,
                                       placeholder="All subjects", key=fkey("subjects"))
        f["min_docs"] = st.number_input("Minimum documents", 0, step=1, key=fkey("mindocs"))
        f["only_orcid"] = st.checkbox("Only with ORCID", key=fkey("orcid"))
    elif page in ("Journals & Sources", "Citation Analysis"):
        frame = sources if page == "Journals & Sources" else citation_history
        f["sources"] = st.multiselect("Source", options_of([frame], SOURCE_COLS),
                                      placeholder="All sources", key=fkey("src"))
    else:
        return f
    st.button("Reset filters", on_click=reset_filters, width="stretch", key="reset_filters")
    return f


def show_active_filters(f):
    names = {"sources": "Source", "years": "Years", "types": "Type", "journals": "Journal",
             "title": "Title", "doi_only": "With DOI", "min_citations": "Min citations",
             "search": "Search", "affiliations": "Affiliation", "countries": "Country",
             "subjects": "Subject", "min_docs": "Min documents", "only_orcid": "With ORCID"}
    chips = ""
    for key, value in f.items():
        if not value:
            continue
        if value is True:
            label = names[key]
        elif key == "years":
            label = f"{names[key]}: {value[0]}–{value[1]}"
        elif isinstance(value, list):
            shown = ", ".join(value[:2]) + (f" +{len(value) - 2}" if len(value) > 2 else "")
            label = f"{names[key]}: {shown}"
        else:
            label = f"{names[key]}: {value}"
        chips += f'<span class="chip">{html.escape(label)}</span>'
    if chips:
        st.markdown(f'<div class="active-filters">{chips}</div>', unsafe_allow_html=True)


def report_skipped(skipped):
    if skipped:
        st.caption("Filter not applied where the table has no such column: " + ", ".join(sorted(set(skipped))) + ".")


# ============================================================
# UI HELPERS AND STYLING
# ============================================================

def kpi_row(cards):
    # A single CSS grid, so cards wrap cleanly and stay equal height.
    items = "".join(
        '<div class="kpi-card"><div class="kpi-top">'
        f'<span class="kpi-label">{html.escape(str(label))}</span>'
        f'<span class="kpi-icon" aria-hidden="true">{icon}</span></div>'
        f'<div class="kpi-value">{html.escape(str(value))}</div>'
        f'<div class="kpi-note">{html.escape(str(note))}</div></div>'
        for label, value, note, icon in cards
    )
    st.markdown(f'<div class="kpi-grid">{items}</div>', unsafe_allow_html=True)


def page_title(title, subtitle=""):
    st.markdown(f'<div class="page-title">{html.escape(title)}</div>', unsafe_allow_html=True)
    if subtitle:
        st.markdown(f'<div class="page-sub">{html.escape(subtitle)}</div>', unsafe_allow_html=True)


def section(title):
    st.markdown(f'<div class="section-title">{html.escape(title)}</div>', unsafe_allow_html=True)


st.markdown(
    f"""
    <style>
    @import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&family=Source+Serif+4:wght@600;700&display=swap');
    :root {{ --head:84px; }}
    .stApp {{ background:{PAGE_BG}; color:{INK}; font-family:'Inter',sans-serif; }}
    .stApp p, .stApp label, .stApp input, .stApp button {{ font-family:'Inter',sans-serif; }}
    #MainMenu, footer, [data-testid="stToolbarActions"], [data-testid="stAppDeployButton"], [data-testid="stDecoration"] {{ display:none !important; }}
    header[data-testid="stHeader"] {{ background:transparent; top:var(--head); height:2.75rem; pointer-events:none; }}
    header[data-testid="stHeader"] button {{ pointer-events:auto; }}
    .block-container {{ padding:calc(var(--head) + 28px) 2.2rem 2rem !important; max-width:1440px !important; }}

    /* Header */
    .hero {{ position:fixed; inset:0 0 auto 0; height:var(--head); box-sizing:border-box; z-index:999990; background:#fff; border-bottom:3px solid {GOLD}; padding:10px 24px; display:flex; align-items:center; justify-content:space-between; gap:16px; box-shadow:0 1px 10px rgba(31,36,51,.07); }}
    .hero-banner {{ display:block; max-height:60px; max-width:100%; object-fit:contain; }}
    .hero-name {{ font-family:'Source Serif 4',serif; color:{MAROON}; font-size:22px; font-weight:700; }}
    .hero-title {{ text-align:right; white-space:nowrap; }}
    .hero-title b {{ font-family:'Source Serif 4',serif; color:{MAROON}; font-size:24px; letter-spacing:.1em; }}
    .hero-title span {{ display:block; color:{MUTED}; font-size:12px; }}

    /* Left panel: navigation on top, filters below */
    [data-testid="stSidebar"] {{ background:{DARK_MAROON}; top:var(--head); height:calc(100vh - var(--head)); }}
    [data-testid="stSidebar"] [data-testid="stVerticalBlock"] {{ gap:7px; }}
    [data-testid="stSidebar"] [data-testid="stSidebarHeader"] {{ height:2.5rem; padding-top:6px; padding-bottom:0; margin-bottom:0; }}
    [data-testid="stSidebarCollapseButton"] {{ visibility:visible !important; }}
    [data-testid="stSidebarCollapseButton"] button, [data-testid="stSidebarCollapseButton"] span {{ color:#fff !important; }}
    /* Button that reopens a closed panel */
    [data-testid="stExpandSidebarButton"], [data-testid="stSidebarCollapsedControl"] button {{ background:{MAROON} !important; border-radius:8px; width:44px; height:36px; box-shadow:0 2px 8px rgba(31,36,51,.3); }}
    [data-testid="stExpandSidebarButton"] *, [data-testid="stSidebarCollapsedControl"] button * {{ color:#fff !important; }}
    [data-testid="stSidebar"] [class*="st-key-nav_"] button {{ width:100%; min-height:44px; justify-content:flex-start; padding:0 14px; border:0; border-radius:10px; background:transparent; box-shadow:none; }}
    [data-testid="stSidebar"] [class*="st-key-nav_"] button > div {{ justify-content:flex-start; width:100%; }}
    [data-testid="stSidebar"] [class*="st-key-nav_"] button p {{ font-size:15px; font-weight:500; color:#fff; }}
    [data-testid="stSidebar"] [class*="st-key-nav_"] button:hover {{ background:rgba(255,255,255,.12); }}
    [data-testid="stSidebar"] [class*="st-key-nav_"] button[kind="primary"] {{ background:{GOLD}; }}
    [data-testid="stSidebar"] [class*="st-key-nav_"] button[kind="primary"] p {{ color:{DARK_MAROON}; font-weight:700; }}
    [data-testid="stSidebar"] label p {{ font-size:14px; font-weight:600; color:#fff; }}
    [data-testid="stSidebar"] .st-key-reset_filters button {{ background:#fff; border:0; border-radius:10px; margin-top:8px; min-height:42px; }}
    [data-testid="stSidebar"] .st-key-reset_filters button p {{ color:{MAROON}; font-weight:700; }}
    .side-brand {{ text-align:center; padding-bottom:12px; margin-bottom:14px; border-bottom:1px solid rgba(255,255,255,.2); }}
    .side-logo {{ width:64px; height:64px; border-radius:50%; background:#fff; padding:6px; object-fit:contain; }}
    .side-brand small {{ display:block; margin-top:6px; font-size:13px; color:#F4E9EB; }}
    .side-heading {{ font-size:17px; font-weight:700; color:#E3BC62; border-top:1px solid rgba(255,255,255,.2); padding:14px 0 8px; margin-top:8px; }}
    [data-testid="stSidebar"] [data-testid="stCaptionContainer"] p {{ color:#E8D5D9; }}
    .active-filters {{ margin:-4px 0 8px; }}

    /* Headings */
    .page-title {{ border-left:4px solid {GOLD}; padding-left:12px; font-family:'Source Serif 4',serif; font-size:30px; font-weight:700; color:{INK}; }}
    .page-sub {{ color:{MUTED}; font-size:16px; margin:2px 0 12px 16px; max-width:75ch; }}
    .section-title {{ font-size:17px; font-weight:700; color:{INK}; margin:4px 0; }}

    /* KPI cards */
    .kpi-grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(190px,1fr)); gap:14px; margin:6px 0 10px; }}
    .kpi-card {{ background:#fff; border:1px solid {BORDER}; border-top:3px solid {MAROON}; border-radius:14px; padding:16px 18px; box-shadow:0 2px 10px rgba(31,36,51,.05); }}
    .kpi-top {{ display:flex; justify-content:space-between; align-items:center; gap:8px; }}
    .kpi-label {{ color:{INK}; font-size:14px; font-weight:600; }}
    .kpi-icon {{ background:{SOFT_GOLD}; border-radius:8px; padding:4px 7px; font-size:15px; }}
    .kpi-value {{ color:{MAROON}; font-size:34px; font-weight:700; font-variant-numeric:tabular-nums; margin-top:4px; }}
    .kpi-note {{ color:{MUTED}; font-size:13px; }}

    /* Panels, tabs, inputs */
    [data-testid="stVerticalBlockBorderWrapper"], [data-testid="stMetric"] {{ background:#fff; border-color:{BORDER}; border-radius:14px; }}
    [data-testid="stMetric"] {{ border:1px solid {BORDER}; padding:12px 14px; }}
    [data-testid="stMetricValue"] {{ color:{MAROON}; font-size:22px; }}
    .stTabs [data-baseweb="tab-list"] {{ gap:24px; border-bottom:1px solid {BORDER}; }}
    .stTabs [data-baseweb="tab"] {{ padding:10px 2px; background:transparent; }}
    .stTabs [role="tab"] p {{ color:{INK}; font-size:15px; font-weight:600; }}
    .stTabs [role="tab"][aria-selected="true"] p {{ color:{MAROON}; font-weight:700; }}
    .stTabs [data-baseweb="tab-highlight"] {{ background:{MAROON}; height:3px; }}
    .block-container .stButton button, .stDownloadButton button, .stLinkButton a {{ background:#fff; color:{MAROON}; border:1px solid {MAROON}; border-radius:8px; font-weight:600; }}
    .block-container .stButton button:hover, .stDownloadButton button:hover, .stLinkButton a:hover {{ background:{MAROON}; color:#fff; }}
    .stDownloadButton button:hover p, .block-container .stButton button:hover p, .stLinkButton a:hover p {{ color:#fff; }}

    [class*="st-key-panel_"] {{ background:#fff; border-radius:14px; box-shadow:0 2px 10px rgba(31,36,51,.05); }}

    /* Author profile */
    .profile-card {{ background:#fff; border:1px solid {BORDER}; border-radius:12px; padding:22px; margin:6px 0 16px; display:flex; gap:20px; flex-wrap:wrap; }}
    .avatar {{ width:68px; height:68px; border-radius:50%; background:{MAROON}; color:#fff; font-size:23px; font-weight:700; display:flex; align-items:center; justify-content:center; }}
    .profile-body {{ flex:1; min-width:240px; }}
    .profile-name {{ font-family:'Source Serif 4',serif; color:{MAROON}; font-size:24px; font-weight:700; }}
    .profile-meta {{ color:{MUTED}; font-size:13px; margin-top:4px; }}
    .chip {{ display:inline-block; background:{SOFT_GOLD}; color:{MAROON}; border-radius:999px; padding:3px 11px; font-size:12px; margin:8px 6px 0 0; }}
    .notice {{ background:#FFF8E6; border-left:3px solid {GOLD}; color:#6B5009; padding:8px 12px; font-size:12px; margin-top:12px; }}
    .footer {{ text-align:center; color:{MUTED}; font-size:12px; padding-top:20px; border-top:1px solid {BORDER}; margin-top:36px; }}
    @media (max-width:800px) {{
        :root {{ --head:70px; }}
        .hero {{ padding:8px 12px; }}
        .hero-banner {{ max-height:44px; max-width:60vw; }}
        .hero-title span {{ display:none; }}
        .block-container {{ padding-left:1rem !important; padding-right:1rem !important; }}
    }}
    </style>
    """,
    unsafe_allow_html=True
)


# ============================================================
# HEADER / FOOTER
# ============================================================

def show_header():
    if HEADER_IMAGE_PATH.exists():
        image_html = f'<img class="hero-banner" src="data:image/png;base64,{base64.b64encode(HEADER_IMAGE_PATH.read_bytes()).decode()}">'
    else:
        image_html = '<div class="hero-name">Alliance University</div>'
    st.markdown(
        f"""
        <div class="hero">
            <div>{image_html}</div>
            <div class="hero-title">
                <b>AURIA</b>
                <span>Central Library · {datetime.now().strftime("%d %b %Y")}</span>
            </div>
        </div>
        """,
        unsafe_allow_html=True
    )

def show_footer():
    st.markdown(
        """
        <div class="footer">
            <b>AURIA</b> · Alliance University Central Library · Bengaluru<br>
            Research Intelligence &amp; Analytics Dashboard
        </div>
        """,
        unsafe_allow_html=True
    )


# ============================================================
# SIDEBAR NAVIGATION
# ============================================================

show_header()

with st.sidebar:
    b64 = logo_b64()
    logo_block = (
        f'<img class="side-logo" src="data:image/png;base64,{b64}">'
        if b64 else
        '<div class="side-logo-fallback">ALLIANCE<br>UNIVERSITY</div>'
    )
    st.markdown(
        f'<div class="side-brand">{logo_block if b64 else ""}<small>Research Intelligence &amp; Analytics</small></div>',
        unsafe_allow_html=True
    )
    NAV_ITEMS = [
        ("🏠", "Dashboard Overview"),
        ("👤", "Scopus Author Profiles"),
        ("📄", "Publications"),
        ("📚", "Journals & Sources"),
        ("📈", "Citation Analysis"),
        ("🔐", "Admin Dashboard"),
        ("ℹ️", "About AURIA"),
    ]
    if "page" not in st.session_state:
        st.session_state["page"] = NAV_ITEMS[0][1]
    for icon, name in NAV_ITEMS:
        active = st.session_state["page"] == name
        clicked = st.button(
            f"{icon}  {name}", key=f"nav_{name}",
            type="primary" if active else "secondary",
            width="stretch"
        )
        if clicked and not active:
            st.session_state["page"] = name
            st.rerun()
    page = st.session_state["page"]
    if page not in ("Admin Dashboard", "About AURIA"):
        st.markdown('<div class="side-heading">Filters</div>', unsafe_allow_html=True)
    filters = render_filters(page)
    st.markdown("---")
    st.caption("ALLIANCE UNIVERSITY")
    st.caption("Central Library · Bengaluru")


# ============================================================
# 1. DASHBOARD OVERVIEW - FOUR KPI ROWS
# ============================================================

if page == "Dashboard Overview":
    page_title(
        "Research Performance Overview",
        "Explore institutional research records by source. DOI is used as the preferred cross-source document matching key."
    )

    show_active_filters(filters)
    picked = filters.get("sources") or ["Scopus", "Web of Science", "ORCID"]
    all_sources = not filters.get("sources")
    filtering = any(filters.values())
    skipped = []
    empty = pd.DataFrame()
    scopus_view = apply_filters(scopus_index, filters, "Scopus", skipped) if "Scopus" in picked else empty
    wos_view = apply_filters(wos_documents, filters, "Web of Science", skipped) if "Web of Science" in picked else empty
    orcid_view = apply_filters(orcid_works, filters, "ORCID", skipped) if "ORCID" in picked else empty
    # The canonical table is not split by provider, so it is left out when sources are picked.
    pubs_view = apply_filters(publications, filters, "publications", skipped) if all_sources else empty

    overall = get_overview_metrics(
        pubs_view, authors, empty if filtering else sources, scopus_view,
        wos_view, orcid_view, empty if filtering else orcid_profiles
    )
    report_skipped(skipped)

    tab_overview, tab_scopus, tab_wos, tab_orcid, tab_other = st.tabs([
        "Overview", "Scopus", "Web of Science", "ORCID", "Other Sources"
    ])

    with tab_overview:
        section("Overall Research Overview")
        kpi_row([
            ("Total Unique Documents", f"{overall['documents']:,}", "DOI-first cross-source count", "📄"),
            ("Total Authors", f"{overall['authors']:,}", "All records (not filtered)" if filtering else "Canonical author records", "👥"),
            ("Total Sources", f"{overall['sources']:,}", "Contributing databases", "🌐"),
            ("Duplicate DOI Groups", f"{overall['duplicate_dois']:,}", "Across source tables", "♻️"),
        ])
        left, right = st.columns([1.4, 1])
        with left:
            if all_sources:
                bar_panel("Publication Trend", year_counts(pubs_view), "Year", "Documents")
            else:
                trend = [year_counts(df).assign(Source=name) for name, df in
                         [("Scopus", scopus_view), ("Web of Science", wos_view), ("ORCID", orcid_view)]
                         if name in picked and not df.empty]
                bar_panel("Publication Trend", pd.concat(trend) if trend else empty,
                          "Year", "Documents", color="Source")
        with right:
            bar_panel("Records by Source", pd.DataFrame({
                "Source": picked,
                "Records": [len({"Scopus": scopus_view, "Web of Science": wos_view, "ORCID": orcid_view}[s])
                            for s in picked],
            }), "Source", "Records", horizontal=True)

    with tab_scopus:
        section("Scopus Research Data")
        if "Scopus" not in picked:
            st.info("Scopus is not selected in the Source filter.")
        scopus_citations = provider_citation_total(scopus_view)
        scopus_author_ids = provider_author_count(candidates, ["scopus_author_id", "authid", "scopus_id"]) or len(scopus_profiles)
        scopus_doi_col = find_column(scopus_view, ["doi", "prism_doi"])
        scopus_with_doi = int(scopus_view[scopus_doi_col].apply(lambda x: bool(normalized_identifier(x))).sum()) if scopus_doi_col else 0
        kpi_row([
            ("Scopus Documents", f"{len(scopus_view):,}", "Scopus document index", "🔎"),
            ("Author Profiles", f"{scopus_author_ids:,}", "All discovered IDs (not filtered)" if filtering else "Discovered Scopus Author IDs", "👤"),
            ("Citations", f"{scopus_citations:,}" if scopus_citations is not None else "N/A", "When available in stored records", "📈"),
            ("DOI Records", f"{scopus_with_doi:,}", "Documents with DOI", "🔗"),
        ])
        bar_panel("Scopus Documents by Year", year_counts(scopus_view), "Year", "Documents")

    with tab_wos:
        section("Web of Science Research Data")
        if "Web of Science" not in picked:
            st.info("Web of Science is not selected in the Source filter.")
        wos_doi_col = find_column(wos_view, ["doi", "di"])
        wos_with_doi = int(wos_view[wos_doi_col].apply(lambda x: bool(normalized_identifier(x))).sum()) if wos_doi_col else 0
        wos_author_count = provider_author_count(wos_view, ["wos_author_id", "researcher_id", "author_id"])
        kpi_row([
            ("WoS Documents", f"{len(wos_view):,}", "Records retrieved from WoS", "🌐"),
            ("Authors", f"{wos_author_count:,}", "Distinct author identifiers", "👥"),
            ("Citation Data", "Not supplied", "Current stored API response has no citation data", "📈"),
            ("DOI Records", f"{wos_with_doi:,}", "Documents with DOI", "🔗"),
        ])
        bar_panel("Web of Science Documents by Year", year_counts(wos_view), "Year", "Documents")

    with tab_orcid:
        section("ORCID Research Data")
        if "ORCID" not in picked:
            st.info("ORCID is not selected in the Source filter.")
        orcid_doi_col = find_column(orcid_view, ["doi", "external_doi"])
        orcid_with_doi = int(orcid_view[orcid_doi_col].apply(lambda x: bool(normalized_identifier(x))).sum()) if orcid_doi_col else 0
        orcid_researchers = provider_author_count(orcid_profiles, ["orcid", "orcid_id", "orcid_identifier"]) or len(orcid_profiles)
        orcid_year_col = find_column(orcid_view, ["publication_year", "year"])
        orcid_years = int(orcid_view[orcid_year_col].dropna().nunique()) if orcid_year_col else 0
        kpi_row([
            ("ORCID Researchers", f"{orcid_researchers:,}", "All profiles (not filtered)" if filtering else "Researcher profiles", "🆔"),
            ("ORCID Works", f"{len(orcid_view):,}", "Works linked to ORCID profiles", "📚"),
            ("Works with DOI", f"{orcid_with_doi:,}", "DOI identifiers available", "🔗"),
            ("Publication Years", f"{orcid_years:,}", "Distinct years represented", "🗓"),
        ])
        bar_panel("ORCID Works by Year", year_counts(orcid_view), "Year", "Documents")

    with tab_other:
        section("Other Research Sources")
        known = {"scopus", "web of science", "wos", "orcid"}
        source_col = find_column(sources, ["source_name", "database", "source"])
        if source_col and not sources.empty:
            other_sources = sources[~sources[source_col].astype(str).str.lower().str.contains("scopus|web of science|wos|orcid", regex=True, na=False)]
            st.metric("Other Source Entries", f"{len(other_sources):,}")
        else:
            st.info("No other source metadata is available in the current database.")
    st.caption(
        "Counting note: source tabs display source-specific records. The unified document figure uses DOI as the preferred cross-source key. "
        "WoS citation data is labelled unavailable when it is absent from the stored API response; it is not interpreted as zero."
    )

# ============================================================
# 2. SCOPUS AUTHOR PROFILES
# ============================================================

elif page == "Scopus Author Profiles":
    page_title(
        "Scopus Author Profiles",
        "Profiles discovered through Scopus affiliation searches. "
        "Affiliations are shown as supplied by Scopus."
    )
    if scopus_profiles.empty:
        st.error("No Scopus author profiles found.")
        st.write("Database columns:", get_columns("candidate_author_profiles"))
    else:
        show_active_filters(filters)
        df = scopus_profiles.copy()
        if filters.get("search"):
            term = filters["search"]
            df = df[df["author_name"].str.contains(term, case=False, na=False, regex=False)
                    | df["scopus_author_id"].str.contains(term, case=False, na=False, regex=False)]
        if filters.get("affiliations"):
            df = df[df["affiliation_name"].isin(filters["affiliations"])]
        if filters.get("countries"):
            df = df[df["country"].isin(filters["countries"])]
        if filters.get("subjects"):
            wanted = set(filters["subjects"])
            df = df[df["subject_areas"].apply(
                lambda v: bool(wanted & {s.strip() for s in str(v).split(",")})).astype(bool)]
        if filters.get("min_docs"):
            df = df[df["document_count"] >= filters["min_docs"]]
        if filters.get("only_orcid"):
            df = df[~df["orcid"].isin(["", "Not available"])]
        named_profiles = int((df["author_name"] != "Name unavailable").sum())
        affiliated_profiles = int((df["affiliation_name"] != "Not available").sum())
        total_documents = int(df["document_count"].sum())
        kpi_row([
            ("Matching Profiles", f"{len(df):,}", "Unique Scopus authors", "👤"),
            ("With Names", f"{named_profiles:,}", "Name available", "🏷"),
            ("With Affiliation", f"{affiliated_profiles:,}", "Affiliation available", "🏛"),
            ("Scopus Documents", f"{total_documents:,}", "Combined document count", "📄"),
        ])
        top = df.nlargest(10, "document_count")
        bar_panel("Top 10 Profiles by Scopus Documents", pd.DataFrame({
            "Author": top["author_name"] + " (" + top["scopus_author_id"] + ")",
            "Documents": top["document_count"],
        }), "Author", "Documents", horizontal=True)
        filtered = df
        if not filtered.empty:
            st.markdown("<div style='height:10px'></div>", unsafe_allow_html=True)
            labels = [
                f"{row['author_name']} | {row['scopus_author_id']}"
                for _, row in filtered.iterrows()
            ]
            selected_label = st.selectbox("Select an author to view the full profile", labels)
            author = filtered.iloc[labels.index(selected_label)]
            author_id = author["scopus_author_id"]
            chips = ""
            for subject in [s.strip() for s in str(author["subject_areas"]).split(",") if s.strip()]:
                chips += f'<span class="chip">{html.escape(subject)}</span>'
            st.markdown(
                f"""
                <div class="profile-card">
                    <div class="avatar">{html.escape(initials(author["author_name"]))}</div>
                    <div class="profile-body">
                        <div class="profile-name">{html.escape(str(author["author_name"]))}</div>
                        <div class="profile-meta"><b>Scopus ID:</b> {html.escape(str(author_id))}
                            &nbsp;·&nbsp; <b>ORCID:</b> {html.escape(str(author["orcid"] or "Not available"))}</div>
                        <div class="profile-meta"><b>Affiliation:</b>
                            {html.escape(str(author["affiliation_name"]))}
                            (ID: {html.escape(str(author["affiliation_id"]))})</div>
                        <div class="profile-meta"><b>Country:</b> {html.escape(str(author["country"]))}</div>
                        <div>{chips}</div>
                        <div class="notice">Scopus-discovered profile. Current Alliance University
                        faculty status has not been independently verified.</div>
                    </div>
                </div>
                """,
                unsafe_allow_html=True
            )
            if author["profile_url"]:
                st.link_button("Open Scopus Author Profile ↗", author["profile_url"])
            tab_info, tab_metrics, tab_pubs = st.tabs(
                ["Author Information", "Research Metrics", "Publications"]
            )
            with tab_info:
                d1, d2, d3, d4 = st.columns(4)
                d1.metric("Given Name", safe_text(author["given_name"]))
                d2.metric("Surname", safe_text(author["surname"]))
                d3.metric("ORCID", safe_text(author["orcid"]))
                d4.metric("Scopus Documents", safe_int(author["document_count"]))
                st.write("**Subject Areas:**", safe_text(author["subject_areas"]))
            with tab_metrics:
                metric_row = get_author_metrics(author_id)
                if metric_row is not None:
                    h_index = get_metric_value(metric_row, ["h_index", "hindex"])
                    citations = get_metric_value(metric_row, ["citation_count", "citations", "citedby_count"])
                    documents = get_metric_value(metric_row, ["document_count", "documents", "doc_count"])
                    m1, m2, m3 = st.columns(3)
                    m1.metric("H-index", safe_int(h_index) if h_index is not None else "N/A")
                    m2.metric("Citations", safe_int(citations) if citations is not None else "N/A")
                    m3.metric("Metric Documents", safe_int(documents) if documents is not None else "N/A")
                else:
                    st.info("Author metrics have not yet been enriched for this Scopus author.")
            with tab_pubs:
                author_publications = get_author_publications(author_id)
                if not author_publications.empty:
                    st.success(f"{len(author_publications):,} linked publications found.")
                else:
                    st.warning("No linked publications were found in the current author-publication sync table.")
        else:
            st.warning("No matching Scopus author profiles found.")


# ============================================================
# 3. PUBLICATIONS
# ============================================================

elif page == "Publications":
    page_title("Publication Repository", "Browse, filter and export publication records.")
    if publications.empty:
        st.warning("No publication records found.")
    else:
        show_active_filters(filters)
        skipped = []
        df = apply_filters(publications, filters, "publications", skipped)
        report_skipped(skipped)
        kpi_row([("Matching Publications", f"{len(df):,}", f"of {len(publications):,} total", "📄")])
        bar_panel("Matching Publications by Year", year_counts(df), "Year", "Documents")
        with st.container(border=True, key="panel_box1"):
            section("Publication Records")
            publication_table(df)


# ============================================================
# 4. JOURNALS AND SOURCES
# ============================================================

elif page == "Journals & Sources":
    page_title("Journals & Publication Sources", "Where the publication records come from.")
    if sources.empty:
        st.warning("No publication source records found.")
    else:
        show_active_filters(filters)
        source_col = find_column(sources, SOURCE_COLS)
        view = sources
        if source_col and filters.get("sources"):
            view = sources[sources[source_col].astype(str).str.strip().isin(filters["sources"])]
        kpi_row([("Source Records", f"{len(view):,}", "Matching entries", "📚")])
        if source_col:
            counts = view[source_col].fillna("Not specified").value_counts()
            kpi_row([(str(name), f"{n:,}", "Records", "🌐") for name, n in counts.items()])
            bar_panel("Source-wise Records", pd.DataFrame({"Source": counts.index, "Records": counts.values}),
                      "Source", "Records", horizontal=True)


# ============================================================
# 5. CITATION ANALYSIS
# ============================================================

elif page == "Citation Analysis":
    page_title("Citation Analysis", "Citation history across sources.")
    if citation_history.empty:
        st.warning("No citation history records are available.")
    else:
        show_active_filters(filters)
        source_col = find_column(citation_history, SOURCE_COLS)
        citation_col = find_column(citation_history, ["citation_count", "citedby_count"])
        history = citation_history
        if source_col and filters.get("sources"):
            history = history[history[source_col].astype(str).str.strip().isin(filters["sources"])]
        if source_col and citation_col:
            summary = history.copy()
            summary[citation_col] = pd.to_numeric(summary[citation_col], errors="coerce").fillna(0)
            summary = summary.groupby(source_col)[citation_col].sum().reset_index()
            kpi_row([
                ("History Records", f"{len(history):,}", "Citation snapshots", "🗂"),
                ("Total Citations", f"{int(summary[citation_col].sum()):,}", "Summed across snapshots", "📈"),
            ])
            bar_panel("Citations by Source", summary, source_col, citation_col, horizontal=True)
        else:
            kpi_row([("History Records", f"{len(history):,}", "Citation snapshots", "🗂")])


# ============================================================
# 6. DATA MANAGEMENT
# ============================================================

elif page == "Admin Dashboard":
    page_title("Admin Dashboard", "Download research data. Nothing here modifies the database.")
    password = admin_password()
    if not password:
        st.error("Admin access is not set up. Add ADMIN_PASSWORD to .streamlit/secrets.toml "
                 "or set the AURIA_ADMIN_PASSWORD environment variable.")
    elif not st.session_state.get("is_admin"):
        with st.form("admin_login", clear_on_submit=True):
            entered = st.text_input("Admin password", type="password")
            submitted = st.form_submit_button("Sign in")
        if submitted:
            if hmac.compare_digest(entered.encode(), password.encode()):
                st.session_state["is_admin"] = True
                st.rerun()
            else:
                st.error("Incorrect password.")
    else:
        show_database_diagnostics()
        c1, c2 = st.columns(2)
        if c1.button("🔄 Refresh data"):
            st.cache_data.clear()
            st.rerun()
        if c2.button("Sign out"):
            st.session_state["is_admin"] = False
            st.rerun()
        tables = get_tables()
        kpi_row([
            ("Database Tables", f"{len(tables):,}", "Available to download", "🗄️"),
            ("Total Rows", f"{sum(safe_count(t) for t in tables):,}", "Across all tables", "📊"),
        ])
        if not tables:
            st.info("No tables found in the database.")
        else:
            with st.container(border=True, key="panel_box2"):
                section("Download Everything")
                st.download_button(
                    "⬇ All tables (ZIP of CSV files)", data=all_tables_zip(),
                    file_name=f"auria_data_{datetime.now():%Y%m%d}.zip", mime="application/zip"
                )
            with st.container(border=True, key="panel_box3"):
                section("Download One Table")
                selected = st.selectbox("Table", tables)
                st.caption(f"{safe_count(selected):,} rows")
                st.download_button(
                    "⬇ Download CSV", data=to_csv(read_table(selected)),
                    file_name=f"{selected}.csv", mime="text/csv"
                )
            if not scopus_profiles.empty:
                with st.container(border=True, key="panel_box4"):
                    section("Scopus Author Profiles (cleaned)")
                    st.download_button(
                        "⬇ Download author profiles",
                        data=to_csv(scopus_profiles.drop(columns=["raw_json"], errors="ignore")),
                        file_name="auria_scopus_author_profiles.csv", mime="text/csv"
                    )


# ============================================================
# 7. ABOUT AURIA
# ============================================================

elif page == "About AURIA":
    page_title("About AURIA")
    st.markdown(
        f"""
        <div class="profile-card" style="display:block;">
            <h2 style="color:{MAROON};margin:0;">AURIA</h2>
            <h4 style="margin:2px 0 12px;color:{MUTED};font-weight:600;">
                Alliance University Research Intelligence &amp; Analytics
            </h4>
            <p>AURIA is a research analytics dashboard designed to support the monitoring
            and analysis of scholarly publications, Scopus and Web of Science records,
            ORCID researcher profiles, citation information and research output associated
            with Alliance University.</p>
            <p><b>Developed for:</b> Alliance University Central Library</p>
            <p><b>Location:</b> Bengaluru, Karnataka, India</p>
        </div>
        """,
        unsafe_allow_html=True
    )
    kpi_row([
        ("Publications", f"{len(publications):,}", "Records", "📄"),
        ("Faculty Records", f"{len(faculty):,}", "Records", "🎓"),
        ("Scopus Profiles", f"{len(scopus_profiles):,}", "Candidates", "👤"),
        ("Scopus Documents", f"{len(scopus_index):,}", "Indexed", "🔎"),
        ("Source Records", f"{len(sources):,}", "Entries", "📚"),
    ])


show_footer()
