import hashlib
import html
import json
import os
import sqlite3
import time
from datetime import datetime, date, timedelta
import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

try:
    import psycopg2
    HAS_PSYCOPG2 = True
except ImportError:
    HAS_PSYCOPG2 = False

st.set_page_config(page_title="Feuerwehr Verwaltung", page_icon="🚒", layout="wide")

DB_FILE = "kleiderkammer.db"
RESET_START_PW = "start123"
MAX_LOGIN_ATTEMPTS = 5
LOGIN_LOCK_SECONDS = 300  # 5 Minuten

WORKSPACE_TABLES = [
    "kategorien",
    "marken",
    "marke_kategorien",
    "sorten",
    "lager",
    "lager_eingaenge",
    "kameraden",
    "soll_ausstattung",
    "ausgaben",
    "waeschen",
    "bestellliste",
    "bestell_hinweise",
]


def is_streamlit_cloud() -> bool:
    return bool(os.environ.get("STREAMLIT_SHARING_MODE") or os.environ.get("STREAMLIT_SERVER_HEADLESS"))


def get_database_url() -> str:
    try:
        if "DATABASE_URL" in st.secrets and str(st.secrets["DATABASE_URL"]).strip():
            return str(st.secrets["DATABASE_URL"]).strip()
    except Exception:
        pass
    return os.environ.get("DATABASE_URL", "").strip()


def is_postgres() -> bool:
    return bool(get_database_url())


class PgCursorWrapper:
    """Wandelt ?-Platzhalter und lastrowid-Abfragen transparent auf PostgreSQL um."""

    TABLES_WITHOUT_ID = ("MARKE_KATEGORIEN", "SOLL_AUSSTATTUNG")

    def __init__(self, cur):
        self._cur = cur
        self.lastrowid = None

    def _adapt_sql(self, sql: str) -> str:
        adapted = sql.replace("?", "%s")
        stripped = adapted.lstrip()
        upper = adapted.upper()
        has_no_id = any(f"INSERT INTO {tbl}" in upper for tbl in self.TABLES_WITHOUT_ID)
        if (
            stripped.upper().startswith("INSERT ")
            and "RETURNING" not in upper
            and not has_no_id
        ):
            adapted = adapted.rstrip().rstrip(";") + " RETURNING id"
        return adapted

    def execute(self, sql: str, params=None):
        self.lastrowid = None
        adapted = self._adapt_sql(sql)
        has_returning = "RETURNING" in adapted.upper()
        if params is not None:
            self._cur.execute(adapted, params)
        else:
            self._cur.execute(adapted)
        if has_returning:
            try:
                row = self._cur.fetchone()
                if row and len(row) > 0:
                    self.lastrowid = row[0]
            except Exception:
                self.lastrowid = None
        return self

    def executemany(self, sql: str, seq_of_params):
        adapted = sql.replace("?", "%s")
        self._cur.executemany(adapted, seq_of_params)
        return self

    def fetchone(self):
        return self._cur.fetchone()

    def fetchall(self):
        return self._cur.fetchall()

    @property
    def rowcount(self):
        return self._cur.rowcount

    @property
    def description(self):
        return self._cur.description


class PgConnWrapper:
    def __init__(self, pg_conn):
        self._conn = pg_conn

    def cursor(self):
        return PgCursorWrapper(self._conn.cursor())

    def execute(self, sql: str, params=None):
        cur = self.cursor()
        return cur.execute(sql, params)

    def commit(self):
        return self._conn.commit()

    def rollback(self):
        return self._conn.rollback()

    def close(self):
        return self._conn.close()


def get_remote_conn():
    db_url = get_database_url()
    if db_url:
        if not HAS_PSYCOPG2:
            raise RuntimeError("psycopg2-binary ist nicht installiert. Bitte 'pip install -r requirements.txt' ausführen.")
        conn = psycopg2.connect(db_url, connect_timeout=8)
        return PgConnWrapper(conn)
    if is_streamlit_cloud():
        raise RuntimeError(
            "DATABASE_URL ist in den Streamlit Secrets nicht gesetzt! "
            "Bitte unter App settings -> Secrets als einzeiligen String eintragen, damit Daten dauerhaft in Neon gespeichert werden."
        )
    return sqlite3.connect(DB_FILE, check_same_thread=False)


def create_sqlite_schema(c):
    c.execute("""
        CREATE TABLE IF NOT EXISTS kategorien (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS marken (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS marke_kategorien (
            marke_id INTEGER NOT NULL,
            kategorie_id INTEGER NOT NULL,
            PRIMARY KEY (marke_id, kategorie_id),
            FOREIGN KEY(marke_id) REFERENCES marken(id) ON DELETE CASCADE,
            FOREIGN KEY(kategorie_id) REFERENCES kategorien(id) ON DELETE CASCADE
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS sorten (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kategorie_id INTEGER NOT NULL,
            marke_id INTEGER,
            name TEXT NOT NULL,
            UNIQUE(kategorie_id, marke_id, name),
            FOREIGN KEY(kategorie_id) REFERENCES kategorien(id),
            FOREIGN KEY(marke_id) REFERENCES marken(id)
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS lager (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kategorie TEXT NOT NULL,
            marke TEXT DEFAULT '-',
            sorte TEXT NOT NULL,
            groesse TEXT NOT NULL,
            bestand INTEGER DEFAULT 0,
            mindestbestand INTEGER DEFAULT 1,
            UNIQUE(kategorie, marke, sorte, groesse)
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS lager_eingaenge (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kategorie TEXT NOT NULL,
            marke TEXT DEFAULT '-',
            sorte TEXT NOT NULL,
            groesse TEXT NOT NULL,
            menge INTEGER DEFAULT 1,
            eingebucht_von TEXT DEFAULT '',
            eingebucht_am TEXT NOT NULL
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS kameraden (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            spindnummer TEXT DEFAULT '',
            telefonnummer TEXT DEFAULT '',
            ist_agt INTEGER DEFAULT 0,
            ist_neu INTEGER DEFAULT 0,
            eintrittsdatum TEXT DEFAULT '',
            notiz TEXT DEFAULT ''
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS soll_ausstattung (
            kategorie_name TEXT PRIMARY KEY,
            soll_anzahl INTEGER DEFAULT 1,
            soll_agt INTEGER DEFAULT 1,
            soll_nicht_agt INTEGER DEFAULT 1,
            soll_neu INTEGER DEFAULT 0,
            soll_nach_1_jahr INTEGER DEFAULT 0
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS ausgaben (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kamerad_id INTEGER,
            lager_id INTEGER,
            menge INTEGER DEFAULT 1,
            ausgegeben_am TEXT,
            ausgegeben_von TEXT DEFAULT '',
            unterschrift_data TEXT DEFAULT '',
            zurueckgenommen_am TEXT,
            zurueckgenommen_von TEXT DEFAULT ''
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS waeschen (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ausgabe_id INTEGER NOT NULL,
            gewaschen_am TEXT NOT NULL,
            eingetragen_von TEXT DEFAULT '',
            bemerkung TEXT DEFAULT ''
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS bestellliste (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kategorie TEXT NOT NULL,
            marke TEXT DEFAULT '-',
            sorte TEXT NOT NULL,
            groesse TEXT NOT NULL,
            auto_menge INTEGER DEFAULT 0,
            manuell_menge INTEGER DEFAULT 0,
            bestellt_menge INTEGER DEFAULT 0,
            menge INTEGER DEFAULT 1,
            grund TEXT DEFAULT '',
            vermerk TEXT DEFAULT '',
            wf_status TEXT DEFAULT 'offen',
            an_wf_am TEXT DEFAULT '',
            an_wf_von TEXT DEFAULT '',
            erstellt_am TEXT DEFAULT '',
            UNIQUE(kategorie, marke, sorte, groesse)
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS bestell_hinweise (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            bestell_id INTEGER NOT NULL,
            anzahl INTEGER DEFAULT 1,
            hinweis TEXT NOT NULL,
            kamerad_id INTEGER,
            kamerad_name TEXT DEFAULT '',
            artikel_bezeichnung TEXT DEFAULT '',
            abgeholt INTEGER DEFAULT 0,
            abgeholt_am TEXT DEFAULT '',
            FOREIGN KEY(bestell_id) REFERENCES bestellliste(id) ON DELETE CASCADE
        )
    """)


# ==========================================
# IN-MEMORY WORKSPACE (SCHNELLES ARBEITEN OHNE DB-LATENZ)
# ==========================================
def load_workspace_from_remote():
    old_ws = st.session_state.get("workspace_conn")
    if old_ws is not None:
        try:
            old_ws.close()
        except Exception:
            pass

    ws_conn = sqlite3.connect(":memory:", check_same_thread=False)
    create_sqlite_schema(ws_conn)

    remote_conn = get_remote_conn()
    try:
        for tbl in WORKSPACE_TABLES:
            cur = remote_conn.execute(f"SELECT * FROM {tbl}")
            cols = [d[0] for d in cur.description] if cur.description else []
            rows = cur.fetchall()
            if cols and rows:
                placeholders = ", ".join(["?"] * len(cols))
                col_list = ", ".join(cols)
                ws_conn.executemany(
                    f"INSERT INTO {tbl} ({col_list}) VALUES ({placeholders})",
                    rows,
                )
        ws_conn.commit()
    finally:
        remote_conn.close()

    st.session_state["workspace_conn"] = ws_conn
    st.session_state["workspace_loaded"] = True
    st.session_state["dirty_actions"] = []


def get_workspace_conn() -> sqlite3.Connection:
    if not st.session_state.get("workspace_loaded") or st.session_state.get("workspace_conn") is None:
        load_workspace_from_remote()
    return st.session_state["workspace_conn"]


def mark_workspace_dirty(action_label: str = "Änderung"):
    dirty = st.session_state.setdefault("dirty_actions", [])
    dirty.append(action_label)


def save_workspace_to_remote():
    ws_conn = get_workspace_conn()
    remote_conn = get_remote_conn()
    r_cur = remote_conn.cursor()
    try:
        # Kind-Tabellen zuerst leeren, dann Eltern-Tabellen
        for tbl in reversed(WORKSPACE_TABLES):
            r_cur.execute(f"DELETE FROM {tbl}")

        # Eltern-Tabellen zuerst einfügen, dann Kind-Tabellen
        for tbl in WORKSPACE_TABLES:
            cur = ws_conn.execute(f"SELECT * FROM {tbl}")
            cols = [d[0] for d in cur.description] if cur.description else []
            rows = cur.fetchall()
            if cols and rows:
                placeholders = ", ".join(["?"] * len(cols))
                col_list = ", ".join(cols)
                r_cur.executemany(
                    f"INSERT INTO {tbl} ({col_list}) VALUES ({placeholders})",
                    rows,
                )

        if is_postgres():
            for tbl in WORKSPACE_TABLES:
                if tbl in ("marke_kategorien", "soll_ausstattung"):
                    continue
                r_cur.execute(
                    f"""
                    SELECT setval(
                        pg_get_serial_sequence('{tbl}', 'id'),
                        COALESCE((SELECT MAX(id) FROM {tbl}), 1),
                        (SELECT COUNT(*) > 0 FROM {tbl})
                    )
                """
                )

        remote_conn.commit()
    except Exception:
        remote_conn.rollback()
        raise
    finally:
        remote_conn.close()

    st.session_state["dirty_actions"] = []

        if is_postgres():
            for tbl in WORKSPACE_TABLES:
                if tbl in ("marke_kategorien", "soll_ausstattung"):
                    continue
                remote_conn.execute(
                    f"""
                    SELECT setval(
                        pg_get_serial_sequence('{tbl}', 'id'),
                        COALESCE((SELECT MAX(id) FROM {tbl}), 1),
                        (SELECT COUNT(*) > 0 FROM {tbl})
                    )
                """
                )

        remote_conn.commit()
    except Exception:
        remote_conn.rollback()
        raise
    finally:
        remote_conn.close()

    st.session_state["dirty_actions"] = []


def read_df(sql: str, conn=None, params=None) -> pd.DataFrame:
    target_conn = conn if conn is not None else get_workspace_conn()
    if isinstance(target_conn, PgConnWrapper):
        pg_sql = sql.replace("?", "%s")
        with target_conn._conn.cursor() as cur:
            if params is not None:
                cur.execute(pg_sql, params)
            else:
                cur.execute(pg_sql)
            cols = [desc[0] for desc in cur.description] if cur.description else []
            rows = cur.fetchall()
        return pd.DataFrame(rows, columns=cols)
    if params is not None:
        return pd.read_sql_query(sql, target_conn, params=params)
    return pd.read_sql_query(sql, target_conn)


def query_df(sql: str, params=None) -> pd.DataFrame:
    return read_df(sql, get_workspace_conn(), params=params)


def fmt_datum(d_val):
    if not d_val:
        return "–"
    s = str(d_val)[:10]
    try:
        return datetime.strptime(s, "%Y-%m-%d").strftime("%d.%m.%Y")
    except ValueError:
        return s


def parse_date_safe(val):
    if not val:
        return None
    if isinstance(val, date) and not isinstance(val, datetime):
        return val
    if isinstance(val, datetime):
        return val.date()
    try:
        return datetime.strptime(str(val)[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def hash_password(password: str, salt_hex: str = None) -> tuple[str, str]:
    if not salt_hex:
        salt_hex = os.urandom(16).hex()
    dk = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        bytes.fromhex(salt_hex),
        120_000,
    )
    return dk.hex(), salt_hex


def verify_password(password: str, pw_hash: str, salt_hex: str) -> bool:
    check_hash, _ = hash_password(password, salt_hex)
    return check_hash == pw_hash


def get_login_lock_remaining(username: str) -> int:
    key = (username or "").strip().lower() or "__empty__"
    fails = st.session_state.setdefault("login_failures", {})
    entry = fails.get(key)
    if not entry:
        return 0
    locked_until = entry.get("locked_until", 0.0)
    rem = int(locked_until - time.time())
    if rem > 0:
        return rem
    if locked_until > 0:
        fails.pop(key, None)
    return 0


def record_failed_login(username: str) -> int:
    key = (username or "").strip().lower() or "__empty__"
    fails = st.session_state.setdefault("login_failures", {})
    entry = fails.get(key, {"count": 0, "locked_until": 0.0})
    entry["count"] = int(entry.get("count", 0)) + 1
    if entry["count"] >= MAX_LOGIN_ATTEMPTS:
        entry["locked_until"] = time.time() + LOGIN_LOCK_SECONDS
        entry["count"] = 0
    fails[key] = entry
    return get_login_lock_remaining(username)


def clear_failed_login(username: str):
    key = (username or "").strip().lower() or "__empty__"
    fails = st.session_state.get("login_failures")
    if fails and key in fails:
        fails.pop(key, None)


def parse_spind_list(raw_val) -> list[str]:
    if not raw_val:
        return []
    try:
        parsed = json.loads(str(raw_val))
        if isinstance(parsed, list):
            return [str(x).strip() for x in parsed if str(x).strip()]
    except Exception:
        pass
    return [x.strip() for x in str(raw_val).split(",") if x.strip()]


@st.cache_resource(show_spinner=False)
def init_db_once(db_key: str):
    conn = get_remote_conn()
    c = conn.cursor()

    if is_postgres():
        pk = "SERIAL PRIMARY KEY"
        c.execute(f"""
            CREATE TABLE IF NOT EXISTS kategorien (
                id {pk},
                name TEXT NOT NULL UNIQUE
            )
        """)
        c.execute(f"""
            CREATE TABLE IF NOT EXISTS marken (
                id {pk},
                name TEXT NOT NULL UNIQUE
            )
        """)
        c.execute("""
            CREATE TABLE IF NOT EXISTS marke_kategorien (
                marke_id INTEGER NOT NULL,
                kategorie_id INTEGER NOT NULL,
                PRIMARY KEY (marke_id, kategorie_id),
                FOREIGN KEY(marke_id) REFERENCES marken(id) ON DELETE CASCADE,
                FOREIGN KEY(kategorie_id) REFERENCES kategorien(id) ON DELETE CASCADE
            )
        """)
        c.execute(f"""
            CREATE TABLE IF NOT EXISTS sorten (
                id {pk},
                kategorie_id INTEGER NOT NULL,
                marke_id INTEGER,
                name TEXT NOT NULL,
                UNIQUE(kategorie_id, marke_id, name),
                FOREIGN KEY(kategorie_id) REFERENCES kategorien(id),
                FOREIGN KEY(marke_id) REFERENCES marken(id)
            )
        """)
        c.execute(f"""
            CREATE TABLE IF NOT EXISTS lager (
                id {pk},
                kategorie TEXT NOT NULL,
                marke TEXT DEFAULT '-',
                sorte TEXT NOT NULL,
                groesse TEXT NOT NULL,
                bestand INTEGER DEFAULT 0,
                mindestbestand INTEGER DEFAULT 1,
                UNIQUE(kategorie, marke, sorte, groesse)
            )
        """)
        c.execute(f"""
            CREATE TABLE IF NOT EXISTS lager_eingaenge (
                id {pk},
                kategorie TEXT NOT NULL,
                marke TEXT DEFAULT '-',
                sorte TEXT NOT NULL,
                groesse TEXT NOT NULL,
                menge INTEGER DEFAULT 1,
                eingebucht_von TEXT DEFAULT '',
                eingebucht_am TEXT NOT NULL
            )
        """)
        c.execute(f"""
            CREATE TABLE IF NOT EXISTS kameraden (
                id {pk},
                name TEXT NOT NULL,
                spindnummer TEXT DEFAULT '',
                telefonnummer TEXT DEFAULT '',
                ist_agt INTEGER DEFAULT 0,
                ist_neu INTEGER DEFAULT 0,
                eintrittsdatum TEXT DEFAULT '',
                notiz TEXT DEFAULT ''
            )
        """)
        c.execute("ALTER TABLE kameraden ADD COLUMN IF NOT EXISTS ist_neu INTEGER DEFAULT 0")
        c.execute("ALTER TABLE kameraden ADD COLUMN IF NOT EXISTS eintrittsdatum TEXT DEFAULT ''")

        c.execute("""
            CREATE TABLE IF NOT EXISTS soll_ausstattung (
                kategorie_name TEXT PRIMARY KEY,
                soll_anzahl INTEGER DEFAULT 1,
                soll_agt INTEGER DEFAULT 1,
                soll_nicht_agt INTEGER DEFAULT 1,
                soll_neu INTEGER DEFAULT 0,
                soll_nach_1_jahr INTEGER DEFAULT 0
            )
        """)
        c.execute("ALTER TABLE soll_ausstattung ADD COLUMN IF NOT EXISTS soll_agt INTEGER DEFAULT 1")
        c.execute("ALTER TABLE soll_ausstattung ADD COLUMN IF NOT EXISTS soll_nicht_agt INTEGER DEFAULT 1")
        c.execute("ALTER TABLE soll_ausstattung ADD COLUMN IF NOT EXISTS soll_neu INTEGER DEFAULT 0")
        c.execute("ALTER TABLE soll_ausstattung ADD COLUMN IF NOT EXISTS soll_nach_1_jahr INTEGER DEFAULT 0")

        c.execute(f"""
            CREATE TABLE IF NOT EXISTS ausgaben (
                id {pk},
                kamerad_id INTEGER,
                lager_id INTEGER,
                menge INTEGER DEFAULT 1,
                ausgegeben_am TEXT,
                ausgegeben_von TEXT DEFAULT '',
                unterschrift_data TEXT DEFAULT '',
                zurueckgenommen_am TEXT,
                zurueckgenommen_von TEXT DEFAULT ''
            )
        """)
        c.execute(f"""
            CREATE TABLE IF NOT EXISTS waeschen (
                id {pk},
                ausgabe_id INTEGER NOT NULL,
                gewaschen_am TEXT NOT NULL,
                eingetragen_von TEXT DEFAULT '',
                bemerkung TEXT DEFAULT ''
            )
        """)
        c.execute(f"""
            CREATE TABLE IF NOT EXISTS bestellliste (
                id {pk},
                kategorie TEXT NOT NULL,
                marke TEXT DEFAULT '-',
                sorte TEXT NOT NULL,
                groesse TEXT NOT NULL,
                auto_menge INTEGER DEFAULT 0,
                manuell_menge INTEGER DEFAULT 0,
                bestellt_menge INTEGER DEFAULT 0,
                menge INTEGER DEFAULT 1,
                grund TEXT DEFAULT '',
                vermerk TEXT DEFAULT '',
                wf_status TEXT DEFAULT 'offen',
                an_wf_am TEXT DEFAULT '',
                an_wf_von TEXT DEFAULT '',
                erstellt_am TEXT DEFAULT '',
                UNIQUE(kategorie, marke, sorte, groesse)
            )
        """)
        c.execute("ALTER TABLE bestellliste ADD COLUMN IF NOT EXISTS wf_status TEXT DEFAULT 'offen'")
        c.execute("ALTER TABLE bestellliste ADD COLUMN IF NOT EXISTS an_wf_am TEXT DEFAULT ''")
        c.execute("ALTER TABLE bestellliste ADD COLUMN IF NOT EXISTS an_wf_von TEXT DEFAULT ''")
        c.execute("ALTER TABLE bestellliste ADD COLUMN IF NOT EXISTS erstellt_am TEXT DEFAULT ''")

        c.execute(f"""
            CREATE TABLE IF NOT EXISTS bestell_hinweise (
                id {pk},
                bestell_id INTEGER NOT NULL,
                anzahl INTEGER DEFAULT 1,
                hinweis TEXT NOT NULL,
                kamerad_id INTEGER,
                kamerad_name TEXT DEFAULT '',
                artikel_bezeichnung TEXT DEFAULT '',
                abgeholt INTEGER DEFAULT 0,
                abgeholt_am TEXT DEFAULT '',
                FOREIGN KEY(bestell_id) REFERENCES bestellliste(id) ON DELETE CASCADE
            )
        """)
        c.execute("ALTER TABLE bestell_hinweise ADD COLUMN IF NOT EXISTS kamerad_id INTEGER")
        c.execute("ALTER TABLE bestell_hinweise ADD COLUMN IF NOT EXISTS kamerad_name TEXT DEFAULT ''")
        c.execute("ALTER TABLE bestell_hinweise ADD COLUMN IF NOT EXISTS artikel_bezeichnung TEXT DEFAULT ''")
        c.execute("ALTER TABLE bestell_hinweise ADD COLUMN IF NOT EXISTS abgeholt INTEGER DEFAULT 0")
        c.execute("ALTER TABLE bestell_hinweise ADD COLUMN IF NOT EXISTS abgeholt_am TEXT DEFAULT ''")

        c.execute(f"""
            CREATE TABLE IF NOT EXISTS benutzer (
                id {pk},
                username TEXT NOT NULL UNIQUE,
                anzeigename TEXT NOT NULL,
                pw_hash TEXT NOT NULL,
                salt TEXT NOT NULL,
                ist_admin INTEGER DEFAULT 0,
                aktiv INTEGER DEFAULT 1,
                pw_muss_geaendert_werden INTEGER DEFAULT 0,
                perm_kameraden TEXT DEFAULT 'edit',
                perm_lager TEXT DEFAULT 'view',
                perm_einbuchen TEXT DEFAULT 'none',
                perm_stammdaten TEXT DEFAULT 'none',
                perm_bestellliste TEXT DEFAULT 'view',
                spind_scope TEXT DEFAULT 'all',
                erlaubte_spinde TEXT DEFAULT '[]',
                letzter_login TEXT DEFAULT ''
            )
        """)
        c.execute("ALTER TABLE benutzer ADD COLUMN IF NOT EXISTS spind_scope TEXT DEFAULT 'all'")
        c.execute("ALTER TABLE benutzer ADD COLUMN IF NOT EXISTS erlaubte_spinde TEXT DEFAULT '[]'")
        c.execute("ALTER TABLE benutzer ADD COLUMN IF NOT EXISTS letzter_login TEXT DEFAULT ''")
    else:
        c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='lager'")
        if c.fetchone():
            cols = [info[1] for info in c.execute("PRAGMA table_info(lager)").fetchall()]
            if "marke" not in cols or "sorte" not in cols:
                for tbl in [
                    "bewegungen",
                    "artikel_stuecke",
                    "waeschen",
                    "ausgaben",
                    "bestell_hinweise",
                    "bestellliste",
                    "lager_eingaenge",
                    "lager",
                    "sorten",
                    "marke_kategorien",
                    "marken",
                    "kategorien",
                ]:
                    c.execute(f"DROP TABLE IF EXISTS {tbl}")

        create_sqlite_schema(c)

        k_cols = [info[1] for info in c.execute("PRAGMA table_info(kameraden)").fetchall()]
        if "ist_neu" not in k_cols:
            c.execute("ALTER TABLE kameraden ADD COLUMN ist_neu INTEGER DEFAULT 0")
        if "eintrittsdatum" not in k_cols:
            c.execute("ALTER TABLE kameraden ADD COLUMN eintrittsdatum TEXT DEFAULT ''")

        s_cols = [info[1] for info in c.execute("PRAGMA table_info(soll_ausstattung)").fetchall()]
        for col_name, col_def in [
            ("soll_agt", "INTEGER DEFAULT 1"),
            ("soll_nicht_agt", "INTEGER DEFAULT 1"),
            ("soll_neu", "INTEGER DEFAULT 0"),
            ("soll_nach_1_jahr", "INTEGER DEFAULT 0"),
        ]:
            if col_name not in s_cols:
                c.execute(f"ALTER TABLE soll_ausstattung ADD COLUMN {col_name} {col_def}")

        b_cols = [info[1] for info in c.execute("PRAGMA table_info(bestellliste)").fetchall()]
        for col_name, col_def in [
            ("wf_status", "TEXT DEFAULT 'offen'"),
            ("an_wf_am", "TEXT DEFAULT ''"),
            ("an_wf_von", "TEXT DEFAULT ''"),
            ("erstellt_am", "TEXT DEFAULT ''"),
        ]:
            if col_name not in b_cols:
                c.execute(f"ALTER TABLE bestellliste ADD COLUMN {col_name} {col_def}")

        bh_cols = [info[1] for info in c.execute("PRAGMA table_info(bestell_hinweise)").fetchall()]
        for col_name, col_def in [
            ("kamerad_id", "INTEGER"),
            ("kamerad_name", "TEXT DEFAULT ''"),
            ("artikel_bezeichnung", "TEXT DEFAULT ''"),
            ("abgeholt", "INTEGER DEFAULT 0"),
            ("abgeholt_am", "TEXT DEFAULT ''"),
        ]:
            if col_name not in bh_cols:
                c.execute(f"ALTER TABLE bestell_hinweise ADD COLUMN {col_name} {col_def}")

        c.execute("""
            CREATE TABLE IF NOT EXISTS benutzer (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE,
                anzeigename TEXT NOT NULL,
                pw_hash TEXT NOT NULL,
                salt TEXT NOT NULL,
                ist_admin INTEGER DEFAULT 0,
                aktiv INTEGER DEFAULT 1,
                pw_muss_geaendert_werden INTEGER DEFAULT 0,
                perm_kameraden TEXT DEFAULT 'edit',
                perm_lager TEXT DEFAULT 'view',
                perm_einbuchen TEXT DEFAULT 'none',
                perm_stammdaten TEXT DEFAULT 'none',
                perm_bestellliste TEXT DEFAULT 'view',
                spind_scope TEXT DEFAULT 'all',
                erlaubte_spinde TEXT DEFAULT '[]',
                letzter_login TEXT DEFAULT ''
            )
        """)
        u_cols = [info[1] for info in c.execute("PRAGMA table_info(benutzer)").fetchall()]
        if "spind_scope" not in u_cols:
            c.execute("ALTER TABLE benutzer ADD COLUMN spind_scope TEXT DEFAULT 'all'")
        if "erlaubte_spinde" not in u_cols:
            c.execute("ALTER TABLE benutzer ADD COLUMN erlaubte_spinde TEXT DEFAULT '[]'")
        if "letzter_login" not in u_cols:
            c.execute("ALTER TABLE benutzer ADD COLUMN letzter_login TEXT DEFAULT ''")

    heute_str = date.today().strftime("%Y-%m-%d")
    grenze_1_jahr = (date.today() - timedelta(days=365)).strftime("%Y-%m-%d")
    c.execute(
        """
        UPDATE kameraden
        SET ist_neu = 0
        WHERE ist_neu = 1 AND eintrittsdatum != '' AND eintrittsdatum <= ?
    """,
        (grenze_1_jahr,),
    )

    user_count = c.execute("SELECT COUNT(*) FROM benutzer").fetchone()[0]
    if user_count == 0:
        pw_h, salt_h = hash_password("admin123")
        c.execute(
            """
            INSERT INTO benutzer (
                username, anzeigename, pw_hash, salt, ist_admin, aktiv, pw_muss_geaendert_werden,
                perm_kameraden, perm_lager, perm_einbuchen, perm_stammdaten, perm_bestellliste,
                spind_scope, erlaubte_spinde, letzter_login
            ) VALUES (?, ?, ?, ?, 1, 1, 1, 'edit', 'edit', 'edit', 'edit', 'edit', 'all', '[]', ?)
        """,
            ("admin", "Administrator", pw_h, salt_h, heute_str),
        )

    c.execute("""
        INSERT INTO marke_kategorien (marke_id, kategorie_id)
        SELECT DISTINCT marke_id, kategorie_id FROM sorten WHERE marke_id IS NOT NULL
        ON CONFLICT DO NOTHING
    """)
    c.execute("""
        INSERT INTO marke_kategorien (marke_id, kategorie_id)
        SELECT DISTINCT m.id, k.id
        FROM lager l
        JOIN marken m ON l.marke = m.name
        JOIN kategorien k ON l.kategorie = k.name
        ON CONFLICT DO NOTHING
    """)

    conn.commit()
    conn.close()
    return True


init_db_once(get_database_url())


def ist_mindestens_1_jahr_dabei(kam_row) -> bool:
    eintritt = parse_date_safe(kam_row.get("eintrittsdatum"))
    if not eintritt:
        return False
    return (date.today() - eintritt).days >= 365


def ist_neuer_kamerad(kam_row) -> bool:
    if ist_mindestens_1_jahr_dabei(kam_row):
        return False
    if int(kam_row.get("ist_neu") or 0) == 1:
        return True
    eintritt = parse_date_safe(kam_row.get("eintrittsdatum"))
    if eintritt and (date.today() - eintritt).days < 365:
        return True
    return False


def berechne_soll_fuer_kamerad(kam_row, s_row) -> tuple[int, str]:
    ist_agt = int(kam_row.get("ist_agt") or 0) == 1
    ist_neu = ist_neuer_kamerad(kam_row)
    hat_1_jahr = ist_mindestens_1_jahr_dabei(kam_row)

    soll_agt = int(s_row.get("soll_agt") if s_row.get("soll_agt") is not None else (s_row.get("soll_anzahl") or 1))
    soll_nicht_agt = int(s_row.get("soll_nicht_agt") if s_row.get("soll_nicht_agt") is not None else (s_row.get("soll_anzahl") or 1))
    soll_neu = int(s_row.get("soll_neu") or 0)
    soll_nach_1_jahr = int(s_row.get("soll_nach_1_jahr") or 0)

    if ist_neu:
        basis = soll_neu
        grund = "Neu / Anwärter"
    else:
        basis = soll_agt if ist_agt else soll_nicht_agt
        grund = "AGT" if ist_agt else "Nicht-AGT"

    if hat_1_jahr and soll_nach_1_jahr > 0:
        gesamt = max(basis, soll_nach_1_jahr)
        return gesamt, f"{grund} + nach 1 Jahr freigeschaltet ({soll_nach_1_jahr}x)"

    return basis, grund


def ermittle_fehlende_soll_liste(df_kam: pd.DataFrame, df_soll: pd.DataFrame, df_ausgaben_aktiv: pd.DataFrame) -> list[dict]:
    fehlliste = []
    if df_kam.empty or df_soll.empty:
        return fehlliste

    for _, k_row in df_kam.iterrows():
        kid = int(k_row["id"])
        k_name = k_row["name"]
        spind = str(k_row.get("spindnummer") or "").strip()
        k_ausg = df_ausgaben_aktiv[df_ausgaben_aktiv["kamerad_id"] == kid] if not df_ausgaben_aktiv.empty else pd.DataFrame()

        for _, s_row in df_soll.iterrows():
            kat_n = s_row["kategorie_name"]
            soll_anz, profil_grund = berechne_soll_fuer_kamerad(k_row, s_row)
            if soll_anz <= 0:
                continue
            ist_anz = int(k_ausg[k_ausg["kategorie"] == kat_n]["menge"].sum()) if not k_ausg.empty else 0
            fehlt = max(0, soll_anz - ist_anz)
            if fehlt > 0:
                fehlliste.append(
                    {
                        "kamerad_id": kid,
                        "kamerad_name": k_name,
                        "spindnummer": spind,
                        "kategorie": kat_n,
                        "fehlt": fehlt,
                        "ist": ist_anz,
                        "soll": soll_anz,
                        "profil_grund": profil_grund,
                    }
                )
    return fehlliste


def aktualisiere_bestell_summen(conn, bestell_id):
    c = conn.cursor()
    row = c.execute(
        "SELECT auto_menge, manuell_menge, bestellt_menge FROM bestellliste WHERE id = ?",
        (bestell_id,),
    ).fetchone()
    if not row:
        return
    auto_m = int(row[0] or 0)
    man_m = int(row[1] or 0)
    best_m = int(row[2] or 0)
    gesamt = auto_m + man_m

    if gesamt <= 0:
        c.execute("DELETE FROM bestell_hinweise WHERE bestell_id = ?", (bestell_id,))
        c.execute("DELETE FROM bestellliste WHERE id = ?", (bestell_id,))
        return

    if best_m > gesamt:
        best_m = gesamt

    hinweise = c.execute(
        """
        SELECT anzahl, hinweis, kamerad_name, artikel_bezeichnung, abgeholt
        FROM bestell_hinweise
        WHERE bestell_id = ?
        ORDER BY id
    """,
        (bestell_id,),
    ).fetchall()
    parts = []
    for a, h, kn, ab, abgeh in hinweise:
        prefix = f"{kn}: " if kn and kn not in str(h) else ""
        art_sfx = f" ({ab})" if ab and ab not in str(h) else ""
        status_sfx = " [DA – bereit zur Ausgabe]" if int(abgeh or 0) == 1 else ""
        parts.append(f"{int(a)}x {prefix}{h}{art_sfx}{status_sfx}")
    vm_text = " | ".join(parts)

    c.execute(
        "UPDATE bestellliste SET menge = ?, bestellt_menge = ?, vermerk = ? WHERE id = ?",
        (gesamt, best_m, vm_text, bestell_id),
    )


def pruefe_mindestbestand_fuer_lager(conn, lager_id, notify=True):
    c = conn.cursor()
    row = c.execute(
        "SELECT kategorie, marke, sorte, groesse, bestand, mindestbestand FROM lager WHERE id = ?",
        (lager_id,),
    ).fetchone()
    if not row:
        return

    kat, mrk, srt, gr, bestand, min_b = row
    mrk = mrk or "-"
    bestand = int(bestand or 0)
    min_b = int(min_b or 0)
    mrk_label = f"{mrk} " if mrk != "-" else ""
    auto_fehlmenge = max(0, min_b - bestand)

    existing = c.execute(
        "SELECT id, manuell_menge, bestellt_menge, erstellt_am FROM bestellliste WHERE kategorie = ? AND marke = ? AND sorte = ? AND groesse = ?",
        (kat, mrk, srt, gr),
    ).fetchone()

    if auto_fehlmenge > 0:
        grund = f"Mindestbestand ({min_b}) unterschritten (Aktuell: {bestand})"
        if existing:
            b_id = int(existing[0])
            man_m = int(existing[1] or 0)
            if man_m > 0:
                grund += f" + {man_m}x manuell"
            c.execute(
                "UPDATE bestellliste SET auto_menge = ?, grund = ? WHERE id = ?",
                (auto_fehlmenge, grund, b_id),
            )
            aktualisiere_bestell_summen(conn, b_id)
        else:
            c.execute(
                """
                INSERT INTO bestellliste (
                    kategorie, marke, sorte, groesse, auto_menge, manuell_menge, bestellt_menge,
                    menge, grund, vermerk, wf_status, erstellt_am
                ) VALUES (?, ?, ?, ?, ?, 0, 0, ?, ?, '', 'offen', ?)
            """,
                (kat, mrk, srt, gr, auto_fehlmenge, auto_fehlmenge, grund, date.today().strftime("%Y-%m-%d")),
            )
        if notify:
            st.toast(
                f"⚠️ Auf Bestellliste: {mrk_label}{srt} (Gr. {gr}) – {auto_fehlmenge}x unter Mindestbestand"
            )
    else:
        if existing:
            b_id = int(existing[0])
            man_m = int(existing[1] or 0)
            if man_m > 0:
                c.execute(
                    "UPDATE bestellliste SET auto_menge = 0, grund = ? WHERE id = ?",
                    (f"Manuell ergänzt ({man_m}x)", b_id),
                )
                aktualisiere_bestell_summen(conn, b_id)
            else:
                c.execute("DELETE FROM bestell_hinweise WHERE bestell_id = ?", (b_id,))
                c.execute("DELETE FROM bestellliste WHERE id = ?", (b_id,))


def markiere_angekommene_kameraden_artikel(conn, kat, mrk, srt, gr):
    mrk_clean = mrk or "-"
    rows = conn.execute(
        """
        SELECT h.id, h.kamerad_name, h.artikel_bezeichnung, h.hinweis
        FROM bestell_hinweise h
        JOIN bestellliste b ON h.bestell_id = b.id
        WHERE b.kategorie = ? AND b.marke = ? AND b.sorte = ? AND b.groesse = ?
          AND COALESCE(h.abgeholt, 0) = 0
    """,
        (kat, mrk_clean, srt, gr),
    ).fetchall()
    heute_str = date.today().strftime("%Y-%m-%d")
    for h_id, k_name, art_bez, hw_txt in rows:
        bez = art_bez or hw_txt or f"{kat} ({srt})"
        conn.execute(
            "UPDATE bestell_hinweise SET abgeholt = 1, abgeholt_am = ? WHERE id = ?",
            (heute_str, int(h_id)),
        )
        if k_name:
            st.toast(f"📦 {k_name}s {bez} ist da!")


def sammelausgabe_durchfuehren(conn, kam_id, items, ausgeber_name=""):
    geaenderte_lager_ids = set()
    gebuchte_anzahl = 0

    for item in items:
        l_id = int(item["lager_id"])
        d_raw = item["ausgabe_datum"]
        d_str = d_raw.strftime("%Y-%m-%d") if hasattr(d_raw, "strftime") else str(d_raw)[:10]

        l_row = conn.execute(
            "SELECT kategorie, marke, sorte, groesse FROM lager WHERE id = ?",
            (l_id,),
        ).fetchone()

        cur = conn.execute(
            "UPDATE lager SET bestand = bestand - 1 WHERE id = ? AND bestand > 0",
            (l_id,),
        )
        if cur.rowcount > 0:
            conn.execute(
                """
                INSERT INTO ausgaben (
                    kamerad_id, lager_id, menge, ausgegeben_am, ausgegeben_von, unterschrift_data, zurueckgenommen_am, zurueckgenommen_von
                ) VALUES (?, ?, 1, ?, ?, '', NULL, '')
            """,
                (kam_id, l_id, d_str, ausgeber_name.strip()),
            )
            if l_row:
                kat_l, mrk_l, srt_l, gr_l = l_row
                conn.execute(
                    """
                    DELETE FROM bestell_hinweise
                    WHERE abgeholt = 1 AND kamerad_id = ?
                      AND bestell_id IN (
                          SELECT id FROM bestellliste
                          WHERE kategorie = ? AND marke = ? AND sorte = ? AND groesse = ?
                      )
                """,
                    (int(kam_id), kat_l, mrk_l or "-", srt_l, gr_l),
                )
                b_match = conn.execute(
                    "SELECT id FROM bestellliste WHERE kategorie = ? AND marke = ? AND sorte = ? AND groesse = ?",
                    (kat_l, mrk_l or "-", srt_l, gr_l),
                ).fetchone()
                if b_match:
                    aktualisiere_bestell_summen(conn, int(b_match[0]))

            geaenderte_lager_ids.add(l_id)
            gebuchte_anzahl += 1

    for l_id in geaenderte_lager_ids:
        pruefe_mindestbestand_fuer_lager(conn, l_id, notify=True)

    conn.commit()
    mark_workspace_dirty(f"Ausgabe ({gebuchte_anzahl}x)")
    return gebuchte_anzahl


def rueckgabe_durchfuehren(conn, ausgabe_id, lager_id, rueck_datum, ruecknehmer_name=""):
    d_str = rueck_datum.strftime("%Y-%m-%d") if hasattr(rueck_datum, "strftime") else str(rueck_datum)[:10]
    conn.execute(
        "UPDATE ausgaben SET zurueckgenommen_am = ?, zurueckgenommen_von = ? WHERE id = ?",
        (d_str, ruecknehmer_name.strip(), ausgabe_id),
    )
    conn.execute(
        "UPDATE lager SET bestand = bestand + 1 WHERE id = ?",
        (lager_id,),
    )
    pruefe_mindestbestand_fuer_lager(conn, lager_id, notify=False)
    conn.commit()
    mark_workspace_dirty("Rückgabe")


def get_sammelkorb_fuer_kamerad(kam_id):
    korb = st.session_state.get("sammelausgabe_korb", {})
    return korb.get(int(kam_id), [])


def add_zu_sammelkorb(conn, kam_id, lager_id, ausgabe_datum):
    row = conn.execute(
        "SELECT kategorie, marke, sorte, groesse, bestand FROM lager WHERE id = ?",
        (int(lager_id),),
    ).fetchone()
    if not row:
        return False

    kat, mrk, srt, gr, bestand = row
    korb = st.session_state.setdefault("sammelausgabe_korb", {})
    liste = korb.setdefault(int(kam_id), [])

    bereits_drin = sum(1 for x in liste if int(x["lager_id"]) == int(lager_id))
    if bereits_drin >= int(bestand or 0):
        st.warning("Mehr Stück dieses Artikels sind im Lager nicht mehr verfügbar.")
        return False

    mrk_txt = f"{mrk} " if mrk and mrk != "-" else ""
    liste.append(
        {
            "lager_id": int(lager_id),
            "kategorie": kat,
            "label": f"{kat} – {mrk_txt}{srt} (Gr. {gr})",
            "ausgabe_datum": ausgabe_datum,
        }
    )
    return True


def render_waschmenue(conn, ausgabe_id, titel_label, current_user, can_log_wash=True, can_delete_wash=False, key_ctx="std"):
    df_w = query_df(
        """
        SELECT id, gewaschen_am, COALESCE(eingetragen_von, '') as eingetragen_von, COALESCE(bemerkung, '') as bemerkung
        FROM waeschen
        WHERE ausgabe_id = ?
        ORDER BY gewaschen_am DESC, id DESC
    """,
        params=(int(ausgabe_id),),
    )
    anzahl_w = len(df_w)
    letztes_w = fmt_datum(df_w.iloc[0]["gewaschen_am"]) if anzahl_w > 0 else "noch nie"
    exp_label = f"🧺 Waschmenü ({anzahl_w}x gewaschen · zuletzt: {letztes_w})"

    with st.expander(exp_label, expanded=False):
        if can_log_wash:
            with st.form(f"wash_form_{key_ctx}_{ausgabe_id}", clear_on_submit=True):
                wc1, wc2, wc3 = st.columns([1.4, 2.5, 1.3])
                w_dat = wc1.date_input(
                    "Waschdatum (kein Zukunftsdatum)",
                    value=date.today(),
                    max_value=date.today(),
                    key=f"w_dat_{key_ctx}_{ausgabe_id}",
                )
                w_bem = wc2.text_input(
                    "Bemerkung (optional)",
                    placeholder="z.B. 60 °C / Imprägniert",
                    key=f"w_bem_{key_ctx}_{ausgabe_id}",
                )
                wc3.write("")
                if wc3.form_submit_button("➕ Wäsche eintragen", type="primary", width="stretch"):
                    if w_dat > date.today():
                        st.error("Ein Waschdatum in der Zukunft ist nicht erlaubt.")
                    else:
                        d_str = w_dat.strftime("%Y-%m-%d") if hasattr(w_dat, "strftime") else str(w_dat)[:10]
                        conn.execute(
                            "INSERT INTO waeschen (ausgabe_id, gewaschen_am, eingetragen_von, bemerkung) VALUES (?, ?, ?, ?)",
                            (int(ausgabe_id), d_str, current_user["anzeigename"], w_bem.strip()),
                        )
                        conn.commit()
                        mark_workspace_dirty("Wäsche eingetragen")
                        st.toast(f"🧺 Wäsche für {titel_label} vorgemerkt!")
                        st.rerun()

        if df_w.empty:
            st.caption("Für dieses Teil wurde bisher noch keine Wäsche eingetragen.")
        else:
            st.markdown(f"**Waschhistorie ({anzahl_w}x insgesamt):**")
            for idx_w, w_row in df_w.iterrows():
                nr_w = anzahl_w - idx_w
                w_id = int(w_row["id"])
                wer_txt = f" · eingetragen von **{w_row['eingetragen_von']}**" if w_row["eingetragen_von"] else ""
                bem_txt = f" — _{w_row['bemerkung']}_" if w_row["bemerkung"] else ""
                if can_delete_wash:
                    wl1, wl2 = st.columns([5, 1])
                    wl1.write(f"**{nr_w}.** {fmt_datum(w_row['gewaschen_am'])}{wer_txt}{bem_txt}")
                    if wl2.button("🗑️", key=f"del_w_{key_ctx}_{w_id}", help="Wascheintrag löschen"):
                        conn.execute("DELETE FROM waeschen WHERE id = ?", (w_id,))
                        conn.commit()
                        mark_workspace_dirty("Wäsche gelöscht")
                        st.rerun()
                else:
                    st.write(f"**{nr_w}.** {fmt_datum(w_row['gewaschen_am'])}{wer_txt}{bem_txt}")


def render_typ_und_groesse_ausgabe(conn, df_pool, key_prefix, ausgabe_datum_default=None, reserviert_map=None):
    if df_pool.empty:
        return None, None

    reserviert_map = reserviert_map or {}
    df_pool = df_pool.copy()
    df_pool["verfuegbar"] = df_pool.apply(
        lambda r: max(0, int(r["bestand"]) - int(reserviert_map.get(int(r["id"]), 0))),
        axis=1,
    )
    df_pool = df_pool[df_pool["verfuegbar"] > 0]
    if df_pool.empty:
        return None, None

    def fmt_typ(r):
        m_str = f"{r['marke']} " if r.get("marke") and r["marke"] != "-" else ""
        return f"{m_str}{r['sorte']}"

    df_pool["typ_label"] = df_pool.apply(fmt_typ, axis=1)
    typ_optionen = sorted(df_pool["typ_label"].unique().tolist())

    c_typ, c_gr, c_dat, c_btn = st.columns([2.4, 1.9, 1.4, 1.5])
    sel_typ = c_typ.selectbox(
        "Typ / Sorte",
        typ_optionen,
        key=f"{key_prefix}_typ",
        label_visibility="collapsed",
    )

    df_gr = df_pool[df_pool["typ_label"] == sel_typ].copy()
    gr_labels = [
        f"Gr. {r['groesse']} ({int(r['verfuegbar'])}x)" for _, r in df_gr.iterrows()
    ]
    sel_gr = c_gr.selectbox(
        "Größe",
        gr_labels,
        key=f"{key_prefix}_gr",
        label_visibility="collapsed",
    )
    sel_lager_id = int(df_gr.iloc[gr_labels.index(sel_gr)]["id"])

    sel_dat = c_dat.date_input(
        "Ausgabedatum",
        value=ausgabe_datum_default or date.today(),
        key=f"{key_prefix}_dat",
        label_visibility="collapsed",
    )
    clicked = c_btn.button(
        "➕ Vormerken",
        key=f"{key_prefix}_btn",
        type="primary",
        width="stretch",
    )
    if clicked:
        return sel_lager_id, sel_dat
    return None, None


def verschiebe_bestellungen_an_wf(conn, user_anzeigename: str, wf_datum_str: str = None) -> int:
    d_wf = wf_datum_str or date.today().strftime("%Y-%m-%d")
    rows = conn.execute(
        "SELECT id, menge FROM bestellliste WHERE COALESCE(wf_status, 'offen') = 'offen'"
    ).fetchall()
    if not rows:
        return 0
    for b_id, m_val in rows:
        conn.execute(
            """
            UPDATE bestellliste
            SET wf_status = 'an_wf',
                an_wf_am = ?,
                an_wf_von = ?,
                bestellt_menge = CASE WHEN COALESCE(bestellt_menge, 0) < ? THEN ? ELSE bestellt_menge END
            WHERE id = ?
        """,
            (d_wf, user_anzeigename, int(m_val or 0), int(m_val or 0), int(b_id)),
        )
    conn.commit()
    mark_workspace_dirty("Bestellung an WF")
    return len(rows)


def baue_druck_html(df_best, auto_print=False):
    datum_str = datetime.now().strftime("%d.%m.%Y %H:%M")
    zeilen_html = ""
    for _, r in df_best.iterrows():
        mrk_txt = r["marke"] if r["marke"] and r["marke"] != "-" else "–"
        gesamt = int(r["menge"] or 0)
        bestellt = int(r.get("bestellt_menge") or 0)
        noch_offen = max(0, gesamt - bestellt)
        status_best = f"{bestellt}x bestellt / {noch_offen}x offen" if bestellt > 0 else f"{gesamt}x offen"
        vermerk_txt = r["vermerk"] if r.get("vermerk") else "–"
        zeilen_html += (
            f"<tr>"
            f"<td>{gesamt}x</td>"
            f"<td>{html.escape(str(r['kategorie']))}</td>"
            f"<td>{html.escape(str(mrk_txt))}</td>"
            f"<td>{html.escape(str(r['sorte']))}</td>"
            f"<td>Gr. {html.escape(str(r['groesse']))}</td>"
            f"<td>{html.escape(status_best)}</td>"
            f"<td>{html.escape(str(vermerk_txt))}</td>"
            f"</tr>"
        )

    auto_print_script = """
  <script>
    window.onload = function() {
      setTimeout(function() {
        window.print();
      }, 150);
    };
  </script>""" if auto_print else ""

    return f"""<!DOCTYPE html>
<html>
<head>
  <meta charset="utf-8">
  <title>Bestellliste – Feuerwehr Verwaltung</title>
  <style>
    body {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      margin: 24px;
      color: #111827;
    }}
    h2 {{ margin: 0 0 4px 0; font-size: 20px; }}
    .meta {{ color: #4b5563; font-size: 12px; margin-bottom: 16px; }}
    table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
    th, td {{ border: 1px solid #d1d5db; padding: 8px 10px; text-align: left; }}
    th {{ background: #f3f4f6; }}
    @media print {{
      body {{ margin: 0; }}
    }}
  </style>
</head>
<body>
  <h2>🚒 Bestellliste – Feuerwehr Verwaltung (Kleiderkammer)</h2>
  <div class="meta">Stand: {html.escape(datum_str)}</div>
  <table>
    <thead>
      <tr>
        <th>Gesamt</th>
        <th>Kategorie</th>
        <th>Marke</th>
        <th>Sorte / Typ</th>
        <th>Größe</th>
        <th>Bestellstatus</th>
        <th>Einzelne Hinweise / Reservierungen</th>
      </tr>
    </thead>
    <tbody>
      {zeilen_html}
    </tbody>
  </table>{auto_print_script}
</body>
</html>"""


def render_druck_widget(df_best, current_user=None, can_edit_best=False):
    doc_html = baue_druck_html(df_best, auto_print=True)
    doc_js_escaped = (
        doc_html.replace("\\", "\\\\")
        .replace("</script>", "<\\/script>")
        .replace("\r\n", "\\n")
        .replace("\n", "\\n")
        .replace('"', '\\"')
    )

    html_component = f"""
    <!DOCTYPE html>
    <html>
    <head>
      <meta charset="utf-8">
      <style>
        body {{
          font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
          margin: 0;
          padding: 4px 0;
        }}
        .print-btn {{
          background: #dc2626;
          color: #ffffff;
          border: none;
          border-radius: 8px;
          padding: 9px 16px;
          font-size: 14px;
          font-weight: 600;
          cursor: pointer;
        }}
        .print-btn:hover {{
          background: #b91c1c;
        }}
        .hint {{
          font-size: 12px;
          color: #4b5563;
          margin-top: 6px;
        }}
      </style>
    </head>
    <body>
      <button class="print-btn" onclick="openPrintWindow()">🖨️ Bestellzettel drucken</button>
      <div id="fallback-msg" class="hint"></div>
      <script>
        function openPrintWindow() {{
          var content = "{doc_js_escaped}";
          var win = window.open("", "_blank", "width=950,height=680");
          if (win) {{
            win.document.open();
            win.document.write(content);
            win.document.close();
          }} else {{
            var msg = document.getElementById("fallback-msg");
            if (msg) {{
              msg.textContent = "Popup blockiert – nutze unten die Druckansicht oder Strg+P / Cmd+P.";
            }}
          }}
        }}
      </script>
    </body>
    </html>
    """
    components.html(html_component, height=62)

    if can_edit_best and current_user is not None:
        if st.button(
            "📤 Gedruckte Positionen mit heutigem Datum als 'An Wehrführer gegeben' verbuchen",
            type="primary",
            key="move_printed_to_wf_btn",
        ):
            ws_conn = get_workspace_conn()
            moved = verschiebe_bestellungen_an_wf(ws_conn, current_user["anzeigename"])
            if moved > 0:
                st.success(f"{moved} Position(en) mit Datum ({fmt_datum(date.today())}) in 'An Wehrführer gegeben' verschoben!")
            else:
                st.info("Keine offenen Positionen zum Verschieben vorhanden.")
            st.rerun()

    if "show_inline_print" not in st.session_state:
        st.session_state["show_inline_print"] = False

    if st.button(
        "📄 Druckansicht ausblenden" if st.session_state["show_inline_print"] else "📄 Druckansicht anzeigen (verschiebt offene Posten automatisch an WF)",
        key="toggle_inline_print_btn",
    ):
        will_open = not st.session_state["show_inline_print"]
        st.session_state["show_inline_print"] = will_open
        if will_open and can_edit_best and current_user is not None:
            ws_conn = get_workspace_conn()
            moved = verschiebe_bestellungen_an_wf(ws_conn, current_user["anzeigename"])
            if moved > 0:
                st.toast(f"📋 {moved} Position(en) automatisch mit Datum ({fmt_datum(date.today())}) an Wehrführer verschoben.")
        st.rerun()

    if st.session_state["show_inline_print"]:
        components.html(baue_druck_html(df_best, auto_print=False), height=340, scrolling=True)


def lade_aktuellen_user():
    uid = st.session_state.get("auth_user_id")
    if not uid:
        return None
    cached_u = st.session_state.get("cached_auth_user")
    if cached_u and int(cached_u.get("id", -1)) == int(uid):
        return cached_u

    conn = get_remote_conn()
    try:
        row = conn.execute(
            """
            SELECT id, username, anzeigename, pw_hash, salt, ist_admin, aktiv, pw_muss_geaendert_werden,
                   perm_kameraden, perm_lager, perm_einbuchen, perm_stammdaten, perm_bestellliste,
                   COALESCE(spind_scope, 'all'), COALESCE(erlaubte_spinde, '[]'), COALESCE(letzter_login, '')
            FROM benutzer WHERE id = ?
        """,
            (int(uid),),
        ).fetchone()
    finally:
        conn.close()

    if not row or int(row[6]) != 1:
        st.session_state["auth_user_id"] = None
        st.session_state.pop("cached_auth_user", None)
        return None

    user_obj = {
        "id": int(row[0]),
        "username": row[1],
        "anzeigename": row[2],
        "pw_hash": row[3],
        "salt": row[4],
        "ist_admin": int(row[5]) == 1,
        "pw_muss_geaendert_werden": int(row[7]) == 1,
        "perm_kameraden": row[8],
        "perm_lager": row[9],
        "perm_einbuchen": row[10],
        "perm_stammdaten": row[11],
        "perm_bestellliste": row[12],
        "spind_scope": row[13] or "all",
        "erlaubte_spinde": parse_spind_list(row[14]),
        "letzter_login": row[15] or "",
    }
    st.session_state["cached_auth_user"] = user_obj
    return user_obj


def filter_kameraden_fuer_user(df_kam: pd.DataFrame, user: dict) -> pd.DataFrame:
    if user["ist_admin"] or user.get("spind_scope", "all") == "all":
        return df_kam
    erlaubte = set(user.get("erlaubte_spinde", []))
    if not erlaubte or df_kam.empty:
        return df_kam.iloc[0:0]

    def darf_sehen(row) -> bool:
        sp = str(row.get("spindnummer") or "").strip()
        kid = str(int(row["id"]))
        return (sp and sp in erlaubte) or (f"kam:{kid}" in erlaubte)

    return df_kam[df_kam.apply(darf_sehen, axis=1)].copy()


# ==========================================
# LOGIN-PRÜFUNG
# ==========================================
current_user = lade_aktuellen_user()

if current_user is None:
    st.title("🚒 Feuerwehr Verwaltung – Anmeldung")
    col_pad1, col_login, col_pad2 = st.columns([1, 1.5, 1])
    with col_login:
        with st.form("login_form"):
            st.subheader("Bitte anmelden")
            u_in = st.text_input("Benutzername")
            p_in = st.text_input("Passwort", type="password")
            if st.form_submit_button("🔐 Anmelden", type="primary", width="stretch"):
                clean_user = u_in.strip()
                rem_lock = get_login_lock_remaining(clean_user)
                if rem_lock > 0:
                    mins, secs = divmod(rem_lock, 60)
                    st.error(f"Zu viele Fehlversuche. Bitte {mins}m {secs:02d}s warten.")
                else:
                    conn = get_remote_conn()
                    try:
                        u_row = conn.execute(
                            "SELECT id, pw_hash, salt, aktiv, COALESCE(letzter_login, '') FROM benutzer WHERE username = ?",
                            (clean_user,),
                        ).fetchone()
                        if not u_row:
                            rem_after = record_failed_login(clean_user)
                            if rem_after > 0:
                                mins, secs = divmod(rem_after, 60)
                                st.error(f"Zu viele Fehlversuche. Login für {mins}m {secs:02d}s gesperrt.")
                            else:
                                st.error("Benutzername oder Passwort falsch.")
                        elif int(u_row[3]) != 1:
                            st.error("Dieses Benutzerkonto ist deaktiviert. Bitte beim Admin melden.")
                        elif verify_password(p_in, u_row[1], u_row[2]):
                            uid_login = int(u_row[0])
                            vorheriger_login = u_row[4] or ""
                            jetzt_ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                            conn.execute(
                                "UPDATE benutzer SET letzter_login = ? WHERE id = ?",
                                (jetzt_ts, uid_login),
                            )
                            conn.commit()
                            clear_failed_login(clean_user)
                            st.session_state["auth_user_id"] = uid_login
                            st.session_state.pop("cached_auth_user", None)
                            st.session_state["vorheriger_login_dieser_session"] = vorheriger_login
                            st.session_state["show_dashboard"] = True
                            with st.spinner("Lade kompletten Datenbestand in den Arbeitsspeicher..."):
                                load_workspace_from_remote()
                            st.rerun()
                        else:
                            rem_after = record_failed_login(clean_user)
                            if rem_after > 0:
                                mins, secs = divmod(rem_after, 60)
                                st.error(f"Zu viele Fehlversuche. Login für {mins}m {secs:02d}s gesperrt.")
                            else:
                                st.error("Benutzername oder Passwort falsch.")
                    finally:
                        conn.close()

        st.caption("Erst-Login Admin (falls noch nicht geändert): `admin` · `admin123`")
    st.stop()


# ==========================================
# PFLICHT-PASSWORTÄNDERUNG
# ==========================================
if current_user["pw_muss_geaendert_werden"]:
    st.title("🔑 Eigenes Passwort festlegen")
    st.info(
        f"Hallo **{current_user['anzeigename']}** (`{current_user['username']}`) – "
        "du nutzt aktuell ein Start- oder zurückgesetztes Passwort. Bitte lege jetzt dein eigenes Passwort fest."
    )
    col_p1, col_p_box, col_p2 = st.columns([1, 1.5, 1])
    with col_p_box:
        with st.form("force_pw_change"):
            neu_anzeige = st.text_input("Anzeigename", value=current_user["anzeigename"])
            p_neu1 = st.text_input("Neues Passwort (mind. 6 Zeichen)*", type="password")
            p_neu2 = st.text_input("Neues Passwort wiederholen*", type="password")
            b_ok, b_out = st.columns([2, 1])
            if b_ok.form_submit_button("💾 Passwort speichern", type="primary", width="stretch"):
                if len(p_neu1) < 6:
                    st.error("Das Passwort muss mindestens 6 Zeichen lang sein.")
                elif p_neu1 != p_neu2:
                    st.error("Die beiden Passwörter stimmen nicht überein.")
                else:
                    pw_h, salt_h = hash_password(p_neu1)
                    conn = get_remote_conn()
                    try:
                        conn.execute(
                            """
                            UPDATE benutzer
                            SET anzeigename = ?, pw_hash = ?, salt = ?, pw_muss_geaendert_werden = 0
                            WHERE id = ?
                        """,
                            (neu_anzeige.strip() or current_user["anzeigename"], pw_h, salt_h, current_user["id"]),
                        )
                        conn.commit()
                    finally:
                        conn.close()
                    st.session_state.pop("cached_auth_user", None)
                    st.success("Dein neues Passwort ist gespeichert!")
                    st.rerun()
            if b_out.form_submit_button("Abmelden", width="stretch"):
                st.session_state["auth_user_id"] = None
                st.session_state.pop("cached_auth_user", None)
                st.rerun()
    st.stop()


# Sicherstellen, dass Workspace geladen ist (z.B. nach Browser-Refresh)
if not st.session_state.get("workspace_loaded") or st.session_state.get("workspace_conn") is None:
    with st.spinner("Lade Datenbestand in deinen Arbeitsbereich..."):
        load_workspace_from_remote()


# ==========================================
# KOPFZEILE, SPEICHER-STATUSLEISTE, AKTUALISIEREN, MEIN KONTO & LOGOUT
# ==========================================
is_eigener_spind_profil = (not current_user["ist_admin"]) and (current_user.get("spind_scope", "all") == "assigned")

head_c1, head_c2, head_c3, head_c4 = st.columns([2.6, 1.2, 1.1, 1.7])
head_c1.title("🚒 Feuerwehr Verwaltung")
bereich_aktiv = head_c2.selectbox(
    "Bereich",
    ["👕 Kleiderkammer"],
    label_visibility="collapsed",
)
with head_c3:
    if st.button("🔄 Neu laden", help="Aktuellen Stand frisch aus der Datenbank herunterladen", width="stretch"):
        st.session_state.pop("cached_auth_user", None)
        with st.spinner("Lade aktuellen Stand neu..."):
            load_workspace_from_remote()
        st.toast("🔄 Daten frisch aus der Datenbank geladen!")
        st.rerun()
    dash_open = st.session_state.get("show_dashboard", False)
    if st.button("🏠 Start-Board" if not dash_open else "✖️ Board zu", width="stretch"):
        st.session_state["show_dashboard"] = not dash_open
        st.rerun()

with head_c4:
    if current_user["ist_admin"]:
        rolle_badge = "👑 Admin"
    elif is_eigener_spind_profil:
        sp_txt = ", ".join([s for s in current_user["erlaubte_spinde"] if not s.startswith("kam:")])
        rolle_badge = f"🪪 Mein Spind ({sp_txt})" if sp_txt else "🪪 Mein Spind"
    else:
        rolle_badge = "📋 Organisator"
    st.write(f"**{current_user['anzeigename']}** (`{current_user['username']}`) · {rolle_badge}")
    hc_a, hc_b = st.columns(2)
    if hc_a.button("⚙️ Mein Konto", width="stretch"):
        st.session_state["show_mein_konto"] = not st.session_state.get("show_mein_konto", False)
        st.rerun()
    if hc_b.button("🚪 Abmelden", width="stretch"):
        st.session_state["auth_user_id"] = None
        st.session_state.pop("cached_auth_user", None)
        st.session_state["show_mein_konto"] = False
        st.session_state["workspace_loaded"] = False
        st.session_state["dirty_actions"] = []
        st.rerun()


# ==========================================
# ZENTRALE SPEICHERLEISTE (GEBÜNDELTES HOCHLADEN)
# ==========================================
dirty_list = st.session_state.get("dirty_actions", [])
if dirty_list:
    with st.container(border=True):
        sc_info, sc_save, sc_discard = st.columns([3.2, 1.8, 1.2])
        letzte_aktionen = ", ".join(dict.fromkeys(dirty_list[-4:]))
        sc_info.warning(
            f"🟡 **{len(dirty_list)} ungespeicherte {'Änderung' if len(dirty_list) == 1 else 'Änderungen'}** "
            f"im Arbeitsbereich ({letzte_aktionen}) – noch nicht in der Cloud gespeichert!"
        )
        if sc_save.button("💾 Jetzt alles in Datenbank speichern", type="primary", width="stretch"):
            with st.spinner("Speichere alle Änderungen gebündelt in der Datenbank..."):
                save_workspace_to_remote()
            st.toast("✅ Alle Änderungen erfolgreich in der Datenbank gespeichert!")
            st.rerun()
        if sc_discard.button("↩️ Verwerfen", help="Ungespeicherte Änderungen verwerfen und Stand neu laden", width="stretch"):
            with st.spinner("Setze Arbeitsbereich zurück..."):
                load_workspace_from_remote()
            st.toast("↩️ Änderungen verworfen und Stand neu geladen.")
            st.rerun()
else:
    st.caption("🟢 Alle Änderungen gespeichert · Arbeitsbereich läuft verzögerungsfrei im Arbeitsspeicher.")


# ==========================================
# BEGRÜSSUNGSDASHBOARD
# ==========================================
if st.session_state.get("show_dashboard", False):
    df_kam_dash = filter_kameraden_fuer_user(query_df("SELECT * FROM kameraden ORDER BY name"), current_user)
    df_soll_dash = query_df("SELECT * FROM soll_ausstattung ORDER BY kategorie_name")
    df_ausg_dash = query_df("SELECT kamerad_id, lager_id, menge, ausgegeben_am FROM ausgaben WHERE zurueckgenommen_am IS NULL")
    if not df_ausg_dash.empty:
        df_lag_kat_dash = query_df("SELECT id, kategorie FROM lager")
        df_ausg_dash = df_ausg_dash.merge(df_lag_kat_dash, left_on="lager_id", right_on="id", how="left")

    df_eingaenge_dash = query_df("SELECT * FROM lager_eingaenge ORDER BY id DESC LIMIT 25")
    df_angekommen_dash = query_df(
        """
        SELECT h.id, h.anzahl, h.hinweis, h.kamerad_id, h.kamerad_name, h.artikel_bezeichnung, h.abgeholt_am,
               b.kategorie, b.marke, b.sorte, b.groesse
        FROM bestell_hinweise h
        JOIN bestellliste b ON h.bestell_id = b.id
        WHERE COALESCE(h.abgeholt, 0) = 1
        ORDER BY h.id DESC
    """
    )

    vorher_login_str = st.session_state.get("vorheriger_login_dieser_session") or current_user.get("letzter_login") or ""
    vorher_login_dt = None
    if vorher_login_str:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
            try:
                vorher_login_dt = datetime.strptime(str(vorher_login_str)[:19], fmt)
                break
            except ValueError:
                pass

    with st.container(border=True):
        d_top1, d_top2 = st.columns([4, 1])
        d_top1.subheader(f"👋 Willkommen zurück, {current_user['anzeigename']}!")
        if d_top2.button("Board schließen", type="primary", width="stretch"):
            st.session_state["show_dashboard"] = False
            st.rerun()

        if not df_angekommen_dash.empty:
            for _, ak_r in df_angekommen_dash.iterrows():
                k_nm = str(ak_r.get("kamerad_name") or "").strip()
                art_bez = str(ak_r.get("artikel_bezeichnung") or "").strip()
                if not art_bez:
                    mrk_t = f"{ak_r['marke']} " if ak_r.get("marke") and ak_r["marke"] != "-" else ""
                    art_bez = f"{mrk_t}{ak_r['sorte']} (Gr. {ak_r['groesse']})"
                if k_nm:
                    genitiv = f"{k_nm}s" if not k_nm.endswith(("s", "ß", "x", "z")) else f"{k_nm}'"
                    st.success(
                        f"📦 **{genitiv} {art_bez} ist da!** (Eingetroffen am {fmt_datum(ak_r.get('abgeholt_am'))}) – "
                        f"bleibt hier angezeigt, bis die Ausgabe im Spind gebucht ist."
                    )
                else:
                    st.info(
                        f"📦 **Eingetroffen:** {art_bez} ({ak_r.get('hinweis') or 'für Kamerad'}) – "
                        f"am {fmt_datum(ak_r.get('abgeholt_am'))}."
                    )

        fehlende_items = ermittle_fehlende_soll_liste(df_kam_dash, df_soll_dash, df_ausg_dash)

        dc1, dc2 = st.columns(2)
        with dc1:
            st.markdown("#### 🎯 Wem fehlt was an Sollbekleidung?")
            if not fehlende_items:
                st.caption("Aktuell fehlt niemandem etwas an der Sollbekleidung (oder es sind noch keine Soll-Vorgaben gesetzt).")
            else:
                for fi in fehlende_items[:15]:
                    sp_info = f" (Spind {fi['spindnummer']})" if fi["spindnummer"] else ""
                    st.write(
                        f"• **{fi['kamerad_name']}**{sp_info}: fehlt **{fi['fehlt']}x {fi['kategorie']}** "
                        f"_(Ist {fi['ist']}/{fi['soll']} · {fi['profil_grund']})_"
                    )
                if len(fehlende_items) > 15:
                    st.caption(f"... und {len(fehlende_items) - 15} weitere Einträge.")

            st.markdown("#### 🕒 Änderungen seit deinem letzten Login")
            if not vorher_login_dt:
                st.caption("Erster Login – ab dem nächsten Login werden Änderungen seit diesem Zeitpunkt verglichen.")
            else:
                st.caption(f"Letzter bekannter Login-Stand: **{vorher_login_dt.strftime('%d.%m.%Y %H:%M')}**")
                neu_ausgaben = 0
                if not df_ausg_dash.empty and "ausgegeben_am" in df_ausg_dash.columns:
                    for _, ar in df_ausg_dash.iterrows():
                        ad = parse_date_safe(ar.get("ausgegeben_am"))
                        if ad and ad >= vorher_login_dt.date():
                            neu_ausgaben += 1
                st.write(
                    f"• Aktuell offene Soll-Fehlteile gesamt: **{sum(x['fehlt'] for x in fehlende_items)} Stück** "
                    f"bei **{len({x['kamerad_id'] for x in fehlende_items})} Kameraden**."
                )
                st.write(f"• Ausgaben im Zeitraum ab deinem letzten Login-Tag: **{neu_ausgaben} Buchung(en)**.")

        with dc2:
            st.markdown("#### 📥 Neuer Bestand im Lager (durch andere Profile eingepflegt)")
            if df_eingaenge_dash.empty:
                st.caption("Noch keine neuen Bestandseinbuchungen protokolliert.")
            else:
                fremde_eingaenge = df_eingaenge_dash[
                    df_eingaenge_dash["eingebucht_von"].fillna("") != current_user["anzeigename"]
                ]
                zeige_df = fremde_eingaenge if not fremde_eingaenge.empty else df_eingaenge_dash
                for _, er in zeige_df.head(8).iterrows():
                    mrk_e = f"{er['marke']} " if er.get("marke") and er["marke"] != "-" else ""
                    von_e = er.get("eingebucht_von") or "Unbekannt"
                    st.write(
                        f"• **{int(er['menge'] or 0)}x** {er['kategorie']} – {mrk_e}{er['sorte']} "
                        f"(Gr. {er['groesse']})  \n  _eingepflegt von **{von_e}** am {fmt_datum(er.get('eingebucht_am'))}_"
                    )


if st.session_state.get("show_mein_konto", False):
    with st.container(border=True):
        st.subheader(f"⚙️ Mein Konto – Login: `{current_user['username']}`")
        st.caption("Dein Login-Benutzername bleibt fest. Anzeigename und Passwort kannst du hier jederzeit selbst ändern.")

        mk_c1, mk_c2 = st.columns(2)
        with mk_c1:
            with st.form("mein_anzeigename_form"):
                st.markdown("**Anzeigename ändern**")
                mein_name_in = st.text_input("Neuer Anzeigename*", value=current_user["anzeigename"])
                if st.form_submit_button("Anzeigename speichern", type="primary"):
                    if mein_name_in.strip():
                        conn = get_remote_conn()
                        try:
                            conn.execute(
                                "UPDATE benutzer SET anzeigename = ? WHERE id = ?",
                                (mein_name_in.strip(), current_user["id"]),
                            )
                            conn.commit()
                        finally:
                            conn.close()
                        st.session_state.pop("cached_auth_user", None)
                        st.success("Anzeigename aktualisiert!")
                        st.rerun()
                    else:
                        st.error("Bitte einen Anzeigenamen eingeben.")

        with mk_c2:
            with st.form("mein_passwort_form", clear_on_submit=True):
                st.markdown("**Eigenes Passwort ändern**")
                akt_pw_in = st.text_input("Aktuelles Passwort*", type="password")
                neu_pw1_in = st.text_input("Neues Passwort (mind. 6 Zeichen)*", type="password")
                neu_pw2_in = st.text_input("Neues Passwort bestätigen*", type="password")
                if st.form_submit_button("Passwort ändern", type="primary"):
                    if not verify_password(akt_pw_in, current_user["pw_hash"], current_user["salt"]):
                        st.error("Das aktuelle Passwort ist nicht korrekt.")
                    elif len(neu_pw1_in) < 6:
                        st.error("Das neue Passwort muss mindestens 6 Zeichen lang sein.")
                    elif neu_pw1_in != neu_pw2_in:
                        st.error("Die beiden neuen Passwörter stimmen nicht überein.")
                    else:
                        pw_h, salt_h = hash_password(neu_pw1_in)
                        conn = get_remote_conn()
                        try:
                            conn.execute(
                                "UPDATE benutzer SET pw_hash = ?, salt = ?, pw_muss_geaendert_werden = 0 WHERE id = ?",
                                (pw_h, salt_h, current_user["id"]),
                            )
                            conn.commit()
                        finally:
                            conn.close()
                        st.session_state.pop("cached_auth_user", None)
                        st.success("Dein Passwort wurde erfolgreich geändert!")
                        st.rerun()


sichtbare_tabs = []
if is_eigener_spind_profil:
    sichtbare_tabs.append(("kameraden", "🪪 Mein Spind & Wäschen"))
else:
    if current_user["ist_admin"] or current_user["perm_kameraden"] != "none":
        sichtbare_tabs.append(("kameraden", "👤 Kameraden & Ausgabe"))
    if current_user["ist_admin"] or current_user["perm_lager"] != "none":
        sichtbare_tabs.append(("lager", "📦 Lagerbestand"))
    if current_user["ist_admin"] or current_user["perm_einbuchen"] == "edit":
        sichtbare_tabs.append(("einbuchen", "➕ Bestand einbuchen"))
    if current_user["ist_admin"] or current_user["perm_stammdaten"] != "none":
        sichtbare_tabs.append(("stammdaten", "🏷️ Kategorien, Marken & Sorten"))
    if current_user["ist_admin"] or current_user["perm_bestellliste"] != "none":
        sichtbare_tabs.append(("bestellliste", "🛒 Bestellliste"))
    if current_user["ist_admin"]:
        sichtbare_tabs.append(("admin", "🔐 Benutzer & Rechte"))

if not sichtbare_tabs:
    st.warning("Für dein Konto sind aktuell keine Bereiche freigeschaltet. Bitte wende dich an den Administrator.")
    st.stop()

tab_objs = st.tabs([label for _, label in sichtbare_tabs])
tab_map = {key: tab_objs[idx] for idx, (key, _) in enumerate(sichtbare_tabs)}


# ==========================================
# TAB 1: KAMERADEN / MEIN SPIND, SOLL/IST, SAMMELAUSGABE & WASCHMENÜ
# ==========================================
if "kameraden" in tab_map:
    with tab_map["kameraden"]:
        can_manage_spind = (not is_eigener_spind_profil) and (
            current_user["ist_admin"] or current_user["perm_kameraden"] == "edit"
        )
        can_log_wash = is_eigener_spind_profil or can_manage_spind
        can_delete_wash = can_manage_spind
        ws = get_workspace_conn()

        if can_manage_spind:
            with st.expander("➕ Neuen Kameraden anlegen"):
                with st.form("neuer_kamerad", clear_on_submit=True):
                    fc1, fc2, fc3 = st.columns([2, 1, 1.3])
                    name = fc1.text_input("Vor- und Nachname*")
                    spind = fc2.text_input("Spindnummer", placeholder="z.B. 14")
                    eintritt_in = fc3.date_input("Eintrittsdatum", value=date.today())

                    nc1, nc2, nc3 = st.columns([1.2, 1.2, 2.6])
                    ist_agt = nc1.checkbox("🔥 Atemschutzgeräteträger (AGT)")
                    ist_neu = nc2.checkbox("🌱 Neu / Anwärter (< 1 Jahr)")
                    notiz = nc3.text_input("Notiz (optional)", placeholder="z.B. Hinweise")

                    if st.form_submit_button("Kamerad anlegen", type="primary"):
                        if name.strip():
                            eintritt_str = eintritt_in.strftime("%Y-%m-%d") if eintritt_in else ""
                            ws.execute(
                                """
                                INSERT INTO kameraden (name, spindnummer, telefonnummer, ist_agt, ist_neu, eintrittsdatum, notiz)
                                VALUES (?, ?, '', ?, ?, ?, ?)
                            """,
                                (
                                    name.strip(),
                                    spind.strip(),
                                    1 if ist_agt else 0,
                                    1 if ist_neu else 0,
                                    eintritt_str,
                                    notiz.strip(),
                                ),
                            )
                            ws.commit()
                            mark_workspace_dirty(f"Kamerad: {name.strip()}")
                            st.toast(f"👤 {name.strip()} angelegt (Speichern nicht vergessen)")
                            st.rerun()
                        else:
                            st.error("Bitte einen Namen eingeben.")
        elif is_eigener_spind_profil:
            st.caption("🪪 Persönliche Spindansicht – Hier siehst du deine zugewiesene Kleidung und kannst Wäschen eintragen.")
        else:
            st.caption("🔒 Lesemodus – Du kannst Kameraden und ihre Ausstattung einsehen, aber nichts ändern.")

        df_kam_all = query_df("SELECT * FROM kameraden ORDER BY name")
        df_kam = filter_kameraden_fuer_user(df_kam_all, current_user)

        if df_kam.empty:
            if is_eigener_spind_profil:
                st.warning("Deinem Benutzerkonto ist aktuell noch kein vorhandener Spind zugeordnet. Bitte wende dich an einen Organisator.")
            else:
                st.info("Noch keine Kameraden angelegt.")
        else:
            def format_kam_label(r):
                badges = []
                if int(r.get("ist_agt") or 0) == 1:
                    badges.append("🔥 AGT")
                if ist_neuer_kamerad(r):
                    badges.append("🌱 Neu")
                elif ist_mindestens_1_jahr_dabei(r):
                    badges.append("⭐ ≥1J")
                badge_txt = f"  {' · '.join(badges)}" if badges else ""
                spind_txt = f" (Spind {r['spindnummer']})" if r.get("spindnummer") else ""
                return f"{r['name']}{spind_txt}{badge_txt}"

            if is_eigener_spind_profil:
                if len(df_kam) == 1:
                    kam = df_kam.iloc[0]
                else:
                    kam_labels = [format_kam_label(r) for _, r in df_kam.iterrows()]
                    auswahl_label = st.selectbox("Zugeordneter Spind", kam_labels)
                    kam = df_kam.iloc[kam_labels.index(auswahl_label)]
            else:
                s_col, k_col, d_col = st.columns([2, 3, 1])
                such_kam = s_col.text_input("🔍 Suche (Name / Spind)", placeholder="Name oder Spind...")

                if such_kam.strip():
                    q = such_kam.strip().lower()
                    df_kam_filtered = df_kam[
                        df_kam["name"].str.lower().str.contains(q, na=False)
                        | df_kam["spindnummer"].fillna("").str.lower().str.contains(q, na=False)
                    ]
                    if df_kam_filtered.empty:
                        df_kam_filtered = df_kam
                else:
                    df_kam_filtered = df_kam

                kam_labels = [format_kam_label(r) for _, r in df_kam_filtered.iterrows()]
                auswahl_label = k_col.selectbox("Kamerad auswählen", kam_labels)
                kam = df_kam_filtered.iloc[kam_labels.index(auswahl_label)]

                if can_manage_spind:
                    with d_col:
                        st.write("")
                        if st.button("🗑️ Löschen", key="del_kam", width="stretch"):
                            kam_del_id = int(kam["id"])
                            ausg = ws.execute(
                                "SELECT lager_id, menge FROM ausgaben WHERE kamerad_id = ? AND zurueckgenommen_am IS NULL",
                                (kam_del_id,),
                            ).fetchall()
                            for l_id, m in ausg:
                                ws.execute(
                                    "UPDATE lager SET bestand = bestand + ? WHERE id = ?",
                                    (m, l_id),
                                )
                                pruefe_mindestbestand_fuer_lager(ws, int(l_id), notify=False)
                            ws.execute("DELETE FROM ausgaben WHERE kamerad_id = ?", (kam_del_id,))
                            ws.execute("DELETE FROM kameraden WHERE id = ?", (kam_del_id,))
                            ws.commit()
                            mark_workspace_dirty("Kamerad gelöscht")
                            if "sammelausgabe_korb" in st.session_state:
                                st.session_state["sammelausgabe_korb"].pop(kam_del_id, None)
                            st.rerun()

            kam_id = int(kam["id"])
            status_tags = []
            if int(kam.get("ist_agt") or 0) == 1:
                status_tags.append("🔥 **AGT**")
            if ist_neuer_kamerad(kam):
                status_tags.append("🌱 **Neu (< 1 Jahr)**")
            elif ist_mindestens_1_jahr_dabei(kam):
                status_tags.append("⭐ **≥ 1 Jahr aktiv (1-Jahres-Soll freigeschaltet)**")
            tags_str = f"  {' · '.join(status_tags)}" if status_tags else ""
            eintritt_anzeige = fmt_datum(kam.get("eintrittsdatum")) if kam.get("eintrittsdatum") else "–"

            st.info(
                f"**{kam['name']}**{tags_str}  |  "
                f"Spind: **{kam['spindnummer'] or '–'}**  |  "
                f"Eintritt: **{eintritt_anzeige}**"
                + (f"  |  Notiz: *{kam['notiz']}*" if kam.get("notiz") else "")
            )

            sammel_items = get_sammelkorb_fuer_kamerad(kam_id)
            reserviert_map = {}
            for it in sammel_items:
                l_id = int(it["lager_id"])
                reserviert_map[l_id] = reserviert_map.get(l_id, 0) + 1

            if can_manage_spind and sammel_items:
                with st.container(border=True):
                    st.markdown(f"#### 🛒 Vorgemerkte Sammelausgabe ({len(sammel_items)} {'Teil' if len(sammel_items) == 1 else 'Teile'})")
                    for idx, it in enumerate(sammel_items):
                        ic1, ic2 = st.columns([5, 1])
                        ic1.write(f"• **{it['label']}** _(Datum: {fmt_datum(it['ausgabe_datum'])})_")
                        if ic2.button("Entfernen", key=f"rem_sammel_{kam_id}_{idx}"):
                            st.session_state["sammelausgabe_korb"][kam_id].pop(idx)
                            st.rerun()

                    sb1, sb2 = st.columns([2.5, 1.2])
                    if sb1.button(
                        f"✅ Alle {len(sammel_items)} Teile in Spind übernehmen",
                        type="primary",
                        width="stretch",
                    ):
                        cnt = sammelausgabe_durchfuehren(
                            ws,
                            kam_id,
                            sammel_items,
                            ausgeber_name=current_user["anzeigename"],
                        )
                        st.session_state["sammelausgabe_korb"][int(kam_id)] = []
                        st.toast(f"✅ {cnt} Teile für {kam['name']} gebucht (oben speichern!)")
                        st.rerun()
                    if sb2.button("Liste leeren", width="stretch"):
                        st.session_state["sammelausgabe_korb"][kam_id] = []
                        st.rerun()

            if can_manage_spind:
                with st.expander("✏️ Kameradendaten bearbeiten"):
                    with st.form(f"edit_kam_{kam_id}"):
                        ec1, ec2, ec3 = st.columns([2, 1, 1.3])
                        e_name = ec1.text_input("Vor- und Nachname*", value=kam["name"])
                        e_spind = ec2.text_input("Spindnummer", value=kam["spindnummer"] or "")
                        e_eintritt_val = parse_date_safe(kam.get("eintrittsdatum")) or date.today()
                        e_eintritt = ec3.date_input("Eintrittsdatum", value=e_eintritt_val)

                        en1, en2, en3 = st.columns([1.2, 1.2, 2.6])
                        e_agt = en1.checkbox(
                            "🔥 Atemschutzgeräteträger (AGT)",
                            value=bool(int(kam.get("ist_agt") or 0) == 1),
                        )
                        e_neu = en2.checkbox(
                            "🌱 Neu / Anwärter (< 1 Jahr)",
                            value=bool(int(kam.get("ist_neu") or 0) == 1),
                        )
                        e_notiz = en3.text_input("Notiz", value=kam["notiz"] or "")

                        if st.form_submit_button("Änderungen übernehmen"):
                            if e_name.strip():
                                e_eintritt_str = e_eintritt.strftime("%Y-%m-%d") if e_eintritt else ""
                                ws.execute(
                                    """
                                    UPDATE kameraden
                                    SET name = ?, spindnummer = ?, ist_agt = ?, ist_neu = ?, eintrittsdatum = ?, notiz = ?
                                    WHERE id = ?
                                """,
                                    (
                                        e_name.strip(),
                                        e_spind.strip(),
                                        1 if e_agt else 0,
                                        1 if e_neu else 0,
                                        e_eintritt_str,
                                        e_notiz.strip(),
                                        kam_id,
                                    ),
                                )
                                ws.commit()
                                mark_workspace_dirty(f"Kamerad geändert: {e_name.strip()}")
                                st.rerun()
                            else:
                                st.error("Name darf nicht leer sein.")

            df_besitz_aktuell = query_df(
                """
                SELECT a.id as ausgabe_id, l.id as lager_id, l.kategorie, l.marke, l.sorte, l.groesse,
                       a.menge, a.ausgegeben_am, COALESCE(a.ausgegeben_von, '') as ausgegeben_von
                FROM ausgaben a
                JOIN lager l ON a.lager_id = l.id
                WHERE a.kamerad_id = ? AND a.zurueckgenommen_am IS NULL
                ORDER BY a.ausgegeben_am DESC, a.id DESC
            """,
                params=(kam_id,),
            )

            df_besitz_zurueck = query_df(
                """
                SELECT a.id as ausgabe_id, l.kategorie, l.marke, l.sorte, l.groesse,
                       a.menge, a.ausgegeben_am, COALESCE(a.ausgegeben_von, '') as ausgegeben_von,
                       a.zurueckgenommen_am, COALESCE(a.zurueckgenommen_von, '') as zurueckgenommen_von
                FROM ausgaben a
                JOIN lager l ON a.lager_id = l.id
                WHERE a.kamerad_id = ? AND a.zurueckgenommen_am IS NOT NULL
                ORDER BY a.zurueckgenommen_am DESC, a.id DESC
            """,
                params=(kam_id,),
            )

            if is_eigener_spind_profil:
                bereich_modus = "📦 Freie Ausgabe & Historie"
            else:
                bereich_modus = st.radio(
                    "Bereich:",
                    ["🎯 Soll / Ist (Einkleidung)", "📦 Freie Ausgabe & Historie"],
                    horizontal=True,
                    label_visibility="collapsed",
                )
                st.divider()

            if bereich_modus == "🎯 Soll / Ist (Einkleidung)":
                df_soll = query_df("SELECT * FROM soll_ausstattung ORDER BY kategorie_name")

                if df_soll.empty:
                    st.info(
                        "Noch keine Soll-Kategorien festgelegt. Lege unter **'🏷️ Kategorien, Marken & Sorten' → 4. Soll-Ausstattung** fest, welche Kleidung Kameraden erhalten sollen."
                    )
                else:
                    for _, s_row in df_soll.iterrows():
                        kat_n = s_row["kategorie_name"]
                        soll_anz, soll_grund = berechne_soll_fuer_kamerad(kam, s_row)
                        if soll_anz <= 0:
                            continue

                        treffer_kat = df_besitz_aktuell[df_besitz_aktuell["kategorie"] == kat_n]
                        ist_anz = int(treffer_kat["menge"].sum()) if not treffer_kat.empty else 0
                        vorgemerkt_kat = sum(1 for x in sammel_items if x["kategorie"] == kat_n)
                        fehlt_anz = max(0, soll_anz - ist_anz - vorgemerkt_kat)

                        icon = "✅" if fehlt_anz == 0 else "❌"
                        if fehlt_anz == 0 and vorgemerkt_kat > 0:
                            status_label = f"Vorgemerkt ({vorgemerkt_kat}x)"
                        elif fehlt_anz == 0:
                            status_label = "Vollständig"
                        else:
                            status_label = f"Fehlt: {fehlt_anz}x"

                        with st.container(border=True):
                            h1, h2 = st.columns([3, 1.3])
                            h1.write(f"{icon} **{kat_n}** ({ist_anz}/{soll_anz})  \n  _Profil: {soll_grund}_")
                            h2.write(f"**{status_label}**")

                            for _, b_row in treffer_kat.iterrows():
                                ausg_id = int(b_row["ausgabe_id"])
                                mrk_txt = f"{b_row['marke']} " if b_row["marke"] and b_row["marke"] != "-" else ""
                                item_titel = f"{kat_n} – {mrk_txt}{b_row['sorte']} (Gr. {b_row['groesse']})"
                                ausgeber_info = f" · Ausgeber: **{b_row['ausgegeben_von']}**" if b_row["ausgegeben_von"] else ""
                                if can_manage_spind:
                                    bc1, bc2, bc3 = st.columns([4, 1.5, 1])
                                    bc1.write(
                                        f"• {mrk_txt}{b_row['sorte']} (Gr. {b_row['groesse']})  \n"
                                        f"  _Ausgegeben am: **{fmt_datum(b_row['ausgegeben_am'])}**{ausgeber_info}_"
                                    )
                                    ret_dat = bc2.date_input(
                                        "Rücknahmedatum",
                                        value=date.today(),
                                        key=f"ret_dat_{ausg_id}",
                                        label_visibility="collapsed",
                                    )
                                    if bc3.button("Rückgabe", key=f"soll_ret_{ausg_id}"):
                                        rueckgabe_durchfuehren(
                                            ws,
                                            ausg_id,
                                            int(b_row["lager_id"]),
                                            ret_dat,
                                            ruecknehmer_name=current_user["anzeigename"],
                                        )
                                        st.rerun()
                                else:
                                    st.write(
                                        f"• {mrk_txt}{b_row['sorte']} (Gr. {b_row['groesse']}) – "
                                        f"_Ausgegeben am: **{fmt_datum(b_row['ausgegeben_am'])}**{ausgeber_info}_"
                                    )

                                render_waschmenue(
                                    ws,
                                    ausg_id,
                                    item_titel,
                                    current_user,
                                    can_log_wash=can_log_wash,
                                    can_delete_wash=can_delete_wash,
                                    key_ctx="soll",
                                )

                            if fehlt_anz > 0 and can_manage_spind:
                                df_passend = query_df(
                                    """
                                    SELECT * FROM lager
                                    WHERE kategorie = ? AND bestand > 0
                                    ORDER BY sorte, marke, groesse
                                """,
                                    params=(kat_n,),
                                )
                                if df_passend.empty:
                                    st.caption(f"Kein Bestand für '{kat_n}' im Lager.")
                                else:
                                    st.caption("Typ/Sorte wählen → Größe & Datum → auf Sammelausgabe vormerken:")
                                    chosen_l_id, chosen_dat = render_typ_und_groesse_ausgabe(
                                        ws,
                                        df_passend,
                                        key_prefix=f"soll_{kam_id}_{kat_n}",
                                        reserviert_map=reserviert_map,
                                    )
                                    if chosen_l_id is not None:
                                        if add_zu_sammelkorb(ws, kam_id, chosen_l_id, chosen_dat):
                                            st.rerun()

            else:
                if can_manage_spind:
                    st.markdown("#### ➕ Artikel zur Sammelausgabe vormerken")
                    df_lager = query_df("SELECT * FROM lager WHERE bestand > 0 ORDER BY kategorie, sorte, marke, groesse")

                    if df_lager.empty:
                        st.warning("Aktuell kein Bestand im Lager.")
                    else:
                        alle_kats_ausg = sorted(df_lager["kategorie"].unique().tolist())
                        sel_kat_ausg = st.selectbox("Kategorie", alle_kats_ausg, key="free_ausg_kat")
                        df_pool_kat = df_lager[df_lager["kategorie"] == sel_kat_ausg].copy()
                        st.caption("Typ/Sorte wählen → dahinter Größe & Datum:")
                        chosen_l_id, chosen_dat = render_typ_und_groesse_ausgabe(
                            ws,
                            df_pool_kat,
                            key_prefix=f"free_{kam_id}_{sel_kat_ausg}",
                            reserviert_map=reserviert_map,
                        )
                        if chosen_l_id is not None:
                            if add_zu_sammelkorb(ws, kam_id, chosen_l_id, chosen_dat):
                                st.rerun()

                st.markdown("#### 📋 Aktuell im Spind / Besitz")
                if df_besitz_aktuell.empty:
                    st.caption("Noch keine Kleidung zugewiesen.")
                else:
                    for _, row in df_besitz_aktuell.iterrows():
                        ausg_id = int(row["ausgabe_id"])
                        mrk_txt = f" {row['marke']}" if row["marke"] and row["marke"] != "-" else ""
                        item_titel = f"{row['kategorie']} –{mrk_txt} {row['sorte']} (Gr. {row['groesse']})"
                        ausgeber_info = f" · Ausgeber: **{row['ausgegeben_von']}**" if row["ausgegeben_von"] else ""

                        with st.container(border=True):
                            if can_manage_spind:
                                c_info, c_dat, c_btn = st.columns([4, 1.5, 1])
                                c_info.write(
                                    f"**{row['kategorie']}**:{mrk_txt} {row['sorte']} (**Gr. {row['groesse']}**)  \n"
                                    f"_Ausgegeben am: **{fmt_datum(row['ausgegeben_am'])}**{ausgeber_info}_"
                                )
                                r_dat = c_dat.date_input(
                                    "Rücknahmedatum",
                                    value=date.today(),
                                    key=f"free_ret_dat_{ausg_id}",
                                    label_visibility="collapsed",
                                )
                                if c_btn.button("Rückgabe", key=f"ret_{ausg_id}"):
                                    rueckgabe_durchfuehren(
                                        ws,
                                        ausg_id,
                                        int(row["lager_id"]),
                                        r_dat,
                                        ruecknehmer_name=current_user["anzeigename"],
                                    )
                                    st.rerun()
                            else:
                                st.write(
                                    f"**{row['kategorie']}**:{mrk_txt} {row['sorte']} (**Gr. {row['groesse']}**)  \n"
                                    f"_Ausgegeben am: **{fmt_datum(row['ausgegeben_am'])}**{ausgeber_info}_"
                                )

                            render_waschmenue(
                                ws,
                                ausg_id,
                                item_titel,
                                current_user,
                                can_log_wash=can_log_wash,
                                can_delete_wash=can_delete_wash,
                                key_ctx="free",
                            )

                st.markdown("#### 🕒 Zurückgegebene Kleidung")
                if df_besitz_zurueck.empty:
                    st.caption("Noch keine Rücknahmen vermerkt.")
                else:
                    for _, z_row in df_besitz_zurueck.iterrows():
                        z_ausg_id = int(z_row["ausgabe_id"])
                        mrk_txt = f" {z_row['marke']}" if z_row["marke"] and z_row["marke"] != "-" else ""
                        ausg_von = f" ({z_row['ausgegeben_von']})" if z_row["ausgegeben_von"] else ""
                        rueck_von = f" ({z_row['zurueckgenommen_von']})" if z_row["zurueckgenommen_von"] else ""
                        st.write(
                            f"• **{z_row['kategorie']}**:{mrk_txt} {z_row['sorte']} (Gr. {z_row['groesse']})  \n"
                            f"  _Ausgegeben: **{fmt_datum(z_row['ausgegeben_am'])}**{ausg_von}  →  "
                            f"Zurückgenommen: **{fmt_datum(z_row['zurueckgenommen_am'])}**{rueck_von}_"
                        )
                        render_waschmenue(
                            ws,
                            z_ausg_id,
                            f"{z_row['kategorie']} – {z_row['sorte']}",
                            current_user,
                            can_log_wash=False,
                            can_delete_wash=False,
                            key_ctx="ret",
                        )


# ==========================================
# TAB 2: LAGERBESTAND
# ==========================================
if "lager" in tab_map:
    with tab_map["lager"]:
        can_edit_lager = current_user["ist_admin"] or current_user["perm_lager"] == "edit"
        if not can_edit_lager:
            st.caption("🔒 Lesemodus – Du kannst den Lagerbestand ansehen, aber keine Mengen oder Mindestbestände ändern.")

        df_l = query_df(
            "SELECT id, kategorie, marke, sorte, groesse, bestand, mindestbestand FROM lager ORDER BY kategorie, marke, sorte, groesse"
        )

        if df_l.empty:
            st.info("Noch kein Lagerbestand vorhanden.")
        else:
            ws = get_workspace_conn()
            sub_ansicht = st.radio(
                "Ansicht wählen:",
                ["🗂️ Nach Kategorien (Übersicht)", "📋 Gesamtliste & Mehrfachfilter"],
                horizontal=True,
            )
            st.divider()

            if sub_ansicht == "🗂️ Nach Kategorien (Übersicht)":
                kategorien_liste = sorted(df_l["kategorie"].unique().tolist())

                if "aktive_lager_kat" not in st.session_state or st.session_state["aktive_lager_kat"] not in kategorien_liste:
                    st.session_state["aktive_lager_kat"] = kategorien_liste[0]

                st.markdown("#### Kategorie auswählen:")
                cols_per_row = 4
                for i in range(0, len(kategorien_liste), cols_per_row):
                    row_kats = kategorien_liste[i : i + cols_per_row]
                    cols = st.columns(cols_per_row)
                    for idx, kat_name in enumerate(row_kats):
                        df_sub = df_l[df_l["kategorie"] == kat_name]
                        gesamt_stk = int(df_sub["bestand"].sum())
                        unter_min = int((df_sub["bestand"] < df_sub["mindestbestand"]).sum())
                        warn_badge = f" · ⚠️ {unter_min}" if unter_min > 0 else ""
                        is_selected = st.session_state["aktive_lager_kat"] == kat_name

                        btn_label = f"{'📂' if is_selected else '📁'} {kat_name}\n({gesamt_stk} Stk.{warn_badge})"
                        if cols[idx].button(
                            btn_label,
                            key=f"kat_tile_{kat_name}",
                            type="primary" if is_selected else "secondary",
                            width="stretch",
                        ):
                            st.session_state["aktive_lager_kat"] = kat_name
                            st.rerun()

                st.divider()
                akt_kat = st.session_state["aktive_lager_kat"]
                df_kat_detail = df_l[df_l["kategorie"] == akt_kat].copy()

                st.subheader(f"📂 {akt_kat}")

                fc1, fc2, fc3, fc4 = st.columns(4)
                mrk_in_kat = sorted(df_kat_detail["marke"].unique().tolist())
                srt_in_kat = sorted(df_kat_detail["sorte"].unique().tolist())
                gr_in_kat = sorted(df_kat_detail["groesse"].unique().tolist())

                sel_sub_mrk = fc1.multiselect(
                    "Marke", mrk_in_kat, placeholder="Alle Marken", key=f"kat_view_mrk_{akt_kat}"
                )
                sel_sub_srt = fc2.multiselect(
                    "Sorte / Typ", srt_in_kat, placeholder="Alle Sorten", key=f"kat_view_srt_{akt_kat}"
                )
                sel_sub_gr = fc3.multiselect(
                    "Größe", gr_in_kat, placeholder="Alle Größen", key=f"kat_view_gr_{akt_kat}"
                )
                sel_sub_status = fc4.selectbox(
                    "Bestandsstatus",
                    ["Alle", "Unter Mindestbestand", "Verfügbar (> 0)", "Leer (0)"],
                    key=f"kat_view_status_{akt_kat}",
                )

                if sel_sub_mrk:
                    df_kat_detail = df_kat_detail[df_kat_detail["marke"].isin(sel_sub_mrk)]
                if sel_sub_srt:
                    df_kat_detail = df_kat_detail[df_kat_detail["sorte"].isin(sel_sub_srt)]
                if sel_sub_gr:
                    df_kat_detail = df_kat_detail[df_kat_detail["groesse"].isin(sel_sub_gr)]
                if sel_sub_status == "Unter Mindestbestand":
                    df_kat_detail = df_kat_detail[df_kat_detail["bestand"] < df_kat_detail["mindestbestand"]]
                elif sel_sub_status == "Verfügbar (> 0)":
                    df_kat_detail = df_kat_detail[df_kat_detail["bestand"] > 0]
                elif sel_sub_status == "Leer (0)":
                    df_kat_detail = df_kat_detail[df_kat_detail["bestand"] == 0]

                if can_edit_lager:
                    df_kat_detail["Löschen"] = False
                    edited_kat_df = st.data_editor(
                        df_kat_detail[["id", "marke", "sorte", "groesse", "bestand", "mindestbestand", "Löschen"]],
                        disabled=["id", "marke", "sorte", "groesse"],
                        hide_index=True,
                        width="stretch",
                        key=f"editor_kat_{akt_kat}",
                    )
                    if st.button("✅ Änderungen in dieser Kategorie übernehmen", key="save_kat_view"):
                        for _, r in edited_kat_df.iterrows():
                            l_id = int(r["id"])
                            if r["Löschen"]:
                                ws.execute("DELETE FROM ausgaben WHERE lager_id = ?", (l_id,))
                                ws.execute("DELETE FROM lager WHERE id = ?", (l_id,))
                            else:
                                ws.execute(
                                    "UPDATE lager SET bestand = ?, mindestbestand = ? WHERE id = ?",
                                    (int(r["bestand"]), int(r["mindestbestand"]), l_id),
                                )
                                pruefe_mindestbestand_fuer_lager(ws, l_id, notify=False)
                        ws.commit()
                        mark_workspace_dirty(f"Lager: {akt_kat}")
                        st.toast(f"Bestand für '{akt_kat}' übernommen (oben speichern!)")
                        st.rerun()
                else:
                    st.dataframe(
                        df_kat_detail[["marke", "sorte", "groesse", "bestand", "mindestbestand"]],
                        hide_index=True,
                        width="stretch",
                    )

            else:
                st.markdown("**🔍 Kombinierbare Filter über alle Kategorien:**")
                f_col1, f_col2, f_col3, f_col4, f_col5 = st.columns(5)

                alle_kat = sorted(df_l["kategorie"].unique().tolist())
                alle_mrk = sorted(df_l["marke"].unique().tolist())
                alle_sorten = sorted(df_l["sorte"].unique().tolist())
                alle_groessen = sorted(df_l["groesse"].unique().tolist())

                sel_f_kat = f_col1.multiselect("Kategorie", alle_kat, placeholder="Alle")
                sel_f_mrk = f_col2.multiselect("Marke", alle_mrk, placeholder="Alle")
                sel_f_sorten = f_col3.multiselect("Sorte / Typ", alle_sorten, placeholder="Alle")
                sel_f_gr = f_col4.multiselect("Größe", alle_groessen, placeholder="Alle")
                sel_f_status = f_col5.selectbox(
                    "Bestandsstatus",
                    ["Alle", "Unter Mindestbestand", "Verfügbar (> 0)", "Leer (0)"],
                )

                mask = pd.Series(True, index=df_l.index)
                if sel_f_kat:
                    mask &= df_l["kategorie"].isin(sel_f_kat)
                if sel_f_mrk:
                    mask &= df_l["marke"].isin(sel_f_mrk)
                if sel_f_sorten:
                    mask &= df_l["sorte"].isin(sel_f_sorten)
                if sel_f_gr:
                    mask &= df_l["groesse"].isin(sel_f_gr)
                if sel_f_status == "Unter Mindestbestand":
                    mask &= df_l["bestand"] < df_l["mindestbestand"]
                elif sel_f_status == "Verfügbar (> 0)":
                    mask &= df_l["bestand"] > 0
                elif sel_f_status == "Leer (0)":
                    mask &= df_l["bestand"] == 0

                df_l_view = df_l[mask].copy()
                st.caption(f"Treffer: **{len(df_l_view)}** von {len(df_l)} Einträgen")

                if can_edit_lager:
                    df_l_view["Löschen"] = False
                    edited_df = st.data_editor(
                        df_l_view,
                        disabled=["id", "kategorie", "marke", "sorte", "groesse"],
                        hide_index=True,
                        width="stretch",
                    )
                    if st.button("✅ Änderungen an der Gesamtliste übernehmen"):
                        for _, r in edited_df.iterrows():
                            l_id = int(r["id"])
                            if r["Löschen"]:
                                ws.execute("DELETE FROM ausgaben WHERE lager_id = ?", (l_id,))
                                ws.execute("DELETE FROM lager WHERE id = ?", (l_id,))
                            else:
                                ws.execute(
                                    "UPDATE lager SET bestand = ?, mindestbestand = ? WHERE id = ?",
                                    (int(r["bestand"]), int(r["mindestbestand"]), l_id),
                                )
                                pruefe_mindestbestand_fuer_lager(ws, l_id, notify=False)
                        ws.commit()
                        mark_workspace_dirty("Lagerliste geändert")
                        st.toast("Lagerbestand übernommen (oben speichern!)")
                        st.rerun()
                else:
                    st.dataframe(
                        df_l_view[["kategorie", "marke", "sorte", "groesse", "bestand", "mindestbestand"]],
                        hide_index=True,
                        width="stretch",
                    )


# ==========================================
# TAB 3: BESTAND EINBUCHEN
# ==========================================
if "einbuchen" in tab_map:
    with tab_map["einbuchen"]:
        df_kat = query_df("SELECT * FROM kategorien ORDER BY name")
        df_sorten = query_df(
            """
            SELECT s.id, s.name as sorte, s.kategorie_id, k.name as kategorie, s.marke_id, m.name as marke
            FROM sorten s
            JOIN kategorien k ON s.kategorie_id = k.id
            LEFT JOIN marken m ON s.marke_id = m.id
            ORDER BY s.name
        """
        )

        st.subheader("➕ Bestand einbuchen / neu anlegen")
        if df_kat.empty:
            st.info("Starte im Tab **'🏷️ Kategorien, Marken & Sorten'** und lege dort deine erste Kategorie an.")
        else:
            kat_liste = df_kat["name"].tolist()
            sel_kat = st.selectbox("1. Kategorie wählen", kat_liste, key="einbuch_kat")
            kat_id = int(df_kat[df_kat["name"] == sel_kat].iloc[0]["id"])

            df_mrk_passend = query_df(
                """
                SELECT m.id, m.name
                FROM marken m
                JOIN marke_kategorien mk ON m.id = mk.marke_id
                WHERE mk.kategorie_id = ?
                ORDER BY m.name
            """,
                params=(kat_id,),
            )

            mrk_liste = ["- (Keine Marke)"] + df_mrk_passend["name"].tolist() + ["➕ Neue Marke für diese Kategorie anlegen..."]
            sel_mrk_raw = st.selectbox("2. Marke wählen (nur für diese Kategorie)", mrk_liste, key="einbuch_mrk")

            sub_sorten = df_sorten[df_sorten["kategorie_id"] == kat_id]
            if sel_mrk_raw not in ["- (Keine Marke)", "➕ Neue Marke für diese Kategorie anlegen..."]:
                mit_mrk = sub_sorten[sub_sorten["marke"] == sel_mrk_raw]["sorte"].unique().tolist()
                ohne_mrk = sub_sorten[sub_sorten["marke"].isna()]["sorte"].unique().tolist()
                passende_sorten = list(dict.fromkeys(mit_mrk + ohne_mrk))
            elif sel_mrk_raw == "- (Keine Marke)":
                passende_sorten = sub_sorten[sub_sorten["marke"].isna()]["sorte"].unique().tolist()
            else:
                passende_sorten = []

            sorten_optionen = passende_sorten + ["➕ Neue Sorte / Typ direkt hier eingeben..."]
            sel_sorte_opt = st.selectbox("3. Sorte / Typ wählen", sorten_optionen, key="einbuch_sorte_opt")

            with st.form("bestand_einbuchen", clear_on_submit=True):
                neue_marke_input = ""
                if sel_mrk_raw == "➕ Neue Marke für diese Kategorie anlegen...":
                    neue_marke_input = st.text_input(f"Name der neuen Marke (wird '{sel_kat}' zugeordnet)*", placeholder="z.B. S-GARD")

                neue_sorte = ""
                if sel_sorte_opt == "➕ Neue Sorte / Typ direkt hier eingeben...":
                    neue_sorte = st.text_input("Name der neuen Sorte / des Typs*", placeholder="z.B. Swissguard, Swisshunter")

                c1, c2, c3 = st.columns(3)
                groesse = c1.text_input("Größe*", placeholder="z.B. 52, 43, L, 10")
                anzahl = c2.number_input("Anzahl (wird addiert)", min_value=0, value=1)
                mindest = c3.number_input("Mindestbestand", min_value=0, value=2)

                if st.form_submit_button("➕ In Bestand übernehmen", type="primary"):
                    if sel_mrk_raw == "➕ Neue Marke für diese Kategorie anlegen...":
                        mrk_final = neue_marke_input.strip()
                    elif sel_mrk_raw == "- (Keine Marke)":
                        mrk_final = "-"
                    else:
                        mrk_final = sel_mrk_raw

                    sorte_final = neue_sorte.strip() if neue_sorte else sel_sorte_opt

                    if not mrk_final or not sorte_final or sorte_final == "➕ Neue Sorte / Typ direkt hier eingeben..." or not groesse.strip():
                        st.error("Bitte Marke, Sorte/Typ und Größe vollständig angeben.")
                    else:
                        ws = get_workspace_conn()
                        mrk_id = None
                        if mrk_final != "-":
                            ws.execute("INSERT INTO marken (name) VALUES (?) ON CONFLICT DO NOTHING", (mrk_final,))
                            row_m = ws.execute("SELECT id FROM marken WHERE name = ?", (mrk_final,)).fetchone()
                            if row_m:
                                mrk_id = int(row_m[0])
                                ws.execute(
                                    "INSERT INTO marke_kategorien (marke_id, kategorie_id) VALUES (?, ?) ON CONFLICT DO NOTHING",
                                    (mrk_id, kat_id),
                                )

                        ws.execute(
                            "INSERT INTO sorten (kategorie_id, marke_id, name) VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
                            (kat_id, mrk_id, sorte_final),
                        )
                        ws.execute(
                            """
                            INSERT INTO lager (kategorie, marke, sorte, groesse, bestand, mindestbestand)
                            VALUES (?, ?, ?, ?, ?, ?)
                            ON CONFLICT(kategorie, marke, sorte, groesse)
                            DO UPDATE SET bestand = lager.bestand + excluded.bestand,
                                          mindestbestand = excluded.mindestbestand
                        """,
                            (sel_kat, mrk_final, sorte_final, groesse.strip(), int(anzahl), int(mindest)),
                        )
                        if int(anzahl) > 0:
                            ws.execute(
                                """
                                INSERT INTO lager_eingaenge (kategorie, marke, sorte, groesse, menge, eingebucht_von, eingebucht_am)
                                VALUES (?, ?, ?, ?, ?, ?, ?)
                            """,
                                (
                                    sel_kat,
                                    mrk_final,
                                    sorte_final,
                                    groesse.strip(),
                                    int(anzahl),
                                    current_user["anzeigename"],
                                    date.today().strftime("%Y-%m-%d"),
                                ),
                            )
                            markiere_angekommene_kameraden_artikel(ws, sel_kat, mrk_final, sorte_final, groesse.strip())

                        row_l = ws.execute(
                            "SELECT id FROM lager WHERE kategorie = ? AND marke = ? AND sorte = ? AND groesse = ?",
                            (sel_kat, mrk_final, sorte_final, groesse.strip()),
                        ).fetchone()
                        if row_l:
                            pruefe_mindestbestand_fuer_lager(ws, int(row_l[0]), notify=True)
                        ws.commit()
                        mark_workspace_dirty(f"Einbuchung: {anzahl}x {sorte_final}")
                        mrk_txt = f"{mrk_final} " if mrk_final != "-" else ""
                        st.toast(f"➕ {anzahl}x {mrk_txt}{sorte_final} (Gr. {groesse.strip()}) übernommen!")
                        st.rerun()


# ==========================================
# TAB 4: KATEGORIEN, MARKEN, SORTEN & SOLL-AUSSTATTUNG
# ==========================================
if "stammdaten" in tab_map:
    with tab_map["stammdaten"]:
        can_edit_stamm = current_user["ist_admin"] or current_user["perm_stammdaten"] == "edit"
        if not can_edit_stamm:
            st.caption("🔒 Lesemodus – Du kannst Kategorien, Marken, Sorten und Soll-Ausstattung einsehen, aber nicht ändern.")

        st.subheader("🏷️ Eigene Stammdaten verwalten")
        ws = get_workspace_conn()
        col_k, col_m, col_s = st.columns(3)

        df_k_all = query_df("SELECT id, name FROM kategorien ORDER BY name")
        df_m_all = query_df("SELECT id, name FROM marken ORDER BY name")
        df_mk_all = query_df("SELECT marke_id, kategorie_id FROM marke_kategorien")
        df_s_all = query_df(
            """
            SELECT s.id, s.name as sorte, s.kategorie_id, k.name as kategorie, s.marke_id, COALESCE(m.name, '') as marke
            FROM sorten s
            JOIN kategorien k ON s.kategorie_id = k.id
            LEFT JOIN marken m ON s.marke_id = m.id
            ORDER BY k.name, m.name, s.name
        """
        )
        kat_id_to_name = {int(r["id"]): r["name"] for _, r in df_k_all.iterrows()}

        # --- SPALTE 1: KATEGORIEN ---
        with col_k:
            st.markdown("#### 1. Kategorien")
            if can_edit_stamm:
                with st.form("neue_kat", clear_on_submit=True):
                    n_kat = st.text_input("Neue Kategorie", placeholder="z.B. Einsatzhosen, Jacken")
                    if st.form_submit_button("Anlegen", width="stretch"):
                        if n_kat.strip():
                            ws.execute("INSERT INTO kategorien (name) VALUES (?) ON CONFLICT DO NOTHING", (n_kat.strip(),))
                            ws.commit()
                            mark_workspace_dirty(f"Kategorie: {n_kat.strip()}")
                            st.rerun()

            with st.expander(f"📋 Kategorien-Liste öffnen ({len(df_k_all)})", expanded=False):
                if df_k_all.empty:
                    st.caption("Noch keine Kategorien angelegt.")
                else:
                    for _, row in df_k_all.iterrows():
                        if can_edit_stamm:
                            c_txt, c_edit, c_del = st.columns([3, 1, 1])
                            c_txt.write(f"• {row['name']}")
                            edit_open = c_edit.button("✏️", key=f"btn_edit_kat_{row['id']}", help="Umbenennen")
                            if c_del.button("🗑️", key=f"del_kat_{row['id']}", help="Kategorie löschen"):
                                ws.execute("DELETE FROM soll_ausstattung WHERE kategorie_name = ?", (row["name"],))
                                ws.execute("DELETE FROM marke_kategorien WHERE kategorie_id = ?", (int(row["id"]),))
                                ws.execute("DELETE FROM sorten WHERE kategorie_id = ?", (int(row["id"]),))
                                ws.execute("DELETE FROM kategorien WHERE id = ?", (int(row["id"]),))
                                ws.commit()
                                mark_workspace_dirty("Kategorie gelöscht")
                                st.rerun()

                            if st.session_state.get(f"edit_kat_open_{row['id']}") or edit_open:
                                st.session_state[f"edit_kat_open_{row['id']}"] = True
                                neu_val = st.text_input("Neuer Name", value=row["name"], key=f"in_kat_{row['id']}")
                                if st.button("Übernehmen", key=f"save_kat_{row['id']}"):
                                    if neu_val.strip():
                                        ws.execute("UPDATE soll_ausstattung SET kategorie_name = ? WHERE kategorie_name = ?", (neu_val.strip(), row["name"]))
                                        ws.execute("UPDATE lager SET kategorie = ? WHERE kategorie = ?", (neu_val.strip(), row["name"]))
                                        ws.execute("UPDATE bestellliste SET kategorie = ? WHERE kategorie = ?", (neu_val.strip(), row["name"]))
                                        ws.execute("UPDATE kategorien SET name = ? WHERE id = ?", (neu_val.strip(), int(row["id"])))
                                        ws.commit()
                                        mark_workspace_dirty("Kategorie umbenannt")
                                        st.session_state[f"edit_kat_open_{row['id']}"] = False
                                        st.rerun()
                        else:
                            st.write(f"• {row['name']}")

        # --- SPALTE 2: MARKEN ---
        with col_m:
            st.markdown("#### 2. Marken & Zuordnung")
            if can_edit_stamm:
                if df_k_all.empty:
                    st.caption("Lege links zuerst mindestens eine Kategorie an.")
                else:
                    with st.form("neue_mrk", clear_on_submit=True):
                        n_mrk = st.text_input("Markenname (1x anlegen)", placeholder="z.B. S-GARD")
                        sel_kats_for_mrk = st.multiselect(
                            "Gilt für welche Kategorien?*",
                            df_k_all["name"].tolist(),
                            placeholder="Kategorien auswählen...",
                        )
                        if st.form_submit_button("Marke & Zuordnung anlegen", width="stretch"):
                            if not n_mrk.strip():
                                st.error("Bitte einen Markennamen eingeben.")
                            elif not sel_kats_for_mrk:
                                st.error("Bitte mindestens eine Kategorie auswählen.")
                            else:
                                ws.execute("INSERT INTO marken (name) VALUES (?) ON CONFLICT DO NOTHING", (n_mrk.strip(),))
                                m_id = int(ws.execute("SELECT id FROM marken WHERE name = ?", (n_mrk.strip(),)).fetchone()[0])
                                for k_name in sel_kats_for_mrk:
                                    k_id = int(df_k_all[df_k_all["name"] == k_name].iloc[0]["id"])
                                    ws.execute(
                                        "INSERT INTO marke_kategorien (marke_id, kategorie_id) VALUES (?, ?) ON CONFLICT DO NOTHING",
                                        (m_id, k_id),
                                    )
                                ws.commit()
                                mark_workspace_dirty(f"Marke: {n_mrk.strip()}")
                                st.rerun()

            with st.expander(f"📋 Marken-Liste öffnen ({len(df_m_all)})", expanded=False):
                if df_m_all.empty:
                    st.caption("Noch keine Marken angelegt.")
                else:
                    for _, row in df_m_all.iterrows():
                        m_id = int(row["id"])
                        mk_sub = df_mk_all[df_mk_all["marke_id"] == m_id] if not df_mk_all.empty else pd.DataFrame()
                        zugeordnete_kats = sorted(
                            [kat_id_to_name[int(kid)] for kid in mk_sub["kategorie_id"].tolist() if int(kid) in kat_id_to_name]
                        ) if not mk_sub.empty else []
                        kat_badges = ", ".join(zugeordnete_kats) if zugeordnete_kats else "Keine Kategorie"

                        if can_edit_stamm:
                            c_txt, c_edit, c_del = st.columns([3, 1, 1])
                            c_txt.write(f"• **{row['name']}**  \n  _{kat_badges}_")
                            edit_open = c_edit.button("✏️", key=f"btn_edit_mrk_{m_id}", help="Marke & Kategorien bearbeiten")
                            if c_del.button("🗑️", key=f"del_mrk_{m_id}", help="Marke löschen"):
                                ws.execute("DELETE FROM marke_kategorien WHERE marke_id = ?", (m_id,))
                                ws.execute("UPDATE sorten SET marke_id = NULL WHERE marke_id = ?", (m_id,))
                                ws.execute("DELETE FROM marken WHERE id = ?", (m_id,))
                                ws.commit()
                                mark_workspace_dirty("Marke gelöscht")
                                st.rerun()

                            if st.session_state.get(f"edit_mrk_open_{m_id}") or edit_open:
                                st.session_state[f"edit_mrk_open_{m_id}"] = True
                                neu_val = st.text_input("Markenname", value=row["name"], key=f"in_mrk_{m_id}")
                                neu_kats = st.multiselect(
                                    "Zugeordnete Kategorien",
                                    df_k_all["name"].tolist() if not df_k_all.empty else [],
                                    default=[k for k in zugeordnete_kats if k in df_k_all["name"].values],
                                    key=f"in_mrk_kats_{m_id}",
                                )
                                if st.button("Übernehmen", key=f"save_mrk_{m_id}"):
                                    if neu_val.strip():
                                        ws.execute("UPDATE lager SET marke = ? WHERE marke = ?", (neu_val.strip(), row["name"]))
                                        ws.execute("UPDATE bestellliste SET marke = ? WHERE marke = ?", (neu_val.strip(), row["name"]))
                                        ws.execute("UPDATE marken SET name = ? WHERE id = ?", (neu_val.strip(), m_id))
                                        ws.execute("DELETE FROM marke_kategorien WHERE marke_id = ?", (m_id,))
                                        for k_name in neu_kats:
                                            k_id = int(df_k_all[df_k_all["name"] == k_name].iloc[0]["id"])
                                            ws.execute(
                                                "INSERT INTO marke_kategorien (marke_id, kategorie_id) VALUES (?, ?) ON CONFLICT DO NOTHING",
                                                (m_id, k_id),
                                            )
                                        ws.commit()
                                        mark_workspace_dirty("Marke geändert")
                                        st.session_state[f"edit_mrk_open_{m_id}"] = False
                                        st.rerun()
                        else:
                            st.write(f"• **{row['name']}**  \n  _{kat_badges}_")

        # --- SPALTE 3: SORTEN / TYPEN ---
        with col_s:
            st.markdown("#### 3. Sorten / Typen")
            if can_edit_stamm:
                if df_k_all.empty:
                    st.caption("Lege links zuerst eine Kategorie an.")
                else:
                    s_kat_name = st.selectbox("1. Kategorie für neue Sorte", df_k_all["name"].tolist(), key="stamm_sorte_kat")
                    k_id_sel = int(df_k_all[df_k_all["name"] == s_kat_name].iloc[0]["id"])
                    mk_for_k = df_mk_all[df_mk_all["kategorie_id"] == k_id_sel]["marke_id"].tolist() if not df_mk_all.empty else []
                    df_m_for_kat = df_m_all[df_m_all["id"].isin(mk_for_k)] if not df_m_all.empty else pd.DataFrame()

                    with st.form("neue_sorte", clear_on_submit=True):
                        s_mrk_opt = ["Keine feste Marke"] + (df_m_for_kat["name"].tolist() if not df_m_for_kat.empty else [])
                        s_mrk_name = st.selectbox("2. Marke (passend zur Kategorie)", s_mrk_opt)
                        s_name = st.text_input("3. Sorte / Typ*", placeholder="z.B. Swissguard, Swisshunter")
                        if st.form_submit_button("Sorte anlegen", width="stretch"):
                            if s_name.strip():
                                m_id = None
                                if s_mrk_name != "Keine feste Marke" and not df_m_for_kat.empty:
                                    m_id = int(df_m_for_kat[df_m_for_kat["name"] == s_mrk_name].iloc[0]["id"])
                                ws.execute(
                                    "INSERT INTO sorten (kategorie_id, marke_id, name) VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
                                    (k_id_sel, m_id, s_name.strip()),
                                )
                                ws.commit()
                                mark_workspace_dirty(f"Sorte: {s_name.strip()}")
                                st.rerun()

            with st.expander(f"📋 Sorten / Typen öffnen ({len(df_s_all)})", expanded=False):
                if df_s_all.empty:
                    st.caption("Noch keine Sorten/Typen angelegt.")
                else:
                    for _, row in df_s_all.iterrows():
                        mrk_str = f" {row['marke']}" if row["marke"] else ""
                        if can_edit_stamm:
                            c_txt, c_edit, c_del = st.columns([3, 1, 1])
                            c_txt.write(f"• **{row['kategorie']}**:{mrk_str} {row['sorte']}")
                            edit_open = c_edit.button("✏️", key=f"btn_edit_sorte_{row['id']}", help="Bearbeiten")
                            if c_del.button("🗑️", key=f"del_sorte_{row['id']}", help="Sorte löschen"):
                                ws.execute("DELETE FROM sorten WHERE id = ?", (int(row["id"]),))
                                ws.commit()
                                mark_workspace_dirty("Sorte gelöscht")
                                st.rerun()

                            if st.session_state.get(f"edit_sorte_open_{row['id']}") or edit_open:
                                st.session_state[f"edit_sorte_open_{row['id']}"] = True
                                neu_val = st.text_input("Neue Sorte / Typ", value=row["sorte"], key=f"in_sorte_{row['id']}")
                                if st.button("Übernehmen", key=f"save_sorte_{row['id']}"):
                                    if neu_val.strip():
                                        ws.execute("UPDATE lager SET sorte = ? WHERE sorte = ?", (neu_val.strip(), row["sorte"]))
                                        ws.execute("UPDATE bestellliste SET sorte = ? WHERE sorte = ?", (neu_val.strip(), row["sorte"]))
                                        ws.execute("UPDATE sorten SET name = ? WHERE id = ?", (neu_val.strip(), int(row["id"])))
                                        ws.commit()
                                        mark_workspace_dirty("Sorte umbenannt")
                                        st.session_state[f"edit_sorte_open_{row['id']}"] = False
                                        st.rerun()
                        else:
                            st.write(f"• **{row['kategorie']}**:{mrk_str} {row['sorte']}")

        st.divider()
        st.subheader("4. Soll-Ausstattung (AGT, Nicht-AGT, Neu & nach 1 Jahr)")
        st.caption(
            "Lege hier fest, wie viel Kleidung pro Kategorie für **AGT**, **Nicht-AGT**, **Neu / Anwärter** und "
            "**automatisch nach 1 Jahr (ab Eintrittsdatum)** als Soll gilt."
        )
        if can_edit_stamm:
            if df_k_all.empty:
                st.info("Lege oben zuerst Kategorien an, um sie als Soll-Ausstattung festzulegen.")
            else:
                with st.form("add_soll_kat", clear_on_submit=True):
                    sc0, sc1, sc2, sc3, sc4, sc5 = st.columns([2.2, 1, 1, 1, 1.2, 1.1])
                    soll_kat_sel = sc0.selectbox("Kategorie", df_k_all["name"].tolist())
                    v_agt = sc1.number_input("AGT", min_value=0, max_value=20, value=1)
                    v_nagt = sc2.number_input("Nicht-AGT", min_value=0, max_value=20, value=1)
                    v_neu = sc3.number_input("Neu (<1J)", min_value=0, max_value=20, value=0)
                    v_1j = sc4.number_input("Nach 1 Jahr", min_value=0, max_value=20, value=0)
                    sc5.write("")
                    if sc5.form_submit_button("Festlegen", width="stretch"):
                        basis_max = max(int(v_agt), int(v_nagt), int(v_neu), int(v_1j), 1)
                        ws.execute(
                            """
                            INSERT INTO soll_ausstattung (kategorie_name, soll_anzahl, soll_agt, soll_nicht_agt, soll_neu, soll_nach_1_jahr)
                            VALUES (?, ?, ?, ?, ?, ?)
                            ON CONFLICT(kategorie_name) DO UPDATE SET
                                soll_anzahl = excluded.soll_anzahl,
                                soll_agt = excluded.soll_agt,
                                soll_nicht_agt = excluded.soll_nicht_agt,
                                soll_neu = excluded.soll_neu,
                                soll_nach_1_jahr = excluded.soll_nach_1_jahr
                        """,
                            (soll_kat_sel, basis_max, int(v_agt), int(v_nagt), int(v_neu), int(v_1j)),
                        )
                        ws.commit()
                        mark_workspace_dirty(f"Soll: {soll_kat_sel}")
                        st.rerun()

        df_soll_list = query_df("SELECT * FROM soll_ausstattung ORDER BY kategorie_name")
        with st.expander(f"📋 Soll-Ausstattung öffnen ({len(df_soll_list)})", expanded=False):
            if df_soll_list.empty:
                st.caption("Noch keine Soll-Kategorien festgelegt.")
            else:
                for _, s_r in df_soll_list.iterrows():
                    k_nm = s_r["kategorie_name"]
                    c_agt = int(s_r.get("soll_agt") if s_r.get("soll_agt") is not None else (s_r.get("soll_anzahl") or 1))
                    c_nagt = int(s_r.get("soll_nicht_agt") if s_r.get("soll_nicht_agt") is not None else (s_r.get("soll_anzahl") or 1))
                    c_neu = int(s_r.get("soll_neu") or 0)
                    c_1j = int(s_r.get("soll_nach_1_jahr") or 0)

                    if can_edit_stamm:
                        with st.form(f"edit_soll_row_{k_nm}"):
                            rc0, rc1, rc2, rc3, rc4, rc5, rc6 = st.columns([2, 1, 1, 1, 1.2, 1, 0.8])
                            rc0.write(f"**{k_nm}**")
                            n_agt = rc1.number_input("AGT", min_value=0, max_value=20, value=c_agt, key=f"s_agt_{k_nm}")
                            n_nagt = rc2.number_input("Nicht-AGT", min_value=0, max_value=20, value=c_nagt, key=f"s_nagt_{k_nm}")
                            n_neu = rc3.number_input("Neu", min_value=0, max_value=20, value=c_neu, key=f"s_neu_{k_nm}")
                            n_1j = rc4.number_input("Ab 1 Jahr", min_value=0, max_value=20, value=c_1j, key=f"s_1j_{k_nm}")
                            rc5.write("")
                            if rc5.form_submit_button("✅", help="Übernehmen"):
                                m_max = max(int(n_agt), int(n_nagt), int(n_neu), int(n_1j), 1)
                                ws.execute(
                                    """
                                    UPDATE soll_ausstattung
                                    SET soll_anzahl = ?, soll_agt = ?, soll_nicht_agt = ?, soll_neu = ?, soll_nach_1_jahr = ?
                                    WHERE kategorie_name = ?
                                """,
                                    (m_max, int(n_agt), int(n_nagt), int(n_neu), int(n_1j), k_nm),
                                )
                                ws.commit()
                                mark_workspace_dirty(f"Soll geändert: {k_nm}")
                                st.rerun()
                            rc6.write("")
                            if rc6.form_submit_button("🗑️", help="Entfernen"):
                                ws.execute("DELETE FROM soll_ausstattung WHERE kategorie_name = ?", (k_nm,))
                                ws.commit()
                                mark_workspace_dirty(f"Soll entfernt: {k_nm}")
                                st.rerun()
                    else:
                        st.write(
                            f"• **{k_nm}** – AGT: **{c_agt}x** · Nicht-AGT: **{c_nagt}x** · "
                            f"Neu: **{c_neu}x** · Nach 1 Jahr: **{c_1j}x**"
                        )

        if current_user["ist_admin"]:
            st.divider()
            with st.expander("⚠️ Komplette Datenbank auf Null zurücksetzen (nur Admin)"):
                st.warning("Löscht alle Kategorien, Marken, Sorten, Soll-Vorgaben, Bestände, Kameraden, Ausgaben und Waschhistorien unwiderruflich (Benutzerkonten bleiben erhalten).")
                if st.button("Alles komplett löschen & neu starten", type="primary"):
                    conn = get_remote_conn()
                    try:
                        for tbl in reversed(WORKSPACE_TABLES):
                            conn.execute(f"DELETE FROM {tbl}")
                        conn.commit()
                    finally:
                        conn.close()
                    load_workspace_from_remote()
                    st.success("Alles gelöscht! Du startest jetzt komplett bei Null.")
                    st.rerun()


# ==========================================
# TAB 5: BESTELLLISTE + WF-TABELLEN + AUTO-VERSCHIEBEN BEIM DRUCK
# ==========================================
if "bestellliste" in tab_map:
    with tab_map["bestellliste"]:
        can_edit_best = current_user["ist_admin"] or current_user["perm_bestellliste"] == "edit"
        st.subheader("🛒 Bestellliste & Wehrführer-Übergabe")
        ws = get_workspace_conn()

        df_da_banner = query_df(
            """
            SELECT h.id, h.kamerad_id, h.kamerad_name, h.artikel_bezeichnung, h.hinweis, h.abgeholt_am,
                   b.kategorie, b.marke, b.sorte, b.groesse
            FROM bestell_hinweise h
            JOIN bestellliste b ON h.bestell_id = b.id
            WHERE COALESCE(h.abgeholt, 0) = 1
            ORDER BY h.id DESC
        """
        )
        if not df_da_banner.empty:
            with st.container(border=True):
                st.markdown("#### 🔔 Eingetroffene Sachen für Kameraden (bleibt bis zur Ausgabe sichtbar)")
                for _, da_r in df_da_banner.iterrows():
                    k_nm = str(da_r.get("kamerad_name") or "").strip()
                    art_b = str(da_r.get("artikel_bezeichnung") or "").strip()
                    if not art_b:
                        mrk_t = f"{da_r['marke']} " if da_r.get("marke") and da_r["marke"] != "-" else ""
                        art_b = f"{mrk_t}{da_r['sorte']} (Gr. {da_r['groesse']})"
                    if k_nm:
                        gen = f"{k_nm}s" if not k_nm.endswith(("s", "ß", "x", "z")) else f"{k_nm}'"
                        st.success(f"✅ **{gen} {art_b} ist da!** (seit {fmt_datum(da_r.get('abgeholt_am'))})")
                    else:
                        st.info(f"✅ **{art_b} ist da!** ({da_r.get('hinweis') or ''} · seit {fmt_datum(da_r.get('abgeholt_am'))})")

        if can_edit_best:
            with st.expander("➕ Position manuell zur Bestellliste hinzufügen / für Kamerad vormerken"):
                df_k_opts = query_df("SELECT name FROM kategorien ORDER BY name")
                df_m_opts = query_df("SELECT name FROM marken ORDER BY name")
                df_s_opts = query_df("SELECT DISTINCT name FROM sorten ORDER BY name")
                df_l_opts = query_df("SELECT kategorie, marke, sorte, groesse FROM lager ORDER BY kategorie, sorte, groesse")
                df_kam_best_opts = query_df("SELECT id, name, spindnummer FROM kameraden ORDER BY name")
                kam_best_map = {"– Kein bestimmter Kamerad –": (None, "")}
                for _, kbr in df_kam_best_opts.iterrows():
                    sp_b = f" (Spind {kbr['spindnummer']})" if kbr.get("spindnummer") else ""
                    kam_best_map[f"{kbr['name']}{sp_b}"] = (int(kbr["id"]), kbr["name"])

                with st.form("add_bestell_item", clear_on_submit=True):
                    b1, b2, b3 = st.columns(3)
                    kat_choices = sorted(list(set(df_k_opts["name"].tolist() + df_l_opts["kategorie"].tolist())))
                    mrk_choices = ["-"] + sorted(list(set(df_m_opts["name"].tolist() + [m for m in df_l_opts["marke"].tolist() if m and m != "-"])))
                    srt_choices = sorted(list(set(df_s_opts["name"].tolist() + df_l_opts["sorte"].tolist())))

                    add_kat = b1.selectbox("Kategorie*", kat_choices + ["Eigene eingeben..."]) if kat_choices else "Eigene eingeben..."
                    add_kat_custom = b1.text_input("Kategorie (falls eigene)", placeholder="z.B. Einsatzhosen")
                    add_mrk = b2.selectbox("Marke", mrk_choices + ["Eigene eingeben..."])
                    add_mrk_custom = b2.text_input("Marke (falls eigene)", placeholder="z.B. S-GARD")
                    add_srt = b3.selectbox("Sorte / Typ*", srt_choices + ["Eigene eingeben..."]) if srt_choices else "Eigene eingeben..."
                    add_srt_custom = b3.text_input("Sorte / Typ (falls eigene)", placeholder="z.B. Swissguard")

                    d1, d2, d3, d4 = st.columns([1, 1, 1.6, 1.4])
                    add_gr = d1.text_input("Größe*", placeholder="z.B. 52")
                    add_menge = d2.number_input("Menge*", min_value=1, value=1)
                    sel_kam_best = d3.selectbox("Für Kamerad (optional)", list(kam_best_map.keys()))
                    add_vermerk = d4.text_input("Hinweis (optional)", placeholder="z.B. dringend")

                    if st.form_submit_button("➕ Auf Bestellliste setzen", type="primary"):
                        k_val = add_kat_custom.strip() if add_kat == "Eigene eingeben..." else add_kat
                        m_val = (add_mrk_custom.strip() if add_mrk == "Eigene eingeben..." else add_mrk) or "-"
                        s_val = add_srt_custom.strip() if add_srt == "Eigene eingeben..." else add_srt

                        if not k_val or not s_val or not add_gr.strip():
                            st.error("Bitte Kategorie, Sorte/Typ und Größe ausfüllen.")
                        else:
                            gr_val = add_gr.strip()
                            add_cnt = int(add_menge)
                            k_id_sel, k_nm_sel = kam_best_map.get(sel_kam_best, (None, ""))
                            mrk_p = f"{m_val} " if m_val and m_val != "-" else ""
                            art_bez_val = f"{mrk_p}{s_val} ({k_val}, Gr. {gr_val})"

                            existing = ws.execute(
                                "SELECT id, auto_menge, manuell_menge FROM bestellliste WHERE kategorie = ? AND marke = ? AND sorte = ? AND groesse = ?",
                                (k_val, m_val, s_val, gr_val),
                            ).fetchone()
                            if existing:
                                b_id = int(existing[0])
                                new_man = int(existing[2] or 0) + add_cnt
                                grund_txt = f"Manuell ergänzt ({new_man}x)"
                                if int(existing[1] or 0) > 0:
                                    grund_txt = f"Mindestbestand ({int(existing[1])}x) + {new_man}x manuell"
                                ws.execute(
                                    "UPDATE bestellliste SET manuell_menge = ?, grund = ?, wf_status = 'offen' WHERE id = ?",
                                    (new_man, grund_txt, b_id),
                                )
                            else:
                                ws.execute(
                                    """
                                    INSERT INTO bestellliste (
                                        kategorie, marke, sorte, groesse, auto_menge, manuell_menge, bestellt_menge,
                                        menge, grund, vermerk, wf_status, erstellt_am
                                    ) VALUES (?, ?, ?, ?, 0, ?, 0, ?, ?, '', 'offen', ?)
                                """,
                                    (
                                        k_val,
                                        m_val,
                                        s_val,
                                        gr_val,
                                        add_cnt,
                                        add_cnt,
                                        f"Manuell ergänzt ({add_cnt}x)",
                                        date.today().strftime("%Y-%m-%d"),
                                    ),
                                )
                                b_id = int(
                                    ws.execute(
                                        "SELECT id FROM bestellliste WHERE kategorie = ? AND marke = ? AND sorte = ? AND groesse = ?",
                                        (k_val, m_val, s_val, gr_val),
                                    ).fetchone()[0]
                                )

                            if k_nm_sel or add_vermerk.strip():
                                hw_full = add_vermerk.strip() or (f"für {k_nm_sel}" if k_nm_sel else "Vermerk")
                                ws.execute(
                                    """
                                    INSERT INTO bestell_hinweise (
                                        bestell_id, anzahl, hinweis, kamerad_id, kamerad_name, artikel_bezeichnung, abgeholt
                                    ) VALUES (?, ?, ?, ?, ?, ?, 0)
                                """,
                                    (b_id, add_cnt, hw_full, k_id_sel, k_nm_sel, art_bez_val),
                                )
                            aktualisiere_bestell_summen(ws, b_id)
                            ws.commit()
                            mark_workspace_dirty(f"Bestellliste: {add_cnt}x {s_val}")
                            st.rerun()

        df_best = query_df("SELECT * FROM bestellliste ORDER BY kategorie, sorte, groesse")
        df_offen = df_best[df_best["wf_status"].fillna("offen") == "offen"].copy() if not df_best.empty else pd.DataFrame()
        df_an_wf = df_best[df_best["wf_status"].fillna("offen") == "an_wf"].copy() if not df_best.empty else pd.DataFrame()

        if df_best.empty:
            st.success("Alles im grünen Bereich! Keine offenen Bestellungen nötig.")
        else:
            if not df_offen.empty:
                render_druck_widget(df_offen, current_user=current_user, can_edit_best=can_edit_best)

            t_offen, t_wf = st.tabs([
                f"📋 Noch nicht an Wehrführer gegeben ({len(df_offen)})",
                f"📤 An Wehrführer gegeben ({len(df_an_wf)})",
            ])

            with t_offen:
                if df_offen.empty:
                    st.info("Alle aktuellen Bestellpositionen wurden bereits an den Wehrführer gegeben.")
                else:
                    df_tab_o = df_offen.copy()
                    df_tab_o["Datum"] = df_tab_o["erstellt_am"].apply(fmt_datum)
                    st.dataframe(
                        df_tab_o[["Datum", "kategorie", "marke", "sorte", "groesse", "menge", "vermerk", "grund"]].rename(
                            columns={
                                "kategorie": "Kategorie",
                                "marke": "Marke",
                                "sorte": "Sorte / Typ",
                                "groesse": "Größe",
                                "menge": "Menge",
                                "vermerk": "Hinweise / Kameraden",
                                "grund": "Grund",
                            }
                        ),
                        hide_index=True,
                        width="stretch",
                    )
                    if can_edit_best:
                        wf_d1, wf_d2 = st.columns([1.4, 2.6])
                        wf_datum_pick = wf_d1.date_input("Übergabedatum an WF", value=date.today(), key="manual_wf_date")
                        if wf_d2.button("➡️ Offene Liste mit Datum an Wehrführer übergeben", type="primary"):
                            moved = verschiebe_bestellungen_an_wf(
                                ws,
                                current_user["anzeigename"],
                                wf_datum_pick.strftime("%Y-%m-%d"),
                            )
                            st.toast(f"{moved} Position(en) an Wehrführer übergeben.")
                            st.rerun()

            with t_wf:
                if df_an_wf.empty:
                    st.info("Noch keine Positionen als an den Wehrführer gegeben vermerkt.")
                else:
                    df_tab_w = df_an_wf.copy()
                    df_tab_w["An WF am"] = df_tab_w["an_wf_am"].apply(fmt_datum)
                    st.dataframe(
                        df_tab_w[["An WF am", "an_wf_von", "kategorie", "marke", "sorte", "groesse", "menge", "vermerk"]].rename(
                            columns={
                                "an_wf_von": "Übergeben von",
                                "kategorie": "Kategorie",
                                "marke": "Marke",
                                "sorte": "Sorte / Typ",
                                "groesse": "Größe",
                                "menge": "Menge",
                                "vermerk": "Hinweise / Kameraden",
                            }
                        ),
                        hide_index=True,
                        width="stretch",
                    )
                    if can_edit_best:
                        if st.button("↩️ Positionen zurück in 'Noch nicht an Wehrführer gegeben' holen"):
                            ws.execute("UPDATE bestellliste SET wf_status = 'offen' WHERE wf_status = 'an_wf'")
                            ws.commit()
                            mark_workspace_dirty("WF-Status zurückgesetzt")
                            st.rerun()

            if can_edit_best:
                st.divider()
                st.markdown("#### 📝 Einzelne Hinweise / Kameraden-Zuordnungen verwalten")
                pos_labels = [
                    f"{int(r['menge'])}x {r['kategorie']} – {(r['marke'] + ' ') if r['marke'] and r['marke'] != '-' else ''}{r['sorte']} (Gr. {r['groesse']})"
                    for _, r in df_best.iterrows()
                ]
                sel_pos_label = st.selectbox("Position auswählen", pos_labels, key="hinweis_pos_sel")
                sel_pos_row = df_best.iloc[pos_labels.index(sel_pos_label)]
                sel_b_id = int(sel_pos_row["id"])
                max_stk = max(1, int(sel_pos_row["menge"]))

                df_hinweise = query_df(
                    "SELECT id, anzahl, hinweis, kamerad_name, abgeholt FROM bestell_hinweise WHERE bestell_id = ? ORDER BY id",
                    params=(sel_b_id,),
                )
                if not df_hinweise.empty:
                    for _, h_r in df_hinweise.iterrows():
                        hc1, hc2, hc3 = st.columns([4.2, 1.3, 1])
                        da_tag = " · ✅ **DA**" if int(h_r.get("abgeholt") or 0) == 1 else ""
                        hc1.write(f"• **{int(h_r['anzahl'])}x** davon: {h_r['hinweis']}{da_tag}")
                        if int(h_r.get("abgeholt") or 0) == 0:
                            if hc2.button("Als DA markieren", key=f"mark_da_{int(h_r['id'])}"):
                                ws.execute(
                                    "UPDATE bestell_hinweise SET abgeholt = 1, abgeholt_am = ? WHERE id = ?",
                                    (date.today().strftime("%Y-%m-%d"), int(h_r["id"])),
                                )
                                aktualisiere_bestell_summen(ws, sel_b_id)
                                ws.commit()
                                mark_workspace_dirty("Bestellung als DA markiert")
                                st.rerun()
                        else:
                            hc2.caption("Eingetroffen")
                        if hc3.button("Entfernen", key=f"del_hw_{int(h_r['id'])}"):
                            ws.execute("DELETE FROM bestell_hinweise WHERE id = ?", (int(h_r["id"]),))
                            aktualisiere_bestell_summen(ws, sel_b_id)
                            ws.commit()
                            mark_workspace_dirty("Bestellhinweis entfernt")
                            st.rerun()

                df_kam_hw = query_df("SELECT id, name FROM kameraden ORDER BY name")
                kam_hw_opts = ["– Kein Kamerad –"] + df_kam_hw["name"].tolist()
                mrk_hw_p = f"{sel_pos_row['marke']} " if sel_pos_row.get("marke") and sel_pos_row["marke"] != "-" else ""
                default_art_bez = f"{mrk_hw_p}{sel_pos_row['sorte']} (Gr. {sel_pos_row['groesse']})"

                with st.form(f"add_hw_form_{sel_b_id}", clear_on_submit=True):
                    hw_c1, hw_c2, hw_c3, hw_c4 = st.columns([1, 1.5, 2.2, 1.3])
                    hw_anz = hw_c1.number_input("Anzahl", min_value=1, max_value=max_stk, value=1)
                    hw_kam = hw_c2.selectbox("Kamerad (z.B. Toni)", kam_hw_opts)
                    hw_txt = hw_c3.text_input("Hinweis / Teil*", placeholder="z.B. Hose für Toni")
                    hw_c4.write("")
                    if hw_c4.form_submit_button("➕ Hinzufügen", width="stretch"):
                        if hw_txt.strip():
                            k_nm_h = "" if hw_kam == "– Kein Kamerad –" else hw_kam
                            k_id_h = None
                            if k_nm_h and not df_kam_hw.empty:
                                m_k = df_kam_hw[df_kam_hw["name"] == k_nm_h]
                                if not m_k.empty:
                                    k_id_h = int(m_k.iloc[0]["id"])
                            ws.execute(
                                """
                                INSERT INTO bestell_hinweise (
                                    bestell_id, anzahl, hinweis, kamerad_id, kamerad_name, artikel_bezeichnung, abgeholt
                                ) VALUES (?, ?, ?, ?, ?, ?, 0)
                            """,
                                (sel_b_id, int(hw_anz), hw_txt.strip(), k_id_h, k_nm_h, default_art_bez),
                            )
                            aktualisiere_bestell_summen(ws, sel_b_id)
                            ws.commit()
                            mark_workspace_dirty("Bestellhinweis hinzugefügt")
                            st.rerun()
                        else:
                            st.error("Bitte einen Hinweis eingeben.")

                st.divider()
                st.markdown("#### 📦 Wareneingang / Teillieferung ins Lager verbuchen")
                with st.form("teillieferung_form"):
                    geliefert_inputs = {}
                    for _, r in df_best.iterrows():
                        b_id = int(r["id"])
                        mrk_txt = f"{r['marke']} " if r["marke"] and r["marke"] != "-" else ""
                        gesamt_m = int(r["menge"])
                        best_m = int(r["bestellt_menge"] or 0)
                        default_geliefert = best_m if best_m > 0 else gesamt_m

                        lc1, lc2, lc3 = st.columns([3.5, 1.3, 2.2])
                        lc1.write(
                            f"**{r['kategorie']}**: {mrk_txt}{r['sorte']} (**Gr. {r['groesse']}**)  \n"
                            f"_Bedarf: {gesamt_m}x · Bestellt: {best_m}x_"
                        )
                        geliefert_cnt = lc2.number_input(
                            "Geliefert",
                            min_value=0,
                            max_value=max(gesamt_m, 99),
                            value=default_geliefert,
                            key=f"deliv_cnt_{b_id}",
                        )
                        rest_hinweis = lc3.text_input(
                            "Notiz bei Restmenge",
                            value="",
                            placeholder="z.B. 1x nicht in Lieferung",
                            key=f"deliv_note_{b_id}",
                        )
                        geliefert_inputs[b_id] = (r, int(geliefert_cnt), rest_hinweis.strip())

                    if st.form_submit_button("📦 Gelieferte Mengen ins Lager übernehmen", type="primary"):
                        gebuchte_zeilen = 0
                        for b_id, (r, gel_cnt, rest_note) in geliefert_inputs.items():
                            if gel_cnt <= 0:
                                continue
                            gebuchte_zeilen += 1
                            mrk_val = r["marke"] or "-"

                            existing_l = ws.execute(
                                "SELECT id FROM lager WHERE kategorie = ? AND marke = ? AND sorte = ? AND groesse = ?",
                                (r["kategorie"], mrk_val, r["sorte"], r["groesse"]),
                            ).fetchone()
                            if existing_l:
                                l_id = int(existing_l[0])
                                ws.execute(
                                    "UPDATE lager SET bestand = bestand + ? WHERE id = ?",
                                    (gel_cnt, l_id),
                                )
                            else:
                                ws.execute(
                                    """
                                    INSERT INTO lager (kategorie, marke, sorte, groesse, bestand, mindestbestand)
                                    VALUES (?, ?, ?, ?, ?, 1)
                                """,
                                    (r["kategorie"], mrk_val, r["sorte"], r["groesse"], gel_cnt),
                                )

                            ws.execute(
                                """
                                INSERT INTO lager_eingaenge (kategorie, marke, sorte, groesse, menge, eingebucht_von, eingebucht_am)
                                VALUES (?, ?, ?, ?, ?, ?, ?)
                            """,
                                (
                                    r["kategorie"],
                                    mrk_val,
                                    r["sorte"],
                                    r["groesse"],
                                    gel_cnt,
                                    current_user["anzeigename"],
                                    date.today().strftime("%Y-%m-%d"),
                                ),
                            )
                            markiere_angekommene_kameraden_artikel(
                                ws, r["kategorie"], mrk_val, r["sorte"], r["groesse"]
                            )

                            man_m = int(r["manuell_menge"] or 0)
                            new_man_m = max(0, man_m - gel_cnt)
                            best_m = int(r["bestellt_menge"] or 0)
                            new_best_m = max(0, best_m - gel_cnt)

                            ws.execute(
                                "UPDATE bestellliste SET manuell_menge = ?, bestellt_menge = ? WHERE id = ?",
                                (new_man_m, new_best_m, b_id),
                            )

                            still_exists = ws.execute(
                                "SELECT id, menge FROM bestellliste WHERE id = ?", (b_id,)
                            ).fetchone()
                            if still_exists:
                                if rest_note:
                                    offen_rest = int(still_exists[1])
                                    ws.execute(
                                        "INSERT INTO bestell_hinweise (bestell_id, anzahl, hinweis, abgeholt) VALUES (?, ?, ?, 0)",
                                        (b_id, offen_rest, rest_note),
                                    )
                                aktualisiere_bestell_summen(ws, b_id)

                        ws.commit()
                        if gebuchte_zeilen > 0:
                            mark_workspace_dirty("Wareneingang verbucht")
                            st.toast("Gelieferte Mengen übernommen (oben speichern!)")
                            st.rerun()
                        else:
                            st.info("Keine gelieferte Menge größer 0 eingetragen.")

                if st.button("🗑️ Bestellliste komplett leeren (ohne Bestand zu erhöhen)"):
                    ws.execute("DELETE FROM bestell_hinweise")
                    ws.execute("DELETE FROM bestellliste")
                    ws.commit()
                    mark_workspace_dirty("Bestellliste geleert")
                    st.rerun()
            else:
                st.caption("🔒 Lesemodus – Du kannst die Bestellliste ansehen und drucken, aber nichts ändern.")


# ==========================================
# TAB 6: BENUTZER & RECHTE (ADMIN-VERWALTUNG – DIREKT IN DB)
# ==========================================
if "admin" in tab_map:
    with tab_map["admin"]:
        st.subheader("🔐 Benutzerkonten, Profile & Spind-Zuordnung")
        st.caption(
            f"Lege hier Organisatoren (sehen alle Spinde & Bereiche) oder persönliche Kameraden-Profile an "
            f"(sehen nur ihre zugeordneten Spinde und können dort Wäschen eintragen). "
            f"Passwort-Reset setzt das Konto auf `{RESET_START_PW}` zurück."
        )

        df_kam_opts = query_df("SELECT id, name, spindnummer FROM kameraden ORDER BY spindnummer, name")
        spind_option_labels = {}
        for _, kr in df_kam_opts.iterrows():
            sp_nr = str(kr["spindnummer"] or "").strip()
            if sp_nr:
                key_val = sp_nr
                lbl_val = f"Spind {sp_nr} ({kr['name']})"
            else:
                key_val = f"kam:{int(kr['id'])}"
                lbl_val = f"{kr['name']} (ohne Spindnummer)"
            spind_option_labels[key_val] = lbl_val

        def format_spind_opt(k: str) -> str:
            return spind_option_labels.get(k, f"Spind {k}")

        PERM_LABELS = {
            "none": "❌ Kein Zugriff",
            "view": "👁️ Nur ansehen",
            "edit": "✏️ Ansehen & bearbeiten",
        }
        PERM_KEYS = list(PERM_LABELS.keys())

        EINBUCH_LABELS = {
            "none": "❌ Kein Zugriff",
            "edit": "✏️ Bestand einbuchen erlaubt",
        }
        EINBUCH_KEYS = list(EINBUCH_LABELS.keys())

        SCOPE_LABELS = {
            "all": "📋 Alle Spinde & Kameraden (Organisator)",
            "assigned": "🪪 Nur zugewiesene Spinde (nur eigener Spind & Wäschen)",
        }
        SCOPE_KEYS = list(SCOPE_LABELS.keys())

        with st.expander("➕ Neuen Benutzer-Account anlegen", expanded=True):
            with st.form("neuer_user_form", clear_on_submit=True):
                u_c1, u_c2, u_c3 = st.columns(3)
                new_username = u_c1.text_input("Benutzername (Login – dauerhaft)*", placeholder="z.B. max.mueller")
                new_anzeige = u_c2.text_input("Anzeigename (später selbst änderbar)*", placeholder="z.B. Max Müller")
                new_pw = u_c3.text_input("Start-Passwort*", type="password", placeholder=f"z.B. {RESET_START_PW}")

                sc_c1, sc_c2 = st.columns([1.4, 2])
                new_scope = sc_c1.selectbox(
                    "Profiltyp / Spind-Sichtbarkeit",
                    SCOPE_KEYS,
                    index=1,
                    format_func=lambda k: SCOPE_LABELS[k],
                )
                new_assigned_spinde = sc_c2.multiselect(
                    "Zugeordnete Spinde (bei persönlichem Profil)",
                    list(spind_option_labels.keys()),
                    format_func=format_spind_opt,
                    placeholder="Spindnummer(n) auswählen...",
                )

                new_is_admin = st.checkbox("👑 Vollzugriff als Administrator (sieht immer alles & verwaltet Benutzer)")

                st.markdown("**Bereichs-Berechtigungen (für Organisatoren ohne Admin-Status):**")
                p_c1, p_c2, p_c3, p_c4, p_c5 = st.columns(5)
                p_kam = p_c1.selectbox("Kameraden & Ausgabe", PERM_KEYS, index=2, format_func=lambda k: PERM_LABELS[k])
                p_lag = p_c2.selectbox("Lagerbestand", PERM_KEYS, index=1, format_func=lambda k: PERM_LABELS[k])
                p_ein = p_c3.selectbox("Bestand einbuchen", EINBUCH_KEYS, index=0, format_func=lambda k: EINBUCH_LABELS[k])
                p_stm = p_c4.selectbox("Kategorien/Marken/Soll", PERM_KEYS, index=0, format_func=lambda k: PERM_LABELS[k])
                p_bst = p_c5.selectbox("Bestellliste", PERM_KEYS, index=1, format_func=lambda k: PERM_LABELS[k])

                if st.form_submit_button("✅ Benutzer anlegen", type="primary"):
                    if not new_username.strip() or not new_anzeige.strip() or not new_pw:
                        st.error("Bitte Benutzername, Anzeigename und Start-Passwort ausfüllen.")
                    elif (not new_is_admin) and new_scope == "assigned" and not new_assigned_spinde:
                        st.error("Bitte mindestens einen Spind auswählen oder 'Alle Spinde (Organisator)' wählen.")
                    else:
                        conn = get_remote_conn()
                        try:
                            exists = conn.execute(
                                "SELECT id FROM benutzer WHERE username = ?", (new_username.strip(),)
                            ).fetchone()
                            if exists:
                                st.error("Dieser Benutzername existiert bereits.")
                            else:
                                pw_h, salt_h = hash_password(new_pw)
                                final_scope = "all" if new_is_admin else new_scope
                                final_spinde_json = json.dumps([] if final_scope == "all" else new_assigned_spinde)
                                if new_is_admin:
                                    p_kam = p_lag = p_ein = p_stm = p_bst = "edit"
                                conn.execute(
                                    """
                                    INSERT INTO benutzer (
                                        username, anzeigename, pw_hash, salt, ist_admin, aktiv, pw_muss_geaendert_werden,
                                        perm_kameraden, perm_lager, perm_einbuchen, perm_stammdaten, perm_bestellliste,
                                        spind_scope, erlaubte_spinde
                                    ) VALUES (?, ?, ?, ?, ?, 1, 1, ?, ?, ?, ?, ?, ?, ?)
                                """,
                                    (
                                        new_username.strip(),
                                        new_anzeige.strip(),
                                        pw_h,
                                        salt_h,
                                        1 if new_is_admin else 0,
                                        p_kam,
                                        p_lag,
                                        p_ein,
                                        p_stm,
                                        p_bst,
                                        final_scope,
                                        final_spinde_json,
                                    ),
                                )
                                conn.commit()
                                st.success(f"Benutzer '{new_anzeige.strip()}' angelegt (muss beim ersten Login ein eigenes Passwort vergeben).")
                                st.rerun()
                        finally:
                            conn.close()

        st.divider()
        st.markdown("#### Bestehende Benutzer, Profile & Spind-Zuordnungen")
        r_conn = get_remote_conn()
        try:
            df_users = read_df("SELECT * FROM benutzer ORDER BY id", r_conn)
        finally:
            r_conn.close()

        for _, u_row in df_users.iterrows():
            u_id = int(u_row["id"])
            is_self = u_id == current_user["id"]
            u_scope = u_row.get("spind_scope") or "all"
            u_spinde = parse_spind_list(u_row.get("erlaubte_spinde"))
            status_txt = "🟢 Aktiv" if int(u_row["aktiv"]) == 1 else "🔴 Deaktiviert"
            if int(u_row["ist_admin"]) == 1:
                rolle_txt = "👑 Admin (Alle Spinde)"
            elif u_scope == "assigned":
                sp_preview = ", ".join([format_spind_opt(s) for s in u_spinde]) if u_spinde else "kein Spind"
                rolle_txt = f"🪪 Nur Spind: {sp_preview}"
            else:
                rolle_txt = "📋 Organisator (Alle Spinde)"
            reset_hinweis = " · 🔑 Reset aktiv" if int(u_row.get("pw_muss_geaendert_werden") or 0) == 1 else ""

            with st.container(border=True):
                st.markdown(
                    f"**{u_row['anzeigename']}** · Login: `{u_row['username']}` · {rolle_txt} · {status_txt}{reset_hinweis}"
                )
                with st.form(f"edit_user_{u_id}"):
                    ec1, ec2 = st.columns([3, 1.5])
                    ec1.text_input("Login-Benutzername (fest)", value=u_row["username"], disabled=True)
                    ed_aktiv = ec2.checkbox("Konto aktiv", value=bool(int(u_row["aktiv"]) == 1), disabled=is_self)
                    ed_admin = ec2.checkbox("👑 Admin", value=bool(int(u_row["ist_admin"]) == 1), disabled=is_self)

                    es1, es2 = st.columns([1.4, 2])
                    ed_scope = es1.selectbox(
                        "Profiltyp / Spind-Sichtbarkeit",
                        SCOPE_KEYS,
                        index=SCOPE_KEYS.index(u_scope) if u_scope in SCOPE_KEYS else 0,
                        format_func=lambda k: SCOPE_LABELS[k],
                        disabled=is_self,
                    )
                    all_choices_edit = list(dict.fromkeys(list(spind_option_labels.keys()) + u_spinde))
                    ed_spinde = es2.multiselect(
                        "Zugeordnete Spinde",
                        all_choices_edit,
                        default=u_spinde,
                        format_func=format_spind_opt,
                        disabled=is_self,
                    )

                    ep1, ep2, ep3, ep4, ep5 = st.columns(5)
                    ed_kam = ep1.selectbox(
                        "Kameraden & Ausgabe",
                        PERM_KEYS,
                        index=PERM_KEYS.index(u_row["perm_kameraden"]) if u_row["perm_kameraden"] in PERM_KEYS else 1,
                        format_func=lambda k: PERM_LABELS[k],
                    )
                    ed_lag = ep2.selectbox(
                        "Lagerbestand",
                        PERM_KEYS,
                        index=PERM_KEYS.index(u_row["perm_lager"]) if u_row["perm_lager"] in PERM_KEYS else 1,
                        format_func=lambda k: PERM_LABELS[k],
                    )
                    ed_ein = ep3.selectbox(
                        "Bestand einbuchen",
                        EINBUCH_KEYS,
                        index=EINBUCH_KEYS.index(u_row["perm_einbuchen"]) if u_row["perm_einbuchen"] in EINBUCH_KEYS else 0,
                        format_func=lambda k: EINBUCH_LABELS[k],
                    )
                    ed_stm = ep4.selectbox(
                        "Kategorien/Marken/Soll",
                        PERM_KEYS,
                        index=PERM_KEYS.index(u_row["perm_stammdaten"]) if u_row["perm_stammdaten"] in PERM_KEYS else 0,
                        format_func=lambda k: PERM_LABELS[k],
                    )
                    ed_bst = ep5.selectbox(
                        "Bestellliste",
                        PERM_KEYS,
                        index=PERM_KEYS.index(u_row["perm_bestellliste"]) if u_row["perm_bestellliste"] in PERM_KEYS else 1,
                        format_func=lambda k: PERM_LABELS[k],
                    )

                    if is_self:
                        b_save, = st.columns(1)
                        b_reset = None
                        b_del = None
                    else:
                        b_save, b_reset, b_del = st.columns([2, 1.5, 1])

                    if b_save.form_submit_button("💾 Rechte & Spind-Profil speichern", width="stretch"):
                        final_ed_scope = "all" if ed_admin else ed_scope
                        if (not ed_admin) and final_ed_scope == "assigned" and not ed_spinde:
                            st.error("Bitte mindestens einen Spind auswählen oder 'Alle Spinde (Organisator)' wählen.")
                        else:
                            if ed_admin:
                                ed_kam = ed_lag = ed_ein = ed_stm = ed_bst = "edit"
                            conn = get_remote_conn()
                            try:
                                conn.execute(
                                    """
                                    UPDATE benutzer
                                    SET ist_admin = ?, aktiv = ?,
                                        perm_kameraden = ?, perm_lager = ?, perm_einbuchen = ?,
                                        perm_stammdaten = ?, perm_bestellliste = ?,
                                        spind_scope = ?, erlaubte_spinde = ?
                                    WHERE id = ?
                                """,
                                    (
                                        1 if ed_admin else 0,
                                        1 if ed_aktiv else 0,
                                        ed_kam,
                                        ed_lag,
                                        ed_ein,
                                        ed_stm,
                                        ed_bst,
                                        final_ed_scope,
                                        json.dumps([] if final_ed_scope == "all" else ed_spinde),
                                        u_id,
                                    ),
                                )
                                conn.commit()
                            finally:
                                conn.close()
                            st.success("Profil & Rechte gespeichert!")
                            st.rerun()

                    if b_reset is not None and b_reset.form_submit_button(
                        f"🔄 Passwort auf '{RESET_START_PW}' zurücksetzen", width="stretch"
                    ):
                        pw_h, salt_h = hash_password(RESET_START_PW)
                        conn = get_remote_conn()
                        try:
                            conn.execute(
                                """
                                UPDATE benutzer
                                SET pw_hash = ?, salt = ?, pw_muss_geaendert_werden = 1
                                WHERE id = ?
                            """,
                                (pw_h, salt_h, u_id),
                            )
                            conn.commit()
                        finally:
                            conn.close()
                        st.success(
                            f"Passwort für '{u_row['anzeigename']}' auf '{RESET_START_PW}' zurückgesetzt. "
                            "Der Benutzer muss beim nächsten Login ein eigenes Passwort vergeben."
                        )
                        st.rerun()

                    if b_del is not None and b_del.form_submit_button("🗑️ Konto löschen", width="stretch"):
                        conn = get_remote_conn()
                        try:
                            conn.execute("DELETE FROM benutzer WHERE id = ?", (u_id,))
                            conn.commit()
                        finally:
                            conn.close()
                        st.rerun()
