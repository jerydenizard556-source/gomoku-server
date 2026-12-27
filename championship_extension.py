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
        ALTER TABLE gomoku_championships ADD COLUMN IF NOT EXISTS started_at BIGINT;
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


def _ensure_match_schema(conn):
    conn.execute("""
      CREATE TABLE IF NOT EXISTS gomoku_championship_matches (
        match_id TEXT PRIMARY KEY,
        championship_id TEXT NOT NULL REFERENCES gomoku_championships(championship_id) ON DELETE CASCADE,
        group_no INTEGER NOT NULL,
        match_no INTEGER NOT NULL,
        player1_id TEXT NOT NULL,
        player2_id TEXT NOT NULL,
        winner_id TEXT,
        is_draw BOOLEAN NOT NULL DEFAULT FALSE,
        status TEXT NOT NULL DEFAULT 'waiting',
        room_code TEXT,
        created_at BIGINT NOT NULL,
        UNIQUE(championship_id, group_no, match_no)
      );
      CREATE INDEX IF NOT EXISTS idx_championship_matches
        ON gomoku_championship_matches(championship_id, group_no, match_no);
    """)

def _standings(conn, cid):
    rows = conn.execute("""
      SELECT e.player_id, COALESCE(p.username, 'Jwè ' || e.player_id) AS username,
             e.group_no,
             COUNT(m.match_id) FILTER (WHERE m.status='finished') AS played,
             COUNT(m.match_id) FILTER (WHERE m.status='finished' AND m.winner_id=e.player_id) AS wins,
             COUNT(m.match_id) FILTER (WHERE m.status='finished' AND m.is_draw) AS draws,
             COUNT(m.match_id) FILTER (WHERE m.status='finished' AND m.winner_id IS NOT NULL AND m.winner_id<>e.player_id) AS losses
      FROM gomoku_championship_entries e
      LEFT JOIN players p ON p.id::text=e.player_id
      LEFT JOIN gomoku_championship_matches m ON m.championship_id=e.championship_id
        AND (m.player1_id=e.player_id OR m.player2_id=e.player_id)
      WHERE e.championship_id=%s
      GROUP BY e.player_id,p.username,e.group_no
      ORDER BY e.group_no, (COUNT(m.match_id) FILTER (WHERE m.status='finished' AND m.winner_id=e.player_id)*3
        + COUNT(m.match_id) FILTER (WHERE m.status='finished' AND m.is_draw)) DESC,
        COUNT(m.match_id) FILTER (WHERE m.status='finished' AND m.winner_id=e.player_id) DESC,
        p.username
    """, (cid,)).fetchall()
    result=[]
    for x in rows:
        d=dict(x); d["points"]=int(d["wins"] or 0)*3+int(d["draws"] or 0)
        result.append(d)
    return result

def _detail(conn, cid, viewer_id=None):
    data=_view(conn,cid,viewer_id)
    _ensure_match_schema(conn)
    matches=conn.execute("""
      SELECT m.*, COALESCE(p1.username,'Jwè '||m.player1_id) AS player1_name,
             COALESCE(p2.username,'Jwè '||m.player2_id) AS player2_name
      FROM gomoku_championship_matches m
      LEFT JOIN players p1 ON p1.id::text=m.player1_id
      LEFT JOIN players p2 ON p2.id::text=m.player2_id
      WHERE m.championship_id=%s ORDER BY m.group_no,m.match_no
    """,(cid,)).fetchall()
    data["matches"]=[dict(x) for x in matches]
    data["standings"]=_standings(conn,cid) if data["matches"] else []
    return data

def get_championship(championship_id, viewer_id=None):
    with _db() as conn:
        return _detail(conn,str(championship_id),viewer_id)

def launch_championship(championship_id, organizer_id):
    cid=str(championship_id or "")
    with _db() as conn:
        row=conn.execute("SELECT * FROM gomoku_championships WHERE championship_id=%s FOR UPDATE",(cid,)).fetchone()
        if not row: raise ChampionshipError("Championnat sa a pa egziste.")
        if str(row["organizer_id"])!=str(organizer_id):
            raise ChampionshipError("Se òganizatè a sèlman ki ka lanse championnat sa a.")
        if row["status"]!="groups_ready":
            raise ChampionshipError("Ou ka lanse championnat la sèlman lè tout plas yo ranpli epi gwoup yo pare.")
        entries=conn.execute("""
          SELECT player_id,group_no FROM gomoku_championship_entries
          WHERE championship_id=%s ORDER BY group_no,joined_at,player_id
        """,(cid,)).fetchall()
        if len(entries)!=int(row["max_players"]) or any(x["group_no"] is None for x in entries):
            raise ChampionshipError("Tout plas yo dwe ranpli, ak gwoup 4 jwè yo pare, anvan lansman.")
        _ensure_match_schema(conn)
        existing=conn.execute("SELECT COUNT(*) AS n FROM gomoku_championship_matches WHERE championship_id=%s",(cid,)).fetchone()["n"]
        if existing:
            raise ChampionshipError("Match championnat sa a deja prepare.")
        by_group={}
        for entry in entries: by_group.setdefault(int(entry["group_no"]),[]).append(str(entry["player_id"]))
        total=0
        for group_no,ids in sorted(by_group.items()):
            if len(ids)!=4: raise ChampionshipError("Chak gwoup dwe gen egzakteman 4 jwè.")
            pairs=[(ids[0],ids[1]),(ids[0],ids[2]),(ids[0],ids[3]),(ids[1],ids[2]),(ids[1],ids[3]),(ids[2],ids[3])]
            for match_no,(p1,p2) in enumerate(pairs,1):
                mid="cm_"+secrets.token_urlsafe(10).replace("-","_")
                conn.execute("""INSERT INTO gomoku_championship_matches
                  (match_id,championship_id,group_no,match_no,player1_id,player2_id,created_at)
                  VALUES(%s,%s,%s,%s,%s,%s,%s)""",(mid,cid,group_no,match_no,p1,p2,int(time.time())))
                total+=1
        conn.execute("UPDATE gomoku_championships SET status='group_stage',started_at=%s WHERE championship_id=%s",(int(time.time()),cid))
        return {"ok":True,"message":"Championat lanse! Orè match gwoup yo pare.","matches_created":total,
                "championship":_detail(conn,cid,organizer_id)}

def get_championship_match(championship_id, match_id):
    with _db() as conn:
        row=conn.execute("""SELECT m.*,c.status AS championship_status
          FROM gomoku_championship_matches m JOIN gomoku_championships c USING(championship_id)
          WHERE m.championship_id=%s AND m.match_id=%s""",(str(championship_id),str(match_id))).fetchone()
        if not row: raise ChampionshipError("Match championnat sa a pa egziste.")
        return dict(row)

def attach_championship_match(championship_id,match_id,room_code,player_id):
    with _db() as conn:
        m=conn.execute("""SELECT * FROM gomoku_championship_matches
          WHERE championship_id=%s AND match_id=%s FOR UPDATE""",(str(championship_id),str(match_id))).fetchone()
        if not m: raise ChampionshipError("Match championnat sa a pa egziste.")
        if str(player_id) not in {str(m["player1_id"]),str(m["player2_id"])}:
            raise ChampionshipError("Ou pa enskri nan match sa a.")
        if m["status"]=="finished": raise ChampionshipError("Match sa a deja fini.")
        if m["room_code"] and m["room_code"]!=room_code:
            raise ChampionshipError("Match sa a deja gen yon chanm aktif.")
        conn.execute("UPDATE gomoku_championship_matches SET room_code=%s,status='playing' WHERE match_id=%s",(room_code,str(match_id)))
        return {"ok":True}

def record_championship_result(championship_id,match_id,winner_id=None,is_draw=False):
    with _db() as conn:
        m=conn.execute("""SELECT * FROM gomoku_championship_matches
          WHERE championship_id=%s AND match_id=%s FOR UPDATE""",(str(championship_id),str(match_id))).fetchone()
        if not m: raise ChampionshipError("Match championnat sa a pa egziste.")
        if is_draw:
            conn.execute("UPDATE gomoku_championship_matches SET status='waiting',room_code=NULL,winner_id=NULL,is_draw=FALSE WHERE match_id=%s",(str(match_id),))
            return {"ok":True,"status":"waiting","message":"Match nil; li disponib pou rejwe."}
        if str(winner_id) not in {str(m["player1_id"]),str(m["player2_id"])}:
            raise ChampionshipError("Gayan an pa yon jwè nan match sa a.")
        conn.execute("UPDATE gomoku_championship_matches SET status='finished',winner_id=%s,is_draw=FALSE WHERE match_id=%s",(str(winner_id),str(match_id)))
        return {"ok":True,"status":"finished"}


def _ensure_chat_schema(conn):
    conn.execute("""
      CREATE TABLE IF NOT EXISTS gomoku_championship_messages (
        message_id BIGSERIAL PRIMARY KEY,
        championship_id TEXT NOT NULL REFERENCES gomoku_championships(championship_id) ON DELETE CASCADE,
        player_id TEXT NOT NULL,
        username TEXT NOT NULL,
        message TEXT NOT NULL CHECK (char_length(message) BETWEEN 1 AND 500),
        created_at BIGINT NOT NULL
      );
      CREATE INDEX IF NOT EXISTS idx_championship_messages
        ON gomoku_championship_messages(championship_id, created_at, message_id);
    """)

def championship_member_ids(championship_id):
    cid=str(championship_id or "")
    with _db() as conn:
        row=conn.execute("SELECT organizer_id FROM gomoku_championships WHERE championship_id=%s",(cid,)).fetchone()
        if not row: raise ChampionshipError("Championship sa a pa egziste.")
        ids={str(row["organizer_id"])}
        entries=conn.execute("SELECT player_id FROM gomoku_championship_entries WHERE championship_id=%s",(cid,)).fetchall()
        ids.update(str(x["player_id"]) for x in entries)
        return ids

def list_championship_messages(championship_id, player_id):
    cid=str(championship_id or "")
    with _db() as conn:
        row=conn.execute("SELECT organizer_id FROM gomoku_championships WHERE championship_id=%s",(cid,)).fetchone()
        if not row: raise ChampionshipError("Championship sa a pa egziste.")
        member=conn.execute("SELECT 1 FROM gomoku_championship_entries WHERE championship_id=%s AND player_id=%s",(cid,str(player_id))).fetchone()
        if str(row["organizer_id"])!=str(player_id) and not member:
            raise ChampionshipError("Mesaj yo rezève pou òganizatè ak jwè ki enskri yo.")
        _ensure_chat_schema(conn)
        rows=conn.execute("""SELECT message_id,player_id,username,message,created_at
          FROM gomoku_championship_messages WHERE championship_id=%s
          ORDER BY created_at DESC,message_id DESC LIMIT 100""",(cid,)).fetchall()
        return [dict(x) for x in reversed(rows)]

def championship_chat(championship_id, player_id, username, message):
    cid=str(championship_id or "")
    body=str(message or "").strip()
    if not body: raise ChampionshipError("Ekri yon mesaj anvan ou voye li.")
    if len(body)>500: raise ChampionshipError("Mesaj la pa dwe depase 500 karaktè.")
    with _db() as conn:
        row=conn.execute("SELECT organizer_id FROM gomoku_championships WHERE championship_id=%s",(cid,)).fetchone()
        if not row: raise ChampionshipError("Championship sa a pa egziste.")
        member=conn.execute("SELECT 1 FROM gomoku_championship_entries WHERE championship_id=%s AND player_id=%s",(cid,str(player_id))).fetchone()
        if str(row["organizer_id"])!=str(player_id) and not member:
            raise ChampionshipError("Se òganizatè ak jwè ki enskri yo sèlman ki ka voye mesaj.")
        _ensure_chat_schema(conn)
        conn.execute("""INSERT INTO gomoku_championship_messages
          (championship_id,player_id,username,message,created_at) VALUES(%s,%s,%s,%s,%s)""",
          (cid,str(player_id),str(username or "Jwè")[:80],body,int(time.time())))
    return {"ok":True,"messages":list_championship_messages(cid,player_id)}
