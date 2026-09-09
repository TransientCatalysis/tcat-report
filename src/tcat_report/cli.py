"""`tcat-report`: the CLI, split out of tcat_coox/tools.py on 2026-09-08 by call graph --
every name here is reachable from this tool's registration and no other tool's.

The original tools.py docstring, for the record:

---

The three conforming commands this spoke provides.

    tcat-ingest-coox     --manifest <dataset.json>      -> canonical artifact
    tcat-calibrate-coox  --in RAW --in CAL              -> derived artifact
    tcat-fit-coox        --in CONC [--in CONC ...]      -> uncertainty ensemble

Each is checked black-box against the hub's declaration:

    tcat-conform tcat-fit-coox --as tcat-fit

The contract obligations -- exactly one artifact id on stdout, deterministic
ids, `--dry-run` that writes nothing, atomic commit, a provenance record -- are
carried by the SDK's `Tool`. What is left here is the three things only this
spoke knows: its flags, which of them enter the hash, and what to write.
"""

from __future__ import annotations
import argparse
import json
from pathlib import Path
from tcat_report import __version__  # noqa: E402
from tcat_tool.sdk.contract import RunContext, Tool, ToolError, entry_point
from . import report as report_mod
from tcat_kinetics._cli import _short_name  # noqa: F401

#: This repository, stamped into every record this tool writes (not hashed:
#: the identity is the source digest; this says where that source lives).
SPOKE = "tcat-report"


def _report_arguments(p: argparse.ArgumentParser) -> None:
    p.add_argument("--publication", required=True, metavar="PATH",
                   help="the publication document to report on. A boundary "
                        "exception like --spec: a manuscript record is authored, "
                        "not produced by a tool")
    p.add_argument("--checklist-version", default="2.2.0",
                   help="which pinned TRACE-AI version to fill. Re-pinning is a "
                        "deliberate act: revised item wording changes what is "
                        "being claimed")


def _report_hashed(args, params: dict) -> dict:
    """The checklist version, and the claims profile that interprets it.

    Both change the output, so both are hashed. Two reports at different
    checklist versions are answering differently-worded questions and must not
    collide on one id.
    """
    out = dict(params)
    out.setdefault("checklist_version", args.checklist_version)
    document = json.loads(Path(args.publication).read_text(encoding="utf-8"))
    out.setdefault("publication_id", document.get("publication_id", "unknown"))
    return out


def _report_name(args, _inputs) -> str:
    document = json.loads(Path(args.publication).read_text(encoding="utf-8"))
    return _short_name(document.get("publication_id", "publication"))


def _report(ctx: RunContext) -> None:
    """Fill the pinned TRACE-AI checklist from what the records actually say.

    The discipline, and the reason this is a tool rather than a document
    somebody maintains: it never emits "N-A". Every item comes back satisfied
    with evidence, partial with what is missing named, or a gap with a reason a
    reader can judge. An item nobody looked at, reported as not-applicable, is
    how a checklist becomes worse than no checklist.
    """
    path = Path(ctx.args.publication).resolve()
    publication = json.loads(path.read_text(encoding="utf-8"))

    from tcat_data import validate_publication

    report = validate_publication(publication)
    if not report.ok:
        raise ToolError(
            f"{path.name} is not a valid publication document:\n{report.render()}"
        )

    version = ctx.parameters.get("checklist_version", "2.2.0")
    filled = report_mod.build(publication, ctx.store.root, version)

    for line in report_mod.render(filled).splitlines():
        ctx.log(line)

    gaps = [i["id"] for i in filled["items"] if i["status"] == "gap"]
    partial = [i["id"] for i in filled["items"] if i["status"] == "partial"]
    ctx.log(f"gaps: {', '.join(gaps) or 'none'}")
    ctx.log(f"partial: {', '.join(partial) or 'none'}")
    if filled["generated_from"]["unresolved_refs"]:
        ctx.log("WARNING: the publication cites artifacts that are not in this "
                "store, so their items could not be substantiated at all")

    (ctx.workdir / "trace-ai-checklist.json").write_text(
        json.dumps(filled, indent=2) + "\n", encoding="utf-8")
    (ctx.workdir / "trace-ai-report.txt").write_text(
        report_mod.render(filled), encoding="utf-8")


REPORT = Tool(
    spoke=SPOKE,
    version=__version__,
    # The tcat-* libraries whose source is part of this tool's identity. Declared,
    # and a test asserts the declaration covers the measured import closure.
    libraries=("tcat_kinetics",),  # only for the shared CLI helpers in tcat_kinetics._cli
    name="tcat-report",
    prefix="report",
    help="Fill the pinned TRACE-AI checklist from accumulated provenance.",
    run=_report,
    min_inputs=0,
    max_inputs=0,
    add_arguments=_report_arguments,
    hashed_parameters=_report_hashed,
    artifact_name=_report_name,
    default_durability="durable",
    notes="tcat-campaign-coox. Reads a publication document and walks provenance "
          "backwards from every artifact it names. Emits satisfied / partial / "
          "gap -- never N-A.",
)


report_main = entry_point(REPORT)

