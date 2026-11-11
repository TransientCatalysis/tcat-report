"""The TRACE-AI report generator.

Two of these are regressions for bugs that produced a *plausible* checklist with
the wrong answer, which is the failure mode this tool exists to prevent — a
checklist that launders an absence into a claim is worse than no checklist. Both
were found by reading the generated report rather than by anything failing.

`tcat-conform` skips the dry-run checks for a boundary tool, since it cannot
invent a meaningful publication document. That obligation lands here.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from tcat_report import report as report_mod

SPOKE = Path(__file__).resolve().parent.parent
# A synthetic publication record with the shape of a CO-oxidation campaign's: a
# fit, its concentration datasets and a follow-up design, under illustrative ids.
PUBLICATION = SPOKE / "tests" / "fixtures" / "publication-coox-prbs.json"


def _publication() -> dict:
    return json.loads(PUBLICATION.read_text(encoding="utf-8"))


def test_the_example_publication_is_valid():
    """It is the fixture for everything below, and an invalid one would make the
    generator's refusal the thing under test rather than its output."""
    from tcat_data import validate_publication

    assert validate_publication(_publication()).ok


def test_every_checklist_item_gets_a_verdict(tmp_path):
    """No item may be skipped. An 18-item checklist that answers 15 is not a
    checklist, and the missing three are exactly the ones nobody looked at."""
    built = report_mod.build(_publication(), tmp_path)
    from tcat_data.profiles import trace_ai_checklist

    assert {i["id"] for i in built["items"]} == {
        i["id"] for i in trace_ai_checklist()["items"]}


def test_no_item_is_ever_reported_as_not_applicable(tmp_path):
    """The whole discipline in one assertion. Every verdict is satisfied,
    partial, or gap; 'N-A' is not in the vocabulary."""
    built = report_mod.build(_publication(), tmp_path)
    verdicts = {i["status"] for i in built["items"]}
    assert verdicts <= {report_mod.SATISFIED, report_mod.PARTIAL, report_mod.GAP}
    assert not any("n-a" in str(i.get("status", "")).lower() for i in built["items"])


def test_an_empty_store_substantiates_nothing(tmp_path):
    """The honest failure. With no artifacts reachable, structural items cannot
    be satisfied -- and the report must say so rather than pass them by
    vacuous quantification over an empty set."""
    built = report_mod.build(_publication(), tmp_path)
    assert built["generated_from"]["unresolved_refs"], "nothing should resolve"
    structural = [i for i in built["items"] if i["id"] in ("A1", "A2", "A3", "A4")]
    assert all(i["status"] != report_mod.SATISFIED for i in structural), (
        "a structural item was satisfied with no artifacts in the store -- the rule "
        "is quantifying over an empty set and calling it a pass"
    )


def test_unresolved_references_are_reported_not_ignored(tmp_path):
    built = report_mod.build(_publication(), tmp_path)
    assert len(built["generated_from"]["unresolved_refs"]) == len(
        _publication()["artifacts"])
    assert "UNRESOLVED" in report_mod.render(built)


# --------------------------------------------------------------- regressions


def test_one_artifact_can_hold_several_document_kinds():
    """REGRESSION. A fit artifact holds a model document, an uncertainty
    ensemble and a fit report -- three kinds in one directory.

    The first version collapsed each artifact to a single kind and let the
    alphabetically last file win, so `report.json` (which carries a `spec_id`)
    overwrote `model.json` and every fit was classified a model-spec. The
    generator then reported "no model artifact is cited" for a publication that
    cited one, and marked B1, B3 and B5 as gaps. Plausible, and wrong.
    """
    corpus = report_mod.Corpus()
    for name, document in (
        ("ensemble.json", {"parameter_names": ["k1"], "samples": [[1.0]]}),
        ("model.json", {"model_id": "m-1", "architecture": {}, "algorithm": "x",
                        "hyperparameters": {}}),
        ("report.json", {"spec_id": "co-ox-5step", "runs": []}),
    ):
        kind = report_mod._classify(document)
        corpus.by_kind.setdefault(kind, []).append(("fit-x", document))
        corpus.documents.setdefault("fit-x", {}).update(document)

    assert corpus.of_kind("model"), "the model document was lost"
    assert corpus.of_kind("ensemble"), "the ensemble document was lost"
    assert corpus.of_kind("model-spec"), "the report document was lost"


def test_split_members_are_read_from_the_member_keys_only():
    """REGRESSION. `split_assignment` holds `strategy` and `grouped_by`
    alongside `train` / `validation` / `test`.

    The first version treated every key as a list of group members, so it
    compared the literal string "batch_id" from `grouped_by` against a batch
    name from `train`, found no collision, and reported no leakage. A pass
    earned by misreading the schema.
    """
    assert report_mod.SPLIT_MEMBER_KEYS == ("train", "validation", "test")

    corpus = report_mod.Corpus()
    corpus.by_kind["model"] = [("m", {"model_id": "m", "training_data": {"splits": {
        "strategy": "leave_one_batch_out", "grouped_by": ["batch_id"],
        "train": ["batch-a", "batch-b"], "test": ["batch-c"]}}})]
    corpus.by_kind["dataset"] = [("d", {"batch_id": "batch-a", "lineage_id": "L1"})]

    computed = report_mod._split_leakage_check(corpus)
    assert computed["populated_splits"] == 2
    assert computed["groups_in_more_than_one_split"] == {}
    assert computed["grouped_by"] == ["batch_id"]


def test_a_group_in_two_splits_is_caught():
    corpus = report_mod.Corpus()
    corpus.by_kind["model"] = [("m", {"model_id": "m", "training_data": {"splits": {
        "strategy": "grouped_random", "grouped_by": ["batch_id"],
        "train": ["batch-a", "batch-c"], "test": ["batch-c"]}}})]
    corpus.by_kind["dataset"] = [("d", {"batch_id": "batch-a", "lineage_id": "L1"})]

    computed = report_mod._split_leakage_check(corpus)
    assert computed["groups_in_more_than_one_split"] == {"batch-c": ["test", "train"]}


def test_a_strategy_of_none_is_not_a_leakage_strategy():
    """Declaring `strategy: "none"` is honest, legal, and NOT leakage prevention.
    Reporting it as satisfied would be exactly the laundering this refuses."""
    corpus = report_mod.Corpus()
    corpus.by_kind["model"] = [("m", {"model_id": "m", "training_data": {"splits": {
        "strategy": "none", "grouped_by": ["batch_id"], "train": ["batch-c"]}}})]
    corpus.by_kind["dataset"] = [("d", {"batch_id": "batch-c", "lineage_id": "L1"})]

    item = {"id": "B2", "section": "Model Development", "text": "..."}
    spec = {"rule": "generated", "computes": "split_leakage_check"}
    finding = report_mod._generated(item, spec, corpus)
    assert finding.verdict == report_mod.PARTIAL
    assert any("in-sample" in m for m in finding.missing)


# ------------------------------------------------- the boundary-tool dry run


def _tcat(*argv, store):
    import os

    env = {**os.environ, "PATH": f"{SPOKE.parent / '.venv' / 'bin'}:{os.environ['PATH']}"}
    return subprocess.run([*argv, "--store", str(store)], capture_output=True,
                          text=True, cwd=SPOKE, env=env)


@pytest.mark.conformance
def test_dry_run_exits_zero_and_prints_one_id(tmp_path):
    """tcat-conform skips this for a boundary tool because it cannot invent a
    publication document. The obligation lands here instead."""
    done = _tcat("tcat-report", "--publication", str(PUBLICATION), "--dry-run",
                 store=tmp_path)
    assert done.returncode == 0, done.stderr
    lines = [ln for ln in done.stdout.strip().splitlines() if ln.strip()]
    assert len(lines) == 1, f"stdout must carry exactly one artifact id, got {lines}"
    assert lines[0].startswith("report-")


@pytest.mark.conformance
def test_dry_run_commits_nothing(tmp_path):
    _tcat("tcat-report", "--publication", str(PUBLICATION), "--dry-run",
          store=tmp_path)
    assert not list(tmp_path.rglob("trace-ai-checklist.json"))


@pytest.mark.conformance
def test_the_checklist_version_is_hashed(tmp_path):
    """Two reports at different checklist versions answer differently-worded
    questions and must not collide on one id."""
    first = _tcat("tcat-report", "--publication", str(PUBLICATION), "--dry-run",
                  store=tmp_path).stdout.strip()
    again = _tcat("tcat-report", "--publication", str(PUBLICATION), "--dry-run",
                  "--param", "checklist_version=9.9.9", store=tmp_path).stdout.strip()
    assert first and again and first != again


@pytest.mark.conformance
def test_an_invalid_publication_is_refused(tmp_path):
    bad = tmp_path / "bad-publication.json"
    bad.write_text(json.dumps({"schema_version": "0.1.0", "publication_id": "x"}),
                   encoding="utf-8")
    done = _tcat("tcat-report", "--publication", str(bad), store=tmp_path)
    assert done.returncode != 0
    assert "publication" in done.stderr.lower()
