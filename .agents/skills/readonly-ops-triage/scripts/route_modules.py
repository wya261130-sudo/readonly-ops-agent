#!/usr/bin/env python3
"""纯代码模块标签反向路由脚本（零外部依赖，IDF 加权 + 同义词归一化）。"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path


def normalize(text: str) -> str:
    return (text or "").strip().lower().replace("_", "-").replace(" ", "")


def route_modules(catalog_path: Path, query: str, top_k: int = 5) -> list[dict]:
    data = json.loads(catalog_path.read_text(encoding="utf-8"))
    modules = data.get("modules", data) if isinstance(data, dict) else []
    if isinstance(modules, dict):
        items = [{"name": k, **(v if isinstance(v, dict) else {})} for k, v in modules.items()]
    else:
        items = list(modules)

    q_norm = normalize(query)
    if not q_norm or not items:
        return []

    # 统计每个标签的文档频率用于 IDF 加权
    tag_df: dict[str, int] = {}
    for mod in items:
        seen = set()
        for tag in mod.get("tags", []) or []:
            t = normalize(str(tag))
            if t and t not in seen:
                seen.add(t)
                tag_df[t] = tag_df.get(t, 0) + 1

    total_docs = max(1, len(items))
    scored: list[dict] = []
    for mod in items:
        name = str(mod.get("name") or "")
        score = 0.0
        matched_tags: list[str] = []

        if name and normalize(name) in q_norm:
            score += 5.0
            matched_tags.append(f"模块名:{name}")

        for tag in mod.get("tags", []) or []:
            t_raw = str(tag)
            t_norm = normalize(t_raw)
            if t_norm and t_norm in q_norm:
                idf = math.log((total_docs + 1) / (tag_df.get(t_norm, 1) + 1)) + 1.0
                score += idf * (1.0 + min(len(t_norm), 10) * 0.1)
                matched_tags.append(t_raw)

        if score > 0:
            scored.append({
                "module": name,
                "score": round(score, 2),
                "matched_tags": matched_tags,
                "log_paths": mod.get("log_paths", []),
                "description": mod.get("description", ""),
            })

    scored.sort(key=lambda x: x["score"], reverse=True)
    return scored[:top_k]


def main() -> None:
    parser = argparse.ArgumentParser(description="纯代码模块标签反向路由")
    parser.add_argument("--catalog", required=True, help="module_catalog.json 路径")
    parser.add_argument("--query", required=True, help="用户现象描述")
    parser.add_argument("--top-k", type=int, default=5)
    args = parser.parse_args()

    hits = route_modules(Path(args.catalog), args.query, top_k=args.top_k)
    print(json.dumps({"query": args.query, "matches": hits}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
