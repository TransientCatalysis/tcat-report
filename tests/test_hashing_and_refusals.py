"""What enters a checklist's id, and when no checklist is minted at all.

The output depends on the checklist version, the whole publication record and the
artifacts it cites. The cited artifacts are content-addressed by the ids in the
record, so hashing the record covers them only when every one resolves -- which is
why an unresolved ref refuses the run.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from tcat_report import cli, report as report_mod
from tcat_tool.sdk.contract import ToolError
from tcat_tool.sdk.store.local import LocalStore

PUBLICATION = Path(__file__).resolve().parent / "fixtures" / "publication-coox-prbs.json"


def _document() -> dict:
    return json.loads(PUBLICATION.read_text(encoding="utf-8"))


def _plan(tmp_path, document, *argv):
    path = tmp_path / "publication.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    args = cli.REPORT.build_parser().parse_args(
        ["--publication", str(path), "--dry-run", "--store", str(tmp_path / "store"), *argv])
    return cli.REPORT.plan(args)[0]


def test_citing_one_more_artifact_moves_the_id(tmp_path):
    """Until this, only `publication_id` and the checklist version were hashed, so a
    publication that grew an artifact got its old checklist back from the cache."""
    base = _plan(tmp_path, _document())
    grown = _document()
    grown["artifacts"].append(dict(grown["artifacts"][1],
                                   ref="art://conc-another-run-2026-11-11-0f0f0f"))
    assert _plan(tmp_path, grown) != base


def test_the_checklist_version_moves_the_id_by_flag_or_by_param(tmp_path):
    base = _plan(tmp_path, _document())
    assert _plan(tmp_path, _document(), "--param", "checklist_version=2.1.0") != base
    assert (_plan(tmp_path, _document(), "--checklist-version", "2.1.0")
            == _plan(tmp_path, _document(), "--param", "checklist_version=2.1.0"))


def test_a_flag_and_a_param_that_disagree_are_refused(tmp_path):
    with pytest.raises(ToolError, match="checklist_version"):
        _plan(tmp_path, _document(), "--checklist-version", "2.1.0",
              "--param", "checklist_version=2.0.0")


@pytest.mark.parametrize("param", ["publication_id=another", "anything=1", "publication={}"])
def test_an_unknown_param_is_refused_not_hashed_and_ignored(tmp_path, param):
    """`--param publication_id=` used to REPLACE the hashed publication id through
    `setdefault`; any parameter but checklist_version is refused now."""
    with pytest.raises(ToolError, match="unknown parameter"):
        _plan(tmp_path, _document(), "--param", param)


def test_a_publication_with_an_unresolved_ref_mints_nothing(tmp_path, capsys):
    """The checklist would answer for this store, not for the publication, and a
    durable id would keep serving its gaps after the artifacts arrived."""
    store = tmp_path / "store"
    code = cli.REPORT.main(["--publication", str(PUBLICATION), "--store", str(store)])
    captured = capsys.readouterr()
    assert code == 2
    assert captured.out == ""
    assert "not in this store" in captured.err
    assert not list(store.rglob("trace-ai-checklist.json"))


def test_an_unknown_checklist_version_is_a_named_refusal(tmp_path, monkeypatch):
    monkeypatch.setattr(report_mod, "build", lambda *a, **k: (_ for _ in ()).throw(
        FileNotFoundError("trace_ai/trace-ai-checklist-9.9.9.json")))
    code = cli.REPORT.main(["--publication", str(PUBLICATION), "--store", str(tmp_path),
                            "--param", "checklist_version=9.9.9"])
    assert code == 2


def _commit(store: LocalStore, artifact_id: str, documents: dict, inputs=()):
    work = store.root / ".staging-test" / artifact_id
    work.mkdir(parents=True)
    for name, document in documents.items():
        (work / name).write_text(json.dumps(document), encoding="utf-8")
    (work / "provenance.json").write_text(json.dumps({
        "artifact_id": artifact_id, "tool": {"name": "tcat-test"}, "inputs": list(inputs),
        "parameters": {}}), encoding="utf-8")
    store.put(work, artifact_id, durability="ephemeral")


def test_a_ref_resolves_only_as_a_committed_artifact(tmp_path):
    """The old lookup was `store.rglob(ref)`: any directory named like the ref,
    anywhere under the root -- a stray copy, an uncommitted payload -- resolved."""
    ref = "conc-synth-coox-450k-a-2026-11-11-abc123"
    stray = tmp_path / "somewhere" / ref
    stray.mkdir(parents=True)
    (stray / "dataset.json").write_text(json.dumps({"dataset_id": "d"}), encoding="utf-8")
    publication = {"publication_id": "p", "artifacts": [{"ref": f"art://{ref}", "kind": "dataset"}]}
    corpus = report_mod.gather(publication, tmp_path)
    assert corpus.unresolved == [ref]


def test_a_committed_artifact_and_its_upstream_resolve_through_the_store(tmp_path):
    store = LocalStore(tmp_path / "store")
    upstream = "canon-run-a-2026-11-11-0a0a0a"
    cited = "conc-run-a-2026-11-11-0b0b0b"
    _commit(store, upstream, {"dataset.json": {"dataset_id": "raw"}})
    _commit(store, cited, {"dataset.json": {"dataset_id": "conc"}}, inputs=[upstream])
    publication = {"publication_id": "p", "artifacts": [{"ref": f"art://{cited}", "kind": "dataset"}]}
    corpus = report_mod.gather(publication, store)
    assert corpus.unresolved == []
    assert set(corpus.documents) == {cited, upstream}
    assert corpus.depth == 1


def test_the_report_tool_carries_no_kinetics_library():
    """It has no chemistry in it; the kinetics library in its identity re-hashed
    every checklist on every kinetics change."""
    assert cli.REPORT.libraries == ()
