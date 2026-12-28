"""Download the exact public model revisions and verify each required file."""

import json
from pathlib import Path

import click
from huggingface_hub import snapshot_download
from io_utils import sha256


@click.command()
@click.option("--cache", type=click.Path(path_type=Path), required=True)
@click.option(
    "--lock",
    "lock_path",
    type=click.Path(exists=True, path_type=Path),
    default="fixtures/model-lock.json",
)
def main(cache: Path, lock_path: Path) -> None:
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    for repository in lock["repositories"]:
        name = repository["repository"].removeprefix("models--").replace("--", "/")
        snapshot = Path(
            snapshot_download(
                repo_id=name,
                revision=repository["revision"],
                cache_dir=cache / "hub",
                allow_patterns=[f["path"] for f in repository["files"]],
            )
        )
        for record in repository["files"]:
            if sha256(snapshot / record["path"]) != record["sha256"]:
                raise click.ClickException("Model hash mismatch: " + record["path"])
        ref = cache / "hub" / repository["repository"] / "refs" / repository["ref"]
        ref.parent.mkdir(parents=True, exist_ok=True)
        ref.write_text(repository["revision"], encoding="utf-8")
        click.echo("VERIFIED " + name + " " + repository["revision"])


if __name__ == "__main__":
    main()
