"""Run the fixed improver with its development tasks and inherited evidence."""

import json


def run_m(task, base):
    instruction = base.read("instruction.md")
    rows = "\n".join(
        f"| `{t['id']}` | {t.get('tier', '') or '-'} | {t['metric']} | "
        f"TC {t['parent_scores'].get('TC')} · MF {t['parent_scores'].get('MF')} · "
        f"AR {t['parent_scores'].get('AR')} · VQ {t['parent_scores'].get('VQ')} |"
        for t in task["tasks"]
    )
    starting_points = task.get("starting_points") or []
    sp_block = "Available starting points (`lineage/starting_points.json`, JSON):\n" + json.dumps(
        starting_points, ensure_ascii=False, indent=1
    )
    plan = task.get("round_plan") or {
        "op": "mutate",
        "primary": "n00",
        "secondary": None,
        "target_dim": None,
    }
    plan_block = "Round plan (`round_plan`, JSON):\n" + json.dumps(
        plan, ensure_ascii=False, indent=1
    )

    message = [
        f"Round {task['round']}. Operation: `{plan.get('op', 'mutate')}` (primary `{plan.get('primary')}`"
        + (
            f", secondary `{plan.get('secondary')}` leading on `{plan.get('target_dim')}`"
            if plan.get("op") == "merge"
            else ""
        )
        + ").\n\n"
        + plan_block,
    ]
    if task.get("dag_summary_path"):
        message.append(f"Evolution DAG overview (read-only): `{task['dag_summary_path']}`.")
    if task.get("merge_inputs"):
        mi = task["merge_inputs"]
        message.append(
            f"Merge round read-only inputs: `{mi['brief']}` (read first), `{mi['diff']}`, and `{mi['secondary_dir']}`. "
            "Aim to integrate the secondary parent's complementary capability with `parent/` (modularly or via task-conditional routing in `policy.py`)."
        )
    if task.get("salvage_path"):
        message.append(
            f"An earlier interrupted attempt of this round left verified artifacts under `{task['salvage_path']}` (read-only). "
            "Read them before repeating work."
        )
    message += [
        "Development tasks of this round (the only ones you may use in experiments):\n\n"
        "| task | tier | metric | parent scores |\n|---|---|---|---|\n" + rows,
        sp_block,
        "Limits of this round (JSON):\n" + json.dumps(task["limits"], ensure_ascii=False, indent=1),
        (
            "Earlier rounds: see lineage/ (read-only), including selection summaries, DAG summary, and diffs."
            if task["earlier_rounds"]
            else "This is the first round; earlier round records in lineage/ are empty."
        ),
        "Start with digest/digest.md"
        + (" and merge_brief.md" if task.get("merge_inputs") else "")
        + ". When you are done, write handover.md, submit if you have a candidate, and finish.",
    ]
    return base.run_agent(instruction=instruction, message=message, name="m")
