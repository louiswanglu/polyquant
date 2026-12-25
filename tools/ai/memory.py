"""只读检查研究记录；不读取运行数据，不判定验收或交易权限。"""

import argparse
import hashlib
import json
import re
import sys
from datetime import datetime
from pathlib import Path


DESIGN = "schema id owner hypothesis falsifier baseline variant ledger".split()
BASE = "version source protocol population roster fees depth risk start_utc end_utc holdout metric stop".split()
STEPS = ["proposed", "frozen", "running", "measured", "reviewed"]


def digest(record):
    data = {key: record[key] for key in DESIGN}
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def require(ok, message):
    if not ok:
        raise ValueError(message)


def text(value):
    return isinstance(value, str) and value.strip().casefold() not in (
        "", "unknown", "tbd", "todo", "n/a", "未知", "待定", "待填", "-"
    )


def fields(obj, keys, label):
    require(isinstance(obj, dict) and obj.keys() == set(keys), f"{label} 字段不符：应为 {keys}")


def utc(value):
    require(text(value), "缺少 UTC 时间")
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")


def validate(r, name):
    fields(r, DESIGN + ["history", "freeze", "evidence", "review", "reason"], "实验")
    require(type(r["schema"]) is int and r["schema"] == 1, "不支持的 schema")
    require(r["id"] == name and re.fullmatch(r"[a-z0-9][a-z0-9-]*", name), "ID 与文件名不符或非法")
    for key in ("owner", "hypothesis", "falsifier", "variant", "ledger"):
        require(text(r[key]), f"缺少 {key}")

    history = r["history"]
    require(isinstance(history, list) and history, "缺少 history")
    cancelled = history[-1] == "cancelled"
    steps = history[:-1] if cancelled else history
    require(steps and steps == STEPS[:len(steps)], "非法状态迁移")
    if cancelled:
        require("reviewed" not in steps and text(r["reason"]), "取消需在复核前并填写原因")
    else:
        require(r["reason"] is None, "非取消记录不得填写取消原因")

    base = r["baseline"]
    fields(base, BASE, "baseline")
    for key, value in base.items():
        if value is None and "frozen" not in steps and key != "version":
            continue
        require(text(value), f"缺少 baseline.{key}")
    start, end = base["start_utc"], base["end_utc"]
    if start is not None or end is not None:
        require(utc(start) < utc(end), "UTC 窗口无效")
    if "frozen" in steps:
        require(r["freeze"] == digest(r), "冻结设计已变更，另开实验")
    else:
        require(r["freeze"] is None, "提案不得标记冻结")

    evidence = r["evidence"]
    if "measured" in steps:
        fields(evidence, ["ref", "cutoff_utc", "freeze", "summary", "limitations"], "evidence")
        require(all(text(v) for v in evidence.values()), "缺少脱敏证据或局限")
        require(evidence["freeze"] == r["freeze"] and evidence["cutoff_utc"] == end,
                "证据与冻结设计或截止时刻不符")
    else:
        require(evidence is None, "未测量不得填写证据")

    review = r["review"]
    if "reviewed" in steps:
        fields(review, ["reviewer", "evidence_ref", "recheck_ref", "verdict", "rationale"], "review")
        require(all(text(v) for v in review.values()), "缺少独立复核信息")
        require(review["reviewer"].strip().casefold() != r["owner"].strip().casefold(), "不得自审")
        require(review["evidence_ref"] == evidence["ref"] and
                review["recheck_ref"].strip() != evidence["ref"].strip(), "复核须关联原证据与独立复算")
        require(review["verdict"] in ("supported", "refuted", "inconclusive"), "非法研究结论")
    else:
        require(review is None, "未复核不得填写结论")


def unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), "重复 JSON 键")
    return obj


def load(root):
    records, ledgers, errors = {}, set(), []
    paths = sorted((root / "docs/experiments").glob("*.json"))
    if not paths:
        errors.append("没有实验记录")
    for path in paths:
        try:
            require(path.resolve() == root.resolve() / path.relative_to(root), "不读取链接")
            r = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)
            validate(r, path.stem)
            ledger = r["ledger"].strip().casefold()
            require(ledger not in ledgers, "账本标识重复")
            ledgers.add(ledger)
            records[path.stem] = r
        except (ValueError, OSError, RecursionError) as err:
            errors.append(f"{path.name}: {err}")
    return records, errors


def check(root: Path) -> list[str]:
    return load(root)[1]


def repeats(records, key):
    """相同设计仅供复用核查；独立复现可有不同负责人和账本。"""
    fields = ("hypothesis", "falsifier", "baseline", "variant")
    return [name for name, row in records.items() if name != key
            and all(row[k] == records[key][k] for k in fields)]


def search(root, records, terms):
    """关键词在同一份记录内全部命中。只输出定位和短摘要，不推断结论。"""
    words = " ".join(terms).casefold().split()
    require(words, "请给出关键词")
    groups = [(w,) if w != "费用" else ("费用", "含费", "费率", "手续费") for w in words]

    def score(text):
        folded = text.casefold()
        return sum(any(term in folded for term in group) for group in groups)

    hits = []
    for name in sorted(records, key=lambda k: (k not in words, k)):
        row = records[name]
        fields = [v for v in row.values() if isinstance(v, str)]
        fields.append(row["history"][-1])
        for section in ("baseline", "evidence", "review"):
            fields.extend(v for v in (row[section] or {}).values() if isinstance(v, str))
        if score("\n".join(fields)) == len(groups):
            state = row["history"][-1]
            if row["review"]:
                state += ":" + row["review"]["verdict"]
            title = " ".join(row["hypothesis"].split())[:90]
            hits.append(f"docs/experiments/{name}.json [{state}] {title}")
    for pattern in ("lessons/*.md", "decisions/*.md", "handoffs/*.md", "sports-*.md"):
        for path in sorted((root / "docs").glob(pattern)):
            require(path.resolve() == root.resolve() / path.relative_to(root), "不读取链接")
            text = path.read_text(encoding="utf-8")
            if score(text) != len(groups):
                continue
            lines = text.splitlines()
            i = max(range(len(lines)), key=lambda n: score(lines[n]))
            hits.append(f"{path.relative_to(root)}:{i+1} {lines[i].strip()[:90]}")
    return hits[:5]


def compare(a, b):
    errors = []
    if any(r["history"][-1] != "reviewed" for r in (a, b)):
        errors.append("两组均须完成独立复核")
    elif a["evidence"]["ref"].strip() == b["evidence"]["ref"].strip():
        errors.append("两组不能复用同一证据编号")
    if a["variant"].strip() == b["variant"].strip() or a["ledger"] == b["ledger"]:
        errors.append("须使用不同变体及隔离账本")
    for key in BASE:
        if a["baseline"][key] != b["baseline"][key]:
            errors.append(f"基线不同：{key}")
    for key in ("hypothesis", "falsifier"):
        if a[key] != b[key]:
            errors.append(f"设计不同：{key}")
    return errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action")
    sub.add_parser("check", help="检查全部实验（默认）")
    sub.add_parser("search", help="查实验和研究文档，最多五条").add_argument("terms", nargs="+")
    sub.add_parser("digest", help="计算设计摘要，不写入").add_argument("id")
    sub.add_parser("compare", help="检查两组研究口径").add_argument("ids", nargs=2)
    args = parser.parse_args()
    records, errors = load(Path.cwd())
    message = f"{len(records)} 份实验记录格式一致，不代表验收"
    if not errors:
        try:
            if args.action == "digest":
                message = digest(records[args.id])
                same = repeats(records, args.id)
                if same:
                    print("同设计记录，请先核查复用或复现目的：" + ", ".join(same[:5]), file=sys.stderr)
            elif args.action == "search":
                hits = search(Path.cwd(), records, args.terms)
                message = "\n".join(hits) or "未命中；换同义词核对，不能据此认定未研究。"
            elif args.action == "compare":
                errors = compare(*(records[key] for key in args.ids))
                message = "记录口径可比，不代表样本独立或收益可合并"
        except KeyError:
            errors.append("实验 ID 不存在")
        except (ValueError, OSError) as exc:
            errors.append(str(exc))
    print("\n".join(errors) if errors else message)
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
