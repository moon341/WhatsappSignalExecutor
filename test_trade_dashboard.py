import trade_dashboard


def test_parse_trade_snapshot_line():
    line = '2026-11-12 10:00:00 | trade_snapshot|ticket=123|symbol=XAUUSD|side=BUY|open_price=2340.00|current_price=2343.10|profit=3.10|profit_points=31.0|sl=2338.00|tp=2348.00|status=OPEN'
    parsed = trade_dashboard.parse_trade_snapshot_line(line)
    assert parsed['ticket'] == '123'
    assert parsed['side'] == 'BUY'
    assert parsed['profit'] == 3.10
    assert parsed['status'] == 'OPEN'


def test_group_trade_history():
    entries = [
        {'timestamp': '2026-11-12 10:00:00', 'message': 'trade_snapshot|ticket=123|symbol=XAUUSD|side=BUY|open_price=2340.00|current_price=2341.00|profit=1.00|profit_points=10.0|status=OPEN'},
        {'timestamp': '2026-11-12 10:01:00', 'message': 'trade_snapshot|ticket=123|symbol=XAUUSD|side=BUY|open_price=2340.00|current_price=2342.50|profit=2.50|profit_points=25.0|status=OPEN'},
        {'timestamp': '2026-11-12 10:02:00', 'message': 'trade_snapshot|ticket=123|symbol=XAUUSD|side=BUY|open_price=2340.00|current_price=2341.80|profit=1.80|profit_points=18.0|status=OPEN'},
    ]
    grouped = trade_dashboard.build_trade_history(entries)
    assert '123' in grouped
    assert len(grouped['123']) == 3
    assert grouped['123'][0]['profit'] == 1.0
    assert grouped['123'][-1]['profit_points'] == 18.0


def test_friendly_signals_formatting():
    rows = [{
        'signal_id': 'sig-1',
        'symbol': 'XAUUSD',
        'side': 'BUY',
        'entry_min': 4300.0,
        'entry_max': 4305.0,
        'chosen_entry': 4304.0,
        'entry_offset_points': 2,
        'sl': 4295.0,
        'tp': 4320.0,
        'status': 'QUEUED_PENDING',
        'ticket': None,
        'created_at': '2026-11-19 10:00:00',
        'updated_at': '2026-11-19 10:01:00',
        'expires_at': None,
    }]
    friendly = trade_dashboard.friendly_signals(rows)[0]
    assert friendly['status'] == 'Held — waiting for valid price'
    assert friendly['entry_zone']['minimum'] == 4300.0
    assert friendly['entry_zone']['maximum'] == 4305.0
    assert friendly['status_code'] == 'QUEUED_PENDING'


def test_sqlite_signal_lifecycle(tmp_path):
    import trade_history_db

    ea_log = tmp_path / 'ea_trade_log.txt'
    monitor_log = tmp_path / 'monitor_trade_events.log'
    db_path = tmp_path / 'trade_history.sqlite3'
    ea_log.write_text(
        '2026-11-19 10:00:00 | signal_state|signalId=test-1|status=QUEUED_PENDING|side=BUY|entryMin=4300|entryMax=4305|entryOffsetPoints=2\n'
        '2026-11-19 10:05:00 | signal_state|signalId=test-1|status=TRIGGERED|side=BUY|chosenEntry=4304\n'
        '2026-11-19 10:06:00 | order_placed|signalId=test-1|ticket=123|side=BUY|type=LIMIT|price=4304\n'
        '2026-11-19 10:07:00 | signal_state|signalId=test-1|status=WAITING_LIMIT|ticket=123|side=BUY|chosenEntry=4304\n',
        encoding='utf-8',
    )

    connection = trade_history_db.ensure_db(str(db_path))
    imported = trade_history_db.import_log(connection, str(ea_log), 'ea')
    assert imported == 4
    row = trade_history_db.signal_rows(connection, 10)[0]
    assert row['signal_id'] == 'test-1'
    assert row['status'] == 'WAITING_LIMIT'
    assert row['ticket'] == '123'
    connection.close()

    connection, summary = trade_history_db.sync_trade_history(
        db_path=str(db_path), ea_log=str(ea_log), monitor_log=str(monitor_log)
    )
    assert summary['ea'] == 0
    connection.close()


def test_rebuild_trade_history_replaces_database_from_current_logs(tmp_path):
    import trade_history_db

    db_path = tmp_path / 'trade_history.sqlite3'
    ea_log = tmp_path / 'ea_trade_log.txt'
    monitor_log = tmp_path / 'monitor_trade_events.log'
    connection = trade_history_db.ensure_db(str(db_path))
    connection.execute("INSERT INTO signals (signal_id, status) VALUES ('stale-signal', 'DETECTED')")
    connection.execute("INSERT INTO trades (ticket, status) VALUES ('stale-ticket', 'CLOSED')")
    connection.execute(
        "INSERT INTO trade_events (timestamp, raw_line) VALUES ('2026-11-26 10:00:00', 'stale event')"
    )
    connection.execute(
        "INSERT INTO trade_snapshots (timestamp, ticket) VALUES ('2026-11-26 10:00:00', 'stale-ticket')"
    )
    connection.commit()
    connection.close()

    ea_log.write_text(
        '2026.11.27 10:00:00 | signal_state|signalId=ea-current|status=QUEUED_PENDING|side=BUY\n'
        '2026.11.27 10:01:00 | trade_snapshot|ticket=321|symbol=XAUUSDm|side=BUY|open_price=4300|current_price=4301|profit=1|status=OPEN\n',
        encoding='utf-8',
    )
    monitor_log.write_text(
        '2026-11-27 10:00:01 | signal_detected|signalId=monitor-current|side=SELL|symbol=XAUUSDm\n',
        encoding='utf-8',
    )

    connection, summary = trade_history_db.rebuild_trade_history(
        db_path=str(db_path),
        ea_log=str(ea_log),
        monitor_log=str(monitor_log),
    )
    try:
        assert summary['ea'] == 2
        assert summary['monitor'] == 1
        assert {row['signal_id'] for row in trade_history_db.signal_rows(connection)} == {
            'ea-current',
            'monitor-current',
        }
        assert [row['ticket'] for row in trade_history_db.trade_rows(connection)] == ['321']
        assert connection.execute('SELECT COUNT(*) FROM trade_events').fetchone()[0] == 3
        assert connection.execute('SELECT COUNT(*) FROM trade_snapshots').fetchone()[0] == 1
    finally:
        connection.close()


def test_build_failed_orders_with_history():
    entries = [
        {'timestamp': '2026-11-19 10:00:00', 'source': 'ea', 'message': 'signal_state|signalId=test-1|status=TRIGGERED|side=BUY'},
        {'timestamp': '2026-11-19 10:01:00', 'source': 'ea', 'message': 'order_failed|signalId=test-1|retcode=10016|comment=Invalid stops'},
    ]
    failed = trade_dashboard.build_failed_orders(entries, [{
        'signal_id': 'test-1', 'symbol': 'XAUUSD', 'side': 'BUY'
    }])
    assert len(failed) == 1
    assert failed[0]['signal_id'] == 'test-1'
    assert failed[0]['retcode'] == '10016'
    assert failed[0]['comment'] == 'Invalid stops'
    assert len(failed[0]['history']) == 2


def test_build_signal_details_with_history():
    entries = [
        {'timestamp': '2026-11-19 10:00:00', 'source': 'monitor', 'message': 'signal_detected|signalId=test-1|side=BUY'},
        {'timestamp': '2026-11-19 10:00:01', 'source': 'monitor', 'message': 'signal_written|signalId=test-1'},
        {'timestamp': '2026-11-19 10:01:00', 'source': 'ea', 'message': 'order_placed|signalId=test-1|ticket=123'},
    ]
    signals = [{
        'signal_id': 'test-1', 'symbol': 'XAUUSD', 'side': 'BUY',
        'entry_zone': {'minimum': 4300.0, 'maximum': 4305.0},
        'mt5_ticket': '123', 'status': 'Trade executed', 'status_code': 'EXECUTED',
        'created_at': '2026-11-19 10:00:00', 'updated_at': '2026-11-19 10:01:00',
    }]
    details = trade_dashboard.build_signal_details(signals, entries)
    assert len(details) == 1
    assert len(details[0]['history']) == 3
    assert [item['event'] for item in details[0]['history']] == ['signal_detected', 'signal_written', 'order_placed']


def test_build_signal_details_includes_sl_tp_profit_chart_points():
    entries = [
        {
            'timestamp': '2026.11.27 10:00:00',
            'source': 'ea',
            'message': 'trade_snapshot|ticket=123|symbol=XAUUSDm|sl=3635.0|tp=3614.0|profit=1.25|status=OPEN',
        },
        {
            'timestamp': '2026.11.27 10:00:00',
            'source': 'ea',
            'message': 'stop_decision|ticket=123|current_stop=3635.0|decision=NO_CHANGE',
        },
        {
            'timestamp': '2026.11.27 10:00:01',
            'source': 'ea',
            'message': 'trade_snapshot|ticket=123|symbol=XAUUSDm|sl=3636.0|tp=3612.0|profit=2.50|status=OPEN',
        },
        {
            'timestamp': '2026.11.27 10:00:02',
            'source': 'ea',
            'message': 'position_closed|ticket=123|close_price=3636.0|realized_profit=3.0|status=CLOSED',
        },
    ]
    signals = [{
        'signal_id': 'sig-1',
        'symbol': 'XAUUSDm',
        'side': 'SELL',
        'mt5_ticket': '123',
        'created_at': '2026.11.27 10:00:00',
        'updated_at': '2026.11.27 10:00:02',
    }]

    detail = trade_dashboard.build_signal_details(signals, entries)[0]

    assert detail['chart'] == [
        {'timestamp': '2026.11.27 10:00:00', 'sl': 3635.0, 'tp': 3614.0, 'profit': 1.25},
        {'timestamp': '2026.11.27 10:00:01', 'sl': 3636.0, 'tp': 3612.0, 'profit': 2.5},
        {'timestamp': '2026.11.27 10:00:02', 'sl': 3636.0, 'tp': 3612.0, 'profit': 3.0},
    ]
