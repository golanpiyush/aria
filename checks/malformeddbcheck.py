from memory.memory import facts_collection, _db_lock, _get_db

# Fix malformed owner tags in ChromaDB metadata
results = facts_collection.get(include=["metadatas"], limit=500)
ids   = results.get("ids", [])
metas = results.get("metadatas", [])

to_fix = []
for fid, meta in zip(ids, metas):
    owner = meta.get("owner", "")
    if owner.startswith("<") or owner.endswith(">"):
        clean = owner.strip("<>")
        to_fix.append((fid, {**meta, "owner": clean}))

if to_fix:
    for fid, new_meta in to_fix:
        facts_collection.update(ids=[fid], metadatas=[new_meta])
    print(f"Fixed {len(to_fix)} malformed owner tags")
    
    # Fix SQLite too
    with _db_lock:
        conn = _get_db()
        conn.execute("UPDATE fact_meta SET owner = TRIM(owner, '<>') WHERE owner LIKE '<%>'")
        conn.commit()
        conn.close()
    print("SQLite fixed too")
else:
    print("No malformed owners found")