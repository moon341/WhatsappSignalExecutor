from datetime import datetime
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent
MONITOR_LOG_DIR = PROJECT_ROOT / "logs"
MONITOR_LOG_PATH = MONITOR_LOG_DIR / "monitor_trade_events.log"
EA_LOG_DIR = Path(r"C:\Users\noman\OneDrive\文档\MT5-Test\logs")
EA_LOG_PATH = EA_LOG_DIR / "ea_trade_log.txt"


def append_line(path: Path, message: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with path.open("a", encoding="utf-8") as handle:
        handle.write(f"{timestamp} | {message}\n")


def main() -> None:
    append_line(MONITOR_LOG_PATH, "monitor_log_test|status=active|source=manual_test")
    append_line(EA_LOG_PATH, "ea_log_test|status=active|source=manual_test")
    print(f"Monitor test log written to: {MONITOR_LOG_PATH}")
    print(f"EA test log written to: {EA_LOG_PATH}")


if __name__ == "__main__":
    main()
