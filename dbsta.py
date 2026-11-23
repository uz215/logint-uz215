# dbsta.py
import sqlite3
import os

DB_PATH = r"F:\360\src\data\kb\kb.db"

def main():
    if not os.path.exists(DB_PATH):
        print("kb.db 不存在")
        return
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()

    kind_list = ["country", "basin", "sag", "oilfield", "well", "formation", "interp_method"]
    labels = {
        "country": "国家数量",
        "basin": "盆地数量",
        "sag": "凹陷数量",
        "oilfield": "油田数量",
        "well": "井数量",
        "formation": "地层数量",
        "interp_method": "解释方法数量"
    }
    stat = {v: 0 for v in labels.values()}

    cur.execute("""
        SELECT kind, COUNT(DISTINCT canonical)
        FROM entity
        WHERE kind IN ({})
        GROUP BY kind
    """.format(','.join(['?'] * len(kind_list))), kind_list)

    for kind, cnt in cur.fetchall():
        stat[labels[kind]] = cnt

    cur.execute("SELECT COUNT(*) FROM doc")
    stat["原始文档(doc)"] = cur.fetchone()[0]
    cur.execute("SELECT COUNT(*) FROM chunk")
    stat["文本切片(chunk)"] = cur.fetchone()[0]
    cur.execute("SELECT COUNT(*) FROM fact")
    stat["事实记录(fact)"] = cur.fetchone()[0]
    cur.execute("SELECT COUNT(*) FROM entity")
    stat["全部实体总数"] = cur.fetchone()[0]

    conn.close()
    print("==== logknow 知识库统计 ====")
    for k, v in stat.items():
        print(f"{k}：{v}")

if __name__ == "__main__":
    main()