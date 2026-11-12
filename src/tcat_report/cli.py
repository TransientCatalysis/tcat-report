"""`tcat-report`: the CLI, split out of a campaign's tools module on 2026-09-08 by call graph --
every name here is reachable from this tool's registration and no other tool's.

It is checked black-box against the hub's declaration:

    tcat-conform tcat-report --as tcat-report

The contract obligations -- exactly one artifact id on stdout, deterministic
ids, `--dry-run` that writes nothing, atomic commit, a provenance record -- are
carried by the SDK's `Tool`. What is left here is the three things only this
tool knows: its flags, which of them enter the hash, and what to write.
"""

from __future__ import annotations
import argparse
import json
from pathlib import Path
from tcat_report import __version__  # noqa: E402
from tcat_tool.sdk.contract import RunContext, Tool, ToolError, entry_point
from . import report as report_mod

#: This repository, stamped into every record this tool writes (not hashed:
#: the identity is the source digest; this says where that source lives).
SPOKE = "tcat-report"


def _short_name(text: str) -> str:
    """A name segment for an artifact id: lowercase, hyphenated, no run of dashes.

    A local copy of the kinetics library's helper, so a tool with no chemistry in
    it does not carry that library in its identity; it goes when the SDK offers one.
    """
    cleaned = "".join(ch if ch.isalnum() else "-" for ch in text.lower())
    return "-".join(part for part in cleaned.split("-") if part) or "artifact"


#: The one `--param` this tool reads. Anything else is refused rather than hashed
#: and ignored; `publication` in particular is read from the --publication file.
KNOWN_PARAMETERS = frozenset({"checklist_version"})
DEFAULT_CHECKLIST = "2.2.0"


def _report_arguments(p: argparse.ArgumentParser) -> None:
    p.add_argument("--publication", required=True, metavar="PATH",
                   help="the publication document to report on. A boundary "
                        "exception like --spec: a manuscript record is authored, "
                        "not produced by a tool")
    p.add_argument("--checklist-version", default=DEFAULT_CHECKLIST,
                   help="which pinned TRACE-AI version to fill. Re-pinning is a "
                        "deliberate act: revised item wording changes what is "
                        "being claimed")


def _report_hashed(args, params: dict) -> dict:
    """The checklist version and the whole publication document.

    The output is a function of three things: the checklist version, the
    publication record (which artifacts it cites, and every field a claim rule
    reads), and the cited artifacts. The last are content-addressed by the ids
    the record names, so hashing the record covers them -- provided every one
    resolves, which `_report` enforces. Until this, only the checklist version
    and `publication_id` were hashed: adding an artifact to a publication returned
    the old checklist from the cache under an id that looked current.

    The record is hashed WHOLE, prose included: a report costs seconds, and the
    alternative -- deciding which publication fields no claim rule will ever read
    -- is a guess whose failure is a stale checklist.

    `checklist_version` is the one parameter: `--checklist-version` or
    `--param checklist_version=` (the declared spelling), and refused when the two
    disagree. Every other `--param` is refused by name.
    """
    unknown = sorted(set(params) - KNOWN_PARAMETERS)
    if unknown:
        raise ToolError(
            f"unknown parameter(s) {unknown}; tcat-report reads only "
            f"{sorted(KNOWN_PARAMETERS)}. The publication itself is hashed from "
            "--publication, so it cannot be passed as a parameter.")
    flag = str(args.checklist_version)
    version = str(params.get("checklist_version", flag))
    if "checklist_version" in params and flag != DEFAULT_CHECKLIST and flag != version:
        raise ToolError(
            f"checklist_version: --checklist-version {flag} and --param "
            f"checklist_version={version} disagree; pass one")
    document = json.loads(Path(args.publication).read_text(encoding="utf-8"))
    return {"checklist_version": version, "publication": document}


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

    version = str(ctx.parameters.get("checklist_version", DEFAULT_CHECKLIST))
    try:
        filled = report_mod.build(publication, ctx.store, version)
    except FileNotFoundError:
        raise ToolError(
            f"checklist_version: no vendored TRACE-AI checklist and claims file at "
            f"version {version!r} in the installed data standard") from None

    # REFUSE, rather than mint, when a cited artifact (or anything upstream of one)
    # is not in this store. Every unresolved ref turns items into gaps, so the
    # checklist would depend on what this store happened to hold -- which no hashed
    # input records -- and the durable id would keep serving the gap-filled answer
    # after the artifacts arrived. Minting it ephemeral would not help: an ephemeral
    # artifact is still a cache hit for the same id. A draft over an incomplete
    # store is `tcat_report.report.build`, which reports unresolved refs as such.
    unresolved = filled["generated_from"]["unresolved_refs"]
    if unresolved:
        raise ToolError(
            f"{len(unresolved)} artifact(s) the publication rests on are not in this "
            f"store: {', '.join(sorted(unresolved))}. Pull them first: a checklist "
            "minted without them would answer for this store, not for the publication.")

    for line in report_mod.render(filled).splitlines():
        ctx.log(line)

    gaps = [i["id"] for i in filled["items"] if i["status"] == "gap"]
    partial = [i["id"] for i in filled["items"] if i["status"] == "partial"]
    ctx.log(f"gaps: {', '.join(gaps) or 'none'}")
    ctx.log(f"partial: {', '.join(partial) or 'none'}")

    (ctx.workdir / "trace-ai-checklist.json").write_text(
        json.dumps(filled, indent=2) + "\n", encoding="utf-8")
    (ctx.workdir / "trace-ai-report.txt").write_text(
        report_mod.render(filled), encoding="utf-8")


REPORT = Tool(
    spoke=SPOKE,
    version=__version__,
    # The tcat-* libraries whose source is part of this tool's identity. Declared,
    # and a test asserts the declaration covers the measured import closure.
    libraries=(),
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
    notes="Prototype. Reads a publication document and walks provenance "
          "backwards from every artifact it names. Emits satisfied / partial / "
          "gap -- never N-A. Refuses when a cited artifact is not in the store.",
)


report_main = entry_point(REPORT)

