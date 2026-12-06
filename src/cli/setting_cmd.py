"""CLI Subcommands for System Settings Management."""

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from typing import Optional

from src.ai.gemini_service import GeminiService
from src.db.repository import SettingRepository

app = typer.Typer(help="Manage application settings (container storage path, Gemini API Key, CRM URL, contact info).")
console = Console()


@app.command("list")
def list_settings():
    """List all application settings."""
    settings = SettingRepository.list_all()
    table = Table(title="Application Settings", show_lines=True)
    table.add_column("Setting Name", style="cyan", no_wrap=True)
    table.add_column("Value", style="magenta")
    table.add_column("Updated At", style="yellow")

    for s in settings:
        val = s["value"] or ""
        # Mask sensitive keys like API keys in list view
        if "key" in s["name"].lower() and len(val) > 8:
            display_val = val[:4] + "..." + val[-4:]
        else:
            display_val = val or "-"

        table.add_row(s["name"], display_val, str(s["updated_at"]))

    console.print(table)


@app.command("set")
def set_setting(
    name: str = typer.Option(..., help="Setting name (e.g. container, gemini_api_key, crm_server_url, redroid_adb_host)"),
    value: str = typer.Option(..., help="Setting string value"),
):
    """Set or update a configuration setting."""
    SettingRepository.set(name, value)
    console.print(f"[bold green]Successfully updated setting '{name}'![/bold green]")


@app.command("get")
def get_setting(name: str):
    """Get value of a specific setting by name."""
    val = SettingRepository.get(name)
    console.print(f"[cyan]{name}[/cyan] = [yellow]{val}[/yellow]")


@app.command("ai-models")
def list_ai_models(
    refresh: bool = typer.Option(False, "--refresh", help="Force refresh model list from Google Gemini API"),
):
    """List available Gemini AI models from live API (with curated fallback)."""
    gemini = GeminiService()
    catalog = gemini.get_models_catalog(force_refresh=refresh)
    items = catalog["items"]

    table = Table(
        title=f"Available Gemini Models ({catalog['source']} | Primary: {gemini.get_primary_model()})",
        show_lines=False,
    )
    table.add_column("Group", style="cyan", no_wrap=True)
    table.add_column("Model ID", style="green", no_wrap=True)
    table.add_column("Display Name", style="white")

    for item in items:
        table.add_row(item.get("group", "-"), item.get("id", "-"), item.get("display_name", "-"))

    console.print(table)
    if catalog.get("error"):
        console.print(f"[yellow]Note: {catalog['error']}[/yellow]")


@app.command("test-ai")
def test_ai(
    model: Optional[str] = typer.Option(None, "--model", help="Override model ID (defaults to setting gemini_model)"),
    rental: bool = typer.Option(True, "--rental/--sale", help="Test with rental or sale real-estate listing"),
):
    """Test Gemini AI listing rewrite using configured API key and model."""
    gemini = GeminiService()
    res = gemini.test_connection(model_override=model, is_rental=rental)
    status_str = "[bold green]OK[/bold green]" if res["ok"] else "[bold red]FAILED[/bold red]"
    fb_str = " [yellow](fallback triggered)[/yellow]" if res.get("fallback_triggered") else ""
    body = (
        f"Status: {status_str}{fb_str}\n"
        f"Model Used: [cyan]{res['model_used']}[/cyan] | Latency: [magenta]{res['latency_ms']} ms[/magenta]\n"
        f"Title ({len(res['sample_title'])} chars): [bold]{res['sample_title']}[/bold]\n\n"
        f"{res['sample_description']}"
    )
    if res.get("error"):
        body += f"\n\n[red]Error: {res['error']}[/red]"
    console.print(Panel(body, title="Gemini AI Test Result", border_style="green" if res["ok"] else "red"))
