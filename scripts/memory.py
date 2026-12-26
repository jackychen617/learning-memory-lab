#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""命令行入口（与 Web 服务共用 app/core.py 的逻辑）。

    python scripts/memory.py init
    python scripts/memory.py propose --json candidate.json
    python scripts/memory.py approve apr-0001
    python scripts/memory.py commit
    python scripts/memory.py list / search / due / stats / evolve
    python scripts/memory.py review mem-0001 pass|fail
    python scripts/memory.py revoke mem-0001 --reason "教材改版"
    python scripts/memory.py log --kind skill_miss --skill quality-check --check C3
"""

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app"))
import core  # noqa: E402

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")


def cmd_init(_a):
    os.makedirs(core.base_dir(), exist_ok=True)
    os.makedirs(os.path.join(core.base_dir(), "episodic"), exist_ok=True)
    for name in ("semantic.jsonl", "pending.jsonl"):
        p = core.path_of(name)
        if not os.path.exists(p):
            open(p, "w", encoding="utf-8").close()
    if not os.path.exists(core.path_of("events.jsonl")):
        core.log_event("init", {"path": core.base_dir()})
    print(f"[初始化完成] {core.base_dir()}")


def cmd_propose(a):
    raw = sys.stdin.read() if a.json == "-" else open(a.json, "r", encoding="utf-8").read()
    try:
        rec = json.loads(raw)
    except json.JSONDecodeError as e:
        print(f"[错误] JSON 不合法：{e}")
        sys.exit(1)
    try:
        apr = core.propose(rec)
    except core.CoreError as e:
        print(f"[拒绝] {e}")
        sys.exit(1)
    print(f"[待批准] {apr['approval_id']}  action={apr['action']}  digest={apr['digest'][:19]}…")
    print(f"         有效期至 {apr['expires_at']}")


def cmd_approve(a):
    try:
        core.approve(a.ids, a.approver, a.yes_supersede)
    except core.CoreError as e:
        print(f"[拒绝] {e}")
        sys.exit(1)
    print(f"[已批准] {len(a.ids)} 条，approver={a.approver}，24 小时内 commit 有效")


def cmd_commit(_a):
    r = core.commit()
    for x in r["applied"]:
        print(f"[写入] {x.get('memory_id', x['id'])}  {x['action']}")
    for x in r["skipped"]:
        print(f"[跳过] {x['id']}: {x['why']}")
    print(f"[完成] 写入 {len(r['applied'])} 条，当前库内 {r['total']} 条")


def cmd_list(a):
    rows = core.list_memories(a.status)
    if not rows:
        return print("（空）")
    for m in rows:
        print(f"{m['memory_id']:10} {m.get('status', ''):11} {m.get('type', ''):13} "
              f"{m.get('review_after', ''):11} {m.get('claim', '')[:44]}")


def cmd_search(a):
    rows = core.list_memories("active", a.keyword)[:5]
    if not rows:
        return print("（无命中）")
    for m in rows:
        core.touch(m["memory_id"])
        print(f"{m['memory_id']} [{m['type']}] {m['claim']}")
        print(f"   来源：{m['source'].get('doc')} {m['source'].get('version')} {m['source'].get('page')}")
        print(f"   边界：{m.get('scope')}")


def cmd_due(_a):
    rows = core.due()
    if not rows:
        return print("（今日无到期项）")
    print(f"到期 {len(rows)} 条（出变式题，不出原题）：")
    for m in rows:
        print(f"  {m['memory_id']}  间隔{m.get('interval_days', 1)}天  {m['claim']}")


def cmd_review(a):
    try:
        m = core.review(a.memory_id, a.result)
    except core.CoreError as e:
        print(f"[拒绝] {e}")
        sys.exit(1)
    print(f"[{'通过' if a.result == 'pass' else '未通过'}] {m['memory_id']} "
          f"间隔 {m['interval_days']} 天，下次 {m['review_after']}")


def cmd_revoke(a):
    try:
        core.revoke(a.memory_id, a.reason)
    except core.CoreError as e:
        print(f"[拒绝] {e}")
        sys.exit(1)
    print(f"[已撤销] {a.memory_id}（记录保留，可追溯）")


def cmd_log(a):
    core.log_signal(a.kind, a.skill or "", a.check or "", a.subject or "", a.note or "")
    print(f"[已记录] {a.kind}")


def cmd_evolve(a):
    d = core.evolve(a.days, a.threshold)
    print("=" * 62)
    print(f"技能与学习信号报告（最近 {d['window_days']} 天，共 {d['events']} 条事件）")
    print("=" * 62)
    print("【一】技能缺陷候选")
    for x in d["skill_defects"]:
        print(f"  - {x['skill']} / {x['check']}  {x['subject']}  {x['count']} 次")
    if not d["skill_defects"]:
        print("  （无。样本不足阈值时不要改技能）")
    print("【二】学习薄弱点（改复习，不改技能）")
    for x in d["learning_gaps"]:
        print(f"  - {x['subject']}  未过 {x['count']} 次")
    if not d["learning_gaps"]:
        print("  （无）")
    print("【三】技能误报")
    for x in d["false_alarms"]:
        print(f"  - {x['skill']} / {x['check']}  {x['count']} 次")
    if not d["false_alarms"]:
        print("  （无）")
    print("【四】流程异常")
    for x in d["flow_issues"] + d["refusals"]:
        print(f"  - {x['why']}  ×{x['count']}")
    print("本报告只读。")


def cmd_stats(_a):
    s = core.stats()
    print(f"库路径：{s['path']}")
    print(f"总记录：{s['total']}  " + "  ".join(f"{k}={v}" for k, v in sorted(s["by_status"].items())))
    print(f"待批准：{s['pending']}  今日到期：{s['due']}  从未检索：{s['never_used']}")


def main():
    ap = argparse.ArgumentParser(description="长期记忆库 CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init").set_defaults(fn=cmd_init)

    p = sub.add_parser("propose"); p.add_argument("--json", required=True); p.set_defaults(fn=cmd_propose)

    p = sub.add_parser("approve")
    p.add_argument("ids", nargs="+")
    p.add_argument("--approver", default=os.environ.get("USERNAME", "me"))
    p.add_argument("--yes-supersede", action="store_true")
    p.set_defaults(fn=cmd_approve)

    sub.add_parser("commit").set_defaults(fn=cmd_commit)

    p = sub.add_parser("list")
    p.add_argument("--status", default="active", choices=["active", "all", "superseded", "revoked"])
    p.set_defaults(fn=cmd_list)

    p = sub.add_parser("search"); p.add_argument("keyword"); p.set_defaults(fn=cmd_search)
    sub.add_parser("due").set_defaults(fn=cmd_due)

    p = sub.add_parser("review")
    p.add_argument("memory_id"); p.add_argument("result", choices=["pass", "fail"])
    p.set_defaults(fn=cmd_review)

    p = sub.add_parser("revoke")
    p.add_argument("memory_id"); p.add_argument("--reason", required=True)
    p.set_defaults(fn=cmd_revoke)

    p = sub.add_parser("log")
    p.add_argument("--kind", required=True, choices=["skill_miss", "skill_false_alarm", "other"])
    p.add_argument("--skill"); p.add_argument("--check"); p.add_argument("--subject"); p.add_argument("--note")
    p.set_defaults(fn=cmd_log)

    p = sub.add_parser("evolve")
    p.add_argument("--days", type=int, default=90); p.add_argument("--threshold", type=int, default=3)
    p.set_defaults(fn=cmd_evolve)

    sub.add_parser("stats").set_defaults(fn=cmd_stats)

    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
