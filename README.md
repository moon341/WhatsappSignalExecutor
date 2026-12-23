# WhatsApp to MT5 Signal Bridge for XAUUSD (Gold)

> WhatsApp monitoring is disabled by default. WeChat desktop monitoring is the
> active target; set `wechat.enabled` to `true` in `config.json` to start it.

Automatically reads trade signals from configured WeChat desktop or WhatsApp chats, parses them, and executes trades in MetaTrader 5.

## How It Works

```
WeChat/WhatsApp Chat → Python Monitor → Signal Parser → Signal File → MT5 Expert Advisor → Trade Execution
```

1. **Python Monitor** (`monitor.py`) reads messages from the enabled WeChat desktop or WhatsApp monitor
2. **Signal Parser** (`parser.py`) extracts buy/sell direction, entry zone, stop loss, and take profit levels — handling both absolute prices and pips-based values
3. **Signal Writer** (`signal_writer.py`) writes parsed signals to a file in the MT5 `MQL5/Files` folder with atomic writes and rollback safety
4. **MT5 Expert Advisor** (`SimpleSignalTrader.mq5`) reads the file and automatically executes trades with safety guardrails

---

## Prerequisites

- **Windows 10 or 11**
- **Python 3.9+** — [Download from python.org](https://www.python.org/downloads/) (check "Add Python to PATH" during install)
- **Google Chrome** — [Download](https://www.google.com/chrome/) if using WhatsApp Web
- **MetaTrader 5** — installed and running
- **WeChat desktop app** — logged in, if using the WeChat monitor
- **WhatsApp account** — with access to the signals group on your phone, if using the WhatsApp monitor

---

## Quick Setup

### Step 1: Install

Extract the zip to `C:\WhatsAppSignalBot`, then run:

```cmd
cd C:\WhatsAppSignalBot
setup_windows.bat
```

This creates the directory structure, installs Python dependencies, creates the browser profile folders, and runs parser tests.

### Step 2: Configure

Open `config.json` in Notepad and edit:

1. **`wechat.enabled`** — Set to `true` to enable WeChat monitoring.
2. **`wechat.group_names`** — Set to the WeChat chat names to monitor.
3. **`signal_file.output_path`** — Set to your MT5 Files folder path
4. **AI key** — keep your real Groq key out of Git by using `.env` or `config.local.json`

To find your MT5 Files folder:
- Open MT5 → **File → Open Data Folder** → navigate to `MQL5\Files`
- Copy the full path from the address bar

#### Safe secret storage for GitHub

Create a local file named `config.local.json` (ignored by Git) with this shape:

```json
{
  "ai_parser": {
    "api_key": "your_real_groq_key_here"
  }
}
```

Or set an environment variable:

```powershell
setx GROQ_API_KEY "your_real_groq_key_here"
```

The app automatically checks `config.local.json` and `GROQ_API_KEY` before using the placeholder in the repo config.

### Step 3: Install the EA

1. In MT5: **File → Open Data Folder** → `MQL5\Experts`
2. Copy `SimpleSignalTrader.mq5` there
3. Open MetaEditor (F4), open the file, press **F7** to compile
4. Verify: "0 errors, 0 warnings"

### Step 4: Attach EA to Chart

1. Open a XAUUSD chart in MT5
2. Drag `SimpleSignalTrader` from Navigator → Expert Advisors onto the chart
3. Check "Allow Algorithmic Trading" in the Common tab
4. Review inputs in the Inputs tab
5. Click OK
6. Enable the **AutoTrading** button (green) in the toolbar

### Step 5: Start Monitoring

```cmd
cd C:\WhatsAppSignalBot
start_monitor.bat
```

WhatsApp is disabled by default. When WeChat is enabled and WhatsApp is disabled,
`python monitor.py` (or `start_monitor.bat`) starts the WeChat reader. WeChat must
already be logged in. You can also launch it directly with `python wechat_monitor.py`.

For WhatsApp, the monitor refreshes the WhatsApp Web page in the existing browser session when its configured runtime or memory threshold is reached, instead of routinely restarting the browser. If the refresh cannot restore the logged-in view, it falls back to a full browser restart. Configure `browser_refresh_interval_seconds` and `browser_refresh_memory_mb` in the `whatsapp` section; the previous `browser_restart_*` setting names are still accepted for existing configs.

While the WhatsApp monitor is running, use its console to manage groups: `add <group name>`, `remove <group name>`, `groups`, or `help`. Group changes are saved to the active `config.json` and take effect on the next polling cycle.

### Trade Dashboard History

Each time the trade dashboard starts, it rebuilds `logs\trade_history.sqlite3` from the current EA and monitor logs. Database rows no longer represented in those logs are removed. Keep the log files as the source of truth; the dashboard then syncs new log entries while it remains running.

To clean old EA log entries manually, run:

```cmd
python clean_ea_trade_log.py 3
```

This keeps entries dated on or after the local execution date minus three days (the cutoff date is included) and creates a timestamped backup beside the log. The script uses the EA log beside the configured signal file by default; pass `--log-file PATH` to select another file. Stop MT5/the EA before running it if the log is locked.

---

## Supported Signal Formats

The parser handles your real group signal formats:

### Format 1: Pips-based (BUY LIMIT)
```
H1 setup.
GOLD
BUY LIMIT:4328-4325.50
SL:40 pips out from end of zone
TP.1 90 PIPS, TP.2 130 PIPS, TP.3 OPEN
AFTER TP.1 SL MOVE TO BE.
```
- Entry zone: 4325.50 - 4328 (normalized from reversed input)
- SL: 40 pips below the entry zone (calculated by EA)
- TP1: 90 pips, TP2: 130 pips, TP3: OPEN (no fixed target)
- Move SL to break-even after TP1

### Format 2: Absolute prices (SELL)
```
M30 setup.
Sell Gold 4384-88
SL 4392
TP1 4354
TP2 4318
TP3 4299
TP4 4251
```
- Entry zone: 4384 - 4388 (expanded from "4384-88")
- SL: 4392 (absolute price)
- TPs: 4 absolute price levels

### Other supported formats:
```
BUY XAUUSD @ 2350 SL 2345 TP 2360
SELL XAUUSD @ 2400 SL 2410 TP 2390
XAUUSD BUY NOW SL: 2330 TP: 2345/2355/2365
BUY GOLD @ 2350 SL: 2345 TP: 2360, 2370, 2380
Gold Buy @ 2350.50, SL: 2345.00, TP: 2360.00
LONG XAUUSD @ 2350 SL 2345 TP 2360
```

### Adding Custom Formats

Edit `parser.py` — add regex patterns in `_compile_patterns()`. Run `python test_parser.py` to verify.

---

## MT5 Expert Advisor Settings

| Parameter | Default | Description |
|-----------|---------|-------------|
| `EnableTrading` | `false` | **Set to `true` for live trading.** Default is log-only. |
| `LotSize` | `0.01` | Fixed lot size per trade |
| `UseRiskPercent` | `false` | Use risk-based lot sizing |
| `RiskPercent` | `1.0` | Risk % of balance per trade |
| `MagicNumber` | `77001` | Magic number for EA trades |
| `MaxSpreadPoints` | `50` | Max allowed spread |
| `MaxOpenPositions` | `3` | Max simultaneous positions |
| `CloseOnOppositeSignal` | `true` | Close on opposite signal |
| `PipValue` | `1.0` | 1 pip = 1.0 price units (XAUUSD) |
| `EnableBreakEven` | `true` | Move SL to BE after TP1 |
| `BreakEvenBufferPips` | `2` | BE buffer above entry |
| `SkipIfOutsideZone` | `true` | Skip market orders outside entry zone |
| `RequireSL` | `true` | Require stop loss |
| `MinSLDistance` | `50` | Min SL distance in points |
| `DisableOnDrawdown` | `false` | Disable on drawdown |
| `MaxDrawdownPercent` | `20.0` | Max drawdown % |
| `AllowTradingHours` | `false` | Restrict to trading hours |
| `TradingStartHour` | `0` | Start hour (server time) |
| `TradingEndHour` | `23` | End hour (server time) |

---

## Key Features

### Pips-based SL/TP
When signals use pips ("TP.1 90 PIPS"), the EA calculates absolute prices from the entry zone. For BUY: SL = entry_min - pips, TP = entry_min + pips. For SELL: SL = entry_max + pips, TP = entry_max - pips.

### OPEN Take Profits
"TP.3 OPEN" means no fixed target — the trade runs until the SL is hit or the position is manually closed.

### Break-Even Management
When "AFTER TP.1 SL MOVE TO BE" is detected, the EA automatically moves the stop loss to break-even (entry + small buffer) after price moves 50% toward TP1.

### LIMIT Orders
"BUY LIMIT" signals received outside the entry zone create pending limit orders. If the current quote is already inside the zone, or a queued signal later reaches the zone, the EA submits a market order at that time. Despite its legacy name, `EntryOffsetPoints` is a direct price offset: `2` means subtract or add `2.00` to the quoted price.

### Entry Zone Protection
When `SkipIfOutsideZone=true`, market orders are skipped if the current price is outside the signal's entry zone.

### Atomic File Writes
Signal files are written to a temp file first, then atomically renamed. The EA never reads a partially written file. If the write fails (e.g., MT5 is reading), it retries automatically.

### AI Parser Status
The included `ai_parser.py` is a placeholder and currently delegates to the regex parser; it does not make API requests. AI API credentials are not used by this implementation.

## WeChat Desktop Monitor

The Windows WeChat reader uses `wechatauto-replica`'s read-only local message
listener and the same parser and `signals.txt` queue as the WhatsApp monitor.
The reader requires WeChat to be logged in. Its first run reads local database
keys from the Weixin process and stores a local key cache; chat messages remain
local to this monitor.

1. Open and log in to the WeChat desktop app.
2. Configure `wechat.group_names` in `config.json` with the exact chat names.
3. Install dependencies with `pip install -r requirements.txt`.
4. Start the reader with `python wechat_monitor.py`.

On first startup, the listener starts from the latest message in each configured
chat, so earlier history is not replayed. New text messages are parsed and
written to the MT5 queue; a local watermark prevents replay after restart.

---

## Testing

### Test the Parser
```cmd
cd C:\WhatsAppSignalBot
python test_parser.py
```
25 tests covering real signal formats and edge cases.

### Test the WeChat Reader
```cmd
python -m unittest test_wechat_monitor
```

### Test on Demo Account
1. Open a demo account in MT5
2. Attach the EA with `EnableTrading=false` (log-only)
3. Start the monitor and watch the MT5 Experts/Journal tab
4. Verify signals are parsed correctly
5. Set `EnableTrading=true` on demo
6. Monitor for several days before going live

---

## File Structure

```
WhatsAppSignalBot/
├── monitor.py                  ← WhatsApp Web monitor (main script)
├── wechat_monitor.py           ← WeChat desktop message monitor
├── parser.py                   ← Signal parser
├── signal_writer.py            ← Atomic signal file writer
├── test_parser.py              ← 25 parser tests
├── test_wechat_monitor.py      ← WeChat reader tests
├── config.example.json         ← Example configuration
├── config.json                 ← Your configuration
├── requirements.txt            ← Python dependencies
├── SimpleSignalTrader.mq5      ← MT5 Expert Advisor
├── setup_windows.bat           ← Windows setup script
├── start_monitor.bat           ← Monitor launcher
├── start_wechat_monitor.bat    ← WeChat monitor launcher
└── README.md                   ← This file
```

---

## Troubleshooting

### WhatsApp Web doesn't load
- Ensure Chrome is installed and updated
- Delete the profile: `rmdir /s /q C:\WhatsAppSignalBot\chrome-profile`
- Run again and re-scan QR code

### Group not found
- Verify `group_name` in config.json matches exactly
- Make sure the group appears in your recent chats

### Signals not detected
- Run `python test_parser.py` to verify parser
- Check log: `C:\WhatsAppSignalBot\signal_bridge.log`
- If your format differs, add a test case and adjust parser patterns

### EA not reading signals
- Verify `output_path` in config.json points to MT5's `MQL5\Files` folder
- Check MT5 Journal tab for errors
- Ensure EA is on a XAUUSD chart with "Allow Algorithmic Trading" checked
- AutoTrading button must be green

### Limit order not placed
- Check if current price is on the correct side of the entry zone
- BUY LIMIT requires price above the zone; SELL LIMIT requires price below
- Check spread and max positions limits

---

## Important Warnings

1. **TEST ON DEMO FIRST.** Never enable live trading without thorough testing.
2. **Auto-trading is risky.** WhatsApp signals are not financial advice. You can lose money.
3. **WhatsApp Web may change.** DOM selectors can break when WhatsApp updates their web interface.
4. **Keep Chrome open.** The monitor needs Chrome to stay open and connected.
5. **Monitor your trades.** Check the EA regularly.
6. **Use proper risk management.** Start with 0.01 lots and low risk percentage.
7. **The EA must be compiled in MetaEditor on your machine.** Python tests pass, but MQL5 compilation and demo testing are your responsibility.


python clean_ea_trade_log.py 3