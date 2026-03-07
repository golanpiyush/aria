"""
ARIA Memory Engine — 3-Layer Architecture
==========================================

Layer 1 — SHARED facts      (owner="shared")   — visible to ALL users
Layer 2 — PRIVATE facts     (owner="username")  — visible ONLY to that user
Layer 3 — CROSS-USER msgs   (cross_messages)    — async delivery from user A → user B

Extra:
  - Smart expiry: time-bound facts auto-delete when stale
  - secret_from:  fact is hidden from a specific user (surprise protection)
  - Shared lists: shopping, todo, chores — any user can read/write
  - Dedup:        near-duplicate facts are silently skipped
  - Conversations stored per-user (private by default)
"""

import re

import chromadb
from chromadb.utils.embedding_functions import ONNXMiniLM_L6_V2
import json
import time
import os
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

# ─── Paths ────────────────────────────────────────────────────────────────────

BASE_DIR   = Path(__file__).parent
MEMORY_DIR = BASE_DIR / ".." / "memory"
MEMORY_DIR.mkdir(parents=True, exist_ok=True)

DB_PATH = MEMORY_DIR / "aria_memory.db"

OLLAMA_HOST = "http://127.0.0.1:11434"
ARIA_MODEL  = "qwen2.5:7b-instruct-q4_K_M"

# ─── ChromaDB (vector search for conversations + facts) ───────────────────────

embedding_fn = ONNXMiniLM_L6_V2()
chroma_client = chromadb.PersistentClient(path=str(MEMORY_DIR))

conv_collection = chroma_client.get_or_create_collection(
    name="conversations",
    embedding_function=embedding_fn,
    metadata={"hnsw:space": "cosine"}
)

facts_collection = chroma_client.get_or_create_collection(
    name="user_facts_v2",          # v2 so it doesn't clash with old collection
    embedding_function=embedding_fn,
    metadata={"hnsw:space": "cosine"}
)

# ─── SQLite (structured: cross-user messages, lists, expiry metadata) ─────────

_db_lock = threading.Lock()

def _get_db() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def _seed_aria_birth():
    """
    Store ARIA's birth as a permanent timeline event on first run.
    Only runs once — checks if already seeded.
    """
    with _db_lock:
        conn = _get_db()
        exists = conn.execute(
            "SELECT id FROM aria_timeline WHERE event LIKE '%became operational%' LIMIT 1"
        ).fetchone()
        if not exists:
            conn.execute(
                """INSERT INTO aria_timeline (username, event, context, importance, created_at)
                   VALUES (?, ?, ?, ?, ?)""",
                (
                    "aria",
                    "ARIA became operational for the first time.",
                    "Born at SSTC Bhilai college lab, built by Piyush Golan and Soniya Singh as a 4th sem AIML mini-project. First conversation in early 2026.",
                    "milestone",
                    "2026-01-17T14:38:52+00:00"   # approximate birth date
                )
            )
            conn.commit()
            print("[Memory] ARIA birth milestone seeded.")
        conn.close()
        
def _init_db():
    """Create tables if they don't exist."""
    with _db_lock:
        conn = _get_db()
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS fact_meta (
            chroma_id    TEXT PRIMARY KEY,
            owner        TEXT NOT NULL DEFAULT 'shared',
            category     TEXT NOT NULL DEFAULT 'general',
            secret_from  TEXT,
            expires_at   TEXT,
            created_by   TEXT,
            created_at   TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS cross_messages (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            from_user    TEXT NOT NULL,
            to_user      TEXT NOT NULL,
            content      TEXT NOT NULL,
            delivered    INTEGER NOT NULL DEFAULT 0,
            deliver_once INTEGER NOT NULL DEFAULT 1,
            created_at   TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS shared_lists (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            list_name    TEXT NOT NULL,
            item         TEXT NOT NULL,
            done         INTEGER NOT NULL DEFAULT 0,
            added_by     TEXT NOT NULL,
            created_at   TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS evolution_counters (
            username     TEXT PRIMARY KEY,
            turn_count   INTEGER NOT NULL DEFAULT 0,
            last_evolved TEXT
        );

        CREATE TABLE IF NOT EXISTS aria_timeline (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            username     TEXT NOT NULL,
            event        TEXT NOT NULL,
            context      TEXT,
            importance   TEXT NOT NULL DEFAULT 'normal',
            created_at   TEXT NOT NULL
        );
        """)
        conn.commit()
        conn.close()

_init_db()
_seed_aria_birth()

# ─── Helpers ──────────────────────────────────────────────────────────────────



def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _is_expired(expires_at: str | None) -> bool:
    if not expires_at:
        return False
    try:
        exp = datetime.fromisoformat(expires_at)
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        return datetime.now(timezone.utc) > exp
    except Exception:
        return False


def _purge_expired_facts():
    """Delete facts whose expiry has passed. Called lazily on retrieval."""
    try:
        with _db_lock:
            conn = _get_db()
            rows = conn.execute(
                "SELECT chroma_id, expires_at FROM fact_meta WHERE expires_at IS NOT NULL"
            ).fetchall()
            to_delete = [r["chroma_id"] for r in rows if _is_expired(r["expires_at"])]
            if to_delete:
                conn.execute(
                    f"DELETE FROM fact_meta WHERE chroma_id IN ({','.join('?'*len(to_delete))})",
                    to_delete
                )
                conn.commit()
                facts_collection.delete(ids=to_delete)
                print(f"[Memory] Purged {len(to_delete)} expired facts")
            conn.close()
    except Exception as e:
        print(f"[Memory] Purge error: {e}")


# ─── Save Facts (3-layer aware) ───────────────────────────────────────────────

def save_user_fact(
    fact:        str,
    category:    str  = "general",
    owner:       str  = "shared",     # "shared" or username
    created_by:  str  = "system",
    expires_at:  str  = None,         # ISO datetime or None
    secret_from: str  = None,         # username to hide this from
    session_id:  str  = "default",
) -> str | None:
    """
    Save a fact to the 3-layer memory.
    Returns the chroma_id of the stored fact, or None if deduped.
    """
    try:
        # ── Dedup: skip near-identical facts for same owner ──
        total = facts_collection.count()
        if total > 0:
            existing = facts_collection.query(
                query_texts=[fact],
                n_results=min(3, total),
                where={"owner": owner} if owner != "shared" else None,
            )
            if existing["distances"] and existing["distances"][0]:
                for dist, meta in zip(existing["distances"][0], existing["metadatas"][0]):
                    similarity = 1 - dist
                    if similarity > 0.92 and meta.get("owner") == owner:
                        print(f"[Memory] Dedup skipped ({similarity:.2f}): {fact[:60]}")
                        return None

        fact_id = f"fact_{int(time.time() * 1000)}_{owner[:8]}"

        facts_collection.add(
            documents=[fact],
            ids=[fact_id],
            metadatas=[{
                "owner":       owner,
                "category":    category,
                "created_by":  created_by,
                "session_id":  session_id,
                "timestamp":   _now_iso(),
            }]
        )

        # Store structured metadata in SQLite
        with _db_lock:
            conn = _get_db()
            conn.execute(
                """INSERT INTO fact_meta
                   (chroma_id, owner, category, secret_from, expires_at, created_by, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (fact_id, owner, category, secret_from, expires_at, created_by, _now_iso())
            )
            conn.commit()
            conn.close()

        print(f"[Memory] Stored [{owner}] ({category}): {fact[:80]}")
        return fact_id

    except Exception as e:
        print(f"[Memory] Fact save error: {e}")
        return None


# ─── Retrieve Facts (layer-aware, secret-aware) ───────────────────────────────

def retrieve_relevant_facts(
    query:    str,
    username: str,          # current user
    n:        int = 30,
) -> str:
    """
    Retrieve facts visible to `username`:
      - All shared facts (not secret_from this user)
      - All private facts owned by this user
    Returns formatted string for prompt injection.
    """
    _purge_expired_facts()

    try:
        total = facts_collection.count()
        if total == 0:
            return ""

        # Pull more than needed — we'll filter by owner/secret
        results = facts_collection.query(
            query_texts=[query],
            n_results=min(n * 3, total),
        )

        if not results["documents"] or not results["documents"][0]:
            return ""

        # Get SQLite metadata for secret_from
        with _db_lock:
            conn = _get_db()
            meta_rows = {
                row["chroma_id"]: row
                for row in conn.execute("SELECT * FROM fact_meta").fetchall()
            }
            conn.close()

        visible = []
        seen_ids = set()

        for doc, meta, cid in zip(
            results["documents"][0],
            results["metadatas"][0],
            results["ids"][0]
        ):
            if cid in seen_ids:
                continue
            seen_ids.add(cid)

            owner = meta.get("owner", "shared")
            sql   = meta_rows.get(cid)

            # Check secret_from — hide from target user
            if sql and sql["secret_from"] == username:
                continue

            # Layer 1: shared → visible to all
            if owner == "shared":
                visible.append(f"[shared] {doc}")

            # Layer 2: private → only visible to owner
            elif owner == username:
                visible.append(f"[private] {doc}")

            if len(visible) >= n:
                break

        return "\n".join(visible)

    except Exception as e:
        print(f"[Memory] Facts retrieve error: {e}")
        return ""


# ─── Cross-User Messages ──────────────────────────────────────────────────────

def store_cross_message(
    from_user:    str,
    to_user:      str,      # username or "all"
    content:      str,
    deliver_once: bool = True,
):
    """Store an async message from one user to another (or all users)."""
    with _db_lock:
        conn = _get_db()
        conn.execute(
            """INSERT INTO cross_messages
               (from_user, to_user, content, delivered, deliver_once, created_at)
               VALUES (?, ?, ?, 0, ?, ?)""",
            (from_user, to_user, content, int(deliver_once), _now_iso())
        )
        conn.commit()
        conn.close()
    print(f"[Memory] Cross-msg stored: {from_user} → {to_user}: {content[:60]}")


def get_pending_messages(username: str) -> list[dict]:
    """Get undelivered messages for this user (direct or broadcast)."""
    with _db_lock:
        conn = _get_db()
        rows = conn.execute(
            """SELECT * FROM cross_messages
               WHERE delivered = 0
               AND (to_user = ? OR to_user = 'all')
               AND from_user != ?
               ORDER BY created_at ASC""",
            (username, username)
        ).fetchall()
        conn.close()

    results = []
    for r in rows:
        d = dict(r)
        d["urgent"] = is_urgent_message(d.get("content", ""))
        results.append(d)

    # Sort urgent messages first
    results.sort(key=lambda x: (not x["urgent"], x["created_at"]))
    return results


def mark_messages_delivered(message_ids: list[int]):
    """Mark messages as delivered (and delete deliver_once ones)."""
    if not message_ids:
        return
    with _db_lock:
        conn = _get_db()
        placeholders = ",".join("?" * len(message_ids))
        # Delete deliver_once messages
        conn.execute(
            f"DELETE FROM cross_messages WHERE id IN ({placeholders}) AND deliver_once = 1",
            message_ids
        )
        # Mark the rest delivered
        conn.execute(
            f"UPDATE cross_messages SET delivered = 1 WHERE id IN ({placeholders})",
            message_ids
        )
        conn.commit()
        conn.close()


# ─── Shared Lists ─────────────────────────────────────────────────────────────

def list_add_item(list_name: str, item: str, added_by: str):
    with _db_lock:
        conn = _get_db()
        conn.execute(
            "INSERT INTO shared_lists (list_name, item, done, added_by, created_at) VALUES (?, ?, 0, ?, ?)",
            (list_name, item, added_by, _now_iso())
        )
        conn.commit()
        conn.close()


def list_get_items(list_name: str) -> list[dict]:
    with _db_lock:
        conn = _get_db()
        rows = conn.execute(
            "SELECT * FROM shared_lists WHERE list_name = ? AND done = 0 ORDER BY created_at",
            (list_name,)
        ).fetchall()
        conn.close()
    return [dict(r) for r in rows]


def list_mark_done(list_name: str, item_query: str):
    """Mark item matching query as done."""
    with _db_lock:
        conn = _get_db()
        conn.execute(
            "UPDATE shared_lists SET done = 1 WHERE list_name = ? AND item LIKE ?",
            (list_name, f"%{item_query}%")
        )
        conn.commit()
        conn.close()


def list_clear(list_name: str):
    with _db_lock:
        conn = _get_db()
        conn.execute("DELETE FROM shared_lists WHERE list_name = ?", (list_name,))
        conn.commit()
        conn.close()


# ─── Conversations (per-user) ─────────────────────────────────────────────────

def save_conversation(user_msg: str, aria_response: str, session_id: str = "default", username: str = "unknown"):
    try:
        doc_id   = f"conv_{int(time.time() * 1000)}_{session_id}"
        combined = f"User: {user_msg}\nARIA: {aria_response}"
        conv_collection.add(
            documents=[combined],
            ids=[doc_id],
            metadatas=[{
                "session_id":    session_id,
                "username":      username,
                "timestamp":     _now_iso(),
                "user_msg":      user_msg[:200],
                "aria_response": aria_response[:200],
            }]
        )
    except Exception as e:
        print(f"[Memory] Save conv error: {e}")


def retrieve_relevant_memory(query: str, username: str = "unknown", n_results: int = 3) -> str:
    """Retrieve conversations relevant to this query, scoped to this user."""
    try:
        total = conv_collection.count()
        if total == 0:
            return ""

        # Try user-scoped first
        try:
            results = conv_collection.query(
                query_texts=[query],
                n_results=min(n_results, total),
                where={"username": username},
            )
        except Exception:
            results = conv_collection.query(
                query_texts=[query],
                n_results=min(n_results, total),
            )

        if not results["documents"] or not results["documents"][0]:
            return ""

        memories = []
        for doc, meta in zip(results["documents"][0], results["metadatas"][0]):
            ts = meta.get("timestamp", "")[:10]
            memories.append(f"[{ts}] {doc}")
        return "\n---\n".join(memories)

    except Exception as e:
        print(f"[Memory] Retrieve conv error: {e}")
        return ""


# ─── Delete / Update Facts ────────────────────────────────────────────────────

def delete_fact_by_query(query: str, owner: str = None, threshold: float = 0.85) -> str:
    """Find closest matching fact and delete it. Optionally scoped to owner."""
    try:
        total = facts_collection.count()
        if total == 0:
            return "No facts stored."

        results = facts_collection.query(query_texts=[query], n_results=3)
        if not results["documents"] or not results["documents"][0]:
            return "No match found."

        # Find best match respecting owner scope
        for dist, doc, cid, meta in zip(
            results["distances"][0],
            results["documents"][0],
            results["ids"][0],
            results["metadatas"][0],
        ):
            similarity = 1 - dist
            if similarity < threshold:
                continue
            if owner and meta.get("owner") not in (owner, "shared"):
                continue

            facts_collection.delete(ids=[cid])
            with _db_lock:
                conn = _get_db()
                conn.execute("DELETE FROM fact_meta WHERE chroma_id = ?", (cid,))
                conn.commit()
                conn.close()
            print(f"[Memory] Deleted ({similarity:.2f}): {doc[:60]}")
            return doc

        return "No close match found."
    except Exception as e:
        print(f"[Memory] delete error: {e}")
        return f"Delete failed: {e}"


def update_fact_by_query(old_query: str, new_fact: str, owner: str = "shared") -> bool:
    deleted = delete_fact_by_query(old_query, owner=owner)
    print(f"[Memory] Update: '{deleted[:60]}' → '{new_fact[:60]}'")
    save_user_fact(new_fact, category="updated", owner=owner)
    return True


def get_all_facts(limit: int = 100) -> list[dict]:
    try:
        result = facts_collection.get(
            limit=limit,
            include=["documents", "metadatas"]
        )
        with _db_lock:
            conn = _get_db()
            meta_rows = {
                row["chroma_id"]: dict(row)
                for row in conn.execute("SELECT * FROM fact_meta").fetchall()
            }
            conn.close()
        return [
            {
                "id":   fid,
                "text": doc,
                "meta": {**meta, **meta_rows.get(fid, {})}
            }
            for fid, doc, meta in zip(
                result.get("ids", []),
                result.get("documents", []),
                result.get("metadatas", [])
            )
        ]
    except Exception as e:
        print(f"[Memory] get_all_facts error: {e}")
        return []


# ─── Compress Old Conversations ───────────────────────────────────────────────

def compress_old_conversations(keep_recent: int = 60) -> int:
    try:
        total = conv_collection.count()
        if total <= keep_recent:
            return 0

        all_data = conv_collection.get(include=["metadatas"])
        ids   = all_data.get("ids", [])
        metas = all_data.get("metadatas", [])

        combined = sorted(
            zip(ids, metas),
            key=lambda x: x[1].get("timestamp", "")
        )

        to_delete = [item[0] for item in combined[:total - keep_recent]]
        if to_delete:
            conv_collection.delete(ids=to_delete)
            print(f"[Memory] Compressed: removed {len(to_delete)} old conversations")
        return len(to_delete)
    except Exception as e:
        print(f"[Memory] compress error: {e}")
        return 0


# ─── Evolution Counter (persistent) ──────────────────────────────────────────

def get_and_increment_turn(username: str) -> int:
    """Persistent turn counter that survives server restarts."""
    with _db_lock:
        conn = _get_db()
        row = conn.execute(
            "SELECT turn_count FROM evolution_counters WHERE username = ?",
            (username,)
        ).fetchone()
        count = (row["turn_count"] + 1) if row else 1
        conn.execute(
            """INSERT INTO evolution_counters (username, turn_count, last_evolved)
               VALUES (?, ?, ?)
               ON CONFLICT(username) DO UPDATE SET
               turn_count = ?,
               last_evolved = ?""",
            (username, count, _now_iso(), count, _now_iso())
        )
        conn.commit()
        conn.close()
    return count


# ─── Timeline (ARIA grows with you) ──────────────────────────────────────────

def store_timeline_event(
    username:   str,
    event:      str,
    context:    str = None,
    importance: str = "normal",   # normal | milestone | core
):
    """
    Store a life event on ARIA's internal timeline.
    These never expire. They form the backbone of ARIA knowing your story.
    importance:
      normal    → day-to-day things worth remembering
      milestone → significant moments (graduation, first job, project launch)
      core      → identity-level facts (name, values, relationships)
    """
    with _db_lock:
        conn = _get_db()
        conn.execute(
            """INSERT INTO aria_timeline (username, event, context, importance, created_at)
               VALUES (?, ?, ?, ?, ?)""",
            (username, event, context, importance, _now_iso())
        )
        conn.commit()
        conn.close()
    print(f"[Timeline] [{importance}] {username}: {event[:80]}")


def get_timeline(username: str, limit: int = 30, importance: str = None) -> list[dict]:
    """
    Retrieve timeline events for a user.
    Optionally filter by importance level.
    """
    with _db_lock:
        conn = _get_db()
        if importance:
            rows = conn.execute(
                """SELECT * FROM aria_timeline
                   WHERE username = ? AND importance = ?
                   ORDER BY created_at DESC LIMIT ?""",
                (username, importance, limit)
            ).fetchall()
        else:
            rows = conn.execute(
                """SELECT * FROM aria_timeline
                   WHERE username = ?
                   ORDER BY created_at DESC LIMIT ?""",
                (username, limit)
            ).fetchall()
        conn.close()
    return [dict(r) for r in rows]


def get_life_summary(username: str) -> str:
    """
    Returns a formatted summary of everything ARIA knows about
    a user's journey — used for deep context injection.
    """
    milestones = get_timeline(username, limit=10, importance="milestone")
    core       = get_timeline(username, limit=20, importance="core")
    recent     = get_timeline(username, limit=10, importance="normal")

    parts = []
    if core:
        parts.append("CORE:\n" + "\n".join(f"  - {r['event']}" for r in core))
    if milestones:
        parts.append("MILESTONES:\n" + "\n".join(
            f"  - [{r['created_at'][:10]}] {r['event']}" for r in milestones
        ))
    if recent:
        parts.append("RECENT:\n" + "\n".join(
            f"  - [{r['created_at'][:10]}] {r['event']}" for r in recent
        ))

    return "\n\n".join(parts) if parts else ""

# ─── Stats ────────────────────────────────────────────────────────────────────

def get_memory_stats() -> dict:
    with _db_lock:
        conn = _get_db()
        pending      = conn.execute("SELECT COUNT(*) FROM cross_messages WHERE delivered = 0").fetchone()[0]
        facts_shared = conn.execute("SELECT COUNT(*) FROM fact_meta WHERE owner = 'shared'").fetchone()[0]
        timeline_ct  = conn.execute("SELECT COUNT(*) FROM aria_timeline").fetchone()[0]
        counters     = {
            row["username"]: row["turn_count"]
            for row in conn.execute("SELECT username, turn_count FROM evolution_counters").fetchall()
        }
        conn.close()
    return {
        "total_conversations": conv_collection.count(),
        "total_facts":         facts_collection.count(),
        "shared_facts":        facts_shared,
        "pending_messages":    pending,
        "timeline_events":     timeline_ct,
        "evolution_turns":     counters,
    }


def clear_memory():
    chroma_client.delete_collection("conversations")
    chroma_client.delete_collection("user_facts_v2")
    with _db_lock:
        conn = _get_db()
        conn.executescript("""
            DELETE FROM fact_meta;
            DELETE FROM cross_messages;
            DELETE FROM shared_lists;
        """)
        conn.commit()
        conn.close()
    print("[Memory] All memory cleared.")


_URGENT_PATTERN = re.compile(
    r"\b(urgent|asap|immediately|emergency|critical|right now|important|"
    r"as soon as|don't forget|must tell|need to know)\b",
    re.I
)

def is_urgent_message(content: str) -> bool:
    return bool(_URGENT_PATTERN.search(content))