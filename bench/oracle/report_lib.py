"""Small helpers for experiment reports (report.html): inline SVG charts and page layout in one fixed style.
Charts are plain SVG strings; hover text comes from <title> elements, shown by the page's small script."""
import html
import math

INK, MUTED, GRIDC, AXISC = "#334155", "#64748b", "#e2e8f0", "#94a3b8"
COL = {"cosmos": "#2563eb", "bpfland": "#d97706", "short": "#059669", "nest": "#dc2626", "beerland": "#7c3aed"}
BLUE, GREY, GREEN, AMBER, RED, VIOLET = "#2563eb", "#94a3b8", "#059669", "#d97706", "#dc2626", "#7c3aed"
esc = html.escape


def _frame(W, H, title):
    return [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}">',
            '<rect width="100%" height="100%" fill="white"/>', f'<style>text{{font:13px sans-serif;fill:{INK}}}</style>',
            f'<text x="70" y="28" style="font-size:20px">{esc(title)}</text>']


def _legend(s, items, y=56, x=70, W=960):
    """Legend entries left to right, wrapping to a new row at the chart's edge; returns the number of rows."""
    xx, row = x, 0
    for name, col in items:
        w = 8 * len(name) + 40
        if xx + w > W - 20 and xx > x:
            xx, row = x, row + 1
        s.append(f'<text x="{xx}" y="{y + 20 * row}" style="fill:{col}">■ {esc(name)}</text>')
        xx += w
    return row + 1


def _fmt(v):
    if v >= 100: return f"{v:.0f}"
    if v >= 10: return f"{v:.1f}"
    return f"{v:.2f}"


def bars(title, groups, series, values, ylabel, log=False, ymax=None, ymin=None, W=960, H=420, ref=None, labels=True,
         tip=None, fmt=_fmt):
    """Grouped bar chart. groups: x categories; series: [(name, colour)]; values[g][name] -> number or None.
    log: log10 y axis (for slowdowns that span 1x to 1000x). ref: draw a dashed line at this y value."""
    x0, x1 = 70, W - 20
    top = 80 + 20 * (_legend([], series, W=W) - 1)
    rot = max(len(g) for g in groups) * 7 > (x1 - x0) / len(groups)
    base = H - (95 if rot else 50)
    allv = [v for g in groups for n, _ in series if (v := values.get(g, {}).get(n)) is not None]
    if log:
        lo = ymin or 1.0
        hi = ymax or 10 ** math.ceil(math.log10(max(allv + [lo * 10])))
        y = lambda v: base - (base - top) * (math.log10(max(v, lo)) - math.log10(lo)) / (math.log10(hi) - math.log10(lo))
        ticks = [10 ** k for k in range(int(math.log10(lo)), int(math.log10(hi)) + 1)]
    else:
        lo = ymin if ymin is not None else 0
        hi = ymax if ymax is not None else max(allv) * 1.15
        step = 10 ** math.floor(math.log10((hi - lo) / 5)); step *= next(k for k in (1, 2, 2.5, 5, 10) if (hi - lo) / (step * k) <= 6)
        y = lambda v: base - (base - top) * (v - lo) / (hi - lo)
        ticks = [lo + step * k for k in range(int((hi - lo) / step) + 1)]
    s = _frame(W, H, title)
    _legend(s, series, W=W)
    s.append(f'<text transform="translate(22 {(top + base) // 2}) rotate(-90)" text-anchor="middle">{esc(ylabel)}</text>')
    for t in ticks:
        s += [f'<line x1="{x0}" x2="{x1}" y1="{y(t):.1f}" y2="{y(t):.1f}" stroke="{GRIDC}"/>',
              f'<text x="{x0 - 8}" y="{y(t) + 4:.1f}" text-anchor="end">{t:g}</text>']
    gw = (x1 - x0) / len(groups)
    bw = min(52, (gw - 10) / len(series))
    for i, g in enumerate(groups):
        cx = x0 + gw * (i + .5)
        for j, (n, col) in enumerate(series):
            v = values.get(g, {}).get(n)
            if v is None:
                continue
            bx = cx + (j - len(series) / 2) * bw
            yt = y(max(min(v, hi), lo))
            y0 = base if log or lo >= 0 else y(0)          # bars grow from zero when the axis has negatives
            t = tip(g, n, v) if tip else f"{g}, {n}: {fmt(v)}"
            s.append(f'<rect x="{bx:.1f}" y="{min(yt, y0):.1f}" width="{bw - 2:.1f}" height="{max(abs(y0 - yt), 1):.1f}" fill="{col}"><title>{esc(t)}</title></rect>')
            if labels and bw >= 22:
                s.append(f'<text x="{bx + bw / 2 - 1:.1f}" y="{yt - 5:.1f}" text-anchor="middle" style="font-size:11px">{fmt(v)}</text>')
        if rot:
            s.append(f'<text transform="translate({cx + 4:.1f} {base + 12}) rotate(40)" text-anchor="start">{esc(g)}</text>')
        else:
            s.append(f'<text x="{cx:.1f}" y="{base + 22}" text-anchor="middle">{esc(g)}</text>')
    if not log and lo < 0:
        s.append(f'<line x1="{x0}" x2="{x1}" y1="{y(0):.1f}" y2="{y(0):.1f}" stroke="{INK}"/>')
    if ref is not None:
        s.append(f'<line x1="{x0}" x2="{x1}" y1="{y(ref):.1f}" y2="{y(ref):.1f}" stroke="{MUTED}" stroke-dasharray="6 4"/>')
    s.append(f'<line x1="{x0}" x2="{x1}" y1="{base}" y2="{base}" stroke="{AXISC}"/></svg>')
    return '<div class="fig">' + "".join(s) + "</div>"


def scatter(title, points, xlabel, ylabel, logx=False, logy=False, W=960, H=460, diag=False):
    """points: [(x, y, colour, hover text)]. diag: draw y = x."""
    x0, x1, top, base = 80, W - 30, 70, H - 60
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    def axis(vals, log):
        if log:
            lo, hi = 10 ** math.floor(math.log10(min(vals))), 10 ** math.ceil(math.log10(max(vals)))
            f = lambda v: (math.log10(v) - math.log10(lo)) / (math.log10(hi) - math.log10(lo))
            return f, [10 ** k for k in range(int(math.log10(lo)), int(math.log10(hi)) + 1)]
        lo, hi = 0, max(vals) * 1.1
        st = 10 ** math.floor(math.log10(hi / 5)); st *= next(k for k in (1, 2, 2.5, 5, 10) if hi / (st * k) <= 6)
        return (lambda v: (v - lo) / (hi - lo)), [st * k for k in range(int(hi / st) + 1)]
    if diag:
        xs = ys = xs + ys
    fx, tx = axis(xs, logx); fy, ty = axis(ys, logy)
    X = lambda v: x0 + (x1 - x0) * fx(v); Y = lambda v: base - (base - top) * fy(v)
    s = _frame(W, H, title)
    for t in ty:
        s += [f'<line x1="{x0}" x2="{x1}" y1="{Y(t):.1f}" y2="{Y(t):.1f}" stroke="{GRIDC}"/>',
              f'<text x="{x0 - 8}" y="{Y(t) + 4:.1f}" text-anchor="end">{t:g}</text>']
    for t in tx:
        s += [f'<line x1="{X(t):.1f}" x2="{X(t):.1f}" y1="{top}" y2="{base}" stroke="{GRIDC}"/>',
              f'<text x="{X(t):.1f}" y="{base + 18}" text-anchor="middle">{t:g}</text>']
    if diag:
        a, b = max(min(tx), min(ty)), min(max(tx), max(ty))
        s.append(f'<line x1="{X(a):.1f}" y1="{Y(a):.1f}" x2="{X(b):.1f}" y2="{Y(b):.1f}" stroke="{MUTED}" stroke-dasharray="6 4"/>')
    s.append(f'<text transform="translate(22 {(top + base) // 2}) rotate(-90)" text-anchor="middle">{esc(ylabel)}</text>')
    s.append(f'<text x="{(x0 + x1) / 2}" y="{base + 42}" text-anchor="middle">{esc(xlabel)}</text>')
    for x, yv, col, t in points:
        s.append(f'<circle cx="{X(x):.1f}" cy="{Y(yv):.1f}" r="5" fill="{col}" fill-opacity=".8"><title>{esc(t)}</title></circle>')
    return '<div class="fig">' + "".join(s + ["</svg>"]) + "</div>"


def setup(text):
    return f'<p class="setup"><span>SETUP</span>{text}</p>'


def table(header, rows, cls=""):
    h = "<tr>" + "".join(f"<th>{c}</th>" for c in header) + "</tr>"
    b = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)
    return f'<div class="tablewrap {cls}"><table>{h}{b}</table></div>'


def tiles(items):
    """items: [(key, value, detail)]"""
    return '<div class="tiles">' + "".join(f'<div class="tile"><div class="k">{k}</div><div class="v">{v}</div>'
                                            f'<div class="d">{d}</div></div>' for k, v, d in items) + "</div>"


CSS = """<style>
body { font: 16px system-ui; max-width: 1000px; margin: 30px auto; padding: 0 16px; color: #172033; background: #fff; }
h1 { font-size: 2em; margin: .67em 0 .2em; } h2 { margin: 1.6em 0 .5em; } h3 { margin: 1.2em 0 .4em; }
.sub { color: #64748b; margin: 0 0 18px; }
code { font: 14px ui-monospace, Menlo, monospace; background: #f8fafc; padding: 1px 4px; overflow-wrap: anywhere; }
.tiles { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); border: 1px solid #cbd5e1; margin: 18px 0; }
.tile { padding: 10px 12px; border: 1px solid #cbd5e1; margin: -1px 0 0 -1px; }
.tile .k { color: #64748b; font-size: 14px; } .tile .v { font-size: 22px; font-weight: 600; margin: 2px 0; }
.tile .d { color: #334155; font-size: 14px; }
table { border-collapse: collapse; width: 100%; margin: 18px 0; font-variant-numeric: tabular-nums; }
th, td { padding: 6px 8px; border: 1px solid #cbd5e1; text-align: right; white-space: nowrap; }
th:first-child, td:first-child { text-align: left; }
.tablewrap { overflow-x: auto; } .wt td, .wt th { white-space: normal; text-align: left; }
td.best, span.best { font-weight: 700; } td.chg { background: #fef3c7; }
.fig svg { display: block; width: 100%; height: auto; border: 1px solid #e2e8f0; margin: 10px 0 24px; }
.new { display: inline-block; background: #172033; color: #fff; font-size: 12px; font-weight: 700; padding: 1px 6px; margin-right: 6px; vertical-align: middle; }
.setup { margin: 14px 0 -4px; padding: 6px 10px; border-left: 4px solid #172033; background: #f8fafc; font-size: 14px; }
.setup span { font-weight: 700; font-size: 12px; letter-spacing: .04em; margin-right: 8px; }
</style>"""

JS = """<script>
// hover: show each bar's or point's <title> in a quick tooltip instead of the slow native one
(() => {
  const tip = document.createElement('div');
  tip.style.cssText = 'position:fixed;pointer-events:none;background:#172033;color:#fff;font:12px/1.4 sans-serif;padding:4px 8px;border-radius:4px;display:none;z-index:99;white-space:nowrap';
  document.body.appendChild(tip);
  document.querySelectorAll('svg title').forEach(t => {
    const el = t.parentNode, txt = t.textContent; t.remove();
    el.addEventListener('mousemove', e => { tip.textContent = txt; tip.style.display = 'block';
      const r = tip.getBoundingClientRect();
      tip.style.left = Math.min(e.clientX + 14, innerWidth - r.width - 4) + 'px';
      tip.style.top = Math.min(e.clientY + 14, innerHeight - r.height - 4) + 'px'; });
    el.addEventListener('mouseleave', () => { tip.style.display = 'none'; });
  });
})();
</script>"""


def page(title, sub, body):
    return (f'<!doctype html>\n<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, '
            f'initial-scale=1"><title>{esc(title)}</title>\n{CSS}\n</head><body><main>\n<h1>{esc(title)}</h1>\n'
            f'<p class="sub">{sub}</p>\n{body}\n</main>\n{JS}\n</body></html>\n')
