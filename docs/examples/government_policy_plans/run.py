"""Convert a source manifest without a browser, an LLM, or per-file manual steps."""

import hashlib
import json
import os
import platform
import subprocess
import time
from collections import Counter
from datetime import datetime, timezone
from importlib.metadata import version
from pathlib import Path

import click
import pypdfium2
from io_utils import dump, office_convert, resolve_input, sha256
from models import Options, Outcome, ReviewFlag, Sample, SourceManifest
from native_xml import convert_native
from report import build_report
from verify import verify_outputs, verify_report


def implementation_hash() -> str:
    folder = Path(__file__).resolve().parent
    files = [
        folder / name
        for name in [
            "run.py",
            "models.py",
            "io_utils.py",
            "native_xml.py",
            "pdf_pipeline.py",
            "table_coordinates.py",
            "guarded_pdf.py",
            "report.py",
            "verify.py",
            "comparison.js",
            "fixtures/cases.json",
            "fixtures/roster.json",
        ]
    ] + sorted((folder / "docling_guard").glob("*.py"))
    return hashlib.sha256(
        b"".join(path.name.encode() + path.read_bytes() for path in files)
    ).hexdigest()


def model_manifest(cache: Path | None) -> dict:
    if cache is None:
        return {"cache_given": False, "note": "The runtime default model cache is used"}
    hub = cache / "hub"
    records = []
    for repository in sorted(hub.glob("models--docling-project--*")):
        for ref in sorted((repository / "refs").glob("*")):
            revision = ref.read_text(encoding="utf-8").strip()
            snapshot = repository / "snapshots" / revision
            files = [
                {"path": str(p.relative_to(snapshot)), "sha256": sha256(p)}
                for p in sorted(snapshot.rglob("*"))
                if p.is_file()
            ]
            records.append(
                {
                    "repository": repository.name,
                    "ref": ref.name,
                    "revision": revision,
                    "files": files,
                }
            )
    return {"cache_given": True, "repositories": records}


def native_result(sample: Sample, source: Path, dest: Path, options: Options) -> dict:
    normalized = (
        office_convert(source, dest / "normalized", "docx", options.soffice)
        if sample.format == "DOC"
        else source
    )
    result = convert_native(sample.model_dump(), dest, normalized)
    if options.previews:
        pdf = office_convert(normalized, dest / "preview", "pdf", options.soffice)
        document = pypdfium2.PdfDocument(pdf)
        page = document[0]
        bitmap = page.render(scale=1.5)
        bitmap.to_pil().save(dest / "native-first-page.png")
        bitmap.close()
        page.close()
        document.close()
    return result


def outcome_for_pdf(sample: Sample, result: dict, elapsed: float) -> Outcome:
    accepted = [
        r for r in result["table_records"] if r["status"] == "repaired_candidate"
    ]
    review = [
        ReviewFlag(kind=r["reason"], page=r["original_page"], table=r["table_ref"])
        for r in result["table_records"]
        if r["status"] != "repaired_candidate"
    ]
    review += [
        ReviewFlag(kind=flag, page=q["page"])
        for q in result["source_quality"]
        for flag in q["flags"]
    ]
    review += [
        ReviewFlag(kind="unmatched_vector_grid", page=r["original_page"])
        for r in result["unmatched_grids"]
    ]
    review += (
        [
            ReviewFlag(
                kind="table_semantics_and_cross_page_review",
                context="Coordinate conservation does not prove semantic completeness",
            )
        ]
        if result["table_records"]
        else []
    )
    review += [
        ReviewFlag(
            kind=q["kind"],
            page=result["pages"][q["page"] - 1] if q.get("page") else None,
        )
        for q in result["model_review_queue"]
    ]
    review += (
        [ReviewFlag(kind="picture_semantics_not_ocr")] if result["pictures"] else []
    )
    repairs = Counter(
        e["kind"] for page in result["body_events"] for e in page.get("repairs", [])
    )
    metrics = {
        "original_pdf_pages": result["total_pages"],
        "sample_pages": len(result["pages"]),
        "model_tables": len(result["table_records"]),
        "coordinate_tables": len(accepted),
        "retained_model_tables": len(result["table_records"]) - len(accepted),
        "unmatched_grid_candidates": len(result["unmatched_grids"]),
        "coordinate_glyphs": sum(r["glyph_count"] for r in accepted),
        "coordinate_merged_cells": sum(
            c["row_span"] > 1 or c["col_span"] > 1
            for r in accepted
            for c in r["table_data"]["table_cells"]
        ),
        "content_or_span_changes": sum(r["content_or_spans_changed"] for r in accepted),
        "source_model_inventory_differences": sum(
            r["source_model_inventory_different"] for r in accepted
        ),
        "pictures": result["pictures"],
        "body_rebuilds": repairs["body_rebuilt_from_source_lines"],
        "heading_reorders": repairs["top_heading_reordered"],
        "interleaved_merges": repairs["merge_interleaved_body_regions"],
        "encoding_suspect_pages": sum(
            "source_text_encoding_suspect" in q["flags"]
            for q in result["source_quality"]
        ),
        "annotations": result["annotations"],
    }
    return Outcome(
        id=sample.id,
        format=sample.format,
        status="completed_with_flags" if review else "completed",
        source_sha256=sample.sha256,
        pages=result["pages"],
        metrics=metrics,
        review=review,
        output="converted/" + sample.id,
        seconds=elapsed,
    )


def outcome_for_native(sample: Sample, result: dict, elapsed: float) -> Outcome:
    review = [ReviewFlag(kind="page_layout_and_semantics_not_fully_verified")]
    if result["automatic_numbering_nodes"]:
        review.append(
            ReviewFlag(
                kind="automatic_numbering_not_fully_rebuilt",
                context=str(result["automatic_numbering_nodes"]),
            )
        )
    if result["merged_origin_cells"]:
        review.append(ReviewFlag(kind="merged_and_nested_table_semantics"))
    if sample.format == "DOC":
        review.append(ReviewFlag(kind="legacy_doc_objects_not_fully_verified"))
    if result["text_comparison"]["missing_character_instances"]:
        review.append(ReviewFlag(kind="native_source_text_difference"))
    metrics = {
        k: result[k]
        for k in [
            "source_tables",
            "output_tables",
            "merged_origin_cells",
            "automatic_numbering_nodes",
            "native_image_nodes",
            "image_links_written",
            "extracted_assets",
        ]
    }
    metrics["source_character_retention_proxy"] = result["text_comparison"][
        "character_retention"
    ]
    return Outcome(
        id=sample.id,
        format=sample.format,
        status="completed_with_flags",
        source_sha256=sample.sha256,
        metrics=metrics,
        review=review,
        output="converted/" + sample.id,
        seconds=elapsed,
    )


@click.command()
@click.option(
    "--manifest",
    type=click.Path(exists=True, path_type=Path),
    default="fixtures/official-sources.json",
)
@click.option("--input-root", type=click.Path(path_type=Path), required=True)
@click.option("--output", type=click.Path(path_type=Path), required=True)
@click.option(
    "--model-cache", type=click.Path(exists=True, path_type=Path), default=None
)
@click.option(
    "--model-lock", type=click.Path(exists=True, path_type=Path), default=None
)
@click.option("--soffice", default="soffice", show_default=True)
@click.option("--previews/--no-previews", default=True, show_default=True)
@click.option(
    "--download",
    is_flag=True,
    help="Fetch missing inputs from official URLs and require snapshot hashes.",
)
@click.option("--offline/--allow-model-download", default=True, show_default=True)
@click.option("--ids", multiple=True, help="Restrict a smoke run to these source IDs.")
@click.option(
    "--resume",
    is_flag=True,
    help="Resume only when code, inputs, options, and model files match.",
)
def main(
    manifest: Path,
    input_root: Path,
    output: Path,
    model_cache: Path | None,
    model_lock: Path | None,
    soffice: str,
    previews: bool,
    download: bool,
    offline: bool,
    ids: tuple[str, ...],
    resume: bool,
) -> None:
    sources = SourceManifest.model_validate_json(manifest.read_text(encoding="utf-8"))
    if ids:
        known = {s.id for s in sources.samples}
        if not set(ids).issubset(known):
            raise click.ClickException("Unknown --ids value")
    samples = [s for s in sources.samples if not ids or s.id in ids]
    output = output.resolve()
    input_root = input_root.resolve()
    if output == input_root:
        raise click.ClickException("Output must differ from the input library")
    if output.exists() and any(output.iterdir()) and not resume:
        raise click.ClickException(
            "Use a new output directory, or --resume with a matching run"
        )
    output.mkdir(parents=True, exist_ok=True)
    if model_cache:
        model_cache = model_cache.resolve()
        os.environ["HF_HOME"] = str(model_cache)
    if offline:
        os.environ["HF_HUB_OFFLINE"] = "1"
        os.environ["TRANSFORMERS_OFFLINE"] = "1"
    os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
    lock = model_manifest(model_cache)
    if model_lock and json.loads(model_lock.read_text(encoding="utf-8")) != lock:
        raise click.ClickException("Model files differ from --model-lock")
    options = Options(
        input_root=input_root,
        output=output,
        model_cache=model_cache,
        soffice=soffice,
        previews=previews,
        download=download,
        offline=offline,
    )
    identity = {
        "implementation_hash": implementation_hash(),
        "python_version": platform.python_version(),
        "platform": platform.system() + " " + platform.machine(),
        "source_manifest_sha256": sha256(manifest),
        "source_ids": [s.id for s in samples],
        "previews": previews,
        "offline": offline,
        "model_files": lock,
        "versions": {
            p: version(p)
            for p in [
                "docling",
                "docling-core",
                "pypdfium2",
                "pdfplumber",
                "pypdf",
                "markdown-it-py",
                "torch",
            ]
        },
    }
    config_path = output / "run-identity.json"
    if (
        resume
        and config_path.exists()
        and json.loads(config_path.read_text(encoding="utf-8")) != identity
    ):
        raise click.ClickException(
            "Resume rejected: code, source manifest, options, model, or versions changed"
        )
    dump(config_path, identity)
    dump(output / "models.json", lock)
    converter = None
    if any(s.format == "PDF" for s in samples):
        # PDF is an optional route; native XML conversion does not need layout inference.
        from guarded_pdf import make_converter

        converter = make_converter()
    outcomes = []
    started = datetime.now(timezone.utc).isoformat()
    for index, sample in enumerate(samples, 1):
        dest = output / "converted" / sample.id
        dest.mkdir(parents=True, exist_ok=True)
        outcome_path = dest / "outcome.json"
        if resume and outcome_path.is_file():
            previous = Outcome.model_validate_json(
                outcome_path.read_text(encoding="utf-8")
            )
            if previous.status != "error":
                resolve_input(sample, options, dest)
                outcomes.append(previous)
                click.echo(f"RESUME {index}/{len(samples)} {sample.id}")
                continue
        start = time.monotonic()
        click.echo(f"START {index}/{len(samples)} {sample.id} {sample.format}")
        try:
            source = resolve_input(sample, options, dest)
            if sample.format == "PDF":
                from pdf_pipeline import convert_pdf

                result = convert_pdf(sample, source, dest, converter, previews)
                outcome = outcome_for_pdf(sample, result, time.monotonic() - start)
                # The large source-coordinate ledger stays in per-table files.
                dump(
                    dest / "audit.json",
                    {k: v for k, v in result.items() if k != "table_records"},
                )
            else:
                result = native_result(sample, source, dest, options)
                outcome = outcome_for_native(sample, result, time.monotonic() - start)
        except (
            Exception
        ) as exc:  # Batch error boundary: persist the failed file and continue.
            outcome = Outcome(
                id=sample.id,
                format=sample.format,
                status="error",
                source_sha256=sample.sha256,
                error=f"{type(exc).__name__}: {exc}",
                seconds=time.monotonic() - start,
            )
        dump(outcome_path, outcome.model_dump(mode="json"))
        outcomes.append(outcome)
        dump(output / "outcomes.json", [o.model_dump(mode="json") for o in outcomes])
        click.echo(
            f"DONE {index}/{len(samples)} {sample.id} {outcome.status} {outcome.seconds:.1f}s"
            + (" " + outcome.error if outcome.error else "")
        )
    dump(output / "outcomes.json", [o.model_dump(mode="json") for o in outcomes])
    run = {
        "started_utc": started,
        "finished_utc": datetime.now(timezone.utc).isoformat(),
        "documents": len(outcomes),
        "completed": sum(o.status != "error" for o in outcomes),
        "errors": sum(o.status == "error" for o in outcomes),
        "automatic_conversion": True,
        "browser_steps": 0,
        "cloud_llm_calls": 0,
        "manual_content_replacements": 0,
        "ocr_enabled": False,
        "layout_model_is_local_ml": True,
        "all_content_semantically_verified": False,
        "previews_generated_automatically": previews,
        "fresh_output_required_unless_resume": True,
        "metrics": dict(
            sum(
                (
                    Counter(
                        {
                            k: v
                            for k, v in o.metrics.items()
                            if isinstance(v, (int, float)) and not k.endswith("_proxy")
                        }
                    )
                    for o in outcomes
                ),
                Counter(),
            )
        ),
    }
    dump(output / "summary.json", run)
    proof = verify_outputs(sources, outcomes, output, previews)
    build_report(sources, outcomes, output)
    report_proof = verify_report(output)
    click.echo(json.dumps(run, ensure_ascii=False))
    if run["errors"]:
        raise SystemExit(2)
    if not proof["passed"] or not report_proof["passed"]:
        raise SystemExit(3)


if __name__ == "__main__":
    main()
