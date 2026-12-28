"""Bundle source code, fixtures, tests, and docs without original government files."""

import zipfile
from pathlib import Path

import click


@click.command()
@click.option("--output", type=click.Path(path_type=Path), required=True)
def main(output: Path) -> None:
    root = Path(__file__).resolve().parent
    allowed = {".py", ".js", ".json", ".csv", ".md", ".txt"}
    files = [
        p
        for p in root.rglob("*")
        if p.is_file()
        and p.suffix in allowed
        and not any(
            part in {"__pycache__", ".venv", "outputs", "originals", "distribution"}
            for part in p.relative_to(root).parts
        )
    ]
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(files):
            archive.write(
                path, Path("government_policy_plans") / path.relative_to(root)
            )
    click.echo(f"Bundled {len(files)} files: {output}")


if __name__ == "__main__":
    main()
