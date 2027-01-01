"""Self-contained HTML report and machine-readable output files.

Nothing here depends on the clock or the machine, so equal inputs give byte-identical files.
"""

from __future__ import annotations

import csv
import json
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass, fields
from datetime import datetime
from decimal import Decimal, localcontext
from enum import Enum
from html import escape
from pathlib import Path
from typing import Any

from honest_bt.data import canonical
from honest_bt.engine import BacktestResult, engine_context
from honest_bt.metrics import Metrics, compute_metrics, drawdowns
from honest_bt.orders import Order, RoundTrip

TRADE_COLUMNS = ("trade_id", "symbol", "side", "qty", "price", "ts", "commission")
_W, _H, _LEFT, _RIGHT, _TOP, _BOTTOM = 960, 260, 76, 16, 14, 26
_BUCKETS = 500


@dataclass(frozen=True, slots=True)
class Table:
    """An extra table for the report, e.g. walk-forward windows."""

    title: str
    header: Sequence[str]
    rows: Sequence[Sequence[str]]


def _text(value: Any) -> str:
    """Stable text form; at most 12 decimals, no trailing zeros, no exponent."""
    if value is None:
        return ""
    if isinstance(value, Enum):
        return str(value.value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Decimal):
        with localcontext(engine_context()):
            _, _, exponent = value.as_tuple()
            if isinstance(exponent, int) and exponent < -12:
                value = value.quantize(Decimal("1e-12"))
            return format(canonical(value), "f")
    return str(value)


def _write_csv(path: Path, header: Sequence[str], rows: Iterable[Sequence[Any]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(header)
        writer.writerows([_text(v) for v in row] for row in rows)


def write_outputs(
    directory: str | Path,
    result: BacktestResult,
    metrics: Metrics | None = None,
    *,
    title: str = "Backtest",
    variants_tried: int | None = None,
    notes: Sequence[str] = (),
    tables: Sequence[Table] = (),
) -> Path:
    """Write report.html, summary.json and four CSV files. Returns the report path.

    trades.csv holds executions in the shared Trades format. Costs per execution and round
    trips are in the other files.
    """
    out = Path(directory)
    out.mkdir(parents=True, exist_ok=True)
    metrics = metrics or compute_metrics(result)
    _write_csv(
        out / "trades.csv",
        TRADE_COLUMNS,
        ([getattr(t, c) for c in TRADE_COLUMNS] for t in result.trades),
    )
    _write_csv(out / "round_trips.csv", RoundTrip._fields, _all_trips(result))
    _write_csv(out / "orders.csv", Order._fields, result.orders)
    _write_csv(out / "equity.csv", ("ts", "equity", "cash", "position", "close"), result.equity)
    summary = {
        "title": title,
        "symbol": result.symbol,
        "data_fingerprint": result.data_fingerprint,
        "variants_tried": variants_tried,
        "ruined_at": result.ruined_at,
        "config": asdict(result.config),
        "metrics": asdict(metrics),
        "notes": list(notes),
    }
    text = json.dumps(summary, indent=2, default=_text, ensure_ascii=False)
    (out / "summary.json").write_text(text + "\n", encoding="utf-8", newline="\n")
    report = out / "report.html"
    html = render_report(
        result, metrics, title=title, variants_tried=variants_tried, notes=notes, tables=tables
    )
    report.write_text(html, encoding="utf-8", newline="\n")
    return report


def _all_trips(result: BacktestResult) -> list[RoundTrip]:
    return [*result.round_trips, *([result.open_position] if result.open_position else [])]


# --------------------------------------------------------------------------- formatting


def _num(value: Decimal | None, places: int = 2) -> str:
    return "n/a" if value is None else f"{value:,.{places}f}"


def _pct(value: Decimal | None) -> str:
    return "n/a" if value is None else f"{value * 100:.2f}%"


def _when(ts: datetime | None) -> str:
    return "open" if ts is None else ts.strftime("%Y-%m-%d %H:%M")


def metric_rows(metrics: Metrics) -> list[tuple[str, str]]:
    """Label and formatted value, in report order. Also used by the command line."""
    return [
        ("Net return", _pct(metrics.net_return)),
        ("Net profit", _num(metrics.net_profit)),
        ("Max drawdown", _pct(metrics.max_drawdown)),
        ("Sharpe", _num(metrics.sharpe)),
        ("Sortino", _num(metrics.sortino)),
        ("Profit factor", _num(metrics.profit_factor)),
        ("Win rate", _pct(metrics.win_rate)),
        ("Closed trades", str(metrics.trade_count)),
        ("Exposure", _pct(metrics.exposure)),
        ("Max leverage", _num(metrics.max_leverage)),
        ("Commission", _num(metrics.total_commission)),
        ("Spread cost", _num(metrics.total_spread)),
        ("Slippage cost", _num(metrics.total_slippage)),
        ("Financing", _num(metrics.total_financing)),
    ]


# --------------------------------------------------------------------------- charts


def _sample(values: Sequence[Decimal]) -> list[int]:
    """Indices to draw: all, or the minimum and maximum of each bucket so no spike is lost."""
    n = len(values)
    if n <= 2 * _BUCKETS:
        return list(range(n))
    keep = {0, n - 1}
    for b in range(_BUCKETS):
        block = range(b * n // _BUCKETS, (b + 1) * n // _BUCKETS)
        keep.add(min(block, key=lambda i: values[i]))
        keep.add(max(block, key=lambda i: values[i]))
    return sorted(keep)


def _ticks(low: Decimal, high: Decimal) -> list[Decimal]:
    raw = (high - low) / 4
    magnitude = Decimal(10) ** raw.adjusted()
    step = next(m * magnitude for m in (1, 2, 5, 10) if m * magnitude >= raw)
    first = (low / step).to_integral_value(rounding="ROUND_CEILING")
    ticks = []
    while first * step <= high:
        ticks.append(first * step)
        first += 1
    return ticks


def _chart(
    name: str, times: Sequence[datetime], values: Sequence[Decimal], percent: bool, area: bool
) -> str:
    """One line chart. A single series, so the title names it and there is no legend."""
    low, high = min(values), max(values)
    if low == high:
        low, high = low - 1, high + 1
    if not area:
        pad = (high - low) / 20
        low, high = low - pad, high + pad
    width, height = _W - _LEFT - _RIGHT, _H - _TOP - _BOTTOM
    last = max(len(values) - 1, 1)

    def x(i: int) -> str:
        return f"{_LEFT + Decimal(i) * width / last:.1f}"

    def y(value: Decimal) -> str:
        return f"{_TOP + (high - value) * height / (high - low):.1f}"

    def label(value: Decimal) -> str:
        return f"{value * 100:.2f}%" if percent else f"{value:,.2f}"

    keep = _sample(values)
    points = [(x(i), y(values[i])) for i in keep]
    line = "M" + "L".join(f"{a},{b}" for a, b in points)
    marks = []
    for tick in _ticks(low, high):
        ty = y(tick)
        marks.append(
            f'<line class="grid" x1="{_LEFT}" x2="{_W - _RIGHT}" y1="{ty}" y2="{ty}"/>'
            f'<text x="{_LEFT - 8}" y="{ty}" dy="4" text-anchor="end">{label(tick)}</text>'
        )
    for i, anchor in ((0, "start"), (last // 2, "middle"), (len(values) - 1, "end")):
        marks.append(
            f'<text x="{x(i)}" y="{_H - 6}" text-anchor="{anchor}">{times[i]:%Y-%m-%d}</text>'
        )
    fill = ""
    if area:
        base = y(Decimal(0))
        fill = f'<path class="area" d="{line}L{points[-1][0]},{base}L{points[0][0]},{base}Z"/>'
    data = json.dumps(
        [[float(a), float(b), _when(times[i]), label(values[i])]
         for (a, b), i in zip(points, keep, strict=True)],
        separators=(",", ":"),
    )  # fmt: skip
    return (
        f'<figure><figcaption>{escape(name)}</figcaption><div class="plot">'
        f'<svg viewBox="0 0 {_W} {_H}" role="img" aria-label="{escape(name)}" tabindex="0">'
        f'{"".join(marks)}{fill}<path class="line" d="{line}"/>'
        f'<line class="cross" y1="{_TOP}" y2="{_H - _BOTTOM}" visibility="hidden"/>'
        f'<circle class="dot" r="4" visibility="hidden"/></svg>'
        f'<div class="tip" hidden><b></b><span></span></div>'
        f'<script type="application/json">{data}</script></div></figure>'
    )


_CSS = """
:root{color-scheme:light;--page:#f6f6f6;--card:#fff;--ink:#191919;--muted:#666;--rule:#e4e4e4;
--series:#257de0}
@media(prefers-color-scheme:dark){:root{color-scheme:dark;--page:#101010;--card:#191919;
--ink:#efefef;--muted:#9c9c9c;--rule:#333;--series:#338ced}}
body{margin:0;background:var(--page);color:var(--ink);font:15px/1.5 system-ui,sans-serif}
main{max-width:1040px;margin:auto;padding:24px 16px}
h1{font-size:24px;margin:0}h2{font-size:17px;margin:28px 0 8px}
p,li,dt{color:var(--muted)}p{margin:4px 0}code{overflow-wrap:anywhere}
dl{display:grid;grid-template-columns:repeat(auto-fill,minmax(138px,1fr));gap:8px;margin:18px 0}
dl div,figure,.scroll{background:var(--card);border:1px solid var(--rule);border-radius:8px}
dl div{padding:10px 12px}dt{font-size:13px}dd{margin:0;font-size:19px;font-weight:600}
figure{margin:12px 0;padding:12px}figcaption{font-weight:600}.plot{position:relative}
svg{display:block;width:100%;height:auto}svg text{fill:var(--muted);font-size:12px}
.grid{stroke:var(--rule)}.line{fill:none;stroke:var(--series);stroke-width:2;
stroke-linejoin:round}.area{fill:var(--series);opacity:.15}.cross{stroke:var(--muted)}
.dot{fill:var(--series);stroke:var(--card);stroke-width:2}
.tip{position:absolute;top:0;pointer-events:none;background:var(--card);padding:4px 8px;
border:1px solid var(--rule);border-radius:6px;white-space:nowrap;font-size:13px}
.tip[hidden]{display:none}.tip b{display:block}.tip span{color:var(--muted)}
.scroll{overflow:auto;max-height:560px}table{border-collapse:collapse;width:100%;font-size:13px}
th,td{padding:5px 10px;text-align:right;white-space:nowrap;border-bottom:1px solid var(--rule);
font-variant-numeric:tabular-nums}th{position:sticky;top:0;background:var(--card)}
th:first-child,td:first-child{text-align:left}
"""

_JS = """
for(const plot of document.querySelectorAll('.plot')){
 const svg=plot.querySelector('svg'),tip=plot.querySelector('.tip'),
 cross=plot.querySelector('.cross'),dot=plot.querySelector('.dot'),
 pts=JSON.parse(plot.querySelector('script').textContent);let at=pts.length-1;
 const show=i=>{at=Math.max(0,Math.min(pts.length-1,i));const[x,y,when,value]=pts[at];
  cross.setAttribute('x1',x);cross.setAttribute('x2',x);dot.setAttribute('cx',x);
  dot.setAttribute('cy',y);cross.setAttribute('visibility','visible');
  dot.setAttribute('visibility','visible');tip.hidden=false;
  tip.querySelector('b').textContent=value;tip.querySelector('span').textContent=when;
  const px=x/VIEW*plot.clientWidth,w=tip.offsetWidth;
  tip.style.left=(px+w+12>plot.clientWidth?px-w-12:px+12)+'px'};
 const hide=()=>{tip.hidden=true;cross.setAttribute('visibility','hidden');
  dot.setAttribute('visibility','hidden')};
 svg.addEventListener('pointermove',e=>{const r=svg.getBoundingClientRect(),
  x=(e.clientX-r.left)/r.width*VIEW;let b=0;
  pts.forEach((p,i)=>{if(Math.abs(p[0]-x)<Math.abs(pts[b][0]-x))b=i});show(b)});
 svg.addEventListener('pointerleave',hide);svg.addEventListener('blur',hide);
 svg.addEventListener('focus',()=>show(at));
 svg.addEventListener('keydown',e=>{const d={ArrowLeft:-1,ArrowRight:1}[e.key];
  if(d){e.preventDefault();show(at+d)}})}
""".replace("VIEW", str(_W))


def _table(header: Sequence[str], rows: Iterable[Sequence[str]]) -> str:
    head = "".join(f"<th>{escape(h)}</th>" for h in header)
    body = "\n".join(
        "<tr>" + "".join(f"<td>{escape(cell)}</td>" for cell in row) + "</tr>" for row in rows
    )
    return (
        f'<div class="scroll" tabindex="0"><table><thead><tr>{head}</tr></thead>'
        f"<tbody>{body}</tbody></table></div>"
    )


def render_report(
    result: BacktestResult,
    metrics: Metrics | None = None,
    *,
    title: str = "Backtest",
    variants_tried: int | None = None,
    notes: Sequence[str] = (),
    tables: Sequence[Table] = (),
) -> str:
    """One HTML file with inline CSS, SVG and script. It loads nothing from the network."""
    if not result.equity:
        raise ValueError("the run has no equity points to report")
    metrics = metrics or compute_metrics(result)
    with localcontext(engine_context()):
        times = [p.ts for p in result.equity]
        values = [p.equity for p in result.equity]
        falls = [-d for d in drawdowns(values, result.config.initial_cash)]
        charts = _chart("Equity at bar close", times, values, percent=False, area=False)
        charts += _chart("Drawdown from peak", times, falls, percent=True, area=True)

    tried = (
        "not recorded"
        if variants_tried is None
        else f"{variants_tried:,} (the more variants, the more likely the best one is luck)"
    )
    warnings = list(notes)
    if result.ruined_at:
        warnings.insert(0, f"Equity reached zero at {_when(result.ruined_at)}; the run stopped.")
    if result.open_position:
        warnings.append(
            "A position is still open. It is marked at the last close without exit costs and is "
            "not counted in the trade statistics."
        )
    costs = result.config.costs
    settings = [
        ("initial_cash", _text(result.config.initial_cash)),
        ("contract_multiplier", _text(result.config.contract_multiplier)),
        ("flatten_at_end", str(result.config.flatten_at_end)),
        *((f.name, _text(getattr(costs, f.name))) for f in fields(costs)),
        ("periods_per_year", _num(metrics.periods_per_year)),
    ]
    trip_rows = [
        (
            str(number),
            t.direction,
            _when(t.entry_ts),
            _when(t.exit_ts),
            _text(t.max_qty),
            _num(t.avg_entry_price, 4),
            _num(t.avg_exit_price, 4),
            _num(t.gross_pnl),
            _num(t.commission),
            _num(t.financing),
            _num(t.net_pnl),
            f"{t.entry_reason.value} / {t.exit_reason.value if t.exit_reason else 'open'}",
        )
        for number, t in enumerate(_all_trips(result), start=1)
    ]
    trip_header = (
        "#", "Direction", "Entry (UTC)", "Exit (UTC)", "Max qty", "Avg entry", "Avg exit",
        "Gross PnL", "Commission", "Financing", "Net PnL", "Entry / exit",
    )  # fmt: skip
    tiles = "".join(
        f"<div><dt>{escape(k)}</dt><dd>{escape(v)}</dd></div>" for k, v in metric_rows(metrics)
    )
    extra = "".join(f"<h2>{escape(t.title)}</h2>{_table(t.header, t.rows)}" for t in tables)
    listed = "".join(f"<li>{escape(n)}</li>" for n in warnings)
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{escape(title)}</title><style>{_CSS}</style></head><body><main>
<h1>{escape(title)}</h1>
<p>{escape(result.symbol)}, {_when(times[0])} to {_when(times[-1])} UTC, {len(times):,} bars</p>
<p>Parameter variants tried: {tried}</p>
<dl>{tiles}</dl>
{f"<h2>Notes</h2><ul>{listed}</ul>" if warnings else ""}
{charts}
{extra}
<h2>Trades (flat to flat)</h2>
{_table(trip_header, trip_rows)}
<h2>Assumptions</h2>
<p>Signals use closed bars and fill no earlier than the next open. If one bar reaches both the
stop loss and the take profit, the stop loss is assumed. There is no margin call model: check the
maximum leverage. Input prices are treated as mid prices.</p>
{_table(("Setting", "Value"), settings)}
<p>Data SHA-256: <code>{result.data_fingerprint}</code></p>
<p>Research tool output, not financial advice.</p>
</main><script>{_JS}</script></body></html>
"""
