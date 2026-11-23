import sqlite3
import os

DB_PATH = r"F:\360\src\data\kb\kb.db"

def main():
    if not os.path.exists(DB_PATH):
        print("kb.db 不存在：", DB_PATH)
        return

    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()

    type_map = {
        "country": "国家数量",
        "basin": "盆地数量",
        "sag": "凹陷数量",
        "oilfield": "油田数量",
        "well": "井数量"
    }

    cur.execute("""
        SELECT type, COUNT(DISTINCT name)
        FROM entity
        WHERE type IN ('country','basin','sag','oilfield','well')
        GROUP BY type
    """)
    rows = cur.fetchall()

    res = {v: 0 for v in type_map.values()}
    for typ, cnt in rows:
        if typ in type_map:
            res[type_map[typ]] = cnt

    cur.execute("SELECT COUNT(*) FROM fact")
    fact_cnt = cur.fetchone()[0]
    res["结构化知识条数"] = fact_cnt

    cur.execute("SELECT COUNT(*) FROM chunk")
    chunk_cnt = cur.fetchone()[0]
    res["原始文本片段(chunk)"] = chunk_cnt

    conn.close()

    print("==== logknow 知识库统计 ====")
    for k, v in res.items():
        print(f"{k}：{v}")

if __name__ == "__main__":
    main()
