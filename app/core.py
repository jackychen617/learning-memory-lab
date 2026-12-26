# -*- coding: utf-8 -*-
"""核心逻辑：记忆生命周期 + 任务状态机 + 信号统计。

不依赖任何第三方库；CLI（scripts/memory.py）与 Web 服务（app/server.py）共用本模块，
避免两套实现漂移。
"""

import hashlib
import json
import os
import re
import unicodedata
from collections import Counter
from datetime import datetime, timedelta, timezone

CST = timezone(timedelta(hours=8))
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

APPROVAL_TTL_HOURS = 24
MAX_BATCH = 5
INTERVALS = [1, 3, 7, 21, 60]
TYPES = ("concept", "misconception", "solution", "mapping")


class CoreError(Exception):
    """可预期的业务错误，服务端转成 400。"""


# ---------------------------------------------------------------- 基础

def base_dir():
    return os.environ.get("MEMORY_HOME") or os.path.join(ROOT, "memory")


def path_of(name):
    return os.path.join(base_dir(), name)


def now():
    return datetime.now(timezone.utc)


def iso(dt=None):
    return (dt or now()).astimezone(CST).isoformat(timespec="seconds")


def today():
    return now().astimezone(CST).date()


def norm(text):
    if not text:
        return ""
    text = unicodedata.normalize("NFKC", str(text))
    return re.sub(r"\s+", " ", text).strip()


def digest_of(rec):
    src = rec.get("source") or {}
    payload = "\n".join([
        norm(rec.get("subject", "")),
        norm(rec.get("claim", "")),
        "|".join([norm(src.get("doc", "")), norm(src.get("version", "")), norm(src.get("page", ""))]),
        norm(rec.get("scope", "")),
    ])
    return "sha256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


def read_jsonl(path):
    if not os.path.exists(path):
        return []
    out = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    return out


def write_jsonl(path, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    os.replace(tmp, path)


def read_json(path, default):
    if not os.path.exists(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return default


def write_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def log_event(kind, detail):
    os.makedirs(base_dir(), exist_ok=True)
    with open(path_of("events.jsonl"), "a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps({"ts": iso(), "event": kind, "detail": detail}, ensure_ascii=False) + "\n")


def next_id(rows, prefix, key):
    n = 0
    for r in rows:
        m = re.match(rf"{prefix}-(\d+)$", str(r.get(key, "")))
        if m:
            n = max(n, int(m.group(1)))
    return f"{prefix}-{n + 1:04d}"


# ---------------------------------------------------------------- 记忆

def validate(rec):
    errs = []
    t = rec.get("type")
    if t not in TYPES:
        errs.append(f"type 必须是 {' / '.join(TYPES)} 之一")
    if not norm(rec.get("subject", "")):
        errs.append("缺少 subject")
    claim = rec.get("claim", "")
    if not norm(claim):
        errs.append("缺少 claim")
    if len(claim) > 200:
        errs.append("claim 超过 200 字，记忆只存结论，不存原文摘抄")

    src = rec.get("source") or {}
    if not norm(src.get("doc", "")):
        errs.append("四问①未答：缺少来源 doc")
    if not norm(src.get("version", "")):
        errs.append("四问①未答：缺少来源 version")
    if not norm(rec.get("scope", "")):
        errs.append("四问②未答：缺少 scope（适用范围）")
    if not rec.get("review_after"):
        errs.append("四问③未答：缺少 review_after")
    else:
        try:
            datetime.fromisoformat(rec["review_after"])
        except (TypeError, ValueError):
            errs.append("review_after 必须是 ISO 日期")

    if t == "misconception" and "原来" not in claim:
        errs.append("misconception 的 claim 必须写成错因句式（含“我原来把 A 当成 B”）")

    blob = json.dumps(rec, ensure_ascii=False).lower()
    for bad in ("password", "api_key", "token:", "sk-"):
        if bad in blob:
            errs.append(f"命中黑名单关键词：{bad}")
    return errs


def propose(rec):
    errs = validate(rec)
    if errs:
        log_event("propose_refused", {"subject": rec.get("subject", ""), "errors": errs})
        raise CoreError("四问未过：" + "；".join(errs))

    rec = dict(rec)
    rec.setdefault("task_id", "")
    rec.setdefault("supersedes", None)
    rec.setdefault("interval_days", 1)
    rec.setdefault("use_count", 0)
    rec.setdefault("last_used_at", None)
    rec.setdefault("revoked_reason", None)
    rec["digest"] = digest_of(rec)

    mems = read_jsonl(path_of("semantic.jsonl"))
    same = [m for m in mems if m.get("status") == "active"
            and norm(m.get("subject")) == norm(rec["subject"])]
    if any(norm(m.get("claim")) == norm(rec["claim"]) for m in same):
        action, target = "NOOP", None
    elif same:
        action, target = "SUPERSEDE", same[0]["memory_id"]
    else:
        action, target = "ADD", None

    pend = read_jsonl(path_of("pending.jsonl"))
    apr = {
        "approval_id": next_id(pend, "apr", "approval_id"),
        "action": action,
        "target_id": target,
        "record": rec,
        "digest": rec["digest"],
        "created_at": iso(),
        "expires_at": iso(now() + timedelta(hours=APPROVAL_TTL_HOURS)),
        "status": "pending",
        "approver": None,
        "approved_at": None,
        "reason": "",
    }
    pend.append(apr)
    write_jsonl(path_of("pending.jsonl"), pend)
    log_event("propose", {"approval_id": apr["approval_id"], "action": action, "subject": rec["subject"]})
    return apr


def list_pending(include_closed=False):
    rows = read_jsonl(path_of("pending.jsonl"))
    if not include_closed:
        rows = [r for r in rows if r.get("status") == "pending"]
    return list(reversed(rows))


def approve(ids, approver="me", yes_supersede=False):
    if not ids:
        raise CoreError("未选择任何待批准单")
    if len(ids) > MAX_BATCH:
        raise CoreError(f"单次最多批准 {MAX_BATCH} 条，本次 {len(ids)} 条")

    pend = read_jsonl(path_of("pending.jsonl"))
    for pid in ids:
        row = next((p for p in pend if p["approval_id"] == pid), None)
        if not row:
            raise CoreError(f"找不到待批准单 {pid}")
        if row["status"] != "pending":
            raise CoreError(f"{pid} 状态为 {row['status']}，不能重复批准")
        if now() > datetime.fromisoformat(row["expires_at"]):
            row["status"] = "expired"
            write_jsonl(path_of("pending.jsonl"), pend)
            raise CoreError(f"{pid} 已过期，请重新提交")
        if row["action"] == "SUPERSEDE" and not yes_supersede:
            raise CoreError(f"{pid} 属于 SUPERSEDE，需单独确认后批准")
        row["status"] = "approved"
        row["approver"] = approver
        row["approved_at"] = iso()

    write_jsonl(path_of("pending.jsonl"), pend)
    log_event("approve", {"ids": ids, "approver": approver})
    return {"approved": len(ids)}


def reject(pid, reason=""):
    pend = read_jsonl(path_of("pending.jsonl"))
    row = next((p for p in pend if p["approval_id"] == pid), None)
    if not row:
        raise CoreError(f"找不到 {pid}")
    row["status"] = "rejected"
    row["reason"] = reason
    write_jsonl(path_of("pending.jsonl"), pend)
    log_event("reject", {"approval_id": pid, "reason": reason})
    return row


def commit():
    pend = read_jsonl(path_of("pending.jsonl"))
    mems = read_jsonl(path_of("semantic.jsonl"))
    applied, skipped = [], []

    for row in pend:
        if row["status"] != "approved":
            continue
        if now() > datetime.fromisoformat(row["expires_at"]):
            row["status"] = "expired"
            skipped.append({"id": row["approval_id"], "why": "批准已过期"})
            continue

        rec = row["record"]
        if digest_of(rec) != row["digest"]:
            row["status"] = "rejected"
            skipped.append({"id": row["approval_id"], "why": "digest 不匹配：批准后内容被改过"})
            continue

        if row["action"] == "NOOP":
            for m in mems:
                if (m.get("status") == "active"
                        and norm(m.get("subject")) == norm(rec["subject"])
                        and norm(m.get("claim")) == norm(rec["claim"])):
                    m["last_used_at"] = iso()
            row["status"] = "committed"
            applied.append({"id": row["approval_id"], "action": "NOOP"})
            continue

        if row["action"] == "SUPERSEDE":
            old = next((m for m in mems if m["memory_id"] == row["target_id"]), None)
            if not old or old.get("status") != "active":
                row["status"] = "rejected"
                skipped.append({"id": row["approval_id"], "why": "目标记录不存在或已非 active"})
                continue
            old["status"] = "superseded"
            rec["supersedes"] = old["memory_id"]

        rec["memory_id"] = next_id(mems, "mem", "memory_id")
        rec["written_at"] = iso()
        rec["status"] = "active"
        mems.append(rec)
        row["status"] = "committed"
        row["memory_id"] = rec["memory_id"]
        applied.append({"id": row["approval_id"], "action": row["action"], "memory_id": rec["memory_id"]})

    write_jsonl(path_of("semantic.jsonl"), mems)
    write_jsonl(path_of("pending.jsonl"), pend)
    log_event("commit", {"applied": applied, "skipped": skipped})
    return {"applied": applied, "skipped": skipped, "total": len(mems)}


def list_memories(status="active", q=""):
    rows = read_jsonl(path_of("semantic.jsonl"))
    if status and status != "all":
        rows = [r for r in rows if r.get("status") == status]
    if q:
        k = norm(q).lower()
        rows = [r for r in rows if k in (norm(r.get("subject")) + norm(r.get("claim")) + norm(r.get("scope"))).lower()]
    return list(reversed(rows))


def touch(memory_id):
    mems = read_jsonl(path_of("semantic.jsonl"))
    m = next((x for x in mems if x["memory_id"] == memory_id), None)
    if m:
        m["last_used_at"] = iso()
        m["use_count"] = m.get("use_count", 0) + 1
        write_jsonl(path_of("semantic.jsonl"), mems)
    return m


def review(memory_id, result):
    mems = read_jsonl(path_of("semantic.jsonl"))
    m = next((x for x in mems if x["memory_id"] == memory_id), None)
    if not m:
        raise CoreError(f"找不到 {memory_id}")

    iv = m.get("interval_days", 1)
    if result == "pass":
        nxt = next((x for x in INTERVALS if x > iv), INTERVALS[-1])
        m["interval_days"] = nxt
        m["use_count"] = m.get("use_count", 0) + 1
        m["review_after"] = (today() + timedelta(days=nxt)).isoformat()
    else:
        m["interval_days"] = 1
        m["review_after"] = (today() + timedelta(days=1)).isoformat()

    write_jsonl(path_of("semantic.jsonl"), mems)
    log_event("review", {"memory_id": memory_id, "result": result,
                         "interval": m["interval_days"], "subject": m.get("subject", "")})
    return m


def revoke(memory_id, reason):
    mems = read_jsonl(path_of("semantic.jsonl"))
    m = next((x for x in mems if x["memory_id"] == memory_id), None)
    if not m:
        raise CoreError(f"找不到 {memory_id}")
    m["status"] = "revoked"
    m["revoked_reason"] = reason
    write_jsonl(path_of("semantic.jsonl"), mems)
    log_event("revoke", {"memory_id": memory_id, "reason": reason})
    return m


def due():
    t = today()
    return [m for m in read_jsonl(path_of("semantic.jsonl"))
            if m.get("status") == "active" and m.get("review_after")
            and datetime.fromisoformat(m["review_after"]).date() <= t]


def stats():
    mems = read_jsonl(path_of("semantic.jsonl"))
    by = Counter(m.get("status", "?") for m in mems)
    return {
        "total": len(mems),
        "by_status": dict(by),
        "never_used": sum(1 for m in mems if m.get("status") == "active" and not m.get("last_used_at")),
        "pending": len(list_pending()),
        "due": len(due()),
        "path": base_dir(),
    }


# ---------------------------------------------------------------- 信号

def log_signal(kind, skill="", check="", subject="", note=""):
    if kind not in ("skill_miss", "skill_false_alarm", "other"):
        raise CoreError("kind 只能是 skill_miss / skill_false_alarm / other")
    log_event("signal", {"kind": kind, "skill": skill, "check": check, "subject": subject, "note": note})
    return {"ok": True}


def evolve(days=90, threshold=3):
    ev = read_jsonl(path_of("events.jsonl"))
    cutoff = now() - timedelta(days=days)
    evs = []
    for e in ev:
        try:
            if datetime.fromisoformat(e["ts"]) >= cutoff:
                evs.append(e)
        except (KeyError, ValueError):
            continue

    miss, miss_when = Counter(), {}
    alarm, alarm_when = Counter(), {}
    learn, learn_when = Counter(), {}
    flow, refused = Counter(), Counter()

    for e in evs:
        d = e.get("detail") or {}
        k = e.get("event")
        if k == "signal" and d.get("kind") == "skill_miss":
            key = (d.get("skill", "?"), d.get("check", "?"), d.get("subject", ""))
            miss[key] += 1
            miss_when.setdefault(key, []).append(e["ts"][:10])
        elif k == "signal" and d.get("kind") == "skill_false_alarm":
            key = (d.get("skill", "?"), d.get("check", "?"), d.get("subject", ""))
            alarm[key] += 1
            alarm_when.setdefault(key, []).append(e["ts"][:10])
        elif k == "review" and d.get("result") == "fail":
            key = d.get("subject") or d.get("memory_id", "?")
            learn[key] += 1
            learn_when.setdefault(key, []).append(e["ts"][:10])
        elif k == "commit":
            for s in (d.get("skipped") or []):
                flow[str(s.get("why", s))[:40]] += 1
        elif k == "propose_refused":
            for err in (d.get("errors") or []):
                refused[str(err)[:40]] += 1

    return {
        "window_days": days,
        "threshold": threshold,
        "events": len(evs),
        "skill_defects": [
            {"skill": k[0], "check": k[1], "subject": k[2], "count": n,
             "dates": miss_when[k][-5:]}
            for k, n in sorted(miss.items(), key=lambda x: -x[1]) if n >= threshold
        ],
        "learning_gaps": [
            {"subject": k, "count": n, "dates": learn_when[k][-5:]}
            for k, n in sorted(learn.items(), key=lambda x: -x[1]) if n >= threshold
        ],
        "false_alarms": [
            {"skill": k[0], "check": k[1], "subject": k[2], "count": n}
            for k, n in sorted(alarm.items(), key=lambda x: -x[1])
        ],
        "flow_issues": [{"why": k, "count": n} for k, n in flow.most_common()],
        "refusals": [{"why": k, "count": n} for k, n in refused.most_common()],
    }


# ---------------------------------------------------------------- 任务状态机

STATES = {
    "S0": {"label": "待澄清", "hint": "目标不可检查 / 前置未知 / 资料版本不明"},
    "S1": {"label": "已就绪", "hint": "目标可检查、检查项≥2、前置与资料已确认"},
    "S2": {"label": "学习中", "hint": "调 deep-research 产出知识块"},
    "S3": {"label": "待验收", "hint": "产物 + 来源 + 复算 + 边界已提交"},
    "S4": {"label": "待批准", "hint": "事实层与推导层通过，等记忆/定稿批准"},
    "S5": {"label": "已通过", "hint": "本人完成迁移检验并签署"},
    "S6": {"label": "已沉淀", "hint": "记忆已写入，复习计划已生成"},
    "S7": {"label": "复习到期", "hint": "出变式题，不出原题"},
    "S8": {"label": "阻塞", "hint": "前置缺失 / 资料冲突 / 两轮无进展"},
    "S9": {"label": "终止", "hint": "仅人可终止"},
}

ALLOWED = {
    "S0": ["S1", "S9"], "S1": ["S2", "S9"], "S2": ["S3", "S8"],
    "S3": ["S4", "S2"], "S4": ["S5", "S2"], "S5": ["S6"], "S6": ["S7"],
    "S7": ["S2", "S6"], "S8": ["S1", "S9"], "S9": [],
}

FORBIDDEN = {
    ("S2", "S5"): "跳过验收 = 自证学会",
    ("S3", "S6"): "跳过批准 = 未核验内容进长期记忆",
    ("S4", "S6"): "批准未签署就写入",
    ("S7", "S6"): "复习没做就续期",
    ("S8", "S2"): "阻塞未记录解除依据",
}


def list_tasks():
    return list(reversed(read_json(path_of("tasks.json"), [])))


def create_task(goal, checks=None, inputs=None, prerequisites=None, task_id=""):
    tasks = read_json(path_of("tasks.json"), [])
    checks = [c for c in (checks or []) if norm(c)]
    if not norm(goal):
        raise CoreError("目标不能为空")
    if len(checks) < 2:
        raise CoreError("至少写 2 条可判断真假的检查项，否则目标还不够具体（停在 S0）")

    task = {
        "task_id": task_id or next_id(tasks, "T", "task_id"),
        "revision": 1,
        "state": "S1",
        "goal": goal.strip(),
        "checks": checks,
        "inputs": [i for i in (inputs or []) if norm(i)],
        "prerequisites": prerequisites or {},
        "evidence": {"source": [], "recompute": [], "boundary": ""},
        "approval": None,
        "memory_ids": [],
        "human_signed": False,
        "created_at": iso(),
        "updated_at": iso(),
        "history": [{"from": None, "to": "S1", "at": iso(), "reason": "创建并满足 S1 守卫"}],
    }
    tasks.append(task)
    write_json(path_of("tasks.json"), tasks)
    log_event("task_create", {"task_id": task["task_id"], "goal": task["goal"]})
    return task


def transition(task_id, to, reason="", human_signed=False):
    tasks = read_json(path_of("tasks.json"), [])
    t = next((x for x in tasks if x["task_id"] == task_id), None)
    if not t:
        raise CoreError(f"找不到任务 {task_id}")

    cur = t["state"]
    if (cur, to) in FORBIDDEN:
        raise CoreError(f"禁止跳转 {cur}→{to}：{FORBIDDEN[(cur, to)]}")
    if to not in ALLOWED.get(cur, []):
        raise CoreError(f"不允许 {cur}→{to}，可选：{'、'.join(ALLOWED.get(cur, [])) or '无（终态）'}")

    if to == "S2":
        if len(t.get("checks", [])) < 2:
            raise CoreError("S1→S2 守卫未过：检查项少于 2 条")
        if cur == "S7":
            t["revision"] = t.get("revision", 1) + 1
    if to == "S5":
        if not human_signed:
            raise CoreError("S5 必须由本人签署（human_signed=true），模型不能代签")
        t["human_signed"] = True
        t["approval"] = {"by": "human", "at": iso()}
    if to == "S6" and not t.get("approval"):
        raise CoreError("S6 守卫未过：缺少批准记录")

    t["history"].append({"from": cur, "to": to, "at": iso(), "reason": reason})
    t["state"] = to
    t["updated_at"] = iso()
    write_json(path_of("tasks.json"), tasks)
    log_event("task_transition", {"task_id": task_id, "from": cur, "to": to, "reason": reason})
    return t
