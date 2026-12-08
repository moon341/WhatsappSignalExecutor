"""Remove old dated entries from the EA log while keeping a byte-for-byte backup."""

import argparse
import json
import os
import re
import sys
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path


ROOT = Path(__file__).resolve().parent
DATE_PATTERN = re.compile(rb"^(\d{4})\.(\d{2})\.(\d{2})(?:\s|$)")
UTF8_BOM = b"\xef\xbb\xbf"


def parse_days(value):
    try:
        days = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("days must be a non-negative integer") from error
    if days < 0:
        raise argparse.ArgumentTypeError("days must be a non-negative integer")
    return days


def default_log_path():
    output_path = None
    for filename in ("config.json", "config.local.json"):
        config_path = ROOT / filename
        if not config_path.is_file():
            continue
        try:
            with config_path.open("r", encoding="utf-8") as handle:
                config = json.load(handle)
        except (OSError, json.JSONDecodeError) as error:
            raise ValueError(f"Could not read {config_path}: {error}") from error
        signal_file = config.get("signal_file", {}) if isinstance(config, dict) else {}
        configured_output = signal_file.get("output_path") if isinstance(signal_file, dict) else None
        if configured_output is not None:
            if not isinstance(configured_output, str):
                raise ValueError(f"signal_file.output_path in {config_path} must be a string")
            if configured_output.strip():
                output_path = configured_output

    fallback = ROOT / "logs" / "ea_trade_log.txt"
    if output_path:
        configured = Path(output_path).parent / "ea_trade_log.txt"
        if configured.is_file() or not fallback.is_file():
            return configured
    return fallback


def parse_line_date(line, first_line):
    if first_line and line.startswith(UTF8_BOM):
        line = line[len(UTF8_BOM):]
    match = DATE_PATTERN.match(line)
    if not match:
        return None
    try:
        return date(*(int(part) for part in match.groups()))
    except ValueError:
        return None


def file_signature(file_stat):
    return file_stat.st_size, file_stat.st_mtime_ns


def backup_path_for(log_path):
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    base = log_path.with_name(f"{log_path.name}.backup-{stamp}")
    candidate = base.with_suffix(base.suffix + ".bak")
    index = 1
    while candidate.exists():
        candidate = base.with_name(f"{base.name}-{index}.bak")
        index += 1
    return candidate


def clean_log_file(log_path, days, execution_date=None):
    if days < 0:
        raise ValueError("days must be a non-negative integer")

    log_path = Path(log_path).resolve(strict=True)
    if not log_path.is_file():
        raise ValueError(f"Not a file: {log_path}")

    cutoff = (execution_date or date.today()) - timedelta(days=days)
    backup_path = backup_path_for(log_path)
    temp_path = None
    backup_complete = False
    total = kept = removed = undated = bytes_read = 0
    original_signature = None

    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            prefix=f".{log_path.name}.clean-",
            suffix=".tmp",
            dir=str(log_path.parent),
            delete=False,
        ) as filtered:
            temp_path = Path(filtered.name)
            with log_path.open("rb") as source:
                original_signature = file_signature(os.fstat(source.fileno()))
                first_line = True
                with backup_path.open("xb") as backup:
                    for line in source:
                        total += 1
                        bytes_read += len(line)
                        backup.write(line)
                        line_date = parse_line_date(line, first_line)
                        first_line = False
                        if line_date is None:
                            filtered.write(line)
                            kept += 1
                            undated += 1
                        elif line_date >= cutoff:
                            filtered.write(line)
                            kept += 1
                        else:
                            removed += 1
                    backup.flush()
                    os.fsync(backup.fileno())
                filtered.flush()
                os.fsync(filtered.fileno())

                final_signature = file_signature(os.fstat(source.fileno()))
                path_signature = file_signature(log_path.stat())
                if (
                    bytes_read != original_signature[0]
                    or final_signature != original_signature
                    or path_signature != original_signature
                ):
                    raise RuntimeError(
                        "The log changed during cleanup. No replacement was made; "
                        "stop the EA and retry."
                    )

        if backup_path.stat().st_size != bytes_read:
            raise OSError(f"Backup verification failed: {backup_path}")
        backup_complete = True

        checked_rows = checked_old = 0
        with temp_path.open("rb") as filtered:
            for index, line in enumerate(filtered):
                checked_rows += 1
                line_date = parse_line_date(line, index == 0)
                if line_date is not None and line_date < cutoff:
                    checked_old += 1
        if checked_rows != kept or checked_old:
            raise OSError(
                f"Filtered output verification failed: rows={checked_rows}, "
                f"older_rows={checked_old}"
            )
        if file_signature(log_path.stat()) != original_signature:
            raise RuntimeError(
                "The log changed before replacement. No replacement was made; "
                "stop the EA and retry."
            )

        try:
            os.replace(temp_path, log_path)
        except PermissionError as error:
            raise PermissionError(
                f"Could not replace {log_path}; close MT5/the EA and retry. "
                f"The original is unchanged and its backup is at {backup_path}."
            ) from error

        return {
            "cutoff": cutoff,
            "total": total,
            "kept": kept,
            "removed": removed,
            "undated": undated,
            "backup": backup_path,
        }
    finally:
        if temp_path is not None and temp_path.exists():
            temp_path.unlink()
        if not backup_complete and backup_path.exists():
            backup_path.unlink()


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Keep EA log entries from the cutoff date onward."
    )
    parser.add_argument(
        "days",
        type=parse_days,
        help="remove entries older than execution date minus DAYS (cutoff date is kept)",
    )
    parser.add_argument(
        "--log-file",
        type=Path,
        help="EA log path (defaults to the configured MT5 Files folder)",
    )
    args = parser.parse_args(argv)

    try:
        log_path = args.log_file if args.log_file is not None else default_log_path()
        result = clean_log_file(log_path, args.days)
    except (OSError, RuntimeError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1

    print(f"Cutoff date: {result['cutoff']} (inclusive)")
    print(f"Removed {result['removed']} older rows; kept {result['kept']} rows.")
    if result["undated"]:
        print(f"Kept {result['undated']} rows without a recognized date.")
    print(f"Backup: {result['backup']}")
    print(f"Updated log: {log_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
