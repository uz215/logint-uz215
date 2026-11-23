import sqlite3
conn = sqlite3.connect(r"F:\360\src\data\kb\kb.db")
cur = conn.cursor()
rows = cur.execute("PRAGMA table_info(chunk)").fetchall()
for row in rows:
    print(row)
conn.close()
