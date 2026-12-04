"""Fill a TRACE-AI checklist from what the records actually say.

The job is narrow and the discipline is the whole point: **never assert what the
records do not show.** Every item comes back as one of

    satisfied   with evidence, which is artifact ids and computed counts
    partial     with what is present and what is missing, named
    gap         with a reason a reader can judge

and never as "N-A". An item nobody looked at, reported as not-applicable, is how
a checklist becomes worse than no checklist: it launders an absence into a claim.

Two files drive it, both shipped as package data by the data standard:

- the **vendored upstream checklist** at the pinned version, which is not ours to
  edit, and
- our **claims file**, which says per item what this project claims and what
  would substantiate it. That file is the decision this tool was blocked on, and
  it lives as data rather than as code so it can be argued with and revised.

The generator walks provenance backwards from every artifact the publication
document names. The publication document is what makes the starting set defined
rather than guessed -- "every artifact this paper rests on" is a field, not an
inference.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from tcat_data.profiles import trace_ai_checklist, trace_ai_claims

#: The three verdicts. There is deliberately no fourth for "not applicable".
SATISFIED, PARTIAL, GAP = "satisfied", "partial", "gap"


@dataclass
class Finding:
    """One checklist item, answered."""

    item_id: str
    section: str
    text: str
    verdict: str
    claim: str | None = None
    evidence: list = field(default_factory=list)
    missing: list = field(default_factory=list)
    reason: str | None = None
    computed: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        out = {
            "id": self.item_id,
            "section": self.section,
            "text": self.text,
            "status": self.verdict,
            "evidence": list(self.evidence),
        }
        if self.claim:
            out["claim"] = self.claim
        if self.missing:
            out["missing"] = list(self.missing)
        if self.reason:
            out["notes"] = self.reason
        if self.computed:
            out["computed"] = self.computed
        return out


@dataclass
class Corpus:
    """Every document the publication reaches, indexed by document kind.

    Built by walking provenance rather than by trusting the publication's own
    `kind` labels: a paper cites a fit, and the datasets and calibrations under
    it are what most of the checklist is actually about.

    An artifact is deliberately NOT collapsed to a single kind. One fit artifact
    holds a model document, an uncertainty ensemble, and a fit report -- three
    different kinds in one directory, and the checklist asks about each. An
    earlier version picked one kind per artifact and let the alphabetically last
    file win, which quietly classified every fit as a model-spec and made the
    generator report "no model is cited" for a publication that cited one. That
    is the exact failure this tool exists to prevent, so it is indexed by
    document now, not by directory.
    """

    documents: dict = field(default_factory=dict)      # artifact_id -> merged view
    by_kind: dict = field(default_factory=dict)        # kind -> [(ref, document)]
    unresolved: list = field(default_factory=list)     # refs that resolved to nothing
    depth: int = 0
    tools: set = field(default_factory=set)
    parameter_sets: int = 0

    def of_kind(self, kind: str) -> list:
        return [d for _ref, d in self.by_kind.get(kind, [])]

    def refs_of_kind(self, kind: str) -> list:
        return [ref for ref, _d in self.by_kind.get(kind, [])]


def _classify(document: dict) -> str:
    for key, kind in (("dataset_id", "dataset"), ("model_id", "model"),
                      ("calibration_id", "calibration"), ("spec_id", "model-spec"),
                      ("sample_id", "sample"), ("publication_id", "publication")):
        if key in document:
            return kind
    if "parameter_names" in document and "samples" in document:
        return "ensemble"
    return "other"


def _store(store):
    """A store object from a store or its root directory."""
    if hasattr(store, "exists") and hasattr(store, "path_for"):
        return store
    from tcat_tool.sdk.store.local import LocalStore

    return LocalStore(Path(store))


def _locate(store, ref: str):
    """The committed artifact directory for `ref`, or None when the store lacks it.

    Through the store's own API rather than a directory search: `rglob(ref)` matched
    ANY path component named like the ref (a staging directory, an uncommitted
    payload, a nested file) and returned the first in filesystem order, so what
    resolved depended on what else lay under the root."""
    try:
        if not store.exists(ref):
            return None
        return Path(store.path_for(ref))
    except ValueError:
        # not an artifact id at all: nothing in a store can be that ref
        return None


def gather(publication: dict, store) -> Corpus:
    """Walk provenance backwards from every artifact the publication names.

    `store` is a store (`exists`, `path_for`) or its root directory."""
    store = _store(store)
    corpus = Corpus()
    frontier = []
    for entry in publication.get("artifacts", []):
        ref = str(entry.get("ref", "")).replace("art://", "")
        if entry.get("kind") == "external":
            continue
        frontier.append((ref, 0))

    seen = set()
    while frontier:
        ref, depth = frontier.pop()
        if ref in seen:
            continue
        seen.add(ref)
        corpus.depth = max(corpus.depth, depth)

        directory = _locate(store, ref)
        if directory is None or not directory.is_dir():
            corpus.unresolved.append(ref)
            continue

        for path in sorted(directory.glob("*.json")):
            if path.name == "provenance.json":
                provenance = json.loads(path.read_text(encoding="utf-8"))
                tool = (provenance.get("tool") or {}).get("name")
                if tool:
                    corpus.tools.add(tool)
                if provenance.get("parameters"):
                    corpus.parameter_sets += 1
                corpus.documents.setdefault(ref, {}).setdefault("_provenance", provenance)
                for upstream in provenance.get("inputs", []):
                    frontier.append((str(upstream).replace("art://", ""), depth + 1))
                continue
            document = json.loads(path.read_text(encoding="utf-8"))
            kind = _classify(document)
            corpus.by_kind.setdefault(kind, []).append((ref, document))
            # The merged view is only for the `every_artifact` scope, which asks
            # about properties of the artifact as a whole (autonomy level,
            # environment). Kind-specific rules use by_kind.
            corpus.documents.setdefault(ref, {}).update(document)
    return corpus


# ------------------------------------------------------------------ rules


def _dig(document: dict, dotted: str):
    node = document
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node


def _structural(item, spec, corpus) -> Finding:
    """Check that required fields are present across the cited documents."""
    requires = spec.get("requires") or {}
    evidence, missing = [], []
    # How many documents each scope actually ranged over. A rule that checks
    # zero documents finds zero missing fields and would otherwise report
    # SATISFIED by vacuous truth -- "every dataset declares units" is true when
    # there are no datasets. That is precisely the laundering this generator
    # refuses, so an empty scope is a gap.
    scoped = 0

    applies = spec.get("applies_when")
    if applies and "model artifact" in applies and not corpus.of_kind("model"):
        return Finding(item["id"], item["section"], item["text"], GAP,
                       reason="No model artifact is cited by this publication, so the "
                              "item has nothing to describe. Stated rather than marked "
                              "not-applicable: if the paper does present a model, this "
                              "is a real omission from the publication record.")

    for scope, fields in requires.items():
        if scope == "every_dataset":
            scoped += len(corpus.of_kind("dataset"))
            for document in corpus.of_kind("dataset"):
                for name in fields:
                    if document.get(name) in (None, "", [], {}):
                        missing.append(f"{document.get('dataset_id', '?')}.{name}")
                evidence.append(document.get("dataset_id"))
        elif scope == "every_dataset_channel":
            scoped += len(corpus.of_kind("dataset"))
            for document in corpus.of_kind("dataset"):
                for channel, body in (document.get("channels") or {}).items():
                    for name in fields:
                        if not isinstance(body, dict) or body.get(name) in (None, "", {}):
                            missing.append(f"{document.get('dataset_id','?')}:{channel}.{name}")
        elif scope == "every_dataset_file":
            scoped += len(corpus.of_kind("dataset"))
            for document in corpus.of_kind("dataset"):
                for entry in document.get("files") or []:
                    for name in fields:
                        if not entry.get(name):
                            missing.append(f"{document.get('dataset_id','?')}:files.{name}")
        elif scope == "every_artifact":
            scoped += len(corpus.documents)
            for ref, document in corpus.documents.items():
                for name in fields:
                    value = _dig(document, name)
                    if value in (None, "", {}):
                        value = _dig(document.get("_provenance") or {},
                                     name.replace("provenance.", ""))
                    if value in (None, "", {}):
                        missing.append(f"{ref}.{name}")
            evidence = sorted(corpus.documents)
        elif scope == "every_model":
            scoped += len(corpus.of_kind("model"))
            for document in corpus.of_kind("model"):
                for name in fields:
                    if _dig(document, name) in (None, "", {}):
                        missing.append(f"{document.get('model_id','?')}.{name}")
                evidence.append(document.get("model_id"))
        elif scope == "every_model_metric":
            scoped += len(corpus.of_kind("model"))
            for document in corpus.of_kind("model"):
                for metric, body in (document.get("metrics") or {}).items():
                    for name in fields:
                        if not isinstance(body, dict) or body.get(name) in (None, ""):
                            missing.append(f"{document.get('model_id','?')}:{metric}.{name}")
        elif scope == "every_ensemble":
            scoped += len(corpus.of_kind("ensemble"))
            for document in corpus.of_kind("ensemble"):
                for name in fields:
                    if document.get(name) in (None, "", {}):
                        missing.append(f"ensemble.{name}")

    role = spec.get("requires_any_cited_artifact_role")
    if role:
        found = [e for e in corpus.documents if any(
            r in str(e) for r in role)]
        if not found:
            missing.append(f"no cited artifact with role in {role}")

    soft = spec.get("warns_when_absent") or []
    soft_missing = []
    for name in soft:
        for document in corpus.of_kind("model"):
            for metric, body in (document.get("metrics") or {}).items():
                if isinstance(body, dict) and body.get(name) in (None, "", {}):
                    soft_missing.append(f"{metric}.{name}")

    evidence = [e for e in evidence if e]
    if requires and scoped == 0:
        return Finding(item["id"], item["section"], item["text"], GAP,
                       claim=spec.get("claim"),
                       reason=("Nothing in scope: the publication reaches no document "
                               "this rule could check, so the fields it requires were "
                               "never examined. Reported as a gap rather than a pass, "
                               "because 'every document satisfies X' is trivially true "
                               "of no documents."))
    if missing:
        return Finding(item["id"], item["section"], item["text"], PARTIAL,
                       claim=spec.get("claim"), evidence=evidence[:20],
                       missing=sorted(set(missing))[:20], reason=spec.get("notes"))
    if soft_missing:
        return Finding(item["id"], item["section"], item["text"], PARTIAL,
                       claim=spec.get("claim"), evidence=evidence[:20],
                       missing=sorted(set(soft_missing))[:20],
                       reason=(spec.get("notes") or "") +
                              " Present but incomplete; see missing.")
    return Finding(item["id"], item["section"], item["text"], SATISFIED,
                   claim=spec.get("claim"), evidence=evidence[:20],
                   reason=spec.get("notes"))


def _exclusion_table(corpus) -> dict:
    counts, reasons = {}, []
    for document in corpus.of_kind("dataset"):
        status = document.get("status", "unstated")
        counts[status] = counts.get(status, 0) + 1
        if status != "ok":
            reasons.append({"dataset_id": document.get("dataset_id"),
                            "status": status,
                            "reason": document.get("status_reason")})
    return {"counts": counts, "non_ok": reasons}


#: The only keys of a split_assignment that hold GROUP MEMBERS. Everything else
#: in that object is metadata about the split. Reading them all as member lists
#: was a real bug: it compared the literal string "batch_id" from `grouped_by`
#: against a batch name from `train`, found no collision, and reported no
#: leakage -- a pass earned by misreading the schema.
SPLIT_MEMBER_KEYS = ("train", "validation", "test")


def _split_leakage_check(corpus) -> dict:
    groups, strategies, grouped_by = {}, set(), set()
    populated = 0
    for document in corpus.of_kind("model"):
        splits = _dig(document, "training_data.splits") or {}
        strategies.add(splits.get("strategy", "unstated"))
        grouped_by.update(splits.get("grouped_by") or [])
        for split_name in SPLIT_MEMBER_KEYS:
            members = splits.get(split_name)
            if not isinstance(members, list) or not members:
                continue
            populated += 1
            for member in members:
                groups.setdefault(str(member), set()).add(split_name)

    leaked = {g: sorted(s) for g, s in groups.items() if len(s) > 1}
    batches = {d.get("batch_id") for d in corpus.of_kind("dataset")} - {None}
    lineages = {d.get("lineage_id") for d in corpus.of_kind("dataset")} - {None}
    return {
        "grouping_keys_present": bool(batches) and bool(lineages),
        "distinct_batches": len(batches),
        "distinct_lineages": len(lineages),
        "strategies_declared": sorted(strategies),
        "grouped_by": sorted(grouped_by),
        "populated_splits": populated,
        "groups_in_more_than_one_split": leaked,
    }


def _trajectory_summary(corpus) -> dict:
    return {
        "artifacts_reached": len(corpus.documents),
        "provenance_depth": corpus.depth,
        "distinct_tools": sorted(corpus.tools),
        "artifacts_with_hashed_parameters": corpus.parameter_sets,
    }


COMPUTERS = {
    "exclusion_table": _exclusion_table,
    "split_leakage_check": _split_leakage_check,
    "trajectory_summary": _trajectory_summary,
}


def _generated(item, spec, corpus) -> Finding:
    computed = COMPUTERS[spec["computes"]](corpus)
    verdict, missing = SATISFIED, []

    if spec["computes"] == "split_leakage_check":
        if not computed["grouping_keys_present"]:
            verdict, missing = PARTIAL, ["batch_id / lineage_id absent on some datasets"]
        elif computed["groups_in_more_than_one_split"]:
            verdict = PARTIAL
            missing = [f"group {g} appears in {s}"
                       for g, s in computed["groups_in_more_than_one_split"].items()]
        elif "none" in computed["strategies_declared"]:
            # Declaring strategy "none" is honest and legal, and it is NOT a
            # leakage-prevention strategy. Reporting it as satisfied would be the
            # laundering this generator exists to refuse.
            verdict = PARTIAL
            missing = ["a model declares split strategy 'none' -- fit to all data with "
                       "nothing held out. The grouping keys exist and are auditable, "
                       "but no split was made, so leakage prevention is not "
                       "demonstrated. Any metric reported from this fit is in-sample."]
        elif "none" in computed["grouped_by"]:
            verdict = PARTIAL
            missing = ["a split declares grouped_by 'none' -- ungrouped, which for "
                       "this data is a leakage bug rather than a choice"]
        elif computed["populated_splits"] == 0:
            verdict = PARTIAL
            missing = ["no model populates train / validation / test, so only the "
                       "grouping keys are substantiated, not their use"]
    if spec["computes"] == "exclusion_table" and "unstated" in computed["counts"]:
        verdict = PARTIAL
        missing = [f"{computed['counts']['unstated']} dataset(s) state no status"]

    return Finding(item["id"], item["section"], item["text"], verdict,
                   claim=spec.get("claim"), computed=computed,
                   evidence=sorted(d.get("dataset_id") for d in corpus.of_kind("dataset")
                                   if d.get("dataset_id"))[:20],
                   missing=missing, reason=spec.get("notes"))


def _gap(item, spec, _corpus) -> Finding:
    return Finding(item["id"], item["section"], item["text"], GAP,
                   reason=spec.get("gap_reason"))


RULES = {"structural": _structural, "generated": _generated,
         "manuscript": _gap, "out_of_scope": _gap}


def build(publication: dict, store, version: str = "2.2.0") -> dict:
    """The filled checklist, as a document. `store` is a store or its root."""
    checklist = trace_ai_checklist(version)
    claims = trace_ai_claims(version)
    corpus = gather(publication, store)

    findings = []
    for item in checklist["items"]:
        spec = claims["items"].get(item["id"])
        if spec is None:
            findings.append(Finding(item["id"], item["section"], item["text"], GAP,
                                    reason="No claim rule is recorded for this item. "
                                           "That is a hole in the claims file, not a "
                                           "property of the records."))
            continue
        findings.append(RULES[spec["rule"]](item, spec, corpus))

    tally = {v: sum(1 for f in findings if f.verdict == v)
             for v in (SATISFIED, PARTIAL, GAP)}
    return {
        "checklist_version": checklist["version"],
        "checklist_sha256": claims.get("checklist_sha256"),
        "profile": claims.get("profile"),
        "publication_id": publication.get("publication_id"),
        "generated_from": {
            "artifacts_reached": len(corpus.documents),
            "provenance_depth": corpus.depth,
            "unresolved_refs": corpus.unresolved,
        },
        "summary": tally,
        "items": [f.as_dict() for f in findings],
        "policy": claims.get("$policy"),
    }


def render(report: dict) -> str:
    """The same thing, for a human. Gaps first, because they are the point."""
    lines = [
        f"TRACE-AI {report['checklist_version']} — {report.get('profile')}",
        f"publication: {report.get('publication_id')}",
        f"reached {report['generated_from']['artifacts_reached']} artifacts, "
        f"provenance depth {report['generated_from']['provenance_depth']}",
        "",
        f"  satisfied {report['summary']['satisfied']:2d}"
        f"   partial {report['summary']['partial']:2d}"
        f"   gap {report['summary']['gap']:2d}      (never N-A)",
        "",
    ]
    if report["generated_from"]["unresolved_refs"]:
        lines += ["UNRESOLVED REFERENCES — cited but not in the store:",
                  *(f"   {r}" for r in report["generated_from"]["unresolved_refs"]), ""]

    for verdict, header in ((GAP, "GAPS"), (PARTIAL, "PARTIAL"), (SATISFIED, "SATISFIED")):
        rows = [i for i in report["items"] if i["status"] == verdict]
        if not rows:
            continue
        lines.append(f"{header} ({len(rows)})")
        for row in rows:
            lines.append(f"   {row['id']:3} {row['text'][:88]}")
            if row.get("missing"):
                for m in row["missing"][:4]:
                    lines.append(f"        missing: {m}")
            if verdict != SATISFIED and row.get("notes"):
                lines.append(f"        {row['notes'][:150]}")
        lines.append("")
    return "\n".join(lines)
