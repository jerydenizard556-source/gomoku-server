"""Additive championship feature: free registration, 8-32 players, fixed groups of 4."""
import os, time, secrets
import psycopg
from psycopg.rows import dict_row

DATABASE_URL = os.getenv("DATABASE_URL", "").strip()

class ChampionshipError(Exception):
    pass

def _db():
    if not DATABASE_URL:
        raise ChampionshipError("Database pa disponib.")
    return psycopg.connect(DATABASE_URL, row_factory=dict_row)

def init_schema():
    with _db() as conn:
        conn.execute("""
        CREATE TABLE IF NOT EXISTS gomoku_championships (
          championship_id TEXT PRIMARY KEY,
          organizer_id TEXT NOT NULL,
          title TEXT NOT NULL,
          max_players INTEGER NOT NULL CHECK (max_players BETWEEN 8 AND 32 AND max_players % 4 = 0),
          status TEXT NOT NULL DEFAULT 'registration',
          created_at BIGINT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS gomoku_championship_entries (
          championship_id TEXT NOT NULL REFERENCES gomoku_championships(championship_id) ON DELETE CASCADE,
          player_id TEXT NOT NULL,
          group_no INTEGER,
          joined_at BIGINT NOT NULL,
          PRIMARY KEY(championship_id, player_id)
        );
        CREATE INDEX IF NOT EXISTS idx_championship_entries ON gomoku_championship_entries(championship_id);
        """)

def _view(conn, cid, viewer_id=None):
    row = conn.execute("SELECT * FROM gomoku_championships WHERE championship_id=%s", (cid,)).fetchone()
    if not row:
        raise ChampionshipError("Championnat sa a pa egziste.")
    entries = conn.execute("""
      SELECT e.player_id, p.username, e.group_no
      FROM gomoku_championship_entries e
      LEFT JOIN players p ON p.id::text=e.player_id
      WHERE e.championship_id=%s ORDER BY e.joined_at, e.player_id
    """, (cid,)).fetchall()
    players = [dict(x) for x in entries]
    row = dict(row)
    row["players"] = players
    row["player_count"] = len(players)
    row["groups_count"] = row["max_players"] // 4
    row["is_organizer"] = viewer_id is not None and str(row["organizer_id"]) == str(viewer_id)
    return row

def list_championships(viewer_id=None):
    with _db() as conn:
        rows = conn.execute("SELECT championship_id FROM gomoku_championships ORDER BY created_at DESC LIMIT 50").fetchall()
        return [_view(conn, r["championship_id"], viewer_id) for r in rows]

def create_championship(organizer_id, title, max_players):
    title = str(title or "").strip()
    try: capacity = int(max_players)
    except (TypeError, ValueError): raise ChampionshipError("Chwazi yon kapasite valab.")
    if not title or len(title) > 80: raise ChampionshipError("Non championnat lan dwe genyen 1–80 karaktè.")
    if capacity < 8 or capacity > 32 or capacity % 4:
        raise ChampionshipError("Kapasite a dwe 8–32 jwè, epi li dwe yon miltip 4.")
    cid = "champ_" + secrets.token_urlsafe(10).replace("-", "_")
    with _db() as conn:
        conn.execute("INSERT INTO gomoku_championships(championship_id,organizer_id,title,max_players,created_at) VALUES(%s,%s,%s,%s,%s)",
                     (cid, str(organizer_id), title, capacity, int(time.time())))
        return {"ok": True, "championship": _view(conn, cid, organizer_id), "message": "Championnat kreye."}

def join_championship(championship_id, player_id):
    with _db() as conn:
        row = conn.execute("SELECT * FROM gomoku_championships WHERE championship_id=%s FOR UPDATE", (str(championship_id),)).fetchone()
        if not row: raise ChampionshipError("Championnat sa a pa egziste.")
        if row["status"] != "registration": raise ChampionshipError("Enskripsyon fèmen pou championnat sa a.")
        count = conn.execute("SELECT COUNT(*) AS n FROM gomoku_championship_entries WHERE championship_id=%s", (str(championship_id),)).fetchone()["n"]
        exists = conn.execute("SELECT 1 FROM gomoku_championship_entries WHERE championship_id=%s AND player_id=%s", (str(championship_id), str(player_id))).fetchone()
        if exists: raise ChampionshipError("Ou deja enskri nan championnat sa a.")
        if count >= row["max_players"]: raise ChampionshipError("Championnat lan deja plen.")
        conn.execute("INSERT INTO gomoku_championship_entries(championship_id,player_id,joined_at) VALUES(%s,%s,%s)",
                     (str(championship_id), str(player_id), int(time.time())))
        count += 1
        if count == row["max_players"]:
            ids = conn.execute("SELECT player_id FROM gomoku_championship_entries WHERE championship_id=%s ORDER BY joined_at, player_id", (str(championship_id),)).fetchall()
            for idx, entry in enumerate(ids):
                conn.execute("UPDATE gomoku_championship_entries SET group_no=%s WHERE championship_id=%s AND player_id=%s",
                             (idx // 4 + 1, str(championship_id), entry["player_id"]))
            conn.execute("UPDATE gomoku_championships SET status='groups_ready' WHERE championship_id=%s", (str(championship_id),))
        return {"ok": True, "championship": _view(conn, str(championship_id), player_id), "message": "Enskripsyon ou anrejistre."}
