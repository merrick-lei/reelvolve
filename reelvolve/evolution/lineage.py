"""Schedule mutations and merges on the capability frontier graph."""

from __future__ import annotations

import copy
import json
import os
import time
from collections import deque
from decimal import Decimal
from pathlib import Path

from ..evaluation.config import METRICS
from .selection import (
    DECISIONS,
    frontier_dim_floor_limits,
    frontier_min_gains,
    validate_coarse_summary,
)
from .selection import (
    parameters as selection_parameters,
)

SCHEMA = "lineage/1"
NODE_STATUSES = ("incumbent", "frontier", "consumed", "retired", "archived", "refuted")
EDGE_TYPES = ("mutate", "merge", "refute")


def _atomic_write(path: Path, obj: dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2, default=str)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(path)


def infer_change_tags(changes: dict[str, str] | None) -> list[str]:
    """Deterministic coarse structural tags describing which parts of F a candidate touched."""
    if not changes:
        return []
    tags: set[str] = set()
    for rel in changes:
        low = str(rel).lower()
        if low.startswith("f_code/lib/"):
            if any(
                tok in low
                for tok in ("figure", "ik", "rig", "skeleton", "kinemat", "body", "human")
            ):
                tags.add("kinematics_lib")
            elif any(
                tok in low
                for tok in ("look", "material", "render", "light", "shader", "proxy", "style")
            ):
                tags.add("scene_render")
            elif any(tok in low for tok in ("cam", "shot", "framing")):
                tags.add("camera_lib")
            else:
                tags.add("code_lib")
        elif low == "f_code/policy.py":
            tags.add("policy_routing")
        elif low == "f_code/instruction.md":
            tags.add("code_prompt")
        elif low.startswith("f_code/tools/"):
            tags.add("code_tools")
        elif low == "f_video/policy.py":
            tags.add("video_policy")
        elif low == "f_video/instruction.md":
            tags.add("video_prompt")
        elif "tests/" in low:
            tags.add("f_tests")
        elif low.startswith("f_code/"):
            tags.add("f_code_other")
        elif low.startswith("f_video/"):
            tags.add("f_video_other")
    return sorted(tags)


def compute_cluster_diagnostics(
    scores_by_task: dict[str, dict],
    tasks: list[str],
    strata: dict[str, str] | None = None,
    params: dict | None = None,
) -> dict:
    """Offline read-only breakdown by task clusters (for observer & analysis; NEVER exposed to M)."""
    from .selection import compute_node_coords

    strata = strata or {}
    groups: dict[str, list[str]] = {"spatial": [], "general": []}
    for t in tasks:
        st = str(strata.get(t, "")).lower()
        if st in ("spatial", "spatial_ab", "spatial_hard") or "spatial" in st:
            groups["spatial"].append(t)
        elif st:
            groups["general"].append(t)
    out = {}
    for name, tids in groups.items():
        if not tids:
            continue
        coords = compute_node_coords(scores_by_task, tids, params)
        out[name] = {
            "n_tasks": coords["n_tasks"],
            "D": coords["D"],
            "scores": coords["scores"],
        }
    return out


SCORE_EPS = Decimal("1e-12")


def _node_score_dec(node: dict, dim: str) -> Decimal | None:
    exact = node.get("scores_exact") or {}
    if exact.get(dim) is not None:
        return Decimal(str(exact[dim]))
    scores = node.get("scores") or {}
    if scores.get(dim) is not None:
        return Decimal(str(scores[dim]))
    return None


def _node_tc_items_dec(node: dict) -> Decimal | None:
    exact = node.get("tc_submetrics_exact") or {}
    if exact.get("TC_items") is not None:
        return Decimal(str(exact["TC_items"]))
    sub = node.get("tc_submetrics") or {}
    if sub.get("TC_items") is not None:
        return Decimal(str(sub["TC_items"]))
    return None


def _node_d_dec(node: dict) -> Decimal | None:
    if node.get("D_exact") is not None:
        return Decimal(str(node["D_exact"]))
    if node.get("D") is not None:
        return Decimal(str(node["D"]))
    return None


def passes_frontier_guards_coords(node: dict, v_main: dict, params: dict | None = None) -> bool:
    """Check vital guards + asymmetric frontier dim floors (TC -0.045, MF/AR/VQ -0.080) against v_main."""
    p = selection_parameters(params)
    n_guards = node.get("guards") or {}
    m_guards = v_main.get("guards") or {}
    if any(_node_score_dec(node, d) is None or _node_score_dec(v_main, d) is None for d in METRICS):
        return False
    undel_inc = Decimal(str(n_guards.get("undelivered", 0))) - Decimal(
        str(m_guards.get("undelivered", 0))
    )
    crit_inc = Decimal(str(n_guards.get("critical_unusable", 0))) - Decimal(
        str(m_guards.get("critical_unusable", 0))
    )
    if undel_inc > Decimal(p["undelivered_tolerance"]) or crit_inc > Decimal(
        p["critical_unusable_tolerance"]
    ):
        return False
    if n_guards.get("ref_fail") is not None and m_guards.get("ref_fail") is not None:
        ref_fail_inc = Decimal(str(n_guards["ref_fail"])) - Decimal(str(m_guards["ref_fail"]))
        if ref_fail_inc > Decimal(p["ref_fail_tolerance"]):
            return False
    else:
        ref_drop = Decimal(str(m_guards.get("Ref_Pass", 0))) - Decimal(
            str(n_guards.get("Ref_Pass", 0))
        )
        if ref_drop > Decimal(p["ref_fail_tolerance"]):
            return False
    f_limits = frontier_dim_floor_limits(p)
    for d in METRICS:
        if _node_score_dec(node, d) < _node_score_dec(v_main, d) - f_limits[d] - SCORE_EPS:
            return False
    n_tci, m_tci = _node_tc_items_dec(node), _node_tc_items_dec(v_main)
    return not (
        n_tci is not None
        and m_tci is not None
        and n_tci < m_tci - Decimal(p["frontier_tc_items_drop_tolerance"]) - SCORE_EPS
    )


def passes_common_guards_coords(node: dict, v_main: dict, params: dict | None = None) -> bool:
    """Check common admission guards between stored node coordinates and v_main (for reconcile_frontiers)."""
    p = selection_parameters(params)
    n_guards = node.get("guards") or {}
    m_guards = v_main.get("guards") or {}
    if any(_node_score_dec(node, d) is None or _node_score_dec(v_main, d) is None for d in METRICS):
        return False
    undel_inc = Decimal(str(n_guards.get("undelivered", 0))) - Decimal(
        str(m_guards.get("undelivered", 0))
    )
    crit_inc = Decimal(str(n_guards.get("critical_unusable", 0))) - Decimal(
        str(m_guards.get("critical_unusable", 0))
    )
    if undel_inc > Decimal(p["undelivered_tolerance"]) or crit_inc > Decimal(
        p["critical_unusable_tolerance"]
    ):
        return False

    if n_guards.get("ref_fail") is not None and m_guards.get("ref_fail") is not None:
        ref_fail_inc = Decimal(str(n_guards["ref_fail"])) - Decimal(str(m_guards["ref_fail"]))
        if ref_fail_inc > Decimal(p["ref_fail_tolerance"]):
            return False
    else:
        ref_drop = Decimal(str(m_guards.get("Ref_Pass", 0))) - Decimal(
            str(n_guards.get("Ref_Pass", 0))
        )
        if ref_drop > Decimal(p["ref_fail_tolerance"]):
            return False
    dim_drop_tol = Decimal(p["dim_drop_tolerance"])
    for d in METRICS:
        if _node_score_dec(node, d) < _node_score_dec(v_main, d) - dim_drop_tol - SCORE_EPS:
            return False
    n_tci, m_tci = _node_tc_items_dec(node), _node_tc_items_dec(v_main)
    return not (
        n_tci is not None
        and m_tci is not None
        and n_tci < m_tci - Decimal(p["tc_items_drop_tolerance"]) - SCORE_EPS
    )


def _fmt_coarse_cell(cell: dict | None) -> str:
    if not isinstance(cell, dict):
        return "within noise (0.0 SE)"
    lbl = str(cell.get("label", "within_noise")).replace("_", " ")
    se = float(cell.get("se_units", 0.0))
    sign = "+" if se > 0 else ""
    return f"{lbl} ({sign}{se:.1f} SE)"


class CapabilityFrontierDAG:
    """In-memory handle backed by `dag.json` with exact scheduling and maintenance invariants."""

    def __init__(self, data: dict):
        self.data = data

    @classmethod
    def create_initial(
        cls,
        *,
        f_sha256: str,
        f_path: str,
        frozen_f_path: str | None = None,
        coords: dict,
        runs: int = 2,
        selection_run_id: str = "sel-n00-2run",
        aggregates: dict | None = None,
        cluster_diagnostics: dict | None = None,
    ) -> CapabilityFrontierDAG:
        n00 = {
            "id": "n00",
            "round": 0,
            "generation": 0,
            "op": "init",
            "parent_ids": [],
            "primary_parent": None,
            "secondary_parent": None,
            "base_ref": "init",
            "f_sha256": f_sha256,
            "f_path": str(f_path),
            "frozen_f_path": str(frozen_f_path or f_path),
            "diff_path": None,
            "changes": {},
            "change_tags": [],
            "runs": int(runs),
            "D": coords["D"],
            "D_exact": coords.get("D_exact"),
            "scores": dict(coords["scores"]),
            "scores_exact": dict(coords["scores_exact"])
            if isinstance(coords.get("scores_exact"), dict)
            else None,
            "tc_submetrics": dict(coords["tc_submetrics"])
            if isinstance(coords.get("tc_submetrics"), dict)
            else None,
            "tc_submetrics_exact": dict(coords["tc_submetrics_exact"])
            if isinstance(coords.get("tc_submetrics_exact"), dict)
            else None,
            "guards": dict(coords["guards"]),
            "n_tasks": int(coords["n_tasks"]),
            "aggregates": copy.deepcopy(aggregates),
            "cluster_diagnostics": copy.deepcopy(cluster_diagnostics or {}),
            "selection_run_id": selection_run_id,
            "status": "incumbent",
            "admitted_dims": [],
            "active_frontier_dims": [],
            "failed_rule": None,
            "failed_dims": {},
            "coarse_summary": None,
            "created_at": time.time(),
        }
        return cls(
            {
                "schema": SCHEMA,
                "incumbent_id": "n00",
                "frontiers": {d: None for d in METRICS},  # Rule 1: initially empty (held by v_main)
                "merged_nodes": [],
                "last_round_op": None,
                "nodes": {"n00": n00},
                "edges": [],
                "round_history": [],
                "interrupted_attempts": [],
            }
        )

    @classmethod
    def load(cls, path: Path) -> CapabilityFrontierDAG:
        return cls(json.loads(Path(path).read_text(encoding="utf-8")))

    def save(self, path: Path) -> None:
        _atomic_write(Path(path), self.data)

    @property
    def nodes(self) -> dict[str, dict]:
        return self.data["nodes"]

    @property
    def edges(self) -> list[dict]:
        return self.data["edges"]

    @property
    def frontiers(self) -> dict[str, str | None]:
        return self.data["frontiers"]

    @property
    def incumbent_id(self) -> str:
        return self.data["incumbent_id"]

    @property
    def incumbent(self) -> dict:
        return self.nodes[self.incumbent_id]

    @property
    def merged_nodes(self) -> set[str]:
        return set(self.data.get("merged_nodes") or [])

    @property
    def last_round_op(self) -> str | None:
        return self.data.get("last_round_op")

    def next_node_id(self) -> str:
        idx = len(self.nodes)
        while f"n{idx:02d}" in self.nodes:
            idx += 1
        return f"n{idx:02d}"

    def ancestors(self, node_id: str) -> set[str]:
        """All strict ancestors of `node_id` via primary and secondary parents."""
        seen: set[str] = set()
        queue = deque(self.nodes[node_id].get("parent_ids") or [])
        while queue:
            cur = queue.popleft()
            if cur in seen or cur == node_id or cur not in self.nodes:
                continue
            seen.add(cur)
            for p in self.nodes[cur].get("parent_ids") or []:
                if p not in seen:
                    queue.append(p)
        return seen

    def frontier_bars(self) -> dict[str, str | float | None]:
        """Current single-dimension admission bars (empty slot -> None so decide() uses exact same-task v_main[d])."""
        out: dict[str, str | float | None] = {}
        for d in METRICS:
            nid = self.frontiers.get(d)
            if nid is not None and nid in self.nodes:
                node = self.nodes[nid]
                exact = node.get("scores_exact") or {}
                out[d] = exact[d] if exact.get(d) is not None else node["scores"][d]
            else:
                out[d] = None
        return out

    def eligible_frontiers(self) -> list[tuple[str, dict]]:
        """Rule 1-4 invariant: non-empty, not incumbent, strictly leads v_main[dim], not consumed, not v_main ancestor."""
        v_main = self.incumbent
        anc = self.ancestors(v_main["id"])
        consumed = self.merged_nodes
        out: list[tuple[str, dict]] = []
        for dim in METRICS:
            nid = self.frontiers.get(dim)
            if nid is None or nid not in self.nodes:
                continue
            node = self.nodes[nid]
            if node["id"] == v_main["id"]:
                continue
            if node["id"] in consumed or node["id"] in anc:
                continue
            n_val = _node_score_dec(node, dim)
            m_val = _node_score_dec(v_main, dim)
            if n_val is not None and m_val is not None and n_val > m_val + SCORE_EPS:
                out.append((dim, node))
        return out

    def _refresh_active_frontier_dims(self) -> None:
        slots_by_node: dict[str, list[str]] = {}
        for d in METRICS:
            nid = self.frontiers.get(d)
            if nid is not None:
                slots_by_node.setdefault(nid, []).append(d)
        for nid, node in self.nodes.items():
            node["active_frontier_dims"] = slots_by_node.get(nid, [])

    def reconcile_frontiers(self, params: dict | None = None) -> list[dict]:
        """Rule 2: called ONCE on promote_main to retire stale/incompatible/ancestor frontier holders."""
        p = selection_parameters(params)
        tradeoff_floor = Decimal(p["frontier_tradeoff_floor"])
        min_gains = frontier_min_gains(p)
        v_main = self.incumbent
        anc = self.ancestors(v_main["id"])
        retired_events: list[dict] = []

        for dim in METRICS:
            nid = self.frontiers.get(dim)
            if nid is None or nid not in self.nodes:
                continue
            node = self.nodes[nid]
            reasons = []
            if node["id"] == v_main["id"]:
                reasons.append("is_incumbent")
            if node["id"] in anc:
                reasons.append("is_main_ancestor")
            n_val = _node_score_dec(node, dim)
            m_val = _node_score_dec(v_main, dim)
            req = min_gains[dim]
            still_leads = (
                n_val is not None
                and m_val is not None
                and ((n_val >= m_val + req - SCORE_EPS) if req > 0 else (n_val > m_val + SCORE_EPS))
            )
            if not still_leads:
                reasons.append("no_longer_leads_dim")
            if not passes_frontier_guards_coords(node, v_main, p):
                reasons.append("fails_frontier_guards_vs_new_main")
            n_d = _node_d_dec(node)
            m_d = _node_d_dec(v_main)
            if n_d is None or m_d is None or n_d < m_d - tradeoff_floor - SCORE_EPS:
                reasons.append("fails_tradeoff_floor_vs_new_main")
            if reasons:
                self.frontiers[dim] = None
                retired_events.append({"dim": dim, "node_id": nid, "reasons": reasons})

        self._refresh_active_frontier_dims()
        for ev in retired_events:
            node = self.nodes[ev["node_id"]]
            if (
                node["id"] != v_main["id"]
                and not node["active_frontier_dims"]
                and node["status"] not in ("consumed", "archived", "refuted")
            ):
                node["status"] = "retired"
        return retired_events

    def consume_secondary(self, plan: dict) -> str | None:
        """Rule 3: at the end of a Merge round (before selection admission), mark secondary consumed and free its slots."""
        if not isinstance(plan, dict) or plan.get("op") != "merge":
            return None
        sec = plan.get("secondary")
        if not sec or sec not in self.nodes:
            return None
        if sec not in self.data["merged_nodes"]:
            self.data["merged_nodes"].append(sec)
        for dim in METRICS:
            if self.frontiers.get(dim) == sec:
                self.frontiers[dim] = None
        self.nodes[sec]["status"] = "consumed"
        self._refresh_active_frontier_dims()
        return sec

    def stagnant_mutates(self, node_id: str) -> int:
        """Count consecutive recent mutate rounds on `node_id` that produced neither promote_main nor admit_frontier."""
        count = 0
        for row in reversed(self.data.get("round_history") or []):
            dec = row.get("decision")
            if dec in ("promote_main", "admit_frontier"):
                break
            if row.get("op") == "mutate":
                if row.get("primary") != node_id:
                    break
                count += 1
        return count

    def mutate_count(self, node_id: str) -> int:
        return sum(
            1
            for row in (self.data.get("round_history") or [])
            if row.get("op") == "mutate" and row.get("primary") == node_id
        )

    def best_dim(self, node_id: str) -> str | None:
        v_main = self.incumbent
        node = self.nodes[node_id]
        if not node.get("scores") or not v_main.get("scores"):
            return None
        return max(
            METRICS,
            key=lambda d: (Decimal(str(node["scores"][d])) - Decimal(str(v_main["scores"][d])), d),
        )

    def schedule_round(self) -> dict:
        """Deterministic lightweight outer graph scheduler ."""
        v_main = self.incumbent
        active = self.eligible_frontiers()
        stagnant = self.stagnant_mutates(v_main["id"])

        if active and self.last_round_op != "merge":
            dim, v_spec = max(
                active,
                key=lambda x: (
                    Decimal(str(x[1]["scores"][x[0]])) - Decimal(str(v_main["scores"][x[0]])),
                    x[0],
                ),
            )
            return {
                "op": "merge",
                "primary": v_main["id"],
                "secondary": v_spec["id"],
                "target_dim": dim,
                "stagnant_rounds_on_main": stagnant,
            }

        if stagnant >= 2 and active:
            alts = list({node["id"]: node for _, node in active}.values())
            pick = min(alts, key=lambda n: (self.mutate_count(n["id"]), n["id"]))
            return {
                "op": "mutate",
                "primary": pick["id"],
                "secondary": None,
                "target_dim": self.best_dim(pick["id"]),
                "stagnant_rounds_on_main": stagnant,
            }

        return {
            "op": "mutate",
            "primary": v_main["id"],
            "secondary": None,
            "target_dim": None,
            "stagnant_rounds_on_main": stagnant,
        }

    def admit_candidate(
        self,
        *,
        round_no: int,
        plan: dict,
        selection_decision: dict,
        f_sha256: str,
        f_path: str,
        frozen_f_path: str,
        diff_path: str | None,
        changes: dict[str, str],
        base_ref: str,
        coarse_summary: dict,
        selection_run_id: str,
        generation: int | None = None,
        aggregates: dict | None = None,
        cluster_diagnostics: dict | None = None,
        params: dict | None = None,
    ) -> dict:
        """Record an evaluated candidate node & edge and update incumbent / frontier slots."""
        dec = selection_decision.get("decision")
        if dec not in DECISIONS:
            raise ValueError(
                f"admit_candidate requires finalized decision in {DECISIONS}, got {dec!r}"
            )

        for existing in self.data.get("round_history") or []:
            if int(existing["round"]) == int(round_no) and existing.get("node_id"):
                return self.nodes[existing["node_id"]]

        nid = self.next_node_id()
        primary_id = plan["primary"]
        secondary_id = plan.get("secondary") if plan.get("op") == "merge" else None
        parent_ids = [primary_id] + ([secondary_id] if secondary_id else [])

        if isinstance(base_ref, str) and base_ref in self.nodes and base_ref not in parent_ids:
            parent_ids.append(base_ref)
        coords = selection_decision["candidate_coords"]
        admitted_dims = list(selection_decision.get("admitted_dims") or [])
        failed_rule = selection_decision.get("failed_rule")
        failed_dims = dict(selection_decision.get("failed_dims") or {})

        node = {
            "id": nid,
            "round": int(round_no),
            "generation": generation,
            "op": plan["op"],
            "parent_ids": parent_ids,
            "primary_parent": primary_id,
            "secondary_parent": secondary_id,
            "base_ref": base_ref,
            "f_sha256": f_sha256,
            "f_path": str(f_path),
            "frozen_f_path": str(frozen_f_path),
            "diff_path": str(diff_path) if diff_path else None,
            "changes": dict(changes or {}),
            "change_tags": infer_change_tags(changes),
            "runs": 1,
            "D": coords["D"],
            "D_exact": coords.get("D_exact"),
            "scores": dict(coords["scores"]),
            "scores_exact": dict(coords["scores_exact"])
            if isinstance(coords.get("scores_exact"), dict)
            else None,
            "tc_submetrics": dict(coords["tc_submetrics"])
            if isinstance(coords.get("tc_submetrics"), dict)
            else None,
            "tc_submetrics_exact": dict(coords["tc_submetrics_exact"])
            if isinstance(coords.get("tc_submetrics_exact"), dict)
            else None,
            "guards": dict(coords["guards"]),
            "n_tasks": int(coords["n_tasks"]),
            "aggregates": copy.deepcopy(aggregates),
            "cluster_diagnostics": copy.deepcopy(cluster_diagnostics or {}),
            "selection_run_id": selection_run_id,
            "status": "archived",
            "admitted_dims": admitted_dims,
            "active_frontier_dims": [],
            "failed_rule": failed_rule,
            "failed_dims": failed_dims,
            "coarse_summary": copy.deepcopy(coarse_summary),
            "created_at": time.time(),
        }
        self.nodes[nid] = node

        reconciled_retired: list[dict] = []
        if dec == "promote_main":
            old_main_id = self.incumbent_id
            if old_main_id in self.nodes and self.nodes[old_main_id]["status"] == "incumbent":
                self.nodes[old_main_id]["status"] = "retired"
            node["status"] = "incumbent"
            self.data["incumbent_id"] = nid
            reconciled_retired = self.reconcile_frontiers(params)
        elif dec == "admit_frontier":
            displaced: set[str] = set()
            for d in admitted_dims:
                prev = self.frontiers.get(d)
                if prev is not None and prev != nid:
                    displaced.add(prev)
                self.frontiers[d] = nid
            node["status"] = "frontier"
            self._refresh_active_frontier_dims()
            for prev in displaced:
                pnode = self.nodes.get(prev)
                if (
                    pnode
                    and pnode["id"] != self.incumbent_id
                    and not pnode["active_frontier_dims"]
                    and pnode["status"] not in ("consumed", "archived", "refuted")
                ):
                    pnode["status"] = "retired"
        else:
            node["status"] = "archived"

        edge_type = (
            "refute" if dec == "archive" else ("merge" if plan["op"] == "merge" else "mutate")
        )
        self.edges.append(
            {
                "id": f"e{len(self.edges) + 1:02d}",
                "round": int(round_no),
                "type": edge_type,
                "attempted_op": plan["op"],
                "sources": parent_ids,
                "primary": primary_id,
                "secondary": secondary_id,
                "target": nid,
                "target_dim": plan.get("target_dim"),
                "decision": dec,
                "admitted_dims": admitted_dims,
                "failed_rule": failed_rule,
                "changed_files": sorted(changes or {}),
            }
        )

        self.data["last_round_op"] = plan["op"]
        self.data["round_history"].append(
            {
                "round": int(round_no),
                "op": plan["op"],
                "primary": primary_id,
                "secondary": secondary_id,
                "target_dim": plan.get("target_dim"),
                "decision": dec,
                "node_id": nid,
                "admitted_dims": admitted_dims,
                "failed_rule": failed_rule,
                "failed_dims": failed_dims,
                "reconciled_retired": reconciled_retired,
            }
        )
        return node

    def record_refute(
        self,
        *,
        round_no: int,
        plan: dict,
        draft_info: dict | None = None,
        base_ref: str = "parent",
        changes: dict[str, str] | None = None,
        diff_path: str | None = None,
        handover_excerpt: str = "",
        reason: str = "no_candidate",
    ) -> dict:
        """Record an unsubmitted round (`no_candidate`) as a Refute edge & optional draft node in the DAG."""
        for existing in self.data.get("round_history") or []:
            if int(existing["round"]) == int(round_no) and existing.get("node_id"):
                return self.nodes[existing["node_id"]]

        nid = self.next_node_id()
        primary_id = plan["primary"]
        secondary_id = plan.get("secondary") if plan.get("op") == "merge" else None
        parent_ids = [primary_id] + ([secondary_id] if secondary_id else [])
        if isinstance(base_ref, str) and base_ref in self.nodes and base_ref not in parent_ids:
            parent_ids.append(base_ref)
        node = {
            "id": nid,
            "round": int(round_no),
            "generation": None,
            "op": plan["op"],
            "parent_ids": parent_ids,
            "primary_parent": primary_id,
            "secondary_parent": secondary_id,
            "base_ref": base_ref,
            "f_sha256": (draft_info or {}).get("sha256"),
            "f_path": (draft_info or {}).get("path"),
            "frozen_f_path": (draft_info or {}).get("path"),
            "draft_ref": (draft_info or {}).get("ref"),
            "diff_path": str(diff_path) if diff_path else None,
            "changes": dict(changes or {}),
            "change_tags": infer_change_tags(changes),
            "runs": 0,
            "D": None,
            "scores": None,
            "guards": None,
            "n_tasks": 0,
            "aggregates": None,
            "cluster_diagnostics": {},
            "selection_run_id": None,
            "status": "refuted",
            "admitted_dims": [],
            "active_frontier_dims": [],
            "failed_rule": reason,
            "failed_dims": {},
            "coarse_summary": None,
            "handover_excerpt": (handover_excerpt or "")[:600],
            "created_at": time.time(),
        }
        self.nodes[nid] = node
        self.edges.append(
            {
                "id": f"e{len(self.edges) + 1:02d}",
                "round": int(round_no),
                "type": "refute",
                "attempted_op": plan["op"],
                "sources": parent_ids,
                "primary": primary_id,
                "secondary": secondary_id,
                "target": nid,
                "target_dim": plan.get("target_dim"),
                "decision": "no_candidate",
                "admitted_dims": [],
                "failed_rule": reason,
                "changed_files": sorted(changes or {}),
            }
        )
        self.data["last_round_op"] = plan["op"]
        self.data["round_history"].append(
            {
                "round": int(round_no),
                "op": plan["op"],
                "primary": primary_id,
                "secondary": secondary_id,
                "target_dim": plan.get("target_dim"),
                "decision": "no_candidate",
                "node_id": nid,
                "admitted_dims": [],
                "failed_rule": reason,
                "failed_dims": {},
                "reconciled_retired": [],
            }
        )
        return node

    def record_interrupted_attempt(
        self,
        *,
        round_no: int,
        plan: dict,
        reasons: list[str],
        salvage_summary: dict | None = None,
    ) -> dict:
        """Record a read-only interrupted attempt entry (F-2) without altering active frontier slots."""
        entry = {
            "round": int(round_no),
            "op": plan.get("op"),
            "primary": plan.get("primary"),
            "secondary": plan.get("secondary"),
            "status": "interrupted",
            "reasons": list(reasons or []),
            "salvaged": copy.deepcopy(salvage_summary or {}),
            "at": time.time(),
        }
        self.data.setdefault("interrupted_attempts", []).append(entry)
        return entry

    def active_node_starting_points(self) -> list[dict]:
        """Return DAG nodes (`nNN`) available for `start_from(ref)` (all nodes with valid frozen code)."""
        points = []
        for nid in sorted(self.nodes):
            node = self.nodes[nid]
            sha = node.get("f_sha256")
            fpath = node.get("frozen_f_path") or node.get("f_path")
            if not sha or not fpath:
                continue
            points.append(
                {
                    "ref": nid,
                    "sha256": sha,
                    "round": node.get("round"),
                    "status": node.get("status"),
                    "active_frontier_dims": list(node.get("active_frontier_dims") or []),
                    "primary_parent": node.get("primary_parent"),
                    "secondary_parent": node.get("secondary_parent"),
                    "change_tags": list(node.get("change_tags") or []),
                    "_path": fpath,
                }
            )
        return points

    def render_dag_summary_md(self, *, forbidden_ids=()) -> str:
        """Render read-only `lineage/dag_summary.md` for M. Strictly coarse status only."""
        v_main = self.incumbent
        eligible_map = {dim: node["id"] for dim, node in self.eligible_frontiers()}
        lines = [
            "# Capability-Frontier Evolution DAG Summary",
            "",
            "Coarse topology overview only (no raw selection means, per-task scores, or selection task IDs).",
            "",
            "## Current Global Leader (`v_main`)",
            (
                f"- Node: `{v_main['id']}` (round {v_main['round']}, generation g{v_main.get('generation', 0)}, "
                f"sha `{str(v_main.get('f_sha256', ''))[:12]}`, baseline runs={v_main.get('runs', 1)})"
            ),
            f"- Change tags: {', '.join(v_main.get('change_tags') or []) or 'baseline F0'}",
            f"- Consecutive stagnant `mutate` rounds on `v_main`: {self.stagnant_mutates(v_main['id'])}",
            "",
            "## Single-Dimension Frontier Slots (`frontier[TC/MF/AR/VQ]`)",
            "",
            "| Dimension | Current Holder | Status | Eligible for Merge | Change Tags | Coarse Profile (vs v_main at admission) |",
            "|---|---|---|---|---|---|",
        ]
        for dim in METRICS:
            nid = self.frontiers.get(dim)
            if nid is None or nid not in self.nodes:
                lines.append(
                    f"| {dim} | `{v_main['id']}` (empty slot, held by `v_main`) | incumbent | no | — | baseline bar |"
                )
            else:
                node = self.nodes[nid]
                elig = "yes" if eligible_map.get(dim) == nid else "no"
                tags = ", ".join(node.get("change_tags") or []) or "—"
                cs = node.get("coarse_summary") or {}
                d_txt = _fmt_coarse_cell(cs.get("composite_D")) if cs else "—"
                m_txt = _fmt_coarse_cell((cs.get("per_metric") or {}).get(dim)) if cs else "—"
                lines.append(
                    f"| {dim} | `{nid}` (r{node['round']:02d}) | {node['status']} | {elig} | {tags} | "
                    f"D: {d_txt}; {dim}: {m_txt} |"
                )

        lines += [
            "",
            "## Nodes & Edges",
            "",
            "| Node | Round | Op | Parents | Status | Tags | Outcome / Rule |",
            "|---|---|---|---|---|---|---|",
        ]
        for nid in sorted(self.nodes):
            n = self.nodes[nid]
            parents = " + ".join(n.get("parent_ids") or []) or "—"
            tags = ", ".join(n.get("change_tags") or []) or "—"
            extra = ""
            if n["status"] == "frontier":
                extra = f"frontier[{','.join(n.get('active_frontier_dims') or [])}]"
            elif n["status"] == "consumed":
                extra = "merged once (slot vacated)"
            elif n["status"] == "retired":
                extra = "overtaken by newer v_main (not refuted)"
            elif n.get("failed_rule"):
                extra = f"rule: {n['failed_rule']}"
            elif n["status"] == "incumbent":
                extra = "global leader"
            lines.append(
                f"| `{nid}` | r{n['round']:02d} | {n.get('op', 'init')} | {parents} | {n['status']} | {tags} | {extra} |"
            )

        if self.edges:
            lines += ["", "### Typed Edges (`Mutate` / `Merge` / `Refute`)", ""]
            for e in self.edges:
                src = " + ".join(f"`{s}`" for s in e["sources"])
                dim_note = f" [target={e['target_dim']}]" if e.get("target_dim") else ""
                dec_note = e.get("decision", "")
                if e.get("admitted_dims"):
                    dec_note += f"({','.join(e['admitted_dims'])})"
                if e.get("failed_rule"):
                    dec_note += f" ({e['failed_rule']})"
                lines.append(
                    f"- `r{e['round']:02d}` **{e['type'].upper()}** {src} -> `{e['target']}`{dim_note}: {dec_note}"
                )

        if self.data.get("interrupted_attempts"):
            lines += ["", "### Interrupted Attempts (read-only evidence)", ""]
            for att in self.data["interrupted_attempts"]:
                lines.append(
                    f"- `r{att['round']:02d}` ({att.get('op')}): interrupted ({', '.join(att.get('reasons') or [])}); "
                    f"salvaged={list((att.get('salvaged') or {}).get('files') or [])}"
                )

        text = "\n".join(lines) + "\n"
        for bad in forbidden_ids:
            if bad and str(bad) in text:
                raise ValueError(f"forbidden task id leaked into dag_summary.md: {bad}")
        return text

    def render_merge_brief_md(
        self,
        *,
        round_no: int,
        plan: dict,
        diff_files: list[str],
        forbidden_ids=(),
    ) -> str:
        """Render read-only `merge_brief.md` for a Merge round using only coarse feedback."""
        if plan.get("op") != "merge" or not plan.get("secondary"):
            raise ValueError("render_merge_brief_md requires a merge RoundPlan")
        primary = self.nodes[plan["primary"]]
        sec = self.nodes[plan["secondary"]]
        target_dim = plan["target_dim"]
        sec_round = int(sec["round"])
        cs = sec.get("coarse_summary") or {}
        if cs:
            validate_coarse_summary(cs, forbidden_ids=forbidden_ids)
        pm = cs.get("per_metric") or {}
        files_block = (
            "\n".join(f"  - `{f}`" for f in sorted(diff_files))
            if diff_files
            else "  - (no file diff)"
        )
        text = (
            f"# Merge Brief (Round {round_no})\n\n"
            f"- Operation: `merge`\n"
            f"- Primary parent (`parent/`): `{primary['id']}` (`v_main`)\n"
            f"- Secondary parent (`secondary/`): `{sec['id']}` (current holder of `frontier[{target_dim}]`, created in round `r{sec_round:02d}`)\n"
            f"- Why scheduled: `{sec['id']}` leads `v_main` on `{target_dim}` across the unseen selection set while remaining "
            f"within the overall trade-off guard, and has not been merged before (each frontier node is scheduled for at most one merge round).\n"
            f"- Coarse selection profile of `{sec['id']}` vs. `v_main` at admission (SE-rounded labels only):\n"
            f"  - Composite D: {_fmt_coarse_cell(cs.get('composite_D'))}\n"
            f"  - TC: {_fmt_coarse_cell(pm.get('TC'))} | MF: {_fmt_coarse_cell(pm.get('MF'))} | "
            f"AR: {_fmt_coarse_cell(pm.get('AR'))} | VQ: {_fmt_coarse_cell(pm.get('VQ'))}\n"
            f"- Files changed in `secondary_diff.patch`:\n"
            f"{files_block}\n"
            f"- Suggested starting reads:\n"
            f"  1. `secondary_diff.patch` and `lineage/r{sec_round:02d}.md` (including its handover) to identify the mechanism "
            f"behind `{sec['id']}`'s gain on `{target_dim}` and any trade-off.\n"
            f"  2. Integrate complementary capabilities into `f/` (modularly or via task-conditional routing in `policy.py`), "
            f"then verify on this round's development tasks.\n"
        )
        for bad in forbidden_ids:
            if bad and str(bad) in text:
                raise ValueError(f"forbidden task id leaked into merge_brief.md: {bad}")
        return text
