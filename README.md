# Learning Memory Lab · 学习记忆机制实验

从本地学习智能体原型中提取的轻量核心，演示如何让学习记忆先核验、后写入，如何管理复习与显式的任务状态。纯 Python 标准库，无 API Key、无网络依赖、无真实用户记忆。

## Quick start / 快速开始

Python 3.10+。在新 checkout 中执行，示例为完全虚构的教学数据。默认在项目下新建被 Git 忽略的 memory/ 目录，也可以用 MEMORY_HOME 环境变量指定独立存储目录。

    python scripts/memory.py init
    python scripts/memory.py propose --json examples/candidate.json
    python scripts/memory.py list
    python scripts/memory.py approve apr-0001 --approver demo
    python scripts/memory.py commit
    python scripts/memory.py list
    python scripts/memory.py due
    python scripts/memory.py review mem-0001 pass
    python scripts/memory.py stats

首次运行时分别得到 apr-0001 与 mem-0001；如果已有数据请用实际输出的 ID。未经批准的候选不会出现在 active 列表。相同主题的不同结论需要显式 supersede 确认，旧版本保留。review: pass 延长复习间隔，fail 重置为一天；revoke: 停用已失效记忆。evolve 汇总重复失败与质量信号，不会自动改动技能。

## Structure / 架构

    app/core.py       Memory lifecycle, task state machine and event aggregation
    scripts/memory.py Command-line interface
    examples/         Synthetic fixture
    tests/            Isolated automated tests

Memory candidate → pending approval → approve → commit → active → review/supersede/revoke. Approval expires in 24 hours. A SHA-256 fingerprint covers normalized subject, claim, selected source fields and scope. Tasks use declared S0–S9 transitions, reject specified invalid jumps, and require an explicit caller-supplied human_signed flag for S5.

This is an educational, local single-user prototype, not a secure identity or authorization system. The caller can edit files and assert a flag; the fingerprint is not a digital signature and does not cover every record field. JSON/JSONL are unencrypted; individual replacements are atomic but multi-file transactions and concurrent writers are not supported. Use synthetic examples only. No full chatbot, automatic model inference, or protected source materials are included. The original bridge, course files, browser interface and user memory database are deliberately absent.

## Test

    python -m unittest discover -s tests -v

Tests use a temporary memory directory and do not touch a user's data. This standalone extraction includes a malformed review-date check and a same-claim/different-subject NOOP correction.

## License

This repository does not assign an open-source license. The author can choose one later.
