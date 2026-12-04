# tcat-report

tcat-report: a TRACE-AI checklist for a publication, generated from accumulated provenance records.

**Status: prototype.** The checklist rules are the project's first reading of TRACE-AI
2.2.0; expect them to change as publications exercise them.

A **tool spoke**: one CLI, `tcat-report`, implementing the declared tool `tcat-report` in [`tcat-tool-standard`](https://github.com/TransientCatalysis/tcat-tool-standard). Its identity is `tcat-report@<version>+<digest8>` -- the contract version plus a digest of this package's source and its declared libraries -- and `tcat-report --version` prints it, which is what a campaign record pins.

## Install

```bash
pip install "git+https://github.com/TransientCatalysis/tcat-data-standard.git@main"
pip install "git+https://github.com/TransientCatalysis/tcat-tool-standard.git@main"
pip install -e ".[dev]"
```

```bash
tcat-report --version
tcat-conform tcat-report --as tcat-report   # the gate
```

## What enters the id, and when nothing is minted

The id hashes the checklist version (`--checklist-version`, or the declared
`--param checklist_version=`) and the WHOLE publication document read from
`--publication`. The cited artifacts are covered through the ids the document names, so
the run REFUSES when any cited artifact, or anything upstream of one, is not in the store:
a checklist over an incomplete store would answer for that store rather than for the
publication, and its id would keep serving those gaps after the artifacts arrived. For a
draft over an incomplete store, call `tcat_report.report.build`, which lists unresolved
references. Any other `--param` is refused.

## Where it came from

Extracted on 2026-09-09, with its history (`git filter-repo`, so `git log --follow` reaches
the commits that wrote each module under `tcat_coox/`), from the CO-oxidation campaign
repository it was developed in. That campaign is private; the measurements that shaped this
code stay with it.

## Contract

`tcat-tool-standard/CONTRACT.md` is normative. Versioning: the `version` in `pyproject.toml` and
`src/tcat_report/__init__.py` is the **contract** version -- bump it only when the invocable
surface changes; a code change re-hashes on its own through the digest. Re-run
`tcat-spoke fingerprint` in any commit touching `src/`.

MIT. Copyright (c) 2026 A. J. Medford and the TransientCatalysis collaboration.
