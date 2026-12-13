"""Command-line interface. Thin layer over the `clipforge` library."""

import logging
from typing import Annotated

import typer
from rich.console import Console

from clipforge import __version__
from clipforge.config import get_settings

app = typer.Typer(
    name="clipforge",
    help="Turn long videos into vertical, captioned short clips.",
    no_args_is_help=True,
    add_completion=False,
)
console = Console()


def _version_callback(value: bool) -> None:
    if value:
        console.print(f"clipforge {__version__}")
        raise typer.Exit()


@app.callback()
def main(
    verbose: Annotated[bool, typer.Option("--verbose", "-v", help="Debug logging.")] = False,
    version: Annotated[
        bool,
        typer.Option("--version", callback=_version_callback, is_eager=True, help="Show version."),
    ] = False,
) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


@app.command()
def run(
    source: Annotated[str, typer.Argument(help="YouTube/URL or path to a local video file.")],
    n: Annotated[int | None, typer.Option("--n", help="Number of clips to produce.")] = None,
    max_len: Annotated[
        float | None, typer.Option("--max-len", help="Maximum clip length in seconds.")
    ] = None,
    force: Annotated[bool, typer.Option("--force", help="Re-run stages even if cached.")] = False,
) -> None:
    """Run the full pipeline on SOURCE."""
    settings = get_settings()
    n = n or settings.num_clips
    max_len = max_len or settings.max_clip_len
    console.print(
        f"[yellow]Pipeline not implemented yet (Phase 1).[/yellow] "
        f"source={source!r} n={n} max_len={max_len} force={force}"
    )
    raise typer.Exit(code=1)
