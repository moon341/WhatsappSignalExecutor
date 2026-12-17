from datetime import date

import clean_ea_trade_log


def test_clean_log_keeps_cutoff_date_and_newer_rows(tmp_path):
    log_path = tmp_path / "ea_trade_log.txt"
    original = (
        b"2026.11.24 23:59:59 | old\n"
        b"2026.11.25 00:00:00 | cutoff\n"
        b"2026.11.28 10:00:00 | current\n"
        b"unrecognized log line\n"
    )
    log_path.write_bytes(original)

    result = clean_ea_trade_log.clean_log_file(
        log_path,
        days=3,
        execution_date=date(2026, 11, 28),
    )

    assert log_path.read_bytes() == (
        b"2026.11.25 00:00:00 | cutoff\n"
        b"2026.11.28 10:00:00 | current\n"
        b"unrecognized log line\n"
    )
    assert result["cutoff"] == date(2026, 11, 25)
    assert result["removed"] == 1
    assert result["kept"] == 3
    assert result["undated"] == 1
    assert result["backup"].read_bytes() == original


def test_clean_log_preserves_utf8_bom_when_first_row_is_kept(tmp_path):
    log_path = tmp_path / "ea_trade_log.txt"
    first_row = b"\xef\xbb\xbf2026.11.28 10:00:00 | current\n"
    log_path.write_bytes(first_row + b"2026.11.24 10:00:00 | old\n")

    result = clean_ea_trade_log.clean_log_file(
        log_path,
        days=3,
        execution_date=date(2026, 11, 28),
    )

    assert log_path.read_bytes() == first_row
    assert result["removed"] == 1
