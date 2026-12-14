"""Command-line interface. Thin layer over the `clipforge` library."""

import logging
from typing import Annotated

import typer
from rich.console import Console
from rich.logging import RichHandler
from rich.table import Table

from clipforge import __version__, pipeline
from clipforge.config import get_settings
from clipforge.ffmpeg import FFmpegError
from clipforge.highlights import HighlightError
from clipforge.llm import ConfigError, RateLimitExhausted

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
        format="%(message)s",
        datefmt="[%X]",
        handlers=[RichHandler(console=console, show_path=False)],
    )
    for noisy in ("httpx", "httpx2", "httpcore", "openai", "anthropic"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


@app.command()
def run(
    source: Annotated[str, typer.Argument(help="YouTube/URL or path to a local video file.")],
    n: Annotated[int | None, typer.Option("--n", help="Number of clips to produce.")] = None,
    max_len: Annotated[
        float | None, typer.Option("--max-len", help="Maximum clip length in seconds.")
    ] = None,
    force: Annotated[bool, typer.Option("--force", help="Re-run stages even if cached.")] = False,
    no_reframe: Annotated[
        bool, typer.Option("--no-reframe", help="Keep the original aspect ratio.")
    ] = False,
    no_captions: Annotated[
        bool, typer.Option("--no-captions", help="Skip burning in captions.")
    ] = False,
    job_id: Annotated[
        str | None,
        typer.Option("--job-id", help="Use this job id instead of one derived from SOURCE."),
    ] = None,
) -> None:
    """Run the pipeline on SOURCE: ingest → transcribe → highlights → cut → reframe → captions."""
    settings = get_settings()
    if no_captions or no_reframe:
        settings = settings.model_copy(
            update={"captions_enabled": not no_captions, "reframe_enabled": not no_reframe}
        )
    try:
        result = pipeline.run(
            source, n=n, max_len=max_len, force=force, job_id=job_id, settings=settings
        )
    except (
        ConfigError,
        HighlightError,
        RateLimitExhausted,
        FFmpegError,
        FileNotFoundError,
        ValueError,
    ) as e:
        console.print(f"[bold red]Error:[/bold red] {e}")
        raise typer.Exit(code=1) from e

    table = Table(title=f"Job {result.job_id}: {len(result.clips)} clips")
    table.add_column("#", justify="right")
    table.add_column("Score", justify="right")
    table.add_column("Span")
    table.add_column("Len", justify="right")
    table.add_column("Title")
    for c in result.clips:
        table.add_row(
            str(c.index),
            f"{c.highlight.score:.0f}",
            f"{c.start:.1f}-{c.end:.1f}",
            f"{c.duration:.1f}s",
            c.highlight.title,
        )
    console.print(table)
    console.print(f"Clips in [bold]{result.job_dir / 'clips'}[/bold]")
    stages = ", ".join(f"{k} {v:.1f}s" for k, v in result.timings.items())
    console.print(f"[dim]{stages}[/dim]")
