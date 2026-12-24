"""SQLite-backed cache for slow-changing tactical data, match xG history, and API snapshots."""

from __future__ import annotations

from contextlib import contextmanager
import json
import sqlite3
import time
from pathlib import Path
from typing import Any, Iterator

DEFAULT_CACHE_DIR = Path(__file__).resolve().parent.parent / "data_cache"
DEFAULT_DB_PATH = DEFAULT_CACHE_DIR / "modeling_cache.sqlite"


class ModelingCache:
    """Lightweight SQLite store for tactical stats, match history, and TTL API responses."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        self.db_path = Path(db_path) if db_path else DEFAULT_DB_PATH
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=15)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS kv_cache (
                    cache_key TEXT PRIMARY KEY,
                    payload_json TEXT NOT NULL,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS tactical_team_stats (
                    source TEXT NOT NULL,
                    league_code TEXT NOT NULL,
                    season TEXT NOT NULL,
                    team_key TEXT NOT NULL,
                    team_name TEXT NOT NULL,
                    matches_played INTEGER DEFAULT 0,
                    npxg_for REAL,
                    npxg_against REAL,
                    xg_for REAL,
                    xg_against REAL,
                    goals_for REAL,
                    goals_against REAL,
                    psxg_against REAL,
                    ppda REAL,
                    ppda_allowed REAL,
                    field_tilt REAL,
                    finishing_luck REAL,
                    gk_luck REAL,
                    raw_json TEXT,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (source, league_code, season, team_key)
                );

                CREATE TABLE IF NOT EXISTS tactical_match_history (
                    source TEXT NOT NULL,
                    league_code TEXT NOT NULL,
                    season TEXT NOT NULL,
                    match_id TEXT NOT NULL,
                    match_date TEXT NOT NULL,
                    home_team TEXT NOT NULL,
                    away_team TEXT NOT NULL,
                    home_key TEXT NOT NULL,
                    away_key TEXT NOT NULL,
                    home_goals INTEGER,
                    away_goals INTEGER,
                    home_xg REAL,
                    away_xg REAL,
                    home_npxg REAL,
                    away_npxg REAL,
                    home_ppda REAL,
                    away_ppda REAL,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (source, league_code, season, match_id)
                );

                CREATE INDEX IF NOT EXISTS idx_tmh_league_date
                    ON tactical_match_history (league_code, match_date);
                """
            )

    def get_kv(self, key: str, max_age_seconds: float = 43200.0) -> Any | None:
        now = time.time()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json, updated_at FROM kv_cache WHERE cache_key = ?",
                (key,),
            ).fetchone()
            if not row:
                return None
            if max_age_seconds > 0 and (now - float(row["updated_at"])) > max_age_seconds:
                return None
            try:
                return json.loads(row["payload_json"])
            except Exception:
                return None

    def set_kv(self, key: str, payload: Any) -> None:
        now = time.time()
        text = json.dumps(payload, ensure_ascii=False)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO kv_cache (cache_key, payload_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    payload_json = excluded.payload_json,
                    updated_at = excluded.updated_at
                """,
                (key, text, now),
            )

    def upsert_team_stats(self, rows: list[dict[str, Any]]) -> int:
        if not rows:
            return 0
        now = time.time()
        with self._connect() as conn:
            for r in rows:
                conn.execute(
                    """
                    INSERT INTO tactical_team_stats (
                        source, league_code, season, team_key, team_name,
                        matches_played, npxg_for, npxg_against, xg_for, xg_against,
                        goals_for, goals_against, psxg_against, ppda, ppda_allowed,
                        field_tilt, finishing_luck, gk_luck, raw_json, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(source, league_code, season, team_key) DO UPDATE SET
                        team_name = excluded.team_name,
                        matches_played = excluded.matches_played,
                        npxg_for = excluded.npxg_for,
                        npxg_against = excluded.npxg_against,
                        xg_for = excluded.xg_for,
                        xg_against = excluded.xg_against,
                        goals_for = excluded.goals_for,
                        goals_against = excluded.goals_against,
                        psxg_against = excluded.psxg_against,
                        ppda = excluded.ppda,
                        ppda_allowed = excluded.ppda_allowed,
                        field_tilt = excluded.field_tilt,
                        finishing_luck = excluded.finishing_luck,
                        gk_luck = excluded.gk_luck,
                        raw_json = excluded.raw_json,
                        updated_at = excluded.updated_at
                    """,
                    (
                        r["source"],
                        r["league_code"],
                        str(r["season"]),
                        r["team_key"],
                        r["team_name"],
                        int(r.get("matches_played") or 0),
                        r.get("npxg_for"),
                        r.get("npxg_against"),
                        r.get("xg_for"),
                        r.get("xg_against"),
                        r.get("goals_for"),
                        r.get("goals_against"),
                        r.get("psxg_against"),
                        r.get("ppda"),
                        r.get("ppda_allowed"),
                        r.get("field_tilt"),
                        r.get("finishing_luck"),
                        r.get("gk_luck"),
                        json.dumps(r.get("raw") or {}, ensure_ascii=False),
                        now,
                    ),
                )
        return len(rows)

    def get_league_team_stats(
        self,
        league_code: str,
        season: str | None = None,
        source: str | None = None,
        max_age_seconds: float = 86400.0,
    ) -> list[dict[str, Any]]:
        clauses = ["league_code = ?"]
        params: list[Any] = [league_code]
        if season is not None:
            clauses.append("season = ?")
            params.append(str(season))
        if source is not None:
            clauses.append("source = ?")
            params.append(source)
        if max_age_seconds > 0:
            clauses.append("updated_at >= ?")
            params.append(time.time() - max_age_seconds)
        sql = f"SELECT * FROM tactical_team_stats WHERE {' AND '.join(clauses)} ORDER BY team_name"
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
            return [dict(row) for row in rows]

    def upsert_match_history(self, rows: list[dict[str, Any]]) -> int:
        if not rows:
            return 0
        now = time.time()
        with self._connect() as conn:
            for r in rows:
                conn.execute(
                    """
                    INSERT INTO tactical_match_history (
                        source, league_code, season, match_id, match_date,
                        home_team, away_team, home_key, away_key,
                        home_goals, away_goals, home_xg, away_xg,
                        home_npxg, away_npxg, home_ppda, away_ppda, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(source, league_code, season, match_id) DO UPDATE SET
                        match_date = excluded.match_date,
                        home_team = excluded.home_team,
                        away_team = excluded.away_team,
                        home_key = excluded.home_key,
                        away_key = excluded.away_key,
                        home_goals = excluded.home_goals,
                        away_goals = excluded.away_goals,
                        home_xg = excluded.home_xg,
                        away_xg = excluded.away_xg,
                        home_npxg = excluded.home_npxg,
                        away_npxg = excluded.away_npxg,
                        home_ppda = excluded.home_ppda,
                        away_ppda = excluded.away_ppda,
                        updated_at = excluded.updated_at
                    """,
                    (
                        r["source"],
                        r["league_code"],
                        str(r["season"]),
                        str(r["match_id"]),
                        str(r["match_date"]),
                        r["home_team"],
                        r["away_team"],
                        r["home_key"],
                        r["away_key"],
                        r.get("home_goals"),
                        r.get("away_goals"),
                        r.get("home_xg"),
                        r.get("away_xg"),
                        r.get("home_npxg"),
                        r.get("away_npxg"),
                        r.get("home_ppda"),
                        r.get("away_ppda"),
                        now,
                    ),
                )
        return len(rows)

    def get_match_history(
        self,
        league_code: str,
        season: str | None = None,
        source: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses = ["league_code = ?"]
        params: list[Any] = [league_code]
        if season is not None:
            clauses.append("season = ?")
            params.append(str(season))
        if source is not None:
            clauses.append("source = ?")
            params.append(source)
        sql = f"SELECT * FROM tactical_match_history WHERE {' AND '.join(clauses)} ORDER BY match_date ASC"
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
            return [dict(row) for row in rows]

    def get_team_match_history(
        self,
        team_keys: list[str] | tuple[str, ...],
        season: str | None = None,
    ) -> list[dict[str, Any]]:
        """Query cached match history across ALL competitions (domestic league + UCL/UEL/cups) for given team keys."""
        keys = [str(k).strip() for k in (team_keys or []) if str(k or "").strip()]
        if not keys:
            return []
        placeholders = ", ".join("?" for _ in keys)
        clauses = [f"(home_key IN ({placeholders}) OR away_key IN ({placeholders}))"]
        params: list[Any] = list(keys) + list(keys)
        if season is not None:
            clauses.append("season = ?")
            params.append(str(season))
        sql = f"SELECT * FROM tactical_match_history WHERE {' AND '.join(clauses)} ORDER BY match_date ASC"
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
            return [dict(row) for row in rows]
