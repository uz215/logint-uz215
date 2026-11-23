import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))

from logknow.core.graph_store import GraphStore

gs = GraphStore()
geo_keys = list(gs.data["geo"].keys())
print(f"geo 总条数：{len(geo_keys)}")
for k in geo_keys:
    print("-", k)
