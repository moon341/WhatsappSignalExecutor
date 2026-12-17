import json
import os
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

import trade_history_db


ROOT = os.path.dirname(os.path.abspath(__file__))
MONITOR_LOG_DIR = os.path.join(ROOT, 'logs')


def deep_merge(base, override):
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def get_mt5_files_dir():
    """Use the configured MT5 signal-file directory for the EA log."""
    config = {}
    for filename in ('config.json', 'config.local.json'):
        path = os.path.join(ROOT, filename)
        if os.path.isfile(path):
            try:
                with open(path, 'r', encoding='utf-8') as handle:
                    config = deep_merge(config, json.load(handle))
            except (json.JSONDecodeError, OSError):
                pass

    output_path = config.get('signal_file', {}).get('output_path', '')
    if output_path:
        return os.path.dirname(output_path)

    return r'C:\Users\noman\OneDrive\文档\MT5-Test\MQL5\Files'


MT5_LOG_DIR = get_mt5_files_dir()
MONITOR_LOG = os.path.join(MONITOR_LOG_DIR, 'monitor_trade_events.log')
EA_LOG = os.path.join(MT5_LOG_DIR, 'ea_trade_log.txt')
HTML_FILE = os.path.join(ROOT, 'trade_dashboard.html')

os.makedirs(MONITOR_LOG_DIR, exist_ok=True)
if not os.path.exists(EA_LOG):
    fallback_ea_log = os.path.join(ROOT, 'logs', 'ea_trade_log.txt')
    os.makedirs(os.path.dirname(fallback_ea_log), exist_ok=True)
    EA_LOG = fallback_ea_log


def parse_key_value_pairs(payload):
    result = {}
    if not payload:
        return result
    for part in payload.split('|'):
        part = part.strip()
        if not part and '=' not in part:
            continue
        if '=' not in part:
            result.setdefault('_raw', []).append(part)
            continue
        key, value = part.split('=', 1)
        key = key.strip()
        value = value.strip()
        try:
            if key in {'profit', 'profit_points', 'open_price', 'current_price', 'sl', 'tp', 'entryMin', 'entryMax', 'close_price', 'realized_profit'}:
                result[key] = float(value)
            elif key in {'ticket'}:
                result[key] = str(value)
            else:
                result[key] = value
        except ValueError:
            result[key] = value
    return result


def parse_trade_snapshot_line(line):
    clean = line.strip()
    timestamp = ''
    if ' | ' in clean:
        timestamp, clean = clean.split(' | ', 1)
    payload = clean
    for marker in ('trade_snapshot', 'position_closed'):
        if marker in payload:
            payload = payload.split(marker, 1)[1]
            break
    if payload.startswith('|'):
        payload = payload[1:]
    data = parse_key_value_pairs(payload)
    if not data:
        return {'timestamp': timestamp, 'message': clean, 'type': 'unknown'}
    return {
        'timestamp': timestamp,
        'message': clean,
        'type': 'trade_snapshot' if 'trade_snapshot' in clean else 'position_closed',
        **data,
    }


def parse_monitor_log(path):
    entries = []
    if not os.path.exists(path):
        return entries

    with open(path, 'r', encoding='utf-8', errors='replace') as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                ts = line.split(' ', 2)[0] + ' ' + line.split(' ', 2)[1]
            except Exception:
                ts = ''
            pieces = line.split(' ')
            if len(pieces) >= 4:
                msg = ' '.join(pieces[3:])
            else:
                msg = line
            entries.append({
                'source': 'monitor',
                'timestamp': ts,
                'message': msg,
                'raw': line,
            })
    return entries


def parse_ea_log(path):
    entries = []
    if not os.path.exists(path):
        return entries

    with open(path, 'r', encoding='utf-8', errors='replace') as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            if ' | ' in line:
                ts, msg = line.split(' | ', 1)
            else:
                ts, msg = '', line
            entry = {'source': 'ea', 'timestamp': ts, 'message': msg, 'raw': line}
            if 'trade_snapshot' in msg or 'position_closed' in msg:
                parsed = parse_trade_snapshot_line(line)
                entry.update(parsed)
            entries.append(entry)
    return entries


def build_trade_history(entries):
    history = {}
    for entry in entries:
        message = entry.get('message', '')
        if 'trade_snapshot' not in message:
            continue
        parsed = parse_trade_snapshot_line(entry.get('raw', message))
        ticket = parsed.get('ticket')
        if ticket is None:
            continue
        ticket = str(ticket)
        point = {
            'timestamp': parsed.get('timestamp') or entry.get('timestamp'),
            'ticket': ticket,
            'symbol': parsed.get('symbol', ''),
            'side': parsed.get('side', ''),
            'open_price': float(parsed.get('open_price', 0.0) or 0.0),
            'current_price': float(parsed.get('current_price', 0.0) or 0.0),
            'profit': float(parsed.get('profit', 0.0) or 0.0),
            'profit_points': float(parsed.get('profit_points', 0.0) or 0.0),
            'sl': float(parsed.get('sl', 0.0) or 0.0),
            'tp': float(parsed.get('tp', 0.0) or 0.0),
            'status': parsed.get('status', 'OPEN'),
        }
        history.setdefault(ticket, []).append(point)
    for ticket, points in history.items():
        history[ticket] = sorted(points, key=lambda x: x['timestamp'] or '')
    for entry in entries:
        if 'position_closed' not in entry.get('message', ''): continue
        parsed = parse_trade_snapshot_line(entry.get('raw', entry.get('message', '')))
        ticket = str(parsed.get('ticket', ''))
        if ticket in history:
            history[ticket][-1].update({k: parsed[k] for k in ('close_price', 'realized_profit', 'close_time', 'status') if k in parsed})
    return history


def summarize(entries):
    summary = {
        'total': len(entries),
        'signal_detected': 0,
        'signal_written': 0,
        'signal_skipped': 0,
        'queued_pending_signal': 0,
        'pending_triggered': 0,
        'expired_pending_signal': 0,
        'order_placed': 0,
        'order_failed': 0,
        'processed_signal': 0,
        'ea_started': 0,
        'trade_snapshot': 0,
        'position_closed': 0,
    }

    for item in entries:
        msg = item.get('message', '')
        if 'signal_detected' in msg:
            summary['signal_detected'] += 1
        if 'signal_written' in msg:
            summary['signal_written'] += 1
        if 'signal_skipped' in msg:
            summary['signal_skipped'] += 1
        if 'queued_pending_signal' in msg:
            summary['queued_pending_signal'] += 1
        if 'pending_triggered' in msg:
            summary['pending_triggered'] += 1
        if 'expired_pending_signal' in msg:
            summary['expired_pending_signal'] += 1
        if 'order_placed' in msg:
            summary['order_placed'] += 1
        if 'order_failed' in msg:
            summary['order_failed'] += 1
        if 'processed_signal' in msg:
            summary['processed_signal'] += 1
        if 'ea_started' in msg:
            summary['ea_started'] += 1
        if 'trade_snapshot' in msg:
            summary['trade_snapshot'] += 1
        if 'position_closed' in msg:
            summary['position_closed'] += 1
    return summary


def build_summary_payload():
    db_connection = None
    db_signals = []
    db_trades = []
    db_sync = {"ea": 0, "monitor": 0, "db_path": ""}
    try:
        db_connection, db_sync = trade_history_db.sync_trade_history()
        db_signals = trade_history_db.signal_rows(db_connection)
        db_trades = trade_history_db.trade_rows(db_connection)
    finally:
        if db_connection is not None:
            db_connection.close()

    monitor_entries = parse_monitor_log(MONITOR_LOG)
    ea_entries = parse_ea_log(EA_LOG)
    all_entries = monitor_entries + ea_entries
    all_entries.sort(key=lambda x: x.get('timestamp') or x.get('raw') or '', reverse=False)
    history = build_trade_history(ea_entries)
    summary = {
        'monitor': summarize(monitor_entries),
        'ea': summarize(ea_entries),
        'all': summarize(all_entries),
        'monitor_count': len(monitor_entries),
        'ea_count': len(ea_entries),
        'trade_history': history,
        'signals': db_signals,
        'database_trades': db_trades,
        'database_sync': db_sync,
        'trades': [
            {
                'ticket': ticket,
                'symbol': points[-1].get('symbol', ''),
                'side': points[-1].get('side', ''),
                'status': points[-1].get('status', 'OPEN'),
                'current_profit': points[-1].get('profit', 0.0),
                'current_price': points[-1].get('current_price', 0.0),
                'open_price': points[0].get('open_price', 0.0),
                'sl': points[-1].get('sl', 0.0), 'tp': points[-1].get('tp', 0.0),
                'close_price': points[-1].get('close_price', 0.0), 'realized_profit': points[-1].get('realized_profit', 0.0),
                'last_updated': points[-1].get('timestamp', ''),
            }
            for ticket, points in sorted(history.items())
        ],
        'generated_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
    }
    return summary, all_entries[-200:]


class DashboardHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == '/sample':
            html = _build_dashboard_html()
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.end_headers()
            self.wfile.write(html.encode('utf-8'))
            return
        if parsed.path == '/api/sample':
            payload = build_sample_payload()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(payload).encode('utf-8'))
            return
        if parsed.path == '/api/summary':
            summary, _ = build_summary_payload()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(summary).encode('utf-8'))
            return

        if parsed.path == '/api/events':
            _, entries = build_summary_payload()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(entries).encode('utf-8'))
            return

        if parsed.path == '/api/trades':
            summary, _ = build_summary_payload()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps({
                'trades': summary.get('trades', []),
                'history': summary.get('trade_history', {}),
                'generated_at': summary.get('generated_at', ''),
            }).encode('utf-8'))
            return

        if parsed.path == '/api/signals':
            summary, _ = build_summary_payload()
            friendly_rows = friendly_signals(summary.get('signals', []))
            sync = summary.get('database_sync', {})
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(json.dumps({
                'generated_at': summary.get('generated_at', ''),
                'total': len(friendly_rows),
                'signals': friendly_rows,
                'database': {
                    'trades': summary.get('database_trades', []),
                    'new_events_synced': sync,
                },
            }).encode('utf-8'))
            return

        if parsed.path == '/api/dashboard':
            summary, events = build_summary_payload()
            friendly_rows = friendly_signals(summary.get('signals', []))
            sync = summary.get('database_sync', {})
            payload = {
                'generated_at': summary.get('generated_at', ''),
                'summary': summary,
                'signals': friendly_rows,
                'trades': summary.get('trades', []),
                'trade_history': summary.get('trade_history', {}),
                'events': events,
                'database': {
                    'trades': summary.get('database_trades', []),
                    'new_events_synced': sync,
                },
                'failed_orders': build_failed_orders(parse_ea_log(EA_LOG), friendly_rows),
                'signal_details': build_signal_details(
                    friendly_rows,
                    parse_monitor_log(MONITOR_LOG) + parse_ea_log(EA_LOG),
                ),
            }
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(json.dumps(payload).encode('utf-8'))
            return

        if parsed.path == '/':
            with open(HTML_FILE, 'r', encoding='utf-8') as handle:
                html = handle.read()
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.end_headers()
            self.wfile.write(html.encode('utf-8'))
            return

        self.send_response(404)
        self.end_headers()

    def log_message(self, format, *args):
        return


def build_sample_payload():
    history = {}
    specs = [
        ('840251', 'BUY', 2340.20, 2336.00, 2348.00, 8.42, 'CLOSED', 2347.10),
        ('840252', 'SELL', 2351.60, 2356.00, 2342.00, -2.15, 'OPEN', 2353.75),
        ('840253', 'BUY', 2346.00, 2341.00, 2355.00, 5.08, 'OPEN', 2351.08),
    ]
    for ti, (ticket, side, opened, sl, tp, final_profit, status, last_price) in enumerate(specs):
        points = []
        for i in range(36):
            drift = i * (0.19 if side == 'BUY' else -0.11)
            wiggle = ((i * 7 + ti * 3) % 9 - 4) * 0.13
            price = opened + drift + wiggle
            if i == 35:
                price = last_price
            sign = 1 if side == 'BUY' else -1
            profit = round((price - opened) * sign * 10, 2)
            points.append({'timestamp': f'2026-11-16 10:{i:02d}:00', 'ticket': ticket, 'symbol': 'XAUUSD', 'side': side,
                           'open_price': opened, 'current_price': round(price, 2), 'profit': profit,
                           'profit_points': round((price-opened)*sign*100, 1), 'sl': sl, 'tp': tp, 'status': status})
        points[-1]['profit'] = final_profit
        if status == 'CLOSED':
            points[-1].update({'close_price': last_price, 'realized_profit': final_profit, 'close_time': points[-1]['timestamp']})
        history[ticket] = points
    trades = [{'ticket': t, 'symbol': 'XAUUSD', 'side': h[-1]['side'], 'status': h[-1]['status'], 'current_profit': h[-1]['profit'],
               'current_price': h[-1]['current_price'], 'open_price': h[0]['open_price'], 'sl': h[-1]['sl'], 'tp': h[-1]['tp'],
               'close_price': h[-1].get('close_price', 0), 'realized_profit': h[-1].get('realized_profit', 0), 'last_updated': h[-1]['timestamp']}
              for t, h in history.items()]
    events = [
        {'timestamp': '2026-11-16 10:00:00', 'source': 'monitor', 'message': 'signal_detected|side=BUY|symbol=XAUUSD'},
        {'timestamp': '2026-11-16 10:00:01', 'source': 'monitor', 'message': 'signal_written|signalId=sample-001'},
        {'timestamp': '2026-11-16 10:00:03', 'source': 'ea', 'message': 'order_placed|ticket=840251|side=BUY|type=MARKET'},
        {'timestamp': '2026-11-16 10:12:00', 'source': 'ea', 'message': 'position_closed|ticket=840251|close_price=2347.10|realized_profit=8.42'},
        {'timestamp': '2026-11-16 10:20:00', 'source': 'ea', 'message': 'trade_snapshot|ticket=840252|side=SELL|profit=-2.15|status=OPEN'},
    ]
    return {'trades': trades, 'history': history, 'events': events, 'summary': {'monitor': {'total': 18}, 'ea': {'total': 142}, 'all': {'signal_detected': 12, 'signal_written': 11, 'queued_pending_signal': 2, 'order_placed': 9, 'order_failed': 1, 'trade_snapshot': 108}}, 'generated_at': 'SAMPLE DATA · 2026-11-16 10:20:00'}


def _build_dashboard_html():
    return '''
    <!doctype html>
    <html>
    <head>
        <meta charset="utf-8" />
        <title>Trade Dashboard</title>
        <style>
            body { font-family: Arial, sans-serif; margin: 20px; background: #0f172a; color: #e2e8f0; }
            h1 { margin-bottom: 12px; }
            .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 12px; margin-bottom: 20px; }
            .card { background: #111827; border: 1px solid #334155; border-radius: 8px; padding: 12px; }
            .label { color: #94a3b8; font-size: 12px; text-transform: uppercase; }
            .value { font-size: 28px; font-weight: bold; margin-top: 8px; }
            .panel { margin-top: 20px; background: #111827; border: 1px solid #334155; border-radius: 8px; padding: 16px; }
            select { width: 220px; padding: 8px; margin-bottom: 10px; }
            table { width: 100%; border-collapse: collapse; margin-top: 12px; }
            th, td { text-align: left; border-bottom: 1px solid #334155; padding: 8px 10px; }
            th { background: #1e293b; }
            .status { color: #22c55e; }
            .warning { color: #fbbf24; }
            svg { width: 100%; height: 260px; background: #0b1220; border-radius: 8px; border: 1px solid #334155; }
        </style>
    </head>
    <body>
            <h1>Trade Dashboard <span id="sampleBadge" style="color:#fbbf24;font-size:14px"></span></h1>
        <div id="updated"></div>
        <div class="grid" id="summaryCards"></div>

        <div class="panel">
            <div style="display:flex; justify-content:space-between; align-items:center; gap:20px; flex-wrap:wrap;">
                <div>
                    <label for="tradeSelect">Trade ticket</label><br>
            <select id="tradeSelect"></select>
                </div>
                <div id="tradeSummary" style="min-width:200px;"></div>
            </div>
            <div style="color:#94a3b8">Profit/loss by second</div><svg id="tradeChart" viewBox="0 0 900 220" preserveAspectRatio="none"></svg>
            <div style="color:#94a3b8">Price by second</div><svg id="priceChart" viewBox="0 0 900 220" preserveAspectRatio="none"></svg>
            <div class="panel" style="margin-top:10px;overflow:auto"><table><thead><tr><th>Time</th><th>Price</th><th>P/L</th><th>SL</th><th>TP</th></tr></thead><tbody id="samplesBody"></tbody></table></div>
        </div>

        <h2>Recent events</h2>
        <table>
            <thead>
                <tr><th>Time</th><th>Source</th><th>Message</th></tr>
            </thead>
            <tbody id="eventsBody"></tbody>
        </table>

        <script>
            let tradesData = { trades: [], history: {} };

            function renderSummary(summary) {
                const cards = [
                    ['Monitor events', summary.monitor.total],
                    ['EA events', summary.ea.total],
                    ['Signals detected', summary.all.signal_detected],
                    ['Signals written', summary.all.signal_written],
                    ['Queued pending', summary.all.queued_pending_signal],
                    ['Order placed', summary.all.order_placed],
                    ['Failed orders', summary.all.order_failed],
                    ['Trade snapshots', summary.all.trade_snapshot],
                ];
                document.getElementById('summaryCards').innerHTML = cards.map(([label, value]) => `
                    <div class="card">
                        <div class="label">${label}</div>
                        <div class="value">${value}</div>
                    </div>
                `).join('');
                document.getElementById('updated').innerHTML = '<div class="status">Updated: ' + summary.generated_at + '</div>';
            }

            function renderTradeChart(ticket) {
                const points = tradesData.history[ticket] || [];
                const svg = document.getElementById('tradeChart');
                drawLine(document.getElementById('priceChart'), points, 'current_price', '#a78bfa');
                document.getElementById('samplesBody').innerHTML = points.map(p => `<tr><td>${p.timestamp}</td><td>${p.current_price}</td><td>${p.profit}</td><td>${p.sl}</td><td>${p.tp}</td></tr>`).join('');
                if (!points.length) {
                    svg.innerHTML = '<text x="50%" y="50%" text-anchor="middle" fill="#94a3b8" font-size="16">No trade data yet</text>';
                    return;
                }

                const width = 900;
                const height = 220;
                const pad = 25;
                const profits = points.map(p => Number(p.profit || 0));
                const minVal = Math.min(...profits, 0);
                const maxVal = Math.max(...profits, 0);
                const range = Math.max(1, maxVal - minVal);
                const xStep = points.length > 1 ? (width - pad * 2) / (points.length - 1) : 0;

                const coords = points.map((point, index) => {
                    const x = pad + index * xStep;
                    const y = height - pad - ((Number(point.profit || 0) - minVal) / range) * (height - pad * 2);
                    return `${x},${y}`;
                });

                const polyline = `<polyline fill="none" stroke="#38bdf8" stroke-width="2" points="${coords.join(' ')}" />`;
                const zeroY = height - pad - ((0 - minVal) / range) * (height - pad * 2);
                const zeroLine = `<line x1="${pad}" y1="${zeroY}" x2="${width - pad}" y2="${zeroY}" stroke="#475569" stroke-dasharray="4 4" />`;
                svg.innerHTML = `${zeroLine}${polyline}`;
            }

            function drawLine(svg, points, key, color) {
                if (!points.length) { svg.innerHTML=''; return; }
                const vals=points.map(p=>Number(p[key]||0)), lo=Math.min(...vals), hi=Math.max(...vals), span=hi-lo||1;
                const coords=vals.map((v,i)=>`${25+i*(850/Math.max(1,vals.length-1))},${195-(v-lo)/span*170}`).join(' ');
                svg.innerHTML=`<polyline fill="none" stroke="${color}" stroke-width="2" points="${coords}"/>`;
            }

            function renderTradeSummary(ticket) {
                const points = tradesData.history[ticket] || [];
                const summary = document.getElementById('tradeSummary');
                if (!points.length) {
                    summary.innerHTML = '<div class="warning">No trade selected</div>';
                    return;
                }
                const latest = points[points.length - 1];
                const first = points[0];
                const pnl = Number(latest.profit || 0);
                summary.innerHTML = `
                    <div><strong>Ticket:</strong> ${ticket}</div>
                    <div><strong>Symbol:</strong> ${latest.symbol || ''}</div>
                    <div><strong>Side:</strong> ${latest.side || ''}</div>
                    <div><strong>Current P/L:</strong> ${pnl.toFixed(2)}</div>
                    <div><strong>Open:</strong> ${first.open_price || latest.open_price || 0}</div>
                    <div><strong>SL / TP:</strong> ${latest.sl || 0} / ${latest.tp || 0}</div>
                    <div><strong>Close:</strong> ${latest.close_price || 'Open'} ${latest.realized_profit !== undefined ? `(realized ${latest.realized_profit})` : ''}</div>
                    <div><strong>Last tick:</strong> ${latest.timestamp || 'n/a'}</div>
                `;
            }

            async function loadData() {
                try {
                    const sampleMode = location.pathname === '/sample';
                    const summaryRes = await fetch(sampleMode ? '/api/sample' : '/api/summary');
                    const summary = await summaryRes.json();
                    if (sampleMode) document.getElementById('sampleBadge').textContent = 'SAMPLE DATA';
                    renderSummary(summary);

                    const tradeRes = sampleMode ? null : await fetch('/api/trades');
                    tradesData = sampleMode ? summary : await tradeRes.json();

                    const select = document.getElementById('tradeSelect');
                    const selectedTicket = select.value || (tradesData.trades[0] ? String(tradesData.trades[0].ticket) : '');
                    select.innerHTML = (tradesData.trades || []).map(trade => `
                        <option value="${trade.ticket}">${trade.ticket} (${trade.side || 'N/A'})</option>
                    `).join('');

                    if (selectedTicket && tradesData.history[selectedTicket]) {
                        select.value = selectedTicket;
                    } else if (tradesData.trades.length) {
                        select.value = String(tradesData.trades[0].ticket);
                    }

                    select.onchange = () => {
                        const chosen = select.value;
                        renderTradeChart(chosen);
                        renderTradeSummary(chosen);
                    };

                    if (select.value) {
                        renderTradeChart(select.value);
                        renderTradeSummary(select.value);
                    }

                    const eventsRes = sampleMode ? null : await fetch('/api/events');
                    const events = sampleMode ? summary.events : await eventsRes.json();
                    const rows = events.slice(-80).reverse().map(e => `
                        <tr>
                            <td>${e.timestamp || 'n/a'}</td>
                            <td>${e.source}</td>
                            <td>${e.message}</td>
                        </tr>
                    `).join('');
                    document.getElementById('eventsBody').innerHTML = rows;
                } catch (error) {
                    document.getElementById('updated').innerHTML = '<div class="warning">Dashboard load error: ' + String(error && error.message || error) + '</div>';
                }
            }

            loadData();
            setInterval(loadData, 10000);
        </script>
    </body>
    </html>
    '''


def format_status(status):
    labels = {
        'DETECTED': 'Signal detected',
        'WRITTEN': 'Sent to MT5 queue',
        'QUEUED_PENDING': 'Held — waiting for valid price',
        'TRIGGERED': 'Entry range reached',
        'WAITING_LIMIT': 'Limit order waiting',
        'EXECUTED': 'Trade executed',
        'EXPIRED': 'Expired',
        'FAILED': 'Order failed',
        'PROCESSED': 'Processed',
        'CLOSED': 'Trade closed',
        'OPEN': 'Trade open',
    }
    return labels.get(str(status).upper(), str(status).replace('_', ' ').title())


def friendly_signals(rows):
    result = []
    for row in rows:
        result.append({
            'signal_id': row.get('signal_id', ''),
            'symbol': row.get('symbol') or 'Not specified',
            'side': row.get('side') or 'Not specified',
            'entry_zone': {
                'minimum': row.get('entry_min', 0),
                'maximum': row.get('entry_max', 0),
            },
            'chosen_entry': row.get('chosen_entry', 0),
            'offset_points': row.get('entry_offset_points', 0),
            'stop_loss': row.get('sl', 0),
            'take_profit': row.get('tp', 0),
            'status': format_status(row.get('status', '')),
            'status_code': row.get('status', ''),
            'mt5_ticket': row.get('ticket'),
            'created_at': row.get('created_at'),
            'updated_at': row.get('updated_at'),
            'expires_at': row.get('expires_at'),
        })
    return result


def build_failed_orders(entries, signals):
    failed_by_key = {}
    signals_by_id = {str(row.get('signal_id', '')): row for row in signals}

    for entry in entries:
        message = entry.get('message', '')
        if 'order_failed' not in message:
            continue

        parsed = parse_key_value_pairs(message.split('order_failed', 1)[1].lstrip('|'))
        signal_id = str(parsed.get('signalId') or parsed.get('signal_id') or '')
        ticket = str(parsed.get('ticket') or '')
        key = signal_id or ticket or entry.get('timestamp', '')

        if key not in failed_by_key:
            signal = signals_by_id.get(signal_id, {})
            failed_by_key[key] = {
                'timestamp': entry.get('timestamp', ''),
                'signal_id': signal_id or 'Unknown',
                'ticket': ticket or None,
                'symbol': signal.get('symbol') or parsed.get('symbol') or 'XAUUSD',
                'side': signal.get('side') or parsed.get('side') or 'Unknown',
                'retcode': str(parsed.get('retcode') or ''),
                'comment': str(parsed.get('comment') or 'No broker comment supplied'),
                'status': 'Failed',
                'history': [],
                'raw': entry.get('raw', message),
            }
        else:
            if (entry.get('timestamp', '') or '') > (failed_by_key[key]['timestamp'] or ''):
                failed_by_key[key]['timestamp'] = entry.get('timestamp', '')
                failed_by_key[key]['retcode'] = str(parsed.get('retcode') or failed_by_key[key]['retcode'])
                failed_by_key[key]['comment'] = str(parsed.get('comment') or failed_by_key[key]['comment'])

    for entry in entries:
        timeline_message = entry.get('message', '')
        if '|' in timeline_message:
            event_name = timeline_message.split('|', 1)[0]
        else:
            event_name = timeline_message;

        for key, failed in failed_by_key.items():
            signal_id = failed['signal_id']
            ticket = str(failed.get('ticket') or '')
            matches_signal = signal_id != 'Unknown' and (('signalId=' + signal_id) in timeline_message or ('signal_id=' + signal_id) in timeline_message)
            matches_ticket = bool(ticket) and ('ticket=' + ticket) in timeline_message
            if not matches_signal and not matches_ticket:
                continue

            item = {
                'timestamp': entry.get('timestamp', ''),
                'source': entry.get('source', ''),
                'event': event_name,
                'message': timeline_message,
                'raw': entry.get('raw', timeline_message),
            }
            if item not in failed['history']:
                failed['history'].append(item)

    failed = list(failed_by_key.values())
    for item in failed:
        item['history'].sort(key=lambda history_item: history_item['timestamp'] or '')
    return sorted(failed, key=lambda item: item['timestamp'] or '', reverse=True)


def build_signal_details(signals, entries):
    details = []

    for signal in signals:
        signal_id = str(signal.get('signal_id') or '')
        ticket = str(signal.get('mt5_ticket') or '')
        history = []

        for entry in entries:
            message = str(entry.get('message') or '')
            matches_signal = bool(signal_id) and (
                ('signalId=' + signal_id) in message
                or ('signal_id=' + signal_id) in message
            )
            matches_ticket = bool(ticket) and ('ticket=' + ticket) in message
            if not matches_signal and not matches_ticket:
                continue

            event_name = message.split('|', 1)[0] if '|' in message else message
            history.append({
                'timestamp': entry.get('timestamp', ''),
                'source': entry.get('source', ''),
                'event': event_name,
                'message': message,
                'raw': entry.get('raw', message),
            })

        history.sort(key=lambda item: item['timestamp'] or '')
        details.append({
            **signal,
            'history': history,
            'chart': build_signal_chart_data(history),
        })

    return sorted(details, key=lambda item: item['updated_at'] or item['created_at'] or '', reverse=True)


def build_signal_chart_data(history):
    points_by_timestamp = {}
    state = {'sl': None, 'tp': None, 'profit': None}

    for item in history:
        event = item.get('event')
        if event not in ('trade_snapshot', 'position_closed'):
            continue

        message = item.get('message', '')
        payload = message.split('|', 1)[1] if '|' in message else ''
        values = parse_key_value_pairs(payload)
        if event == 'trade_snapshot':
            for key in ('sl', 'tp', 'profit'):
                if key not in values:
                    continue
                try:
                    value = float(values[key])
                except (TypeError, ValueError):
                    value = None
                state[key] = value if key == 'profit' or (value is not None and value > 0) else None
        else:
            try:
                state['profit'] = float(values['realized_profit'])
            except (KeyError, TypeError, ValueError):
                pass

        timestamp = item.get('timestamp', '')
        points_by_timestamp[timestamp] = {
            'timestamp': timestamp,
            'sl': state['sl'],
            'tp': state['tp'],
            'profit': state['profit'],
        }

    return [points_by_timestamp[key] for key in sorted(points_by_timestamp)]


def main():
    host = '127.0.0.1'
    port = 8000
    db_connection, db_rebuild = trade_history_db.rebuild_trade_history(
        ea_log=EA_LOG,
        monitor_log=MONITOR_LOG,
    )
    db_connection.close()
    print(
        'Rebuilt trade history database from current logs '
        f"(EA: {db_rebuild['ea']}, monitor: {db_rebuild['monitor']})"
    )
    server = ThreadingHTTPServer((host, port), DashboardHandler)
    print(f'Trade dashboard running at http://{host}:{port}')
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print('Stopping dashboard...')
        server.server_close()


if __name__ == '__main__':
    if not os.path.exists(HTML_FILE):
        with open(HTML_FILE, 'w', encoding='utf-8') as handle:
            handle.write(_build_dashboard_html())

    main()
