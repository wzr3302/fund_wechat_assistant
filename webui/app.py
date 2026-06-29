#!/usr/bin/env python3
"""基金投研助手 - Web UI

在浏览器中管理持仓、查看报告、生成投研分析。
Usage: python webui/app.py [--port PORT] [--config CONFIG_PATH]
"""

import argparse
import csv
import io
import os
import sys
import datetime as dt
from pathlib import Path
from typing import Any, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

try:
    from flask import (
        Flask, render_template, request, redirect, url_for,
        jsonify, flash, current_app,
    )
except ImportError:
    print("需要 Flask。请运行: pip install flask")
    sys.exit(1)

import fund_assistant as fa

HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parent
DEFAULT_CONFIG = PROJECT_ROOT / "config.json"

app = Flask(__name__)
app.secret_key = os.urandom(16).hex()


# ---------------------------------------------------------------------------
# Jinja2 filters & context
# ---------------------------------------------------------------------------

@app.template_filter("money")
def _jinja_money(value):
    if value is None:
        return "\u2014"
    sign = "-" if value < 0 else ""
    v = abs(value)
    if v >= 100_000_000:
        return f"{sign}{v / 100_000_000:.2f}\u4ebf"
    if v >= 10_000:
        return f"{sign}{v / 10_000:.2f}\u4e07"
    return f"{sign}{v:.2f}"


@app.template_filter("pct")
def _jinja_pct(value):
    if value is None:
        return "\u2014"
    return f"{value * 100:+.2f}%"


@app.context_processor
def _jinja_globals():
    return {"now": dt.datetime.now}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _get_config() -> tuple[dict, Path]:
    cfg_path = Path(current_app.config.get("CONFIG_PATH", DEFAULT_CONFIG)).resolve()
    return fa.load_config(cfg_path), cfg_path


CSV_FIELDS = [
    "account", "fund_code", "fund_name", "board",
    "shares", "cost_amount", "cost_nav", "current_nav",
    "stop_loss_pct", "take_profit_pct",
]


def _read_csv_rows(config: dict, config_path: Path) -> list[dict]:
    csv_path = fa.resolve_path(config_path, config.get("paths", {}).get("holdings_csv", "holdings.csv"))
    if not csv_path.exists():
        return []
    with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def _write_csv_rows(config: dict, config_path: Path, rows: list[dict]) -> None:
    csv_path = fa.resolve_path(config_path, config.get("paths", {}).get("holdings_csv", "holdings.csv"))
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        writer.writeheader()
        writer.writerows(rows)


def _get_reports(config: dict, config_path: Path) -> list[dict]:
    report_dir = fa.resolve_path(config_path, config.get("paths", {}).get("report_dir", "reports"))
    if not report_dir.exists():
        return []
    reports = []
    for f in sorted(report_dir.glob("*.md"), reverse=True):
        name = f.stem
        parts = name.split("_", 2)
        reports.append({
            "filename": f.name,
            "date": parts[0] if len(parts) > 0 else "",
            "time": parts[1] if len(parts) > 1 else "",
            "slot": parts[2] if len(parts) > 2 else "",
            "slot_label": fa.SLOT_NAMES.get(parts[2] if len(parts) > 2 else "", "\u672a\u77e5"),
            "filesize": f.stat().st_size,
        })
    return reports


def _md_to_html(text: str) -> str:
    import html as htmlmod
    lines = text.split("\n")
    out: list[str] = []
    in_table = False
    for line in lines:
        if line.startswith("## ") or line.startswith("# "):
            if in_table:
                out.append("</tbody></table>")
                in_table = False
            level = 1 if line.startswith("# ") else 2
            out.append(f"<h{level}>{htmlmod.escape(line[level+1:])}</h{level}>")
        elif line.startswith("|") and line.endswith("|"):
            cells = [c.strip() for c in line.split("|")[1:-1]]
            if not in_table:
                out.append('<div class="md-table-wrap"><table><thead><tr>')
                for cell in cells:
                    out.append(f"<th>{htmlmod.escape(cell)}</th>")
                out.append("</tr></thead><tbody>")
                in_table = True
            elif all(c.startswith("---") for c in cells if c):
                continue
            else:
                out.append("<tr>")
                for cell in cells:
                    out.append(f"<td>{htmlmod.escape(cell)}</td>")
                out.append("</tr>")
        elif line.startswith("|---") or line.startswith("| ---"):
            continue
        else:
            if in_table:
                out.append("</tbody></table></div>")
                in_table = False
            if line.startswith("> "):
                out.append(f"<blockquote>{htmlmod.escape(line[2:])}</blockquote>")
            elif line.startswith("- "):
                out.append(f"<li>{htmlmod.escape(line[2:])}</li>")
            elif line.strip() == "":
                out.append("<br>")
            else:
                out.append(f"<p>{htmlmod.escape(line)}</p>")
    if in_table:
        out.append("</tbody></table></div>")
    return "\n".join(out)


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@app.route("/")
def dashboard():
    config, config_path = _get_config()
    try:
        holdings_raw = fa.load_holdings(config, config_path)
    except FileNotFoundError:
        holdings_raw = []
    http = fa.HttpClient(
        timeout=int(config.get("data", {}).get("timeout_seconds", 6)),
        offline=config.get("data", {}).get("offline", False),
    )
    em = fa.EastMoneyProvider(http)
    estimates = em.fund_estimates([h.fund_code for h in holdings_raw])
    enriched = fa.enrich_holdings(config, holdings_raw, estimates)
    summary = fa.portfolio_summary(enriched) if enriched else {}
    reports = _get_reports(config, config_path)[:6]
    boards = {}
    for item in enriched:
        b = item.base.board or "\u672a\u5206\u7c7b"
        boards.setdefault(b, {"name": b, "cost": 0, "value": 0, "count": 0})
        boards[b]["cost"] += item.base.cost_amount
        boards[b]["value"] += item.current_amount
        boards[b]["count"] += 1
    board_list = sorted(boards.values(), key=lambda x: x["value"], reverse=True)
    return render_template(
        "dashboard.html",
        holdings=enriched[:12],
        summary=summary,
        reports=reports,
        board_list=board_list,
        http_errors=http.errors,
    )


@app.route("/holdings")
def holdings_list():
    config, config_path = _get_config()
    rows = _read_csv_rows(config, config_path)
    return render_template("holdings.html", rows=rows, fields=CSV_FIELDS)


def _save_holding_from_form(config, config_path, idx=None):
    rows = _read_csv_rows(config, config_path)
    row = {
        "account": request.form.get("account", "").strip() or "\u9ed8\u8ba4\u8d26\u6237",
        "fund_code": request.form.get("fund_code", "").strip().zfill(6),
        "fund_name": request.form.get("fund_name", "").strip(),
        "board": request.form.get("board", "").strip() or "\u672a\u5206\u7c7b",
        "shares": request.form.get("shares", "").strip(),
        "cost_amount": request.form.get("cost_amount", "0").strip(),
        "cost_nav": request.form.get("cost_nav", "").strip(),
        "current_nav": request.form.get("current_nav", "").strip(),
        "stop_loss_pct": request.form.get("stop_loss_pct", "").strip(),
        "take_profit_pct": request.form.get("take_profit_pct", "").strip(),
    }
    if not row["fund_code"] or row["fund_code"] == "000000":
        flash("\u8bf7\u8f93\u5165\u6709\u6548\u7684\u57fa\u91d1\u4ee3\u7801", "error")
        return False
    if not row["fund_name"]:
        flash("\u8bf7\u8f93\u5165\u57fa\u91d1\u540d\u79f0", "error")
        return False
    if idx is not None and 0 <= idx < len(rows):
        rows[idx] = row
        flash("\u6301\u4ed3\u5df2\u66f4\u65b0", "success")
    else:
        rows.append(row)
        flash("\u6301\u4ed3\u5df2\u6dfb\u52a0", "success")
    _write_csv_rows(config, config_path, rows)
    return True


@app.route("/holdings/add", methods=["GET", "POST"])
def holdings_add():
    config, config_path = _get_config()
    boards = [b.get("name", "") for b in config.get("boards", [])]
    if request.method == "POST":
        if _save_holding_from_form(config, config_path, idx=None):
            return redirect(url_for("holdings_list"))
    return render_template("holdings_form.html", holding=None, idx=None, boards=boards)


@app.route("/holdings/edit/<int:idx>", methods=["GET", "POST"])
def holdings_edit(idx):
    config, config_path = _get_config()
    rows = _read_csv_rows(config, config_path)
    if idx < 0 or idx >= len(rows):
        flash("\u6301\u4ed3\u4e0d\u5b58\u5728", "error")
        return redirect(url_for("holdings_list"))
    boards = [b.get("name", "") for b in config.get("boards", [])]
    if request.method == "POST":
        if _save_holding_from_form(config, config_path, idx):
            return redirect(url_for("holdings_list"))
    return render_template("holdings_form.html", holding=rows[idx], idx=idx, boards=boards)


@app.route("/holdings/delete/<int:idx>")
def holdings_delete(idx):
    config, config_path = _get_config()
    rows = _read_csv_rows(config, config_path)
    if 0 <= idx < len(rows):
        deleted = rows.pop(idx)
        _write_csv_rows(config, config_path, rows)
        flash(f"\u5df2\u5220\u9664 {deleted.get('fund_name', '')}({deleted.get('fund_code', '')})", "success")
    return redirect(url_for("holdings_list"))


@app.route("/reports")
def reports_list():
    config, config_path = _get_config()
    reports = _get_reports(config, config_path)
    return render_template("reports.html", reports=reports)


@app.route("/reports/<path:filename>")
def report_view(filename):
    config, config_path = _get_config()
    report_dir = fa.resolve_path(config_path, config.get("paths", {}).get("report_dir", "reports"))
    filepath = report_dir / filename
    if not filepath.exists():
        return "\u62a5\u544a\u4e0d\u5b58\u5728", 404
    content = filepath.read_text(encoding="utf-8")
    html_content = _md_to_html(content)
    return render_template("report_detail.html", filename=filename, content=content, html_content=html_content)


@app.route("/run/<slot>")
def run_report(slot):
    if slot not in fa.SLOT_NAMES:
        flash(f"\u672a\u77e5\u62a5\u544a\u65f6\u6bb5: {slot}", "error")
        return redirect(url_for("dashboard"))
    try:
        config, config_path = _get_config()
        ctx = fa.build_context(config, config_path, slot)
        report = fa.render_report(ctx)
        report_path = fa.save_report(config, config_path, slot, report)
        flash(f"{fa.SLOT_NAMES[slot]} \u62a5\u544a\u5df2\u751f\u6210", "success")
        return redirect(url_for("report_view", filename=report_path.name))
    except Exception as exc:
        flash(f"\u62a5\u544a\u751f\u6210\u5931\u8d25: {exc}", "error")
        return redirect(url_for("dashboard"))


@app.route("/config")
def config_view():
    config, config_path = _get_config()
    config_str = io.StringIO()
    json.dump(config, config_str, ensure_ascii=False, indent=2)
    return render_template("config.html", config_json=config_str.getvalue(), config_path=str(config_path))


@app.route("/api/holdings")
def api_holdings():
    config, config_path = _get_config()
    try:
        holdings_raw = fa.load_holdings(config, config_path)
    except FileNotFoundError:
        return jsonify([])
    http = fa.HttpClient(timeout=6)
    em = fa.EastMoneyProvider(http)
    estimates = em.fund_estimates([h.fund_code for h in holdings_raw])
    enriched = fa.enrich_holdings(config, holdings_raw, estimates)
    data = []
    for item in enriched:
        data.append({
            "account": item.base.account,
            "fund_code": item.base.fund_code,
            "fund_name": item.base.fund_name,
            "board": item.base.board,
            "shares": item.base.shares,
            "cost_amount": item.base.cost_amount,
            "cost_nav": item.base.cost_nav,
            "current_nav": item.nav,
            "current_amount": round(item.current_amount, 2),
            "pnl": round(item.pnl, 2),
            "pnl_pct": item.pnl_pct,
            "action_tag": item.action_tag,
        })
    return jsonify(data)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="\u57fa\u91d1\u6295\u7814\u52a9\u624b - Web UI")
    parser.add_argument("--port", type=int, default=5000, help="\u76d1\u542c\u7aef\u53e3 (\u9ed8\u8ba4: 5000)")
    parser.add_argument("--host", default="127.0.0.1", help="\u76d1\u542c\u5730\u5740 (\u9ed8\u8ba4: 127.0.0.1)")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG), help=f"\u914d\u7f6e\u6587\u4ef6\u8def\u5f84 (\u9ed8\u8ba4: {DEFAULT_CONFIG})")
    parser.add_argument("--debug", action="store_true", help="\u8c03\u8bd5\u6a21\u5f0f")
    args = parser.parse_args()
    app.config["CONFIG_PATH"] = args.config
    print(f"\n  [Fund] \u57fa\u91d1\u6295\u7814\u52a9\u624b - Web UI")
    print(f"  \u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500")
    print(f"  \u5730\u5740: http://{args.host}:{args.port}")
    print(f"  \u914d\u7f6e: {args.config}")
    print(f"  \u6309 Ctrl+C \u505c\u6b62\n")
    app.run(host=args.host, port=args.port, debug=args.debug, use_reloader=False)


if __name__ == "__main__":
    main()
